// 04 | 交易方案 (P0-01 Unified Benchmark + P0-04 3-Layer Feasibility & Final Trade Checklist + CVXPY Optimizer)

import { api } from "../api.js";
import { tip } from "../i18n.js";
import { colorClass, fmtMoney, fmtNum, showToast, state, statusBadgeClass } from "../state.js";
import { ensureAnalysisLoaded } from "./stock_detail.js";

function planToMarkdown(d, p) {
  const cur = d.currency;
  const cl = p.final_trade_checklist;
  return [
    `# ASTRA NEUTRAL PRO 最终候选交易清单 — ${d.quote.name} (${d.symbol})`,
    `- 方案：${p.title}｜交易状态：**${p.trade_status}**`,
    `- 统一基准：${p.unified_benchmark}（${p.beta_window}日窗口，${p.data_date_range}）`,
    `- 行情来源与时间：${d.provenance.source} | ${d.provenance.quote_time}`,
    `## 1. 股票多头`,
    `- ${cl.stock_long.symbol} (${cl.stock_long.name})：${cl.stock_long.shares} 股 @ ${cl.stock_long.reference_price}，名义金额 ${fmtMoney(cl.stock_long.notional_amount, cur)}`,
    `## 2. 对冲空头`,
    `- ${cl.hedge_short.instrument_code} (${cl.hedge_short.instrument_name})：${cl.hedge_short.qty}${cl.hedge_short.unit} @ ${cl.hedge_short.reference_price}，名义金额 ${fmtMoney(cl.hedge_short.notional_amount, cur)}`,
    `## 3. 资金与成本 (${cur})`,
    `- 股票资金需求：${fmtMoney(cl.capital_summary.stock_capital_required, cur)}｜保证金估算：${fmtMoney(cl.capital_summary.margin_estimate, cur)}｜现金储备：${fmtMoney(cl.capital_summary.cash_reserve_remaining, cur)}`,
    `- 已知费用估算：${fmtMoney(cl.capital_summary.estimated_known_cost, cur, 2)}${cl.capital_summary.cost_incomplete_due_to_unknown_borrow ? "（不含未知美股借券年化费）" : ""}`,
    `## 4. 风险情况（统一基准 ${p.unified_benchmark}）`,
    `- 对冲前 NAV Beta：${cl.risk_summary.pre_hedge_nav_beta} → 对冲后 NAV Beta：${cl.risk_summary.post_hedge_nav_beta}（剩余名义敞口 ${fmtMoney(cl.risk_summary.residual_nominal_beta, cur)}）`,
    `- 纯市场 +10% / -10% 理论损益：${fmtMoney(cl.risk_summary.pure_market_up_10pct_pnl, cur)} / ${fmtMoney(cl.risk_summary.pure_market_down_10pct_pnl, cur)}`,
    `- 个股独立下跌 -15% 损益：${fmtMoney(cl.risk_summary.stock_idio_down_15pct_pnl, cur)}`,
    `## 5. 执行前必须人工核实`,
    ...(cl.execution_verification.items_user_must_verify.map((x) => `- [ ] ${x}`)),
    `> 仅作候选计划导出，不连接真实下单功能。`,
  ].join("\n");
}

export async function renderTradePlanView(container, navigate) {
  container.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在生成 ${state.symbol} 统一基准三套备选交易方案与最终交易清单...</div>`;

  let d;
  try {
    d = await ensureAnalysisLoaded(false);
  } catch (err) {
    container.innerHTML = `<div class="panel"><div class="alert-box alert-err">${err.message}</div></div>`;
    return;
  }

  const cur = d.currency;

  const planCards = d.plans.map((p, idx) => `
    <div class="plan-card ${p.matches_user_goal_label ? "recommended" : ""} ${!p.feasible ? "infeasible" : ""}">
      <div class="row-between">
        <div>
          <div style="font-weight:700;font-size:14px;">${p.title}</div>
          <div class="panel-sub">${p.subtitle}</div>
        </div>
        <span class="badge ${statusBadgeClass(p.trade_status)}">${p.trade_status}</span>
      </div>
      ${p.matches_user_goal_label ? `<div class="badge badge-blue" style="align-self:flex-start;">★ ${p.matches_user_goal_label}</div>` : ""}
      ${!p.feasible && p.infeasible_reason ? `<div class="alert-box alert-err" style="font-size:11.5px;">${p.infeasible_reason}</div>` : ""}

      <div>
        <div class="plan-kv"><span>统一基准 / 窗口</span><span class="mono">${p.unified_benchmark} (${p.beta_window}日)</span></div>
        <div class="plan-kv"><span>股票多头 (${p.stock_leg.symbol})</span><strong class="mono">${p.stock_leg.candidate_shares.toLocaleString()} 股 · ${fmtMoney(p.stock_leg.candidate_amount, cur)}</strong></div>
        <div class="plan-kv"><span>对冲空头工具 (β=${p.hedge_leg.hedge_beta_to_unified})</span><strong class="mono accent">${p.hedge_leg.instrument_code}</strong></div>
        <div class="plan-kv"><span>理论 / 实际取整数量</span><span class="mono">${p.hedge_leg.theoretical_qty} / <strong>${p.hedge_leg.actual_integer_qty}</strong></span></div>
        <div class="plan-kv"><span>对冲名义金额 / 保证金</span><span class="mono">${fmtMoney(p.hedge_leg.hedge_notional, cur)} / ${fmtMoney(p.hedge_leg.margin_required, cur)}</span></div>
        <div class="plan-kv"><span>对冲前 → 对冲后 Beta ${tip("nav_beta")}</span><strong class="mono">${fmtNum(p.risk_metrics.pre_hedge_nav_beta, 4)} → ${fmtNum(p.risk_metrics.post_hedge_nav_beta, 4)}</strong></div>
        <div class="plan-kv"><span>剩余名义 Beta 敞口</span><span class="mono">${fmtMoney(p.risk_metrics.residual_nominal_beta, cur)}</span></div>
        <div class="plan-kv"><span>纯市场 ${p.unified_benchmark} ±10% 损益</span><strong class="mono">${fmtMoney(p.risk_metrics.pure_market_up_10pct_pnl, cur)} / ${fmtMoney(p.risk_metrics.pure_market_down_10pct_pnl, cur)}</strong></div>
        <div class="plan-kv"><span>个股独立下跌 -15% 损益</span><span class="mono neg">${fmtMoney(p.risk_metrics.stock_idio_down_15pct_pnl, cur)}</span></div>
        <div class="plan-kv"><span>已知费用估算</span><span class="mono">${fmtMoney(p.risk_metrics.total_estimated_cost, cur, 2)}${p.risk_metrics.cost_incomplete_due_to_unknown_borrow ? ' <span class="warn">(借券费未知)</span>' : ""}</span></div>
      </div>

      <div style="font-size:11px;border-top:1px solid var(--border);padding-top:6px;display:grid;gap:2px;">
        <div>① 数学可行：${p.feasibility_layers.math.passed ? '<span class="pos">满足</span>' : '<span class="neg">不满足</span>'} — ${p.feasibility_layers.math.detail}</div>
        <div>② 资金可行：${p.feasibility_layers.capital.passed ? '<span class="pos">满足</span>' : '<span class="neg">不足</span>'} — ${p.feasibility_layers.capital.detail}</div>
        <div>③ 实际执行：${p.feasibility_layers.execution.confirmed ? '<span class="pos">已确认</span>' : '<span class="warn">待确认</span>'} — ${p.feasibility_layers.execution.detail}</div>
      </div>

      <div class="row-gap" style="margin-top:auto;">
        <button class="btn btn-primary btn-xs btn-save-plan" data-idx="${idx}">保存至待执行清单</button>
        <button class="btn btn-outline btn-xs btn-copy-plan" data-idx="${idx}">复制交易清单</button>
        <button class="btn btn-outline btn-xs btn-export-json" data-idx="${idx}">导出 JSON</button>
      </div>
    </div>
  `).join("");

  const checkRows = d.feasibility_checks.map((c) => `
    <tr>
      <td><strong>${c.item}</strong></td>
      <td><span class="badge ${statusBadgeClass(c.status)}">${c.status}</span></td>
      <td>${c.detail}</td>
    </tr>`).join("");

  const altRows = (d.hedge_analysis_neutral?.structured_alternatives || []).map((a) => `
    <tr>
      <td><strong>${a.title}</strong></td>
      <td class="num mono">${fmtNum(a.post_nav_beta, 4)}</td>
      <td>${a.note}</td>
    </tr>`).join("");

  const defaultSyms = state.scannerSelectedSymbols.length >= 2
    ? state.scannerSelectedSymbols.join(",")
    : (d.market === "CN" ? "600519,300750,601318,000333" : "NVDA,MSFT,LLY,JPM");

  container.innerHTML = `
    <div class="stack">
      <div class="panel">
        <div class="row-between">
          <div>
            <div class="panel-title">完整交易候选方案与三层可行性对比 — ${d.quote.name} (${d.symbol})</div>
            <div class="panel-sub">统一市场基准：${d.unified_benchmark}（${d.beta_window}日）｜行情时间：${d.provenance.quote_time}｜不连接真实下单</div>
          </div>
          <div class="row-gap">
            <button class="btn btn-outline btn-sm" id="tp-goto-detail">返回 5屏决策工作台</button>
            <button class="btn btn-outline btn-sm" id="tp-goto-hedge">展开 Beta 对冲明细 →</button>
            <button class="btn btn-outline btn-sm" id="tp-goto-stress">三类压力测试 →</button>
          </div>
        </div>
      </div>

      <div class="grid-3">${planCards}</div>

      ${altRows ? `
        <div class="panel">
          <div class="panel-header"><div class="panel-title">资金/整数手不足时的结构化备选方案（不强迫对冲）</div></div>
          <div class="table-wrap"><table class="data-table">
            <thead><tr><th>备选方案</th><th class="num">调整后实际NAV Beta</th><th>风险与操作说明</th></tr></thead>
            <tbody>${altRows}</tbody>
          </table></div>
        </div>` : ""}

      <div class="panel">
        <div class="panel-header"><div class="panel-title">执行前六维核验清单（借券未确认绝不显示通过）</div></div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>检查项</th><th>状态</th><th>实盘依据</th></tr></thead>
          <tbody>${checkRows}</tbody>
        </table></div>
      </div>

      <!-- Multi-Stock CVXPY Optimizer -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div class="panel-title">多股票组合构建与 CVXPY 凸优化配平</div>
        </div>
        <div class="form-grid">
          <div class="field" style="grid-column:span 2;"><label>组合股票代码列表（逗号分隔）</label><input id="opt-symbols" class="form-input mono" value="${defaultSyms}" /></div>
          <div class="field"><label>优化方法</label>
            <select id="opt-method" class="form-select">
              <option value="mean_var">风险收益联合优化 (CVXPY)</option>
              <option value="min_var">最小方差优化 (CVXPY)</option>
              <option value="risk_budget">风险预算 / 风险平价</option>
              <option value="inv_vol">波动率倒数加权</option>
              <option value="factor">因子评分加权</option>
              <option value="equal">等权重</option>
            </select>
          </div>
          <div class="field"><label>单股上限(%)</label><input id="opt-max-single" type="number" class="form-input mono" value="35" /></div>
          <div class="field"><label>行业上限(%)</label><input id="opt-max-sector" type="number" class="form-input mono" value="55" /></div>
          <div class="field"><label>保证金预留(%)</label><input id="opt-margin-res" type="number" class="form-input mono" value="20" /></div>
          <div class="field" style="justify-content:flex-end;"><button class="btn btn-emerald" id="btn-run-cvxpy">运行 CVXPY 优化</button></div>
        </div>
        <div id="opt-result-box"></div>
      </div>
    </div>
  `;

  document.getElementById("tp-goto-detail").onclick = () => navigate("stock_detail");
  document.getElementById("tp-goto-hedge").onclick = () => navigate("beta_hedge");
  document.getElementById("tp-goto-stress").onclick = () => navigate("risk_monitor");

  container.querySelectorAll(".btn-copy-plan").forEach((btn) => {
    btn.onclick = async () => {
      const p = d.plans[Number(btn.dataset.idx)];
      try {
        await navigator.clipboard.writeText(planToMarkdown(d, p));
        showToast("已复制最终交易清单（Markdown）");
      } catch {
        showToast("复制失败，请使用导出 JSON");
      }
    };
  });

  container.querySelectorAll(".btn-export-json").forEach((btn) => {
    btn.onclick = () => {
      const p = d.plans[Number(btn.dataset.idx)];
      const blob = new Blob([JSON.stringify(p.final_trade_checklist, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `ASTRA_Checklist_${d.symbol}_${p.plan_id}.json`;
      a.click();
      showToast("已导出最终交易清单 JSON");
    };
  });

  container.querySelectorAll(".btn-save-plan").forEach((btn) => {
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

  document.getElementById("btn-run-cvxpy").onclick = async () => {
    const out = document.getElementById("opt-result-box");
    const syms = document.getElementById("opt-symbols").value.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
    if (syms.length < 2) return showToast("请至少输入 2 只股票代码");
    out.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在调用 CVXPY 求解...</div>`;
    try {
      const res = await api.optimizePortfolio({
        market: d.market, symbols: syms, total_capital: state.totalCapital,
        method: document.getElementById("opt-method").value,
        max_single_weight: Number(document.getElementById("opt-max-single").value) / 100,
        max_sector_weight: Number(document.getElementById("opt-max-sector").value) / 100,
        futures_margin_reserve_ratio: Number(document.getElementById("opt-margin-res").value) / 100,
        available_margin: state.availableMargin,
      });
      if (!res.feasible) {
        out.innerHTML = `<div class="alert-box alert-err"><strong>约束不可行诊断（${res.status}）</strong>：${res.message}<ul style="margin:6px 0 0 16px;">${(res.conflicts || []).map((c) => `<li>${c}</li>`).join("")}</ul></div>`;
        return;
      }
      const rows = res.allocations.map((a) => `
        <tr>
          <td><strong>${a.name}</strong> <span class="mono muted">${a.symbol}</span></td><td>${a.sector}</td>
          <td class="num">${fmtNum(a.price, 2)}</td><td class="num">${fmtNum(a.beta, 2)}</td>
          <td class="num"><strong>${fmtNum(a.actual_weight_pct, 1)}%</strong></td>
          <td class="num">${a.shares.toLocaleString()}</td><td class="num">${fmtMoney(a.amount, cur)}</td>
        </tr>`).join("");
      out.innerHTML = `
        <div class="grid-4" style="margin-bottom:10px;">
          <div class="kpi-card"><div class="kpi-label">组合股票投入</div><div class="kpi-val mono">${fmtMoney(res.total_equity_invested, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">现金/保证金预留</div><div class="kpi-val mono">${fmtMoney(res.cash_and_margin_reserve, cur)}</div></div>
          <div class="kpi-card"><div class="kpi-label">组合预期波动</div><div class="kpi-val mono">${res.portfolio_expected_vol_pct}%</div></div>
          <div class="kpi-card"><div class="kpi-label">组合 NAV Beta</div><div class="kpi-val mono accent">${res.portfolio_nav_beta}</div></div>
        </div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>标的</th><th>行业</th><th class="num">参考价</th><th class="num">Beta</th><th class="num">实际权重</th><th class="num">候选股数</th><th class="num">候选金额</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>`;
    } catch (err) {
      out.innerHTML = `<div class="alert-box alert-err">${err.message}</div>`;
    }
  };
}
