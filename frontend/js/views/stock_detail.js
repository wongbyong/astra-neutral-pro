// 03 | 个股分析 (P1-05: 5-Screen Progressive Investment Decision Workbench + P0-01/P0-03/P0-04)

import { api } from "../api.js";
import { refreshTopbarHealth } from "../app.js";
import { disposeAllCharts, renderCandlestickChart, renderEChart } from "../charts.js";
import { tip } from "../i18n.js";
import { colorClass, fmtMoney, fmtNum, fmtPct, persistState, showToast, state, statusBadgeClass } from "../state.js";

export async function ensureAnalysisLoaded(force = false) {
  if (
    !force &&
    state.analysisCache &&
    state.analysisCache.symbol === state.symbol &&
    state.analysisCache.market === state.market &&
    (state.unifiedBenchmark === null || state.analysisCache.unified_benchmark === state.unifiedBenchmark) &&
    state.analysisCache.beta_window === state.betaWindow
  ) {
    return state.analysisCache;
  }
  const payload = {
    symbol: state.symbol,
    market: state.market,
    total_capital: state.totalCapital,
    planned_amount: state.plannedAmount,
    horizon_days: state.horizonDays,
    target_beta_partial: state.targetBetaPartial,
    available_margin: state.availableMargin,
    max_single_weight: state.maxSingleWeight,
    max_risk_budget_pct: state.maxRiskBudgetPct,
    allow_futures_or_short: state.allowFuturesOrShort,
    unified_benchmark: state.unifiedBenchmark,
    beta_window: state.betaWindow,
    custom_borrow_rate_pct: state.customBorrowRatePct,
    existing_positions: state.existingPositions,
    existing_short_futures: state.existingShortFutures,
    existing_short_positions: state.existingShortPositions,
    force_refresh: force,
  };
  const data = await api.analyze(payload);
  state.analysisCache = data;
  state.symbol = data.symbol;
  state.market = data.market;
  state.unifiedBenchmark = data.unified_benchmark;
  refreshTopbarHealth();
  return data;
}

export async function renderStockDetailView(container, navigate, force = false) {
  disposeAllCharts();
  container.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在拉取 ${state.symbol} 真实行情与经审计财报、统一基准Beta及三套交易方案...</div>`;

  let d;
  try {
    d = await ensureAnalysisLoaded(force);
  } catch (err) {
    const p = err.payload || {};
    container.innerHTML = `
      <div class="panel">
        <div class="alert-box alert-err">
          <strong>真实行情暂不可用 — 已触发防造假断路保护</strong><br/>
          ${err.message}<br/>
          <span class="mono">尝试数据源：${(p.attempted_sources || []).join(", ") || "N/A"} | fabricated_fallback: ${String(p.fabricated_fallback ?? false)}</span>
        </div>
      </div>`;
    return;
  }

  const ov = d.decision_overview;
  const mon = d.monitoring_and_exit;
  const q = d.quote;
  const tr = d.trend;
  const fac = d.factors;
  const fc = d.forecast;
  const bm = d.beta_matrix;
  const cur = d.currency;
  const pC = d.plans[2];
  const pB = d.plans[1];
  const pA = d.plans[0];
  const activePlan = pC.feasible ? pC : (pB.feasible ? pB : pA);

  const verdictBadge =
    ov.verdict_code === "LONG_CANDIDATE" ? "badge-green" :
    ov.verdict_code === "STALE_DATA" || ov.verdict_code === "NOT_ELIGIBLE" ? "badge-red" : "badge-amber";

  // Unified benchmark dropdown options
  const bmOptions = (bm.available_unified_benchmarks || []).map((b) =>
    `<option value="${b.code}" ${b.code === d.unified_benchmark ? "selected" : ""}>${b.code} (${b.name})</option>`
  ).join("");

  // Screen 3: Plan A/B/C Comparison Rows
  const planCardsHtml = d.plans.map((p, idx) => `
    <div class="plan-card ${p.matches_user_goal_label ? "recommended" : ""} ${!p.feasible ? "infeasible" : ""}">
      <div class="row-between">
        <div>
          <div style="font-weight:700;font-size:13.5px;">${p.title}</div>
          <div class="panel-sub">${p.subtitle}</div>
        </div>
        <span class="badge ${statusBadgeClass(p.trade_status)}">${p.trade_status}</span>
      </div>
      ${p.matches_user_goal_label ? `<div class="badge badge-blue" style="align-self:flex-start;">★ ${p.matches_user_goal_label}</div>` : ""}
      ${!p.feasible && p.infeasible_reason ? `<div class="alert-box alert-err" style="font-size:11px;padding:6px 8px;">${p.infeasible_reason}</div>` : ""}

      <div>
        <div class="plan-kv"><span>股票持仓 (${p.stock_leg.symbol})</span><strong class="mono">${p.stock_leg.candidate_shares.toLocaleString()} 股 · ${fmtMoney(p.stock_leg.candidate_amount, cur)}</strong></div>
        <div class="plan-kv"><span>对冲工具 (${p.hedge_leg.hedge_beta_to_unified}β)</span><strong class="mono accent">${p.hedge_leg.instrument_code} (${p.hedge_leg.actual_integer_qty}${d.market === "CN" && p.hedge_leg.actual_integer_qty > 0 ? "手" : "股"})</strong></div>
        <div class="plan-kv"><span>对冲规模 / 保证金</span><span class="mono">${fmtMoney(p.hedge_leg.hedge_notional, cur)} / ${fmtMoney(p.hedge_leg.margin_required, cur)}</span></div>
        <div class="plan-kv"><span>对冲前 → 对冲后 NAV Beta</span><strong class="mono">${fmtNum(p.risk_metrics.pre_hedge_nav_beta, 3)} → ${fmtNum(p.risk_metrics.post_hedge_nav_beta, 3)}</strong></div>
        <div class="plan-kv"><span>交易与已知持仓成本</span><span class="mono">${fmtMoney(p.risk_metrics.total_estimated_cost, cur, 2)} ${p.risk_metrics.cost_incomplete_due_to_unknown_borrow ? '<span class="warn">(不含未知借券费)</span>' : ""}</span></div>
        <div class="plan-kv"><span>纯市场 ${d.unified_benchmark} +10% 损益</span><span class="mono ${colorClass(p.risk_metrics.pure_market_up_10pct_pnl)}">${fmtMoney(p.risk_metrics.pure_market_up_10pct_pnl, cur)}</span></div>
        <div class="plan-kv"><span>纯市场 ${d.unified_benchmark} -10% 损益</span><strong class="mono ${colorClass(p.risk_metrics.pure_market_down_10pct_pnl)}">${fmtMoney(p.risk_metrics.pure_market_down_10pct_pnl, cur)}</strong></div>
        <div class="plan-kv"><span>个股独立下跌 -15% 损益</span><span class="mono neg">${fmtMoney(p.risk_metrics.stock_idio_down_15pct_pnl, cur)}</span></div>
      </div>

      <!-- 3-Layer Feasibility Mini Strip (P0-04) -->
      <div style="font-size:11px;border-top:1px solid var(--border);padding-top:6px;display:grid;gap:2px;">
        <div>① 数学可行：${p.feasibility_layers.math.passed ? '<span class="pos">满足</span>' : '<span class="neg">不满足</span>'} · <span class="muted">${p.feasibility_layers.math.detail}</span></div>
        <div>② 资金可行：${p.feasibility_layers.capital.passed ? '<span class="pos">满足</span>' : '<span class="neg">不足</span>'} · <span class="muted">${p.feasibility_layers.capital.detail}</span></div>
        <div>③ 实际交易：${p.feasibility_layers.execution.confirmed ? '<span class="pos">已确认</span>' : '<span class="warn">待确认</span>'} · <span class="muted">${p.feasibility_layers.execution.detail}</span></div>
      </div>

      <div class="row-gap" style="margin-top:auto;">
        <button class="btn btn-primary btn-xs sd-save-plan" data-idx="${idx}">保存至待执行清单</button>
        <button class="btn btn-outline btn-xs sd-export-checklist" data-idx="${idx}">导出交易清单 JSON</button>
      </div>
    </div>
  `).join("");

  // Screen 5: Expandable 8-Category Factor Table with Real Metric Evidence & N/A Handling (P0-03)
  const cov = fac.coverage_breakdown;
  const factorDetailRows = Object.values(fac.categories).map((c) => {
    const evRows = (c.evidence || []).map((e) => `
      <tr>
        <td>${e.metric_name}</td>
        <td class="num ${e.status === "DATA_MISSING" ? "warn" : ""}">${e.display_value}</td>
        <td class="mono muted">${e.period}</td>
        <td class="mono muted">${e.source}</td>
        <td class="num">${e.metric_score != null ? fmtNum(e.metric_score, 1) : "N/A"}</td>
        <td><span class="badge ${e.status === "OK" ? "badge-green" : "badge-amber"}">${e.status === "OK" ? "真实数据" : "数据缺失"}</span></td>
      </tr>`).join("");
    return `
      <details style="border:1px solid var(--border);border-radius:5px;padding:8px 10px;background:var(--bg-input);">
        <summary style="cursor:pointer;display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12.5px;">
          <div>
            <strong>${c.name}</strong> <span class="muted">${c.name_en}</span>
            <span class="badge ${c.status === "OK" ? "badge-blue" : "badge-amber"}" style="margin-left:6px;">${c.display_score}</span>
          </div>
          <div class="row-gap" style="font-size:11.5px;">
            <span class="muted">覆盖 ${c.coverage_pct}% (${c.active_subfactors}/${c.total_subfactors})</span>
            <span class="muted">权重 ${c.original_weight_pct}% → <strong>${c.weight_pct}%</strong></span>
            <span class="accent">点击展开原始依据 ▾</span>
          </div>
        </summary>
        <div class="table-wrap" style="margin-top:8px;">
          <table class="data-table">
            <thead><tr><th>原始指标</th><th class="num">原始数据值</th><th>数据期间</th><th>数据来源</th><th class="num">单项分</th><th>完整性</th></tr></thead>
            <tbody>${evRows}</tbody>
          </table>
        </div>
      </details>`;
  }).join("");

  // Forecast OOS cards
  const fcCards = ["5d", "20d", "60d"].map((hk) => {
    const h = fc.horizons[hk];
    return `
      <div class="kpi-card">
        <div class="row-between"><strong>${h.horizon_days}日预测窗口</strong><span class="badge ${h.calibrated ? "badge-green" : "badge-amber"}">${h.calibrated ? "样本外已校准" : "未达校准门槛"}</span></div>
        <div style="margin-top:6px;font-size:12px;">
          <div>方向观察：<strong>${h.direction_hint || "--"}</strong></div>
          <div>预期超额收益：<strong class="mono">${h.calibrated ? fmtPct(h.expected_excess_return_pct) : "不输出虚构预测"}</strong></div>
          <div>80%区间 / 波动 / 95%VaR：<span class="mono">${h.prediction_interval_pct ? `[${h.prediction_interval_pct[0]}%, ${h.prediction_interval_pct[1]}%]` : "--"} | ${h.expected_horizon_vol_pct}% / ${h.downside_var95_pct}%</span></div>
          <div class="muted" style="font-size:11px;margin-top:3px;">${h.reason}</div>
        </div>
      </div>`;
  }).join("");

  const savedWatch = state.savedWatchRules[d.symbol];

  container.innerHTML = `
    <div class="stack">
      <!-- ==================== 第一屏：股票决策总览 ==================== -->
      <div class="panel stack" style="border-left:3px solid var(--accent);">
        <div class="row-between">
          <div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
              <span class="badge badge-gray">第一屏 · 股票决策总览</span>
              <h2 style="font-size:21px;">${ov.name} <span class="mono accent">${ov.symbol}</span></h2>
              <span class="badge badge-gray">${ov.market} · ${ov.sector}</span>
              <span class="badge ${verdictBadge}" style="font-size:12.5px;">观察结论：${ov.verdict_label}</span>
              <span class="badge badge-blue">趋势：${tr.classification}</span>
            </div>
            <div class="panel-sub mono" style="margin-top:4px;">行情时间：${ov.quote_time} ｜ 数据源：${ov.data_source} ｜ 统一基准：${ov.unified_benchmark} (${d.beta_window}日窗口, ${bm.date_range || "--"})</div>
          </div>
          <div style="text-align:right;">
            <div class="mono" style="font-size:24px;font-weight:700;">${fmtMoney(ov.price, cur, 2)}</div>
            <div class="mono ${colorClass(ov.change_pct)}" style="font-size:13px;">${ov.change >= 0 ? "+" : ""}${fmtNum(ov.change, 2)} (${fmtPct(ov.change_pct)})</div>
          </div>
        </div>

        ${ov.technical_only_notice ? `<div class="alert-box alert-warn"><strong>⚠️ 基本面数据不足提示：</strong>${ov.technical_only_notice}（基本面覆盖率 ${cov.fundamental_coverage_pct}%，缺失：${fac.excluded_categories.join("、")}）</div>` : ""}
        ${ov.is_stale ? `<div class="alert-box alert-err"><strong>⚠️ 行情数据已过期/降级为历史缓存：</strong>系统已暂停生成新的实盘交易信号，请先刷新实时数据源。</div>` : ""}

        <div class="grid-4">
          <div class="kpi-card">
            <div class="kpi-label">建议观察周期</div>
            <div class="kpi-val mono">${ov.suggested_horizon_days} 个交易日</div>
            <div class="kpi-sub">与因子/预测窗口严格一致</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">信号验证状态 ${tip("oos_ic")}</div>
            <div class="kpi-val" style="font-size:13.5px;margin-top:5px;"><span class="badge ${ov.signal_validation_status.includes("已通过") ? "badge-green" : "badge-amber"}">${ov.signal_validation_status}</span></div>
            <div class="kpi-sub">高因子分 ≠ 高上涨概率</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">综合因子分 / 覆盖率 ${tip("factor_score")}</div>
            <div class="kpi-val mono accent">${fac.display_composite_score}</div>
            <div class="kpi-sub">综合覆盖 ${cov.composite_coverage_pct}% · 基本面 ${cov.fundamental_coverage_pct}%</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">统一基准 ${d.unified_benchmark} Beta ${tip("beta")}</div>
            <div class="kpi-val mono">${fmtNum(bm.stock_beta_to_unified, 3)}</div>
            <div class="kpi-sub">所有对冲与压力测试同一基准</div>
          </div>
        </div>

        <div class="grid-2">
          <div class="alert-box">
            <strong class="pos">为什么关注这只股票？（真实证据支持，≤3条）</strong>
            <ul style="margin:6px 0 0 16px;font-size:12.5px;display:grid;gap:4px;">
              ${ov.why_watch.map((w) => `<li>${w}</li>`).join("")}
            </ul>
          </div>
          <div class="alert-box alert-warn">
            <strong>主要风险（≤3条）</strong>
            <ul style="margin:6px 0 0 16px;font-size:12.5px;display:grid;gap:4px;">
              ${ov.key_risks.map((r) => `<li>${r}</li>`).join("")}
            </ul>
          </div>
        </div>
      </div>

      <!-- ==================== 第二屏：交互式交易计划工作台 ==================== -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div>
            <div class="panel-title"><span class="badge badge-blue">第二屏</span> 交易计划工作台（修改任意参数立即重算统一基准方案）</div>
            <div class="panel-sub">切换统一市场基准后，股票与全部对冲工具的Beta及压力测试同步重新回归计算。</div>
          </div>
          <div class="row-gap">
            <button class="btn btn-outline btn-xs" id="btn-sd-refresh">强制刷新行情</button>
            <button class="btn btn-primary btn-xs" id="btn-sd-recalc">应用参数并立即重算</button>
          </div>
        </div>

        <div class="form-grid">
          <div class="field"><label>统一市场基准 (P0-01)</label><select id="wb-ub" class="form-select">${bmOptions}</select></div>
          <div class="field"><label>Beta 回归窗口</label>
            <select id="wb-win" class="form-select">
              <option value="60" ${d.beta_window === 60 ? "selected" : ""}>60交易日</option>
              <option value="120" ${d.beta_window === 120 ? "selected" : ""}>120交易日</option>
              <option value="252" ${d.beta_window === 252 ? "selected" : ""}>252交易日</option>
            </select>
          </div>
          <div class="field"><label>计划投入金额 (${cur})</label><input id="wb-plan-amt" type="number" class="form-input mono" value="${state.plannedAmount}" /></div>
          <div class="field"><label>账户总资金 NAV (${cur})</label><input id="wb-total-cap" type="number" class="form-input mono" value="${state.totalCapital}" /></div>
          <div class="field"><label>可用保证金 (${cur})</label><input id="wb-margin" type="number" class="form-input mono" value="${state.availableMargin}" /></div>
          <div class="field"><label>部分对冲目标 Beta</label><input id="wb-tbeta" type="number" step="0.05" class="form-input mono" value="${state.targetBetaPartial}" /></div>
          <div class="field"><label>持仓周期</label>
            <select id="wb-horizon" class="form-select">
              <option value="5" ${state.horizonDays === 5 ? "selected" : ""}>5日</option>
              <option value="20" ${state.horizonDays === 20 ? "selected" : ""}>20日</option>
              <option value="60" ${state.horizonDays === 60 ? "selected" : ""}>60日</option>
            </select>
          </div>
          ${d.market === "US" ? `<div class="field"><label>借券费率假设(%/年,留空=未知)</label><input id="wb-borrow" type="number" step="0.1" class="form-input mono" value="${state.customBorrowRatePct ?? ""}" placeholder="如 1.5" /></div>` : `<div class="field"><label>风险预算上限(%)</label><input id="wb-risk" type="number" class="form-input mono" value="${state.maxRiskBudgetPct}" /></div>`}
        </div>

        <div class="grid-4">
          <div class="kpi-card"><div class="kpi-label">候选买入数量 / 金额</div><div class="kpi-val mono">${d.sizing.candidate_shares.toLocaleString()} 股</div><div class="kpi-sub">${fmtMoney(d.sizing.candidate_amount, cur)} (${d.sizing.weight_of_total_capital_pct}%)</div></div>
          <div class="kpi-card"><div class="kpi-label">买入后(对冲前) NAV Beta</div><div class="kpi-val mono warn">${fmtNum(d.portfolio_beta_impact.after.portfolio_nav_beta, 4)}</div><div class="kpi-sub">名义Beta敞口 ${fmtMoney(d.portfolio_beta_impact.after.nominal_beta_exposure, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">对冲后 NAV Beta (${activePlan.plan_id})</div><div class="kpi-val mono accent">${fmtNum(activePlan.risk_metrics.post_hedge_nav_beta, 4)}</div><div class="kpi-sub">${activePlan.hedge_leg.instrument_code} · ${activePlan.hedge_leg.actual_integer_qty}${d.market==="CN" && activePlan.hedge_leg.actual_integer_qty>0?"手":"股"}</div></div>
          <div class="kpi-card"><div class="kpi-label">当前交易可行性状态</div><div class="kpi-val" style="font-size:13px;margin-top:4px;"><span class="badge ${statusBadgeClass(activePlan.trade_status)}">${activePlan.trade_status}</span></div><div class="kpi-sub">资金需求 ${fmtMoney(activePlan.capital_required, cur)}</div></div>
        </div>
      </div>

      <!-- ==================== 第三屏：方案 A / B / C 横向对比 ==================== -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div>
            <div class="panel-title"><span class="badge badge-blue">第三屏</span> 三套备选方案同口径对比（统一基准：${d.unified_benchmark} · ${d.beta_window}日）</div>
            <div class="panel-sub">严格区分纯市场冲击与个股独立冲击；不无条件宣称“最佳方案”，仅标记更符合当前设定目标的方案。</div>
          </div>
          <div class="row-gap">
            <button class="btn btn-outline btn-xs" id="btn-sd-to-plan">完整交易方案与多股组合 →</button>
            <button class="btn btn-outline btn-xs" id="btn-sd-to-hedge">展开 Beta 对冲明细 →</button>
          </div>
        </div>
        <div class="grid-3">${planCardsHtml}</div>
      </div>

      <!-- ==================== 第四屏：持仓监控与退出条件 ==================== -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div>
            <div class="panel-title"><span class="badge badge-blue">第四屏</span> 持仓监控与规则化退出条件</div>
            <div class="panel-sub">原始逻辑验证状态：${mon.thesis_still_valid ? '<span class="pos">当前技术与时效条件仍支持观察</span>' : '<span class="neg">已触发警示条件，建议重新评估</span>'} ｜ Beta状态：${mon.beta_drift_state}</div>
          </div>
          <button class="btn btn-emerald btn-xs" id="btn-save-watch">${savedWatch ? "✓ 已保存观察条件（更新）" : "保存本股退出观察条件"}</button>
        </div>
        <div class="grid-4">
          ${mon.exit_rules.map((r) => `
            <div class="kpi-card">
              <div class="kpi-label">${r.label}</div>
              <div class="kpi-val mono" style="font-size:15px;">${r.threshold}</div>
              <div class="kpi-sub">${r.rule}</div>
            </div>`).join("")}
        </div>
      </div>

      <!-- ==================== 第五屏：专业研究详情（渐进式可折叠） ==================== -->
      <details class="panel" open>
        <summary style="cursor:pointer;font-weight:700;font-size:13.5px;display:flex;justify-content:space-between;align-items:center;">
          <span><span class="badge badge-gray">第五屏</span> 专业研究详情（K线走势 / 8类因子原始证据与覆盖率 / OLS回归 / 样本外检验 / 三类压力测试）</span>
          <span class="accent" style="font-size:12px;">展开 / 收起 ▾</span>
        </summary>

        <div class="stack" style="margin-top:14px;">
          <!-- K-Line Chart -->
          <div class="grid-main-side">
            <div>
              <div class="panel-sub" style="margin-bottom:6px;">真实K线 + MA5/20/60/120 + 成交量 + 失效/压力参考位</div>
              <div id="sd-kline-chart" class="chart-box"></div>
            </div>
            <div class="stack" style="gap:8px;">
              <div class="alert-box">
                <strong>趋势触发依据：${tr.classification}</strong>
                <ul style="margin:5px 0 0 16px;font-size:12px;">${tr.triggers.map((t) => `<li>${t}</li>`).join("")}</ul>
              </div>
              <div class="plan-kv"><span>量价状态</span><strong>${tr.volume_price.state} (5日量比 ${tr.volume_price.rel_vol_5d}x)</strong></div>
              <div class="plan-kv"><span>RSI(14) / MACD柱</span><span class="mono">${tr.indicators.rsi14} / ${tr.indicators.macd_hist}</span></div>
              <div class="plan-kv"><span>ATR(14) / 占现价</span><span class="mono">${tr.indicators.atr14} (${tr.indicators.atr_pct}%)</span></div>
              <div class="plan-kv"><span>60日残差动量</span><strong class="mono ${colorClass(tr.relative_performance.residual_momentum_60d_pct)}">${fmtPct(tr.relative_performance.residual_momentum_60d_pct)}</strong></div>
              <div class="plan-kv"><span>支撑 / 压力 / 失效参考</span><span class="mono">${tr.key_levels.support_reference} / ${tr.key_levels.resistance_reference} / <span class="neg">${tr.key_levels.invalidation_reference}</span></span></div>
            </div>
          </div>

          <!-- P0-03: 7-Dimension Data Coverage & Weight Adjustment Transparency -->
          <div class="panel" style="background:var(--bg-elevated);">
            <div class="panel-title" style="margin-bottom:8px;">因子数据覆盖率明细与权重重分配说明（P0-03）</div>
            <div class="grid-4" style="grid-template-columns:repeat(auto-fit,minmax(135px,1fr));margin-bottom:10px;">
              <div class="kpi-card"><div class="kpi-label">趋势覆盖率</div><div class="kpi-val mono" style="font-size:15px;">${cov.trend_coverage_pct}%</div></div>
              <div class="kpi-card"><div class="kpi-label">动量覆盖率</div><div class="kpi-val mono" style="font-size:15px;">${cov.momentum_coverage_pct}%</div></div>
              <div class="kpi-card"><div class="kpi-label">基本面总覆盖</div><div class="kpi-val mono ${cov.fundamental_coverage_pct < 25 ? "neg" : "pos"}" style="font-size:15px;">${cov.fundamental_coverage_pct}%</div></div>
              <div class="kpi-card"><div class="kpi-label">财务质量覆盖</div><div class="kpi-val mono" style="font-size:15px;">${cov.quality_coverage_pct}%</div></div>
              <div class="kpi-card"><div class="kpi-label">估值覆盖率</div><div class="kpi-val mono" style="font-size:15px;">${cov.valuation_coverage_pct}%</div></div>
              <div class="kpi-card"><div class="kpi-label">成长覆盖率</div><div class="kpi-val mono" style="font-size:15px;">${cov.growth_coverage_pct}%</div></div>
              <div class="kpi-card"><div class="kpi-label">综合覆盖率</div><div class="kpi-val mono accent" style="font-size:15px;">${cov.composite_coverage_pct}%</div></div>
            </div>
            <div class="muted" style="font-size:11.5px;">
              横截面可比性：<strong>${fac.cross_stock_comparable ? "可直接与其他股票横向比较" : "部分因子缺失，横向可比性与可靠性已下降"}</strong>
              ${fac.weight_adjustments?.length ? `<div style="margin-top:4px;">权重调整：${fac.weight_adjustments.join(" ｜ ")}</div>` : ""}
            </div>
          </div>

          <!-- 8-Category Expandable Raw Evidence -->
          <div class="stack" style="gap:8px;">${factorDetailRows}</div>

          <!-- Forecast OOS Validation -->
          <div class="grid-3">${fcCards}</div>

          <!-- P0-01: 3-Class Reconciled Stress Test Preview (for activePlan) -->
          <div class="panel" style="background:var(--bg-elevated);">
            <div class="panel-header">
              <div class="panel-title">三类压力测试逐项核对（${activePlan.title} · 统一基准 ${d.unified_benchmark}）</div>
              <span class="panel-sub">${activePlan.stress_test_full.reconciliation_formula}</span>
            </div>
            <div class="table-wrap"><table class="data-table">
              <thead><tr><th>分类 / 情景</th><th class="num">多头损益</th><th class="num">空头损益</th><th class="num">其他风险</th><th class="num">交易持仓成本</th><th class="num">组合总损益</th></tr></thead>
              <tbody>
                ${[
                  ...activePlan.stress_test_full.pure_market_shocks,
                  ...activePlan.stress_test_full.idiosyncratic_sector_shocks,
                  ...activePlan.stress_test_full.composite_risk_shocks,
                ].map((s) => `
                  <tr>
                    <td><span class="badge ${s.stress_class==="PURE_MARKET"?"badge-blue":s.stress_class==="IDIOSYNCRATIC_SECTOR"?"badge-amber":"badge-gray"}">${s.stress_class==="PURE_MARKET"?"纯市场":s.stress_class==="IDIOSYNCRATIC_SECTOR"?"个股/行业":"复合风险"}</span> <strong>${s.scenario}</strong></td>
                    <td class="num ${colorClass(s.long_pnl)}">${fmtMoney(s.long_pnl, cur)}</td>
                    <td class="num ${colorClass(s.short_pnl)}">${fmtMoney(s.short_pnl, cur)}</td>
                    <td class="num ${colorClass(s.other_risk_pnl)}">${fmtMoney(s.other_risk_pnl, cur)}</td>
                    <td class="num neg">${s.cost_drag > 0 ? "-" + fmtMoney(s.cost_drag, cur, 2) : "0"}</td>
                    <td class="num ${colorClass(s.total_pnl)}"><strong>${fmtMoney(s.total_pnl, cur)} (${s.total_pnl_pct_nav}%)</strong></td>
                  </tr>`).join("")}
              </tbody>
            </table></div>
          </div>
        </div>
      </details>
    </div>
  `;

  renderCandlestickChart("sd-kline-chart", tr.kline_series, tr.key_levels);

  // Interactive workbench recalculation
  function applyWorkbench() {
    state.unifiedBenchmark = document.getElementById("wb-ub").value;
    state.betaWindow = Number(document.getElementById("wb-win").value || 120);
    state.plannedAmount = Number(document.getElementById("wb-plan-amt").value || state.plannedAmount);
    state.totalCapital = Number(document.getElementById("wb-total-cap").value || state.totalCapital);
    state.availableMargin = Number(document.getElementById("wb-margin").value || state.availableMargin);
    state.targetBetaPartial = Number(document.getElementById("wb-tbeta").value ?? 0.35);
    state.horizonDays = Number(document.getElementById("wb-horizon").value || 20);
    const brEl = document.getElementById("wb-borrow");
    if (brEl) state.customBorrowRatePct = brEl.value.trim() === "" ? null : Number(brEl.value);
    const rkEl = document.getElementById("wb-risk");
    if (rkEl) state.maxRiskBudgetPct = Number(rkEl.value || 12);
    state.analysisCache = null;
    persistState();
    renderStockDetailView(container, navigate, false);
  }

  document.getElementById("btn-sd-recalc").onclick = applyWorkbench;
  document.getElementById("wb-ub").onchange = applyWorkbench;
  document.getElementById("wb-win").onchange = applyWorkbench;
  document.getElementById("btn-sd-refresh").onclick = () => renderStockDetailView(container, navigate, true);
  document.getElementById("btn-sd-to-plan").onclick = () => navigate("trade_plan");
  document.getElementById("btn-sd-to-hedge").onclick = () => navigate("beta_hedge");

  document.getElementById("btn-save-watch").onclick = () => {
    state.savedWatchRules[d.symbol] = {
      saved_at: new Date().toISOString(),
      price: ov.price,
      invalidation: tr.key_levels.invalidation_reference,
      beta: bm.stock_beta_to_unified,
      benchmark: d.unified_benchmark,
      rules: mon.exit_rules,
    };
    persistState();
    showToast(`已保存 ${d.symbol} 的退出与监控观察条件`);
    document.getElementById("btn-save-watch").textContent = "✓ 已保存观察条件（更新）";
  };

  container.querySelectorAll(".sd-save-plan").forEach((btn) => {
    btn.onclick = async () => {
      if (!state.authToken) {
        showToast("请先登录私人账户以保存待执行清单");
        return navigate("portfolio");
      }
      const p = d.plans[Number(btn.dataset.idx)];
      try {
        await api.savePendingPlan(d.market, d.symbol, p.title, p);
        showToast("已保存至私人待执行清单（不会自动记为已成交）");
      } catch (err) {
        showToast(`保存失败：${err.message}`);
      }
    };
  });

  container.querySelectorAll(".sd-export-checklist").forEach((btn) => {
    btn.onclick = () => {
      const p = d.plans[Number(btn.dataset.idx)];
      const blob = new Blob([JSON.stringify(p.final_trade_checklist, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `ASTRA_Checklist_${d.symbol}_${p.plan_id}.json`;
      a.click();
      showToast("已导出标准化最终交易清单 JSON");
    };
  });
}
