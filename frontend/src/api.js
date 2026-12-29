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
  startOidcLogin: () => request("/api/v1/auth/oidc/start"),
  developmentLogin: (user_id) => request("/api/v1/auth/login", { method: "POST", body: JSON.stringify({ user_id }) }),
  exchangeOidcCode: (code) =>
    request("/api/v1/auth/oidc/exchange", { method: "POST", body: JSON.stringify({ code }) }),
  logout: (token) => request("/api/v1/auth/logout", { method: "POST" }, token),
  listConnections: (token) => request("/api/v1/connections", {}, token),
  listCatalogTables: (connectionId, token) =>
    request(`/api/v1/catalog/tables?connection_id=${encodeURIComponent(connectionId)}`, {}, token),
  submitQuery: (payload, token) =>
    request("/api/v1/queries/submit", { method: "POST", body: JSON.stringify(payload) }, token),
  reuseQueryVersion: (id, question, token) =>
    request(`/api/v1/queries/${encodeURIComponent(id)}/reuse`, {
      method: "POST",
      body: JSON.stringify({ question }),
    }, token),
  approveQuery: (queryVersionId, token) =>
    request(`/api/v1/queries/${queryVersionId}/approve`, { method: "POST" }, token),
  rejectQuery: (queryVersionId, token) =>
    request(`/api/v1/queries/${queryVersionId}/reject`, { method: "POST" }, token),

  executeQuery: (queryVersionId, payload, token, options = {}) =>
    request(
      `/api/v1/queries/${encodeURIComponent(queryVersionId)}/execute`,
      {
        method: "POST",
        body: JSON.stringify(payload),
        signal: options.signal,
      },
      token
    ),
  getExecutionStatus: (executionId, token) =>
    request(`/api/v1/executions/${encodeURIComponent(executionId)}/status`, {}, token),
  cancelExecution: (executionId, token) =>
    request(`/api/v1/executions/${encodeURIComponent(executionId)}/cancel`, { method: "POST" }, token),
  trackActivity: (payload, token) =>
    request("/api/v1/activity/track", { method: "POST", body: JSON.stringify(payload) }, token),
  flagQuery: (queryVersionId, payload, token) =>
    request(`/api/v1/queries/${encodeURIComponent(queryVersionId)}/flag`, { method: "POST", body: JSON.stringify(payload) }, token),
  listAdminFeedback: (token, statusFilter = "") =>
    request(
      statusFilter
        ? `/api/v1/admin/feedback?status_filter=${encodeURIComponent(statusFilter)}`
        : "/api/v1/admin/feedback",
      {},
      token
    ),
  getAdminFeedbackSummary: (token) =>
    request("/api/v1/admin/feedback/summary", {}, token),
  updateAdminFeedback: (feedbackId, payload, token) =>
    request(`/api/v1/admin/feedback/${encodeURIComponent(feedbackId)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }, token),
  listAuditEvents: (token, eventType = "") =>
    request(
      eventType
        ? `/api/v1/audit/events?event_type=${encodeURIComponent(eventType)}`
        : "/api/v1/audit/events",
      {},
      token
    ),
  listQueryHistory: (token) =>
    request("/api/v1/queries/history", {}, token),
  deleteQueryHistory: (id, token) =>
    request(`/api/v1/queries/history/${encodeURIComponent(id)}`, { method: "DELETE" }, token),
  listSavedQueries: (token) =>
    request("/api/v1/saved-queries", {}, token),
  createSavedQuery: (payload, token) =>
    request("/api/v1/saved-queries", { method: "POST", body: JSON.stringify(payload) }, token),
  renameSavedQuery: (id, name, token) =>
    request(`/api/v1/saved-queries/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ name }) }, token),
  deleteSavedQuery: (id, token) =>
    request(`/api/v1/saved-queries/${encodeURIComponent(id)}`, { method: "DELETE" }, token),
  listSavedQueryVersions: (id, token) =>
    request(`/api/v1/saved-queries/${encodeURIComponent(id)}/versions`, {}, token),
  appendSavedQueryVersion: (id, query_version_id, token) =>
    request(`/api/v1/saved-queries/${encodeURIComponent(id)}/versions`, {
      method: "POST",
      body: JSON.stringify({ query_version_id }),
    }, token),
  listUsers: (token) =>
    request("/api/v1/admin/users", {}, token),
  createUser: (payload, token) =>
    request("/api/v1/admin/users", { method: "POST", body: JSON.stringify(payload) }, token),
  updateUserRoles: (id, roles, token) =>
    request(`/api/v1/admin/users/${encodeURIComponent(id)}/roles`, { method: "PUT", body: JSON.stringify({ roles }) }, token),
  updateUserStatus: (id, is_active, token) =>
    request(`/api/v1/admin/users/${encodeURIComponent(id)}/status`, { method: "PUT", body: JSON.stringify({ is_active }) }, token),
  listRoles: (token) =>
    request("/api/v1/admin/roles", {}, token),
  saveRole: (name, policy, token) =>
    request(`/api/v1/admin/roles/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify({ description: "", policy }),
    }, token),
  deleteRole: (name, token) =>
    request(`/api/v1/admin/roles/${encodeURIComponent(name)}`, { method: "DELETE" }, token),

};
