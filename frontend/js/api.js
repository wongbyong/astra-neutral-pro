// REST API client with async scanner job support & per-service health telemetry

import { state } from "./state.js";

const API_BASE = window.ASTRA_API_BASE || "";

export async function apiRequest(path, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    ...(options.headers || {}),
  };
  if (state.authToken) {
    headers["Authorization"] = `Bearer ${state.authToken}`;
  }
  const resp = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });
  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = { detail: `HTTP ${resp.status}` };
  }
  if (!resp.ok) {
    const err = new Error(data?.message || data?.detail || `请求失败 (${resp.status})`);
    err.status = resp.status;
    err.payload = data;
    throw err;
  }
  return data;
}

export const api = {
  health: () => apiRequest("/api/health"),
  dataHealth: () => apiRequest("/api/data/health"),
  regime: (market = "ALL", forceRefresh = false) =>
    apiRequest(`/api/regime?market=${market}&force_refresh=${forceRefresh}`),
  analyze: (payload) =>
    apiRequest("/api/analyze", { method: "POST", body: JSON.stringify(payload) }),
  scanner: (payload) =>
    apiRequest("/api/scanner", { method: "POST", body: JSON.stringify(payload) }),
  startAsyncScan: (payload) =>
    apiRequest("/api/scanner/async", { method: "POST", body: JSON.stringify(payload) }),
  pollScanJob: (jobId) =>
    apiRequest(`/api/scanner/jobs/${jobId}`),
  cancelScanJob: (jobId) =>
    apiRequest(`/api/scanner/jobs/${jobId}/cancel`, { method: "POST" }),
  optimizePortfolio: (payload) =>
    apiRequest("/api/portfolio/optimize", { method: "POST", body: JSON.stringify(payload) }),
  stressTest: (payload) =>
    apiRequest("/api/stress-test", { method: "POST", body: JSON.stringify(payload) }),
  cnFutures: (forceRefresh = false) =>
    apiRequest(`/api/data/futures/cn?force_refresh=${forceRefresh}`),
  dataSources: () => apiRequest("/api/data/sources"),
  backtest: (market = "CN", rebalanceDays = 20) =>
    apiRequest(`/api/validation/backtest?market=${market}&rebalance_days=${rebalanceDays}`),
  copilot: (message, context = {}) =>
    apiRequest("/api/copilot", { method: "POST", body: JSON.stringify({ message, context }) }),
  register: (username, password) =>
    apiRequest("/api/auth/register", { method: "POST", body: JSON.stringify({ username, password }) }),
  login: (username, password) =>
    apiRequest("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) }),
  logout: () => apiRequest("/api/auth/logout", { method: "POST" }),
  vaultPortfolio: () => apiRequest("/api/vault/portfolio"),
  addHolding: (item) => apiRequest("/api/vault/holdings", { method: "POST", body: JSON.stringify(item) }),
  deleteHolding: (id) => apiRequest(`/api/vault/holdings/${id}`, { method: "DELETE" }),
  importCsv: (csvText) => apiRequest("/api/vault/holdings/import-csv", { method: "POST", body: JSON.stringify({ csv_text: csvText }) }),
  updateCash: (currency, cash_available, futures_margin_cash) =>
    apiRequest("/api/vault/cash", { method: "PUT", body: JSON.stringify({ currency, cash_available, futures_margin_cash }) }),
  updateSettings: (settings) =>
    apiRequest("/api/vault/settings", { method: "PUT", body: JSON.stringify(settings) }),
  savePendingPlan: (market, symbol, plan_name, plan_data) =>
    apiRequest("/api/vault/pending-plans", { method: "POST", body: JSON.stringify({ market, symbol, plan_name, plan_data }) }),
  confirmPlan: (id, payload) =>
    apiRequest(`/api/vault/pending-plans/${id}/confirm`, { method: "POST", body: JSON.stringify(payload) }),
};
