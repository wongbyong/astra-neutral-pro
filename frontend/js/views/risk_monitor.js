// 07 | 风险监控 (Sections 21 & 22): 12-Category Risk Alert Center, Exit Discipline, Interactive One-Click Stress Test & Historical Crisis Replays

import { api } from "../api.js";
import { disposeAllCharts, renderEChart } from "../charts.js";
import { colorClass, fmtMoney, fmtNum, showToast, state } from "../state.js";

export async function renderRiskMonitorView(container, navigate) {
  disposeAllCharts();

  // Derive realistic default stress parameters from active analysis or logged-in portfolio
  let nav = state.totalCapital;
  let longVal = state.plannedAmount;
  let beta = 1.05;
  let futNotional = 0;
  let shortEq = 0;
  let marginCash = state.availableMargin;
  let market = state.market;
  let alerts = [];

  if (state.portfolioCache?.books) {
    const cur = market === "US" ? "USD" : "CNY";
    const b = state.portfolioCache.books[cur];
    if (b && b.long_equity_value > 0) {
      nav = b.nav;
      longVal = b.long_equity_value;
      futNotional = b.futures_notional_exposure;
      shortEq = b.short_equity_value;
      marginCash = Math.max(b.futures_margin_cash, b.cash_available * 0.3);
      beta = b.long_equity_value > 0 ? Math.max(0.5, Math.min(2.0, (b.nominal_beta_exposure + futNotional + shortEq) / b.long_equity_value)) : 1.0;
    }
    alerts = state.portfolioCache.risk_alerts || [];
  } else if (state.analysisCache) {
    const d = state.analysisCache;
    market = d.market;
    nav = d.portfolio_beta_impact?.nav || state.totalCapital;
    longVal = d.portfolio_beta_impact?.after?.gross_long || state.plannedAmount;
    beta = d.beta_matrix?.primary_beta || 1.05;
    const pC = d.plans?.[2];
    if (pC?.feasible) {
      if (d.market === "CN") futNotional = pC.hedge_leg.hedge_notional || 0;
      else shortEq = pC.hedge_leg.hedge_notional || 0;
    }
    // Synthesize pre-trade alerts from feasibility checks
    alerts = (d.feasibility_checks || [])
      .filter((c) => !c.passed)
      .map((c) => ({
        severity: "HIGH",
        category: c.item,
        what: c.detail,
        affected: [d.symbol],
        trigger: "交易前可行性检查未通过",
        action: "请调整仓位或对冲参数后重新生成交易方案。",
      }));
  }

  const alertHtml = alerts.length
    ? alerts.map((a) => `
      <div class="alert-box ${a.severity === "HIGH" ? "alert-err" : "alert-warn"}">
        <div class="row-between">
          <strong>[${a.severity}] ${a.category}</strong>
          <span class="mono muted">影响标的：${(a.affected || []).join(", ")}</span>
        </div>
        <div style="margin-top:4px;">发生了什么：${a.what}</div>
        <div style="font-size:11.5px;margin-top:2px;">触发依据：${a.trigger}</div>
        <div style="font-size:11.5px;margin-top:2px;"><strong>建议重算动作：</strong>${a.action}</div>
      </div>`).join("")
    : `<div class="alert-box alert-ok">当前监控周期内未触发高危风险告警。登录「我的持仓」后将自动持续监测真实持仓的12类风控指标。</div>`;

  container.innerHTML = `
    <div class="stack">
      <!-- 12-Category Active Alerts & Exit Discipline -->
      <div class="grid-main-side">
        <div class="panel stack">
          <div class="panel-header" style="margin-bottom:0;">
            <div class="panel-title">全流程风险预警中心（12维风险监控）</div>
            <button class="btn btn-outline btn-xs" id="btn-rm-goto-pf">同步私人真实持仓监控</button>
          </div>
          ${alertHtml}
        </div>

        <div class="panel stack" style="gap:8px;">
          <div class="panel-header" style="margin-bottom:0;"><div class="panel-title">纪律化退出体系（Section 21）</div></div>
          <div class="alert-box" style="font-size:12px;">
            <strong>1. 逻辑失效退出：</strong>财报不及预期或因子评分骤降至 35 分位以下时立即复核。
          </div>
          <div class="alert-box" style="font-size:12px;">
            <strong>2. 趋势破坏退出：</strong>收盘有效跌破 60 日均线或 2×ATR 技术失效参考位。
          </div>
          <div class="alert-box" style="font-size:12px;">
            <strong>3. 对冲失效退出：</strong>滚动 Beta 显著漂移、基差极端恶化或融券费率飙升。
          </div>
          <div class="alert-box alert-warn" style="font-size:11.5px;">
            ⚠️ 风险提示：市场极端流动性不足或跳空跌停时，止损订单不能保证按预期价格成交。
          </div>
        </div>
      </div>

      <!-- Interactive Stress Testing Engine (Section 22) -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div>
            <div class="panel-title">一键组合压力测试与历史危机回放（调整仓位/对冲后实时重算）</div>
            <div class="panel-sub">严格区分「理论压力情景」与「历史真实事件参数回放」，同步监测追加保证金风险。</div>
          </div>
        </div>

        <div class="form-grid">
          <div class="field"><label>账户总净值 (NAV)</label><input id="st-nav" type="number" class="form-input mono" value="${Math.round(nav)}" /></div>
          <div class="field"><label>股票多头总市值</label><input id="st-long" type="number" class="form-input mono" value="${Math.round(longVal)}" /></div>
          <div class="field"><label>多头组合 Beta</label><input id="st-beta" type="number" step="0.05" class="form-input mono" value="${fmtNum(beta, 2)}" /></div>
          <div class="field"><label>期货空头名义价值</label><input id="st-fut" type="number" class="form-input mono" value="${Math.round(futNotional)}" /></div>
          <div class="field"><label>ETF/个股空头市值</label><input id="st-short" type="number" class="form-input mono" value="${Math.round(shortEq)}" /></div>
          <div class="field"><label>期货保证金率(%)</label><input id="st-mrate" type="number" step="1" class="form-input mono" value="15" /></div>
          <div class="field"><label>可用保证金现金</label><input id="st-mcash" type="number" class="form-input mono" value="${Math.round(marginCash)}" /></div>
          <div class="field"><label>美元敞口占比(%)</label><input id="st-fxratio" type="number" step="5" class="form-input mono" value="${market === "US" ? 100 : 0}" /></div>
          <div class="field" style="justify-content:flex-end;"><button class="btn btn-primary" id="btn-run-stress">运行压力测试</button></div>
        </div>

        <div id="stress-results-box"></div>
      </div>
    </div>
  `;

  async function runStress() {
    const out = document.getElementById("stress-results-box");
    const cur = market === "US" ? "USD" : "CNY";
    out.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在计算15项理论压力情景与历史真实事件回放...</div>`;
    try {
      const res = await api.stressTest({
        nav: Number(document.getElementById("st-nav").value),
        long_equity_value: Number(document.getElementById("st-long").value),
        equity_beta: Number(document.getElementById("st-beta").value),
        futures_short_notional: Number(document.getElementById("st-fut").value),
        short_etf_or_stock_value: Number(document.getElementById("st-short").value),
        futures_margin_rate: Number(document.getElementById("st-mrate").value) / 100,
        available_margin_cash: Number(document.getElementById("st-mcash").value),
        market,
        usd_exposure_ratio: Number(document.getElementById("st-fxratio").value) / 100,
      });

      const renderRows = (list) => list.map((s) => `
        <tr>
          <td><strong>${s.scenario}</strong><div class="muted" style="font-size:11px;">${s.note}</div></td>
          <td class="num ${colorClass(s.long_pnl)}">${fmtMoney(s.long_pnl, cur)}</td>
          <td class="num ${colorClass(s.short_pnl)}">${fmtMoney(s.short_pnl, cur)}</td>
          <td class="num ${colorClass(s.futures_pnl)}">${fmtMoney(s.futures_pnl, cur)}</td>
          <td class="num ${colorClass(s.total_pnl)}"><strong>${fmtMoney(s.total_pnl, cur)} (${s.total_pnl_pct_nav}%)</strong></td>
          <td class="num">${fmtNum(s.residual_beta_after, 3)}</td>
          <td class="num">${fmtMoney(s.margin_required_after, cur)}</td>
          <td>${s.margin_call_risk ? '<span class="badge badge-red">触发追保风险</span>' : '<span class="badge badge-green">安全</span>'}</td>
        </tr>`).join("");

      out.innerHTML = `
        <div class="grid-4" style="margin:10px 0;">
          <div class="kpi-card"><div class="kpi-label">初始净 NAV Beta</div><div class="kpi-val mono accent">${fmtNum(res.initial_nav_beta, 3)}</div></div>
          <div class="kpi-card"><div class="kpi-label">初始保证金占用</div><div class="kpi-val mono">${fmtMoney(res.initial_margin_required, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">最坏情景损益</div><div class="kpi-val mono neg">${fmtMoney(res.worst_case_summary.total_pnl, cur)} (${res.worst_case_summary.total_pnl_pct_nav}%)</div><div class="kpi-sub">${res.worst_case_summary.scenario}</div></div>
          <div class="kpi-card"><div class="kpi-label">触发追保情景数</div><div class="kpi-val mono ${res.margin_call_triggers.length ? "neg" : "pos"}">${res.margin_call_triggers.length} 项</div></div>
        </div>

        <div id="stress-bar-chart" class="chart-box-sm" style="margin-bottom:12px;"></div>

        <div class="panel-title" style="margin:8px 0;">一、理论压力情景（Theoretical Scenarios）</div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>情景名称</th><th class="num">多头损益</th><th class="num">空头股票/ETF</th><th class="num">期货对冲损益</th><th class="num">组合总损益</th><th class="num">残余Beta</th><th class="num">压力后保证金</th><th>追保风险</th></tr></thead>
          <tbody>${renderRows(res.theoretical_scenarios)}</tbody>
        </table></div>

        <div class="panel-title" style="margin:14px 0 8px;">二、历史真实事件参数回放（Historical Crisis Replays）</div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>历史事件回放</th><th class="num">多头损益</th><th class="num">空头股票/ETF</th><th class="num">期货对冲损益</th><th class="num">组合总损益</th><th class="num">残余Beta</th><th class="num">压力后保证金</th><th>追保风险</th></tr></thead>
          <tbody>${renderRows(res.historical_replays)}</tbody>
        </table></div>
      `;

      const allScen = [...res.theoretical_scenarios, ...res.historical_replays];
      renderEChart("stress-bar-chart", {
        tooltip: { trigger: "axis" },
        grid: { left: 60, right: 20, top: 20, bottom: 75 },
        xAxis: { type: "category", data: allScen.map((x) => x.scenario.slice(0, 11)), axisLabel: { rotate: 28, fontSize: 10 } },
        yAxis: { type: "value", name: "% NAV", splitLine: { lineStyle: { color: "#1e2d47" } } },
        series: [{
          type: "bar",
          data: allScen.map((x) => ({
            value: x.total_pnl_pct_nav,
            itemStyle: { color: x.total_pnl_pct_nav >= 0 ? "#10b981" : "#ef4444" },
          })),
        }],
      });
    } catch (err) {
      out.innerHTML = `<div class="alert-box alert-err">${err.message}</div>`;
    }
  }

  document.getElementById("btn-run-stress").onclick = runStress;
  document.getElementById("btn-rm-goto-pf").onclick = () => navigate("portfolio");
  runStress();
}
