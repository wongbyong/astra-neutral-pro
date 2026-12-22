// 05 | Beta对冲 (Sections 12, 13, 14, 15): 60/120/252d OLS Beta Matrix, CN IF/IH/IC/IM Integer-Lot Engine, US ETF & Cointegration Pairs

import { disposeAllCharts, renderEChart } from "../charts.js";
import { tip } from "../i18n.js";
import { colorClass, fmtMoney, fmtNum, fmtPct, showToast, state } from "../state.js";
import { ensureAnalysisLoaded } from "./stock_detail.js";

export async function renderBetaHedgeView(container, navigate) {
  disposeAllCharts();
  container.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在计算 ${state.symbol} 多窗口 OLS Beta、样本外对冲有效性及合约整数手方案...</div>`;

  let d;
  try {
    d = await ensureAnalysisLoaded(false);
  } catch (err) {
    container.innerHTML = `<div class="panel"><div class="alert-box alert-err">${err.message}</div></div>`;
    return;
  }

  const bm = d.beta_matrix;
  const pbi = d.portfolio_beta_impact;
  const hNeutral = d.hedge_analysis_neutral;
  const cur = d.currency;

  const bmRows = Object.values(bm.benchmarks || {}).map((b) => {
    const w60 = b.windows["60d"];
    const w120 = b.windows["120d"];
    const w252 = b.windows["252d"];
    const isPrimary = b.benchmark_code === bm.primary_benchmark;
    return `
      <tr>
        <td><strong>${b.benchmark_name}</strong> <span class="mono muted">${b.benchmark_code}</span> ${isPrimary ? '<span class="badge badge-blue">推荐主基准</span>' : ""}</td>
        <td class="mono">${b.hedge_instrument}</td>
        <td class="num">${w60 ? fmtNum(w60.beta, 3) : "--"}</td>
        <td class="num"><strong>${w120 ? fmtNum(w120.beta, 3) : fmtNum(b.recommended_beta, 3)}</strong><div class="muted" style="font-size:10px;">95%CI: ${w120 ? `[${w120.ci_95[0]}, ${w120.ci_95[1]}]` : "--"}</div></td>
        <td class="num">${w252 ? fmtNum(w252.beta, 3) : "--"}</td>
        <td class="num">${w120 ? fmtNum(w120.correlation, 3) : "--"} / <strong>${w120 ? fmtNum(w120.r_squared, 3) : "--"}</strong></td>
        <td class="num pos">${b.oos_hedge_test?.oos_var_reduction_pct != null ? fmtNum(b.oos_hedge_test.oos_var_reduction_pct, 1) + "%" : "--"}</td>
        <td class="num">${w120 ? w120.sample_size : "--"}</td>
        <td><span class="badge ${b.beta_drift==='稳定'?'badge-green':'badge-amber'}">${b.beta_drift}</span></td>
        <td class="num"><strong>${fmtNum(b.hedge_suitability_score, 1)}</strong></td>
      </tr>
    `;
  }).join("");

  // Market-specific hedge matrix (CN CFFEX vs US ETF/Pairs)
  let hedgeSectionHtml = "";
  if (d.market === "CN") {
    const compRows = (hNeutral.comparisons || []).map((c) => {
      const fl = c.lot_options.floor;
      const cl = c.lot_options.ceil;
      const rec = c.recommended_option;
      return `
        <tr>
          <td>
            <strong>${c.dominant_contract_code}</strong> <span class="badge badge-gray">${c.product}</span>
            <div class="muted" style="font-size:11px;">${c.index_name} · 乘数 ${c.multiplier} · 到期 ${c.expiry_date} (${c.days_to_expiry}天)</div>
          </td>
          <td class="num">${fmtNum(c.futures_price, 1)}<div class="muted" style="font-size:10px;">基差 ${fmtPct(c.basis_pct)} (年化${fmtPct(c.annualized_basis_pct)})</div></td>
          <td class="num">¥${fmtNum(c.lot_notional, 0)}<div class="muted" style="font-size:10px;">保证金 ¥${fmtNum(c.margin_per_lot_broker, 0)}</div></td>
          <td class="num">${fmtNum(c.beta_to_index, 2)} / R² ${fmtNum(c.r_squared, 2)}</td>
          <td class="num"><strong>${fmtNum(c.theoretical_short_lots, 2)}</strong><div class="muted" style="font-size:10px;">已有空单 ${c.existing_short_lots} 手</div></td>
          <td style="font-size:11.5px;">
            <div>向下(${fl.total_short_lots}手): 残余β <strong class="mono">${fl.residual_nav_beta}</strong> | ${fl.feasible ? "可行" : "超限"}</div>
            <div>向上(${cl.total_short_lots}手): 残余β <strong class="mono">${cl.residual_nav_beta}</strong> | ${cl.feasible ? "可行" : "过度对冲/缺保证金"}</div>
          </td>
          <td class="num">¥${fmtNum(rec.total_estimated_cost, 0)}<div class="muted" style="font-size:10px;">含佣金+基差+展期</div></td>
          <td>
            <span class="badge ${rec.total_short_lots > 0 && rec.feasible ? "badge-green" : "badge-red"}">${rec.action_text}</span>
          </td>
        </tr>
      `;
    }).join("");

    const multiHtml = hNeutral.multi_future_combination
      ? `<div class="alert-box alert-ok" style="margin-top:10px;">
           <strong>多股指期货协方差组合对冲推荐：</strong>
           ${hNeutral.multi_future_combination.legs.map((l) => `${l.contract_code} 卖空 ${l.short_lots} 手`).join(" + ")} ｜
           总保证金 ¥${fmtNum(hNeutral.multi_future_combination.total_margin_required, 0)} ｜
           样本方差缩减 ${hNeutral.multi_future_combination.variance_reduction_pct}%（${hNeutral.multi_future_combination.method_note}）
         </div>`
      : "";

    hedgeSectionHtml = `
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div>
            <div class="panel-title">A股中金所股指期货对冲引擎（IF / IH / IC / IM 整数手测算） ${tip("basis")}</div>
            <div class="panel-sub">理论手数 = (当前名义Beta敞口 - 目标名义Beta敞口) ÷ 单手期货名义价值；已自动扣除已有空头期货持仓。</div>
          </div>
        </div>
        ${!hNeutral.feasible ? `
          <div class="alert-box alert-err">
            <strong>${hNeutral.infeasible_message}</strong>
            <ul style="margin:6px 0 0 16px;">${(hNeutral.alternatives || []).map((a) => `<li>${a}</li>`).join("")}</ul>
          </div>` : ""}
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr>
              <th>实际可交易合约</th><th class="num">期货报价 / 基差</th><th class="num">单手名义 / 保证金</th>
              <th class="num">Beta / R²</th><th class="num">理论空头手数</th><th>取整残余风险对比(向下 vs 向上)</th>
              <th class="num">预估对冲成本</th><th>建议动作</th>
            </tr></thead>
            <tbody>${compRows}</tbody>
          </table>
        </div>
        ${multiHtml}
      </div>
    `;
  } else {
    const usRows = (hNeutral.comparisons || []).map((c) => `
      <tr>
        <td><strong>${c.instrument}</strong> <span class="badge ${c.hedge_type==='SECTOR_ETF'?'badge-blue':c.hedge_type==='STOCK_PAIR'?'badge-amber':'badge-gray'}">${c.hedge_type_cn}</span></td>
        <td class="num">$${fmtNum(c.instrument_price, 2)}</td>
        <td class="num">${fmtNum(c.instrument_beta_to_spy, 2)}</td>
        <td class="num">${c.recommended_short_shares.toLocaleString()} 股</td>
        <td class="num">$${fmtNum(c.short_notional, 0)}</td>
        <td class="num">${fmtNum(c.residual_nav_beta, 3)}</td>
        <td class="num pos">${c.oos_vol_reduction_pct != null ? fmtNum(c.oos_vol_reduction_pct, 1) + "%" : "--"}</td>
        <td class="num">${fmtNum(c.estimated_borrow_rate_annual_pct, 2)}% ($${fmtNum(c.estimated_total_cost, 0)})</td>
        <td><span class="badge ${c.borrow_status==='CONFIRMED_ETB'?'badge-green':'badge-amber'}">${c.borrow_status}</span></td>
      </tr>
    `).join("");

    const pairRows = (hNeutral.pair_analyses || []).map((p) => `
      <tr>
        <td><strong>Long ${p.long_symbol} / Short ${p.short_symbol}</strong></td>
        <td class="num">${fmtNum(p.correlation, 3)}</td>
        <td class="num"><strong>${fmtNum(p.cointegration_pvalue, 4)}</strong> ${p.cointegration_significant ? '<span class="badge badge-green">显著</span>' : '<span class="badge badge-red">不显著</span>'}</td>
        <td class="num ${Math.abs(p.spread_z_score) >= 2 ? 'warn' : ''}">${fmtNum(p.spread_z_score, 2)}</td>
        <td class="num">${p.half_life_days ? p.half_life_days + " 天" : "无收敛"}</td>
        <td>${p.structural_stable ? '<span class="badge badge-green">结构稳定</span>' : '<span class="badge badge-amber">比率漂移</span>'}</td>
        <td style="font-size:11.5px;">${p.mean_reversion_evidence}</td>
      </tr>
    `).join("");

    hedgeSectionHtml = `
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div class="panel-title">美股指数ETF / 行业ETF / 同行业股票配对对冲比较</div>
        </div>
        <div class="alert-box alert-warn" style="font-size:11.5px;">${hNeutral.borrow_disclaimer}</div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr>
              <th>对冲工具与类型</th><th class="num">工具现价</th><th class="num">工具对SPY Beta</th>
              <th class="num">建议卖空股数</th><th class="num">空头名义金额</th><th class="num">残余NAV Beta</th>
              <th class="num">样本外波动降幅</th><th class="num">借券费率/周期成本</th><th>借券状态</th>
            </tr></thead>
            <tbody>${usRows}</tbody>
          </table>
        </div>
        <div class="panel-title" style="margin-top:8px;">同行业配对交易 Engle-Granger 协整与价差 Z-Score 诊断 ${tip("coint")}</div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>配对方向</th><th class="num">相关性</th><th class="num">协整 p-value</th><th class="num">当前Z-Score</th><th class="num">半衰期</th><th>结构稳定性</th><th>均值回归统计证据</th></tr></thead>
            <tbody>${pairRows}</tbody>
          </table>
        </div>
        ${hNeutral.pair_analyses?.length ? `<div id="us-pair-zchart" class="chart-box-sm"></div>` : ""}
      </div>
    `;
  }

  container.innerHTML = `
    <div class="stack">
      <!-- Portfolio Incremental Beta Impact (Before vs After Adding Candidate Trade) -->
      <div class="panel">
        <div class="panel-header">
          <div class="panel-title">买入前后组合 Beta 变化测算（统一 NAV 分母 + 名义货币敞口） ${tip("nav_beta")}</div>
          <button class="btn btn-outline btn-xs" id="btn-bh-add-existing">模拟已有持仓/已有空头期货</button>
        </div>
        <div class="grid-4">
          <div class="kpi-card">
            <div class="kpi-label">买入前组合 NAV Beta</div>
            <div class="kpi-val mono">${fmtNum(pbi.before.portfolio_nav_beta, 3)}</div>
            <div class="kpi-sub">名义Beta敞口 ${fmtMoney(pbi.before.nominal_beta_exposure, cur, 0)}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">买入后（对冲前）NAV Beta</div>
            <div class="kpi-val mono warn">${fmtNum(pbi.after.portfolio_nav_beta, 3)}</div>
            <div class="kpi-sub">名义Beta敞口 ${fmtMoney(pbi.after.nominal_beta_exposure, cur, 0)}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">本次新增 Beta 增量</div>
            <div class="kpi-val mono accent">${pbi.delta_nav_beta >= 0 ? "+" : ""}${fmtNum(pbi.delta_nav_beta, 3)}</div>
            <div class="kpi-sub">新增名义敞口 ${fmtMoney(pbi.delta_nominal_beta_exposure, cur, 0)}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">可用对冲保证金</div>
            <div class="kpi-val mono">${fmtMoney(state.availableMargin, cur, 0)}</div>
            <div class="kpi-sub">总账户净值 ${fmtMoney(pbi.nav, cur, 0)}</div>
          </div>
        </div>
        <!-- Inline Incremental Existing Position Simulator (Scenario 3 UI) -->
        <div id="existing-pos-editor" class="hidden" style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border);">
          <div class="form-grid">
            <div class="field"><label>已有股票持仓总市值</label><input id="ex-mv" type="number" class="form-input mono" value="1000000" /></div>
            <div class="field"><label>已有股票持仓平均Beta</label><input id="ex-beta" type="number" step="0.05" class="form-input mono" value="1.05" /></div>
            <div class="field"><label>已有空头期货品种(如IF/IC/IM)</label><input id="ex-fut-sym" class="form-input mono" value="IF2606" /></div>
            <div class="field"><label>已有空头期货手数</label><input id="ex-fut-qty" type="number" class="form-input mono" value="1" /></div>
            <div class="field" style="justify-content:flex-end;"><button class="btn btn-primary btn-sm" id="btn-apply-existing">代入已有仓位并重算增量手数</button></div>
          </div>
        </div>
      </div>

      <!-- Core OLS Beta Matrix + 60d Rolling Beta Chart -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div class="panel-title">核心 OLS Beta 矩阵（60日 / 120日 / 252日 滚动窗口） ${tip("beta")} ${tip("r2")}</div>
          <div class="panel-sub">${bm.methodology_note}</div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr>
              <th>基准指数 / ETF</th><th>对冲工具</th><th class="num">60日Beta</th><th class="num">120日Beta (95%CI)</th>
              <th class="num">252日Beta</th><th class="num">相关系数 / R²</th><th class="num">样本外方差降幅</th>
              <th class="num">样本数N</th><th>Beta趋势</th><th class="num">综合适配分</th>
            </tr></thead>
            <tbody>${bmRows}</tbody>
          </table>
        </div>
        <div id="rolling-beta-chart" class="chart-box-sm"></div>
      </div>

      <!-- Market-specific Hedge Engine Section -->
      ${hedgeSectionHtml}

      <div class="row-gap">
        <button class="btn btn-primary" id="bh-goto-stress">带入当前参数进入极端压力测试 →</button>
        <button class="btn btn-outline" id="bh-goto-plan">返回三套交易方案对比</button>
      </div>
    </div>
  `;

  // Render 60d rolling Beta chart
  if (bm.rolling_beta_60d?.length) {
    renderEChart("rolling-beta-chart", {
      title: { text: `${d.symbol} vs ${bm.primary_benchmark} 60日滚动Beta走势`, textStyle: { color: "#94a3b8", fontSize: 12 } },
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 20, top: 36, bottom: 26 },
      xAxis: { type: "category", data: bm.rolling_beta_60d.map((x) => x.date), axisLine: { lineStyle: { color: "#1e2d47" } } },
      yAxis: { type: "value", splitLine: { lineStyle: { color: "#1e2d47" } } },
      series: [{ type: "line", data: bm.rolling_beta_60d.map((x) => x.beta_60d), smooth: true, lineStyle: { color: "#38bdf8", width: 2 }, showSymbol: false }],
    });
  }

  // Render US pair spread Z-score chart if applicable
  if (d.market === "US" && hNeutral.pair_analyses?.length) {
    const p0 = hNeutral.pair_analyses[0];
    renderEChart("us-pair-zchart", {
      title: { text: `配对价差 Z-Score (${p0.long_symbol} / ${p0.short_symbol})`, textStyle: { color: "#94a3b8", fontSize: 12 } },
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 20, top: 36, bottom: 26 },
      xAxis: { type: "category", data: p0.z_score_series.map((x) => x.date) },
      yAxis: { type: "value", splitLine: { lineStyle: { color: "#1e2d47" } } },
      series: [{
        type: "line",
        data: p0.z_score_series.map((x) => x.z_score),
        lineStyle: { color: "#f59e0b", width: 2 },
        showSymbol: false,
        markLine: { data: [{ yAxis: 2 }, { yAxis: 0 }, { yAxis: -2 }], lineStyle: { color: "#64748b", type: "dashed" } },
      }],
    });
  }

  document.getElementById("btn-bh-add-existing").onclick = () => {
    document.getElementById("existing-pos-editor").classList.toggle("hidden");
  };
  document.getElementById("btn-apply-existing").onclick = () => {
    const mv = Number(document.getElementById("ex-mv").value || 0);
    const b = Number(document.getElementById("ex-beta").value || 1.0);
    const fsym = document.getElementById("ex-fut-sym").value.trim().toUpperCase();
    const fqty = Number(document.getElementById("ex-fut-qty").value || 0);
    state.existingPositions = mv > 0 ? [{ symbol: "EXISTING_BASKET", market_value: mv, beta: b }] : [];
    state.existingShortFutures = (fsym && fqty > 0) ? [{ symbol: fsym, quantity: fqty }] : [];
    state.analysisCache = null;
    showToast("已代入已有持仓与空头期货，正在重算增量对冲手数...");
    renderBetaHedgeView(container, navigate);
  };

  document.getElementById("bh-goto-stress").onclick = () => navigate("risk_monitor");
  document.getElementById("bh-goto-plan").onclick = () => navigate("trade_plan");
}
