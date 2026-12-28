import React, { useEffect, useState } from "react";
import { api } from "./api.js";

const SESSION_KEY = "nl2sql_auth_session";

export default function App() {
  const [auth, setAuth] = useState(() => {
    try {
      const saved = sessionStorage.getItem(SESSION_KEY);
      const session = saved ? JSON.parse(saved) : null;
      return session?.expires_at && new Date(session.expires_at).getTime() > Date.now() ? session : null;
    } catch {
      return null;
    }
  });
  const [activeView, setActiveView] = useState("query");

  const [connections, setConnections] = useState([]);
  const [connectionId, setConnectionId] = useState("conn-bankcorp");
  const [catalogInfo, setCatalogInfo] = useState(null);

  const [question, setQuestion] = useState("Show total account balance by account type for Active accounts");
  const [clarifications, setClarifications] = useState({});
  const [queryResult, setQueryResult] = useState(null);
  const [approval, setApproval] = useState(null);
  const [execResult, setExecResult] = useState(null);
  const [auditEvents, setAuditEvents] = useState([]);
  const [queryHistory, setQueryHistory] = useState([]);
  const [savedQueries, setSavedQueries] = useState([]);
  const [savedQueryVersions, setSavedQueryVersions] = useState({});
  const [users, setUsers] = useState([]);
  const [roles, setRoles] = useState([]);
  const [newUser, setNewUser] = useState({ user_id: "", username: "", display_name: "", sso_subject: "", role: "" });
  const [newRoleName, setNewRoleName] = useState("");
  const [newRolePolicy, setNewRolePolicy] = useState(JSON.stringify({
    allowed_connections: ["__none__"],
    allowed_schemas: ["__none__"],
    allowed_tables: ["__none__"],
    denied_schemas: [],
    denied_tables: [],
    denied_columns: [],
    can_execute: false,
    max_rows: 100,
  }, null, 2));
  const [roleDrafts, setRoleDrafts] = useState({});

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const hasAdminAccess = Boolean(
    auth?.mfa_verified && auth.roles?.some((roleName) => roleName.toLowerCase() === "admin")
  );

  function handleError(err) {
    if (err?.status === 401) {
      sessionStorage.removeItem(SESSION_KEY);
      setAuth(null);
      setError("Session expired or unauthorized. Please sign in again.");
      return;
    }
    setError(err.message || "Unexpected error");
  }

  async function refreshMetadata(token, connId) {
    try {
      const conns = await api.listConnections(token);
      setConnections(conns);
      const selected = conns[0]?.connection_id || connId;
      setConnectionId(selected);
      const cat = await api.listCatalogTables(selected, token);
      setCatalogInfo(cat);
    } catch (err) {
      handleError(err);
    }
  }

  async function refreshAudit(token) {
    try {
      const events = await api.listAuditEvents(token);
      setAuditEvents(events);
    } catch (err) {
      if (err?.status === 401) handleError(err);
    }
  }

  async function refreshQueryHistory(token) {
    try {
      setQueryHistory(await api.listQueryHistory(token));
    } catch (err) {
      if (err?.status === 401) handleError(err);
      else setError(err.message);
    }
  }

  async function refreshSavedQueries(token) {
    try {
      setSavedQueries(await api.listSavedQueries(token));
    } catch (err) {
      if (err?.status === 401) handleError(err);
      else if (err?.status !== 503) setError(err.message);
      setSavedQueries([]);
    }
  }

  async function refreshAdminData(token) {
    if (!hasAdminAccess) return;
    try {
      const [userRows, roleRows] = await Promise.all([api.listUsers(token), api.listRoles(token)]);
      setUsers(userRows);
      setRoles(roleRows);
      setRoleDrafts(Object.fromEntries(roleRows.map((roleItem) => [roleItem.role_name, JSON.stringify(roleItem, null, 2)])));
    } catch (err) {
      if (err?.status === 401) handleError(err);
      else setError(err.message);
    }
  }

  useEffect(() => {
    const loginCode = new URLSearchParams(window.location.search).get("login_code");
    if (!loginCode) return;
    window.history.replaceState({}, document.title, window.location.pathname);
    setBusy(true);
    api.exchangeOidcCode(loginCode)
      .then((session) => {
        sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
        setAuth(session);
      })
      .catch(handleError)
      .finally(() => setBusy(false));
  }, []);

  useEffect(() => {
    if (auth?.access_token) {
      refreshMetadata(auth.access_token, connectionId);
      refreshAudit(auth.access_token);
      refreshQueryHistory(auth.access_token);
      refreshSavedQueries(auth.access_token);
      refreshAdminData(auth.access_token);
    }
  }, [auth]);

  async function handleLogin(e) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const session = await api.developmentLogin("alice");
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
      setAuth(session);
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!auth?.expires_at) return undefined;
    const delay = Math.max(0, new Date(auth.expires_at).getTime() - Date.now());
    const timer = window.setTimeout(() => {
      sessionStorage.removeItem(SESSION_KEY);
      setAuth(null);
      setError("Session expired. Please sign in again.");
    }, delay);
    return () => window.clearTimeout(timer);
  }, [auth]);

  async function handleSignOut() {
    if (auth?.access_token) {
      try {
        await api.logout(auth.access_token);
      } catch {
        setError("Local session cleared, but the server could not confirm logout.");
      }
    }
    sessionStorage.removeItem(SESSION_KEY);
    setAuth(null);
    setQueryResult(null);
    setApproval(null);
    setExecResult(null);
    setAuditEvents([]);
    setQueryHistory([]);
    setSavedQueries([]);
  }

  async function handleConnectionChange(nextId) {
    setConnectionId(nextId);
    setQueryResult(null);
    setApproval(null);
    setExecResult(null);
    try {
      const cat = await api.listCatalogTables(nextId, auth.access_token);
      setCatalogInfo(cat);
    } catch (err) {
      handleError(err);
    }
  }

  async function handleSubmitQuestion(e) {
    e.preventDefault();
    setError("");
    setApproval(null);
    setExecResult(null);
    setBusy(true);
    try {
      const clarList = Object.entries(clarifications)
        .filter(([, val]) => val && val.trim())
        .map(([question_id, free_text]) => ({ question_id, free_text: free_text.trim() }));
      const res = await api.submitQuery(
        { question: question.trim(), connection_id: connectionId, clarifications: clarList },
        auth.access_token
      );
      setQueryResult(res);
      await refreshAudit(auth.access_token);
      await refreshQueryHistory(auth.access_token);
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveQuery() {
    if (!queryResult?.query_version_id) return;
    const name = window.prompt("Name this saved query:");
    if (!name?.trim()) return;
    try {
      await api.createSavedQuery({ name: name.trim(), query_version_id: queryResult.query_version_id }, auth.access_token);
      await refreshSavedQueries(auth.access_token);
    } catch (err) {
      handleError(err);
    }
  }

  async function reuseQuery(item) {
    setQuestion(item.question || "");
    setApproval(null);
    setExecResult(null);
    setActiveView("query");
    if (!item.query_version_id) {
      setQueryResult(null);
      return;
    }
    try {
      const reused = await api.reuseQueryVersion(item.query_version_id, item.question, auth.access_token);
      setQueryResult(reused);
      if (reused.connection_id) setConnectionId(reused.connection_id);
    } catch (err) {
      handleError(err);
    }
  }

  async function reuseSavedVersion(version) {
    setQuestion(version.question || "");
    setApproval(null);
    setExecResult(null);
    setActiveView("query");
    try {
      const reused = await api.reuseQueryVersion(version.query_version_id, version.question, auth.access_token);
      setQueryResult(reused);
      if (reused.connection_id) setConnectionId(reused.connection_id);
    } catch (err) {
      handleError(err);
    }
  }

  async function fetchSavedVersions(savedQueryId) {
    try {
      const versions = await api.listSavedQueryVersions(savedQueryId, auth.access_token);
      setSavedQueryVersions((previous) => ({ ...previous, [savedQueryId]: versions }));
      return versions;
    } catch (err) {
      handleError(err);
      return [];
    }
  }

  async function loadSavedVersions(savedQueryId) {
    const versions = await fetchSavedVersions(savedQueryId);
    if (versions.length) reuseSavedVersion(versions[0]);
  }

  async function createUser(e) {
    e.preventDefault();
    try {
      await api.createUser({
        ...newUser,
        roles: newUser.role ? [newUser.role] : [],
      }, auth.access_token);
      setNewUser({ user_id: "", username: "", display_name: "", sso_subject: "", role: "" });
      await refreshAdminData(auth.access_token);
    } catch (err) {
      handleError(err);
    }
  }

  async function saveUserRoles(userId, roleNames) {
    try {
      await api.updateUserRoles(userId, roleNames, auth.access_token);
      await refreshAdminData(auth.access_token);
    } catch (err) {
      handleError(err);
    }
  }

  async function saveRoleDraft(roleName) {
    try {
      const policy = JSON.parse(roleDrafts[roleName]);
      await api.saveRole(roleName, policy, auth.access_token);
      await refreshAdminData(auth.access_token);
    } catch (err) {
      if (err?.status === 401) handleError(err);
      else setError(err instanceof SyntaxError ? "Role policy must be valid JSON." : err.message);
    }
  }

  async function createRole(e) {
    e.preventDefault();
    const roleName = newRoleName.trim();
    if (!roleName) {
      setError("Role name cannot be empty.");
      return;
    }
    try {
      const policy = JSON.parse(newRolePolicy);
      policy.role_name = roleName;
      await api.saveRole(roleName, policy, auth.access_token);
      setNewRoleName("");
      await refreshAdminData(auth.access_token);
    } catch (err) {
      if (err?.status === 401) handleError(err);
      else setError(err instanceof SyntaxError ? "Role policy must be valid JSON." : err.message);
    }
  }

  async function handleApprove() {
    if (!queryResult?.query_version_id) return;
    setError("");
    setBusy(true);
    try {
      const rec = await api.approveQuery(queryResult.query_version_id, auth.access_token);
      setApproval(rec);
      await refreshAudit(auth.access_token);
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleReject() {
    if (!queryResult?.query_version_id) return;
    setError("");
    setBusy(true);
    try {
      await api.rejectQuery(queryResult.query_version_id, auth.access_token);
      setApproval(null);
      setExecResult(null);
      setQueryResult(null);
      await refreshAudit(auth.access_token);
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleExecute() {
    // Never execute without an explicit fresh server-issued approval
    if (!queryResult?.query_version_id || !approval?.approval_id || !approval?.token || busy) return;
    setError("");
    setBusy(true);
    const currentApproval = approval;
    // Clear single-use approval immediately so duplicate clicks cannot replay it
    setApproval(null);
    try {
      const res = await api.executeQuery(
        queryResult.query_version_id,
        {
          approval_id: currentApproval.approval_id,
          token: currentApproval.token,
          connection_id: connectionId,
          metadata_version: queryResult.metadata_version || catalogInfo?.metadata_version || "latest",
        },
        auth.access_token
      );
      setExecResult(res);
      await refreshAudit(auth.access_token);
    } catch (err) {
      handleError(err);
      await refreshAudit(auth.access_token);
    } finally {
      setBusy(false);
    }
  }

  if (!auth) {
    return (
      <div className="app-shell" style={{ maxWidth: 460, marginTop: 64 }}>
        <div className="card">
          <h2>NL2SQL Local Test Login</h2>
          <p className="muted">Development test identity: alice</p>
          {error && <div className="banner-err">{error}</div>}
          <button className="btn" onClick={handleLogin} disabled={busy} style={{ width: "100%" }}>
            {busy ? "Redirecting..." : "Sign In as alice"}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <div className="topbar">
        <div className="brand">
          <h1>Enterprise NL2SQL Workbench</h1>
          <span>Metadata-grounded · Independent Validation · Single-Use Approval · Read-Only Execution</span>
        </div>
        <div className="user-pill">
          <span>User: <strong>{auth.user_id}</strong> ({auth.roles.join(", ")})</span>
          <button className="btn btn-ghost" onClick={() => setActiveView("query")}>Query</button>
          <button className="btn btn-ghost" onClick={() => setActiveView("history")}>History & Saved</button>
          {hasAdminAccess && (
            <button className="btn btn-ghost" onClick={() => setActiveView("admin")}>Administration</button>
          )}
          <button className="btn btn-ghost" onClick={handleSignOut}>Sign Out</button>
        </div>
      </div>

      {error && <div className="banner-err">{error}</div>}

      {activeView === "query" && <><div className="grid-2">
        <div className="card">
          <h2>Database & Schema</h2>
          <label>Connection</label>
          <select value={connectionId} onChange={(e) => handleConnectionChange(e.target.value)}>
            {connections.map((c) => (
              <option key={c.connection_id} value={c.connection_id}>
                {c.display_name} ({c.dialect})
              </option>
            ))}
          </select>
          {catalogInfo && (
            <div style={{ marginTop: 12 }}>
              <div className="muted">
                DB: <strong>{catalogInfo.database_name || connectionId}</strong> · Version: {catalogInfo.metadata_version}
              </div>
              <div className="schema-list" style={{ marginTop: 10 }}>
                {catalogInfo.tables.map((t) => (
                  <div className="schema-item" key={`${t.schema_name}.${t.table_name}`}>
                    <strong>{t.schema_name}.{t.table_name}</strong>
                    <div className="muted">{t.columns.join(", ")}</div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        <div>
          <div className="card">
            <h2>Natural Language Query</h2>
            <form onSubmit={handleSubmitQuestion}>
              <textarea
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Ask a question about your authorized tables..."
                required
              />
              <div className="row" style={{ marginTop: 10 }}>
                <button className="btn" type="submit" disabled={busy}>
                  {busy ? "Processing..." : "Generate & Validate SQL"}
                </button>
              </div>
            </form>
          </div>

          {queryResult?.status === "needs_clarification" && (
            <div className="card">
              <h2>Clarification Required</h2>
              {queryResult.clarification_questions.map((q) => (
                <div key={q.question_id} style={{ marginBottom: 12 }}>
                  <label>{q.prompt}</label>
                  {q.options?.length > 0 && (
                    <div className="row" style={{ marginBottom: 6 }}>
                      {q.options.map((opt) => (
                        <button
                          key={opt}
                          type="button"
                          className="btn btn-ghost"
                          onClick={() => setClarifications((prev) => ({ ...prev, [q.question_id]: opt }))}
                        >
                          {opt}
                        </button>
                      ))}
                    </div>
                  )}
                  <input
                    value={clarifications[q.question_id] || ""}
                    onChange={(e) => setClarifications((prev) => ({ ...prev, [q.question_id]: e.target.value }))}
                    placeholder="Enter clarification..."
                  />
                </div>
              ))}
              <button className="btn" onClick={handleSubmitQuestion} disabled={busy}>
                Resubmit With Clarifications
              </button>
            </div>
          )}

          {queryResult && queryResult.status !== "needs_clarification" && (
            <div className="card">
              <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                <h2 style={{ margin: 0 }}>SQL Preview & Validation</h2>
                <span className={`badge ${queryResult.status === "sql_ready" ? "badge-ok" : "badge-err"}`}>
                  {queryResult.status} · {queryResult.dialect}
                </span>
              </div>

              {queryResult.sql && <pre className="sql-pre">{queryResult.sql}</pre>}

              {queryResult.parameters?.length > 0 && (
                <div style={{ marginTop: 8 }}>
                  <span className="muted">Bound Parameters:</span>
                  <div className="row" style={{ marginTop: 4 }}>
                    {queryResult.parameters.map((p) => (
                      <span className="badge" key={p.name}>
                        :{p.name} = {String(p.value)} ({p.data_type})
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {queryResult.explanation && (
                <div style={{ marginTop: 10 }} className="muted">
                  <strong>Explanation:</strong> {queryResult.explanation.summary}
                </div>
              )}

              {queryResult.sql_sha256 && (
                <div style={{ marginTop: 6 }} className="muted">
                  <strong>SHA-256:</strong> <code>{queryResult.sql_sha256}</code> · Max Rows: {queryResult.max_rows}
                </div>
              )}

              {queryResult.validation_issues?.length > 0 && (
                <div style={{ marginTop: 10 }}>
                  {queryResult.validation_issues.map((vi, idx) => (
                    <div key={idx} className={`badge ${vi.severity === "error" ? "badge-err" : "badge-warn"}`} style={{ marginRight: 6 }}>
                      [{vi.code}] {vi.message}
                    </div>
                  ))}
                </div>
              )}

              {queryResult.status === "sql_ready" && (
                <div className="row" style={{ marginTop: 14 }}>
                  <button className="btn btn-ghost" onClick={handleSaveQuery} disabled={busy || !queryResult.query_version_id}>
                    Save Query
                  </button>
                  <button className="btn btn-ok" onClick={handleApprove} disabled={busy || Boolean(approval)}>
                    {approval ? "Approved" : "Approve SQL"}
                  </button>
                  <button className="btn btn-err" onClick={handleReject} disabled={busy}>
                    Reject
                  </button>
                  <button className="btn" onClick={handleExecute} disabled={busy || !approval}>
                    Execute Approved SQL
                  </button>
                  {approval && (
                    <span className="badge badge-ok">
                      Approval ID: {approval.approval_id.slice(0, 8)}… (expires {new Date(approval.expires_at).toLocaleTimeString()})
                    </span>
                  )}
                </div>
              )}
            </div>
          )}

          {execResult && (
            <div className="card">
              <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                <h2 style={{ margin: 0 }}>Execution Results</h2>
                <span className="badge badge-ok">
                  {execResult.row_count} rows · {execResult.execution_ms} ms {execResult.truncated ? "(truncated)" : ""}
                </span>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      {execResult.columns.map((col) => <th key={col}>{col}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {execResult.rows.map((row, rIdx) => (
                      <tr key={rIdx}>
                        {execResult.columns.map((col) => <td key={col}>{String(row[col] ?? "")}</td>)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      </div>
      </>}

      {activeView === "history" && <div className="grid-2">
        <div className="card">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <h2>Query History</h2>
            <button className="btn btn-ghost" onClick={() => refreshQueryHistory(auth.access_token)}>Refresh</button>
          </div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Time</th><th>Question</th><th>Status</th><th>SQL</th><th>Actions</th></tr></thead>
              <tbody>
                {queryHistory.map((item) => (
                  <tr key={item.history_id}>
                    <td>{new Date(item.created_at).toLocaleString()}</td>
                    <td>{item.question}</td>
                    <td><span className="badge">{item.status}</span></td>
                    <td><code>{item.sql || "-"}</code></td>
                    <td>
                      <button className="btn btn-ghost" onClick={() => reuseQuery(item)}>Reuse</button>
                      <button className="btn btn-err" onClick={async () => {
                        try {
                          await api.deleteQueryHistory(item.history_id, auth.access_token);
                          await refreshQueryHistory(auth.access_token);
                        } catch (err) { handleError(err); }
                      }}>Delete</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <div className="card">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <h2>Saved Queries</h2>
            <button className="btn btn-ghost" onClick={() => refreshSavedQueries(auth.access_token)}>Refresh</button>
          </div>
          {savedQueries.length === 0 && <p className="muted">No saved queries, or PostgreSQL persistence is not configured.</p>}
          {savedQueries.map((item) => (
            <div className="schema-item" key={item.saved_query_id}>
              <strong>{item.name}</strong> · v{item.latest_version || 0}
              <p className="muted">{item.question || ""}</p>
              <div className="row">
                <button className="btn btn-ghost" onClick={() => loadSavedVersions(item.saved_query_id)}>Reuse latest</button>
                <button className="btn btn-ghost" onClick={() => fetchSavedVersions(item.saved_query_id)}>Versions</button>
                <button className="btn btn-ghost" onClick={async () => {
                  if (queryResult?.query_version_id) {
                    try {
                      await api.appendSavedQueryVersion(item.saved_query_id, queryResult.query_version_id, auth.access_token);
                      await refreshSavedQueries(auth.access_token);
                    } catch (err) { handleError(err); }
                  }
                }} disabled={!queryResult?.query_version_id}>Save current as new version</button>
                <button className="btn btn-ghost" onClick={async () => {
                  const name = window.prompt("Rename saved query:", item.name);
                  if (!name?.trim()) return;
                  try {
                    await api.renameSavedQuery(item.saved_query_id, name.trim(), auth.access_token);
                    await refreshSavedQueries(auth.access_token);
                  } catch (err) { handleError(err); }
                }}>Rename</button>
                <button className="btn btn-err" onClick={async () => {
                  if (!window.confirm(`Delete "${item.name}"?`)) return;
                  try {
                    await api.deleteSavedQuery(item.saved_query_id, auth.access_token);
                    await refreshSavedQueries(auth.access_token);
                  } catch (err) { handleError(err); }
                }}>Delete</button>
              </div>
              {savedQueryVersions[item.saved_query_id]?.map((version) => (
                <div className="row muted" key={version.version_number}>
                  <span>Version {version.version_number} · {new Date(version.created_at).toLocaleString()}</span>
                  <button className="btn btn-ghost" onClick={() => reuseSavedVersion(version)}>Reuse this version</button>
                </div>
              ))}
            </div>
          ))}
        </div>
      </div>}

      {activeView === "admin" && hasAdminAccess && <div className="grid-2">
        <div className="card">
          <h2>User Management</h2>
          <form onSubmit={createUser}>
            {["user_id", "username", "display_name", "sso_subject"].map((field) => (
              <div key={field} style={{ marginBottom: 8 }}>
                <label>{field.replace("_", " ")}</label>
                <input required={field !== "display_name"} value={newUser[field]}
                  onChange={(e) => setNewUser((previous) => ({ ...previous, [field]: e.target.value }))} />
              </div>
            ))}
            <label>Initial role</label>
            <select required value={newUser.role} onChange={(e) => setNewUser((previous) => ({ ...previous, role: e.target.value }))}>
              <option value="">Select role</option>
              {roles.map((roleItem) => <option key={roleItem.role_name} value={roleItem.role_name}>{roleItem.role_name}</option>)}
            </select>
            <button className="btn" type="submit">Create user</button>
          </form>
          <div className="table-wrap" style={{ marginTop: 16 }}>
            <table>
              <thead><tr><th>User</th><th>Roles</th><th>MFA required</th><th>Active</th><th>Update roles</th><th></th></tr></thead>
              <tbody>
                {users.map((item) => (
                  <tr key={item.user_id}>
                    <td>{item.display_name || item.username}<br /><span className="muted">{item.user_id}</span></td>
                    <td>{item.roles.join(", ")}</td>
                    <td>{item.mfa_enabled ? "Yes" : "No"}</td>
                    <td>{item.is_active ? "Yes" : "No"}</td>
                    <td>
                      <select multiple value={item.roles} onChange={(e) => saveUserRoles(item.user_id, Array.from(e.target.selectedOptions, (option) => option.value))}>
                        {roles.map((roleItem) => <option key={roleItem.role_name} value={roleItem.role_name}>{roleItem.role_name}</option>)}
                      </select>
                    </td>
                    <td><button className="btn btn-ghost" onClick={async () => {
                      try {
                        await api.updateUserStatus(item.user_id, !item.is_active, auth.access_token);
                        await refreshAdminData(auth.access_token);
                      } catch (err) { handleError(err); }
                    }}>{item.is_active ? "Disable" : "Enable"}</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <div className="card">
          <h2>Role Policies</h2>
          <p className="muted">Edit policy JSON to constrain connections, schemas, tables, columns, execution, and row limits.</p>
          <form onSubmit={createRole} className="schema-item">
            <label>Create role</label>
            <input value={newRoleName} onChange={(e) => setNewRoleName(e.target.value)} placeholder="role_name" required />
            <textarea rows={8} value={newRolePolicy} onChange={(e) => setNewRolePolicy(e.target.value)} />
            <button className="btn" type="submit">Create role</button>
          </form>
          {roles.map((roleItem) => (
            <div className="schema-item" key={roleItem.role_name}>
              <strong>{roleItem.role_name}</strong>
              <textarea rows={9} value={roleDrafts[roleItem.role_name] || ""}
                onChange={(e) => setRoleDrafts((previous) => ({ ...previous, [roleItem.role_name]: e.target.value }))} />
              <div className="row">
                <button className="btn" onClick={() => saveRoleDraft(roleItem.role_name)}>Save policy</button>
                <button className="btn btn-err" onClick={async () => {
                  if (!window.confirm(`Delete role "${roleItem.role_name}"?`)) return;
                  try {
                    await api.deleteRole(roleItem.role_name, auth.access_token);
                    await refreshAdminData(auth.access_token);
                  } catch (err) { handleError(err); }
                }}>Delete role</button>
              </div>
            </div>
          ))}
        </div>
      </div>}

      {activeView === "query" && <div className="card">
        <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
          <h2 style={{ margin: 0 }}>Audit History</h2>
          <button className="btn btn-ghost" onClick={() => refreshAudit(auth.access_token)}>Refresh</button>
        </div>
        <div className="table-wrap" style={{ maxHeight: 220 }}>
          <table>
            <thead>
              <tr>
                <th>Time</th><th>Event</th><th>Outcome</th><th>Connection</th><th>Approval</th><th>Details</th>
              </tr>
            </thead>
            <tbody>
              {auditEvents.map((ev, idx) => (
                <tr key={idx}>
                  <td>{new Date(ev.timestamp).toLocaleTimeString()}</td>
                  <td><span className="badge">{ev.event_type}</span></td>
                  <td>{ev.outcome}</td>
                  <td>{ev.connection_id || "-"}</td>
                  <td>{ev.approval_id ? `${ev.approval_id.slice(0, 8)}…` : "-"}</td>
                  <td className="muted">{JSON.stringify(ev.details)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>}
    </div>
  );
}
