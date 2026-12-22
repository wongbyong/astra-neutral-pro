// Secondary Sub-pages: Historical Walk-Forward Validation (Sec 25), Methodology & Open-Source Audit (Sec 03), Data Sources (Sec 04)

import { api } from "../api.js";
import { disposeAllCharts, renderEChart } from "../charts.js";
import { colorClass, fmtNum, fmtPct, state, statusBadgeClass } from "../state.js";

export async function renderValidationView(container) {
  disposeAllCharts();
  const mkt = state.market || "CN";
  container.innerHTML = `
    <div class="stack">
      <div class="panel row-between">
        <div>
          <div class="panel-title">策略必要历史验证（严格非重叠 Walk-Forward 样本外检验）</div>
          <div class="panel-sub">验证因子预测力(OOS RankIC)、高分组vs低分组超额差、Beta对冲降波/降回撤效果、扣费净值与历史失败样本。</div>
        </div>
        <div class="row-gap">
          <select id="val-mkt" class="form-select">
            <option value="CN" ${mkt === "CN" ? "selected" : ""}>中国A股核心池 (CN)</option>
            <option value="US" ${mkt === "US" ? "selected" : ""}>美股核心池 (US)</option>
          </select>
          <button class="btn btn-primary btn-sm" id="btn-run-val">运行实盘历史验证</button>
        </div>
      </div>
      <div id="val-output"><div class="loading-block"><div class="spinner"></div>正在拉取历史日线并执行扣费后滚动样本外验证...</div></div>
    </div>
  `;

  async function runVal() {
    const out = document.getElementById("val-output");
    const m = document.getElementById("val-mkt").value;
    out.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在运行 ${m} 市场无未来泄漏历史验证（约5-10秒）...</div>`;
    try {
      const res = await api.backtest(m, 20);
      if (res.status !== "OK") {
        out.innerHTML = `<div class="alert-box alert-warn">${res.message}</div>`;
        return;
      }
      const mt = res.metrics;
      const failRows = (res.failed_samples || []).map((f) => `
        <tr>
          <td class="mono">${f.start_date} ~ ${f.end_date}</td>
          <td>${f.regime}</td>
          <td class="num neg"><strong>${fmtPct(f.hedged_net_pct)}</strong></td>
          <td class="num ${colorClass(f.unhedged_net_pct)}">${fmtPct(f.unhedged_net_pct)}</td>
          <td class="num ${colorClass(f.benchmark_pct)}">${fmtPct(f.benchmark_pct)}</td>
          <td class="num">${fmtNum(f.rank_ic, 3)}</td>
          <td class="mono">${f.top_bucket.join(", ")}</td>
        </tr>`).join("");

      const regRows = Object.entries(res.regime_breakdown || {}).map(([k, v]) => `
        <tr>
          <td><strong>${k}</strong></td>
          <td class="num">${v.periods}</td>
          <td class="num ${colorClass(v.avg_unhedged_pct)}">${fmtPct(v.avg_unhedged_pct)}</td>
          <td class="num ${colorClass(v.avg_hedged_pct)}"><strong>${fmtPct(v.avg_hedged_pct)}</strong></td>
          <td class="num ${colorClass(v.avg_benchmark_pct)}">${fmtPct(v.avg_benchmark_pct)}</td>
        </tr>`).join("");

      out.innerHTML = `
        <div class="stack">
          <div class="alert-box ${res.validation_passed ? "alert-ok" : "alert-warn"}">
            <strong>验证结论：</strong>${res.validation_verdict}（覆盖区间：${res.date_range}｜标的数：${res.universe_size}｜双边费率假设：${res.transaction_cost_assumed_bps} bps）
          </div>
          <div class="grid-4">
            <div class="kpi-card"><div class="kpi-label">Beta对冲后累计收益(扣费)</div><div class="kpi-val mono ${colorClass(mt.beta_hedged_top_tier.total_return_pct)}">${fmtPct(mt.beta_hedged_top_tier.total_return_pct)}</div><div class="kpi-sub">Sharpe ${mt.beta_hedged_top_tier.sharpe_ratio} | 回撤 ${mt.beta_hedged_top_tier.max_drawdown_pct}%</div></div>
            <div class="kpi-card"><div class="kpi-label">不对冲多头累计收益(扣费)</div><div class="kpi-val mono ${colorClass(mt.unhedged_top_tier.total_return_pct)}">${fmtPct(mt.unhedged_top_tier.total_return_pct)}</div><div class="kpi-sub">Sharpe ${mt.unhedged_top_tier.sharpe_ratio} | 回撤 ${mt.unhedged_top_tier.max_drawdown_pct}%</div></div>
            <div class="kpi-card"><div class="kpi-label">样本外均值 RankIC / ICIR</div><div class="kpi-val mono accent">${fmtNum(mt.mean_oos_rank_ic, 3)} / ${fmtNum(mt.ic_ir, 2)}</div><div class="kpi-sub">高分组-低分组总差值 ${fmtPct(mt.high_minus_low_total_spread_pct)}</div></div>
            <div class="kpi-card"><div class="kpi-label">对冲后平均实现 Beta</div><div class="kpi-val mono">${fmtNum(mt.avg_realized_hedged_beta, 3)}</div><div class="kpi-sub">基准 ${res.benchmark} 同期 ${fmtPct(mt.benchmark.total_return_pct)}</div></div>
          </div>

          <div class="panel">
            <div class="panel-header"><div class="panel-title">扣费净值曲线对比（Beta对冲 vs 不对冲 vs 基准 vs 低分组）</div></div>
            <div id="val-curve-chart" class="chart-box"></div>
          </div>

          <div class="grid-2">
            <div class="panel">
              <div class="panel-header"><div class="panel-title">不同市场环境分期表现</div></div>
              <div class="table-wrap"><table class="data-table">
                <thead><tr><th>市场环境</th><th class="num">期数</th><th class="num">不对冲均期收益</th><th class="num">Beta对冲均期收益</th><th class="num">基准均期收益</th></tr></thead>
                <tbody>${regRows}</tbody>
              </table></div>
            </div>
            <div class="panel">
              <div class="panel-header"><div class="panel-title">偏差控制与模型局限性披露</div></div>
              <ul style="margin-left:16px;font-size:12px;color:var(--text-secondary);display:grid;gap:6px;">
                ${res.bias_controls.map((b) => `<li>${b}</li>`).join("")}
              </ul>
            </div>
          </div>

          <div class="panel">
            <div class="panel-header"><div class="panel-title">历史最差失败样本（Failed Samples 透明披露）</div></div>
            <div class="table-wrap"><table class="data-table">
              <thead><tr><th>持有窗口</th><th>环境</th><th class="num">对冲净收益</th><th class="num">不对冲净收益</th><th class="num">基准收益</th><th class="num">当期RankIC</th><th>当期高分组合</th></tr></thead>
              <tbody>${failRows}</tbody>
            </table></div>
          </div>
        </div>
      `;

      renderEChart("val-curve-chart", {
        tooltip: { trigger: "axis" },
        legend: { textStyle: { color: "#94a3b8" }, top: 0 },
        grid: { left: 50, right: 20, top: 36, bottom: 26 },
        xAxis: { type: "category", data: res.equity_curve.map((e) => e.date) },
        yAxis: { type: "value", scale: true, splitLine: { lineStyle: { color: "#1e2d47" } } },
        series: [
          { name: "Beta对冲净值(扣费)", type: "line", data: res.equity_curve.map((e) => e.hedged_nav), lineStyle: { color: "#38bdf8", width: 2.5 } },
          { name: "不对冲高分组(扣费)", type: "line", data: res.equity_curve.map((e) => e.unhedged_nav), lineStyle: { color: "#10b981", width: 1.8 } },
          { name: `基准(${res.benchmark})`, type: "line", data: res.equity_curve.map((e) => e.benchmark_nav), lineStyle: { color: "#f59e0b", type: "dashed" } },
          { name: "低分组对照", type: "line", data: res.equity_curve.map((e) => e.bottom_nav), lineStyle: { color: "#ef4444", width: 1.2 } },
        ],
      });
    } catch (err) {
      out.innerHTML = `<div class="alert-box alert-err">${err.message}</div>`;
    }
  }

  document.getElementById("btn-run-val").onclick = runVal;
  runVal();
}

export async function renderMethodologyAndDataView(container, mode = "methodology") {
  disposeAllCharts();
  container.innerHTML = `<div class="loading-block"><div class="spinner"></div>正在加载开源集成审计报告与数据源状态...</div>`;
  try {
    const res = await api.dataSources();
    const s = res.sources;

    if (mode === "data_sources") {
      const connRows = s.connected_free_sources.map((x) => `
        <tr><td><strong>${x.name}</strong></td><td>${x.markets.join(", ")}</td><td>${x.type}</td><td><span class="badge badge-green">${x.status}</span></td></tr>`).join("");
      const optRows = s.optional_api_key_sources.map((x) => `
        <tr><td><strong>${x.name}</strong></td><td class="mono">${x.env_var}</td><td>${x.benefit}</td><td><span class="badge ${x.status === "CONFIGURED" ? "badge-green" : "badge-amber"}">${x.status}</span></td></tr>`).join("");

      const shRows = Object.values(s.service_health?.services || {}).map((sv) => `
        <tr><td><strong>${sv.name}</strong></td><td><span class="badge ${statusBadgeClass(sv.status)}">${sv.status}</span></td><td class="mono">${sv.source || "--"}</td><td class="num mono">${sv.latency_ms != null ? sv.latency_ms + "ms" : "--"}</td><td class="mono muted">${sv.last_success_at || "--"}</td><td>${sv.detail}</td></tr>`).join("");

      container.innerHTML = `
        <div class="stack">
          <div class="panel">
            <div class="panel-header"><div class="panel-title">分市场 / 分模块实时服务健康状态（P0-02）</div><span class="badge ${statusBadgeClass(s.service_health?.overall_status)}">${s.service_health?.overall_status || "--"}</span></div>
            <div class="table-wrap"><table class="data-table"><thead><tr><th>子服务</th><th>当前状态</th><th>最近数据源</th><th class="num">响应耗时</th><th>最后成功时间</th><th>诊断详情</th></tr></thead><tbody>${shRows}</tbody></table></div>
          </div>
          <div class="panel">
            <div class="panel-header"><div class="panel-title">已接通的真实免费数据源（零造假降级机制）</div></div>
            <div class="table-wrap"><table class="data-table"><thead><tr><th>数据源</th><th>覆盖市场</th><th>数据类型</th><th>状态</th></tr></thead><tbody>${connRows}</tbody></table></div>
          </div>
          <div class="panel">
            <div class="panel-header"><div class="panel-title">可选扩展商业/授权数据源（遵循“未经允许绝不付费”原则）</div></div>
            <div class="table-wrap"><table class="data-table"><thead><tr><th>供应商</th><th>环境变量配置</th><th>增强能力</th><th>当前状态</th></tr></thead><tbody>${optRows}</tbody></table></div>
          </div>
          <div class="panel">
            <div class="panel-header"><div class="panel-title">当前数据与实盘限制透明披露</div></div>
            <ul style="margin-left:16px;font-size:12.5px;color:var(--text-secondary);display:grid;gap:6px;">
              ${s.limitations.map((l) => `<li>${l}</li>`).join("")}
            </ul>
          </div>
        </div>`;
    } else {
      container.innerHTML = `
        <div class="panel stack">
          <div class="panel-header"><div class="panel-title">量化方法论与 GitHub 开源项目合规集成审计（Section 03）</div></div>
          <pre style="white-space:pre-wrap;font-family:var(--font-sans);font-size:12.5px;color:var(--text-secondary);line-height:1.7;">${res.open_source_audit_md}</pre>
        </div>`;
    }
  } catch (err) {
    container.innerHTML = `<div class="alert-box alert-err">${err.message}</div>`;
  }
}
