#!/usr/bin/env python3
"""
AM-CONNECT Client Agent - authorized remote device client
Connects to server and executes commands, captures screen, transfers files, etc.
"""

import os
import sys
import json
import asyncio
import logging
import base64
import subprocess
import platform
import time
from datetime import datetime
from pathlib import Path
from typing import Dict

import aiohttp
import psutil
import mss
from PIL import Image
from io import BytesIO
import ssl
from urllib.parse import quote

from dotenv import load_dotenv

from remote_input import RemoteInput

try:
    import discovery
except ImportError:
    discovery = None

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


class RemoteAgent:
    """
    Remote device agent
    Handles communication with server and executes remote commands
    """
    
    def __init__(
        self,
        server_url: str,
        device_id: str,
        device_name: str,
        device_token: str
    ):
        """
        Initialize remote agent
        
        Args:
            server_url: Server WebSocket URL
            device_id: Device identifier
            device_name: Device name
            device_token: Device authentication token
        """
        self.server_url = server_url
        self.server_urls = candidate_server_urls(server_url)
        self.device_id = device_id
        self.device_name = device_name
        self.device_token = device_token
        self.server_code = os.getenv("SERVER_CODE", "").strip()
        self._discovered_at = 0.0
        remembered = load_last_server(device_id) if self.server_code else ""
        if remembered:
            self._prefer(remembered)
        
        self.websocket = None
        self.connected = False
        self.reconnect_attempts = 0
        self.max_reconnect_attempts = 10
        self.reconnect_delay = 5  # seconds
        self.streaming = False
        self.stream_quality = 55
        self._session = None
        self._stream_task = None
        self._heartbeat_task = None
        self._mouse = None
        self._keyboard = None
        self._input = None
        self._input_ready = False
        self._input_warned = False
        self._monitor = None
        self._init_input()

    def _init_input(self) -> None:
        try:
            from pynput.keyboard import Controller as KeyboardController
            from pynput.keyboard import Key
            from pynput.mouse import Button
            from pynput.mouse import Controller as MouseController

            self._mouse = MouseController()
            self._keyboard = KeyboardController()
            buttons = {
                "left": Button.left,
                "right": Button.right,
                "middle": Button.middle,
            }

            def key_for(kind: str, value: str):
                if kind == "special":
                    return getattr(Key, value)
                return value

            def button_for(name: str):
                return buttons.get((name or "left").lower(), Button.left)

            self._input = RemoteInput(self._mouse, self._keyboard, key_for, button_for)
            self._input_ready = True
            self._refresh_monitor()
        except Exception as exc:
            logger.warning(f"Remote input unavailable: {exc}")
            self._input_ready = False

    def _refresh_monitor(self) -> None:
        try:
            with mss.mss() as sct:
                self._monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        except Exception as exc:
            logger.debug(f"Monitor size unavailable: {exc}")
    
    def _prefer(self, url: str) -> None:
        url = url.rstrip("/")
        self.server_urls = [url] + [item for item in self.server_urls if item != url]

    async def discover_server(self) -> str:
        """Look up the panel's current public address."""
        if not self.server_code or discovery is None:
            return ""
        now = time.monotonic()
        if self._discovered_at and now - self._discovered_at < 20:
            return ""
        self._discovered_at = now
        try:
            found = await asyncio.to_thread(discovery.find_address, self.server_code)
        except Exception as exc:
            logger.warning(f"Server lookup failed: {exc}")
            return ""
        if not found:
            return ""
        url = discovery.websocket_address(found)
        self._prefer(url)
        return url

    async def connect(self) -> bool:
        """
        Connect to server
        
        Returns:
            True if connected successfully
        """
        try:
            # Create SSL context (skip verification for self-signed certs)
            ssl_context = ssl.create_default_context()
            ssl_context.check_hostname = False
            ssl_context.verify_mode = ssl.CERT_NONE
            
            if self._session and not self._session.closed:
                await self._session.close()
            connector = aiohttp.TCPConnector(ssl=ssl_context)
            self._session = aiohttp.ClientSession(connector=connector)
            
            last_error = None
            pending = list(self.server_urls)
            tried: list[str] = []
            looked_up = False
            while pending:
                base = pending.pop(0)
                tried.append(base)
                ws_url = f"{base.rstrip('/')}/{self.device_id}?token={quote(self.device_token, safe='')}"
                logger.info(f"Connecting to {ws_url}")
                write_connection_status(f"Conectando a {base}")
                try:
                    self.websocket = await asyncio.wait_for(
                        self._session.ws_connect(ws_url, heartbeat=20),
                        timeout=12,
                    )
                    self.server_url = base
                    self._prefer(base)
                    if self.server_code:
                        save_last_server(self.device_id, base)
                    self.connected = True
                    self.reconnect_attempts = 0
                    logger.info(f"Connected to server as {self.device_id}")
                    write_connection_status(f"En linea con {base}")
                    await self.send_system_info()
                    return True
                except Exception as exc:
                    last_error = exc
                    logger.error(f"Connection failed for {base}: {exc}")
                    self.connected = False
                    if not looked_up:
                        looked_up = True
                        found = await self.discover_server()
                        if found and found not in tried:
                            pending = [found] + [item for item in pending if item != found]
            if last_error is not None:
                write_connection_status(
                    "No se pudo conectar al panel. "
                    f"Ultimo error: {last_error}. "
                    "Deja AM-CONNECT abierto en la otra PC y permite la conexion en el firewall."
                )
            return False
        
        except Exception as e:
            logger.error(f"Connection failed: {e}")
            self.connected = False
            write_connection_status(f"No se pudo conectar al panel: {e}")
            return False
    
    async def disconnect(self) -> None:
        """
        Disconnect from server
        """
        if self.websocket:
            await self.websocket.close()
            self.connected = False
            logger.info("Disconnected from server")
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None
    
    async def run(self) -> None:
        """
        Main agent loop
        Handles reconnection and message processing
        """
        while True:
            try:
                # Connect if not connected
                if not self.connected:
                    if not await self.connect():
                        self.reconnect_attempts += 1
                        wait_time = self.reconnect_delay * (2 ** min(self.reconnect_attempts, 3))
                        logger.warning(f"Reconnecting in {wait_time} seconds...")
                        await asyncio.sleep(wait_time)
                        continue

                self._stream_task = asyncio.create_task(self._stream_loop())
                self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
                
                # Listen for messages
                async for msg in self.websocket:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        await self._handle_message(json.loads(msg.data))
                    elif msg.type == aiohttp.WSMsgType.ERROR:
                        logger.error(f"WebSocket error: {self.websocket.exception()}")
                        self.connected = False
                        break
                    elif msg.type == aiohttp.WSMsgType.CLOSED:
                        logger.warning("WebSocket closed")
                        self.connected = False
                        break

                self.connected = False
                self._cancel_background_tasks()
            
            except Exception as e:
                logger.error(f"Error in agent loop: {e}")
                self.connected = False
                self._cancel_background_tasks()
                await asyncio.sleep(1)

    def _cancel_background_tasks(self) -> None:
        for task in (self._stream_task, self._heartbeat_task):
            if task is not None:
                task.cancel()
        self._stream_task = None
        self._heartbeat_task = None

    async def _stream_loop(self) -> None:
        while self.connected:
            if self.streaming:
                await self._handle_screenshot({"quality": self.stream_quality})
                await asyncio.sleep(0.45)
            else:
                await asyncio.sleep(0.4)

    async def _heartbeat_loop(self) -> None:
        while self.connected:
            await self.send_message({
                "type": "heartbeat",
                "device_id": self.device_id,
                "timestamp": datetime.now().isoformat(),
            })
            await asyncio.sleep(15)
    
    async def _handle_message(self, message: Dict) -> None:
        """
        Handle incoming message
        
        Args:
            message: Message dictionary
        """
        try:
            msg_type = message.get('type')
            
            if msg_type == 'execute_command':
                await self._handle_command(message)
            elif msg_type == 'file_download':
                await self._handle_file_download(message)
            elif msg_type == 'file_upload':
                await self._handle_file_upload(message)
            elif msg_type == 'screenshot':
                await self._handle_screenshot(message)
            elif msg_type == 'start_stream':
                self.stream_quality = int(message.get('quality') or 55)
                self.streaming = True
                await self._handle_screenshot(message)
            elif msg_type == 'stop_stream':
                self.streaming = False
            elif msg_type == 'input':
                await self._handle_input(message)
            elif msg_type == 'ping':
                await self._handle_ping(message)
            else:
                logger.warning(f"Unknown message type: {msg_type}")
        
        except Exception as e:
            logger.error(f"Error handling message: {e}")
    
    async def _handle_command(self, message: Dict) -> None:
        """
        Execute command and send response
        
        Args:
            message: Command message
        """
        command = message.get('command')
        command_id = message.get('command_id')
        
        logger.info(f"Executing command: {command}")
        
        try:
            # Execute command
            result = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                timeout=30
            )
            
            # Send response
            response = {
                'type': 'command_response',
                'command_id': command_id,
                'status': 'success',
                'output': result.stdout + result.stderr if result.returncode != 0 else result.stdout,
                'return_code': result.returncode,
                'timestamp': datetime.now().isoformat()
            }
            
            await self.send_message(response)
        
        except subprocess.TimeoutExpired:
            await self.send_message({
                'type': 'command_response',
                'command_id': command_id,
                'status': 'error',
                'error': 'Command timeout'
            })
        except Exception as e:
            await self.send_message({
                'type': 'command_response',
                'command_id': command_id,
                'status': 'error',
                'error': str(e)
            })
    
    async def _handle_screenshot(self, message: Dict) -> None:
        """
        Capture and send screenshot
        
        Args:
            message: Screenshot request message
        """
        try:
            # Capture screen
            with mss.mss() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                self._monitor = monitor
                screenshot = sct.grab(monitor)
                
                # Convert to PIL Image
                img = Image.frombytes('RGB', screenshot.size, screenshot.rgb)
                img.thumbnail((1400, 900), Image.LANCZOS)
                
                quality = int(message.get('quality') or self.stream_quality or 80)
                buffer = BytesIO()
                img.save(buffer, format='JPEG', quality=max(35, min(quality, 85)))
                img_base64 = base64.b64encode(buffer.getvalue()).decode()
                
                # Send screenshot
                await self.send_message({
                    'type': 'screen_capture',
                    'image': img_base64,
                    'width': img.width,
                    'height': img.height,
                    'timestamp': datetime.now().isoformat()
                })
                
                logger.debug("Screenshot captured and sent")
        
        except Exception as e:
            logger.error(f"Error capturing screenshot: {e}")
            await self.send_message({
                'type': 'agent_error',
                'error': f'No se pudo capturar pantalla: {e}',
                'timestamp': datetime.now().isoformat()
            })

    async def _handle_input(self, message: Dict) -> None:
        """Inject authorized mouse and keyboard events on this computer."""
        if not self._input_ready or self._input is None:
            if not self._input_warned:
                self._input_warned = True
                logger.warning("Input requested but pynput is not available")
                await self.send_message({
                    'type': 'agent_error',
                    'error': 'Este equipo no puede usar mouse ni teclado. Reinstala el agente.',
                    'timestamp': datetime.now().isoformat()
                })
            return

        try:
            self._input.handle(message, self._monitor)
        except Exception as exc:
            logger.error(f"Error injecting input: {exc}")
    
    async def _handle_file_download(self, message: Dict) -> None:
        """
        Download file from device
        
        Args:
            message: File download request
        """
        filepath = message.get('filepath')
        file_id = message.get('file_id')
        
        try:
            path = Path(filepath)
            if not path.exists():
                raise FileNotFoundError(f"File not found: {filepath}")
            
            # Read and encode file
            with open(path, 'rb') as f:
                content = base64.b64encode(f.read()).decode()
            
            # Send file
            await self.send_message({
                'type': 'file_transfer',
                'file_id': file_id,
                'filename': path.name,
                'content': content,
                'size': path.stat().st_size,
                'status': 'success'
            })
        
        except Exception as e:
            await self.send_message({
                'type': 'file_transfer',
                'file_id': file_id,
                'status': 'error',
                'error': str(e)
            })

    async def _handle_file_upload(self, message: Dict) -> None:
        """
        Save an uploaded file into the configured AM-CONNECT uploads folder.

        The server sends only a filename, not an absolute destination path, so
        uploads cannot overwrite arbitrary files on the remote device.
        """
        upload_id = message.get('upload_id')
        filename = Path(message.get('filename', 'upload.bin')).name
        content = message.get('content', '')
        upload_dir = Path(os.getenv('AM_CONNECT_UPLOAD_DIR', 'client/downloads')).resolve()

        try:
            upload_dir.mkdir(parents=True, exist_ok=True)
            destination = upload_dir / filename
            destination.write_bytes(base64.b64decode(content.encode()))

            await self.send_message({
                'type': 'file_transfer',
                'upload_id': upload_id,
                'filename': filename,
                'saved_path': str(destination),
                'size': destination.stat().st_size,
                'status': 'success',
                'timestamp': datetime.now().isoformat()
            })
        except Exception as e:
            await self.send_message({
                'type': 'file_transfer',
                'upload_id': upload_id,
                'filename': filename,
                'status': 'error',
                'error': str(e),
                'timestamp': datetime.now().isoformat()
            })
    
    async def _handle_ping(self, message: Dict) -> None:
        """
        Respond to ping
        
        Args:
            message: Ping message
        """
        await self.send_message({
            'type': 'pong',
            'timestamp': datetime.now().isoformat()
        })
    
    async def send_message(self, message: Dict) -> None:
        """
        Send message to server
        
        Args:
            message: Message dictionary
        """
        if not self.connected or not self.websocket:
            logger.warning("Not connected to server")
            return
        
        try:
            await self.websocket.send_json(message)
        except Exception as e:
            logger.error(f"Error sending message: {e}")
            self.connected = False
            if self.websocket and not self.websocket.closed:
                await self.websocket.close()
    
    async def send_system_info(self) -> None:
        """
        Send system information to server
        """
        try:
            system_info = {
                'type': 'system_info',
                'device_id': self.device_id,
                'device_name': self.device_name,
                'os': platform.system(),
                'os_version': platform.version(),
                'platform': platform.platform(),
                'processor': platform.processor(),
                'cpu_cores': psutil.cpu_count(),
                'total_ram_gb': round(psutil.virtual_memory().total / (1024 ** 3), 2),
                'username': os.getenv('USERNAME', 'unknown'),
                'hostname': platform.node(),
                'timestamp': datetime.now().isoformat()
            }
            
            await self.send_message(system_info)
        
        except Exception as e:
            logger.error(f"Error sending system info: {e}")


def candidate_server_urls(server_url: str) -> list[str]:
    urls: list[str] = []
    for raw in [server_url, *(os.getenv("SERVER_URLS") or "").split(",")]:
        cleaned = (raw or "").strip().rstrip("/")
        if cleaned and cleaned not in urls:
            urls.append(cleaned)
    return urls or ["ws://127.0.0.1:8000/ws"]


def status_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AM-CONNECT"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        return Path("agent-status.txt")
    return base / "agent-status.txt"


def _last_server_path() -> Path:
    return status_path().with_name("agent-server.json")


def load_last_server(device_id: str) -> str:
    try:
        saved = json.loads(_last_server_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(saved, dict) or saved.get("device_id") != device_id:
        return ""
    url = saved.get("url")
    return url if isinstance(url, str) and url.startswith(("ws://", "wss://")) else ""


def save_last_server(device_id: str, url: str) -> None:
    try:
        _last_server_path().write_text(json.dumps({"device_id": device_id, "url": url}), encoding="utf-8")
    except OSError:
        return


def write_connection_status(text: str) -> None:
    try:
        status_path().write_text(text.strip() + "\n", encoding="utf-8")
    except OSError:
        return


async def main():
    """
    Main entry point
    """
    # Get configuration from environment
    server_url = os.getenv('SERVER_URL', 'ws://127.0.0.1:8000/ws')
    device_id = os.getenv('DEVICE_ID', 'device_001')
    device_name = os.getenv('DEVICE_NAME', platform.node())
    device_token = os.getenv('DEVICE_TOKEN', '')
    
    if not device_token:
        logger.error("DEVICE_TOKEN not set in environment")
        sys.exit(1)
    
    # Initialize and run agent
    agent = RemoteAgent(server_url, device_id, device_name, device_token)
    
    logger.info(f"Starting AM-CONNECT Agent")
    logger.info(f"  Device ID: {device_id}")
    logger.info(f"  Device Name: {device_name}")
    logger.info(f"  Server: {server_url}")
    
    try:
        await agent.run()
    except KeyboardInterrupt:
        logger.info("Agent stopped by user")
        await agent.disconnect()


if __name__ == '__main__':
    asyncio.run(main())
