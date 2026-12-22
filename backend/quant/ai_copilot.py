"""Section 24: Tool-Wired AI Trading Copilot.

Directly invokes real backend quantitative engines (DataHub, Trade Plan, Scanner,
Beta Engine, CFFEX Hedging, US Hedging, Portfolio Vault, Risk Alerts).
Never fabricates prices, never replaces math engines, always returns exact data
timestamps and clickable deep-links with pre-filled parameters.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from backend.config import CN_SCAN_UNIVERSE, US_SCAN_UNIVERSE
from backend.data_hub.hub import data_hub
from backend.quant.market_regime import evaluate_market_regime
from backend.quant.portfolio_tracker import evaluate_live_portfolio
from backend.quant.scanner import scan_market_opportunities
from backend.quant.trade_plan import generate_full_stock_decision_and_plans

CN_NAME_MAP = {u["name"]: u["code"] for u in CN_SCAN_UNIVERSE}
CN_ALIASES = {
    "茅台": "600519", "贵州茅台": "600519",
    "宁德": "300750", "宁德时代": "300750",
    "平安": "601318", "中国平安": "601318",
    "招行": "600036", "招商银行": "600036",
    "五粮液": "000858", "比亚迪": "002594",
    "美的": "000333", "长江电力": "600900",
    "紫金": "601899", "恒瑞": "600276",
    "立讯": "002475", "中际旭创": "300308",
    "北方华创": "002371", "中芯国际": "688981",
    "东方财富": "300059", "中信证券": "600030",
    "神华": "601088", "寒武纪": "688256",
    "英伟达": "NVDA", "苹果": "AAPL", "微软": "MSFT",
    "特斯拉": "TSLA", "亚马逊": "AMZN", "谷歌": "GOOGL",
    "博通": "AVGO", "台积电": "TSM", "礼来": "LLY",
}
US_TICKERS = {u["code"] for u in US_SCAN_UNIVERSE} | {"SPY", "QQQ", "IWM", "XLK", "XLF", "XLV", "XLE", "SMH", "BABA", "PDD"}


def _extract_amount(text: str) -> Optional[float]:
    # Match Chinese "20万", "20万元", "15.5万"
    m = re.search(r"(\d+(?:\.\d+)?)\s*万", text)
    if m:
        return float(m.group(1)) * 10_000.0
    # Match "$50000", "50000美元", "200000元"
    m2 = re.search(r"(?:\$|USD|¥|RMB)?\s*(\d{4,9}(?:\.\d+)?)\s*(?:美元|元|块|USD|CNY)?", text, re.I)
    if m2:
        val = float(m2.group(1))
        # Avoid mistaking a 6-digit stock code for an amount!
        raw_num = m2.group(1)
        if len(raw_num) == 6 and raw_num.startswith(("60", "00", "30", "68")):
            return None
        return val
    return None


def _extract_horizon(text: str) -> int:
    m = re.search(r"(\d{1,3})\s*(?:个交易日|交易日|天|日)", text)
    if m:
        val = int(m.group(1))
        if val <= 10:
            return 5
        if val <= 40:
            return 20
        return 60
    return 20


def _extract_symbol(text: str) -> Optional[Dict[str, str]]:
    # 1. Explicit 6-digit A-share code
    m_cn = re.search(r"(?<!\d)(60\d{4}|00\d{4}|30\d{4}|688\d{3}|689\d{3})(?!\d)", text)
    if m_cn:
        return {"symbol": m_cn.group(1), "market": "CN"}
    # 2. Chinese aliases / names
    for alias, code in {**CN_NAME_MAP, **CN_ALIASES}.items():
        if alias in text:
            mkt = "CN" if code.isdigit() else "US"
            return {"symbol": code, "market": mkt}
    # 3. Uppercase US tickers
    for tok in re.findall(r"\b([A-Z]{2,5})\b", text.upper()):
        if tok in US_TICKERS and tok not in ("IF", "IH", "IC", "IM", "BETA", "ETF", "CNY", "USD", "AI", "PE", "PB"):
            return {"symbol": tok, "market": "US"}
    return None


def run_ai_copilot(
    message: str,
    user_id: Optional[int] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute natural-language trading query by calling real quantitative backend tools."""
    ctx = context or {}
    text = message.strip()
    low = text.lower()
    amount = _extract_amount(text)
    horizon = _extract_horizon(text)
    sym_hit = _extract_symbol(text)

    tools_called: List[str] = []
    actions: List[Dict[str, Any]] = []
    data_payload: Dict[str, Any] = {}

    # Intent 1: Compare IC vs IM (small/mid-cap CN futures comparison)
    if ("ic" in low and "im" in low) or ("小盘" in text and ("对冲" in text or "期货" in text)):
        tools_called.extend(["data_hub.get_cffex_futures", "market_regime.evaluate_market_regime"])
        fut = data_hub.get_cffex_futures()
        reg = evaluate_market_regime("CN")
        ic = fut["products"].get("IC", {})
        im = fut["products"].get("IM", {})
        ic_dom = ic.get("dominant_contract") or {}
        im_dom = im.get("dominant_contract") or {}

        reply = (
            f"### IC（中证500）vs IM（中证1000）实盘对比测算（数据日期：{fut.get('market_date')}）\n\n"
            f"针对偏中小盘股票组合，两类合约核心参数对比如下：\n"
            f"- **IC 主力合约 {ic_dom.get('contract_code', 'N/A')}**：最新价 `{ic_dom.get('price')}`，合约乘数 `200`，单手名义价值 **¥{ic_dom.get('contract_notional', 0):,.0f}**，期货公司参考保证金(15%) **¥{ic_dom.get('margin_per_lot_broker', 0):,.0f}/手**，基差率 `{ic_dom.get('basis_pct')}%`（年化 `{ic_dom.get('annualized_basis_pct')}%`），持仓量 `{ic_dom.get('open_interest')}`，距到期 `{ic_dom.get('days_to_expiry')}` 天。\n"
            f"- **IM 主力合约 {im_dom.get('contract_code', 'N/A')}**：最新价 `{im_dom.get('price')}`，合约乘数 `200`，单手名义价值 **¥{im_dom.get('contract_notional', 0):,.0f}**，期货公司参考保证金(16%) **¥{im_dom.get('margin_per_lot_broker', 0):,.0f}/手**，基差率 `{im_dom.get('basis_pct')}%`（年化 `{im_dom.get('annualized_basis_pct')}%`），持仓量 `{im_dom.get('open_interest')}`，距到期 `{im_dom.get('days_to_expiry')}` 天。\n\n"
            f"**实操选型建议**：\n"
            f"1. 当前A股市场环境为「{reg['regime']}」，大小盘风格：{reg['style_analysis']['label']}。\n"
            f"2. 若组合成分偏市值100亿以下小微盘/科创弹性标的，**IM** 对风格残余风险的覆盖通常优于 IC，但需留意 IM 贴水年化成本与更高保证金波动。\n"
            f"3. 若组合偏中盘均衡（150亿-500亿）且希望控制贴水损耗，**IC** 通常更平稳；大资金也可在「Beta对冲」页启用基于协方差矩阵的 IC+IM 组合手数搜索。"
        )
        actions.append({"label": "打开 Beta 对冲工作台比较 IF/IH/IC/IM", "view": "beta_hedge", "params": {"market": "CN"}})
        data_payload = {"IC": ic_dom, "IM": im_dom, "provenance": fut.get("provenance")}
        return {"reply": reply, "tools_called": tools_called, "actions": actions, "data": data_payload}

    # Intent 2: Portfolio risk / incremental Beta query (when user asks about "我的持仓", "再买入X万", "哪部分持仓风险")
    if any(k in text for k in ("我的持仓", "整体beta", "组合beta", "哪部分持仓", "风险监控", "调仓", "复盘")) and not (sym_hit and "看好" in text):
        if user_id:
            tools_called.append("portfolio_tracker.evaluate_live_portfolio")
            pf = evaluate_live_portfolio(user_id)
            cny = pf["books"]["CNY"]
            usd = pf["books"]["USD"]
            add_amt = amount or 0.0
            extra_beta_line = ""
            if add_amt > 0:
                est_new_beta = (cny["nominal_beta_exposure"] + add_amt * 1.05) / max(1.0, cny["nav"])
                extra_beta_line = (
                    f"\n- **新增买入 ¥{add_amt:,.0f} 测算（假设个股Beta≈1.05）**：人民币组合 NAV Beta 将从 `{cny['nav_beta']:+.3f}` 变动至 **`{est_new_beta:+.3f}`**（名义Beta敞口增加约 ¥{add_amt*1.05:,.0f}）。"
                )
            alerts_txt = "\n".join([f"  - [{a['severity']}] **{a['category']}**：{a['what']} → {a['action']}" for a in pf["risk_alerts"][:4]]) or "  - 暂未触发高优先级风险告警。"
            reply = (
                f"### 个人真实持仓与风险诊断（实时估值）\n\n"
                f"- **人民币账本**：净值 ¥{cny['nav']:,.0f}｜多头市值 ¥{cny['long_equity_value']:,.0f}｜期货空头名义敞口 ¥{cny['futures_notional_exposure']:,.0f}｜已用保证金 ¥{cny['futures_margin_used']:,.0f}｜当前 NAV Beta **`{cny['nav_beta']:+.3f}`**（目标 `{cny['target_beta']:+.2f}`）。\n"
                f"- **美元账本**：净值 ${usd['nav']:,.0f}｜当前 NAV Beta **`{usd['nav_beta']:+.3f}`**。"
                f"{extra_beta_line}\n\n"
                f"**需优先重新计算风险的项目**：\n{alerts_txt}"
            )
            actions.append({"label": "进入我的持仓与动态配平", "view": "portfolio", "params": {}})
            actions.append({"label": "进入风险监控与压力测试", "view": "risk_monitor", "params": {}})
            return {"reply": reply, "tools_called": tools_called, "actions": actions, "data": {"books": pf["books"], "alerts": pf["risk_alerts"]}}
        else:
            reply = "个人持仓受私有账户保护，请先在「我的持仓」页面登录您的私人账户，登录后我可以直接读取您的真实持仓并测算增量 Beta 与风险告警。"
            actions.append({"label": "前往登录私人持仓账户", "view": "portfolio", "params": {}})
            return {"reply": reply, "tools_called": [], "actions": actions, "data": {}}

    # Intent 3: Mode B Stock Discovery / Scanner ("找", "选股", "强势", "扫描", "推荐")
    if any(k in text for k in ("找", "选股", "扫描", "值得关注", "强势的股票", "机会", "find", "scan")) and not sym_hit:
        mkt = "US" if any(k in low for k in ("美股", "美国", "us", "nasdaq", "spy")) else "CN"
        strat = "strong_momentum" if "强势" in text or "动量" in text else (
            "value_reversion" if "低估" in text or "价值" in text else (
                "quality_growth" if "成长" in text else "beta_neutral_alpha"
            )
        )
        tools_called.append("scanner.scan_market_opportunities")
        res = scan_market_opportunities(market=mkt, strategy=strat, horizon_days=horizon, limit=6, fast_mode=True)
        top_lines = []
        for r in res.get("results", [])[:5]:
            top_lines.append(
                f"| #{r['rank']} | **{r['name']} ({r['symbol']})** | {r['price']} | **{r['composite_score']}** | {r['trend_label']} | Beta {r['beta_120']} | {r['key_risk']} |"
            )
        table = "\n".join(top_lines)
        reply = (
            f"### {mkt} 市场「{res['strategy_name']}」实盘扫描结果（周期：{horizon}日｜当前环境：{res['regime']}）\n\n"
            f"共扫描 `{res['scanned_count']}` 只核心流动标的，经过去极值、行业/市值中性化与共线性降权后，排名前5的候选研究标的：\n\n"
            f"| 排名 | 标的 | 现价 | 因子分(0-100) | 趋势状态 | 120日Beta | 主要风险 |\n"
            f"|---|---|---|---|---|---|---|\n"
            f"{table}\n\n"
            f"> *注：0-100分为截面相对分位评分，不代表上涨概率；点击下方按钮可直接一键生成交易与对冲方案。*"
        )
        actions.append({"label": f"在 AI选股页 查看完整 {mkt} 扫描结果", "view": "scanner", "params": {"market": mkt, "strategy": strat, "horizon": horizon}})
        if res.get("results"):
            top1 = res["results"][0]
            actions.append({
                "label": f"一键分析榜首 {top1['name']} ({top1['symbol']}) 并生成对冲方案",
                "view": "stock_detail",
                "params": {"symbol": top1["symbol"], "market": mkt, "horizon": horizon},
            })
        return {"reply": reply, "tools_called": tools_called, "actions": actions, "data": {"top_results": res.get("results", [])[:5]}}

    # Intent 4: Mode A Single Stock Analysis + Hedging ("我看好XX股票，准备投入20万元，帮我看看走势和因子，并计算怎么对冲")
    if sym_hit or ctx.get("symbol"):
        sym = sym_hit["symbol"] if sym_hit else str(ctx["symbol"])
        mkt = sym_hit["market"] if sym_hit else str(ctx.get("market", "CN"))
        planned = amount or float(ctx.get("planned_amount") or (250_000 if mkt == "CN" else 50_000))
        total_cap = max(planned * 3.0, float(ctx.get("total_capital") or (1_000_000 if mkt == "CN" else 200_000)))
        avail_margin = float(ctx.get("available_margin") or (total_cap * 0.30))

        tools_called.append("trade_plan.generate_full_stock_decision_and_plans")
        plan = generate_full_stock_decision_and_plans(
            raw_symbol=sym,
            market_hint=mkt,
            total_capital=total_cap,
            planned_amount=planned,
            horizon_days=horizon,
            available_margin=avail_margin,
        )
        q = plan["quote"]
        tr = plan["trend"]
        fac = plan["factors"]
        bm = plan["beta_matrix"]
        p_c = plan["plans"][2]
        cur_sym = "¥" if plan["currency"] == "CNY" else "$"
        hedge_note = (
            f"推荐对冲工具 **{p_c['hedge_leg']['instrument_code']}**（{p_c['hedge_leg']['action_summary']}｜状态：**{p_c['trade_status']}**），对冲后统一基准 `{plan['unified_benchmark']}` NAV Beta = **`{p_c['risk_metrics']['post_hedge_nav_beta']:+.4f}`**，纯市场-10%损益 `{cur_sym}{p_c['risk_metrics']['pure_market_down_10pct_pnl']:,.0f}`。"
            if p_c["feasible"]
            else f"⚠️ **{p_c['infeasible_reason']}**（状态：{p_c['trade_status']}；系统已提供备选方案，不强迫对冲）。"
        )
        tech_notice_line = f"\n- **数据覆盖警示**：{fac['technical_only_notice']}" if fac.get("technical_only_notice") else ""
        reply = (
            f"### {q.get('name', sym)} ({plan['symbol']}) 实盘决策与统一基准对冲测算\n"
            f"- **数据来源与时间**：`{plan['provenance']['source']}`｜`{plan['provenance']['quote_time']}`\n"
            f"- **最新价格**：**{cur_sym}{q['price']}**（日涨跌 `{q.get('change_pct', 0):+.2f}%`）｜观察结论：**【{plan['verdict']['label']}】**\n"
            f"- **趋势分析**：`{tr['classification']}`（RSI14={tr['indicators']['rsi14']}，60日残差动量={tr['relative_performance'].get('residual_momentum_60d_pct')}%，技术失效位 {cur_sym}{tr['key_levels']['invalidation_reference']}）\n"
            f"- **多因子分位**：**{fac['display_composite_score']}**（基本面覆盖 {fac['coverage_breakdown']['fundamental_coverage_pct']}%｜动量 {fac['categories']['momentum']['display_score']} / 质量 {fac['categories']['quality']['display_score']} / 估值 {fac['categories']['valuation']['display_score']} / 成长 {fac['categories']['growth']['display_score']}）{tech_notice_line}\n"
            f"- **统一基准 Beta**：对 `{plan['unified_benchmark']}` 的 {plan['beta_window']}日 OLS Beta = **`{bm['stock_beta_to_unified']:.3f}`**\n"
            f"- **仓位与对冲（计划投入 {cur_sym}{planned:,.0f}，周期 {horizon} 日）**：候选买入 `{plan['sizing']['candidate_shares']}` 股（{cur_sym}{plan['sizing']['candidate_amount']:,.0f}）。{hedge_note}\n"
            f"- **实证依据**：{plan['rationale_cn']['why_watch']}"
        )
        pre_params = {"symbol": plan["symbol"], "market": plan["market"], "planned_amount": planned, "total_capital": total_cap, "horizon": horizon}
        actions.append({"label": f"进入 {plan['symbol']} 个股深度决策页", "view": "stock_detail", "params": pre_params})
        actions.append({"label": "查看方案A/B/C完整对比并保存计划", "view": "trade_plan", "params": pre_params})
        actions.append({"label": "查看 Beta 对冲与压力测试明细", "view": "beta_hedge", "params": pre_params})
        return {"reply": reply, "tools_called": tools_called, "actions": actions, "data": {"symbol": plan["symbol"], "verdict": plan["verdict"], "plans": plan["plans"]}}

    # Fallback: Market Regime Briefing
    tools_called.extend(["market_regime.evaluate_market_regime(CN)", "market_regime.evaluate_market_regime(US)"])
    reg_cn = evaluate_market_regime("CN")
    reg_us = evaluate_market_regime("US")
    reply = (
        f"### ASTRA NEUTRAL PRO 实盘操盘助手已就绪\n\n"
        f"当前双市场实时环境快照：\n"
        f"- **A股市场**：`{reg_cn['regime']}`（风险偏好 {reg_cn['risk_appetite_score']}/100，沪深300 {reg_cn['indices']['000300']['last']}，近20日 {reg_cn['indices']['000300']['ret_20d']:+.2f}%）\n"
        f"- **美股市场**：`{reg_us['regime']}`（风险偏好 {reg_us['risk_appetite_score']}/100，SPY {reg_us['indices']['SPY']['last']}，近20日 {reg_us['indices']['SPY']['ret_20d']:+.2f}%）\n\n"
        f"您可以直接向我下达具体实操指令，例如：\n"
        f"1. *“我看好600519贵州茅台，准备投入30万元，帮我分析走势和因子并计算怎么对冲”*\n"
        f"2. *“帮我从A股中找未来20个交易日可能相对强势的股票”*\n"
        f"3. *“我的股票组合有较多小盘股，帮我比较IC和IM”*\n"
        f"4. *“帮我分析NVDA，准备投入50000美元，比较美股ETF和配对对冲”*"
    )
    actions.append({"label": "进入 AI选股扫描器", "view": "scanner", "params": {"market": "CN"}})
    actions.append({"label": "分析 600519 贵州茅台", "view": "stock_detail", "params": {"symbol": "600519", "market": "CN", "planned_amount": 300000}})
    return {"reply": reply, "tools_called": tools_called, "actions": actions, "data": {"CN": reg_cn["regime"], "US": reg_us["regime"]}}
