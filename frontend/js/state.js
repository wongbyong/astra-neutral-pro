// Shared cross-page terminal state (with unified benchmark, beta window, borrow sensitivity & watch rules)

const STORAGE_KEY = "astra_neutral_pro_state_v2";

function loadSaved() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
  } catch {
    return {};
  }
}

const saved = loadSaved();

export const state = {
  lang: saved.lang || "zh",
  currentView: "today",
  symbol: saved.symbol || "600519",
  market: saved.market || "CN",
  totalCapital: Number(saved.totalCapital || 2000000),
  plannedAmount: Number(saved.plannedAmount || 500000),
  availableMargin: Number(saved.availableMargin || 400000),
  horizonDays: Number(saved.horizonDays || 20),
  targetBetaPartial: Number(saved.targetBetaPartial ?? 0.35),
  maxSingleWeight: Number(saved.maxSingleWeight || 0.30),
  maxRiskBudgetPct: Number(saved.maxRiskBudgetPct || 12.0),
  allowFuturesOrShort: saved.allowFuturesOrShort ?? true,
  unifiedBenchmark: saved.unifiedBenchmark || null, // null -> auto SPY (US) / 000300 (CN)
  betaWindow: Number(saved.betaWindow || 120),
  customBorrowRatePct: saved.customBorrowRatePct ?? null,
  savedWatchRules: saved.savedWatchRules || {},
  existingPositions: [],
  existingShortFutures: [],
  existingShortPositions: [],
  regimeCache: null,
  analysisCache: null,
  scannerCache: null,
  scannerSelectedSymbols: [],
  portfolioCache: null,
  serviceHealth: null,
  authToken: localStorage.getItem("astra_auth_token") || null,
  username: localStorage.getItem("astra_username") || null,
};

export function persistState() {
  const subset = {
    lang: state.lang,
    symbol: state.symbol,
    market: state.market,
    totalCapital: state.totalCapital,
    plannedAmount: state.plannedAmount,
    availableMargin: state.availableMargin,
    horizonDays: state.horizonDays,
    targetBetaPartial: state.targetBetaPartial,
    maxSingleWeight: state.maxSingleWeight,
    maxRiskBudgetPct: state.maxRiskBudgetPct,
    allowFuturesOrShort: state.allowFuturesOrShort,
    unifiedBenchmark: state.unifiedBenchmark,
    betaWindow: state.betaWindow,
    customBorrowRatePct: state.customBorrowRatePct,
    savedWatchRules: state.savedWatchRules,
  };
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(subset));
  } catch {}
}

export function setAuth(token, username) {
  state.authToken = token;
  state.username = username;
  if (token) {
    localStorage.setItem("astra_auth_token", token);
    localStorage.setItem("astra_username", username || "");
  } else {
    localStorage.removeItem("astra_auth_token");
    localStorage.removeItem("astra_username");
    state.portfolioCache = null;
  }
}

export function fmtNum(val, digits = 2) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  return Number(val).toLocaleString("zh-CN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function fmtMoney(val, currency = "CNY", digits = 0) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  const prefix = currency === "USD" ? "$" : "¥";
  const n = Number(val);
  const sign = n < 0 ? "-" : "";
  return `${sign}${prefix}${Math.abs(n).toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

export function fmtPct(val, digits = 2, showSign = true) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  const n = Number(val);
  const sign = showSign && n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}%`;
}

export function colorClass(val) {
  const n = Number(val);
  if (Number.isNaN(n) || n === 0) return "";
  return n > 0 ? "pos" : "neg";
}

export function statusBadgeClass(statusText) {
  if (!statusText) return "badge-gray";
  if (statusText.includes("已确认") || statusText === "正常" || statusText === "全部正常" || statusText === "通过") return "badge-green";
  if (statusText.includes("待确认") || statusText.includes("延迟") || statusText.includes("缓存") || statusText.includes("部分")) return "badge-amber";
  if (statusText.includes("不足") || statusText.includes("无法") || statusText.includes("不可用") || statusText.includes("异常") || statusText.includes("未通过")) return "badge-red";
  return "badge-gray";
}

export function showToast(msg) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 3400);
}
