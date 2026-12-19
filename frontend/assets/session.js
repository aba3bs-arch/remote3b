const params = new URLSearchParams(window.location.search);
const auth = window.AMConnectAuth;
const API_BASE_URL = (window.AM_CONNECT_CONFIG?.apiBaseUrl || "").replace(/\/$/, "");
const deviceId = params.get("device");
const deviceName = params.get("name") || params.get("device") || "Equipo conectado";
const initialPanel = params.get("panel");

const toolbar = document.querySelector("#operatorToolbar");
const collapseButton = document.querySelector("#collapseButton");
const restoreTab = document.querySelector("#restoreTab");
const deviceButton = document.querySelector("#deviceButton");
const deviceMenu = document.querySelector("#deviceMenu");
const deviceNameLabel = document.querySelector("#deviceName");
const remoteTabTitle = document.querySelector("#remoteTabTitle");
const remotePlaceholder = document.querySelector("#remotePlaceholder");
const screenImage = document.querySelector("#screenImage");
const screenStatus = document.querySelector("#screenStatus");
const refreshScreenButton = document.querySelector("#refreshScreenButton");
const liveToggleButton = document.querySelector("#liveToggleButton");
const filePanelButton = document.querySelector("#filePanelButton");
const adminPanelButton = document.querySelector("#adminPanelButton");
const keyboardToggleButton = document.querySelector("#keyboardToggleButton");
const filePanel = document.querySelector("#filePanel");
const adminPanel = document.querySelector("#adminPanel");
const downloadPathInput = document.querySelector("#downloadPathInput");
const downloadFileButton = document.querySelector("#downloadFileButton");
const uploadFileInput = document.querySelector("#uploadFileInput");
const uploadFileButton = document.querySelector("#uploadFileButton");
const fileTransferStatus = document.querySelector("#fileTransferStatus");
const sessionAdminTotal = document.querySelector("#sessionAdminTotal");
const sessionAdminOnline = document.querySelector("#sessionAdminOnline");
const sessionAdminScreens = document.querySelector("#sessionAdminScreens");
const sessionAdminTransfers = document.querySelector("#sessionAdminTransfers");
const sessionAuditEvents = document.querySelector("#sessionAuditEvents");

let liveInterval = null;
let lastScreenshotTimestamp = null;
let sessionSocket = null;
let controlEnabled = true;
let pointerOnScreen = false;
let heldButton = null;
let lastPoint = { x: 0.5, y: 0.5 };
let moveTimer = null;
let pendingMove = null;
const heldLocalKeys = new Set();

deviceNameLabel.textContent = deviceName;
remoteTabTitle.textContent = deviceName;

function authHeaders() {
  const token = auth.getAccessToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

function sessionSocketUrl() {
  const token = auth.getAccessToken();
  const apiBase = API_BASE_URL || window.location.origin;
  const wsBase = apiBase.replace(/^http/, "ws");
  return `${wsBase}/ws/session/${encodeURIComponent(deviceId)}?token=${encodeURIComponent(token)}`;
}

function imageContentRect(image) {
  const rect = image.getBoundingClientRect();
  const naturalW = image.naturalWidth;
  const naturalH = image.naturalHeight;
  if (!naturalW || !naturalH || !rect.width || !rect.height) {
    return rect;
  }
  const elementRatio = rect.width / rect.height;
  const imageRatio = naturalW / naturalH;
  if (imageRatio > elementRatio) {
    const height = rect.width / imageRatio;
    return {
      left: rect.left,
      top: rect.top + (rect.height - height) / 2,
      width: rect.width,
      height,
    };
  }
  const width = rect.height * imageRatio;
  return {
    left: rect.left + (rect.width - width) / 2,
    top: rect.top,
    width,
    height: rect.height,
  };
}

function relativePoint(event) {
  const box = imageContentRect(screenImage);
  if (!box.width || !box.height) {
    return null;
  }
  const x = (event.clientX - box.left) / box.width;
  const y = (event.clientY - box.top) / box.height;
  if (x < 0 || y < 0 || x > 1 || y > 1) {
    return null;
  }
  return { x, y };
}

function buttonName(button) {
  if (button === 2) {
    return "right";
  }
  if (button === 1) {
    return "middle";
  }
  return "left";
}

function updateControlStatus(prefix) {
  const control = controlEnabled
    ? "mouse y teclado activos"
    : "control en pausa (pulsa Keys)";
  screenStatus.textContent = prefix ? `${prefix} · ${control}` : control;
}

function sendInput(payload) {
  if (!controlEnabled || !deviceId) {
    return;
  }
  if (sessionSocket && sessionSocket.readyState === WebSocket.OPEN) {
    sessionSocket.send(JSON.stringify({ type: "input", ...payload }));
    return;
  }
  apiRequest(`/api/devices/${encodeURIComponent(deviceId)}/input`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }).catch(() => {});
}

function showRemoteImage(image, width, height, timestamp) {
  screenImage.src = `data:image/jpeg;base64,${image}`;
  screenImage.hidden = false;
  remotePlaceholder.hidden = true;
  lastScreenshotTimestamp = timestamp;
  screenImage.classList.toggle("is-controlling", controlEnabled);
  updateControlStatus(`Pantalla en vivo ${width || "?"}x${height || "?"}`);
}

async function connectSessionSocket() {
  if (!deviceId) {
    screenStatus.textContent = "Falta el identificador del equipo.";
    return;
  }
  try {
    await apiRequest("/api/me");
  } catch (_error) {
    screenStatus.textContent = "Tu sesion expiro. Vuelve al panel e inicia sesion.";
    return;
  }
  const previous = sessionSocket;
  screenStatus.textContent = "Conectando sesion remota...";
  const socket = new WebSocket(sessionSocketUrl());
  sessionSocket = socket;
  if (previous && previous.readyState < 2) {
    previous.close();
  }
  socket.addEventListener("open", () => {
    screenStatus.textContent = "Sesion conectada. Esperando pantalla de la tienda...";
  });
  socket.addEventListener("message", (event) => {
    const data = JSON.parse(event.data);
    if (data.type === "screen_capture" && data.image) {
      showRemoteImage(data.image, data.width, data.height, data.timestamp);
    } else if (data.type === "device_offline") {
      screenStatus.textContent = "El agente de la tienda se desconecto.";
    } else if (data.type === "agent_error") {
      screenStatus.textContent = data.error || "Fallo de conexion";
    }
  });
  socket.addEventListener("close", () => {
    if (sessionSocket === socket) {
      screenStatus.textContent = "La sesion se cerro. Reintentando...";
      window.setTimeout(connectSessionSocket, 2000);
    }
  });
}

async function apiRequest(url, options = {}, retried = false) {
  const response = await fetch(`${API_BASE_URL}${url}`, {
    ...options,
    headers: {
      ...authHeaders(),
      ...(options.headers || {}),
    },
  });
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("application/json")) {
    const text = await response.text();
    if (text.trim().startsWith("<!DOCTYPE") || text.trim().startsWith("<html")) {
      throw new Error(
        "El frontend esta recibiendo HTML en vez de JSON. Configura AM_CONNECT_API_BASE_URL en Netlify con la URL de Render y redeploy."
      );
    }
    throw new Error(`Respuesta inesperada del servidor (${contentType || "sin content-type"}).`);
  }

  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = payload.message || payload.detail || `HTTP ${response.status}`;
    if (!retried && auth.isSessionAuthFailure(response.status, message)) {
      const refreshed = await auth.refreshAccessToken();
      if (refreshed) {
        return apiRequest(url, options, true);
      }
      auth.clearSessionTokens();
      throw auth.sessionExpiredError();
    }
    throw new Error(message);
  }
  return payload;
}

function setToolbarVisible(isVisible) {
  toolbar.classList.toggle("is-hidden", !isVisible);
  restoreTab.hidden = isVisible;
  collapseButton.setAttribute("aria-expanded", String(isVisible));
}

collapseButton.addEventListener("click", () => {
  setToolbarVisible(false);
});

restoreTab.addEventListener("click", () => {
  setToolbarVisible(true);
});

deviceButton.addEventListener("click", () => {
  deviceMenu.hidden = !deviceMenu.hidden;
});

deviceMenu.addEventListener("click", (event) => {
  const label = event.target.textContent || "";
  if (label.includes("Cambiar equipo") || label.includes("Finalizar")) {
    window.location.assign("/");
  }
});

document.addEventListener("click", (event) => {
  if (!deviceMenu.hidden && !deviceMenu.contains(event.target) && !deviceButton.contains(event.target)) {
    deviceMenu.hidden = true;
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    deviceMenu.hidden = true;
    filePanel.hidden = true;
    adminPanel.hidden = true;
  }
});

function requireDevice() {
  if (!deviceId) {
    throw new Error("No se recibio device en la URL.");
  }
}

async function refreshScreenshot() {
  try {
    requireDevice();
    screenStatus.textContent = "Solicitando captura al agente autorizado...";
    await apiRequest(`/api/devices/${encodeURIComponent(deviceId)}/screenshot`, { method: "POST" });
    await new Promise((resolve) => setTimeout(resolve, 700));
    await loadLatestScreenshot();
  } catch (error) {
    screenStatus.textContent = `No se pudo actualizar pantalla: ${error.message}`;
  }
}

async function loadLatestScreenshot() {
  try {
    requireDevice();
    const payload = await apiRequest(`/api/devices/${encodeURIComponent(deviceId)}/screenshot/latest`);
    if (!payload.image) {
      throw new Error("Respuesta sin imagen.");
    }

    screenImage.src = `data:image/jpeg;base64,${payload.image}`;
    screenImage.hidden = false;
    remotePlaceholder.hidden = true;
    lastScreenshotTimestamp = payload.timestamp;
    screenImage.classList.toggle("is-controlling", controlEnabled);
    updateControlStatus(`Pantalla actualizada ${payload.width || "?"}x${payload.height || "?"}`);
  } catch (error) {
    screenStatus.textContent = `Esperando captura: ${error.message}`;
  }
}

function setLiveMode(enabled) {
  if (enabled && !liveInterval) {
    liveToggleButton.textContent = "Stop";
    refreshScreenshot();
    liveInterval = window.setInterval(refreshScreenshot, 2500);
    return;
  }

  if (!enabled && liveInterval) {
    window.clearInterval(liveInterval);
    liveInterval = null;
    liveToggleButton.textContent = "Live";
  }
}

function showPanel(panel) {
  filePanel.hidden = panel !== filePanel;
  adminPanel.hidden = panel !== adminPanel;
}

async function pollTransfer(fileId, onSuccess) {
  for (let attempt = 0; attempt < 12; attempt += 1) {
    const payload = await apiRequest(`/api/files/${encodeURIComponent(fileId)}`);
    const transfer = payload.transfer;
    if (transfer.status === "success") {
      onSuccess(transfer);
      return;
    }
    if (transfer.status === "error") {
      throw new Error(transfer.error || "Transferencia fallida");
    }
    fileTransferStatus.textContent = `Transferencia pendiente (${attempt + 1}/12)...`;
    await new Promise((resolve) => setTimeout(resolve, 900));
  }
  throw new Error("La transferencia aun no esta lista.");
}

function downloadBase64File(transfer) {
  const byteCharacters = atob(transfer.content || "");
  const bytes = new Uint8Array(byteCharacters.length);
  for (let index = 0; index < byteCharacters.length; index += 1) {
    bytes[index] = byteCharacters.charCodeAt(index);
  }
  const blob = new Blob([bytes]);
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = transfer.filename || "am-connect-download";
  link.click();
  URL.revokeObjectURL(url);
}

async function requestDownload() {
  const filepath = downloadPathInput.value.trim();
  if (!filepath) {
    fileTransferStatus.textContent = "Escribe la ruta remota que quieres descargar.";
    return;
  }

  try {
    requireDevice();
    fileTransferStatus.textContent = "Solicitando archivo al equipo...";
    const params = new URLSearchParams({ filepath });
    const payload = await apiRequest(
      `/api/devices/${encodeURIComponent(deviceId)}/files/download?${params.toString()}`,
      { method: "POST" }
    );
    await pollTransfer(payload.file_id, (transfer) => {
      downloadBase64File(transfer);
      fileTransferStatus.textContent = `Descarga lista: ${transfer.filename || filepath}`;
    });
  } catch (error) {
    fileTransferStatus.textContent = `No se pudo descargar: ${error.message}`;
  }
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1]);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

async function requestUpload() {
  const file = uploadFileInput.files[0];
  if (!file) {
    fileTransferStatus.textContent = "Selecciona un archivo para subir.";
    return;
  }

  try {
    requireDevice();
    fileTransferStatus.textContent = "Preparando subida...";
    const contentBase64 = await readFileAsBase64(file);
    const payload = await apiRequest(`/api/devices/${encodeURIComponent(deviceId)}/files/upload`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        filename: file.name,
        content_base64: contentBase64,
      }),
    });
    await pollTransfer(payload.upload_id, (transfer) => {
      fileTransferStatus.textContent = `Subida completada: ${transfer.saved_path || transfer.filename}`;
    });
  } catch (error) {
    fileTransferStatus.textContent = `No se pudo subir: ${error.message}`;
  }
}

function renderAdminSummary(summary) {
  sessionAdminTotal.textContent = summary?.total_devices ?? 0;
  sessionAdminOnline.textContent = summary?.online_devices ?? 0;
  sessionAdminScreens.textContent = summary?.stored_screenshots ?? 0;
  sessionAdminTransfers.textContent = summary?.file_transfers ?? 0;
  sessionAuditEvents.innerHTML = "";

  const events = summary?.recent_events || [];
  if (events.length === 0) {
    const item = document.createElement("li");
    item.textContent = "Sin eventos recientes.";
    sessionAuditEvents.appendChild(item);
    return;
  }

  events.forEach((event) => {
    const item = document.createElement("li");
    item.textContent = `${event.timestamp} · ${event.action}${event.device_id ? ` · ${event.device_id}` : ""}`;
    sessionAuditEvents.appendChild(item);
  });
}

async function loadAdminSummary() {
  try {
    const payload = await apiRequest("/api/admin/summary");
    renderAdminSummary(payload.summary);
  } catch (error) {
    renderAdminSummary(null);
    const item = document.createElement("li");
    item.textContent = `No se pudo cargar administracion: ${error.message}`;
    sessionAuditEvents.appendChild(item);
  }
}

refreshScreenButton.addEventListener("click", refreshScreenshot);
liveToggleButton.addEventListener("click", () => setLiveMode(!liveInterval));
filePanelButton.addEventListener("click", () => showPanel(filePanel));
adminPanelButton.addEventListener("click", () => {
  showPanel(adminPanel);
  loadAdminSummary();
});
downloadFileButton.addEventListener("click", requestDownload);
uploadFileButton.addEventListener("click", requestUpload);

document.querySelectorAll("[data-close-panel]").forEach((button) => {
  button.addEventListener("click", () => {
    const panel = document.querySelector(`#${button.dataset.closePanel}`);
    if (panel) {
      panel.hidden = true;
    }
  });
});

if (initialPanel === "files") {
  showPanel(filePanel);
}

function setControlEnabled(enabled) {
  if (!enabled && controlEnabled) {
    releaseRemoteInput();
  }
  controlEnabled = enabled;
  keyboardToggleButton.classList.toggle("is-active", enabled);
  keyboardToggleButton.setAttribute("aria-pressed", String(enabled));
  keyboardToggleButton.title = enabled ? "Pausar mouse y teclado" : "Activar mouse y teclado";
  screenImage.classList.toggle("is-controlling", enabled);
  const prefix = screenStatus.textContent.split(" · ")[0];
  updateControlStatus(prefix && !prefix.includes("control") ? prefix : "");
}

function queueMove(point) {
  pendingMove = point;
  if (moveTimer) {
    return;
  }
  moveTimer = window.setTimeout(() => {
    moveTimer = null;
    const next = pendingMove;
    pendingMove = null;
    if (next) {
      sendInput({ event: "mouse_move", x: next.x, y: next.y });
    }
  }, 30);
}

function shouldCaptureKey(event) {
  if (!controlEnabled || !deviceId) {
    return false;
  }
  if (!filePanel.hidden || !adminPanel.hidden || !deviceMenu.hidden) {
    return false;
  }
  if (event.target.closest("input, textarea, select, button")) {
    return false;
  }
  return pointerOnScreen || document.activeElement === screenImage;
}

function releaseRemoteInput() {
  if (heldButton) {
    sendInput({ event: "mouse_up", button: heldButton, x: lastPoint.x, y: lastPoint.y });
    heldButton = null;
  }
  heldLocalKeys.forEach((code) => {
    sendInput({ event: "key_up", code, key: "" });
  });
  heldLocalKeys.clear();
}

keyboardToggleButton.addEventListener("click", () => {
  setControlEnabled(!controlEnabled);
});

screenImage.addEventListener("mouseenter", () => {
  pointerOnScreen = true;
});

screenImage.addEventListener("mouseleave", () => {
  pointerOnScreen = false;
});

screenImage.addEventListener("mousedown", (event) => {
  if (!controlEnabled) {
    return;
  }
  const point = relativePoint(event);
  if (!point) {
    return;
  }
  event.preventDefault();
  screenImage.focus();
  lastPoint = point;
  heldButton = buttonName(event.button);
  sendInput({
    event: "mouse_down",
    button: heldButton,
    x: point.x,
    y: point.y,
  });
});

window.addEventListener("mouseup", (event) => {
  if (!heldButton) {
    return;
  }
  const point = relativePoint(event);
  if (point) {
    lastPoint = point;
  }
  const button = heldButton;
  heldButton = null;
  sendInput({
    event: "mouse_up",
    button,
    x: lastPoint.x,
    y: lastPoint.y,
  });
});

screenImage.addEventListener("mousemove", (event) => {
  if (!controlEnabled || heldButton) {
    return;
  }
  const point = relativePoint(event);
  if (!point) {
    return;
  }
  lastPoint = point;
  queueMove(point);
});

window.addEventListener("mousemove", (event) => {
  if (!controlEnabled || !heldButton) {
    return;
  }
  const point = relativePoint(event);
  if (!point) {
    return;
  }
  lastPoint = point;
  queueMove(point);
});

screenImage.addEventListener("wheel", (event) => {
  if (!controlEnabled) {
    return;
  }
  const point = relativePoint(event);
  if (!point) {
    return;
  }
  event.preventDefault();
  lastPoint = point;
  sendInput({
    event: "scroll",
    x: point.x,
    y: point.y,
    dx: Math.sign(event.deltaX),
    dy: event.deltaY > 0 ? -1 : event.deltaY < 0 ? 1 : 0,
  });
}, { passive: false });

screenImage.addEventListener("contextmenu", (event) => {
  if (controlEnabled) {
    event.preventDefault();
  }
});

document.addEventListener("keydown", (event) => {
  if (!shouldCaptureKey(event)) {
    return;
  }
  event.preventDefault();
  if (event.code) {
    heldLocalKeys.add(event.code);
  }
  sendInput({
    event: "key_down",
    key: event.key,
    code: event.code,
    alt: event.altKey,
    ctrl: event.ctrlKey,
    meta: event.metaKey,
    shift: event.shiftKey,
    repeat: event.repeat,
  });
});

document.addEventListener("keyup", (event) => {
  const captured = event.code && heldLocalKeys.has(event.code);
  if (!captured && !shouldCaptureKey(event)) {
    return;
  }
  event.preventDefault();
  if (event.code) {
    heldLocalKeys.delete(event.code);
  }
  sendInput({
    event: "key_up",
    key: event.key,
    code: event.code,
    alt: event.altKey,
    ctrl: event.ctrlKey,
    meta: event.metaKey,
    shift: event.shiftKey,
  });
});

window.addEventListener("blur", releaseRemoteInput);

connectSessionSocket();
loadLatestScreenshot();
