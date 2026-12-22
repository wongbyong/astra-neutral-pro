// 04 | 交易方案: Plan A/B/C Full Comparison, Feasibility Checks, Copy/Export, Save to Pending Queue, Multi-Stock CVXPY Optimizer

import { api } from "../api.js";
import { tip } from "../i18n.js";
import { colorClass, fmtMoney, fmtNum, showToast, state } from "../state.js";
import { ensureAnalysisLoaded } from "./stock_detail.js";

function planToMarkdown(d, p) {
  const cur = d.currency;
  return [
    `# ASTRA NEUTRAL PRO 交易候选方案 — ${d.quote.name} (${d.symbol})`,
    `- 方案类型：${p.title}（${p.feasible ? "可行" : "暂不可行: " + p.infeasible_reason}）`,
    `- 行情来源与时间：${d.provenance.source} | ${d.provenance.quote_time}`,
    `- 综合判断：${d.verdict.label} | 趋势：${d.trend.classification} | 因子评分：${d.factors.composite_score}/100`,
    `## 股票腿`,
    `- 候选数量：${p.stock_leg.candidate_shares} 股 | 参考价：${p.stock_leg.reference_price} | 候选金额：${fmtMoney(p.stock_leg.candidate_amount, cur, 0)} (${p.stock_leg.weight_pct}%)`,
    `- 参考观察区间：${p.stock_leg.entry_zone[0]} ~ ${p.stock_leg.entry_zone[1]} | 技术失效参考位：${p.stock_leg.invalidation_price}`,
    `## 对冲腿`,
    `- 工具：${p.hedge_leg.instrument_code} (${p.hedge_leg.instrument_name})`,
    `- 操作：${p.hedge_leg.action_summary} | 名义价值：${fmtMoney(p.hedge_leg.hedge_notional, cur, 0)} | 预估保证金：${fmtMoney(p.hedge_leg.margin_required, cur, 0)}`,
    `## 风险变化`,
    `- 对冲前 NAV Beta：${p.risk_metrics.pre_hedge_nav_beta} → 对冲后 NAV Beta：${p.risk_metrics.post_hedge_nav_beta}`,
    `- 预估残余波动率：${p.risk_metrics.residual_vol_pct}% | 预估总成本：${fmtMoney(p.risk_metrics.total_estimated_cost, cur, 0)}`,
    `- 大盘下跌10%情景损益：${fmtMoney(p.risk_metrics.stress_crash_10pct_pnl, cur, 0)}`,
    `## 核心逻辑`,
    `- ${d.rationale_cn.why_watch}`,
    `- ${d.rationale_cn.why_this_hedge}`,
    `> 免责声明：本方案仅作量化测算辅助，不自动下单，请结合自身风险承受能力在个人券商/期货账户手工核对执行。`,
  ].join("\n");
}

export async function renderTradePlanView(container, navigate) {
  container.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在生成 ${state.symbol} 完整三套备选交易方案（方案A/B/C）与可行性检查...</div>`;

  let d;
  try {
    d = await ensureAnalysisLoaded(false);
  } catch (err) {
    container.innerHTML = `<div class="panel"><div class="alert-box alert-err">${err.message}</div></div>`;
    return;
  }

  const cur = d.currency;

  const planCards = d.plans.map((p, idx) => `
    <div class="plan-card ${idx === 2 && p.feasible ? "recommended" : ""} ${!p.feasible ? "infeasible" : ""}">
      <div class="row-between">
        <div>
          <div style="font-weight:700;font-size:14px;">${p.title}</div>
          <div class="panel-sub">${p.subtitle}</div>
        </div>
        <span class="badge ${p.feasible ? "badge-green" : "badge-red"}">${p.feasible ? "满足条件" : "暂不建议/不可行"}</span>
      </div>

      ${!p.feasible ? `<div class="alert-box alert-err" style="font-size:11.5px;">${p.infeasible_reason || "当前约束不满足"}</div>` : ""}

      <div>
        <div class="plan-kv"><span>股票腿 (${p.stock_leg.symbol})</span><strong class="mono">${p.stock_leg.candidate_shares.toLocaleString()} 股 · ${fmtMoney(p.stock_leg.candidate_amount, cur, 0)}</strong></div>
        <div class="plan-kv"><span>对冲工具与方向</span><strong class="mono accent">${p.hedge_leg.instrument_code}</strong></div>
        <div class="plan-kv"><span>理论 / 实际整数手(股)</span><span class="mono">${p.hedge_leg.theoretical_qty} / <strong>${p.hedge_leg.actual_integer_qty}</strong></span></div>
        <div class="plan-kv"><span>对冲操作指令</span><span>${p.hedge_leg.action_summary}</span></div>
        <div class="plan-kv"><span>对冲名义价值 / 保证金</span><span class="mono">${fmtMoney(p.hedge_leg.hedge_notional, cur, 0)} / ${fmtMoney(p.hedge_leg.margin_required, cur, 0)}</span></div>
        <div class="plan-kv"><span>对冲前 → 对冲后 Beta ${tip("nav_beta")}</span><strong class="mono">${fmtNum(p.risk_metrics.pre_hedge_nav_beta, 3)} → ${fmtNum(p.risk_metrics.post_hedge_nav_beta, 3)}</strong></div>
        <div class="plan-kv"><span>预计残余波动率 / 杠杆</span><span class="mono">${fmtNum(p.risk_metrics.residual_vol_pct, 1)}% / ${fmtNum(p.risk_metrics.gross_leverage, 2)}x</span></div>
        <div class="plan-kv"><span>总资金需求 / 预估成本</span><span class="mono">${fmtMoney(p.capital_required, cur, 0)} / ${fmtMoney(p.risk_metrics.total_estimated_cost, cur, 0)}</span></div>
        <div class="plan-kv"><span>大盘 -10% 压力损益</span><strong class="mono ${colorClass(p.risk_metrics.stress_crash_10pct_pnl)}">${fmtMoney(p.risk_metrics.stress_crash_10pct_pnl, cur, 0)} (${p.risk_metrics.stress_crash_10pct_pct}%)</strong></div>
        <div class="plan-kv"><span>大盘 +10% 追保警示</span><span>${p.risk_metrics.stress_rally_10pct_margin_call ? '<span class="badge badge-red">有追保风险</span>' : '<span class="badge badge-green">缓冲充足</span>'}</span></div>
      </div>

      <div class="row-gap" style="margin-top:auto;">
        <button class="btn btn-primary btn-xs btn-save-plan" data-idx="${idx}">保存至待执行清单</button>
        <button class="btn btn-outline btn-xs btn-copy-plan" data-idx="${idx}">复制 Markdown</button>
        <button class="btn btn-outline btn-xs btn-export-json" data-idx="${idx}">导出 JSON</button>
      </div>
    </div>
  `).join("");

  const checkRows = d.feasibility_checks.map((c) => `
    <tr>
      <td><strong>${c.item}</strong></td>
      <td>${c.passed ? '<span class="badge badge-green">通过</span>' : '<span class="badge badge-red">警告/未通过</span>'}</td>
      <td>${c.detail}</td>
    </tr>
  `).join("");

  const defaultSyms = state.scannerSelectedSymbols.length >= 2
    ? state.scannerSelectedSymbols.join(",")
    : (d.market === "CN" ? "600519,300750,601318,000333" : "NVDA,MSFT,LLY,JPM");

  container.innerHTML = `
    <div class="stack">
      <div class="panel">
        <div class="row-between">
          <div>
            <div class="panel-title">完整交易候选方案对比 — ${d.quote.name} (${d.symbol})</div>
            <div class="panel-sub">同一行情时间 (${d.provenance.quote_time})、同一选股口径下的三套方案对比 · 不自动下单 · 不可行时不强迫对冲</div>
          </div>
          <div class="row-gap">
            <button class="btn btn-outline btn-sm" id="tp-goto-hedge">展开 Beta 对冲明细 →</button>
            <button class="btn btn-outline btn-sm" id="tp-goto-stress">进入极端压力测试 →</button>
          </div>
        </div>
        ${d.verdict.no_action_recommended ? `<div class="alert-box alert-warn" style="margin-top:10px;">⚠️ 综合风控提示：当前标的或资金条件下建议「暂不操作 / 观望」，请先核查下方可行性检查清单。</div>` : ""}
      </div>

      <!-- Plan A / B / C Cards -->
      <div class="grid-3">${planCards}</div>

      <!-- Rationale & Feasibility -->
      <div class="grid-2">
        <div class="panel stack" style="gap:8px;">
          <div class="panel-header" style="margin-bottom:0;"><div class="panel-title">投资逻辑与失效条件（普通投资者可读版）</div></div>
          <div><strong>1. 为什么关注这只股票？</strong><div class="muted">${d.rationale_cn.why_watch}</div></div>
          <div><strong>2. 为什么可能跑赢市场？</strong><div class="muted">${d.rationale_cn.why_outperform}</div></div>
          <div><strong>3. 为什么选择该对冲工具？</strong><div class="muted">${d.rationale_cn.why_this_hedge}</div></div>
          <div><strong>4. 什么情况下判断失效？</strong>
            <ul style="margin:4px 0 0 16px;color:var(--text-secondary);font-size:12px;">
              ${d.rationale_cn.invalidation_conditions.map((x) => `<li>${x}</li>`).join("")}
            </ul>
          </div>
        </div>

        <div class="panel">
          <div class="panel-header"><div class="panel-title">执行前六维可行性检查</div></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>检查项</th><th>状态</th><th>实盘依据</th></tr></thead>
              <tbody>${checkRows}</tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- Section 18: Multi-Stock Portfolio Construction & CVXPY Optimizer -->
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div>
            <div class="panel-title">多股票组合构建与 CVXPY 凸优化配平（Section 11 &amp; 18）</div>
            <div class="panel-sub">将多只看好的股票合并优化权重、约束单股与行业上限、自动留足保证金并匹配整体对冲手数；约束冲突时明确诊断绝不伪造权重。</div>
          </div>
        </div>
        <div class="form-grid">
          <div class="field" style="grid-column:span 2;">
            <label>组合股票代码列表（逗号分隔）</label>
            <input id="opt-symbols" class="form-input mono" value="${defaultSyms}" />
          </div>
          <div class="field">
            <label>优化方法</label>
            <select id="opt-method" class="form-select">
              <option value="mean_var">风险收益联合优化 (CVXPY)</option>
              <option value="min_var">最小方差优化 (CVXPY)</option>
              <option value="risk_budget">风险预算 / 风险平价</option>
              <option value="inv_vol">波动率倒数加权</option>
              <option value="factor">因子评分加权</option>
              <option value="equal">等权重</option>
            </select>
          </div>
          <div class="field">
            <label>单股上限(%)</label>
            <input id="opt-max-single" type="number" class="form-input mono" value="35" />
          </div>
          <div class="field">
            <label>行业上限(%)</label>
            <input id="opt-max-sector" type="number" class="form-input mono" value="55" />
          </div>
          <div class="field">
            <label>期货保证金预留(%)</label>
            <input id="opt-margin-res" type="number" class="form-input mono" value="20" />
          </div>
          <div class="field" style="justify-content:flex-end;">
            <button class="btn btn-emerald" id="btn-run-cvxpy">运行 CVXPY 组合优化</button>
          </div>
        </div>
        <div id="opt-result-box"></div>
      </div>
    </div>
  `;

  document.getElementById("tp-goto-hedge").onclick = () => navigate("beta_hedge");
  document.getElementById("tp-goto-stress").onclick = () => navigate("risk_monitor");

  container.querySelectorAll(".btn-copy-plan").forEach((btn) => {
    btn.onclick = async () => {
      const p = d.plans[Number(btn.dataset.idx)];
      try {
        await navigator.clipboard.writeText(planToMarkdown(d, p));
        showToast("已复制完整交易方案（Markdown）到剪贴板");
      } catch {
        showToast("复制失败，请使用导出 JSON");
      }
    };
  });

  container.querySelectorAll(".btn-export-json").forEach((btn) => {
    btn.onclick = () => {
      const p = d.plans[Number(btn.dataset.idx)];
      const blob = new Blob([JSON.stringify({ symbol: d.symbol, provenance: d.provenance, plan: p }, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `ASTRA_${d.symbol}_${p.plan_id}.json`;
      a.click();
      showToast("已导出交易方案 JSON");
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
        showToast("已保存至私人「待执行清单」，不会自动记为已成交");
      } catch (err) {
        showToast(`保存失败：${err.message}`);
      }
    };
  });

  document.getElementById("btn-run-cvxpy").onclick = async () => {
    const out = document.getElementById("opt-result-box");
    const syms = document.getElementById("opt-symbols").value.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
    if (syms.length < 2) return showToast("请至少输入 2 只股票代码");
    out.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在调用 CVXPY 求解带约束多股票权重与整体对冲配平...</div>`;
    try {
      const res = await api.optimizePortfolio({
        market: d.market,
        symbols: syms,
        total_capital: state.totalCapital,
        method: document.getElementById("opt-method").value,
        max_single_weight: Number(document.getElementById("opt-max-single").value) / 100,
        max_sector_weight: Number(document.getElementById("opt-max-sector").value) / 100,
        futures_margin_reserve_ratio: Number(document.getElementById("opt-margin-res").value) / 100,
        available_margin: state.availableMargin,
      });
      if (!res.feasible) {
        out.innerHTML = `
          <div class="alert-box alert-err">
            <strong>约束不可行诊断（${res.status}）</strong>：${res.message}
            <ul style="margin:6px 0 0 16px;">${(res.conflicts || []).map((c) => `<li>${c}</li>`).join("")}</ul>
          </div>`;
        return;
      }
      const rows = res.allocations.map((a) => `
        <tr>
          <td><strong>${a.name}</strong> <span class="mono muted">${a.symbol}</span></td>
          <td>${a.sector}</td>
          <td class="num">${fmtNum(a.price, 2)}</td>
          <td class="num">${fmtNum(a.factor_score, 1)}</td>
          <td class="num">${fmtNum(a.beta, 2)}</td>
          <td class="num">${fmtNum(a.target_weight_pct, 1)}%</td>
          <td class="num"><strong>${fmtNum(a.actual_weight_pct, 1)}%</strong></td>
          <td class="num">${a.shares.toLocaleString()}</td>
          <td class="num">${fmtMoney(a.amount, cur, 0)}</td>
        </tr>`).join("");
      const hedgeRecs = (res.portfolio_hedge_recommendations || []).map((h) => `
        <span class="badge ${h.feasible ? "badge-green" : "badge-amber"}">
          ${h.contract_code || h.instrument}: ${h.integer_lots != null ? h.integer_lots + "手" : h.short_shares + "股"} (残余Beta ${h.residual_nav_beta})
        </span>`).join(" ");
      out.innerHTML = `
        <div class="grid-4" style="margin-bottom:10px;">
          <div class="kpi-card"><div class="kpi-label">组合股票投入</div><div class="kpi-val mono">${fmtMoney(res.total_equity_invested, cur, 0)}</div></div>
          <div class="kpi-card"><div class="kpi-label">现金/保证金预留</div><div class="kpi-val mono">${fmtMoney(res.cash_and_margin_reserve, cur, 0)}</div></div>
          <div class="kpi-card"><div class="kpi-label">组合预期年化波动</div><div class="kpi-val mono">${res.portfolio_expected_vol_pct}%</div></div>
          <div class="kpi-card"><div class="kpi-label">组合 NAV Beta</div><div class="kpi-val mono accent">${res.portfolio_nav_beta}</div></div>
        </div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>标的</th><th>行业</th><th class="num">参考价</th><th class="num">因子分</th><th class="num">Beta</th><th class="num">目标权重</th><th class="num">取整实际权重</th><th class="num">候选股数</th><th class="num">候选金额</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>
        <div style="margin-top:8px;"><strong>组合级对冲参考：</strong> ${hedgeRecs || "--"}</div>
      `;
    } catch (err) {
      out.innerHTML = `<div class="alert-box alert-err">${err.message}</div>`;
    }
  };
}
