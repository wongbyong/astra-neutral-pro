// 02 | AI选股 (Mode B): Multi-Market Opportunity Scanner + Side-by-Side Compare + Multi-Stock CVXPY Pipeline

import { api } from "../api.js";
import { tip } from "../i18n.js";
import { colorClass, fmtNum, fmtPct, persistState, showToast, state } from "../state.js";

export async function renderScannerView(container, navigate) {
  const preset = state.scannerPreset || {
    market: state.market || "CN",
    strategy: "beta_neutral_alpha",
    horizon_days: state.horizonDays || 20,
    max_volatility_pct: 60,
  };

  container.innerHTML = `
    <div class="stack">
      <div class="panel">
        <div class="panel-header">
          <div>
            <div class="panel-title">AI 股票机会扫描器（Mode B） ${tip("factor_score")}</div>
            <div class="panel-sub">实时拉取股票池行情，执行去极值、行业/市值中性化与共线性控制，输出可排序研究列表并一键进入交易与对冲方案。</div>
          </div>
          <div class="row-gap">
            <button class="btn btn-outline btn-sm" id="btn-compare-selected">横向比较已选 (<span id="sel-count">${state.scannerSelectedSymbols.length}</span>)</button>
            <button class="btn btn-emerald btn-sm" id="btn-build-portfolio">用已选股票构建多股对冲组合 →</button>
          </div>
        </div>

        <div class="form-grid">
          <div class="field">
            <label>市场</label>
            <select id="sc-market" class="form-select">
              <option value="CN" ${preset.market === "CN" ? "selected" : ""}>中国A股 (CN)</option>
              <option value="US" ${preset.market === "US" ? "selected" : ""}>美国股票 (US)</option>
            </select>
          </div>
          <div class="field">
            <label>选股策略</label>
            <select id="sc-strategy" class="form-select">
              <option value="beta_neutral_alpha" ${preset.strategy === "beta_neutral_alpha" ? "selected" : ""}>Beta中性Alpha选股</option>
              <option value="quality_growth" ${preset.strategy === "quality_growth" ? "selected" : ""}>优质成长</option>
              <option value="strong_momentum" ${preset.strategy === "strong_momentum" ? "selected" : ""}>强势动量</option>
              <option value="value_reversion" ${preset.strategy === "value_reversion" ? "selected" : ""}>低估值修复</option>
              <option value="sector_leader" ${preset.strategy === "sector_leader" ? "selected" : ""}>行业龙头</option>
              <option value="defensive_quality" ${preset.strategy === "defensive_quality" ? "selected" : ""}>稳健质量</option>
              <option value="trend_breakout" ${preset.strategy === "trend_breakout" ? "selected" : ""}>趋势突破</option>
              <option value="fundamental_momentum" ${preset.strategy === "fundamental_momentum" ? "selected" : ""}>基本面与动量共振</option>
            </select>
          </div>
          <div class="field">
            <label>市值分层</label>
            <select id="sc-cap" class="form-select">
              <option value="all">全部流动标的</option>
              <option value="large">大盘核心龙头</option>
              <option value="mid">中盘成长弹性</option>
            </select>
          </div>
          <div class="field">
            <label>行业关键词（可选）</label>
            <input id="sc-sector" class="form-input" placeholder="如 电子 / 食品 / Tech" />
          </div>
          <div class="field">
            <label>最大波动率上限(%)</label>
            <input id="sc-maxvol" type="number" class="form-input mono" value="${preset.max_volatility_pct || 60}" />
          </div>
          <div class="field">
            <label>允许做空方向提示</label>
            <select id="sc-short" class="form-select">
              <option value="false">仅多头候选</option>
              <option value="true">含空头观察</option>
            </select>
          </div>
          <div class="field" style="justify-content:flex-end;">
            <button class="btn btn-primary" id="btn-run-scan">运行实盘扫描</button>
          </div>
        </div>
      </div>

      <div id="scanner-compare-box" class="panel hidden"></div>
      <div id="scanner-results-box" class="panel">
        <div class="loading-block"><div class="spinner"></div>正在执行多市场实时截面因子扫描...</div>
      </div>
    </div>
  `;

  function updateSelCount() {
    const el = document.getElementById("sel-count");
    if (el) el.textContent = String(state.scannerSelectedSymbols.length);
  }

  function renderTable(data) {
    const box = document.getElementById("scanner-results-box");
    if (!box) return;
    if (!data || !data.results?.length) {
      box.innerHTML = `<div class="alert-box alert-warn">${data?.message || "当前筛选条件下暂无符合标的，请适当放宽波动率或行业过滤条件。"}</div>`;
      return;
    }

    const rows = data.results.map((r) => {
      const checked = state.scannerSelectedSymbols.includes(r.symbol) ? "checked" : "";
      const trBadge =
        r.trend_code === "STRONG_UPTREND" || r.trend_code === "BREAKOUT_WATCH" ? "badge-green" :
        r.trend_code === "OVEREXTENDED_RISK" || r.trend_code === "DOWNTREND" ? "badge-red" : "badge-amber";
      return `
        <tr>
          <td><input type="checkbox" class="sc-chk" data-sym="${r.symbol}" ${checked} /></td>
          <td class="mono">#${r.rank}</td>
          <td>
            <strong style="cursor:pointer;color:var(--accent);" class="sc-open-detail" data-sym="${r.symbol}">${r.name}</strong>
            <div class="mono muted" style="font-size:11px;">${r.symbol} · ${r.sector}</div>
          </td>
          <td class="num">${fmtNum(r.price, 2)}<div class="${colorClass(r.change_pct)}" style="font-size:11px;">${fmtPct(r.change_pct)}</div></td>
          <td class="num"><strong style="font-size:14px;color:var(--accent);">${fmtNum(r.composite_score, 1)}</strong><div class="muted" style="font-size:10px;">行业 ${r.sector_rank}</div></td>
          <td><span class="badge ${trBadge}">${r.trend_label}</span></td>
          <td class="num">${fmtNum(r.beta_120, 2)}</td>
          <td class="num">${fmtNum(r.vol_60d_pct, 1)}%</td>
          <td class="num ${colorClass(r.resid_mom_60d_pct)}">${fmtPct(r.resid_mom_60d_pct)}</td>
          <td class="num">${fmtNum(r.data_quality_pct, 0)}%</td>
          <td style="max-width:210px;font-size:11.5px;">
            <div class="pos">${r.key_opportunity}</div>
            <div class="warn" style="margin-top:2px;">风险：${r.key_risk}</div>
          </td>
          <td>
            <div class="row-gap" style="flex-direction:column;align-items:stretch;">
              <button class="btn btn-outline btn-xs sc-open-detail" data-sym="${r.symbol}">深度分析</button>
              <button class="btn btn-primary btn-xs sc-gen-plan" data-sym="${r.symbol}">生成交易方案</button>
            </div>
          </td>
        </tr>
      `;
    }).join("");

    box.innerHTML = `
      <div class="row-between" style="margin-bottom:10px;">
        <div class="row-gap">
          <span class="badge badge-blue">${data.market} · ${data.strategy_name}</span>
          <span class="badge badge-gray">市场环境：${data.regime}</span>
          <span class="panel-sub">已扫描 ${data.scanned_count} 只真实标的，命中 ${data.matched_count} 只</span>
        </div>
        <div class="panel-sub">${data.score_disclaimer}</div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr>
            <th>选</th><th>排名</th><th>股票 / 行业</th><th class="num">最新价</th>
            <th class="num">综合因子分 ${tip("factor_score")}</th><th>趋势状态</th>
            <th class="num">120日Beta</th><th class="num">60日波动</th><th class="num">60日残差动量 ${tip("residual_mom")}</th>
            <th class="num">数据完整度</th><th>机会与主要风险</th><th>操作</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;

    box.querySelectorAll(".sc-chk").forEach((chk) => {
      chk.onchange = () => {
        const sym = chk.dataset.sym;
        if (chk.checked) {
          if (!state.scannerSelectedSymbols.includes(sym)) state.scannerSelectedSymbols.push(sym);
        } else {
          state.scannerSelectedSymbols = state.scannerSelectedSymbols.filter((s) => s !== sym);
        }
        updateSelCount();
      };
    });

    box.querySelectorAll(".sc-open-detail").forEach((el) => {
      el.onclick = () => {
        state.symbol = el.dataset.sym;
        state.market = data.market;
        state.analysisCache = null;
        persistState();
        navigate("stock_detail");
      };
    });

    box.querySelectorAll(".sc-gen-plan").forEach((el) => {
      el.onclick = () => {
        state.symbol = el.dataset.sym;
        state.market = data.market;
        state.analysisCache = null;
        persistState();
        navigate("trade_plan");
      };
    });
  }

  async function executeScan() {
    const box = document.getElementById("scanner-results-box");
    const mkt = document.getElementById("sc-market").value;
    state.market = mkt;
    persistState();
    box.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在拉取 ${mkt} 真实股票池行情并运行横截面多因子模型...</div>`;
    try {
      const payload = {
        market: mkt,
        strategy: document.getElementById("sc-strategy").value,
        cap_tier: document.getElementById("sc-cap").value,
        sector_filter: document.getElementById("sc-sector").value.trim() || null,
        horizon_days: state.horizonDays,
        max_volatility_pct: Number(document.getElementById("sc-maxvol").value || 60),
        allow_short: document.getElementById("sc-short").value === "true",
        limit: 25,
      };
      const data = await api.scanner(payload);
      state.scannerCache = data;
      renderTable(data);
    } catch (err) {
      box.innerHTML = `<div class="alert-box alert-err">${err.message}</div>`;
    }
  }

  document.getElementById("btn-run-scan").onclick = executeScan;

  document.getElementById("btn-compare-selected").onclick = () => {
    const cmpBox = document.getElementById("scanner-compare-box");
    if (!state.scannerCache?.results?.length || state.scannerSelectedSymbols.length < 2) {
      return showToast("请先勾选至少 2 只股票进行横向对比");
    }
    const items = state.scannerCache.results.filter((r) => state.scannerSelectedSymbols.includes(r.symbol));
    const cols = items.map((r) => `<th>${r.name}<br><span class="mono muted">${r.symbol}</span></th>`).join("");
    const metricRows = [
      ["最新价", (r) => fmtNum(r.price, 2)],
      ["综合因子评分", (r) => `<strong>${fmtNum(r.composite_score, 1)}</strong>`],
      ["动量 / 质量 / 估值", (r) => `${r.category_scores.momentum} / ${r.category_scores.quality} / ${r.category_scores.valuation}`],
      ["成长 / 低波 / 流动性", (r) => `${r.category_scores.growth} / ${r.category_scores.volatility} / ${r.category_scores.liquidity}`],
      ["当前趋势", (r) => r.trend_label],
      ["120日Beta", (r) => fmtNum(r.beta_120, 2)],
      ["60日年化波动", (r) => `${fmtNum(r.vol_60d_pct, 1)}%`],
      ["60日残差动量", (r) => fmtPct(r.resid_mom_60d_pct)],
      ["主要风险", (r) => r.key_risk],
    ].map(([label, fn]) => `<tr><td><strong>${label}</strong></td>${items.map((r) => `<td>${fn(r)}</td>`).join("")}</tr>`).join("");

    cmpBox.classList.remove("hidden");
    cmpBox.innerHTML = `
      <div class="panel-header">
        <div class="panel-title">股票横向对比（已选 ${items.length} 只）</div>
        <button class="btn btn-ghost btn-xs" id="btn-close-cmp">收起</button>
      </div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>对比维度</th>${cols}</tr></thead><tbody>${metricRows}</tbody></table></div>
    `;
    document.getElementById("btn-close-cmp").onclick = () => cmpBox.classList.add("hidden");
  };

  document.getElementById("btn-build-portfolio").onclick = () => {
    if (state.scannerSelectedSymbols.length < 2) {
      if (state.scannerCache?.results?.length >= 4) {
        state.scannerSelectedSymbols = state.scannerCache.results.slice(0, 4).map((r) => r.symbol);
        showToast("已自动选取排名前4只股票进入多股组合优化");
      } else {
        return showToast("请先勾选至少2只股票");
      }
    }
    navigate("trade_plan");
  };

  if (state.scannerCache && state.scannerCache.market === preset.market && !state.scannerPreset) {
    renderTable(state.scannerCache);
  } else {
    state.scannerPreset = null;
    executeScan();
  }
}
