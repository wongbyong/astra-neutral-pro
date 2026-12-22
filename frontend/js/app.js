// Main Frontend Router, Shared Context Sync, Real 6-Service Health Indicator & AI Copilot Drawer

import { api } from "./api.js";
import { disposeAllCharts } from "./charts.js";
import { DICT } from "./i18n.js";
import { persistState, showToast, state } from "./state.js";
import { renderBetaHedgeView } from "./views/beta_hedge.js";
import { renderDailyReviewView } from "./views/daily_review.js";
import { renderPortfolioView } from "./views/portfolio.js";
import { renderRiskMonitorView } from "./views/risk_monitor.js";
import { renderScannerView } from "./views/scanner.js";
import { renderMethodologyAndDataView, renderValidationView } from "./views/secondary.js";
import { renderStockDetailView } from "./views/stock_detail.js";
import { renderTodayView } from "./views/today.js";
import { renderTradePlanView } from "./views/trade_plan.js";

function applyI18n() {
  const dict = DICT[state.lang] || DICT.zh;
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const k = el.dataset.i18n;
    if (dict[k]) el.textContent = dict[k];
  });
}

function syncContextBar() {
  document.getElementById("ctx-symbol-display").textContent = `${state.symbol} (${state.market})`;
  document.getElementById("ctx-total-capital").value = state.totalCapital;
  document.getElementById("ctx-planned-amount").value = state.plannedAmount;
  document.getElementById("ctx-margin").value = state.availableMargin;
  document.getElementById("ctx-horizon").value = String(state.horizonDays);
  document.getElementById("ctx-target-beta").value = state.targetBetaPartial;
  const authBtn = document.getElementById("btn-auth-status");
  if (authBtn) authBtn.textContent = state.username ? `账户: ${state.username}` : "私人账户";
}

export async function refreshTopbarHealth() {
  const pillText = document.getElementById("live-status-text");
  const dot = document.querySelector("#live-status-pill .dot");
  try {
    const sh = await api.dataHealth();
    state.serviceHealth = sh;
    const ov = sh.overall_status || "待检测";
    const services = Object.values(sh.services || {});
    const bad = services.filter((s) => s.status === "暂不可用").map((s) => s.name);
    const degraded = services.filter((s) => ["延迟", "使用历史缓存", "部分数据可用"].includes(s.status)).map((s) => s.name);

    if (bad.length > 0) {
      pillText.textContent = `部分异常 (${bad[0]})`;
      dot.className = "dot dot-err";
    } else if (degraded.length > 0) {
      pillText.textContent = `部分降级 (${degraded.length}项)`;
      dot.className = "dot dot-warn";
    } else if (ov === "全部正常") {
      pillText.textContent = "6项数据服务正常";
      dot.className = "dot dot-ok";
    } else {
      pillText.textContent = "数据服务待探测";
      dot.className = "dot dot-warn";
    }
  } catch {
    if (pillText) pillText.textContent = "后端连接异常";
    if (dot) dot.className = "dot dot-err";
  }
}

export function navigate(viewName, params = null) {
  if (params) {
    if (params.symbol) state.symbol = String(params.symbol).toUpperCase();
    if (params.market) state.market = String(params.market).toUpperCase();
    if (params.planned_amount) state.plannedAmount = Number(params.planned_amount);
    if (params.total_capital) state.totalCapital = Number(params.total_capital);
    if (params.horizon) state.horizonDays = Number(params.horizon);
    if (params.strategy) {
      state.scannerPreset = {
        market: state.market,
        strategy: params.strategy,
        horizon_days: state.horizonDays,
        max_volatility_pct: 60,
      };
    }
    state.unifiedBenchmark = null;
    state.analysisCache = null;
    persistState();
  }

  state.currentView = viewName;
  syncContextBar();
  disposeAllCharts();

  document.querySelectorAll(".nav-item, .nav-sec-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });

  const container = document.getElementById("view-container");
  switch (viewName) {
    case "today":
      renderTodayView(container, navigate);
      break;
    case "scanner":
      renderScannerView(container, navigate);
      break;
    case "stock_detail":
      renderStockDetailView(container, navigate);
      break;
    case "trade_plan":
      renderTradePlanView(container, navigate);
      break;
    case "beta_hedge":
      renderBetaHedgeView(container, navigate);
      break;
    case "portfolio":
      renderPortfolioView(container, navigate);
      break;
    case "risk_monitor":
      renderRiskMonitorView(container, navigate);
      break;
    case "daily_review":
      renderDailyReviewView(container, navigate);
      break;
    case "validation":
      renderValidationView(container);
      break;
    case "methodology":
      renderMethodologyAndDataView(container, "methodology");
      break;
    case "data_sources":
      renderMethodologyAndDataView(container, "data_sources");
      break;
    default:
      renderTodayView(container, navigate);
  }
  setTimeout(refreshTopbarHealth, 1200);
}

function renderMiniMarkdown(md) {
  let html = md
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/^### (.*)$/gm, "<h3>$1</h3>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, '<code class="mono" style="background:#0f1d35;padding:1px 4px;border-radius:3px;">$1</code>')
    .replace(/^> (.*)$/gm, '<div style="border-left:2px solid var(--accent);padding-left:8px;color:var(--text-secondary);margin:6px 0;">$1</div>');

  const lines = html.split("\n");
  let inTable = false;
  const out = [];
  for (const line of lines) {
    if (line.trim().startsWith("|") && line.trim().endsWith("|")) {
      if (line.includes("---")) continue;
      if (!inTable) { out.push("<table><tbody>"); inTable = true; }
      const cells = line.trim().slice(1, -1).split("|").map((c) => `<td>${c.trim()}</td>`).join("");
      out.push(`<tr>${cells}</tr>`);
    } else {
      if (inTable) { out.push("</tbody></table>"); inTable = false; }
      out.push(line.startsWith("- ") ? `<div style="margin:2px 0;">• ${line.slice(2)}</div>` : (line ? `<div>${line}</div>` : "<div style='height:4px;'></div>"));
    }
  }
  if (inTable) out.push("</tbody></table>");
  return out.join("");
}

function initCopilot() {
  const drawer = document.getElementById("copilot-drawer");
  const msgs = document.getElementById("copilot-messages");
  const input = document.getElementById("copilot-input");

  document.getElementById("btn-copilot-toggle").onclick = () => drawer.classList.toggle("hidden");
  document.getElementById("btn-copilot-close").onclick = () => drawer.classList.add("hidden");

  msgs.innerHTML = `<div class="msg msg-bot"><h3>ASTRA AI 操盘助手</h3><div>已直连统一基准Beta引擎、SEC/A股真实财报与多市场对冲测算。缺失数据时严格标注不编造评价。</div></div>`;

  async function sendPrompt(text) {
    if (!text.trim()) return;
    const uDiv = document.createElement("div");
    uDiv.className = "msg msg-user";
    uDiv.textContent = text;
    msgs.appendChild(uDiv);

    const bDiv = document.createElement("div");
    bDiv.className = "msg msg-bot";
    bDiv.innerHTML = `<div class="muted">正在调用真实量化引擎计算中...</div>`;
    msgs.appendChild(bDiv);
    msgs.scrollTop = msgs.scrollHeight;

    try {
      const res = await api.copilot(text, {
        symbol: state.symbol,
        market: state.market,
        total_capital: state.totalCapital,
        planned_amount: state.plannedAmount,
        available_margin: state.availableMargin,
      });
      const toolsBadge = (res.tools_called || []).length
        ? `<div class="muted mono" style="font-size:10px;margin-top:6px;">调用引擎: ${res.tools_called.join(" → ")}</div>`
        : "";
      const actionBtns = (res.actions || []).map((a, idx) =>
        `<button class="btn btn-primary btn-xs cop-action-btn" data-aidx="${idx}" style="margin-top:6px;">${a.label} →</button>`
      ).join(" ");
      bDiv.innerHTML = `${renderMiniMarkdown(res.reply)}${toolsBadge}<div class="row-gap">${actionBtns}</div>`;
      bDiv.querySelectorAll(".cop-action-btn").forEach((btn) => {
        btn.onclick = () => {
          const act = res.actions[Number(btn.dataset.aidx)];
          drawer.classList.add("hidden");
          navigate(act.view, act.params || {});
        };
      });
    } catch (err) {
      bDiv.innerHTML = `<div class="neg">引擎调用失败：${err.message}</div>`;
    }
    msgs.scrollTop = msgs.scrollHeight;
  }

  document.getElementById("copilot-form").onsubmit = (e) => {
    e.preventDefault();
    const t = input.value.trim();
    input.value = "";
    sendPrompt(t);
  };

  document.querySelectorAll(".chip-btn").forEach((btn) => {
    btn.onclick = () => sendPrompt(btn.dataset.prompt);
  });
}

function initShell() {
  applyI18n();
  syncContextBar();

  document.getElementById("brand-home").onclick = () => navigate("today");
  document.getElementById("live-status-pill").style.cursor = "pointer";
  document.getElementById("live-status-pill").onclick = () => navigate("data_sources");

  document.querySelectorAll(".nav-item, .nav-sec-btn").forEach((btn) => {
    btn.onclick = () => navigate(btn.dataset.view);
  });

  document.getElementById("btn-lang-toggle").onclick = () => {
    state.lang = state.lang === "zh" ? "en" : "zh";
    persistState();
    applyI18n();
    showToast(state.lang === "zh" ? "已切换至中文界面" : "Switched to English labels");
  };

  document.getElementById("btn-auth-status").onclick = () => navigate("portfolio");

  document.getElementById("global-search-form").onsubmit = (e) => {
    e.preventDefault();
    const raw = document.getElementById("global-symbol-input").value.trim().toUpperCase();
    if (!raw) return showToast("请输入股票代码");
    const mktSel = document.getElementById("global-market-select").value;
    state.symbol = raw;
    state.market = mktSel === "AUTO" ? (/^\d{6}$/.test(raw) ? "CN" : "US") : mktSel;
    state.unifiedBenchmark = null;
    state.analysisCache = null;
    persistState();
    navigate("stock_detail");
  };

  document.getElementById("ctx-apply-btn").onclick = () => {
    state.totalCapital = Number(document.getElementById("ctx-total-capital").value || state.totalCapital);
    state.plannedAmount = Number(document.getElementById("ctx-planned-amount").value || state.plannedAmount);
    state.availableMargin = Number(document.getElementById("ctx-margin").value || state.availableMargin);
    state.horizonDays = Number(document.getElementById("ctx-horizon").value || 20);
    state.targetBetaPartial = Number(document.getElementById("ctx-target-beta").value ?? 0.35);
    state.analysisCache = null;
    persistState();
    showToast("全局参数已更新并重新测算");
    navigate(state.currentView);
  };

  refreshTopbarHealth();
  initCopilot();
  navigate("today");
}

window.addEventListener("DOMContentLoaded", initShell);
