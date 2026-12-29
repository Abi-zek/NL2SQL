import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api.js";
import AdminFeedbackPanel from "./components/AdminFeedbackPanel.jsx";
import ChartPanel from "./components/ChartPanel.jsx";
import { exportRowsToCsv, exportRowsToExcel } from "./utils/export.js";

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
  const [queryResult, setQueryResult] = useState(null);
  const [approval, setApproval] = useState(null);
  const [execResult, setExecResult] = useState(null);
  const [execStatus, setExecStatus] = useState(null);
  const [resultView, setResultView] = useState("table");
  const execAbortRef = useRef(null);
  const execStartedAtRef = useRef(0);
  const [activeTab, setActiveTab] = useState("workbench");
  const [showFlagForm, setShowFlagForm] = useState(false);
  const [flagCategory, setFlagCategory] = useState("WRONG_RESULTS");
  const [flagComment, setFlagComment] = useState("");
  const [flagExpected, setFlagExpected] = useState("");
  const [flaggedRecord, setFlaggedRecord] = useState(null);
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

  useEffect(() => {
    if (execStatus?.status !== "RUNNING" || !execStatus.executionId || !auth?.access_token) {
      return undefined;
    }
    const executionId = execStatus.executionId;
    const timerId = setInterval(() => {
      const elapsedMs = Math.max(0, Date.now() - execStartedAtRef.current);
      setExecStatus((prev) =>
        prev && prev.executionId === executionId && prev.status === "RUNNING"
          ? { ...prev, elapsedMs }
          : prev
      );
    }, 250);
    const pollId = setInterval(async () => {
      try {
        const st = await api.getExecutionStatus(executionId, auth.access_token);
        if (st?.status && st.status !== "RUNNING") {
          setExecStatus((prev) =>
            prev && prev.executionId === executionId
              ? {
                  ...prev,
                  status: st.status,
                  elapsedMs: st.elapsed_ms ?? prev.elapsedMs,
                  message: st.error || prev.message,
                }
              : prev
          );
        }
      } catch {
        // Ignore transient 404 before server registers execution
      }
    }, 1000);
    return () => {
      clearInterval(timerId);
      clearInterval(pollId);
    };
  }, [execStatus?.status, execStatus?.executionId, auth?.access_token]);

  function handleSignOut() {
    if (execAbortRef.current) execAbortRef.current.abort();
    sessionStorage.removeItem(SESSION_KEY);
    setAuth(null);
    setActiveTab("workbench");
    setQueryResult(null);
    setApproval(null);
    setExecResult(null);
    setExecStatus(null);
    setShowFlagForm(false);
    setFlaggedRecord(null);
    setAuditEvents([]);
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
      setError(err.message);
    }
  }

  async function handleSubmitQuestion(e) {
    e.preventDefault();
    setError("");
    setApproval(null);
    setExecResult(null);
    setExecStatus(null);
    setShowFlagForm(false);
    setFlaggedRecord(null);
    setFlagComment("");
    setFlagExpected("");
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
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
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
      setExecStatus(null);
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
    const executionId =
      typeof crypto !== "undefined" && crypto.randomUUID
        ? crypto.randomUUID()
        : `exec-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
    const controller = new AbortController();
    execAbortRef.current = controller;
    execStartedAtRef.current = Date.now();
    setExecResult(null);
    setExecStatus({
      executionId,
      status: "RUNNING",
      elapsedMs: 0,
      message: "Executing approved read-only SQL...",
    });
    try {
      const res = await api.executeQuery(
        queryResult.query_version_id,
        {
          approval_id: currentApproval.approval_id,
          token: currentApproval.token,
          connection_id: connectionId,
          metadata_version: queryResult.metadata_version || catalogInfo?.metadata_version || "latest",
          execution_id: executionId,
        },
        auth.access_token,
        { signal: controller.signal }
      );
      setExecResult(res);
      setResultView("table");
      setExecStatus({
        executionId: res.execution_id || executionId,
        status: "COMPLETED",
        elapsedMs: res.execution_ms ?? Math.max(0, Date.now() - execStartedAtRef.current),
        message: `Completed with ${res.row_count} row(s).`,
      });
      await refreshAudit(auth.access_token);
    } catch (err) {
      const elapsedMs = Math.max(0, Date.now() - execStartedAtRef.current);
      if (err?.name === "AbortError" || err?.status === 409) {
        setExecStatus({
          executionId,
          status: "CANCELLED",
          elapsedMs,
          message:
            "Execution cancelled. The single-use approval was consumed — click Approve SQL for a fresh approval before re-running.",
        });
      } else {
        setExecStatus({
          executionId,
          status: "FAILED",
          elapsedMs,
          message: err?.message || "Execution failed.",
        });
        handleError(err);
      }
      await refreshAudit(auth.access_token);
    } finally {
      execAbortRef.current = null;
      setBusy(false);
    }
  }

  async function handleCancelExecution() {
    const executionId = execStatus?.executionId;
    if (!executionId || execStatus?.status !== "RUNNING") return;
    setExecStatus((prev) =>
      prev
        ? {
            ...prev,
            status: "CANCELLED",
            elapsedMs: Math.max(0, Date.now() - execStartedAtRef.current),
            message:
              "Execution cancelled. The single-use approval was consumed — click Approve SQL for a fresh approval before re-running.",
          }
        : prev
    );
    try {
      await api.cancelExecution(executionId, auth.access_token);
    } catch {
      // Request may not have registered yet; abort still stops the client request
    }
    if (execAbortRef.current) {
      execAbortRef.current.abort();
      execAbortRef.current = null;
    }
    await refreshAudit(auth.access_token);
  }

  async function trackExportActivity(eventType, format, filename) {
    if (!auth?.access_token || !execResult) return;
    try {
      await api.trackActivity(
        {
          event_type: eventType,
          connection_id: connectionId,
          query_version_id: execResult.query_version_id,
          approval_id: execResult.approval_id,
          execution_id: execResult.execution_id,
          row_count: execResult.row_count,
          format,
          details: { filename, truncated: Boolean(execResult.truncated) },
        },
        auth.access_token
      );
      await refreshAudit(auth.access_token);
    } catch (err) {
      if (err?.status === 401) handleError(err);
    }
  }

  function handleDownloadCsv() {
    if (!execResult?.columns?.length) return;
    const filename = exportRowsToCsv({
      columns: execResult.columns,
      rows: execResult.rows,
      executionId: execResult.execution_id,
    });
    void trackExportActivity("EXPORT_CSV", "csv", filename);
  }

  function handleDownloadExcel() {
    if (!execResult?.columns?.length) return;
    const filename = exportRowsToExcel({
      columns: execResult.columns,
      rows: execResult.rows,
      executionId: execResult.execution_id,
    });
    void trackExportActivity("EXPORT_EXCEL", "xlsx", filename);
  }

  const handleVisualize = useCallback(
    async (chartConfig, pointCount) => {
      if (!auth?.access_token || !execResult) return;
      try {
        await api.trackActivity(
          {
            event_type: "VISUALIZE",
            connection_id: connectionId,
            query_version_id: execResult.query_version_id,
            approval_id: execResult.approval_id,
            execution_id: execResult.execution_id,
            row_count: execResult.row_count,
            format: chartConfig.chartType,
            details: {
              x_axis: chartConfig.xAxis,
              y_axis: chartConfig.yAxis,
              aggregation: chartConfig.aggregation,
              point_count: pointCount,
            },
          },
          auth.access_token
        );
        await refreshAudit(auth.access_token);
      } catch (err) {
        if (err?.status === 401) handleError(err);
      }
    },
    [auth, execResult, connectionId]
  );

  async function handleSubmitFlag(e) {
    e.preventDefault();
    if (!queryResult?.query_version_id) return;
    setError("");
    setBusy(true);
    try {
      const saved = await api.flagQuery(
        queryResult.query_version_id,
        {
          category: flagCategory,
          comment: flagComment.trim(),
          expected_behavior: flagExpected.trim(),
          question: question.trim(),
        },
        auth.access_token
      );
      setFlaggedRecord(saved);
      setShowFlagForm(false);
      await refreshAudit(auth.access_token);
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  const isAdmin = Boolean(auth?.roles?.some((r) => String(r).toLowerCase() === "admin"));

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
              <select
                value={role}
                onChange={(e) => {
                  const nextRole = e.target.value;
                  setRole(nextRole);
                  if (nextRole === "admin" && userId.trim() === "analyst_1") {
                    setUserId("admin_1");
                  } else if (nextRole === "analyst" && userId.trim() === "admin_1") {
                    setUserId("analyst_1");
                  }
                }}
              >
                <option value="analyst">analyst</option>
                <option value="admin">admin</option>
              </select>
              <div className="muted" style={{ marginTop: 4 }}>
                When PostgreSQL RBAC is enabled, the effective role comes from the user&apos;s DB assignment (e.g., <code>admin_1</code> for <code>admin</code>).
              </div>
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
          {isAdmin && (
            <div className="row" style={{ gap: 6 }}>
              <button
                type="button"
                className={`btn ${activeTab === "workbench" ? "" : "btn-ghost"}`}
                onClick={() => setActiveTab("workbench")}
              >
                Workbench
              </button>
              <button
                type="button"
                className={`btn ${activeTab === "admin_feedback" ? "" : "btn-ghost"}`}
                onClick={() => setActiveTab("admin_feedback")}
              >
                Admin Feedback
              </button>
            </div>
          )}
          <span>User: <strong>{auth.user_id}</strong> ({auth.roles.join(", ")})</span>
          <button className="btn btn-ghost" onClick={handleSignOut}>Sign Out</button>
        </div>
      </div>

      {error && <div className="banner-err">{error}</div>}

      {isAdmin && activeTab === "admin_feedback" ? (
        <AdminFeedbackPanel
          token={auth.access_token}
          onUnauthorized={handleError}
          onAuditChanged={() => refreshAudit(auth.access_token)}
        />
      ) : (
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
                <div className="row" style={{ marginTop: 14, flexWrap: "wrap", gap: 8 }}>
                  <button className="btn btn-ok" onClick={handleApprove} disabled={busy || Boolean(approval)}>
                    {approval ? "Approved" : "Approve SQL"}
                  </button>
                  <button className="btn btn-err" onClick={handleReject} disabled={busy}>
                    Reject
                  </button>
                  <button className="btn" onClick={handleExecute} disabled={busy || !approval}>
                    Execute Approved SQL
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => setShowFlagForm((prev) => !prev)}
                    disabled={busy}
                  >
                    {flaggedRecord ? "Flag Again" : "Flag Incorrect SQL"}
                  </button>
                  {approval && (
                    <span className="badge badge-ok">
                      Approval ID: {approval.approval_id.slice(0, 8)}… (expires {new Date(approval.expires_at).toLocaleTimeString()})
                    </span>
                  )}
                  {flaggedRecord && (
                    <span className="badge badge-warn">
                      Flagged ({flaggedRecord.status}) · ID {flaggedRecord.feedback_id.slice(0, 8)}…
                    </span>
                  )}
                </div>
              )}

              {queryResult.status === "sql_ready" && (() => {
                const effectiveStatus = execStatus?.status || (approval ? "APPROVED" : "AWAITING_APPROVAL");
                const isRunning = effectiveStatus === "RUNNING";
                const badgeClass =
                  effectiveStatus === "COMPLETED" || effectiveStatus === "APPROVED"
                    ? "badge-ok"
                    : effectiveStatus === "RUNNING" || effectiveStatus === "AWAITING_APPROVAL"
                    ? "badge-warn"
                    : "badge-err";
                const statusMessage =
                  execStatus?.message ||
                  (approval
                    ? "Ready to execute approved SQL."
                    : "Approve SQL to enable execution.");
                const elapsedLabel = execStatus
                  ? execStatus.elapsedMs < 1000
                    ? `${execStatus.elapsedMs} ms`
                    : `${(execStatus.elapsedMs / 1000).toFixed(2)}s`
                  : "0 ms";
                return (
                  <div
                    className="row"
                    style={{
                      marginTop: 12,
                      padding: "10px 12px",
                      borderRadius: 8,
                      border: "1px solid var(--border)",
                      background: "var(--surface-alt)",
                      justifyContent: "space-between",
                      gap: 10,
                    }}
                  >
                    <div className="row" style={{ gap: 8 }}>
                      <span className={`badge ${badgeClass}`}>{effectiveStatus}</span>
                      {execStatus?.executionId && (
                        <span className="muted">
                          ID: <code>{execStatus.executionId.slice(0, 8)}…</code> · {elapsedLabel}
                        </span>
                      )}
                      <span className="muted">{statusMessage}</span>
                    </div>
                    <button
                      type="button"
                      className="btn btn-err"
                      onClick={handleCancelExecution}
                      disabled={!isRunning}
                    >
                      Cancel Execution
                    </button>
                  </div>
                );
              })()}

              {queryResult.status === "sql_ready" && showFlagForm && (
                <form
                  onSubmit={handleSubmitFlag}
                  style={{
                    marginTop: 12,
                    padding: 12,
                    border: "1px solid rgba(148,163,184,0.3)",
                    borderRadius: 8,
                  }}
                >
                  <div style={{ marginBottom: 8 }}>
                    <label>Issue Category</label>
                    <select value={flagCategory} onChange={(e) => setFlagCategory(e.target.value)}>
                      <option value="WRONG_RESULTS">Wrong Results</option>
                      <option value="WRONG_FILTERS">Wrong Filters</option>
                      <option value="WRONG_JOIN">Wrong Join</option>
                      <option value="WRONG_AGGREGATION">Wrong Aggregation</option>
                      <option value="SYNTAX_OR_EXECUTION_ERROR">Syntax / Execution Error</option>
                      <option value="OTHER">Other</option>
                    </select>
                  </div>
                  <div style={{ marginBottom: 8 }}>
                    <label>What is wrong with the generated SQL?</label>
                    <textarea
                      value={flagComment}
                      onChange={(e) => setFlagComment(e.target.value)}
                      placeholder="Describe the issue..."
                      rows={2}
                      required
                    />
                  </div>
                  <div style={{ marginBottom: 10 }}>
                    <label>Expected Behavior (optional)</label>
                    <input
                      value={flagExpected}
                      onChange={(e) => setFlagExpected(e.target.value)}
                      placeholder="e.g., Should filter by status = 'Active' and group by branch"
                    />
                  </div>
                  <div className="row" style={{ gap: 8 }}>
                    <button type="submit" className="btn btn-err" disabled={busy}>
                      Submit Flag to Admin
                    </button>
                    <button type="button" className="btn btn-ghost" onClick={() => setShowFlagForm(false)}>
                      Cancel
                    </button>
                  </div>
                </form>
              )}
            </div>
          )}

          {execResult && (
            <div className="card">
              <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                <h2 style={{ margin: 0 }}>Execution Results</h2>
                <div className="row">
                  <span className="badge badge-ok">
                    {execResult.row_count} rows · {execResult.execution_ms} ms {execResult.truncated ? "(truncated)" : ""}
                  </span>
                  <button
                    type="button"
                    className={`btn ${resultView === "table" ? "" : "btn-ghost"}`}
                    onClick={() => setResultView("table")}
                  >
                    Table
                  </button>
                  <button
                    type="button"
                    className={`btn ${resultView === "chart" ? "" : "btn-ghost"}`}
                    onClick={() => setResultView("chart")}
                    disabled={!execResult.columns?.length || !execResult.rows?.length}
                  >
                    Chart
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={handleDownloadCsv}
                    disabled={!execResult.columns?.length}
                  >
                    Download CSV
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={handleDownloadExcel}
                    disabled={!execResult.columns?.length}
                  >
                    Download Excel
                  </button>
                </div>
              </div>
              {execResult.truncated && (
                <div className="badge badge-warn" style={{ marginBottom: 8 }}>
                  Result set is truncated to {execResult.row_count} rows; downloads and charts reflect only the displayed rows.
                </div>
              )}
              {resultView === "chart" ? (
                <ChartPanel
                  columns={execResult.columns}
                  rows={execResult.rows}
                  columnTypes={execResult.column_types || {}}
                  onVisualize={handleVisualize}
                />
              ) : (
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
              )}
            </div>
          )}
        </div>
      </div>
      )}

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
