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
      const session = saved ? JSON.parse(saved) : null;
      return session?.expires_at && new Date(session.expires_at).getTime() > Date.now() ? session : null;
    } catch {
      return null;
    }
  });
  const [activeView, setActiveView] = useState("query");
  const [adminSection, setAdminSection] = useState("users");
  const [historySection, setHistorySection] = useState("history");
  const [historySearch, setHistorySearch] = useState("");

  const [userId, setUserId] = useState("alice");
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
      const session = await api.developmentLogin(userId.trim());
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
      setAuth(session);
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }


  // Track execution duration and poll the backend for execution status.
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
        // Ignore transient 404 before server registers execution.
      }
    }, 1000);

    return () => {
      clearInterval(timerId);
      clearInterval(pollId);
    };
  }, [execStatus?.status, execStatus?.executionId, auth?.access_token]);

  // Automatically clear the session when its expiry time is reached.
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

  // Sign out locally and invalidate the server session.
  async function handleSignOut() {
    if (execAbortRef.current) {
      execAbortRef.current.abort();
      execAbortRef.current = null;
    }

    if (auth?.access_token) {
      try {
        await api.logout(auth.access_token);
      } catch {
        setError("Local session cleared, but the server could not confirm logout.");
      }
    }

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
      setExecStatus(null);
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
          <h2>NL2SQL Local Test Login</h2>
          <p className="muted">Development test identity: alice</p>
          {error && <div className="banner-err">{error}</div>}
          <form onSubmit={handleLogin}>
            <div style={{ marginBottom: 12 }}>
              <label>User ID</label>
              <input
                value={userId}
                onChange={(e) => setUserId(e.target.value)}
                required
              />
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
                  } else if (
                    nextRole === "analyst" &&
                    userId.trim() === "admin_1"
                  ) {
                    setUserId("analyst_1");
                  }
                }}
              >
                <option value="analyst">analyst</option>
                <option value="admin">admin</option>
              </select>

              <div className="muted" style={{ marginTop: 4 }}>
                When PostgreSQL RBAC is enabled, the effective role comes from
                the user's DB assignment (e.g., <code>admin_1</code> for <code>admin</code>).
              </div>
            </div>

            <button
              className="btn"
              type="submit"
              disabled={busy}
              style={{ width: "100%" }}
            >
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
          <button className="btn btn-ghost" onClick={() => setActiveView("query")}>Query</button>
          <button className="btn btn-ghost" onClick={() => setActiveView("history")}>History & Saved</button>
          {hasAdminAccess && (
            <button className="btn btn-ghost" onClick={() => setActiveView("admin")}>Administration</button>
          )}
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
      ) : activeView === "query" ? (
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
                <div className="row" style={{ gap: 6 }}>
                  {queryResult.cache_hit && (
                    <span
                      className="badge badge-info"
                      title={
                        queryResult.cache_hit_type === "semantic" && queryResult.cache_similarity != null
                          ? `Served from semantic query cache (cosine similarity ${(queryResult.cache_similarity * 100).toFixed(1)}%)`
                          : "Served from exact query cache"
                      }
                    >
                      Cache Hit ·{" "}
                      {queryResult.cache_hit_type === "semantic"
                        ? `Semantic${
                            queryResult.cache_similarity != null
                              ? ` (${(queryResult.cache_similarity * 100).toFixed(1)}%)`
                              : ""
                          }`
                        : "Exact"}
                    </span>
                  )}
                  <span className={`badge ${queryResult.status === "sql_ready" ? "badge-ok" : "badge-err"}`}>
                    {queryResult.status} · {queryResult.dialect}
                  </span>
                </div>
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
                  <button
                    className="btn btn-ghost"
                    onClick={handleSaveQuery}
                    disabled={busy || !queryResult.query_version_id}
                  >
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
      ) : null}

      {activeView === "history" && <section className="history-page">
        <div className="history-heading">
          <div>
            <div className="admin-eyebrow">WORKSPACE / QUERY LIBRARY</div>
            <h1>History &amp; Saved</h1>
            <p>Review previous queries, reuse results and manage saved query versions.</p>
          </div>
          <div className="history-heading-actions">
            <button className="btn btn-ghost" onClick={() => {
              refreshQueryHistory(auth.access_token);
              refreshSavedQueries(auth.access_token);
            }}>Refresh all</button>
          </div>
        </div>

        <div className="history-stats">
          <div className="history-stat">
            <span>Total queries</span>
            <strong>{queryHistory.length}</strong>
            <small>Previously generated queries</small>
          </div>
          <div className="history-stat">
            <span>Saved queries</span>
            <strong>{savedQueries.length}</strong>
            <small>Your reusable query library</small>
          </div>
          <div className="history-stat">
            <span>Saved versions</span>
            <strong>{savedQueries.reduce((total, item) => total + Number(item.latest_version || 0), 0)}</strong>
            <small>Across all saved queries</small>
          </div>
        </div>

        <div className="history-tabs">
          <button
            className={`history-tab ${historySection === "history" ? "active" : ""}`}
            onClick={() => setHistorySection("history")}
          >
            Query History <span>{queryHistory.length}</span>
          </button>
          <button
            className={`history-tab ${historySection === "saved" ? "active" : ""}`}
            onClick={() => setHistorySection("saved")}
          >
            Saved Queries <span>{savedQueries.length}</span>
          </button>
        </div>

        {historySection === "history" && <div className="history-panel">
          <div className="history-panel-heading">
            <div>
              <h2>Query History</h2>
              <p>Find and reuse queries you have previously generated.</p>
            </div>
            <button className="btn btn-ghost" onClick={() => refreshQueryHistory(auth.access_token)}>Refresh history</button>
          </div>

          <div className="history-search">
            <input
              value={historySearch}
              onChange={(e) => setHistorySearch(e.target.value)}
              placeholder="Search by question, SQL or status..."
            />
            <span>{queryHistory.filter((item) => `${item.question || ""} ${item.sql || ""} ${item.status || ""}`.toLowerCase().includes(historySearch.toLowerCase())).length} results</span>
          </div>

          <div className="history-list">
            {queryHistory.filter((item) =>
              `${item.question || ""} ${item.sql || ""} ${item.status || ""}`.toLowerCase().includes(historySearch.toLowerCase())
            ).map((item) => (
              <article className="history-query-card" key={item.history_id}>
                <div className="history-query-main">
                  <div className="history-query-meta">
                    <span className="badge">{item.status || "Unknown"}</span>
                    <span>{new Date(item.created_at).toLocaleString()}</span>
                  </div>
                  <h3>{item.question || "Untitled query"}</h3>
                  <details className="history-sql-details">
                    <summary>{item.sql ? "View generated SQL" : "No SQL available"}</summary>
                    {item.sql && <pre>{item.sql}</pre>}
                  </details>
                </div>
                <div className="history-query-actions">
                  <button className="btn" onClick={() => reuseQuery(item)}>Reuse query</button>
                  <button className="btn btn-err" onClick={async () => {
                    if (!window.confirm("Delete this query from history?")) return;
                    try {
                      await api.deleteQueryHistory(item.history_id, auth.access_token);
                      await refreshQueryHistory(auth.access_token);
                    } catch (err) { handleError(err); }
                  }}>Delete</button>
                </div>
              </article>
            ))}
            {queryHistory.length === 0 && (
              <div className="history-empty">
                <strong>No query history yet</strong>
                <p>Queries you generate will appear here.</p>
              </div>
            )}
            {queryHistory.length > 0 && !queryHistory.some((item) =>
              `${item.question || ""} ${item.sql || ""} ${item.status || ""}`.toLowerCase().includes(historySearch.toLowerCase())
            ) && (
              <div className="history-empty">
                <strong>No matching queries</strong>
                <p>Try a different search term.</p>
              </div>
            )}
          </div>
        </div>}

        {historySection === "saved" && <div className="history-panel">
          <div className="history-panel-heading">
            <div>
              <h2>Saved Queries</h2>
              <p>Manage reusable queries and maintain their version history.</p>
            </div>
            <button className="btn btn-ghost" onClick={() => refreshSavedQueries(auth.access_token)}>Refresh saved</button>
          </div>

          {!queryResult?.query_version_id && (
            <div className="history-info">
              Run a query first to enable saving its current result as a new version of an existing saved query.
            </div>
          )}

          {savedQueries.length === 0 && (
            <div className="history-empty">
              <strong>Your saved library is empty</strong>
              <p>Save a generated query to make it available here for reuse.</p>
              <small>PostgreSQL persistence must be configured for saved queries.</small>
            </div>
          )}

          <div className="history-saved-grid">
            {savedQueries.map((item) => (
              <article className="history-saved-card" key={item.saved_query_id}>
                <div className="history-saved-heading">
                  <div>
                    <span className="history-card-eyebrow">SAVED QUERY</span>
                    <h3>{item.name}</h3>
                  </div>
                  <span className="history-version-pill">v{item.latest_version || 0}</span>
                </div>

                <p className="history-saved-question">{item.question || "No question description available."}</p>

                <div className="history-saved-actions">
                  <button className="btn" onClick={() => loadSavedVersions(item.saved_query_id)}>Reuse latest</button>
                  <button className="btn btn-ghost" onClick={() => fetchSavedVersions(item.saved_query_id)}>View versions</button>
                  <button className="btn btn-ghost" disabled={!queryResult?.query_version_id} onClick={async () => {
                    try {
                      await api.appendSavedQueryVersion(item.saved_query_id, queryResult.query_version_id, auth.access_token);
                      await refreshSavedQueries(auth.access_token);
                      await fetchSavedVersions(item.saved_query_id);
                    } catch (err) { handleError(err); }
                  }}>Add current version</button>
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

                {savedQueryVersions[item.saved_query_id] && (
                  <div className="history-version-list">
                    <div className="history-version-heading">Version history</div>
                    {savedQueryVersions[item.saved_query_id].length === 0 && (
                      <p className="muted">No versions available.</p>
                    )}
                    {savedQueryVersions[item.saved_query_id].map((version) => (
                      <div className="history-version-row" key={version.version_number}>
                        <div>
                          <strong>Version {version.version_number}</strong>
                          <span>{new Date(version.created_at).toLocaleString()}</span>
                        </div>
                        <button className="btn btn-ghost" onClick={() => reuseSavedVersion(version)}>Reuse</button>
                      </div>
                    ))}
                  </div>
                )}
              </article>
            ))}
          </div>
        </div>}
      </section>}

      {activeView === "admin" && hasAdminAccess && <section className="admin-page">
        <div className="admin-heading">
          <div>
            <div className="admin-eyebrow">WORKSPACE / ADMINISTRATION</div>
            <h1>Administration</h1>
            <p>Manage users, access policies and application activity.</p>
          </div>
          <button className="btn btn-ghost" onClick={() => {
            refreshAdminData(auth.access_token);
            refreshAudit(auth.access_token);
          }}>Refresh data</button>
        </div>

        <div className="admin-stats">
          <div className="admin-stat">
            <span>Total users</span>
            <strong>{users.length}</strong>
            <small>Registered accounts</small>
          </div>
          <div className="admin-stat">
            <span>Active users</span>
            <strong>{users.filter((u) => u.is_active).length}</strong>
            <small>Enabled accounts</small>
          </div>
          <div className="admin-stat">
            <span>Defined roles</span>
            <strong>{roles.length}</strong>
            <small>Access policies</small>
          </div>
          <div className="admin-stat">
            <span>Audit events</span>
            <strong>{auditEvents.length}</strong>
            <small>Available activity records</small>
          </div>
        </div>

        <div className="admin-tabs" role="tablist" aria-label="Administration sections">
          <button className={adminSection === "users" ? "admin-tab active" : "admin-tab"}
            onClick={() => setAdminSection("users")} role="tab"
            aria-selected={adminSection === "users"}>
            <span>01</span> Users
          </button>
          <button className={adminSection === "roles" ? "admin-tab active" : "admin-tab"}
            onClick={() => setAdminSection("roles")} role="tab"
            aria-selected={adminSection === "roles"}>
            <span>02</span> Roles & Permissions
          </button>
          <button className={adminSection === "audit" ? "admin-tab active" : "admin-tab"}
            onClick={() => setAdminSection("audit")} role="tab"
            aria-selected={adminSection === "audit"}>
            <span>03</span> Audit Logs
          </button>
        </div>

        {adminSection === "users" && <div className="admin-section">
          <div className="admin-section-heading">
            <div>
              <h2>User Management</h2>
              <p>Create accounts, assign roles and manage account access.</p>
            </div>
            <span className="admin-count">{users.length} users</span>
          </div>

          <div className="admin-panel">
            <h3>Create a user</h3>
            <p className="muted">Add a user account and assign its initial role.</p>
            <form onSubmit={createUser} className="admin-create-form">
              {["user_id", "username", "display_name", "sso_subject"].map((field) => (
                <div key={field}>
                  <label>{field.replaceAll("_", " ")}</label>
                  <input required={field !== "display_name"}
                    placeholder={field.replaceAll("_", " ")}
                    value={newUser[field]}
                    onChange={(e) => setNewUser((previous) => ({
                      ...previous, [field]: e.target.value
                    }))} />
                </div>
              ))}
              <div>
                <label>Initial role</label>
                <select required value={newUser.role}
                  onChange={(e) => setNewUser((previous) => ({
                    ...previous, role: e.target.value
                  }))}>
                  <option value="">Select role</option>
                  {roles.map((r) => <option key={r.role_name} value={r.role_name}>{r.role_name}</option>)}
                </select>
              </div>
              <div className="admin-form-action">
                <button className="btn" type="submit" disabled={busy}>Create user</button>
              </div>
            </form>
          </div>

          <div className="admin-panel">
            <div className="admin-section-heading compact">
              <div>
                <h3>User directory</h3>
                <p className="muted">Manage existing accounts and their assigned roles.</p>
              </div>
            </div>
            <div className="table-wrap admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>User account</th>
                    <th>Assigned roles</th>
                    <th>MFA</th>
                    <th>Account status</th>
                    <th>Update role assignment</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((item) => (
                    <tr key={item.user_id}>
                      <td>
                        <strong>{item.display_name || item.username}</strong>
                        <span className="admin-subtext">{item.user_id}</span>
                      </td>
                      <td><div className="admin-role-tags">
                        {item.roles.map((r) => <span className="admin-role-tag" key={r}>{r}</span>)}
                      </div></td>
                      <td><span className={item.mfa_enabled ? "status-pill status-on" : "status-pill"}>
                        {item.mfa_enabled ? "Required" : "Not required"}
                      </span></td>
                      <td><span className={item.is_active ? "status-pill status-on" : "status-pill status-off"}>
                        {item.is_active ? "Active" : "Disabled"}
                      </span></td>
                      <td>
                        <select className="admin-role-select" multiple value={item.roles}
                          aria-label={`Roles for ${item.user_id}`}
                          onChange={(e) => saveUserRoles(
                            item.user_id,
                            Array.from(e.target.selectedOptions, (o) => o.value)
                          )}>
                          {roles.map((r) => <option key={r.role_name} value={r.role_name}>{r.role_name}</option>)}
                        </select>
                        <span className="admin-help">Use Ctrl to select multiple roles.</span>
                      </td>
                      <td>
                        <button className={item.is_active ? "btn btn-ghost btn-small" : "btn btn-small"}
                          onClick={async () => {
                            try {
                              await api.updateUserStatus(item.user_id, !item.is_active, auth.access_token);
                              await refreshAdminData(auth.access_token);
                            } catch (err) { handleError(err); }
                          }}>
                          {item.is_active ? "Disable" : "Enable"}
                        </button>
                      </td>
                    </tr>
                  ))}
                  {users.length === 0 && <tr><td colSpan={6} className="admin-empty">No users found.</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
        </div>}

        {adminSection === "roles" && <div className="admin-section">
          <div className="admin-section-heading">
            <div>
              <h2>Roles & Permissions</h2>
              <p>Define access boundaries and execution policies for each role.</p>
            </div>
            <span className="admin-count">{roles.length} roles</span>
          </div>

          <div className="admin-panel">
            <h3>Create a role</h3>
            <p className="muted">Define a new role and its initial access policy using JSON.</p>
            <form onSubmit={createRole} className="admin-role-create">
              <div>
                <label>Role name</label>
                <input value={newRoleName} onChange={(e) => setNewRoleName(e.target.value)}
                  placeholder="e.g. reporting_analyst" required />
              </div>
              <div>
                <label>Initial policy (JSON)</label>
                <textarea rows={7} value={newRolePolicy}
                  onChange={(e) => setNewRolePolicy(e.target.value)} />
              </div>
              <button className="btn" type="submit">Create role</button>
            </form>
          </div>

          <div className="admin-section-heading">
            <div>
              <h3>Existing role policies</h3>
              <p>Review and update the permissions assigned to each role.</p>
            </div>
          </div>
          <div className="admin-role-grid">
            {roles.map((roleItem) => (
              <div className="admin-panel admin-role-card" key={roleItem.role_name}>
                <div className="admin-role-card-heading">
                  <div>
                    <span className="admin-eyebrow">ACCESS POLICY</span>
                    <h3>{roleItem.role_name}</h3>
                  </div>
                  <span className="admin-count">Role</span>
                </div>
                <label>Policy configuration (JSON)</label>
                <textarea className="admin-policy-editor" rows={12}
                  spellCheck={false}
                  value={roleDrafts[roleItem.role_name] || ""}
                  onChange={(e) => setRoleDrafts((previous) => ({
                    ...previous, [roleItem.role_name]: e.target.value
                  }))} />
                <div className="admin-role-actions">
                  <button className="btn" onClick={() => saveRoleDraft(roleItem.role_name)}>
                    Save policy
                  </button>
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
            {roles.length === 0 && <div className="admin-panel admin-empty">No roles found.</div>}
          </div>
        </div>}

        {adminSection === "audit" && <div className="admin-section">
          <div className="admin-section-heading">
            <div>
              <h2>Audit Logs</h2>
              <p>Review recorded application activity and security events.</p>
            </div>
            <button className="btn btn-ghost" onClick={() => refreshAudit(auth.access_token)}>
              Refresh logs
            </button>
          </div>
          <div className="admin-panel">
            <div className="admin-audit-summary">
              <span>{auditEvents.length} events available</span>
              <span>Times shown in your local timezone</span>
            </div>
            <div className="table-wrap admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>Timestamp</th><th>Event</th><th>Outcome</th>
                    <th>Connection</th><th>Approval reference</th><th>Details</th>
                  </tr>
                </thead>
                <tbody>
                  {auditEvents.map((ev, idx) => (
                    <tr key={idx}>
                      <td>{new Date(ev.timestamp).toLocaleString()}</td>
                      <td><span className="badge">{ev.event_type}</span></td>
                      <td>{ev.outcome}</td>
                      <td>{ev.connection_id || "-"}</td>
                      <td>{ev.approval_id ? `${ev.approval_id.slice(0, 8)}?` : "-"}</td>
                      <td className="admin-audit-details">{JSON.stringify(ev.details)}</td>
                    </tr>
                  ))}
                  {auditEvents.length === 0 && <tr><td colSpan={6} className="admin-empty">No audit events available.</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
        </div>}
      </section>}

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
