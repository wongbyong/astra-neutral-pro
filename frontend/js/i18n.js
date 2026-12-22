// Bilingual CN/EN dictionary + plain-Chinese financial indicator explanations (Section 27)

export const DICT = {
  zh: {
    subtitle: "AI多市场量化交易与Beta对冲决策终端",
    analyze_btn: "深度分析",
    ai_copilot: "AI操盘助手",
    nav_today: "今日交易",
    nav_scanner: "AI选股",
    nav_stock: "个股分析",
    nav_plan: "交易方案",
    nav_hedge: "Beta对冲",
    nav_portfolio: "我的持仓",
    nav_risk: "风险监控",
    nav_review: "收盘复盘",
    nav_validation: "历史验证",
    nav_methodology: "方法论与开源审计",
    nav_data: "数据与接口说明",
  },
  en: {
    subtitle: "AI Multi-Market Quant Trading & Beta-Neutral Terminal",
    analyze_btn: "Analyze",
    ai_copilot: "AI Copilot",
    nav_today: "Today Desk",
    nav_scanner: "AI Scanner",
    nav_stock: "Stock Detail",
    nav_plan: "Trade Plans",
    nav_hedge: "Beta Hedge",
    nav_portfolio: "My Portfolio",
    nav_risk: "Risk Monitor",
    nav_review: "Daily Review",
    nav_validation: "Backtest Validation",
    nav_methodology: "Methodology & Audit",
    nav_data: "Data Sources",
  },
};

export const METRIC_TIPS = {
  beta: "Beta衡量股票相对基准指数的系统性弹性。Beta=1.2表示大盘涨跌1%时，该股历史上平均同向波动约1.2%。",
  r2: "回归决定系数R²衡量基准指数能解释该股票波动的比例。R²越高，用该指数期货/ETF对冲的效果通常越稳定。",
  residual_mom: "残差动量=剔除大盘Beta影响后的个股纯粹超额收益动量，是市场中性策略衡量相对强弱的核心指标。",
  factor_score: "0-100分位评分表示在当前横截面股票池中的相对排位（已做去极值、行业/市值中性化与共线性降权），不代表股票上涨概率。",
  oos_ic: "样本外RankIC是模型预测排序与未来真实超额收益排序的Spearman相关系数，严格使用滚动防泄漏检验。",
  basis: "基差 = 股指期货价格 - 现货指数价格。负值为贴水（做空期货需承担贴水收敛成本），正值为升水。",
  coint: "Engle-Granger协整p值<0.05表示两只股票价差在统计上存在长期均衡关系；注意高相关性不等于价差必然回归。",
  nav_beta: "组合NAV Beta = 组合净名义Beta敞口 ÷ 账户总净值，用于统一口径衡量整体净值面临的系统性市场风险。",
};

export function tip(key) {
  const txt = METRIC_TIPS[key] || "";
  return txt ? `<span class="tip" data-tip="${txt.replace(/"/g, "&quot;")}">?</span>` : "";
}
