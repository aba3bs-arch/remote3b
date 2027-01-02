const auth = window.AMConnectAuth;
const API_BASE_URL = (window.AM_CONNECT_CONFIG?.apiBaseUrl || "").replace(/\/$/, "");
let sessionPromptShown = false;

const state = {
  devices: [],
  selectedId: null,
  filter: "",
  usingApi: false,
  username: "",
  role: "",
  loadError: "",
  serverName: "",
  needsSetup: false,
};
let loadSequence = 0;
let loadsInFlight = 0;
let registering = false;

const rows = document.querySelector("#computerRows");
const searchInput = document.querySelector("#searchInput");
const dataSource = document.querySelector("#dataSource");
const usedCount = document.querySelector("#usedCount");
const tokenDialog = document.querySelector("#tokenDialog");
const addDialog = document.querySelector("#addDialog");
const helpDialog = document.querySelector("#helpDialog");
const tokenButton = document.querySelector("#tokenButton");
const tokenInput = document.querySelector("#tokenInput");
const saveTokenButton = document.querySelector("#saveTokenButton");
const usernameInput = document.querySelector("#usernameInput");
const passwordInput = document.querySelector("#passwordInput");
const emailInput = document.querySelector("#emailInput");
const totpInput = document.querySelector("#totpInput");
const registerButton = document.querySelector("#registerButton");
const authMessage = document.querySelector("#authMessage");
const addMessage = document.querySelector("#addMessage");
const newDeviceName = document.querySelector("#newDeviceName");
const newDeviceOs = document.querySelector("#newDeviceOs");
const installerCommand = document.querySelector("#installerCommand");
const accountButton = document.querySelector("#accountButton");
const downloadHostButton = document.querySelector("#downloadHostButton");
const installCodeLine = document.querySelector("#installCodeLine");
const installCodeValue = document.querySelector("#installCodeValue");
const addComputerButton = document.querySelector("#addComputerButton");
const addViewerButton = document.querySelector("#addViewerButton");
const viewersNav = document.querySelector("#viewersNav");
const viewerDialog = document.querySelector("#viewerDialog");
const emailField = document.querySelector("#emailField");
const authHelp = document.querySelector("#authHelp");
let registeredDeviceId = "";

function isAdmin() {
  return state.role === "admin";
}

function applyRoleUi() {
  const admin = isAdmin();
  addComputerButton.hidden = !admin;
  addViewerButton.hidden = !admin;
  if (viewersNav) {
    viewersNav.hidden = !admin;
  }
}

async function loadAuthStatus() {
  try {
    const payload = await apiRequest("/api/auth/status");
    state.needsSetup = Boolean(payload.needs_setup);
  } catch (_error) {
    state.needsSetup = false;
  }
  registerButton.hidden = !state.needsSetup;
  emailField.hidden = !state.needsSetup;
  authHelp.textContent = state.needsSetup
    ? "Crea el administrador de este panel. Despues podras agregar visores con su propio usuario."
    : "Entra con tu usuario. El administrador registra sucursales. Un visor ve las tiendas y pulsa Connect.";
}

function windowsIconSvg(isOnline) {
  const fill = isOnline ? "#00adef" : "#9aa4ab";
  return `<svg class="windows-icon" viewBox="0 0 88 88" aria-hidden="true"><path fill="${fill}" d="M0 12.5 36 7.6v33.2H0zm40-6.2L88 0v40.4H40zM0 47.2h36v33.2L0 75.4zm40 .4h48V88l-48-7.2z"/></svg>`;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function relativeAccessed(value) {
  if (!value) {
    return "";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  const delta = Date.now() - date.getTime();
  const minutes = Math.round(delta / 60000);
  if (minutes < 2) {
    return "a minute ago";
  }
  if (minutes < 60) {
    return `${minutes} minutes ago`;
  }
  const hours = Math.round(minutes / 60);
  if (hours === 1) {
    return "an hour ago";
  }
  if (hours < 24) {
    return `${hours} hours ago`;
  }
  const days = Math.round(hours / 24);
  if (days < 14) {
    return `${days} day${days === 1 ? "" : "s"} ago`;
  }
  return new Intl.DateTimeFormat("en", { month: "short", day: "numeric", year: "numeric" }).format(date);
}

function normalizeApiDevice(device) {
  return {
    device_id: device.device_id,
    device_name: device.device_name || device.device_id,
    os: device.os || "Windows",
    is_online: Boolean(device.is_online),
    in_session: Boolean(device.in_session),
    last_seen: device.last_seen,
    last_accessed: device.last_accessed || device.last_seen,
    connection_error: device.connection_error,
  };
}

function hasSession() {
  return Boolean(auth.getAccessToken() || auth.getRefreshToken());
}

function clearDeviceList() {
  loadSequence += 1;
  state.devices = [];
  state.usingApi = false;
  state.username = "";
  state.role = "";
  state.loadError = "";
  state.selectedId = null;
  applyRoleUi();
}

function openAccountDialog() {
  tokenInput.value = auth.getAccessToken();
  const accountStatus = document.querySelector("#accountStatus");
  const signedIn = hasSession();
  const roleLabel = state.role === "viewer" ? "visor" : state.role === "admin" ? "administrador" : "";
  document.querySelector("#authTitle").textContent = signedIn ? "Mi cuenta" : "Iniciar sesion";
  document.querySelector("#authFields").hidden = signedIn;
  document.querySelector("#loginButton").hidden = signedIn;
  accountStatus.hidden = !signedIn;
  accountStatus.textContent = signedIn
    ? `Sesion iniciada${state.username ? ` como ${state.username}` : ""}${roleLabel ? ` (${roleLabel})` : ""}${state.serverName ? ` en el servidor ${state.serverName}` : ""}.`
    : "";
  authMessage.textContent = "";
  loadAuthStatus();
  document.querySelector("#logoutButton").hidden = !signedIn;
  if (!tokenDialog.open) {
    tokenDialog.showModal();
  }
}

function promptExpiredSession(message) {
  auth.clearSessionTokens();
  clearDeviceList();
  dataSource.textContent = "Tu sesion expiro. Vuelve a iniciar sesion.";
  render();
  authMessage.textContent = message || "Tu sesion expiro. Vuelve a iniciar sesion.";
  if (!sessionPromptShown) {
    sessionPromptShown = true;
    openAccountDialog();
  }
}

async function apiRequest(url, options = {}, retried = false) {
  const token = auth.getAccessToken();
  const headers = { ...(options.headers || {}) };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const response = await fetch(`${API_BASE_URL}${url}`, { cache: "no-store", ...options, headers });
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("application/json")) {
    const text = await response.text();
    if (text.trim().startsWith("<!DOCTYPE") || text.trim().startsWith("<html")) {
      throw new Error("El frontend esta recibiendo HTML en vez de JSON.");
    }
    throw new Error(`Respuesta inesperada del servidor (${contentType || "sin content-type"}).`);
  }
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = payload.message || payload.detail || `HTTP ${response.status}`;
    if (!retried && auth.isSessionAuthFailure(response.status, message)) {
      if (auth.getAccessToken() && auth.getAccessToken() !== token) {
        return apiRequest(url, options, true);
      }
      const refreshed = await auth.refreshAccessToken();
      if (refreshed) {
        return apiRequest(url, options, true);
      }
      if (auth.getAccessToken() && auth.getAccessToken() !== token) {
        return apiRequest(url, options, true);
      }
      if (token || auth.getRefreshToken()) {
        promptExpiredSession();
        throw auth.sessionExpiredError();
      }
    }
    throw new Error(message);
  }
  return payload;
}

function filteredDevices() {
  const query = state.filter.trim().toLowerCase();
  if (!query) {
    return state.devices;
  }
  return state.devices.filter((device) => device.device_name.toLowerCase().includes(query));
}

function render() {
  const devices = filteredDevices();
  usedCount.textContent = state.devices.length;
  rows.innerHTML = "";

  if (devices.length === 0) {
    renderEmptyState();
  } else {
    devices.forEach((device) => {
      const row = document.createElement("tr");
      row.className = device.device_id === state.selectedId ? "selected" : "";
      const status = device.is_online ? "Online" : "Offline";
      row.innerHTML = `
        <td>
          <span class="computer-name">
            ${windowsIconSvg(device.is_online)}
            ${escapeHtml(device.device_name)}
          </span>
        </td>
        <td>
          <div class="status-actions">
            <button class="connect-small" type="button" ${device.is_online ? "" : "disabled"}>Connect</button>
            <span class="status ${device.is_online ? "online" : "offline"}">${status}</span>
            ${device.is_online || !isAdmin() ? "" : '<button class="connect-small installer-small" type="button" title="Descarga el instalador y abrelo en esa PC para volver a conectarla">Instalador</button>'}
          </div>
        </td>
        <td>${escapeHtml(relativeAccessed(device.last_accessed || device.last_seen))}</td>
      `;
      row.addEventListener("click", () => {
        state.selectedId = device.device_id;
        render();
      });
      row.querySelector(".connect-small").addEventListener("click", (event) => {
        event.stopPropagation();
        openRemoteSession(device);
      });
      row.querySelector(".installer-small")?.addEventListener("click", (event) => {
        event.stopPropagation();
        openExistingInstaller(device);
      });
      rows.appendChild(row);
    });
  }

  const signedIn = hasSession();
  accountButton.textContent = state.username ? state.username.slice(0, 1).toUpperCase() : "?";
  tokenButton.textContent = signedIn ? (state.username ? `Cuenta: ${state.username}` : "Mi cuenta") : "Iniciar sesion";
  applyRoleUi();
}

function renderEmptyState() {
  const row = document.createElement("tr");
  const cell = document.createElement("td");
  cell.colSpan = 3;
  cell.className = "empty-state";
  const text = document.createElement("p");
  cell.appendChild(text);
  row.appendChild(cell);

  let action = null;
  if (!hasSession()) {
    text.textContent = "Inicia sesion para ver las sucursales que registraste.";
    action = ["Iniciar sesion", openAccountDialog];
  } else if (state.loadError) {
    text.textContent = `No se pudieron cargar tus sucursales: ${state.loadError}`;
    action = ["Reintentar", loadDevicesFromApi];
  } else if (!state.usingApi) {
    text.textContent = "Cargando tus sucursales...";
  } else if (state.devices.length > 0) {
    text.textContent = "Ninguna sucursal coincide con la busqueda.";
  } else {
    const who = state.username ? `El usuario ${state.username}` : "Este usuario";
    const where = state.serverName ? ` en el servidor ${state.serverName}` : "";
    text.textContent = isAdmin()
      ? `${who} no tiene sucursales registradas${where}. Pulsa Agregar equipo / Descargar para registrar una.`
      : `${who} todavia no ve sucursales${where}. Pide al administrador que registre los equipos, o entra como visor con el codigo de esa computadora.`;
    action = isAdmin() ? ["Agregar equipo / Descargar", () => addComputerButton.click()] : ["Cambiar de usuario", openAccountDialog];
  }
  if (action) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "primary-action";
    button.textContent = action[0];
    button.addEventListener("click", () => action[1]());
    cell.appendChild(button);
  }
  rows.appendChild(row);
}

function describeSession() {
  const who = state.username ? `Sesion de ${state.username}` : "Sesion activa";
  const where = state.serverName ? ` en ${state.serverName}` : "";
  const online = state.devices.filter((device) => device.is_online).length;
  const hint = isAdmin() && state.devices.length > online ? " Si una sigue Offline, pulsa Instalador y abre ese archivo en la tienda." : "";
  dataSource.textContent = `${who}${where}. Sucursales registradas: ${state.devices.length}. En linea: ${online}.${hint}`;
}

function openRemoteSession(device) {
  if (!device.is_online) {
    window.alert("El equipo esta Offline. Instala AM-CONNECT-Agent.exe en esa PC de tienda.");
    return;
  }
  if (state.usingApi) {
    apiRequest(`/api/devices/${encodeURIComponent(device.device_id)}/access`, { method: "POST" }).catch(() => {});
  }
  const query = new URLSearchParams({ device: device.device_id, name: device.device_name });
  window.location.assign(`/session?${query.toString()}`);
}

async function loadDevicesFromApi() {
  if (!hasSession()) {
    clearDeviceList();
    dataSource.textContent = "Inicia sesion para ver las computadoras de tus tiendas.";
    render();
    return;
  }

  loadSequence += 1;
  const sequence = loadSequence;
  loadsInFlight += 1;
  if (!state.usingApi) {
    render();
  }
  try {
    const payload = await apiRequest("/api/devices");
    if (sequence !== loadSequence) {
      return;
    }
    state.devices = (payload.devices || []).map(normalizeApiDevice);
    state.usingApi = true;
    state.loadError = "";
    sessionPromptShown = false;
    if (!state.username || !state.role) {
      try {
        const me = await apiRequest("/api/me");
        if (sequence !== loadSequence) {
          return;
        }
        state.username = me.user?.username || "";
        state.role = me.user?.role || "";
        applyRoleUi();
      } catch (error) {
        if (error.sessionExpired) {
          throw error;
        }
      }
    }
    describeSession();
  } catch (error) {
    if (error.sessionExpired) {
      if (!hasSession()) {
        clearDeviceList();
        dataSource.textContent = "Tu sesion expiro. Vuelve a iniciar sesion.";
        render();
      }
      return;
    }
    if (sequence !== loadSequence) {
      return;
    }
    state.loadError = error.message;
    dataSource.textContent = `No se pudieron actualizar tus sucursales (${error.message}). Se reintentara en unos segundos.`;
  } finally {
    loadsInFlight -= 1;
  }

  if (!state.selectedId || !state.devices.some((device) => device.device_id === state.selectedId)) {
    state.selectedId = state.devices[0]?.device_id || null;
  }
  render();
}

async function loginWithCredentials() {
  const username = usernameInput.value.trim();
  const password = passwordInput.value;
  const totp = totpInput.value.trim();
  if (!username || !password) {
    authMessage.textContent = "Escribe usuario y contrasena.";
    return;
  }
  authMessage.textContent = "Autenticando...";
  try {
    const payload = await apiRequest("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password, totp_code: totp || null }),
    });
    clearDeviceList();
    auth.clearSessionTokens();
    auth.saveSessionTokens(payload.access_token, payload.refresh_token);
    tokenInput.value = payload.access_token;
    passwordInput.value = "";
    totpInput.value = "";
    state.username = payload.user.username;
    state.role = payload.user.role || "";
    sessionPromptShown = false;
    state.filter = "";
    searchInput.value = "";
    authMessage.textContent = `Sesion iniciada como ${payload.user.username}.`;
    showView("computers");
    await loadDevicesFromApi();
    if (hasSession()) {
      tokenDialog.close();
    }
  } catch (error) {
    authMessage.textContent = `Error de autenticacion: ${error.message}`;
  }
}

async function registerUser() {
  const username = usernameInput.value.trim();
  const email = emailInput.value.trim();
  const password = passwordInput.value;
  if (!username || !email || !password) {
    authMessage.textContent = "Para crear usuario escribe usuario, email y contrasena.";
    return;
  }
  authMessage.textContent = "Creando administrador...";
  try {
    await apiRequest("/api/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, email, password }),
    });
  } catch (error) {
    authMessage.textContent = `No se pudo crear el administrador: ${error.message}`;
    return;
  }
  emailInput.value = "";
  await loginWithCredentials();
}

function requireAuthForAction() {
  if (hasSession()) {
    return true;
  }
  openAccountDialog();
  return false;
}

async function ensureSession() {
  if (!requireAuthForAction()) {
    return false;
  }
  try {
    await apiRequest("/api/me");
    return true;
  } catch (error) {
    authMessage.textContent = error.sessionExpired
      ? error.message
      : `No se pudo validar la sesion: ${error.message}`;
    openAccountDialog();
    return false;
  }
}

async function showInstaller(deviceId) {
  registeredDeviceId = deviceId;
  downloadHostButton.hidden = false;
  const installer = await apiRequest(`/api/devices/${encodeURIComponent(deviceId)}/installer`);
  installerCommand.value = installer.command;
  installCodeValue.textContent = installer.install_code || "";
  installCodeLine.hidden = !installer.install_code;
}

function resetAddDialog() {
  addMessage.textContent = "";
  installerCommand.value = "";
  registeredDeviceId = "";
  installCodeLine.hidden = true;
  downloadHostButton.hidden = true;
  newDeviceName.value = "";
  newDeviceName.disabled = false;
  newDeviceOs.disabled = false;
  document.querySelector("#registerDeviceButton").hidden = false;
}

async function openExistingInstaller(device) {
  if (!(await ensureSession())) {
    return;
  }
  resetAddDialog();
  newDeviceName.value = device.device_name;
  newDeviceOs.value = device.os === "Linux" ? "Linux" : "Windows";
  newDeviceName.disabled = true;
  newDeviceOs.disabled = true;
  document.querySelector("#registerDeviceButton").hidden = true;
  addMessage.textContent = `Preparando el instalador de ${device.device_name}...`;
  addDialog.showModal();
  try {
    await showInstaller(device.device_id);
    addMessage.textContent = `Descarga el instalador de ${device.device_name}, copialo a esa PC y abrelo.`;
  } catch (error) {
    addMessage.textContent = `No se pudo preparar el instalador: ${error.message}`;
  }
}

async function registerStoreComputer() {
  if (registering || newDeviceName.disabled) {
    return;
  }
  if (!isAdmin()) {
    addMessage.textContent = "Solo el administrador puede registrar sucursales.";
    return;
  }
  registering = true;
  const registerDeviceButton = document.querySelector("#registerDeviceButton");
  registerDeviceButton.disabled = true;
  try {
    if (!(await ensureSession())) {
      return;
    }
    const name = newDeviceName.value.trim();
    if (!name) {
      addMessage.textContent = "Escribe el nombre de la tienda o de la PC.";
      return;
    }
    addMessage.textContent = "Registrando computadora...";
    let created;
    try {
      const params = new URLSearchParams({ device_name: name, os: newDeviceOs.value });
      created = await apiRequest(`/api/devices/register?${params.toString()}`, { method: "POST" });
    } catch (error) {
      addMessage.textContent = `No se pudo registrar: ${error.message}`;
      if (error.sessionExpired) {
        openAccountDialog();
      }
      return;
    }
    state.filter = "";
    searchInput.value = "";
    state.selectedId = created.device_id;
    showView("computers");
    await loadDevicesFromApi();
    newDeviceName.disabled = true;
    newDeviceOs.disabled = true;
    registerDeviceButton.hidden = true;
    try {
      await showInstaller(created.device_id);
      addMessage.textContent = `${name} registrada. Descarga el instalador, copialo a la otra PC y abrelo.`;
    } catch (error) {
      addMessage.textContent = `${name} registrada, pero no se pudo preparar el instalador: ${error.message}`;
    }
  } finally {
    registering = false;
    registerDeviceButton.disabled = false;
  }
}

function exportDevices() {
  const header = ["Computer Name", "Status", "Accessed"];
  const lines = filteredDevices().map((device) => [
    device.device_name,
    device.is_online ? "Online" : "Offline",
    relativeAccessed(device.last_accessed || device.last_seen),
  ]);
  const csv = [header, ...lines]
    .map((line) => line.map((value) => `"${String(value).replaceAll('"', '""')}"`).join(","))
    .join("\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "am-connect-computadoras.csv";
  link.click();
  URL.revokeObjectURL(url);
}

function showView(name) {
  document.querySelectorAll("main.content").forEach((view) => {
    const isMatch =
      (name === "computers" && view.id === "computersView") ||
      (name === "attended" && view.id === "attendedView") ||
      (name === "files" && view.id === "filesView") ||
      (name === "logs" && view.id === "logsView") ||
      (name === "viewers" && view.id === "viewersView");
    view.hidden = !isMatch;
  });
  document.querySelectorAll(".nav-item").forEach((item) => {
    item.classList.toggle("active", item.dataset.view === name);
  });
}

let publicPanelUrl = "";
let serverCode = "";
let holdStoreAddressUntil = 0;

async function loadConnectInfo() {
  const storeAddress = document.querySelector("#storeAddress");
  const copyPublicUrlButton = document.querySelector("#copyPublicUrlButton");
  try {
    const info = await apiRequest("/api/connect-info");
    serverCode = info.server_code || "";
    const copyServerCodeButton = document.querySelector("#copyServerCodeButton");
    if (copyServerCodeButton) {
      copyServerCodeButton.hidden = !serverCode;
    }
    if (info.server_name && info.server_name !== state.serverName) {
      state.serverName = info.server_name;
      if (state.usingApi && !state.loadError) {
        describeSession();
        render();
      }
    }
    if (Date.now() < holdStoreAddressUntil) {
      return;
    }
    if (info.remote_ready && info.public_url) {
      publicPanelUrl = info.public_url;
      storeAddress.textContent = `Desde cualquier red o pais abre ${info.public_url}. Las tiendas se conectan ahi aunque nadie este frente a la PC. Deja AM-CONNECT abierto.`;
      if (copyPublicUrlButton) {
        copyPublicUrlButton.hidden = false;
      }
      return;
    }
    publicPanelUrl = "";
    if (copyPublicUrlButton) {
      copyPublicUrlButton.hidden = true;
    }
    const firewall = info.firewall_allowed === false
      ? " Windows Firewall todavia no permite esa conexion."
      : "";
    storeAddress.textContent = `Las tiendas se conectan a ${info.store_url}. Deja AM-CONNECT abierto.${firewall}`;
  } catch (_error) {
    storeAddress.textContent = "No se pudo leer la direccion de las tiendas.";
  }
}

async function loadLogs() {
  const summary = document.querySelector("#logsSummary");
  const list = document.querySelector("#logsList");
  if (!auth.getAccessToken() && !auth.getRefreshToken()) {
    summary.textContent = "Inicia sesion para ver la actividad de tus tiendas.";
    list.innerHTML = "";
    return;
  }
  try {
    const payload = await apiRequest("/api/admin/summary");
    const stats = payload.summary || {};
    summary.textContent = `${stats.online_devices || 0} en linea de ${stats.total_devices || 0} computadoras.`;
    const events = stats.recent_events || [];
    list.innerHTML = events.length
      ? events
          .map(
            (event) =>
              `<li>${escapeHtml(event.timestamp || "")} · ${escapeHtml(event.action || "evento")}</li>`
          )
          .join("")
      : "<li>Aun no hay registros.</li>";
  } catch (error) {
    summary.textContent = `No se pudieron cargar los registros: ${error.message}`;
    list.innerHTML = "";
  }
}

async function downloadHostInstaller() {
  if (!registeredDeviceId) {
    addMessage.textContent = "Primero registra la computadora.";
    return;
  }
  addMessage.textContent = "Preparando el instalador...";
  try {
    const requestInstaller = () => {
      const token = auth.getAccessToken();
      return fetch(
        `${API_BASE_URL}/api/devices/${encodeURIComponent(registeredDeviceId)}/host-setup`,
        { headers: token ? { Authorization: `Bearer ${token}` } : {} }
      );
    };
    let response = await requestInstaller();
    if (response.status === 401 || response.status === 403) {
      const refreshed = await auth.refreshAccessToken();
      if (refreshed) {
        response = await requestInstaller();
      }
    }
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.message || payload.detail || `HTTP ${response.status}`);
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    const disposition = response.headers.get("content-disposition") || "";
    const match = disposition.match(/filename="([^"]+)"/);
    link.href = url;
    link.download = match ? match[1] : "Instalar-AM-CONNECT.exe";
    link.click();
    URL.revokeObjectURL(url);
    addMessage.textContent = "Instalador descargado. Copialo a la otra PC y abrelo. Esa PC se conecta sola al panel.";
  } catch (error) {
    addMessage.textContent = `No se pudo descargar el instalador: ${error.message}`;
  }
}

searchInput.addEventListener("input", (event) => {
  state.filter = event.target.value;
  render();
});

document.querySelector("#addComputerButton").addEventListener("click", async () => {
  if (!(await ensureSession())) {
    return;
  }
  if (!isAdmin()) {
    window.alert("Solo el administrador puede agregar equipos.");
    return;
  }
  resetAddDialog();
  addDialog.showModal();
});

async function loadViewers() {
  const list = document.querySelector("#viewersList");
  if (!isAdmin()) {
    list.innerHTML = "<li>Solo el administrador ve los visores.</li>";
    return;
  }
  try {
    const payload = await apiRequest("/api/viewers");
    const viewers = payload.viewers || [];
    list.innerHTML = viewers.length
      ? viewers.map((viewer) => `<li>${escapeHtml(viewer.username)} · ${escapeHtml(viewer.email || "")}</li>`).join("")
      : "<li>Aun no hay visores. Agrega uno para que otra persona pueda entrar.</li>";
  } catch (error) {
    list.innerHTML = `<li>No se pudieron cargar los visores: ${escapeHtml(error.message)}</li>`;
  }
}

function openViewerDialog() {
  document.querySelector("#viewerMessage").textContent = "";
  document.querySelector("#viewerUsername").value = "";
  document.querySelector("#viewerEmail").value = "";
  document.querySelector("#viewerPassword").value = "";
  viewerDialog.showModal();
}

addViewerButton.addEventListener("click", async () => {
  if (!(await ensureSession()) || !isAdmin()) {
    return;
  }
  openViewerDialog();
});
document.querySelector("#viewersAddButton").addEventListener("click", openViewerDialog);
document.querySelector("#viewersBackButton").addEventListener("click", () => showView("computers"));
document.querySelector("#closeViewerButton").addEventListener("click", () => viewerDialog.close());
document.querySelector("#viewerForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = document.querySelector("#viewerMessage");
  const username = document.querySelector("#viewerUsername").value.trim();
  const email = document.querySelector("#viewerEmail").value.trim();
  const password = document.querySelector("#viewerPassword").value;
  if (!username || !email || !password) {
    message.textContent = "Escribe usuario, email y contrasena del visor.";
    return;
  }
  message.textContent = "Creando visor...";
  try {
    await apiRequest("/api/viewers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, email, password }),
    });
    message.textContent = `Visor ${username} creado. Ya puede entrar con ese usuario.`;
    await loadViewers();
  } catch (error) {
    message.textContent = `No se pudo crear el visor: ${error.message}`;
  }
});

document.querySelector("#helpNav").addEventListener("click", (event) => {
  event.preventDefault();
  helpDialog.showModal();
});

document.querySelector("#attendedBackButton").addEventListener("click", () => showView("computers"));
document.querySelector("#filesBackButton").addEventListener("click", () => showView("computers"));
document.querySelector("#logsBackButton").addEventListener("click", () => showView("computers"));
document.querySelector("#exportButton").addEventListener("click", exportDevices);
document.querySelector("#authForm").addEventListener("submit", (event) => {
  event.preventDefault();
  loginWithCredentials();
});
document.querySelector("#cancelAuthButton").addEventListener("click", () => tokenDialog.close());

document.querySelectorAll("[data-view]").forEach((item) => {
  item.addEventListener("click", (event) => {
    const view = item.dataset.view;
    if (view === "help") {
      return;
    }
    event.preventDefault();
    if (view === "account") {
      openAccountDialog();
      return;
    }
    showView(view);
    if (view === "logs") {
      loadLogs();
    }
    if (view === "viewers") {
      loadViewers();
    }
  });
});

tokenButton.addEventListener("click", openAccountDialog);
accountButton.addEventListener("click", openAccountDialog);
registerButton.addEventListener("click", registerUser);
document.querySelector("#logoutButton").addEventListener("click", () => {
  auth.clearSessionTokens();
  clearDeviceList();
  authMessage.textContent = "Sesion cerrada.";
  loadDevicesFromApi();
  openAccountDialog();
});
saveTokenButton.addEventListener("click", () => {
  const token = tokenInput.value.trim();
  if (!token) {
    authMessage.textContent = "Pega un token o inicia sesion con tu usuario.";
    return;
  }
  if (token !== auth.getAccessToken()) {
    auth.clearSessionTokens();
    auth.saveSessionTokens(token);
    clearDeviceList();
  }
  sessionPromptShown = false;
  tokenDialog.close();
  loadDevicesFromApi();
});
document.querySelector("#addForm").addEventListener("submit", (event) => {
  event.preventDefault();
  registerStoreComputer();
});
document.querySelector("#closeAddButton").addEventListener("click", () => addDialog.close());
document.querySelector("#copyInstallerButton").addEventListener("click", async () => {
  if (!installerCommand.value) {
    addMessage.textContent = "Primero registra la computadora.";
    return;
  }
  await navigator.clipboard.writeText(installerCommand.value);
  addMessage.textContent = "Comando copiado. Usalo solo si no puedes abrir el instalador.";
});
downloadHostButton.addEventListener("click", downloadHostInstaller);

document.querySelector("#copyPublicUrlButton")?.addEventListener("click", async () => {
  if (!publicPanelUrl) {
    return;
  }
  await navigator.clipboard.writeText(publicPanelUrl);
  document.querySelector("#storeAddress").textContent = `Direccion copiada: ${publicPanelUrl}`;
});

document.querySelector("#copyServerCodeButton")?.addEventListener("click", async () => {
  if (!serverCode) {
    return;
  }
  holdStoreAddressUntil = Date.now() + 30000;
  try {
    await navigator.clipboard.writeText(serverCode);
    document.querySelector("#storeAddress").textContent = `Codigo de visor copiado: ${serverCode}`;
  } catch (_error) {
    document.querySelector("#storeAddress").textContent = `Codigo de visor: ${serverCode}`;
  }
});

window.addEventListener("storage", (event) => {
  if (event.key === auth.REFRESH_STORAGE_KEY || event.key === null || (event.key === auth.TOKEN_STORAGE_KEY && !auth.getRefreshToken())) {
    clearDeviceList();
    loadDevicesFromApi();
  }
});

loadConnectInfo();
loadAuthStatus();
loadDevicesFromApi();
if (!hasSession()) {
  openAccountDialog();
}
window.setInterval(() => {
  loadConnectInfo();
  if (hasSession() && loadsInFlight === 0) {
    loadDevicesFromApi();
  }
}, 10000);
