// 05 | Beta对冲 (P0-01 Unified Benchmark Switcher + P0-04 3-Layer Feasibility, Borrow Sensitivity & CN Integer Lots)

import { disposeAllCharts, renderEChart } from "../charts.js";
import { tip } from "../i18n.js";
import { fmtMoney, fmtNum, fmtPct, persistState, showToast, state, statusBadgeClass } from "../state.js";
import { ensureAnalysisLoaded } from "./stock_detail.js";

export async function renderBetaHedgeView(container, navigate) {
  disposeAllCharts();
  container.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在计算 ${state.symbol} 统一基准 OLS Beta 与多工具对冲矩阵...</div>`;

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

  const bmSwitcherOpts = (bm.available_unified_benchmarks || []).map((b) =>
    `<option value="${b.code}" ${b.code === d.unified_benchmark ? "selected" : ""}>${b.code} (${b.name})</option>`
  ).join("");

  const bmRows = Object.values(bm.benchmarks || {}).map((b) => {
    const w60 = b.windows["60d"];
    const w120 = b.windows["120d"];
    const w252 = b.windows["252d"];
    const isLocked = b.benchmark_code === bm.unified_benchmark;
    const toUb = bm.benchmark_betas_to_unified?.[b.benchmark_code];
    return `
      <tr>
        <td><strong>${b.benchmark_name}</strong> <span class="mono muted">${b.benchmark_code}</span> ${isLocked ? '<span class="badge badge-blue">当前锁定统一基准</span>' : ""}</td>
        <td class="mono">${b.hedge_instrument}</td>
        <td class="num">${w60 ? fmtNum(w60.beta, 3) : "--"}</td>
        <td class="num"><strong>${w120 ? fmtNum(w120.beta, 3) : fmtNum(b.recommended_beta, 3)}</strong><div class="muted" style="font-size:10px;">95%CI: ${w120 ? `[${w120.ci_95[0]}, ${w120.ci_95[1]}]` : "--"}</div></td>
        <td class="num">${w252 ? fmtNum(w252.beta, 3) : "--"}</td>
        <td class="num accent"><strong>${toUb?.beta != null ? fmtNum(toUb.beta, 3) : "--"}</strong></td>
        <td class="num">${w120 ? fmtNum(w120.correlation, 3) : "--"} / <strong>${w120 ? fmtNum(w120.r_squared, 3) : "--"}</strong></td>
        <td class="num pos">${b.oos_hedge_test?.oos_var_reduction_pct != null ? fmtNum(b.oos_hedge_test.oos_var_reduction_pct, 1) + "%" : "--"}</td>
        <td><span class="badge ${b.beta_drift === "稳定" ? "badge-green" : "badge-amber"}">${b.beta_drift}</span></td>
      </tr>`;
  }).join("");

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
          <td class="num accent"><strong>${fmtNum(c.future_beta_to_unified, 3)}</strong></td>
          <td class="num"><strong>${fmtNum(c.theoretical_short_lots, 2)}</strong><div class="muted" style="font-size:10px;">已有空单 ${c.existing_short_lots} 手</div></td>
          <td style="font-size:11.5px;">
            <div>不交易(0手): 残余β <strong class="mono">${c.lot_options.no_hedge.residual_nav_beta}</strong></div>
            <div>向下(${fl.total_short_lots}手): 残余β <strong class="mono">${fl.residual_nav_beta}</strong> | ${fl.feasible ? "可配平" : "超限"}</div>
            <div>向上(${cl.total_short_lots}手): 残余β <strong class="mono">${cl.residual_nav_beta}</strong> | ${cl.feasible ? "可配平" : "过度对冲/缺保"}</div>
          </td>
          <td class="num">¥${fmtNum(rec.total_estimated_cost, 0)}</td>
          <td><span class="badge ${statusBadgeClass(rec.trade_status)}">${rec.trade_status}</span><div class="muted" style="font-size:10.5px;margin-top:2px;">${rec.action_text}</div></td>
        </tr>`;
    }).join("");

    hedgeSectionHtml = `
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div>
            <div class="panel-title">A股中金所股指期货对冲引擎（统一基准：${d.unified_benchmark} · IF/IH/IC/IM 整数手取整后重算Beta） ${tip("basis")}</div>
            <div class="panel-sub">理论手数 = (当前名义Beta敞口 − 目标Beta×NAV) ÷ (单手名义价值 × 合约相对统一基准Beta)</div>
          </div>
        </div>
        ${!hNeutral.feasible ? `
          <div class="alert-box alert-err">
            <strong>${hNeutral.infeasible_message}</strong>
            <ul style="margin:6px 0 0 16px;">${(hNeutral.alternatives || []).map((a) => `<li>${a}</li>`).join("")}</ul>
          </div>` : ""}
        <div class="table-wrap"><table class="data-table">
          <thead><tr>
            <th>实际可交易合约</th><th class="num">报价 / 基差</th><th class="num">单手名义 / 保证金</th>
            <th class="num">对${d.unified_benchmark} Beta</th><th class="num">理论手数</th>
            <th>不交易 / 向下 / 向上取整对比</th><th class="num">预估成本</th><th>三层可行性状态</th>
          </tr></thead>
          <tbody>${compRows}</tbody>
        </table></div>
      </div>`;
  } else {
    const usRows = (hNeutral.comparisons || []).map((c) => `
      <tr>
        <td><strong>${c.instrument}</strong> <span class="badge ${c.hedge_type === "SECTOR_ETF" ? "badge-blue" : c.hedge_type === "STOCK_PAIR" ? "badge-amber" : "badge-gray"}">${c.hedge_type_cn}</span></td>
        <td class="num">$${fmtNum(c.instrument_price, 2)}</td>
        <td class="num accent"><strong>${fmtNum(c.instrument_beta_to_unified, 3)}</strong></td>
        <td class="num">${fmtNum(c.theoretical_short_shares, 1)} / <strong>${c.recommended_short_shares.toLocaleString()}</strong></td>
        <td class="num">$${fmtNum(c.short_notional, 0)}<div class="muted" style="font-size:10px;">保证金 $${fmtNum(c.margin_estimate_reg_t, 0)}</div></td>
        <td class="num"><strong>${fmtNum(c.residual_nav_beta, 4)}</strong></td>
        <td class="num pos">${c.oos_vol_reduction_pct != null ? fmtNum(c.oos_vol_reduction_pct, 1) + "%" : "--"}</td>
        <td style="font-size:11px;">
          <div>${c.borrow_fee_display}</div>
          <div class="muted">股息补偿 ~$${fmtNum(c.estimated_short_dividend_cost, 1)} | 敏感性(0.5/1.5/5%): $${c.borrow_sensitivity["0.5%_etb"]}/$${c.borrow_sensitivity["1.5%_mid"]}/$${c.borrow_sensitivity["5.0%_htb"]}</div>
        </td>
        <td><span class="badge ${statusBadgeClass(c.trade_status)}">${c.trade_status}</span><div class="muted" style="font-size:10px;margin-top:2px;">借券: ${c.borrow_status}</div></td>
      </tr>`).join("");

    const pairRows = (hNeutral.pair_analyses || []).map((p) => `
      <tr>
        <td><strong>Long ${p.long_symbol} / Short ${p.short_symbol}</strong></td>
        <td class="num">${fmtNum(p.correlation, 3)}</td>
        <td class="num"><strong>${fmtNum(p.cointegration_pvalue, 4)}</strong> ${p.cointegration_significant ? '<span class="badge badge-green">显著</span>' : '<span class="badge badge-red">不显著</span>'}</td>
        <td class="num">${fmtNum(p.spread_z_score, 2)}</td>
        <td class="num">${p.half_life_days ? p.half_life_days + " 天" : "无收敛"}</td>
        <td>${p.structural_stable ? '<span class="badge badge-green">稳定</span>' : '<span class="badge badge-amber">漂移</span>'}</td>
        <td style="font-size:11.5px;">${p.mean_reversion_evidence}</td>
      </tr>`).join("");

    hedgeSectionHtml = `
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div class="panel-title">美股统一基准 (${d.unified_benchmark}) 对冲比较：宽基ETF / 行业ETF / 同行业配对</div>
          <div class="row-gap">
            <label class="panel-sub">自定义借券年化费率敏感性(%):</label>
            <input id="bh-custom-borrow" type="number" step="0.1" class="ctx-input mono" style="width:72px;" value="${state.customBorrowRatePct ?? ""}" placeholder="未知" />
            <button class="btn btn-primary btn-xs" id="btn-bh-apply-borrow">重算费用</button>
          </div>
        </div>
        <div class="alert-box alert-warn" style="font-size:11.5px;">${hNeutral.borrow_disclaimer}</div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr>
            <th>对冲工具</th><th class="num">最新价</th><th class="num">对${d.unified_benchmark} Beta</th>
            <th class="num">理论/取整股数</th><th class="num">空头名义 / 保证金</th><th class="num">取整后残余Beta</th>
            <th class="num">样本外降波</th><th>借券费率来源与敏感性</th><th>实际交易状态</th>
          </tr></thead>
          <tbody>${usRows}</tbody>
        </table></div>
        <div class="panel-title" style="margin-top:8px;">同行业配对 Engle-Granger 协整检验 ${tip("coint")}</div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>配对</th><th class="num">相关性</th><th class="num">协整p值</th><th class="num">Z-Score</th><th class="num">半衰期</th><th>稳定性</th><th>统计证据</th></tr></thead>
          <tbody>${pairRows}</tbody>
        </table></div>
        ${hNeutral.pair_analyses?.length ? `<div id="us-pair-zchart" class="chart-box-sm"></div>` : ""}
      </div>`;
  }

  container.innerHTML = `
    <div class="stack">
      <!-- Unified Benchmark Control Bar -->
      <div class="panel row-between">
        <div>
          <div class="panel-title">统一市场基准控制（P0-01：严禁跨基准混算Beta）</div>
          <div class="panel-sub">${bm.methodology_note}</div>
        </div>
        <div class="row-gap">
          <label class="panel-sub">切换统一基准：</label>
          <select id="bh-ub-select" class="form-select">${bmSwitcherOpts}</select>
          <select id="bh-win-select" class="form-select">
            <option value="60" ${d.beta_window === 60 ? "selected" : ""}>60日</option>
            <option value="120" ${d.beta_window === 120 ? "selected" : ""}>120日</option>
            <option value="252" ${d.beta_window === 252 ? "selected" : ""}>252日</option>
          </select>
        </div>
      </div>

      <!-- Portfolio Incremental Beta Impact -->
      <div class="panel">
        <div class="panel-header">
          <div class="panel-title">买入前后组合 Beta 变化（统一基准：${d.unified_benchmark} ｜ 统一 NAV 分母） ${tip("nav_beta")}</div>
          <button class="btn btn-outline btn-xs" id="btn-bh-add-existing">代入已有持仓/已有空头</button>
        </div>
        <div class="grid-4">
          <div class="kpi-card"><div class="kpi-label">买入前 NAV Beta</div><div class="kpi-val mono">${fmtNum(pbi.before.portfolio_nav_beta, 4)}</div><div class="kpi-sub">名义敞口 ${fmtMoney(pbi.before.nominal_beta_exposure, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">买入后(对冲前) NAV Beta</div><div class="kpi-val mono warn">${fmtNum(pbi.after.portfolio_nav_beta, 4)}</div><div class="kpi-sub">名义敞口 ${fmtMoney(pbi.after.nominal_beta_exposure, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">本次新增 Beta 增量</div><div class="kpi-val mono accent">${pbi.delta_nav_beta >= 0 ? "+" : ""}${fmtNum(pbi.delta_nav_beta, 4)}</div><div class="kpi-sub">新增名义敞口 ${fmtMoney(pbi.delta_nominal_beta_exposure, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">可用对冲保证金</div><div class="kpi-val mono">${fmtMoney(state.availableMargin, cur)}</div><div class="kpi-sub">NAV ${fmtMoney(pbi.nav, cur)}</div></div>
        </div>
        <div id="existing-pos-editor" class="hidden" style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border);">
          <div class="form-grid">
            <div class="field"><label>已有股票持仓总市值</label><input id="ex-mv" type="number" class="form-input mono" value="1000000" /></div>
            <div class="field"><label>已有持仓对${d.unified_benchmark}平均Beta</label><input id="ex-beta" type="number" step="0.05" class="form-input mono" value="1.05" /></div>
            <div class="field"><label>已有空头代码(如IF2703/SPY)</label><input id="ex-fut-sym" class="form-input mono" value="${d.market === "CN" ? "IF2703" : "SPY"}" /></div>
            <div class="field"><label>已有空头数量(手/股)</label><input id="ex-fut-qty" type="number" class="form-input mono" value="${d.market === "CN" ? 1 : 50}" /></div>
            <div class="field" style="justify-content:flex-end;"><button class="btn btn-primary btn-sm" id="btn-apply-existing">重算增量对冲数量</button></div>
          </div>
        </div>
      </div>

      <!-- Core OLS Beta Matrix + Rolling Chart -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div class="panel-title">多基准 OLS Beta 矩阵（含各基准自身相对统一基准 ${d.unified_benchmark} 的 Beta）</div>
        </div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr>
            <th>基准指数 / ETF</th><th>对应工具</th><th class="num">60日β</th><th class="num">120日β (95%CI)</th>
            <th class="num">252日β</th><th class="num">工具对${d.unified_benchmark} β</th>
            <th class="num">相关 / R²</th><th class="num">样本外方差降幅</th><th>Beta趋势</th>
          </tr></thead>
          <tbody>${bmRows}</tbody>
        </table></div>
        <div id="rolling-beta-chart" class="chart-box-sm"></div>
      </div>

      ${hedgeSectionHtml}

      <div class="row-gap">
        <button class="btn btn-primary" id="bh-goto-stress">进入三类压力测试逐项核对 →</button>
        <button class="btn btn-outline" id="bh-goto-plan">返回三套交易方案对比</button>
      </div>
    </div>`;

  if (bm.rolling_beta_60d?.length) {
    renderEChart("rolling-beta-chart", {
      title: { text: `${d.symbol} vs ${d.unified_benchmark} 60日滚动Beta走势`, textStyle: { color: "#94a3b8", fontSize: 12 } },
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 20, top: 36, bottom: 26 },
      xAxis: { type: "category", data: bm.rolling_beta_60d.map((x) => x.date) },
      yAxis: { type: "value", splitLine: { lineStyle: { color: "#1e2d47" } } },
      series: [{ type: "line", data: bm.rolling_beta_60d.map((x) => x.beta_60d), smooth: true, lineStyle: { color: "#38bdf8", width: 2 }, showSymbol: false }],
    });
  }

  if (d.market === "US" && hNeutral.pair_analyses?.length) {
    const p0 = hNeutral.pair_analyses[0];
    renderEChart("us-pair-zchart", {
      title: { text: `配对价差 Z-Score (${p0.long_symbol} / ${p0.short_symbol})`, textStyle: { color: "#94a3b8", fontSize: 12 } },
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 20, top: 36, bottom: 26 },
      xAxis: { type: "category", data: p0.z_score_series.map((x) => x.date) },
      yAxis: { type: "value", splitLine: { lineStyle: { color: "#1e2d47" } } },
      series: [{ type: "line", data: p0.z_score_series.map((x) => x.z_score), lineStyle: { color: "#f59e0b", width: 2 }, showSymbol: false, markLine: { data: [{ yAxis: 2 }, { yAxis: 0 }, { yAxis: -2 }], lineStyle: { color: "#64748b", type: "dashed" } } }],
    });
  }

  function reloadWithBenchmark() {
    state.unifiedBenchmark = document.getElementById("bh-ub-select").value;
    state.betaWindow = Number(document.getElementById("bh-win-select").value || 120);
    state.analysisCache = null;
    persistState();
    renderBetaHedgeView(container, navigate);
  }
  document.getElementById("bh-ub-select").onchange = reloadWithBenchmark;
  document.getElementById("bh-win-select").onchange = reloadWithBenchmark;

  const borrowBtn = document.getElementById("btn-bh-apply-borrow");
  if (borrowBtn) {
    borrowBtn.onclick = () => {
      const v = document.getElementById("bh-custom-borrow").value.trim();
      state.customBorrowRatePct = v === "" ? null : Number(v);
      state.analysisCache = null;
      persistState();
      renderBetaHedgeView(container, navigate);
    };
  }

  document.getElementById("btn-bh-add-existing").onclick = () => document.getElementById("existing-pos-editor").classList.toggle("hidden");
  document.getElementById("btn-apply-existing").onclick = () => {
    const mv = Number(document.getElementById("ex-mv").value || 0);
    const b = Number(document.getElementById("ex-beta").value || 1.0);
    const fsym = document.getElementById("ex-fut-sym").value.trim().toUpperCase();
    const fqty = Number(document.getElementById("ex-fut-qty").value || 0);
    state.existingPositions = mv > 0 ? [{ symbol: "EXISTING_BASKET", market_value: mv, beta: b }] : [];
    if (d.market === "CN") {
      state.existingShortFutures = (fsym && fqty > 0) ? [{ symbol: fsym, quantity: fqty }] : [];
    } else {
      state.existingShortPositions = (fsym && fqty > 0) ? [{ symbol: fsym, quantity: fqty }] : [];
    }
    state.analysisCache = null;
    showToast("已代入已有仓位并重算统一基准增量对冲");
    renderBetaHedgeView(container, navigate);
  };
  document.getElementById("bh-goto-stress").onclick = () => navigate("risk_monitor");
  document.getElementById("bh-goto-plan").onclick = () => navigate("trade_plan");
}
