const TOKEN_STORAGE_KEY = "am_connect_api_token";
const REFRESH_STORAGE_KEY = "am_connect_refresh_token";

function amConnectApiBase() {
  return (window.AM_CONNECT_CONFIG?.apiBaseUrl || "").replace(/\/$/, "");
}

function getAccessToken() {
  return window.localStorage.getItem(TOKEN_STORAGE_KEY) || "";
}

function getRefreshToken() {
  return window.localStorage.getItem(REFRESH_STORAGE_KEY) || "";
}

function saveSessionTokens(accessToken, refreshToken) {
  if (accessToken) {
    window.localStorage.setItem(TOKEN_STORAGE_KEY, accessToken);
  }
  if (refreshToken) {
    window.localStorage.setItem(REFRESH_STORAGE_KEY, refreshToken);
  }
}

function clearSessionTokens() {
  window.localStorage.removeItem(TOKEN_STORAGE_KEY);
  window.localStorage.removeItem(REFRESH_STORAGE_KEY);
}

function isSessionAuthFailure(status, message) {
  if (status !== 401 && status !== 403) {
    return false;
  }
  const text = String(message || "").toLowerCase();
  return (
    text.includes("token has expired") ||
    text.includes("sesion expiro") ||
    text.includes("sesión expiró") ||
    text.includes("invalid token") ||
    text.includes("missing authorization token") ||
    text.includes("access token required")
  );
}

function sessionExpiredError() {
  const error = new Error("Tu sesion expiro. Vuelve a iniciar sesion.");
  error.sessionExpired = true;
  return error;
}

let refreshInFlight = null;

async function refreshAccessToken() {
  const refreshToken = getRefreshToken();
  if (!refreshToken) {
    return false;
  }
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      const params = new URLSearchParams({ refresh_token: refreshToken });
      const response = await fetch(`${amConnectApiBase()}/api/auth/refresh?${params.toString()}`, {
        method: "POST",
      });
      const payload = await response.json().catch(() => ({}));
      if (getRefreshToken() !== refreshToken) {
        return Boolean(getAccessToken());
      }
      if (response.status >= 500) {
        throw new Error(`El servidor no respondio (HTTP ${response.status}).`);
      }
      if (!response.ok || !payload.access_token) {
        return false;
      }
      saveSessionTokens(payload.access_token, refreshToken);
      return true;
    })().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

window.AMConnectAuth = {
  TOKEN_STORAGE_KEY,
  REFRESH_STORAGE_KEY,
  getAccessToken,
  getRefreshToken,
  saveSessionTokens,
  clearSessionTokens,
  isSessionAuthFailure,
  sessionExpiredError,
  refreshAccessToken,
};
