const API_BASE = import.meta.env.VITE_API_BASE || "";

async function request(path, options = {}, token = "") {
  const headers = {
    "Content-Type": "application/json",
    ...(options.headers || {}),
  };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const resp = await fetch(`${API_BASE}${path}`, { ...options, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const err = new Error(data.detail || data.error || `HTTP ${resp.status}`);
    err.status = resp.status;
    throw err;
  }
  return data;
}

export const api = {
  login: (user_id, roles) =>
    request("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ user_id, roles, mfa_verified: true }),
    }),
  listConnections: (token) => request("/api/v1/connections", {}, token),
  listCatalogTables: (connectionId, token) =>
    request(`/api/v1/catalog/tables?connection_id=${encodeURIComponent(connectionId)}`, {}, token),
  submitQuery: (payload, token) =>
    request("/api/v1/queries/submit", { method: "POST", body: JSON.stringify(payload) }, token),
  approveQuery: (queryVersionId, token) =>
    request(`/api/v1/queries/${queryVersionId}/approve`, { method: "POST" }, token),
  rejectQuery: (queryVersionId, token) =>
    request(`/api/v1/queries/${queryVersionId}/reject`, { method: "POST" }, token),
  executeQuery: (queryVersionId, payload, token) =>
    request(`/api/v1/queries/${queryVersionId}/execute`, { method: "POST", body: JSON.stringify(payload) }, token),
  listAuditEvents: (token) => request("/api/v1/audit/events", {}, token),
};
