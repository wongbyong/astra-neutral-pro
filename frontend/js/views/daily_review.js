// 08 | 收盘复盘 (Section 23): Daily Close PnL Decomposition, Risk-Model Attribution & Plain-Chinese Review

import { api } from "../api.js";
import { disposeAllCharts, renderEChart } from "../charts.js";
import { colorClass, fmtMoney, state } from "../state.js";

export async function renderDailyReviewView(container, navigate) {
  disposeAllCharts();

  if (!state.authToken) {
    container.innerHTML = `
      <div class="panel">
        <div class="panel-header"><div class="panel-title">收盘盈亏归因与每日持仓复盘</div></div>
        <div class="alert-box alert-warn">
          收盘复盘基于您的私人真实持仓账本计算。请先登录私人账户以查看今日股票/期货/空头盈亏拆分与风险因子归因。
        </div>
        <button class="btn btn-primary btn-sm" style="margin-top:12px;" id="dr-goto-login">前往登录私人账户 →</button>
      </div>`;
    document.getElementById("dr-goto-login").onclick = () => navigate("portfolio");
    return;
  }

  container.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在计算今日收盘盈亏归因与自动复盘报告...</div>`;

  let pf;
  try {
    pf = await api.vaultPortfolio();
    state.portfolioCache = pf;
  } catch (err) {
    container.innerHTML = `<div class="panel"><div class="alert-box alert-err">${err.message}</div></div>`;
    return;
  }

  const attrCNY = pf.daily_attribution.CNY;
  const attrUSD = pf.daily_attribution.USD;

  const posRows = (pf.daily_attribution.positions || []).map((p) => `
    <tr>
      <td class="mono"><strong>${p.symbol}</strong> (${p.market})</td>
      <td class="num ${colorClass(p.today_pnl)}">${fmtMoney(p.today_pnl, p.currency, 2)}</td>
      <td class="num ${colorClass(p.market_beta_contrib)}">${fmtMoney(p.market_beta_contrib, p.currency, 2)}</td>
      <td class="num ${colorClass(p.residual_unexplained)}">${fmtMoney(p.residual_unexplained, p.currency, 2)}</td>
    </tr>
  `).join("");

  container.innerHTML = `
    <div class="stack">
      <div class="panel stack">
        <div class="panel-header" style="margin-bottom:0;">
          <div class="panel-title">每日收盘自动复盘报告（Plain-Chinese Review）</div>
          <span class="badge badge-blue">汇率 USD/CNY = ${pf.fx_usdcny?.rate ?? "--"}</span>
        </div>
        <ul style="margin-left:18px;display:grid;gap:6px;font-size:13px;">
          ${(pf.daily_review_cn || []).map((b) => `<li>${b}</li>`).join("")}
        </ul>
        <div class="alert-box alert-warn" style="font-size:11.5px;">${pf.daily_attribution.disclaimer}</div>
      </div>

      <div class="grid-2">
        <div class="panel">
          <div class="panel-header"><div class="panel-title">人民币账本今日盈亏拆分 (CNY)</div></div>
          <div class="grid-3">
            <div class="kpi-card"><div class="kpi-label">今日净收益</div><div class="kpi-val mono ${colorClass(attrCNY.net_pnl)}">${fmtMoney(attrCNY.net_pnl, "CNY", 2)}</div></div>
            <div class="kpi-card"><div class="kpi-label">今日股票收益</div><div class="kpi-val mono ${colorClass(attrCNY.stock_pnl)}">${fmtMoney(attrCNY.stock_pnl, "CNY", 2)}</div></div>
            <div class="kpi-card"><div class="kpi-label">今日期货对冲收益</div><div class="kpi-val mono ${colorClass(attrCNY.futures_pnl)}">${fmtMoney(attrCNY.futures_pnl, "CNY", 2)}</div></div>
            <div class="kpi-card"><div class="kpi-label">市场 Beta 贡献</div><div class="kpi-val mono ${colorClass(attrCNY.market_beta_contribution)}">${fmtMoney(attrCNY.market_beta_contribution, "CNY", 2)}</div></div>
            <div class="kpi-card" style="grid-column:span 2;"><div class="kpi-label">行业/风格/个股特质及未解释部分</div><div class="kpi-val mono ${colorClass(attrCNY.sector_style_and_idiosyncratic_unexplained)}">${fmtMoney(attrCNY.sector_style_and_idiosyncratic_unexplained, "CNY", 2)}</div></div>
          </div>
          <div id="cny-attr-chart" class="chart-box-sm" style="margin-top:10px;"></div>
        </div>

        <div class="panel">
          <div class="panel-header"><div class="panel-title">美元账本今日盈亏拆分 (USD)</div></div>
          <div class="grid-3">
            <div class="kpi-card"><div class="kpi-label">今日净收益</div><div class="kpi-val mono ${colorClass(attrUSD.net_pnl)}">${fmtMoney(attrUSD.net_pnl, "USD", 2)}</div></div>
            <div class="kpi-card"><div class="kpi-label">今日多头收益</div><div class="kpi-val mono ${colorClass(attrUSD.stock_pnl)}">${fmtMoney(attrUSD.stock_pnl, "USD", 2)}</div></div>
            <div class="kpi-card"><div class="kpi-label">今日空头对冲收益</div><div class="kpi-val mono ${colorClass(attrUSD.short_pnl)}">${fmtMoney(attrUSD.short_pnl, "USD", 2)}</div></div>
            <div class="kpi-card"><div class="kpi-label">市场 Beta 贡献</div><div class="kpi-val mono ${colorClass(attrUSD.market_beta_contribution)}">${fmtMoney(attrUSD.market_beta_contribution, "USD", 2)}</div></div>
            <div class="kpi-card" style="grid-column:span 2;"><div class="kpi-label">行业/风格/个股特质及未解释部分</div><div class="kpi-val mono ${colorClass(attrUSD.sector_style_and_idiosyncratic_unexplained)}">${fmtMoney(attrUSD.sector_style_and_idiosyncratic_unexplained, "USD", 2)}</div></div>
          </div>
          <div class="table-wrap" style="margin-top:10px;">
            <table class="data-table">
              <thead><tr><th>持仓标的</th><th class="num">今日盈亏</th><th class="num">市场Beta贡献</th><th class="num">特质与未解释残差</th></tr></thead>
              <tbody>${posRows || '<tr><td colspan="4" class="muted" style="text-align:center;">暂无持仓归因明细</td></tr>'}</tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  `;

  renderEChart("cny-attr-chart", {
    tooltip: { trigger: "axis" },
    grid: { left: 60, right: 20, top: 20, bottom: 30 },
    xAxis: { type: "category", data: ["股票收益", "期货对冲", "Beta贡献", "特质/未解释", "今日净收益"] },
    yAxis: { type: "value", splitLine: { lineStyle: { color: "#1e2d47" } } },
    series: [{
      type: "bar",
      data: [
        attrCNY.stock_pnl,
        attrCNY.futures_pnl,
        attrCNY.market_beta_contribution,
        attrCNY.sector_style_and_idiosyncratic_unexplained,
        attrCNY.net_pnl,
      ].map((v) => ({ value: v, itemStyle: { color: v >= 0 ? "#10b981" : "#ef4444" } })),
      barWidth: 28,
    }],
  });
}
