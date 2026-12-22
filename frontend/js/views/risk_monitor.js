// 07 | 风险监控 (P0-01 3-Class Reconciled Stress Tests + 12-Category Risk Alert Center)

import { api } from "../api.js";
import { disposeAllCharts, renderEChart } from "../charts.js";
import { colorClass, fmtMoney, fmtNum, state } from "../state.js";

export async function renderRiskMonitorView(container, navigate) {
  disposeAllCharts();

  let nav = state.totalCapital;
  let longVal = state.plannedAmount;
  let beta = 1.05;
  let futNotional = 0;
  let futBeta = 1.0;
  let shortEq = 0;
  let shortBeta = 1.0;
  let marginCash = state.availableMargin;
  let market = state.market;
  let ubCode = market === "US" ? "SPY" : "000300";
  let costBase = 0;
  let sectorOverlap = 0.0;
  let alerts = [];

  if (state.analysisCache) {
    const d = state.analysisCache;
    market = d.market;
    ubCode = d.unified_benchmark || ubCode;
    nav = d.portfolio_beta_impact?.nav || state.totalCapital;
    longVal = d.portfolio_beta_impact?.after?.gross_long || state.plannedAmount;
    beta = d.beta_matrix?.stock_beta_to_unified ?? 1.05;
    const pC = d.plans?.[2];
    if (pC?.feasible) {
      costBase = pC.risk_metrics.total_estimated_cost || 0;
      if (d.market === "CN") {
        futNotional = pC.hedge_leg.hedge_notional || 0;
        futBeta = pC.hedge_leg.hedge_beta_to_unified || 1.0;
      } else {
        shortEq = pC.hedge_leg.hedge_notional || 0;
        shortBeta = pC.hedge_leg.hedge_beta_to_unified || 1.0;
        sectorOverlap = pC.hedge_leg.instrument_code === "SPY" ? 0.15 : 0.85;
      }
    }
    alerts = (d.feasibility_checks || [])
      .filter((c) => !c.passed)
      .map((c) => ({
        severity: c.status === "待确认" ? "MEDIUM" : "HIGH",
        category: c.item,
        what: c.detail,
        affected: [d.symbol],
        trigger: `交易前核验状态：${c.status}`,
        action: "下单前核实对应交易条件或调整资金/仓位参数。",
      }));
  }

  const cur = market === "US" ? "USD" : "CNY";

  const alertHtml = alerts.length
    ? alerts.map((a) => `
      <div class="alert-box ${a.severity === "HIGH" ? "alert-err" : "alert-warn"}">
        <div class="row-between"><strong>[${a.severity}] ${a.category}</strong><span class="mono muted">${(a.affected || []).join(", ")}</span></div>
        <div style="margin-top:4px;">${a.what}</div>
        <div style="font-size:11.5px;margin-top:2px;"><strong>建议动作：</strong>${a.action}</div>
      </div>`).join("")
    : `<div class="alert-box alert-ok">当前监控周期内未触发高危告警。登录「06 我的持仓」可开启真实持仓12维持续风控。</div>`;

  container.innerHTML = `
    <div class="stack">
      <div class="grid-main-side">
        <div class="panel stack">
          <div class="panel-header" style="margin-bottom:0;">
            <div class="panel-title">全流程风险预警中心</div>
            <button class="btn btn-outline btn-xs" id="btn-rm-goto-pf">同步私人持仓监控</button>
          </div>
          ${alertHtml}
        </div>
        <div class="panel stack" style="gap:8px;">
          <div class="panel-header" style="margin-bottom:0;"><div class="panel-title">纪律化退出体系</div></div>
          <div class="alert-box" style="font-size:12px;"><strong>逻辑失效：</strong>财报不及预期或有效因子评分跌破 35 分位。</div>
          <div class="alert-box" style="font-size:12px;"><strong>趋势破坏：</strong>有效跌破 60 日均线或 2×ATR 失效参考线。</div>
          <div class="alert-box alert-warn" style="font-size:11.5px;">极端跳空或流动性枯竭时，止损单无法保证按预期价成交。</div>
        </div>
      </div>

      <!-- P0-01 3-Class Reconciled Stress Test -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div>
            <div class="panel-title">三类压力测试引擎（P0-01：统一基准 ${ubCode} · 逐项核对总损益）</div>
            <div class="panel-sub">严格拆分「第一类：纯市场冲击」「第二类：个股/行业独立冲击」「第三类：复合风险冲击与历史回放」。Beta≈0时纯市场冲击损益必≈0。</div>
          </div>
        </div>

        <div class="form-grid">
          <div class="field"><label>统一基准</label><input id="st-ub" class="form-input mono" value="${ubCode}" /></div>
          <div class="field"><label>账户净值 NAV (${cur})</label><input id="st-nav" type="number" class="form-input mono" value="${Math.round(nav)}" /></div>
          <div class="field"><label>多头市值</label><input id="st-long" type="number" class="form-input mono" value="${Math.round(longVal)}" /></div>
          <div class="field"><label>多头对基准Beta</label><input id="st-beta" type="number" step="0.01" class="form-input mono" value="${fmtNum(beta, 3)}" /></div>
          <div class="field"><label>期货空头名义</label><input id="st-fut" type="number" class="form-input mono" value="${Math.round(futNotional)}" /></div>
          <div class="field"><label>期货对基准Beta</label><input id="st-futb" type="number" step="0.01" class="form-input mono" value="${fmtNum(futBeta, 3)}" /></div>
          <div class="field"><label>ETF/个股空头市值</label><input id="st-short" type="number" class="form-input mono" value="${Math.round(shortEq)}" /></div>
          <div class="field"><label>空头对基准Beta</label><input id="st-shortb" type="number" step="0.01" class="form-input mono" value="${fmtNum(shortBeta, 3)}" /></div>
          <div class="field"><label>交易与持仓成本</label><input id="st-cost" type="number" class="form-input mono" value="${Math.round(costBase)}" /></div>
          <div class="field"><label>可用保证金现金</label><input id="st-mcash" type="number" class="form-input mono" value="${Math.round(marginCash)}" /></div>
          <div class="field" style="justify-content:flex-end;"><button class="btn btn-primary" id="btn-run-stress">运行三类压力测试</button></div>
        </div>

        <div id="stress-results-box"></div>
      </div>
    </div>`;

  async function runStress() {
    const out = document.getElementById("stress-results-box");
    out.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在运行统一基准三类压力测试并核对损益平衡...</div>`;
    try {
      const res = await api.stressTest({
        nav: Number(document.getElementById("st-nav").value),
        long_equity_value: Number(document.getElementById("st-long").value),
        equity_beta: Number(document.getElementById("st-beta").value),
        futures_short_notional: Number(document.getElementById("st-fut").value),
        futures_beta: Number(document.getElementById("st-futb").value),
        short_etf_or_stock_value: Number(document.getElementById("st-short").value),
        short_beta: Number(document.getElementById("st-shortb").value),
        holding_and_trading_cost: Number(document.getElementById("st-cost").value),
        available_margin_cash: Number(document.getElementById("st-mcash").value),
        unified_benchmark: document.getElementById("st-ub").value.trim().toUpperCase(),
        market,
        currency: cur,
        sector_hedge_overlap: sectorOverlap,
      });

      const renderRows = (list) => list.map((s) => `
        <tr>
          <td><strong>${s.scenario}</strong><div class="muted" style="font-size:11px;">假设：${s.assumptions}</div></td>
          <td class="num ${colorClass(s.long_pnl)}">${fmtMoney(s.long_pnl, cur)}</td>
          <td class="num ${colorClass(s.short_pnl)}">${fmtMoney(s.short_pnl, cur)}</td>
          <td class="num ${colorClass(s.other_risk_pnl)}">${fmtMoney(s.other_risk_pnl, cur)}</td>
          <td class="num neg">${s.cost_drag > 0 ? "-" + fmtMoney(s.cost_drag, cur) : "0"}</td>
          <td class="num ${colorClass(s.total_pnl)}"><strong>${fmtMoney(s.total_pnl, cur)} (${s.total_pnl_pct_nav}%)</strong></td>
          <td class="num">${fmtNum(s.residual_beta_after, 4)}</td>
          <td>${s.margin_call_risk ? '<span class="badge badge-red">追保预警</span>' : '<span class="badge badge-green">安全</span>'}</td>
        </tr>`).join("");

      const thead = `<thead><tr><th>情景与冲击假设（基准 ${res.unified_benchmark}）</th><th class="num">多头损益</th><th class="num">空头损益</th><th class="num">其他风险贡献</th><th class="num">交易/持仓成本</th><th class="num">组合总损益</th><th class="num">剩余Beta</th><th>保证金</th></tr></thead>`;

      out.innerHTML = `
        <div class="grid-4" style="margin:10px 0;">
          <div class="kpi-card"><div class="kpi-label">多头名义Beta敞口</div><div class="kpi-val mono">${fmtMoney(res.long_nominal_beta_exposure, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">空头名义Beta敞口</div><div class="kpi-val mono">${fmtMoney(res.short_nominal_beta_exposure, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">剩余 NAV Beta</div><div class="kpi-val mono accent">${fmtNum(res.initial_nav_beta, 4)}</div><div class="kpi-sub">净名义敞口 ${fmtMoney(res.initial_net_beta_exposure, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">触发追保情景</div><div class="kpi-val mono ${res.margin_call_triggers.length ? "neg" : "pos"}">${res.margin_call_triggers.length} 项</div></div>
        </div>
        <div class="alert-box" style="font-size:11.5px;margin-bottom:10px;"><strong>核对公式：</strong>${res.reconciliation_formula}</div>
        <div id="stress-bar-chart" class="chart-box-sm" style="margin-bottom:12px;"></div>

        <div class="panel-title" style="margin:8px 0;">第一类：纯市场冲击（仅统一基准 ${res.unified_benchmark} 变动，Beta固定，无个股/成本混入）</div>
        <div class="table-wrap"><table class="data-table">${thead}<tbody>${renderRows(res.pure_market_shocks)}</tbody></table></div>

        <div class="panel-title" style="margin:14px 0 8px;">第二类：个股与行业独立冲击（基准 0%）</div>
        <div class="table-wrap"><table class="data-table">${thead}<tbody>${renderRows(res.idiosyncratic_sector_shocks)}</tbody></table></div>

        <div class="panel-title" style="margin:14px 0 8px;">第三类：复合风险冲击与历史事件参数回放（含基差、Beta偏差与交易成本）</div>
        <div class="table-wrap"><table class="data-table">${thead}<tbody>${renderRows([...res.composite_risk_shocks, ...res.historical_replays])}</tbody></table></div>
      `;

      const allScen = [...res.pure_market_shocks, ...res.idiosyncratic_sector_shocks, ...res.composite_risk_shocks, ...res.historical_replays];
      renderEChart("stress-bar-chart", {
        tooltip: { trigger: "axis" },
        grid: { left: 60, right: 20, top: 20, bottom: 75 },
        xAxis: { type: "category", data: allScen.map((x) => x.scenario.slice(0, 12)), axisLabel: { rotate: 28, fontSize: 10 } },
        yAxis: { type: "value", name: "% NAV", splitLine: { lineStyle: { color: "#1e2d47" } } },
        series: [{ type: "bar", data: allScen.map((x) => ({ value: x.total_pnl_pct_nav, itemStyle: { color: x.total_pnl_pct_nav >= 0 ? "#10b981" : "#ef4444" } })) }],
      });
    } catch (err) {
      out.innerHTML = `<div class="alert-box alert-err">${err.message}</div>`;
    }
  }

  document.getElementById("btn-run-stress").onclick = runStress;
  document.getElementById("btn-rm-goto-pf").onclick = () => navigate("portfolio");
  runStress();
}
