// 03 | 个股分析 (7-Part Deep Decision Workbench — Section 10)

import { api } from "../api.js";
import { disposeAllCharts, renderCandlestickChart, renderEChart } from "../charts.js";
import { tip } from "../i18n.js";
import { colorClass, fmtMoney, fmtNum, fmtPct, state } from "../state.js";

export async function ensureAnalysisLoaded(force = false) {
  if (!force && state.analysisCache && state.analysisCache.symbol === state.symbol && state.analysisCache.market === state.market) {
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
    allow_futures_or_short: state.allowFuturesOrShort,
    existing_positions: state.existingPositions,
    existing_short_futures: state.existingShortFutures,
    force_refresh: force,
  };
  const data = await api.analyze(payload);
  state.analysisCache = data;
  state.symbol = data.symbol;
  state.market = data.market;
  return data;
}

export async function renderStockDetailView(container, navigate, force = false) {
  disposeAllCharts();
  container.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在拉取 ${state.symbol} 真实行情、计算8大类多因子、Purged Walk-Forward 预测与多窗口Beta对冲...</div>`;

  let d;
  try {
    d = await ensureAnalysisLoaded(force);
  } catch (err) {
    const p = err.payload || {};
    container.innerHTML = `
      <div class="panel">
        <div class="alert-box alert-err">
          <strong>真实行情不可用 — 已触发防造假断路保护</strong><br/>
          ${err.message}<br/>
          <span class="mono">尝试数据源：${(p.attempted_sources || []).join(", ") || "N/A"} | fabricated_fallback: ${String(p.fabricated_fallback ?? false)}</span>
        </div>
      </div>`;
    return;
  }

  const q = d.quote;
  const tr = d.trend;
  const fac = d.factors;
  const fc = d.forecast;
  const bm = d.beta_matrix;
  const cur = d.currency;

  const verdictBadge =
    d.verdict.code === "LONG_CANDIDATE" ? "badge-green" :
    d.verdict.code === "NOT_ELIGIBLE" || d.verdict.code === "SHORT_CANDIDATE" ? "badge-red" : "badge-amber";

  // Category factor rows
  const catRows = Object.values(fac.categories).map((c) => `
    <tr>
      <td><strong>${c.name}</strong> <span class="muted">${c.name_en}</span></td>
      <td class="num"><strong>${fmtNum(c.score, 1)}</strong></td>
      <td style="width:160px;"><div class="factor-bar-bg"><div class="factor-bar-fill" style="width:${c.score}%;background:${c.score>=65?'var(--green)':c.score<=35?'var(--red)':'var(--accent)'};"></div></div></td>
      <td class="num">${c.z_score >= 0 ? "+" : ""}${fmtNum(c.z_score, 2)}</td>
      <td class="num">${fmtNum(c.weight_pct, 1)}%</td>
      <td><span class="badge ${c.score>=65?'badge-green':c.score<=35?'badge-red':'badge-gray'}">${c.direction}</span></td>
    </tr>
  `).join("");

  // Raw fundamental evidence grid
  const rawDisp = fac.display_raw || {};
  const rawCards = [
    ["PE (TTM)", rawDisp.pe_ttm],
    ["PB", rawDisp.pb],
    ["ROE (%)", rawDisp.roe_pct != null ? `${rawDisp.roe_pct}%` : null],
    ["毛利率 (%)", rawDisp.gross_margin_pct != null ? `${rawDisp.gross_margin_pct}%` : null],
    ["营收增速 (%)", rawDisp.revenue_growth_pct != null ? `${rawDisp.revenue_growth_pct}%` : null],
    ["净利增速 (%)", rawDisp.net_profit_growth_pct != null ? `${rawDisp.net_profit_growth_pct}%` : null],
    ["60日波动率", rawDisp.hist_vol_60d_pct != null ? `${rawDisp.hist_vol_60d_pct}%` : null],
    ["252日最大回撤", rawDisp.max_dd_252d_pct != null ? `${rawDisp.max_dd_252d_pct}%` : null],
    ["60日残差动量", rawDisp.resid_mom_60d_pct != null ? fmtPct(rawDisp.resid_mom_60d_pct) : null],
    ["特质波动率", rawDisp.idio_vol_pct != null ? `${rawDisp.idio_vol_pct}%` : null],
  ].map(([k, v]) => `
    <div class="kpi-card">
      <div class="kpi-label">${k}</div>
      <div class="kpi-val mono" style="font-size:15px;">${v ?? "--"}</div>
    </div>
  `).join("");

  // Forecast 5d/20d/60d cards
  const fcCards = ["5d", "20d", "60d"].map((hk) => {
    const h = fc.horizons[hk];
    return `
      <div class="kpi-card">
        <div class="row-between">
          <strong>${h.horizon_days}日周期</strong>
          <span class="badge ${h.calibrated ? "badge-green" : "badge-amber"}">${h.calibrated ? "样本外已校准" : "未达校准门槛(仅排名)"}</span>
        </div>
        <div style="margin-top:6px;font-size:12px;">
          <div>方向观察：<strong>${h.direction_hint || "--"}</strong></div>
          <div>预期超额收益：<strong class="mono">${h.calibrated ? fmtPct(h.expected_excess_return_pct) : "不输出虚构预测"}</strong></div>
          <div>80%预测区间：<span class="mono">${h.prediction_interval_pct ? `[${h.prediction_interval_pct[0]}%, ${h.prediction_interval_pct[1]}%]` : "--"}</span></div>
          <div>区间波动 / 95%VaR：<span class="mono">${h.expected_horizon_vol_pct}% / ${h.downside_var95_pct}%</span></div>
          <div class="muted" style="font-size:11px;margin-top:4px;">OOS N=${h.oos_metrics.samples} | Linear IC=${h.oos_metrics.linear_ic ?? "--"} | LGBM IC=${h.oos_metrics.lgbm_ic ?? "--"}</div>
          <div class="muted" style="font-size:11px;margin-top:3px;">${h.reason}</div>
        </div>
      </div>
    `;
  }).join("");

  // News evidence
  const newsHtml = (fac.news_evidence || []).length
    ? fac.news_evidence.map((n) => `
        <div style="padding:6px 0;border-bottom:1px solid var(--border);font-size:12px;">
          <span class="badge ${n.polarity==='偏正面'?'badge-green':n.polarity==='偏负面'?'badge-red':'badge-gray'}">${n.polarity}</span>
          <strong style="margin-left:6px;">${n.title}</strong>
          <span class="muted mono" style="margin-left:6px;font-size:11px;">${n.source} · ${n.published_at}</span>
        </div>`).join("")
    : `<div class="muted" style="font-size:12px;">${fac.news_label || "暂无近期公开新闻样本"}</div>`;

  // Plan summary strip (Part 7)
  const planRows = d.plans.map((p) => `
    <tr>
      <td><strong>${p.title}</strong><div class="muted" style="font-size:11px;">${p.subtitle}</div></td>
      <td>${p.feasible ? '<span class="badge badge-green">可行</span>' : `<span class="badge badge-red">不可行</span><div class="neg" style="font-size:11px;">${p.infeasible_reason || ""}</div>`}</td>
      <td class="mono">${p.hedge_leg.action_summary}</td>
      <td class="num">${fmtNum(p.risk_metrics.post_hedge_nav_beta, 3)}</td>
      <td class="num">${fmtNum(p.risk_metrics.residual_vol_pct, 1)}%</td>
      <td class="num">${fmtMoney(p.risk_metrics.total_estimated_cost, cur, 0)}</td>
      <td class="num ${colorClass(p.risk_metrics.stress_crash_10pct_pnl)}">${fmtMoney(p.risk_metrics.stress_crash_10pct_pnl, cur, 0)}</td>
    </tr>
  `).join("");

  container.innerHTML = `
    <div class="stack">
      <!-- Data Provenance Banner -->
      <div class="alert-box ${d.provenance.is_stale ? "alert-err" : "alert-ok"} row-between">
        <div>
          <strong>真实行情溯源：</strong><span class="mono">${d.provenance.source}</span> ｜ 行情时间：<span class="mono">${d.provenance.quote_time}</span> ｜ ${d.provenance.delay_note} ｜ 覆盖：${d.provenance.coverage}
        </div>
        <div class="row-gap">
          <button class="btn btn-outline btn-xs" id="btn-sd-refresh">强制刷新行情</button>
          <button class="btn btn-primary btn-xs" id="btn-sd-to-plan">进入完整交易方案 →</button>
          <button class="btn btn-emerald btn-xs" id="btn-sd-to-hedge">进入 Beta 对冲测算 →</button>
        </div>
      </div>

      <!-- Part 1: Comprehensive Verdict -->
      <div class="panel">
        <div class="row-between" style="margin-bottom:12px;">
          <div>
            <div style="display:flex;align-items:center;gap:10px;">
              <h2 style="font-size:20px;">${q.name} <span class="mono accent">${d.symbol}</span></h2>
              <span class="badge badge-gray">${d.market} · ${q.sector || "综合"}</span>
              <span class="badge ${verdictBadge}" style="font-size:12px;">${d.verdict.label}</span>
              <span class="badge badge-blue">趋势：${tr.classification}</span>
            </div>
            <div class="panel-sub" style="margin-top:4px;">市场环境联动：${d.market_regime.regime}（风险偏好 ${d.market_regime.risk_appetite_score}/100，预算系数 ${d.market_regime.risk_budget_multiplier}x）</div>
          </div>
          <div style="text-align:right;">
            <div class="mono" style="font-size:24px;font-weight:700;">${fmtMoney(q.price, cur, 2)}</div>
            <div class="mono ${colorClass(q.change_pct)}" style="font-size:13px;">${q.change >= 0 ? "+" : ""}${fmtNum(q.change, 2)} (${fmtPct(q.change_pct)})</div>
          </div>
        </div>

        <div class="grid-3">
          <div class="kpi-card">
            <div class="kpi-label">多因子综合分位 ${tip("factor_score")}</div>
            <div class="kpi-val mono accent">${fmtNum(fac.composite_score, 1)} / 100</div>
            <div class="kpi-sub">数据完整度 ${fac.data_coverage_pct}% · 不等于上涨概率</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">最佳匹配基准 120日Beta ${tip("beta")}</div>
            <div class="kpi-val mono">${fmtNum(bm.primary_beta, 3)}</div>
            <div class="kpi-sub">主基准：${bm.primary_benchmark}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">候选买入数量 / 金额</div>
            <div class="kpi-val mono">${d.sizing.candidate_shares.toLocaleString()} 股</div>
            <div class="kpi-sub">${fmtMoney(d.sizing.candidate_amount, cur, 0)}（占总资金 ${d.sizing.weight_of_total_capital_pct}%）</div>
          </div>
        </div>

        <div style="margin-top:12px;display:grid;gap:6px;font-size:12.5px;">
          <div><strong>① 为什么值得研究：</strong>${d.rationale_cn.why_watch}</div>
          <div><strong>② 趋势与基本面一致性：</strong>${d.verdict.consistency}</div>
          <div><strong>③ 估值与过热风险评估：</strong>${d.verdict.overheat_risk}</div>
        </div>
      </div>

      <!-- Part 2: Real K-line Chart + Trend Triggers -->
      <div class="grid-main-side">
        <div class="panel">
          <div class="panel-header">
            <div class="panel-title">第二部分：真实行情与K线走势（MA5 / MA20 / MA60 / MA120 + 成交量）</div>
            <div class="panel-sub mono">MA5:${tr.price_trend.ma5} | MA20:${tr.price_trend.ma20} | MA60:${tr.price_trend.ma60}</div>
          </div>
          <div id="sd-kline-chart" class="chart-box"></div>
        </div>

        <div class="panel stack" style="gap:10px;">
          <div class="panel-header" style="margin-bottom:0;">
            <div class="panel-title">趋势判断触发条件与量价诊断</div>
          </div>
          <div class="alert-box">
            <strong>归类：${tr.classification}</strong>
            <ul style="margin:6px 0 0 16px;font-size:12px;">
              ${tr.triggers.map((t) => `<li>${t}</li>`).join("")}
            </ul>
          </div>
          <div class="plan-kv"><span>量价状态</span><strong>${tr.volume_price.state}（5日量比 ${tr.volume_price.rel_vol_5d}x）</strong></div>
          <div class="plan-kv"><span>RSI(14) / MACD柱</span><span class="mono">${tr.indicators.rsi14} / ${tr.indicators.macd_hist}</span></div>
          <div class="plan-kv"><span>ATR(14) / 占现价</span><span class="mono">${tr.indicators.atr14} (${tr.indicators.atr_pct}%)</span></div>
          <div class="plan-kv"><span>布林带 %B / 带宽</span><span class="mono">${tr.indicators.bb_pct_b} / ${tr.indicators.bb_bandwidth_pct}%</span></div>
          <div class="plan-kv"><span>相对大盘 20日 / 60日</span><span class="mono">${fmtPct(tr.relative_performance.vs_market_20d_pct)} / ${fmtPct(tr.relative_performance.vs_market_60d_pct)}</span></div>
          <div class="plan-kv"><span>60日残差动量 ${tip("residual_mom")}</span><strong class="mono ${colorClass(tr.relative_performance.residual_momentum_60d_pct)}">${fmtPct(tr.relative_performance.residual_momentum_60d_pct)}</strong></div>
          <div class="plan-kv"><span>参考支撑 / 压力 / 失效位</span><span class="mono">${tr.key_levels.support_reference} / ${tr.key_levels.resistance_reference} / <span class="neg">${tr.key_levels.invalidation_reference}</span></span></div>
        </div>
      </div>

      <!-- Part 3: Multi-Factor Evidence -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div class="panel-title">第三部分：8大类多因子证据拆解 ${tip("factor_score")}</div>
          <div class="panel-sub">${fac.score_disclaimer}</div>
        </div>
        <div class="grid-2">
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>因子大类</th><th class="num">分位(0-100)</th><th>强弱条</th><th class="num">Z值</th><th class="num">权重</th><th>方向</th></tr></thead>
              <tbody>${catRows}</tbody>
            </table>
          </div>
          <div id="sd-factor-chart" class="chart-box-sm"></div>
        </div>
        <div class="grid-4" style="grid-template-columns:repeat(auto-fit,minmax(130px,1fr));">${rawCards}</div>
        <div>
          <div class="panel-sub" style="margin-bottom:4px;">事件与新闻文本证据（仅采用带真实来源与发布时间的公开资讯）</div>
          ${newsHtml}
        </div>
      </div>

      <!-- Part 4: Future Excess Return Forecast & OOS Calibration Gate -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div class="panel-title">第四部分：5日 / 20日 / 60日 未来超额表现研究与样本外验证门控 ${tip("oos_ic")}</div>
          <div class="panel-sub">${fc.validation_method}</div>
        </div>
        <div class="grid-3">${fcCards}</div>
      </div>

      <!-- Parts 5, 6, 7: Trade Plan, Hedging & 3-Plan Comparison -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div class="panel-title">第五至七部分：交易计划、Beta对冲与三套备选方案对比</div>
          <div class="row-gap">
            <button class="btn btn-primary btn-sm" id="btn-sd-to-plan-2">进入交易方案页（导出/保存待执行） →</button>
            <button class="btn btn-outline btn-sm" id="btn-sd-to-hedge-2">展开详细 Beta 与合约矩阵 →</button>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr>
              <th>备选方案</th><th>可行性</th><th>对冲操作建议</th>
              <th class="num">对冲后NAV Beta</th><th class="num">预计残余波动</th><th class="num">预估总成本</th><th class="num">大盘-10%情景损益</th>
            </tr></thead>
            <tbody>${planRows}</tbody>
          </table>
        </div>
      </div>
    </div>
  `;

  // Render charts
  renderCandlestickChart("sd-kline-chart", tr.kline_series, tr.key_levels);
  const cats = Object.values(fac.categories);
  renderEChart("sd-factor-chart", {
    tooltip: { trigger: "axis" },
    grid: { left: 90, right: 20, top: 15, bottom: 25 },
    xAxis: { type: "value", min: 0, max: 100, splitLine: { lineStyle: { color: "#1e2d47" } } },
    yAxis: { type: "category", data: cats.map((c) => c.name), axisLine: { lineStyle: { color: "#1e2d47" } } },
    series: [{
      type: "bar",
      data: cats.map((c) => ({
        value: c.score,
        itemStyle: { color: c.score >= 65 ? "#10b981" : c.score <= 35 ? "#ef4444" : "#38bdf8" },
      })),
      barWidth: 14,
    }],
  });

  document.getElementById("btn-sd-refresh").onclick = () => renderStockDetailView(container, navigate, true);
  document.getElementById("btn-sd-to-plan").onclick = () => navigate("trade_plan");
  document.getElementById("btn-sd-to-plan-2").onclick = () => navigate("trade_plan");
  document.getElementById("btn-sd-to-hedge").onclick = () => navigate("beta_hedge");
  document.getElementById("btn-sd-to-hedge-2").onclick = () => navigate("beta_hedge");
}
