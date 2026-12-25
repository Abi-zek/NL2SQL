import React, { useEffect, useState } from "react";
import { api } from "./api.js";

const SESSION_KEY = "nl2sql_auth_session";

export default function App() {
  const [auth, setAuth] = useState(() => {
    try {
      const saved = sessionStorage.getItem(SESSION_KEY);
      return saved ? JSON.parse(saved) : null;
    } catch {
      return null;
    }
  });
  const [userId, setUserId] = useState("analyst_1");
  const [role, setRole] = useState("analyst");

  const [connections, setConnections] = useState([]);
  const [connectionId, setConnectionId] = useState("conn-bankcorp");
  const [catalogInfo, setCatalogInfo] = useState(null);

  const [question, setQuestion] = useState("Show total account balance by account type for Active accounts");
  const [clarifications, setClarifications] = useState({});
  const [clarificationSessionId, setClarificationSessionId] = useState(null);
  const [queryResult, setQueryResult] = useState(null);
  const [approval, setApproval] = useState(null);
  const [execResult, setExecResult] = useState(null);
  const [auditEvents, setAuditEvents] = useState([]);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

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

  useEffect(() => {
    if (auth?.access_token) {
      refreshMetadata(auth.access_token, connectionId);
      refreshAudit(auth.access_token);
    }
  }, [auth]);

  async function handleLogin(e) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const res = await api.login(userId.trim(), [role]);
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(res));
      setAuth(res);
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  function handleSignOut() {
    sessionStorage.removeItem(SESSION_KEY);
    setAuth(null);
    setQueryResult(null);
    setApproval(null);
    setExecResult(null);
    setAuditEvents([]);
  }

  async function handleConnectionChange(nextId) {
    setConnectionId(nextId);
    setClarifications({});
    setClarificationSessionId(null);
    setQueryResult(null);
    setApproval(null);
    setExecResult(null);
    try {
      const cat = await api.listCatalogTables(nextId, auth.access_token);
      setCatalogInfo(cat);
    } catch (err) {
      setError(err.message);
    }
  }

  async function submitQuestionRequest(isClarificationResubmit) {
    setError("");
    setApproval(null);
    setExecResult(null);
    setBusy(true);
    try {
      const payload = {
        question: question.trim(),
        connection_id: connectionId,
      };
      if (isClarificationResubmit && clarificationSessionId) {
        const activeIds = new Set((queryResult?.clarification_questions || []).map((q) => q.question_id));
        const clarList = Object.entries(clarifications)
          .filter(([question_id]) => activeIds.has(question_id))
          .map(([question_id, entry]) => ({
            question_id,
            selected_option: entry?.selected_option?.trim() || null,
            free_text: entry?.free_text?.trim() || null,
          }))
          .filter((item) => item.selected_option || item.free_text);
        if (clarList.length === 0) {
          setError("Please select an option or enter a clarification before resubmitting.");
          setBusy(false);
          return;
        }
        payload.clarifications = clarList;
        payload.clarification_session_id = clarificationSessionId;
      } else {
        setClarifications({});
        setClarificationSessionId(null);
      }
      const res = await api.submitQuery(payload, auth.access_token);
      setQueryResult(res);
      if (res.status === "needs_clarification") {
        setClarificationSessionId(res.clarification_session_id || null);
        // Keep all answers entered in this interaction visible if the
        // server requires the same interaction to be submitted once more.
        setClarifications((prev) => prev);
      } else {
        setClarificationSessionId(null);
        setClarifications({});
      }
      await refreshAudit(auth.access_token);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  function handleSubmitQuestion(e) {
    e.preventDefault();
    submitQuestionRequest(false);
  }

  function handleResubmitClarifications(e) {
    e.preventDefault();
    submitQuestionRequest(true);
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
      setError(err.message);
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
      setError(err.message);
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
          <h2>Enterprise NL2SQL Sign In</h2>
          <p className="muted">Authenticated multi-user session with RBAC & cryptographic SQL approval.</p>
          {error && <div className="banner-err">{error}</div>}
          <form onSubmit={handleLogin}>
            <div style={{ marginBottom: 12 }}>
              <label>User ID</label>
              <input value={userId} onChange={(e) => setUserId(e.target.value)} required />
            </div>
            <div style={{ marginBottom: 16 }}>
              <label>Role</label>
              <select value={role} onChange={(e) => setRole(e.target.value)}>
                <option value="analyst">analyst</option>
                <option value="admin">admin</option>
              </select>
            </div>
            <button className="btn" type="submit" disabled={busy} style={{ width: "100%" }}>
              {busy ? "Signing in..." : "Sign In"}
            </button>
          </form>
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
          <button className="btn btn-ghost" onClick={handleSignOut}>Sign Out</button>
        </div>
      </div>

      {error && <div className="banner-err">{error}</div>}

      <div className="grid-2">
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
                className="query-input"
                value={question}
                rows={4}
                wrap="soft"
                onChange={(e) => {
                  setQuestion(e.target.value);
                  e.target.style.height = "auto";
                  e.target.style.height = `${Math.min(e.target.scrollHeight, 320)}px`;

                  if (clarificationSessionId) {
                    setClarificationSessionId(null);
                    setClarifications({});
                  }
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                    e.preventDefault();
                    e.currentTarget.form?.requestSubmit();
                  }
                }}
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
              <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                <h2 style={{ margin: 0 }}>Clarification Required</h2>
              </div>
              <form onSubmit={handleResubmitClarifications}>
                {queryResult.clarification_questions.map((q) => {
                  const entry = clarifications[q.question_id] || {};
                  return (
                    <div key={q.question_id} style={{ marginBottom: 12 }}>
                      <label>{q.prompt}</label>
                      {q.options?.length > 0 && (
                        <div className="row" style={{ marginBottom: 6 }}>
                          {q.options.map((opt) => (
                            <button
                              key={opt}
                              type="button"
                              className={`btn ${entry.selected_option === opt ? "" : "btn-ghost"}`}
                              onClick={() =>
                                setClarifications((prev) => ({
                                  ...prev,
                                  [q.question_id]: {
                                    selected_option: entry.selected_option === opt ? null : opt,
                                    free_text: "",
                                  },
                                }))
                              }
                            >
                              {opt}
                            </button>
                          ))}
                        </div>
                      )}
                      {q.allow_free_text !== false && (
                        <input
                          value={entry.free_text || ""}
                          onChange={(e) =>
                            setClarifications((prev) => ({
                              ...prev,
                              [q.question_id]: {
                                selected_option: null,
                                free_text: e.target.value,
                              },
                            }))
                          }
                          placeholder="Enter clarification..."
                        />
                      )}
                    </div>
                  );
                })}
                <button className="btn" type="submit" disabled={busy}>
                  Resubmit With Clarifications
                </button>
              </form>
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

      <div className="card">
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
      </div>
    </div>
  );
}
