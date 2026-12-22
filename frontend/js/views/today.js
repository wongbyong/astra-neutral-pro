// 01 | 今日交易 (Home Desk): Dual Entry Modes + Real 6-Service Health Strip + CN/US Market Regimes + CFFEX Futures

import { api } from "../api.js";
import { refreshTopbarHealth } from "../app.js";
import { tip } from "../i18n.js";
import { colorClass, fmtNum, fmtPct, persistState, showToast, state, statusBadgeClass } from "../state.js";

function renderRegimeCard(reg, label) {
  if (!reg || reg.error) {
    return `<div class="panel"><div class="alert-box alert-err">${label} 市场环境暂不可用：${reg?.message || "数据异常"}</div></div>`;
  }
  const badgeCls =
    reg.regime === "上升趋势" ? "badge-green" :
    reg.regime === "下降趋势" || reg.regime === "高波动行情" ? "badge-red" :
    reg.regime === "行业分化行情" ? "badge-blue" : "badge-amber";

  const idxRows = Object.values(reg.indices || {})
    .map((ix) => `
      <tr>
        <td><strong>${ix.name}</strong> <span class="muted mono">${ix.code}</span></td>
        <td class="num">${fmtNum(ix.last, 2)}</td>
        <td class="num ${colorClass(ix.ret_5d)}">${fmtPct(ix.ret_5d)}</td>
        <td class="num ${colorClass(ix.ret_20d)}">${fmtPct(ix.ret_20d)}</td>
        <td class="num">${fmtNum(ix.vol_20d, 1)}%</td>
      </tr>`).join("");

  const leaders = (reg.sector_rotation?.leaders || []).slice(0, 3)
    .map((s) => `<span class="badge badge-green">${s.name} ${fmtPct(s.change_pct ?? s.ret_20d)}</span>`).join(" ");
  const laggards = (reg.sector_rotation?.laggards || []).slice(0, 3)
    .map((s) => `<span class="badge badge-red">${s.name} ${fmtPct(s.change_pct ?? s.ret_20d)}</span>`).join(" ");

  return `
    <div class="panel stack" style="gap:10px;">
      <div class="panel-header" style="margin-bottom:0;">
        <div class="panel-title">${reg.market_name} <span class="badge ${badgeCls}">${reg.regime}</span></div>
        <div class="row-gap">
          <span class="panel-sub">风险偏好</span><strong class="mono accent">${reg.risk_appetite_score}/100</strong>
          <span class="panel-sub">预算系数 <strong class="mono">${reg.linkage.risk_budget_multiplier}x</strong></span>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>核心基准</th><th class="num">最新</th><th class="num">5日</th><th class="num">20日</th><th class="num">20日年化波动</th></tr></thead>
          <tbody>${idxRows}</tbody>
        </table>
      </div>
      <div style="font-size:12px;color:var(--text-secondary);">
        <div><strong>风格特征：</strong>${reg.style_analysis?.label || "--"} ｜ <strong>宽度：</strong>上涨占比 ${reg.breadth?.advance_ratio != null ? (reg.breadth.advance_ratio * 100).toFixed(0) + "%" : "--"}</div>
        <div style="margin-top:4px;"><strong>联动策略：</strong>${reg.linkage.guidance}</div>
      </div>
      <div class="row-gap">
        <span class="muted" style="font-size:11px;">领涨：</span>${leaders || "--"}
        <span class="muted" style="font-size:11px;margin-left:6px;">偏弱：</span>${laggards || "--"}
      </div>
      <div class="panel-sub mono">来源: ${reg.provenance?.source || "--"} | 行情日期: ${reg.provenance?.quote_time || "--"}</div>
    </div>`;
}

export async function renderTodayView(container, navigate) {
  container.innerHTML = `
    <div class="stack">
      <!-- Dual Core Operation Modes -->
      <div class="grid-2">
        <div class="mode-entry mode-a">
          <div class="row-between">
            <span class="mode-badge">MODE A · 已有看好股票</span>
            <span class="badge badge-blue">5屏投资决策工作台 · 统一基准对冲</span>
          </div>
          <div class="mode-title">分析一只股票并测算对冲方案</div>
          <div class="form-grid">
            <div class="field">
              <label>股票代码（A股6位 / 美股代码）</label>
              <input id="ma-symbol" class="form-input mono" value="${state.symbol}" placeholder="如 600519 / 300750 / NVDA" />
            </div>
            <div class="field">
              <label>市场</label>
              <select id="ma-market" class="form-select">
                <option value="AUTO">自动识别</option>
                <option value="CN" ${state.market === "CN" ? "selected" : ""}>中国A股 (CN)</option>
                <option value="US" ${state.market === "US" ? "selected" : ""}>美国股票/ETF (US)</option>
              </select>
            </div>
            <div class="field">
              <label>计划投入金额</label>
              <input id="ma-amount" type="number" class="form-input mono" value="${state.plannedAmount}" />
            </div>
            <div class="field">
              <label>预期持仓周期</label>
              <select id="ma-horizon" class="form-select">
                <option value="5" ${state.horizonDays === 5 ? "selected" : ""}>5个交易日</option>
                <option value="20" ${state.horizonDays === 20 ? "selected" : ""}>20个交易日</option>
                <option value="60" ${state.horizonDays === 60 ? "selected" : ""}>60个交易日</option>
              </select>
            </div>
          </div>
          <div class="row-gap">
            <button class="btn btn-primary" id="btn-mode-a-go">进入个股决策工作台 →</button>
            <button class="btn btn-outline btn-sm" data-quick-sym="600519" data-quick-mkt="CN">600519 贵州茅台</button>
            <button class="btn btn-outline btn-sm" data-quick-sym="300750" data-quick-mkt="CN">300750 宁德时代</button>
            <button class="btn btn-outline btn-sm" data-quick-sym="NVDA" data-quick-mkt="US">NVDA 英伟达</button>
            <button class="btn btn-outline btn-sm" data-quick-sym="AAPL" data-quick-mkt="US">AAPL 苹果</button>
          </div>
        </div>

        <div class="mode-entry mode-b">
          <div class="row-between">
            <span class="mode-badge">MODE B · 寻找值得关注的股票</span>
            <span class="badge badge-green">因子快照缓存 · 异步进度扫描</span>
          </div>
          <div class="mode-title">AI 多因子机会扫描与组合构建</div>
          <div class="form-grid">
            <div class="field">
              <label>目标市场</label>
              <select id="mb-market" class="form-select">
                <option value="CN" ${state.market === "CN" ? "selected" : ""}>中国A股核心池</option>
                <option value="US" ${state.market === "US" ? "selected" : ""}>美股龙头核心池</option>
              </select>
            </div>
            <div class="field">
              <label>选股策略风格</label>
              <select id="mb-strategy" class="form-select">
                <option value="beta_neutral_alpha">Beta中性Alpha选股</option>
                <option value="quality_growth">优质成长</option>
                <option value="strong_momentum">强势动量</option>
                <option value="value_reversion">低估值修复</option>
                <option value="sector_leader">行业龙头</option>
                <option value="defensive_quality">稳健质量</option>
                <option value="trend_breakout">趋势突破</option>
                <option value="fundamental_momentum">基本面与动量共振</option>
              </select>
            </div>
            <div class="field">
              <label>研究周期</label>
              <select id="mb-horizon" class="form-select">
                <option value="5">5日</option>
                <option value="20" selected>20日</option>
                <option value="60">60日</option>
              </select>
            </div>
            <div class="field">
              <label>最大年化波动上限(%)</label>
              <input id="mb-maxvol" type="number" class="form-input mono" value="55" />
            </div>
          </div>
          <div class="row-gap">
            <button class="btn btn-emerald" id="btn-mode-b-go">启动实盘股票池扫描 →</button>
            <button class="btn btn-outline btn-sm" id="btn-open-copilot-today">用自然语言问 AI 操盘助手</button>
          </div>
        </div>
      </div>

      <!-- P0-02: Real 6-Service Independent Health Status Strip -->
      <div class="panel">
        <div class="panel-header">
          <div class="panel-title">分市场数据与计算服务真实状态监控（绝不以服务器存活冒充行情正常）</div>
          <button class="btn btn-outline btn-xs" id="btn-goto-sources">查看数据源详情与配置 →</button>
        </div>
        <div id="service-health-grid" class="grid-3" style="grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;">
          <div class="muted">正在检测各分市场真实服务状态...</div>
        </div>
      </div>

      <!-- Market Regime Engine -->
      <div class="row-between">
        <div class="panel-title">市场环境判断引擎（先判环境，再做选股与风险预算联动） ${tip("nav_beta")}</div>
        <button class="btn btn-outline btn-xs" id="btn-refresh-regime">刷新实时环境</button>
      </div>
      <div id="regime-container" class="grid-2">
        <div class="loading-block"><div class="spinner"></div>正在拉取中国A股实时指数、波动率与行业宽度...</div>
        <div class="loading-block"><div class="spinner"></div>正在拉取美股SPY/QQQ/IWM及行业ETF环境...</div>
      </div>

      <!-- CFFEX Futures Strip -->
      <div class="panel">
        <div class="panel-header">
          <div class="panel-title">中金所股指期货实盘主力合约监控（IF / IH / IC / IM） ${tip("basis")}</div>
          <button class="btn btn-outline btn-xs" id="btn-goto-hedge">进入 Beta 对冲测算 →</button>
        </div>
        <div id="home-futures-strip"><div class="loading-block"><div class="spinner"></div>正在获取中金所实际可交易月份合约报价与基差...</div></div>
      </div>
    </div>
  `;

  document.getElementById("btn-mode-a-go").onclick = () => {
    const sym = document.getElementById("ma-symbol").value.trim().toUpperCase();
    if (!sym) return showToast("请输入有效的股票代码");
    const mktSel = document.getElementById("ma-market").value;
    state.symbol = sym;
    state.market = mktSel === "AUTO" ? (/^\d{6}$/.test(sym) ? "CN" : "US") : mktSel;
    state.plannedAmount = Number(document.getElementById("ma-amount").value || state.plannedAmount);
    state.horizonDays = Number(document.getElementById("ma-horizon").value || 20);
    state.unifiedBenchmark = null;
    state.analysisCache = null;
    persistState();
    navigate("stock_detail");
  };

  container.querySelectorAll("[data-quick-sym]").forEach((btn) => {
    btn.onclick = () => {
      state.symbol = btn.dataset.quickSym;
      state.market = btn.dataset.quickMkt;
      if (state.market === "US" && state.totalCapital > 500000) {
        state.totalCapital = 200000;
        state.plannedAmount = 50000;
        state.availableMargin = 80000;
      } else if (state.market === "CN" && state.totalCapital < 500000) {
        state.totalCapital = 2000000;
        state.plannedAmount = 500000;
        state.availableMargin = 400000;
      }
      state.unifiedBenchmark = null;
      state.analysisCache = null;
      persistState();
      navigate("stock_detail");
    };
  });

  document.getElementById("btn-mode-b-go").onclick = () => {
    state.market = document.getElementById("mb-market").value;
    state.horizonDays = Number(document.getElementById("mb-horizon").value || 20);
    state.scannerPreset = {
      market: state.market,
      strategy: document.getElementById("mb-strategy").value,
      horizon_days: state.horizonDays,
      max_volatility_pct: Number(document.getElementById("mb-maxvol").value || 55),
    };
    state.scannerCache = null;
    persistState();
    navigate("scanner");
  };

  document.getElementById("btn-open-copilot-today").onclick = () => document.getElementById("copilot-drawer")?.classList.remove("hidden");
  document.getElementById("btn-goto-hedge").onclick = () => navigate("beta_hedge");
  document.getElementById("btn-goto-sources").onclick = () => navigate("data_sources");

  async function renderServiceHealthGrid() {
    const grid = document.getElementById("service-health-grid");
    if (!grid) return;
    try {
      const sh = await api.dataHealth();
      state.serviceHealth = sh;
      grid.innerHTML = Object.values(sh.services || {}).map((s) => `
        <div class="kpi-card">
          <div class="row-between">
            <strong style="font-size:12px;">${s.name}</strong>
            <span class="badge ${statusBadgeClass(s.status)}">${s.status}</span>
          </div>
          <div class="kpi-sub mono" style="margin-top:4px;">源: ${s.source || "--"} ${s.latency_ms != null ? `(${s.latency_ms}ms)` : ""}</div>
          <div class="kpi-sub" style="font-size:10.5px;">${s.detail || "--"}</div>
        </div>
      `).join("");
      refreshTopbarHealth();
    } catch {}
  }

  async function loadRegime(force = false) {
    const regEl = document.getElementById("regime-container");
    try {
      const data = (!force && state.regimeCache) ? state.regimeCache : await api.regime("ALL", force);
      state.regimeCache = data;
      if (regEl) regEl.innerHTML = renderRegimeCard(data.CN, "中国A股") + renderRegimeCard(data.US, "美国市场");
      renderServiceHealthGrid();
    } catch (err) {
      if (regEl) regEl.innerHTML = `<div class="alert-box alert-err" style="grid-column:1/-1;">${err.message}</div>`;
      renderServiceHealthGrid();
    }
  }

  async function loadFuturesStrip() {
    const el = document.getElementById("home-futures-strip");
    try {
      const fut = await api.cnFutures(false);
      const rows = ["IF", "IH", "IC", "IM"].map((p) => {
        const pd = fut.products?.[p];
        const dom = pd?.dominant_contract;
        if (!dom) return "";
        return `
          <tr>
            <td><strong>${dom.contract_code}</strong> <span class="badge badge-blue">实际可交易</span><div class="muted" style="font-size:11px;">${pd.name} (${pd.index_name})</div></td>
            <td class="num">${fmtNum(dom.price, 2)}</td>
            <td class="num">${fmtNum(dom.spot_price, 2)}</td>
            <td class="num ${colorClass(dom.basis)}">${fmtNum(dom.basis, 2)} (${fmtPct(dom.basis_pct)})</td>
            <td class="num ${colorClass(dom.annualized_basis_pct)}">${fmtPct(dom.annualized_basis_pct)}</td>
            <td class="num">${dom.multiplier}</td>
            <td class="num">¥${fmtNum(dom.contract_notional, 0)}</td>
            <td class="num">¥${fmtNum(dom.margin_per_lot_broker, 0)}</td>
            <td class="num">${dom.open_interest?.toLocaleString() || "--"}</td>
            <td>${dom.expiry_date} (${dom.days_to_expiry}天) ${dom.near_expiry_warning ? '<span class="badge badge-red">临近交割</span>' : ""}</td>
          </tr>`;
      }).join("");
      if (el) {
        el.innerHTML = `
          <div class="table-wrap"><table class="data-table">
            <thead><tr><th>实际交易合约</th><th class="num">期货价</th><th class="num">对应现货</th><th class="num">基差</th><th class="num">年化基差</th><th class="num">乘数</th><th class="num">单手名义价值</th><th class="num">参考保证金</th><th class="num">持仓量</th><th>交割日</th></tr></thead>
            <tbody>${rows}</tbody>
          </table></div>
          <div class="panel-sub mono" style="margin-top:6px;">数据源: ${fut.provenance?.source || "--"} | 状态: ${fut.provenance?.sync_status || "--"}</div>`;
      }
      renderServiceHealthGrid();
    } catch (err) {
      if (el) el.innerHTML = `<div class="alert-box alert-err">${err.message}</div>`;
      renderServiceHealthGrid();
    }
  }

  document.getElementById("btn-refresh-regime").onclick = () => loadRegime(true);
  renderServiceHealthGrid();
  loadRegime(false);
  loadFuturesStrip();
}
