#!/usr/bin/env python3
"""
AM-CONNECT Server - authorized remote access backend
Handles multiple device connections via WebSocket with TLS encryption and JWT authentication
"""

import os
import json
import asyncio
import logging
import secrets
import sys
import time
import base64
from datetime import datetime
from typing import Dict, Optional, Set
from pathlib import Path

from fastapi import Body, FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Header, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import uvicorn
from dotenv import load_dotenv

from connection_manager import ConnectionManager
from host_setup import build_host_installer_exe, safe_package_stem
from installer import build_windows_installer
from paths import (
    agent_search_dirs,
    detect_lan_ip,
    is_loopback_url,
    list_lan_ips,
    runtime_root,
    user_data_dir,
    windows_agent_exe,
)
from security import SecurityManager
from store import AppStore

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Initialize FastAPI app
app = FastAPI(
    title="AM-CONNECT Server",
    description="Authorized remote access for 3B with TLS, 2FA and video recording",
    version="1.0.0"
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv(
        'ALLOWED_ORIGINS',
        'http://localhost:8000,http://127.0.0.1:8000,http://localhost:3000'
    ).split(','),
    allow_origin_regex=r"https://([a-z0-9-]+\.)*(trycloudflare\.com|lhr\.life|localhost\.run)|http://(localhost|127\.0\.0\.1|192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})(:\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    expose_headers=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def disable_stale_panel_cache(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif path in {"/", "/dashboard", "/session"} or path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


# Initialize managers
DATA_DIR = user_data_dir()
app_store = AppStore(DATA_DIR / "am_connect.json")
connection_manager = ConnectionManager()
security_manager = SecurityManager(store=app_store)

_client_dir = str(runtime_root() / "client")
if _client_dir not in sys.path:
    sys.path.append(_client_dir)
import discovery  # noqa: E402
from version import HOST_BUILD, PANEL_BUILD  # noqa: E402
server_identity = discovery.ServerIdentity.load(DATA_DIR)

# Store connected devices (runtime overlay on persisted records)
connected_devices: Dict[str, dict] = {}


def _load_saved_devices() -> None:
    for saved_id, saved_device in app_store.devices().items():
        if saved_id in connected_devices or not isinstance(saved_device, dict):
            continue
        connected_devices[saved_id] = {
            **saved_device,
            "is_online": False,
            "in_session": False,
        }


def _sync_store() -> None:
    app_store.sync()
    _load_saved_devices()


_load_saved_devices()
latest_screenshots: Dict[str, dict] = {}
file_transfers: Dict[str, dict] = {}
audit_events = []
BASE_DIR = runtime_root()
DASHBOARD_DIR = BASE_DIR / "frontend"
ASSETS_DIR = DASHBOARD_DIR / "assets"

if ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")


class FileUploadPayload(BaseModel):
    """Payload for uploading a file to an authorized remote device."""

    filename: str = Field(..., min_length=1, max_length=255)
    content_base64: str = Field(..., min_length=1)


def _authorization_token(authorization: Optional[str]) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing authorization token")
    return authorization.replace('Bearer ', '')


def _current_user_payload(authorization: Optional[str]) -> dict:
    try:
        payload = security_manager.verify_token(_authorization_token(authorization))
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))

    if payload.get('type') != 'access':
        raise HTTPException(status_code=403, detail="Access token required")
    if not _known_user(payload.get('sub')):
        raise HTTPException(status_code=401, detail="Invalid token")
    return payload


def _known_user(user_id: Optional[str]) -> bool:
    if security_manager.user_by_id(user_id) is not None:
        return True
    _sync_store()
    return security_manager.user_by_id(user_id) is not None


def _current_user_id(authorization: Optional[str]) -> str:
    return _current_user_payload(authorization)['sub']


def _current_user(authorization: Optional[str]) -> dict:
    user_id = _current_user_id(authorization)
    user = security_manager.user_by_id(user_id)
    if user is None:
        _sync_store()
        user = security_manager.user_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    security_manager.ensure_roles()
    return user


def _require_admin(authorization: Optional[str]) -> dict:
    user = _current_user(authorization)
    if security_manager.user_role(user) != "admin":
        raise HTTPException(status_code=403, detail="Solo el administrador puede hacer esto.")
    return user


async def _auth_fields(request: Request, **query_values) -> dict:
    """Accept login data from JSON or from the query string used by older panels."""
    payload = {}
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            loaded = await request.json()
        except Exception:
            loaded = {}
        if isinstance(loaded, dict):
            payload = loaded
    values = {}
    for key, query_value in query_values.items():
        raw = payload.get(key, query_value)
        values[key] = raw.strip() if isinstance(raw, str) else raw
    return values


def _device_from_token(authorization: Optional[str]) -> tuple[str, dict]:
    try:
        payload = security_manager.verify_token(_authorization_token(authorization))
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    device_id = payload.get("sub") or ""
    if payload.get("type") != "device":
        raise HTTPException(status_code=403, detail="Device token required")
    if device_id not in connected_devices:
        _sync_store()
    device = connected_devices.get(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device_id, device


_update_cache: dict = {}


def _host_update_package(request: Request, device_id: str, device: dict) -> tuple[bytes, str]:
    """Installer for this device, rebuilt when the host build or panel address changes."""
    import hashlib

    agent_exe = windows_agent_exe()
    if agent_exe is None:
        raise HTTPException(status_code=404, detail="No esta el host de Windows.")
    config = _host_config_payload(request, device_id, device)
    key = (HOST_BUILD, config["server_url"], str(agent_exe.stat().st_mtime_ns))
    cached = _update_cache.get(device_id)
    if cached and cached[0] == key:
        return cached[1], cached[2]
    package = build_host_installer_exe(agent_exe, config)
    digest = hashlib.sha256(package).hexdigest()
    _update_cache[device_id] = (key, package, digest)
    return package, digest


@app.get("/api/host/update")
async def host_update_offer(request: Request, authorization: str = Header(None)):
    """Tell a store host which build the panel has and where to download it."""
    device_id, device = _device_from_token(authorization)
    available = windows_agent_exe() is not None
    digest = _host_update_package(request, device_id, device)[1] if available else ""
    return {
        "status": "success",
        "build": HOST_BUILD if available else "",
        "sha256": digest,
        "panel_url": _public_base_url(request),
    }


@app.get("/api/host/update/download")
async def host_update_download(request: Request, authorization: str = Header(None)):
    """Installer that updates this store host to the panel's current build."""
    device_id, device = _device_from_token(authorization)
    package, _ = _host_update_package(request, device_id, device)
    return Response(content=package, media_type="application/octet-stream")


def _require_device_access(device_id: str, authorization: Optional[str]) -> str:
    user_id = _current_user_id(authorization)
    if device_id not in connected_devices:
        _sync_store()
    if device_id not in connected_devices:
        raise HTTPException(status_code=404, detail="Device not found")
    return user_id


def _record_audit(action: str, user_id: str, device_id: Optional[str] = None, details: Optional[dict] = None) -> None:
    audit_events.append({
        "action": action,
        "user_id": user_id,
        "device_id": device_id,
        "details": details or {},
        "timestamp": datetime.now().isoformat(),
    })

    # Keep the in-memory audit list bounded for long-running development sessions.
    del audit_events[:-100]


def _persist_devices() -> None:
    _sync_store()
    serializable = {}
    for device_id, device in connected_devices.items():
        serializable[device_id] = {
            key: value
            for key, value in device.items()
            if key not in {"is_online", "in_session"}
        }
    app_store.data["devices"] = serializable
    app_store.save()


def _url_port(url: str, default: str = "8000") -> str:
    parsed_port = urlparse_port(url)
    return parsed_port or os.getenv("PORT", default)


def urlparse_port(url: str) -> str:
    from urllib.parse import urlparse

    port = urlparse(url).port
    return str(port) if port else ""


def _public_base_url(request: Optional[Request] = None) -> str:
    """Address a store PC should use. Loopback would point the store at itself."""
    configured = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if configured and not is_loopback_url(configured):
        return configured
    if request is not None:
        incoming = str(request.base_url).rstrip("/")
        if not is_loopback_url(incoming):
            return incoming
    port = _url_port(configured or (str(request.base_url) if request is not None else ""))
    scheme = "http"
    if configured.startswith("https://"):
        scheme = "https"
    elif request is not None and request.url.scheme == "https":
        scheme = "https"
    lan_ip = detect_lan_ip()
    if lan_ip:
        return f"{scheme}://{lan_ip}:{port}"
    if configured:
        return configured
    if request is not None:
        return str(request.base_url).rstrip("/")
    return f"http://127.0.0.1:{port}"


def _ws_base_url(request: Optional[Request] = None) -> str:
    http_url = _public_base_url(request)
    if http_url.startswith("https://"):
        return "wss://" + http_url[len("https://"):] + "/ws"
    if http_url.startswith("http://"):
        return "ws://" + http_url[len("http://"):] + "/ws"
    return http_url.rstrip("/") + "/ws"


def _store_ws_urls(request: Optional[Request] = None) -> list[str]:
    """Addresses the generated store installer should try, in order."""
    urls: list[str] = []

    def add(url: str) -> None:
        cleaned = (url or "").rstrip("/")
        if cleaned and cleaned not in urls:
            urls.append(cleaned)

    add(_ws_base_url(request))
    public = _public_base_url(request)
    port = _url_port(public)
    scheme_ws = "wss" if public.startswith("https://") else "ws"
    # Keep local addresses as fallback when the public tunnel is down
    # and the store is on the same network.
    lan_port = os.getenv("PORT", port or "8000")
    for ip in _cached_lan_ips():
        add(f"ws://{ip}:{lan_port}/ws")
    try:
        import socket

        hostname = socket.gethostname().strip()
    except OSError:
        hostname = ""
    if hostname and hostname.lower() not in {"localhost"}:
        add(f"ws://{hostname}:{lan_port}/ws")
    add(f"ws://127.0.0.1:{lan_port}/ws")
    return urls


_lan_cache: dict = {"at": 0.0, "source": None, "ips": []}


def _cached_lan_ips() -> list[str]:
    """Listing adapters runs ipconfig on Windows; reuse the answer briefly."""
    now = time.monotonic()
    if _lan_cache["source"] is not list_lan_ips or now - _lan_cache["at"] > 60:
        _lan_cache.update(at=now, source=list_lan_ips, ips=list(list_lan_ips()))
    return list(_lan_cache["ips"])


def _server_name() -> str:
    import socket

    try:
        return socket.gethostname().strip()
    except OSError:
        return ""


def _firewall_status() -> dict:
    path = user_data_dir().parent / "firewall.json"
    if not path.is_file():
        return {"allowed": None, "detail": ""}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"allowed": None, "detail": ""}
    if not isinstance(payload, dict):
        return {"allowed": None, "detail": ""}
    return {
        "allowed": payload.get("allowed"),
        "detail": payload.get("detail") or "",
    }


def _device_payload(device_id: str, device: dict) -> dict:
    is_online = device_id in connection_manager.active_connections
    connection_error = device.get("connection_error")
    if not is_online and not device.get("last_seen"):
        connection_error = connection_error or "Fallo de conexion"
    elif not is_online and device.get("last_seen"):
        connection_error = connection_error or "Fallo de conexion"
    else:
        connection_error = None

    return {
        "device_id": device_id,
        "device_name": device.get("device_name") or device_id,
        "os": device.get("os") or "Windows",
        "user_id": device.get("user_id"),
        "is_online": is_online,
        "in_session": connection_manager.viewer_count(device_id) > 0,
        "created_at": device.get("created_at"),
        "last_seen": device.get("last_seen"),
        "last_accessed": device.get("last_accessed"),
        "connection_error": connection_error,
        "install_code": device.get("install_code"),
    }


# ===== HEALTH CHECK =====
@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "timestamp": datetime.now().isoformat(),
        "connected_devices": len(connected_devices),
        "version": "1.0.0",
        "build": PANEL_BUILD,
    }


@app.get("/api/connect-info")
async def connect_info(request: Request):
    """Tell the panel which address store computers should use."""
    port = os.getenv("PORT", "8000")
    store_url = _public_base_url(request)
    panel_url = f"http://127.0.0.1:{_url_port(store_url, port)}"
    if request is not None and not is_loopback_url(str(request.base_url)):
        panel_url = str(request.base_url).rstrip("/")
    firewall = _firewall_status()
    public_url = (os.getenv("PUBLIC_URL") or "").rstrip("/")
    if (not public_url or is_loopback_url(public_url)) and request is not None:
        incoming = str(request.base_url).rstrip("/")
        if incoming.startswith("https://") and not is_loopback_url(incoming):
            public_url = incoming
    remote_ready = bool(public_url) and not is_loopback_url(public_url) and public_url.startswith("https://")
    return {
        "status": "success",
        "panel_url": panel_url,
        "store_url": store_url,
        "public_url": public_url if remote_ready else "",
        "ws_url": _ws_base_url(request),
        "ws_urls": _store_ws_urls(request),
        "same_network": not remote_ready,
        "remote_ready": remote_ready,
        "server_name": _server_name(),
        "server_code": server_identity.code,
        "firewall_allowed": firewall["allowed"],
        "firewall_detail": firewall["detail"],
    }


# ===== DASHBOARD =====
@app.get("/")
async def dashboard_home():
    """Serve the web dashboard."""
    index_file = DASHBOARD_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Dashboard frontend not found")
    return FileResponse(index_file)


@app.get("/dashboard")
async def dashboard():
    """Serve the web dashboard from a dedicated route."""
    return await dashboard_home()


@app.get("/session")
async def remote_session():
    """Serve the remote session viewer shell."""
    session_file = DASHBOARD_DIR / "session.html"
    if not session_file.exists():
        raise HTTPException(status_code=404, detail="Session frontend not found")
    return FileResponse(session_file)


# ===== AUTHENTICATION ENDPOINTS =====
@app.get("/api/auth/status")
async def auth_status():
    """Tell the panel whether the first administrator still has to be created."""
    _sync_store()
    security_manager.ensure_roles()
    return {
        "status": "success",
        "needs_setup": len(security_manager.users) == 0,
        "has_users": len(security_manager.users) > 0,
    }


@app.post("/api/auth/register")
async def register(
    request: Request,
    username: str = "",
    email: str = "",
    password: str = "",
):
    """Create the first administrator of this panel."""
    try:
        _sync_store()
        security_manager.ensure_roles()
        fields = await _auth_fields(request, username=username, email=email, password=password)
        if security_manager.users:
            raise HTTPException(
                status_code=403,
                detail="El administrador crea los visores. Pide tu usuario para entrar.",
            )
        user = security_manager.register_user(
            fields.get("username") or "",
            fields.get("email") or "",
            fields.get("password") or "",
            role="admin",
        )
        return {
            "status": "success",
            "message": "Administrador creado.",
            "user_id": user['id'],
            "username": user['username'],
            "role": "admin",
        }
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/auth/login")
async def login(
    request: Request,
    username: str = "",
    password: str = "",
    totp_code: str = None,
):
    """Login user"""
    try:
        _sync_store()
        fields = await _auth_fields(
            request,
            username=username,
            password=password,
            totp_code=totp_code,
        )
        if not fields.get("username") or not fields.get("password"):
            raise HTTPException(status_code=400, detail="Escribe usuario y contrasena.")
        user, tokens = security_manager.login_user(
            fields.get("username") or "",
            fields.get("password") or "",
            fields.get("totp_code") or None,
        )
        public = security_manager.public_user(user)
        return {
            "status": "success",
            "message": "Sesion iniciada.",
            "access_token": tokens['access_token'],
            "refresh_token": tokens['refresh_token'],
            "user": public,
        }
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))


@app.post("/api/auth/enable-2fa")
async def enable_2fa(user_id: str):
    """Enable 2FA for user"""
    try:
        secret, qr_code = security_manager.enable_2fa(user_id)
        return {
            "status": "success",
            "message": "2FA enabled",
            "secret": secret,
            "qr_code": qr_code
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/auth/confirm-2fa")
async def confirm_2fa(user_id: str, totp_code: str):
    """Confirm 2FA setup"""
    try:
        security_manager.confirm_2fa(user_id, totp_code)
        return {
            "status": "success",
            "message": "2FA confirmed successfully"
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ===== DEVICE ENDPOINTS =====
@app.post("/api/devices/register")
async def register_device(device_name: str, os: str, authorization: str = Header(None)):
    """Register a new device"""
    try:
        user_id = _require_admin(authorization)["id"]
        device_name = device_name.strip()
        if not device_name:
            raise HTTPException(status_code=400, detail="Escribe el nombre de la sucursal.")
        
        device_id = f"device_{secrets.token_hex(4)}"
        device_token = security_manager.create_device_token(device_id, user_id)
        install_code = secrets.token_urlsafe(12)
        
        connected_devices[device_id] = {
            "device_name": device_name,
            "os": os,
            "user_id": user_id,
            "is_online": False,
            "created_at": datetime.now().isoformat(),
            "last_seen": None,
            "last_accessed": None,
            "connection_error": "Fallo de conexion",
            "install_code": install_code,
        }

        app_store.install_codes()[install_code] = {
            "device_id": device_id,
            "user_id": user_id,
            "created_at": datetime.now().isoformat(),
        }
        _persist_devices()
        
        logger.info(f"Device registered: {device_id}")
        _record_audit("device_registered", user_id, device_id, {"device_name": device_name, "os": os})
        
        return {
            "status": "success",
            "device_id": device_id,
            "device_token": device_token,
            "install_code": install_code,
            "message": "Device registered successfully"
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error registering device: {e}")
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/devices")
async def list_devices(authorization: str = Header(None)):
    """List all devices"""
    try:
        _current_user_id(authorization)
        _sync_store()
        
        devices = [
            _device_payload(dev_id, device_info)
            for dev_id, device_info in connected_devices.items()
        ]
        devices.sort(
            key=lambda item: (item.get("device_name") or "").lower()
        )
        
        return {
            "status": "success",
            "devices": devices,
            "total": len(devices)
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing devices: {e}")
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/devices/{device_id}/status")
async def device_status(device_id: str, authorization: str = Header(None)):
    """Get device status"""
    try:
        _require_device_access(device_id, authorization)
        
        device = connected_devices[device_id]
        
        return {
            "status": "success",
            "device_id": device_id,
            "device_name": device['device_name'],
            "os": device['os'],
            "is_online": device_id in connection_manager.active_connections,
            "created_at": device['created_at'],
            "last_seen": device['last_seen']
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting device status: {e}")
        raise HTTPException(status_code=400, detail=str(e))


# ===== WEBSOCKET ENDPOINT =====
@app.websocket("/ws/{device_id}")
async def websocket_endpoint(websocket: WebSocket, device_id: str, token: Optional[str] = None):
    """
    WebSocket endpoint for device communication
    Handles real-time communication between control panel and devices
    """
    try:
        # Verify device exists
        if device_id not in connected_devices:
            _sync_store()
        if device_id not in connected_devices:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        try:
            device_payload = security_manager.verify_token(token or "")
            if device_payload.get('type') != 'device' or device_payload.get('sub') != device_id:
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                return
        except ValueError:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        
        # Accept connection
        await connection_manager.connect(websocket, device_id)
        connected_devices[device_id]['is_online'] = True
        connected_devices[device_id]['last_seen'] = datetime.now().isoformat()
        connected_devices[device_id]['connection_error'] = None
        _persist_devices()
        
        logger.info(f"Device connected: {device_id}")
        
        if connection_manager.viewer_count(device_id) > 0:
            await connection_manager.send_to(device_id, {
                "type": "start_stream",
                "quality": 55,
                "timestamp": datetime.now().isoformat()
            })
        
        # Handle incoming messages
        while True:
            try:
                data = await websocket.receive_json()
                
                # Process message based on type
                if data.get('type') == 'screen_capture':
                    latest_screenshots[device_id] = {
                        "device_id": device_id,
                        "image": data.get('image'),
                        "width": data.get('width'),
                        "height": data.get('height'),
                        "timestamp": data.get('timestamp') or datetime.now().isoformat()
                    }
                    await connection_manager.send_to_viewers(device_id, {
                        "type": "screen_capture",
                        "image": data.get('image'),
                        "width": data.get('width'),
                        "height": data.get('height'),
                        "timestamp": latest_screenshots[device_id]["timestamp"],
                    })
                
                elif data.get('type') == 'command_response':
                    await connection_manager.send_to_viewers(device_id, data)
                
                elif data.get('type') == 'chat':
                    await connection_manager.send_to_viewers(device_id, data)
                
                elif data.get('type') == 'file_transfer':
                    file_id = data.get('file_id') or data.get('upload_id')
                    if file_id:
                        file_transfers[file_id] = {
                            **data,
                            "device_id": device_id,
                            "received_at": datetime.now().isoformat()
                        }
                    await connection_manager.send_to_viewers(device_id, data)

                elif data.get('type') == 'heartbeat':
                    connected_devices[device_id]['last_seen'] = datetime.now().isoformat()
                    connected_devices[device_id]['connection_error'] = None
                
                elif data.get('type') == 'agent_error':
                    connected_devices[device_id]['connection_error'] = data.get('error') or 'Fallo de conexion'
                    await connection_manager.send_to_viewers(device_id, data)
                
                logger.debug(f"Message from {device_id}: {data.get('type')}")
                
            except json.JSONDecodeError:
                logger.error("Invalid JSON received")
                continue
    
    except WebSocketDisconnect:
        if not connection_manager.disconnect(device_id, websocket):
            return
        if device_id in connected_devices:
            connected_devices[device_id]['is_online'] = False
            connected_devices[device_id]['last_seen'] = datetime.now().isoformat()
            connected_devices[device_id]['connection_error'] = "Fallo de conexion"
            _persist_devices()
        
        logger.info(f"Device disconnected: {device_id}")
        await connection_manager.send_to_viewers(device_id, {
            "type": "device_offline",
            "device_id": device_id,
            "timestamp": datetime.now().isoformat()
        })
    
    except Exception as e:
        logger.error(f"WebSocket error for {device_id}: {e}")
        if not connection_manager.disconnect(device_id, websocket):
            return
        if device_id in connected_devices:
            connected_devices[device_id]['is_online'] = False
            connected_devices[device_id]['connection_error'] = "Fallo de conexion"
            _persist_devices()


@app.websocket("/ws/session/{device_id}")
async def session_viewer_socket(websocket: WebSocket, device_id: str, token: Optional[str] = None):
    """WebSocket for an authorized operator viewing a store computer."""
    try:
        payload = security_manager.verify_token(token or "")
        if payload.get("type") != "access":
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        user_id = payload.get("sub")
        if device_id not in connected_devices:
            _sync_store()
        if not _known_user(user_id) or device_id not in connected_devices:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
    except ValueError:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await connection_manager.add_viewer(websocket, device_id)
    connected_devices[device_id]["last_accessed"] = datetime.now().isoformat()
    connected_devices[device_id]["in_session"] = True
    _persist_devices()
    _record_audit("session_started", user_id, device_id)

    if device_id in connection_manager.active_connections:
        await connection_manager.send_to(device_id, {
            "type": "start_stream",
            "quality": 55,
            "timestamp": datetime.now().isoformat()
        })

    latest = latest_screenshots.get(device_id)
    if latest:
        await websocket.send_json({
            "type": "screen_capture",
            "image": latest.get("image"),
            "width": latest.get("width"),
            "height": latest.get("height"),
            "timestamp": latest.get("timestamp"),
        })

    try:
        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")
            if msg_type == "input" and data.get("event"):
                await connection_manager.send_to(device_id, _input_forward(data))
            elif msg_type == "screenshot":
                await connection_manager.send_to(device_id, {
                    "type": "screenshot",
                    "request_id": data.get("request_id") or secrets.token_hex(8),
                })
            elif msg_type == "chat":
                await connection_manager.send_to(device_id, data)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.error(f"Viewer socket error for {device_id}: {exc}")
    finally:
        remaining = connection_manager.remove_viewer(websocket, device_id)
        if remaining == 0:
            connected_devices[device_id]["in_session"] = False
            await connection_manager.send_to(device_id, {"type": "stop_stream"})
            _persist_devices()


class InputPayload(BaseModel):
    event: str = Field(..., min_length=1, max_length=40)
    x: Optional[float] = None
    y: Optional[float] = None
    button: Optional[str] = None
    key: Optional[str] = None
    code: Optional[str] = None
    dx: Optional[float] = None
    dy: Optional[float] = None
    alt: Optional[bool] = None
    ctrl: Optional[bool] = None
    meta: Optional[bool] = None
    shift: Optional[bool] = None
    repeat: Optional[bool] = None


def _flag(data: dict, *names: str) -> bool:
    for name in names:
        if data.get(name):
            return True
    return False


def _input_forward(data: dict) -> dict:
    """Keep the browser event and the fields the agent needs to inject it."""
    return {
        "type": "input",
        "event": data.get("event"),
        "x": data.get("x"),
        "y": data.get("y"),
        "button": data.get("button"),
        "key": data.get("key"),
        "code": data.get("code"),
        "dx": data.get("dx"),
        "dy": data.get("dy"),
        "alt": _flag(data, "alt", "altKey"),
        "ctrl": _flag(data, "ctrl", "ctrlKey"),
        "meta": _flag(data, "meta", "metaKey"),
        "shift": _flag(data, "shift", "shiftKey"),
        "repeat": _flag(data, "repeat"),
    }


@app.post("/api/devices/{device_id}/input")
async def send_input_event(
    device_id: str,
    payload: InputPayload,
    authorization: str = Header(None)
):
    """Forward a mouse/keyboard event to an authorized online device."""
    user_id = _require_device_access(device_id, authorization)
    if device_id not in connection_manager.active_connections:
        raise HTTPException(status_code=503, detail="Device is offline")

    body = payload.model_dump() if hasattr(payload, "model_dump") else payload.dict()
    sent = await connection_manager.send_to(device_id, _input_forward(body))
    if not sent:
        raise HTTPException(status_code=503, detail="Unable to reach device")
    _record_audit("input_sent", user_id, device_id, {"event": payload.event})
    return {"status": "success"}


@app.post("/api/devices/{device_id}/access")
async def mark_device_accessed(device_id: str, authorization: str = Header(None)):
    """Record that the operator opened a remote session."""
    _require_device_access(device_id, authorization)
    connected_devices[device_id]["last_accessed"] = datetime.now().isoformat()
    _persist_devices()
    return {"status": "success", "last_accessed": connected_devices[device_id]["last_accessed"]}


@app.get("/api/devices/{device_id}/installer")
async def device_installer(device_id: str, request: Request, authorization: str = Header(None)):
    """Return a copy/paste Always-ON installer command for a store computer."""
    user_id = _require_admin(authorization)["id"]
    _require_device_access(device_id, authorization)
    device = connected_devices[device_id]
    device_token = security_manager.create_device_token(device_id, device.get("user_id") or user_id)
    install_code = device.get("install_code") or secrets.token_urlsafe(12)
    device["install_code"] = install_code
    app_store.install_codes()[install_code] = {
        "device_id": device_id,
        "user_id": user_id,
        "created_at": datetime.now().isoformat(),
    }
    _persist_devices()
    base_url = _public_base_url(request)
    script_url = f"{base_url}/install/windows.ps1?code={install_code}"
    command = (
        f"$installer = \"$env:TEMP\\am-connect-store.ps1\"; "
        f"Invoke-WebRequest -UseBasicParsing -Uri \"{script_url}\" -OutFile $installer; "
        f"powershell -ExecutionPolicy Bypass -File $installer"
    )
    return {
        "status": "success",
        "device_id": device_id,
        "device_name": device.get("device_name"),
        "install_code": install_code,
        "script_url": script_url,
        "command": command,
        "device_token": device_token,
        "ws_url": _ws_base_url(request),
        "api_url": base_url,
        "host_setup_url": f"/api/devices/{device_id}/host-setup",
    }


def _host_config_payload(request: Request, device_id: str, device: dict) -> dict:
    device_token = security_manager.create_device_token(device_id, device["user_id"])
    ws_urls = _store_ws_urls(request)
    return {
        "status": "success",
        "api_url": _public_base_url(request),
        "server_url": ws_urls[0] if ws_urls else _ws_base_url(request),
        "server_urls": ws_urls,
        "device_id": device_id,
        "device_token": device_token,
        "device_name": device.get("device_name") or device_id,
        "server_code": server_identity.code,
    }


@app.get("/install/host-config")
async def install_host_config(request: Request, code: str = Query(...)):
    """Return host settings for a store installer that only has the install code."""
    record = app_store.install_codes().get(code)
    if not record:
        raise HTTPException(status_code=404, detail="Install code not found")
    device_id = record["device_id"]
    device = connected_devices.get(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return _host_config_payload(request, device_id, device)


@app.get("/api/devices/{device_id}/host-setup")
async def download_host_setup(device_id: str, request: Request, authorization: str = Header(None)):
    """Download a RemotePC-style host installer for one registered store computer."""
    _require_admin(authorization)
    _require_device_access(device_id, authorization)
    agent_exe = windows_agent_exe()
    if agent_exe is None:
        raise HTTPException(
            status_code=404,
            detail="No esta el instalador de Windows del host. Usa el zip de AM-CONNECT para Windows.",
        )
    device = connected_devices[device_id]
    package = build_host_installer_exe(agent_exe, _host_config_payload(request, device_id, device))
    filename = f"{safe_package_stem(device.get('device_name') or device_id)}.exe"
    return Response(
        content=package,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/install/windows.ps1")
async def download_windows_installer(request: Request, code: str = Query(...)):
    """Serve a pre-filled PowerShell installer for one registered store computer."""
    record = app_store.install_codes().get(code)
    if not record:
        raise HTTPException(status_code=404, detail="Install code not found")
    device_id = record["device_id"]
    device = connected_devices.get(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    device_token = security_manager.create_device_token(device_id, device["user_id"])
    script = build_windows_installer(
        api_url=_public_base_url(request),
        ws_url=_ws_base_url(request),
        device_id=device_id,
        device_token=device_token,
        device_name=device.get("device_name") or device_id,
        server_code=server_identity.code,
    )
    return PlainTextResponse(script, media_type="text/plain; charset=utf-8")


@app.get("/api/downloads")
async def download_availability():
    return {"status": "success", "agent_exe": windows_agent_exe() is not None}


@app.get("/download/agent.exe")
async def download_agent_exe():
    """Serve the packaged Windows agent when it sits next to this app."""
    agent_exe = windows_agent_exe()
    if agent_exe is not None:
        return FileResponse(
            agent_exe,
            media_type="application/octet-stream",
            filename="AM-CONNECT-Agent.exe",
        )
    searched = ", ".join(str(folder) for folder in agent_search_dirs())
    raise HTTPException(
        status_code=404,
        detail=f"No esta el agente de Windows. Carpetas revisadas: {searched}",
    )


@app.get("/install/agent.py")
async def download_agent_script():
    """Serve the authorized Windows/Linux agent from this same server."""
    agent_file = BASE_DIR / "client" / "agent.py"
    if not agent_file.exists():
        raise HTTPException(status_code=404, detail="Agent script not found")
    return FileResponse(agent_file, media_type="text/x-python", filename="agent.py")


@app.get("/install/remote_input.py")
async def download_remote_input_script():
    """Serve the mouse and keyboard mapper used by the Python agent."""
    script = BASE_DIR / "client" / "remote_input.py"
    if not script.exists():
        raise HTTPException(status_code=404, detail="Remote input script not found")
    return FileResponse(script, media_type="text/x-python", filename="remote_input.py")


@app.get("/install/discovery.py")
async def download_discovery_script():
    """Serve the helper that lets a Python agent find this server again."""
    script = BASE_DIR / "client" / "discovery.py"
    if not script.exists():
        raise HTTPException(status_code=404, detail="Discovery script not found")
    return FileResponse(script, media_type="text/x-python", filename="discovery.py")


@app.get("/api/me")
async def current_user(authorization: str = Header(None)):
    user = _current_user(authorization)
    return {
        "status": "success",
        "user": security_manager.public_user(user),
    }


@app.get("/api/viewers")
async def list_viewers(authorization: str = Header(None)):
    """List viewer accounts created by the administrator."""
    _require_admin(authorization)
    return {"status": "success", "viewers": security_manager.list_viewers()}


@app.post("/api/viewers")
async def create_viewer(
    request: Request,
    username: str = "",
    email: str = "",
    password: str = "",
    authorization: str = Header(None),
):
    """Create a viewer who can enter the panel and see the store computers."""
    _require_admin(authorization)
    try:
        fields = await _auth_fields(request, username=username, email=email, password=password)
        user = security_manager.register_user(
            fields.get("username") or "",
            fields.get("email") or "",
            fields.get("password") or "",
            role="viewer",
        )
        return {
            "status": "success",
            "message": "Visor creado. Ya puede entrar con su usuario.",
            "viewer": security_manager.public_user(user),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/auth/refresh")
async def refresh_session(refresh_token: str):
    try:
        payload = security_manager.verify_token(refresh_token)
        if payload.get("type") != "refresh":
            raise ValueError("Refresh token required")
        if not _known_user(payload.get("sub")):
            raise ValueError("Invalid token")
        access_token = security_manager.create_access_token(payload["sub"])
        return {"status": "success", "access_token": access_token}
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


# ===== COMMAND EXECUTION =====
@app.post("/api/devices/{device_id}/command")
async def execute_command(device_id: str, command: str, authorization: str = Header(None)):
    """Execute command on remote device"""
    try:
        user_id = _require_device_access(device_id, authorization)
        
        if device_id not in connection_manager.active_connections:
            raise HTTPException(status_code=503, detail="Device is offline")
        
        command_id = f"cmd_{int(datetime.now().timestamp())}" 
        
        # Send command to device
        await connection_manager.send_to(device_id, {
            "type": "execute_command",
            "command": command,
            "command_id": command_id
        })
        _record_audit("command_requested", user_id, device_id, {"command_id": command_id})
        
        return {
            "status": "success",
            "message": "Command sent to device",
            "command_id": command_id,
            "device_id": device_id
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error executing command: {e}")
        raise HTTPException(status_code=400, detail=str(e))


# ===== SCREEN VIEWER =====
@app.post("/api/devices/{device_id}/screenshot")
async def request_screenshot(device_id: str, authorization: str = Header(None)):
    """Request a fresh screenshot from an authorized online device."""
    user_id = _require_device_access(device_id, authorization)

    if device_id not in connection_manager.active_connections:
        raise HTTPException(status_code=503, detail="Device is offline")

    request_id = f"shot_{secrets.token_hex(8)}"
    sent = await connection_manager.send_to(device_id, {
        "type": "screenshot",
        "request_id": request_id,
        "timestamp": datetime.now().isoformat()
    })

    if not sent:
        raise HTTPException(status_code=503, detail="Unable to reach device")

    _record_audit("screenshot_requested", user_id, device_id, {"request_id": request_id})
    return {
        "status": "success",
        "message": "Screenshot requested",
        "request_id": request_id,
        "device_id": device_id
    }


@app.get("/api/devices/{device_id}/screenshot/latest")
async def latest_screenshot(device_id: str, authorization: str = Header(None)):
    """Return the latest screenshot captured for an authorized device."""
    _require_device_access(device_id, authorization)

    screenshot = latest_screenshots.get(device_id)
    if not screenshot:
        raise HTTPException(status_code=404, detail="No screenshot available yet")

    return {
        "status": "success",
        **screenshot
    }


# ===== FILE TRANSFER =====
@app.post("/api/devices/{device_id}/files/download")
async def request_file_download(device_id: str, filepath: str, authorization: str = Header(None)):
    """Request a file from an authorized online device."""
    user_id = _require_device_access(device_id, authorization)

    if device_id not in connection_manager.active_connections:
        raise HTTPException(status_code=503, detail="Device is offline")

    file_id = f"file_{secrets.token_hex(8)}"
    file_transfers[file_id] = {
        "type": "file_transfer",
        "file_id": file_id,
        "device_id": device_id,
        "filepath": filepath,
        "status": "pending",
        "requested_at": datetime.now().isoformat()
    }

    sent = await connection_manager.send_to(device_id, {
        "type": "file_download",
        "filepath": filepath,
        "file_id": file_id
    })

    if not sent:
        file_transfers[file_id]["status"] = "error"
        file_transfers[file_id]["error"] = "Unable to reach device"
        raise HTTPException(status_code=503, detail="Unable to reach device")

    _record_audit("file_download_requested", user_id, device_id, {"file_id": file_id, "filepath": filepath})
    return {
        "status": "pending",
        "message": "File download requested",
        "file_id": file_id,
        "device_id": device_id
    }


@app.post("/api/devices/{device_id}/files/upload")
async def request_file_upload(
    device_id: str,
    payload: FileUploadPayload = Body(...),
    authorization: str = Header(None)
):
    """Upload a file to the authorized device's configured AM-CONNECT uploads folder."""
    user_id = _require_device_access(device_id, authorization)

    if device_id not in connection_manager.active_connections:
        raise HTTPException(status_code=503, detail="Device is offline")

    try:
        base64.b64decode(payload.content_base64.encode(), validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="content_base64 must be valid base64")

    safe_filename = Path(payload.filename).name
    if not safe_filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    upload_id = f"upload_{secrets.token_hex(8)}"
    file_transfers[upload_id] = {
        "type": "file_upload",
        "upload_id": upload_id,
        "device_id": device_id,
        "filename": safe_filename,
        "status": "pending",
        "requested_at": datetime.now().isoformat()
    }

    sent = await connection_manager.send_to(device_id, {
        "type": "file_upload",
        "upload_id": upload_id,
        "filename": safe_filename,
        "content": payload.content_base64
    })

    if not sent:
        file_transfers[upload_id]["status"] = "error"
        file_transfers[upload_id]["error"] = "Unable to reach device"
        raise HTTPException(status_code=503, detail="Unable to reach device")

    _record_audit("file_upload_requested", user_id, device_id, {"upload_id": upload_id, "filename": safe_filename})
    return {
        "status": "pending",
        "message": "File upload requested",
        "upload_id": upload_id,
        "device_id": device_id
    }


@app.get("/api/files/{file_id}")
async def file_transfer_status(file_id: str, authorization: str = Header(None)):
    """Return file transfer status and content when available."""
    user_id = _current_user_id(authorization)
    transfer = file_transfers.get(file_id)
    if not transfer:
        raise HTTPException(status_code=404, detail="File transfer not found")

    device_id = transfer.get("device_id")
    if device_id not in connected_devices:
        raise HTTPException(status_code=403, detail="File transfer is not assigned to this user")
    _require_device_access(device_id, authorization)

    return {
        "status": "success",
        "transfer": transfer
    }


# ===== ADMIN PANEL DATA =====
@app.get("/api/admin/summary")
async def admin_summary(authorization: str = Header(None)):
    """Return authorized dashboard metrics for the current user."""
    user_id = _current_user_id(authorization)
    user_devices = dict(connected_devices)
    online_devices = [dev_id for dev_id in user_devices if dev_id in connection_manager.active_connections]
    user_events = [event for event in audit_events if event["user_id"] == user_id][-20:]
    user_transfers = [
        transfer
        for transfer in file_transfers.values()
        if transfer.get("device_id") in user_devices
    ]

    return {
        "status": "success",
        "summary": {
            "total_devices": len(user_devices),
            "online_devices": len(online_devices),
            "offline_devices": len(user_devices) - len(online_devices),
            "stored_screenshots": len([dev_id for dev_id in user_devices if dev_id in latest_screenshots]),
            "file_transfers": len(user_transfers),
            "recent_events": list(reversed(user_events))
        }
    }


# ===== ERROR HANDLERS =====
@app.exception_handler(HTTPException)
async def http_exception_handler(request, exc):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "status": "error",
            "message": exc.detail,
            "timestamp": datetime.now().isoformat()
        }
    )


if __name__ == "__main__":
    import sys as _sys

    host = os.getenv('HOST', '0.0.0.0')
    port = int(os.getenv('PORT', 8000))
    use_ssl = os.getenv('USE_SSL', 'false').lower() == 'true'
    
    ssl_keyfile = None
    ssl_certfile = None
    
    if use_ssl:
        ssl_keyfile = os.getenv('SSL_KEY', 'certs/key.pem')
        ssl_certfile = os.getenv('SSL_CERT', 'certs/cert.pem')
        
        if not Path(ssl_certfile).exists() or not Path(ssl_keyfile).exists():
            logger.warning(f"SSL certificates not found at {ssl_certfile} and {ssl_keyfile}")
            logger.warning("Run 'python generate_certs.py' to generate them")
            use_ssl = False
    
    scheme = "https" if use_ssl else "http"
    logger.info(f"Starting AM-CONNECT Server on {host}:{port}")
    logger.info(f"SSL/TLS: {'Enabled' if use_ssl else 'Disabled'}")
    logger.info(f"Dashboard: {scheme}://127.0.0.1:{port}")
    logger.info(f"Tiendas en esta red: {_public_base_url()}")
    if use_ssl:
        logger.warning("El panel usa HTTPS. Abre la direccion https, o pon USE_SSL=false para http://127.0.0.1:%s", port)
    
    uvicorn.run(
        app,
        host=host,
        port=port,
        ssl_keyfile=ssl_keyfile if use_ssl else None,
        ssl_certfile=ssl_certfile if use_ssl else None,
        log_level="info"
    )
