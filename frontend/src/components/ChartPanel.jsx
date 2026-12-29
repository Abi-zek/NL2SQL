import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  AGGREGATIONS,
  CHART_COLORS,
  CHART_TYPES,
  getDefaultChartConfig,
  inferColumnKind,
  validateChartConfig,
} from "../utils/chart.js";

export default function ChartPanel({ columns, rows, columnTypes = {}, onVisualize }) {
  const [config, setConfig] = useState(() => getDefaultChartConfig(columns, rows, columnTypes));
  const lastTrackedKeyRef = useRef("");

  useEffect(() => {
    setConfig(getDefaultChartConfig(columns, rows, columnTypes));
    lastTrackedKeyRef.current = "";
  }, [columns, rows, columnTypes]);

  const columnKinds = useMemo(
    () => Object.fromEntries(columns.map((c) => [c, inferColumnKind(c, rows, columnTypes)])),
    [columns, rows, columnTypes]
  );

  const validation = useMemo(
    () => validateChartConfig(config, columns, rows, columnTypes),
    [config, columns, rows, columnTypes]
  );

  useEffect(() => {
    if (!validation.valid || !onVisualize) return;
    const key = JSON.stringify({
      chartType: config.chartType,
      xAxis: config.xAxis,
      yAxis: config.yAxis,
      aggregation: config.aggregation,
      pieTopN: config.pieTopN,
    });
    if (key === lastTrackedKeyRef.current) return;
    lastTrackedKeyRef.current = key;
    onVisualize(config, validation.data.length);
  }, [validation.valid, validation.data.length, config, onVisualize]);

  const metricLabel = config.aggregation === "count" ? `count(${config.yAxis})` : `${config.aggregation}(${config.yAxis})`;

  return (
    <div>
      <div className="row" style={{ gap: 10, flexWrap: "wrap", marginBottom: 12 }}>
        <div style={{ minWidth: 120 }}>
          <label>Chart Type</label>
          <select
            value={config.chartType}
            onChange={(e) => setConfig((prev) => ({ ...prev, chartType: e.target.value }))}
          >
            {CHART_TYPES.map((t) => (
              <option key={t} value={t}>
                {t.charAt(0).toUpperCase() + t.slice(1)}
              </option>
            ))}
          </select>
        </div>

        <div style={{ minWidth: 160 }}>
          <label>{config.chartType === "pie" ? "Category (Slice)" : "X-Axis (Category)"}</label>
          <select
            value={config.xAxis}
            onChange={(e) => setConfig((prev) => ({ ...prev, xAxis: e.target.value }))}
          >
            {columns.map((col) => (
              <option key={col} value={col}>
                {col} ({columnKinds[col]})
              </option>
            ))}
          </select>
        </div>

        <div style={{ minWidth: 160 }}>
          <label>{config.chartType === "pie" ? "Value" : "Y-Axis (Metric)"}</label>
          <select
            value={config.yAxis}
            onChange={(e) => setConfig((prev) => ({ ...prev, yAxis: e.target.value }))}
          >
            {columns.map((col) => (
              <option key={col} value={col}>
                {col} ({columnKinds[col]})
              </option>
            ))}
          </select>
        </div>

        <div style={{ minWidth: 120 }}>
          <label>Aggregation</label>
          <select
            value={config.aggregation}
            onChange={(e) => setConfig((prev) => ({ ...prev, aggregation: e.target.value }))}
          >
            {AGGREGATIONS.map((agg) => (
              <option key={agg} value={agg}>
                {agg.toUpperCase()}
              </option>
            ))}
          </select>
        </div>

        {config.chartType === "pie" && (
          <div style={{ minWidth: 120 }}>
            <label>Pie Top N</label>
            <select
              value={config.pieTopN}
              onChange={(e) => setConfig((prev) => ({ ...prev, pieTopN: Number(e.target.value) }))}
            >
              <option value={5}>Top 5 + Other</option>
              <option value={10}>Top 10 + Other</option>
              <option value={12}>Top 12 + Other</option>
              <option value={0}>Show All</option>
            </select>
          </div>
        )}
      </div>

      {validation.errors.length > 0 && (
        <div className="banner-err" style={{ marginBottom: 10 }}>
          {validation.errors.map((err, idx) => (
            <div key={idx}>{err}</div>
          ))}
        </div>
      )}

      {validation.warnings.length > 0 && (
        <div style={{ marginBottom: 10 }}>
          {validation.warnings.map((warn, idx) => (
            <div key={idx} className="badge badge-warn" style={{ marginRight: 6 }}>
              {warn}
            </div>
          ))}
        </div>
      )}

      {validation.valid && (
        <div style={{ width: "100%", height: 320 }}>
          <ResponsiveContainer width="100%" height="100%">
            {config.chartType === "bar" ? (
              <BarChart data={validation.data} margin={{ top: 10, right: 20, left: 10, bottom: 24 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(148,163,184,0.25)" />
                <XAxis dataKey="name" tick={{ fontSize: 12 }} />
                <YAxis tick={{ fontSize: 12 }} />
                <Tooltip />
                <Legend />
                <Bar dataKey="value" name={metricLabel} fill={CHART_COLORS[0]} radius={[4, 4, 0, 0]} />
              </BarChart>
            ) : config.chartType === "line" ? (
              <LineChart data={validation.data} margin={{ top: 10, right: 20, left: 10, bottom: 24 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(148,163,184,0.25)" />
                <XAxis dataKey="name" tick={{ fontSize: 12 }} />
                <YAxis tick={{ fontSize: 12 }} />
                <Tooltip />
                <Legend />
                <Line
                  type="monotone"
                  dataKey="value"
                  name={metricLabel}
                  stroke={CHART_COLORS[1]}
                  strokeWidth={2}
                  dot={{ r: 3 }}
                />
              </LineChart>
            ) : (
              <PieChart>
                <Tooltip />
                <Legend />
                <Pie
                  data={validation.data}
                  dataKey="value"
                  nameKey="name"
                  cx="50%"
                  cy="50%"
                  outerRadius={105}
                  label={({ name, percent }) => `${name}: ${(percent * 100).toFixed(1)}%`}
                >
                  {validation.data.map((_, idx) => (
                    <Cell key={idx} fill={CHART_COLORS[idx % CHART_COLORS.length]} />
                  ))}
                </Pie>
              </PieChart>
            )}
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}
