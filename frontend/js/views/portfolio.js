// 06 | 我的持仓 (Sections 19 & 20): Private Auth Vault, CNY/USD Separate Books + FX, Manual/CSV Import, Pending Plan Confirmation, Dynamic Beta Rebalance

import { api } from "../api.js";
import { colorClass, fmtMoney, fmtNum, fmtPct, setAuth, showToast, state } from "../state.js";

function renderAuthGate(container, onSuccess) {
  container.innerHTML = `
    <div class="panel" style="max-width:480px;margin:24px auto;">
      <div class="panel-header">
        <div>
          <div class="panel-title">私人持仓账本登录 / 注册</div>
          <div class="panel-sub">个人真实持仓严格隔离保护，绝不展示在公开可转发页面。</div>
        </div>
      </div>
      <div class="stack">
        <div class="field"><label>用户名（至少3位）</label><input id="auth-user" class="form-input" placeholder="如 trader_alpha" /></div>
        <div class="field"><label>密码（至少6位）</label><input id="auth-pass" type="password" class="form-input" placeholder="输入密码" /></div>
        <div class="row-gap">
          <button class="btn btn-primary" id="btn-do-login">登录私人账本</button>
          <button class="btn btn-outline" id="btn-do-register">首次使用：创建私人账户</button>
        </div>
        <div id="auth-err" class="alert-box alert-err hidden"></div>
      </div>
    </div>
  `;

  async function submit(mode) {
    const u = document.getElementById("auth-user").value.trim();
    const p = document.getElementById("auth-pass").value;
    const errEl = document.getElementById("auth-err");
    try {
      const res = mode === "login" ? await api.login(u, p) : await api.register(u, p);
      setAuth(res.token, res.username);
      showToast(`已登录私人账户：${res.username}`);
      document.getElementById("btn-auth-status").textContent = `账户: ${res.username}`;
      onSuccess();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  }
  document.getElementById("btn-do-login").onclick = () => submit("login");
  document.getElementById("btn-do-register").onclick = () => submit("register");
}

export async function renderPortfolioView(container, navigate) {
  if (!state.authToken) {
    return renderAuthGate(container, () => renderPortfolioView(container, navigate));
  }

  container.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在估值私人持仓（A股/美股/ETF/股指期货 + 实时汇率与动态Beta配平）...</div>`;

  let pf;
  try {
    pf = await api.vaultPortfolio();
    state.portfolioCache = pf;
  } catch (err) {
    if (err.status === 401) {
      setAuth(null, null);
      return renderAuthGate(container, () => renderPortfolioView(container, navigate));
    }
    container.innerHTML = `<div class="panel"><div class="alert-box alert-err">${err.message}</div></div>`;
    return;
  }

  const cny = pf.books.CNY;
  const usd = pf.books.USD;
  const fx = pf.fx_usdcny;

  const holdingRows = pf.holdings.length
    ? pf.holdings.map((h) => `
      <tr>
        <td><strong>${h.name}</strong><div class="mono muted" style="font-size:11px;">${h.symbol} · ${h.market} · ${h.asset_type}</div></td>
        <td><span class="badge ${h.direction === "LONG" ? "badge-green" : "badge-red"}">${h.direction}</span></td>
        <td class="num">${h.quantity}</td>
        <td class="num">${fmtNum(h.entry_price, 2)}</td>
        <td class="num"><strong>${fmtNum(h.live_price, 2)}</strong></td>
        <td class="num">${fmtMoney(h.notional_value, h.currency, 0)}</td>
        <td class="num">${h.margin_used > 0 ? fmtMoney(h.margin_used, h.currency, 0) : "--"}</td>
        <td class="num ${colorClass(h.unrealized_pnl)}">${fmtMoney(h.unrealized_pnl, h.currency, 0)} (${fmtPct(h.unrealized_pnl_pct)})</td>
        <td class="num ${colorClass(h.today_pnl)}">${fmtMoney(h.today_pnl, h.currency, 0)}</td>
        <td class="num">${fmtNum(h.beta_120, 2)}</td>
        <td><button class="btn btn-danger btn-xs btn-del-holding" data-id="${h.id}">删除</button></td>
      </tr>`).join("")
    : `<tr><td colspan="11" class="muted" style="text-align:center;padding:20px;">暂无持仓记录。可在下方手动录入、CSV批量导入，或确认待执行方案成交。</td></tr>`;

  const pendingRows = (pf.pending_plans || []).map((p) => `
    <tr>
      <td class="mono">#${p.id}</td>
      <td><strong>${p.symbol}</strong> (${p.market}) · ${p.plan_name}</td>
      <td><span class="badge ${p.status === "EXECUTED" ? "badge-green" : "badge-amber"}">${p.status === "EXECUTED" ? "已登记成交" : "待手工执行"}</span></td>
      <td class="mono">${p.plan_data?.stock_leg?.candidate_shares ?? "--"} 股 / 对冲 ${p.plan_data?.hedge_leg?.actual_integer_qty ?? 0}</td>
      <td>
        ${p.status === "PENDING" ? `<button class="btn btn-emerald btn-xs btn-confirm-plan" data-id="${p.id}">我已手工成交 → 登记持仓</button>` : '<span class="muted">已入账</span>'}
      </td>
    </tr>`).join("");

  const rebalRows = (pf.rebalance_suggestions || []).length
    ? pf.rebalance_suggestions.map((r) => `
      <tr>
        <td><strong>${r.currency} · ${r.instrument}</strong></td>
        <td><span class="badge badge-blue">${r.action}</span></td>
        <td class="num">${fmtNum(r.before.nav_beta, 3)}</td>
        <td class="num"><strong>${fmtNum(r.after.nav_beta, 3)}</strong></td>
        <td class="num">${fmtMoney(r.estimated_cost, r.currency, 0)}</td>
        <td style="font-size:11.5px;">${r.note}</td>
      </tr>`).join("")
    : `<tr><td colspan="6" class="pos" style="text-align:center;">当前组合 Beta 位于设定容忍区间内（或无需调仓），避免微小偏差造成无效换手。</td></tr>`;

  container.innerHTML = `
    <div class="stack">
      <div class="row-between">
        <div>
          <h2 style="font-size:16px;">我的私人持仓与动态 Beta 配平（账户：<span class="accent">${state.username}</span>）</h2>
          <div class="panel-sub">分币种独立核算（人民币/美元），严格区分期货保证金占用与名义风险敞口；合并折算汇率 USD/CNY = ${fx?.rate ?? "--"}（来源：${fx?.source ?? "--"}，时间：${fx?.quote_time ?? "--"}）</div>
        </div>
        <div class="row-gap">
          <button class="btn btn-outline btn-sm" id="btn-pf-sync-ctx">将我的持仓带入 Mode A 增量测算</button>
          <button class="btn btn-danger btn-sm" id="btn-pf-logout">退出私人账户</button>
        </div>
      </div>

      <!-- CNY & USD Separate Books -->
      <div class="grid-2">
        <div class="panel">
          <div class="panel-header"><div class="panel-title">人民币账本 (CNY)</div><span class="badge badge-blue">NAV Beta: ${fmtNum(cny.nav_beta, 3)} (目标 ${cny.target_beta})</span></div>
          <div class="grid-3">
            <div class="kpi-card"><div class="kpi-label">总净值</div><div class="kpi-val mono">${fmtMoney(cny.nav, "CNY")}</div></div>
            <div class="kpi-card"><div class="kpi-label">股票多头市值</div><div class="kpi-val mono">${fmtMoney(cny.long_equity_value, "CNY")}</div></div>
            <div class="kpi-card"><div class="kpi-label">期货名义敞口</div><div class="kpi-val mono warn">${fmtMoney(cny.futures_notional_exposure, "CNY")}</div></div>
            <div class="kpi-card"><div class="kpi-label">已用期货保证金</div><div class="kpi-val mono">${fmtMoney(cny.futures_margin_used, "CNY")}</div></div>
            <div class="kpi-card"><div class="kpi-label">保证金剩余缓冲</div><div class="kpi-val mono ${colorClass(cny.futures_margin_buffer)}">${fmtMoney(cny.futures_margin_buffer, "CNY")}</div></div>
            <div class="kpi-card"><div class="kpi-label">未实现盈亏</div><div class="kpi-val mono ${colorClass(cny.unrealized_pnl)}">${fmtMoney(cny.unrealized_pnl, "CNY")}</div></div>
          </div>
        </div>

        <div class="panel">
          <div class="panel-header"><div class="panel-title">美元账本 (USD)</div><span class="badge badge-blue">NAV Beta: ${fmtNum(usd.nav_beta, 3)} | 合并总净值: ${pf.combined_nav_cny ? fmtMoney(pf.combined_nav_cny, "CNY") : "--"}</span></div>
          <div class="grid-3">
            <div class="kpi-card"><div class="kpi-label">总净值</div><div class="kpi-val mono">${fmtMoney(usd.nav, "USD")}</div></div>
            <div class="kpi-card"><div class="kpi-label">股票/ETF多头</div><div class="kpi-val mono">${fmtMoney(usd.long_equity_value, "USD")}</div></div>
            <div class="kpi-card"><div class="kpi-label">空头名义市值</div><div class="kpi-val mono warn">${fmtMoney(usd.short_equity_value, "USD")}</div></div>
            <div class="kpi-card"><div class="kpi-label">可用现金</div><div class="kpi-val mono">${fmtMoney(usd.cash_available, "USD")}</div></div>
            <div class="kpi-card"><div class="kpi-label">今日净盈亏</div><div class="kpi-val mono ${colorClass(usd.today_net_pnl)}">${fmtMoney(usd.today_net_pnl, "USD")}</div></div>
            <div class="kpi-card"><div class="kpi-label">未实现盈亏</div><div class="kpi-val mono ${colorClass(usd.unrealized_pnl)}">${fmtMoney(usd.unrealized_pnl, "USD")}</div></div>
          </div>
        </div>
      </div>

      <!-- Dynamic Beta Rebalance Table (Before vs After) -->
      <div class="panel">
        <div class="panel-header"><div class="panel-title">动态 Beta 配平与调仓建议（调仓前 vs 调仓后完整比较）</div><span class="panel-sub">容忍区间 ±${pf.settings.beta_tolerance} · 仅在用户手工成交后更新持仓</span></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>账户 / 工具</th><th>候选调整量</th><th class="num">调仓前Beta</th><th class="num">调仓后Beta</th><th class="num">预估交易成本</th><th>风控说明</th></tr></thead>
            <tbody>${rebalRows}</tbody>
          </table>
        </div>
      </div>

      <!-- Holdings Table -->
      <div class="panel">
        <div class="panel-header"><div class="panel-title">当前真实持仓明细（股票 / ETF / 股指期货）</div></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr>
              <th>标的</th><th>方向</th><th class="num">数量(股/手)</th><th class="num">开仓均价</th><th class="num">最新价</th>
              <th class="num">名义价值</th><th class="num">占用保证金</th><th class="num">未实现盈亏</th><th class="num">今日盈亏</th><th class="num">Beta</th><th>操作</th>
            </tr></thead>
            <tbody>${holdingRows}</tbody>
          </table>
        </div>
      </div>

      <!-- Pending Plans Queue (Confirm Manual Execution) -->
      <div class="panel">
        <div class="panel-header"><div class="panel-title">待执行交易方案清单（人工确认成交入口）</div><span class="panel-sub">系统绝不自动将候选方案记为已成交</span></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>ID</th><th>方案</th><th>状态</th><th>数量摘要</th><th>操作</th></tr></thead>
            <tbody>${pendingRows || '<tr><td colspan="5" class="muted" style="text-align:center;">暂无待执行方案。请从「交易方案」页保存方案。</td></tr>'}</tbody>
          </table>
        </div>
      </div>

      <!-- Manual Entry + CSV Bulk Import -->
      <div class="grid-2">
        <div class="panel stack">
          <div class="panel-header" style="margin-bottom:0;"><div class="panel-title">手动登记真实持仓</div></div>
          <div class="form-grid">
            <div class="field"><label>代码</label><input id="nh-sym" class="form-input mono" placeholder="600519 / NVDA / IF2606" /></div>
            <div class="field"><label>资产类型</label><select id="nh-type" class="form-select"><option value="STOCK">股票 STOCK</option><option value="ETF">ETF</option><option value="FUTURES">股指期货 FUTURES</option></select></div>
            <div class="field"><label>方向</label><select id="nh-dir" class="form-select"><option value="LONG">多头 LONG</option><option value="SHORT">空头 SHORT</option></select></div>
            <div class="field"><label>数量(股或手)</label><input id="nh-qty" type="number" class="form-input mono" value="500" /></div>
            <div class="field"><label>成交均价</label><input id="nh-px" type="number" step="0.01" class="form-input mono" value="1500" /></div>
            <div class="field"><label>名称(可选)</label><input id="nh-name" class="form-input" placeholder="贵州茅台" /></div>
          </div>
          <button class="btn btn-primary btn-sm" id="btn-add-holding" style="align-self:flex-start;">登记入私人持仓</button>
        </div>

        <div class="panel stack">
          <div class="panel-header" style="margin-bottom:0;"><div class="panel-title">CSV 批量导入持仓</div></div>
          <textarea id="csv-input" class="form-textarea" placeholder="symbol,market,asset_type,direction,quantity,entry_price,name&#10;600519,CN,STOCK,LONG,300,1480,贵州茅台&#10;NVDA,US,STOCK,LONG,200,125,NVIDIA"></textarea>
          <button class="btn btn-outline btn-sm" id="btn-import-csv" style="align-self:flex-start;">解析并导入 CSV</button>
        </div>
      </div>
    </div>
  `;

  document.getElementById("btn-pf-logout").onclick = async () => {
    try { await api.logout(); } catch {}
    setAuth(null, null);
    document.getElementById("btn-auth-status").textContent = "私人账户";
    showToast("已安全退出私人持仓账本");
    renderPortfolioView(container, navigate);
  };

  document.getElementById("btn-pf-sync-ctx").onclick = () => {
    state.existingPositions = pf.holdings
      .filter((h) => h.asset_type !== "FUTURES")
      .map((h) => ({ symbol: h.symbol, market_value: h.signed_notional, beta: h.beta_120 }));
    state.existingShortFutures = pf.holdings
      .filter((h) => h.asset_type === "FUTURES" && h.direction === "SHORT")
      .map((h) => ({ symbol: h.symbol, quantity: h.quantity, price: h.live_price }));
    state.analysisCache = null;
    showToast(`已将 ${state.existingPositions.length} 笔现货与 ${state.existingShortFutures.length} 笔期货同步至增量测算`);
    navigate("beta_hedge");
  };

  document.getElementById("btn-add-holding").onclick = async () => {
    try {
      await api.addHolding({
        symbol: document.getElementById("nh-sym").value.trim(),
        asset_type: document.getElementById("nh-type").value,
        direction: document.getElementById("nh-dir").value,
        quantity: Number(document.getElementById("nh-qty").value),
        entry_price: Number(document.getElementById("nh-px").value),
        name: document.getElementById("nh-name").value.trim() || undefined,
      });
      showToast("持仓登记成功");
      renderPortfolioView(container, navigate);
    } catch (err) {
      showToast(`登记失败：${err.message}`);
    }
  };

  document.getElementById("btn-import-csv").onclick = async () => {
    const text = document.getElementById("csv-input").value.trim();
    if (!text) return showToast("请先粘贴 CSV 内容");
    try {
      const res = await api.importCsv(text);
      showToast(`成功导入 ${res.imported} 条持仓${res.errors?.length ? `（${res.errors.length}条失败）` : ""}`);
      renderPortfolioView(container, navigate);
    } catch (err) {
      showToast(`导入失败：${err.message}`);
    }
  };

  container.querySelectorAll(".btn-del-holding").forEach((btn) => {
    btn.onclick = async () => {
      await api.deleteHolding(Number(btn.dataset.id));
      showToast("已删除该笔持仓记录");
      renderPortfolioView(container, navigate);
    };
  });

  container.querySelectorAll(".btn-confirm-plan").forEach((btn) => {
    btn.onclick = async () => {
      await api.confirmPlan(Number(btn.dataset.id), {});
      showToast("已按确认成交登记入私人真实持仓！");
      renderPortfolioView(container, navigate);
    };
  });
}
