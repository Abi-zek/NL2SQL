import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api.js";

const STATUS_OPTIONS = ["OPEN", "IN_REVIEW", "RESOLVED", "DISMISSED"];

function statusBadgeClass(status) {
  if (status === "RESOLVED") return "badge badge-ok";
  if (status === "OPEN") return "badge badge-err";
  if (status === "IN_REVIEW") return "badge badge-warn";
  return "badge";
}

export default function AdminFeedbackPanel({ token, onUnauthorized, onAuditChanged }) {
  const [items, setItems] = useState([]);
  const [summary, setSummary] = useState({ TOTAL: 0, OPEN: 0, IN_REVIEW: 0, RESOLVED: 0, DISMISSED: 0 });
  const [statusFilter, setStatusFilter] = useState("");
  const [selected, setSelected] = useState(null);
  const [editStatus, setEditStatus] = useState("IN_REVIEW");
  const [editNotes, setEditNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const loadData = useCallback(async () => {
    setError("");
    setBusy(true);
    try {
      const [listRes, sumRes] = await Promise.all([
        api.listAdminFeedback(token, statusFilter),
        api.getAdminFeedbackSummary(token),
      ]);
      setItems(listRes);
      setSummary(sumRes);
      setSelected((prev) => {
        if (!prev) return listRes[0] || null;
        return listRes.find((i) => i.feedback_id === prev.feedback_id) || listRes[0] || null;
      });
    } catch (err) {
      if (err?.status === 401 && onUnauthorized) {
        onUnauthorized(err);
      } else {
        setError(err.message || "Failed to load feedback.");
      }
    } finally {
      setBusy(false);
    }
  }, [token, statusFilter, onUnauthorized]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  useEffect(() => {
    if (selected) {
      setEditStatus(selected.status);
      setEditNotes(selected.admin_notes || "");
      setNotice("");
    }
  }, [selected]);

  async function handleSaveReview(e) {
    e.preventDefault();
    if (!selected) return;
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const updated = await api.updateAdminFeedback(
        selected.feedback_id,
        { status: editStatus, admin_notes: editNotes },
        token
      );
      setSelected(updated);
      setNotice(`Saved review (${updated.status}).`);
      await loadData();
      if (onAuditChanged) await onAuditChanged();
    } catch (err) {
      if (err?.status === 401 && onUnauthorized) {
        onUnauthorized(err);
      } else {
        setError(err.message || "Failed to save review.");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
          <div>
            <h2 style={{ margin: 0 }}>Admin Feedback Review Dashboard</h2>
            <p className="muted" style={{ margin: "4px 0 0" }}>
              Triage incorrect SQL reports submitted by users and track resolution notes.
            </p>
          </div>
          <div className="row" style={{ gap: 8 }}>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              style={{ width: 160 }}
            >
              <option value="">All Statuses</option>
              {STATUS_OPTIONS.map((st) => (
                <option key={st} value={st}>
                  {st}
                </option>
              ))}
            </select>
            <button type="button" className="btn btn-ghost" onClick={loadData} disabled={busy}>
              Refresh
            </button>
          </div>
        </div>

        <div className="row" style={{ gap: 8, marginTop: 12, flexWrap: "wrap" }}>
          <span className="badge">Total: {summary.TOTAL ?? 0}</span>
          <span className="badge badge-err">Open: {summary.OPEN ?? 0}</span>
          <span className="badge badge-warn">In Review: {summary.IN_REVIEW ?? 0}</span>
          <span className="badge badge-ok">Resolved: {summary.RESOLVED ?? 0}</span>
          <span className="badge">Dismissed: {summary.DISMISSED ?? 0}</span>
        </div>

        {error && <div className="banner-err" style={{ marginTop: 12 }}>{error}</div>}
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(360px, 1fr))", gap: 16 }}>
        <div className="card">
          <h2>Flagged Queries ({items.length})</h2>
          {items.length === 0 ? (
            <p className="muted">No flagged SQL reports match the current filter.</p>
          ) : (
            <div className="table-wrap" style={{ maxHeight: 420 }}>
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>User</th>
                    <th>Category</th>
                    <th>Status</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((item) => (
                    <tr
                      key={item.feedback_id}
                      style={{
                        background:
                          selected?.feedback_id === item.feedback_id ? "rgba(59, 130, 246, 0.12)" : undefined,
                      }}
                    >
                      <td>{new Date(item.created_at).toLocaleString()}</td>
                      <td>{item.reported_by}</td>
                      <td><span className="badge">{item.category}</span></td>
                      <td><span className={statusBadgeClass(item.status)}>{item.status}</span></td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-ghost"
                          onClick={() => setSelected(item)}
                        >
                          Inspect
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="card">
          <h2>Report Details & Resolution</h2>
          {!selected ? (
            <p className="muted">Select a flagged report to inspect the SQL and submit a review.</p>
          ) : (
            <div>
              <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                <span className="muted">
                  ID: <code>{selected.feedback_id.slice(0, 8)}…</code> · Reported by <strong>{selected.reported_by}</strong>
                </span>
                <span className={statusBadgeClass(selected.status)}>{selected.status}</span>
              </div>

              {selected.connection_id && (
                <div className="muted" style={{ marginBottom: 6 }}>
                  <strong>Connection:</strong> {selected.connection_id}
                </div>
              )}

              {selected.question && (
                <div style={{ marginBottom: 8 }}>
                  <strong>User Question:</strong>
                  <div className="muted">{selected.question}</div>
                </div>
              )}

              {selected.sql_text && (
                <div style={{ marginBottom: 8 }}>
                  <strong>Generated SQL:</strong>
                  <pre className="sql-pre" style={{ marginTop: 4 }}>{selected.sql_text}</pre>
                </div>
              )}

              {selected.comment && (
                <div style={{ marginBottom: 8 }}>
                  <strong>User Comment:</strong>
                  <div className="muted">{selected.comment}</div>
                </div>
              )}

              {selected.expected_behavior && (
                <div style={{ marginBottom: 8 }}>
                  <strong>Expected Behavior:</strong>
                  <div className="muted">{selected.expected_behavior}</div>
                </div>
              )}

              {selected.reviewed_by && (
                <div className="muted" style={{ marginBottom: 8 }}>
                  Last reviewed by <strong>{selected.reviewed_by}</strong> at{" "}
                  {new Date(selected.updated_at).toLocaleString()}
                </div>
              )}

              {notice && (
                <div className="badge badge-ok" style={{ marginBottom: 8 }}>
                  {notice}
                </div>
              )}

              <form onSubmit={handleSaveReview} style={{ marginTop: 10 }}>
                <div style={{ marginBottom: 10 }}>
                  <label>Review Status</label>
                  <select value={editStatus} onChange={(e) => setEditStatus(e.target.value)}>
                    {STATUS_OPTIONS.map((st) => (
                      <option key={st} value={st}>
                        {st}
                      </option>
                    ))}
                  </select>
                </div>
                <div style={{ marginBottom: 10 }}>
                  <label>Admin Notes</label>
                  <textarea
                    value={editNotes}
                    onChange={(e) => setEditNotes(e.target.value)}
                    placeholder="Document root cause, semantic fix, or resolution..."
                    rows={3}
                  />
                </div>
                <button type="submit" className="btn" disabled={busy}>
                  {busy ? "Saving..." : "Save Review"}
                </button>
              </form>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
