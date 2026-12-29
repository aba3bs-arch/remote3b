"""Find the current public address of an AM-CONNECT server.

The public tunnel address changes when the server restarts. The server
publishes its current address, signed with a key that only it holds, so
store hosts and viewers can find it again without a new installer.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import socket
import ssl
import struct
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

CODE_PREFIX = "AMC-"
NTFY_BASE = "https://ntfy.sh"
MQTT_BROKERS = (
    ("broker.hivemq.com", 8883),
    ("test.mosquitto.org", 8886),
)
MAX_AGE_SECONDS = 7 * 24 * 3600
REPUBLISH_SECONDS = 30 * 60


def discovery_enabled() -> bool:
    return os.getenv("AM_CONNECT_NO_DISCOVERY", "").strip() not in {"1", "true", "yes"}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encode_code(public_key: bytes) -> str:
    body = base64.b32encode(public_key).decode("ascii").rstrip("=")
    groups = [body[i : i + 6] for i in range(0, len(body), 6)]
    return CODE_PREFIX + "-".join(groups)


def decode_code(code: str) -> bytes | None:
    text = "".join((code or "").split()).upper()
    if not text.startswith(CODE_PREFIX):
        return None
    body = text[len(CODE_PREFIX) :].replace("-", "")
    try:
        raw = base64.b32decode(body + "=" * (-len(body) % 8))
    except (ValueError, TypeError):
        return None
    return raw if len(raw) == 32 else None


def topic_for(public_key: bytes) -> str:
    return "amconnect-" + hashlib.sha256(b"am-connect-topic|" + public_key).hexdigest()[:40]


def _signed_bytes(url: str, stamp: int) -> bytes:
    return f"am-connect-address-v1|{url}|{stamp}".encode("utf-8")


def valid_address(url: str) -> bool:
    try:
        parsed = urlparse(url)
        parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and not parsed.username
        and not parsed.password
        and parsed.path in {"", "/"}
        and not parsed.query
        and not parsed.fragment
    )


class ServerIdentity:
    def __init__(self, private_bytes: bytes):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        self._key = Ed25519PrivateKey.from_private_bytes(private_bytes)
        self.public_key = self._key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    @classmethod
    def load(cls, folder: Path) -> "ServerIdentity":
        path = Path(folder) / "server_identity.json"
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            return cls(_unb64(saved["key"]))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        raw = secrets.token_bytes(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"key": _b64(raw)}), encoding="utf-8")
        tmp.replace(path)
        return cls(raw)

    @property
    def code(self) -> str:
        return encode_code(self.public_key)

    def announce(self, url: str, stamp: int | None = None) -> bytes:
        url = url.rstrip("/")
        stamp = int(time.time()) if stamp is None else stamp
        signature = self._key.sign(_signed_bytes(url, stamp))
        return json.dumps({"u": url, "t": stamp, "s": _b64(signature)}, separators=(",", ":")).encode("utf-8")


def verify_announcement(public_key: bytes, payload: bytes, now: float | None = None) -> tuple[str, int] | None:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return None
    try:
        data = json.loads(payload.decode("utf-8"))
        url, stamp, signature = data["u"], data["t"], _unb64(data["s"])
        if not isinstance(url, str) or not isinstance(stamp, int) or not valid_address(url):
            return None
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, _signed_bytes(url, stamp))
    except (InvalidSignature, ValueError, KeyError, TypeError, UnicodeDecodeError):
        return None
    current = time.time() if now is None else now
    if stamp > current + 86400 or current - stamp > MAX_AGE_SECONDS:
        return None
    return url.rstrip("/"), stamp


# ----- ntfy over HTTPS -----

def _ntfy_publish(topic: str, payload: bytes, timeout: float) -> None:
    request = urllib.request.Request(
        f"{NTFY_BASE}/{topic}", data=payload, method="POST", headers={"User-Agent": "AM-CONNECT"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()


def _ntfy_fetch(topic: str, timeout: float) -> list[bytes]:
    request = urllib.request.Request(
        f"{NTFY_BASE}/{topic}/json?poll=1&since=12h", headers={"User-Agent": "AM-CONNECT"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(2_000_000).decode("utf-8", "ignore")
    found = []
    for line in body.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "message" and isinstance(event.get("message"), str):
            found.append(event["message"].encode("utf-8"))
    return found


# ----- minimal MQTT 3.1.1 client for retained messages -----

def _mqtt_str(value: bytes) -> bytes:
    return struct.pack("!H", len(value)) + value


def _mqtt_packet(header: int, body: bytes) -> bytes:
    length = len(body)
    encoded = bytearray()
    while True:
        digit = length % 128
        length //= 128
        encoded.append(digit | (0x80 if length else 0))
        if not length:
            break
    return bytes([header]) + bytes(encoded) + body


def _read_exact(sock, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        chunk = sock.recv(size - len(chunks))
        if not chunk:
            raise OSError("MQTT connection closed")
        chunks.extend(chunk)
    return bytes(chunks)


def _mqtt_read(sock) -> tuple[int, bytes]:
    header = _read_exact(sock, 1)[0]
    length, shift = 0, 0
    while True:
        digit = _read_exact(sock, 1)[0]
        length |= (digit & 0x7F) << shift
        if not digit & 0x80:
            break
        shift += 7
        if shift > 21:
            raise OSError("Bad MQTT length")
    if length > 65536:
        raise OSError("MQTT packet too large")
    return header, _read_exact(sock, length)


def _mqtt_connect(host: str, port: int, timeout: float):
    raw = socket.create_connection((host, port), timeout=timeout)
    try:
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
    except OSError:
        raw.close()
        raise
    client_id = ("amc" + secrets.token_hex(6)).encode("ascii")
    body = _mqtt_str(b"MQTT") + bytes([4, 0x02]) + struct.pack("!H", 30) + _mqtt_str(client_id)
    try:
        sock.sendall(_mqtt_packet(0x10, body))
        header, ack = _mqtt_read(sock)
        if header >> 4 != 2 or len(ack) < 2 or ack[1] != 0:
            raise OSError("MQTT connection refused")
    except OSError:
        sock.close()
        raise
    return sock


def _mqtt_publish(host: str, port: int, topic: str, payload: bytes, timeout: float) -> None:
    sock = _mqtt_connect(host, port, timeout)
    try:
        # QoS 1 with retain, so the broker confirms it stored the address.
        body = _mqtt_str(f"amconnect/{topic}".encode("ascii")) + struct.pack("!H", 1) + payload
        sock.sendall(_mqtt_packet(0x33, body))
        header, _ = _mqtt_read(sock)
        if header >> 4 != 4:
            raise OSError("MQTT publish not confirmed")
        sock.sendall(b"\xe0\x00")
    finally:
        sock.close()


def _mqtt_fetch(host: str, port: int, topic: str, timeout: float) -> list[bytes]:
    sock = _mqtt_connect(host, port, timeout)
    found: list[bytes] = []
    try:
        body = struct.pack("!H", 1) + _mqtt_str(f"amconnect/{topic}".encode("ascii")) + b"\x00"
        sock.sendall(_mqtt_packet(0x82, body))
        deadline = time.time() + timeout
        subscribed = False
        while time.time() < deadline and not found:
            sock.settimeout(1.5 if subscribed else max(0.5, deadline - time.time()))
            try:
                header, packet = _mqtt_read(sock)
            except (socket.timeout, TimeoutError):
                break
            kind = header >> 4
            if kind == 9:
                subscribed = True
            elif kind == 3 and len(packet) >= 2:
                size = struct.unpack("!H", packet[:2])[0]
                offset = 2 + size + (2 if (header >> 1) & 0x03 else 0)
                if packet[offset:]:
                    found.append(packet[offset:])
        sock.sendall(b"\xe0\x00")
    finally:
        sock.close()
    return found


def _parallel(tasks: list, timeout: float) -> list:
    results: list = []
    lock = threading.Lock()

    def run(task) -> None:
        try:
            value = task()
        except Exception:
            return
        with lock:
            results.append(value)

    threads = [threading.Thread(target=run, args=(task,), daemon=True) for task in tasks]
    for thread in threads:
        thread.start()
    deadline = time.time() + timeout
    for thread in threads:
        thread.join(max(0.0, deadline - time.time()))
    with lock:
        return list(results)


def publish_address(identity: ServerIdentity, url: str, timeout: float = 8.0) -> int:
    """Publish the signed address. Returns how many relays stored it."""
    if not discovery_enabled() or not valid_address(url):
        return 0
    topic = topic_for(identity.public_key)
    payload = identity.announce(url)
    tasks = [lambda: _ntfy_publish(topic, payload, timeout)]
    for host, port in MQTT_BROKERS:
        tasks.append(lambda host=host, port=port: _mqtt_publish(host, port, topic, payload, timeout))
    return len(_parallel(tasks, timeout + 2))


def find_address(code: str, timeout: float = 6.0) -> str:
    """Return the newest address signed by the server with this code."""
    public_key = decode_code(code)
    if public_key is None or not discovery_enabled():
        return ""
    topic = topic_for(public_key)
    tasks = [lambda: _ntfy_fetch(topic, timeout)]
    for host, port in MQTT_BROKERS:
        tasks.append(lambda host=host, port=port: _mqtt_fetch(host, port, topic, timeout))
    best: tuple[str, int] | None = None
    for messages in _parallel(tasks, timeout + 2):
        for message in messages:
            verified = verify_announcement(public_key, message)
            if verified and (best is None or verified[1] > best[1]):
                best = verified
    return best[0] if best else ""


def websocket_address(url: str) -> str:
    return "wss://" + url[len("https://") :].rstrip("/") + "/ws"


class Announcer:
    """Keep the server's current address published while the panel runs."""

    def __init__(self, identity: ServerIdentity, current_url):
        self.identity = identity
        self.current_url = current_url
        self.last_url = ""
        self.last_time = 0.0

    def tick(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        url = (self.current_url() or "").rstrip("/")
        if not valid_address(url):
            return False
        if url == self.last_url and now - self.last_time < REPUBLISH_SECONDS:
            return False
        if publish_address(self.identity, url) == 0:
            return False
        self.last_url, self.last_time = url, now
        return True

    def start(self) -> None:
        def loop() -> None:
            while True:
                try:
                    self.tick()
                except Exception:
                    pass
                time.sleep(10 if self.last_url else 20)

        threading.Thread(target=loop, daemon=True).start()
