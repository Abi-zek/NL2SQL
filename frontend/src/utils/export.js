import * as XLSX from "xlsx";

const FORMULA_PREFIX_RE = /^[=+\-@\t\r]/;

export function buildExportFilename(executionId, extension) {
  const shortId = executionId ? String(executionId).slice(0, 8) : new Date().toISOString().replace(/[:.]/g, "-");
  return `nl2sql-results-${shortId}.${extension}`;
}

export function sanitizeCellForSpreadsheet(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "number" || typeof value === "boolean") return value;
  const text = typeof value === "object" ? JSON.stringify(value) : String(value);
  return FORMULA_PREFIX_RE.test(text) ? `'${text}` : text;
}

export function escapeCsvCell(value) {
  const sanitized = sanitizeCellForSpreadsheet(value);
  const text = String(sanitized);
  if (/[",\r\n]/.test(text)) {
    return `"${text.replace(/"/g, '""')}"`;
  }
  return text;
}

export function serializeToCsv(columns, rows) {
  const header = columns.map(escapeCsvCell).join(",");
  const body = rows.map((row) => columns.map((col) => escapeCsvCell(row?.[col])).join(","));
  return `\uFEFF${[header, ...body].join("\r\n")}`;
}

function triggerDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

export function exportRowsToCsv({ columns, rows, executionId }) {
  const filename = buildExportFilename(executionId, "csv");
  const csv = serializeToCsv(columns, rows);
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  triggerDownload(blob, filename);
  return filename;
}

function computeColumnWidths(header, dataRows) {
  return header.map((col, idx) => {
    let maxLen = String(col).length;
    for (const row of dataRows) {
      const len = String(row[idx] ?? "").length;
      if (len > maxLen) maxLen = len;
    }
    return { wch: Math.min(50, Math.max(10, maxLen + 2)) };
  });
}

export function exportRowsToExcel({ columns, rows, executionId, sheetName = "Results" }) {
  const filename = buildExportFilename(executionId, "xlsx");
  const header = columns.map((col) => sanitizeCellForSpreadsheet(col));
  const dataRows = rows.map((row) => columns.map((col) => sanitizeCellForSpreadsheet(row?.[col])));
  const sheetData = [header, ...dataRows];

  const worksheet = XLSX.utils.aoa_to_sheet(sheetData);
  worksheet["!cols"] = computeColumnWidths(header, dataRows);

  const workbook = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(workbook, worksheet, sheetName);
  XLSX.writeFile(workbook, filename);
  return filename;
}
