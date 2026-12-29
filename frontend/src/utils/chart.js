export const CHART_TYPES = ["bar", "line", "pie"];
export const AGGREGATIONS = ["sum", "avg", "count", "min", "max"];
export const CHART_COLORS = [
  "#3b82f6",
  "#10b981",
  "#f59e0b",
  "#ef4444",
  "#8b5cf6",
  "#06b6d4",
  "#ec4899",
  "#84cc16",
  "#f97316",
  "#6366f1",
  "#14b8a6",
  "#a855f7",
];

const NUMERIC_SQL_TYPE_RE = /\b(int\d*|integer|smallint|bigint|numeric|decimal|real|float\d*|double|serial\d*|money)\b/i;
const TEMPORAL_SQL_TYPE_RE = /\b(date|time|timestamp|timestamptz)\b/i;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}([T\s]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?$/;

export function toNumber(value) {
  if (value === null || value === undefined || typeof value === "boolean") return null;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return null;
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

export function inferColumnKind(colName, rows = [], columnTypes = {}) {
  const sqlType = String(columnTypes?.[colName] || "").trim();
  if (sqlType) {
    if (NUMERIC_SQL_TYPE_RE.test(sqlType)) return "numeric";
    if (TEMPORAL_SQL_TYPE_RE.test(sqlType)) return "temporal";
  }

  let nonNull = 0;
  let numericCount = 0;
  let temporalCount = 0;
  const sampleLimit = Math.min(rows.length, 100);
  for (let i = 0; i < sampleLimit; i++) {
    const val = rows[i]?.[colName];
    if (val === null || val === undefined || val === "") continue;
    nonNull += 1;
    if (toNumber(val) !== null) {
      numericCount += 1;
    } else if (typeof val === "string" && ISO_DATE_RE.test(val.trim())) {
      temporalCount += 1;
    }
  }

  if (nonNull === 0) return "empty";
  if (numericCount === nonNull) return "numeric";
  if (temporalCount === nonNull) return "temporal";
  return "categorical";
}

export function getDefaultChartConfig(columns = [], rows = [], columnTypes = {}) {
  const kinds = Object.fromEntries(columns.map((c) => [c, inferColumnKind(c, rows, columnTypes)]));
  const temporalCol = columns.find((c) => kinds[c] === "temporal");
  const categoricalCol = columns.find((c) => kinds[c] === "categorical");
  const numericCol = columns.find((c) => kinds[c] === "numeric");

  const xAxis = temporalCol || categoricalCol || columns[0] || "";
  const yAxis =
    columns.find((c) => c !== xAxis && kinds[c] === "numeric") ||
    numericCol ||
    columns.find((c) => c !== xAxis) ||
    columns[0] ||
    "";
  const yKind = kinds[yAxis];

  return {
    chartType: temporalCol && xAxis === temporalCol ? "line" : "bar",
    xAxis,
    yAxis,
    aggregation: yKind === "numeric" ? "sum" : "count",
    pieTopN: 10,
  };
}

export function buildChartData(config, rows = []) {
  const { chartType, xAxis, yAxis, aggregation = "sum", pieTopN = 10 } = config;
  const groups = new Map();

  for (const row of rows) {
    const rawLabel = row?.[xAxis];
    const label = rawLabel === null || rawLabel === undefined || rawLabel === "" ? "(null)" : String(rawLabel);
    if (!groups.has(label)) {
      groups.set(label, { count: 0, numericCount: 0, sum: 0, min: Infinity, max: -Infinity });
    }
    const bucket = groups.get(label);
    bucket.count += 1;

    const num = toNumber(row?.[yAxis]);
    if (num !== null) {
      bucket.numericCount += 1;
      bucket.sum += num;
      if (num < bucket.min) bucket.min = num;
      if (num > bucket.max) bucket.max = num;
    }
  }

  let data = [];
  for (const [name, bucket] of groups.entries()) {
    let value = 0;
    if (aggregation === "count") {
      value = bucket.count;
    } else if (bucket.numericCount === 0) {
      value = 0;
    } else if (aggregation === "sum") {
      value = bucket.sum;
    } else if (aggregation === "avg") {
      value = bucket.sum / bucket.numericCount;
    } else if (aggregation === "min") {
      value = bucket.min;
    } else if (aggregation === "max") {
      value = bucket.max;
    }
    data.push({ name, value: Number(value.toFixed(4)) });
  }

  if (chartType === "pie") {
    data.sort((a, b) => b.value - a.value);
    if (pieTopN > 0 && data.length > pieTopN) {
      const top = data.slice(0, pieTopN);
      const otherTotal = data.slice(pieTopN).reduce((acc, item) => acc + item.value, 0);
      top.push({ name: "Other", value: Number(otherTotal.toFixed(4)) });
      data = top;
    }
  }

  return data;
}

export function validateChartConfig(config, columns = [], rows = [], columnTypes = {}) {
  const errors = [];
  const warnings = [];

  if (!columns.length || !rows.length) {
    errors.push("No rows are available to visualize.");
    return { valid: false, errors, warnings, data: [] };
  }
  if (!CHART_TYPES.includes(config.chartType)) {
    errors.push(`Unsupported chart type: ${config.chartType}`);
  }
  if (!AGGREGATIONS.includes(config.aggregation)) {
    errors.push(`Unsupported aggregation: ${config.aggregation}`);
  }
  if (!config.xAxis || !columns.includes(config.xAxis)) {
    errors.push("Select a valid X-axis / category column.");
  }
  if (!config.yAxis || !columns.includes(config.yAxis)) {
    errors.push("Select a valid Y-axis / value column.");
  }

  if (errors.length > 0) {
    return { valid: false, errors, warnings, data: [] };
  }

  const yKind = inferColumnKind(config.yAxis, rows, columnTypes);
  if (config.aggregation !== "count" && yKind !== "numeric") {
    errors.push(
      `Column "${config.yAxis}" is not numeric (${yKind}). Choose a numeric column or set aggregation to "count".`
    );
    return { valid: false, errors, warnings, data: [] };
  }

  const uniqueCategories = new Set(
    rows.map((r) => {
      const v = r?.[config.xAxis];
      return v === null || v === undefined || v === "" ? "(null)" : String(v);
    })
  ).size;

  const data = buildChartData(config, rows);

  if (config.chartType === "pie") {
    if (data.some((d) => d.value < 0)) {
      errors.push("Pie charts cannot display negative values. Switch to Bar or Line chart.");
    }
    const total = data.reduce((sum, d) => sum + d.value, 0);
    if (total <= 0) {
      errors.push("Pie charts require a positive total value.");
    }
    if (uniqueCategories > 12) {
      warnings.push(
        `Showing ${uniqueCategories} categories. ${
          config.pieTopN > 0 ? `Grouped beyond top ${config.pieTopN} into "Other".` : "Consider switching to a Bar chart."
        }`
      );
    }
  } else if (uniqueCategories > 50) {
    warnings.push(`Large category count (${uniqueCategories}). Chart readability may improve with tighter SQL filtering.`);
  }

  return { valid: errors.length === 0, errors, warnings, data };
}
