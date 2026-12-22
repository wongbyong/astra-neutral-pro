# ASTRA NEUTRAL PRO — 开源项目调研与合规集成评估报告

在正式集成第三方开源组件与金融数据接口前，本项目按照许可证合规性、维护状态、接口稳定性、Python 3.13 / 跨平台兼容性及数据使用授权进行了逐项审查。原则：**只集成真正匹配量化计算需求且安全可控的库，不盲目堆砌，不将开源项目简单换皮。**

| 项目 | GitHub 仓库 | 许可证 | 维护状态 | 本项目集成决策 | 实际用途与替代说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **AKShare** | `akfamily/akshare` | MIT | 活跃（高频更新） | **直接集成** | A股日K/估值/指数/中金所股指期货（IF/IH/IC/IM）实时与历史数据主适配器；附带新浪/东财直连HTTP回退与严格失败告警（不造假）。*注：AKShare 封装公开财经数据源，仅适用于个人研究与辅助决策，商业分发需另购交易所授权。* |
| **yfinance** | `ranaroussi/yfinance` | Apache-2.0 | 活跃 | **直接集成** | 美股个股、SPY/QQQ/IWM及行业ETF历史K线、基本面、盘前盘后参考行情主适配器，配合 Yahoo Chart / Stooq 回退。 |
| **Statsmodels** | `statsmodels/statsmodels` | BSD-3-Clause | 成熟稳定 | **直接集成** | 核心计量引擎：OLS 滚动 Beta（60/120/252日）、置信区间、`R²`、残差动量回归、美股配对交易 Engle-Granger 协整检验（`coint`）与 ADF 平稳性检验。 |
| **CVXPY** | `cvxpy/cvxpy` | Apache-2.0 | 活跃 | **直接集成** | 组合权重优化引擎：最小方差、风险收益联合优化、单股/行业上限、总敞口、目标 Beta 及换手率约束；不可行时精确返回求解状态与约束冲突诊断。 |
| **LightGBM** | `microsoft/LightGBM` | MIT | 活跃 | **直接集成** | 第二阶段横截面超额收益预测模型，配合严格时间切分与 Purged Walk-Forward 样本外滚动验证；仅在 OOS 达标时启用概率/区间展示。 |
| **Lightweight Charts** | `tradingview/lightweight-charts` | Apache-2.0（需保留版权声明） | 活跃 | **直接集成（前端）** | 高性能金融 K 线、成交量、均线（MA5/20/60/120）与关键触发区间交互图表（已按协议保留 TradingView Attribution）。 |
| **Apache ECharts** | `apache/echarts` | Apache-2.0 | 活跃 | **直接集成（前端）** | 因子分布、滚动 Beta 趋势、组合行业敞口、压力测试热力矩阵、配对价差 Z-score 及每日盈亏归因瀑布图。 |
| **DuckDB** | `duckdb/duckdb` | MIT | 活跃 | **直接集成** | 本地列式缓存与增量行情存储（日线OHLCV、期货快照、模型验证缓存），搭配 SQLite/DuckDB 持久化私有持仓与交易计划。 |
| **TA-Lib** | `TA-Lib/ta-lib-python` | BSD-3-Clause | 稳定 | **按公式自研向量化替代** | `ta-lib-python` 依赖底层 C 库编译，在 Windows / Python 3.13 及轻量云容器部署中易产生编译失败。本项目采用与 TA-Lib 完全一致的标准数值定义（Wilder RSI、EMA MACD、True Range ATR、20日布林带）基于 NumPy/Pandas 精确向量化实现，并附单元测试对齐。 |
| **Microsoft Qlib** | `microsoft/qlib` | MIT | 活跃 | **架构借鉴，未重装全量框架** | Qlib 依赖偏重（固定历史版本依赖链与本地二进制数据目录），不利于轻量化实时在线终端。本项目吸收其 Alpha158 因子正交化、截面标准化与防泄漏 Walk-Forward 验证范式，构建自研可解释多因子与预测引擎。 |
| **Riskfolio-Lib** | `dcajasn/Riskfolio-Lib` | BSD-3-Clause | 活跃 | **核心风险模型自研 + CVXPY** | Riskfolio-Lib 依赖大量重型可选包（如特定版本 SciPy/CVXPY/Pybind）。本项目直接使用 CVXPY + SciPy + NumPy 实现风险预算（Risk Parity）、最小方差、CVaR/下行波动与因子归因，保持计算透明度与极速响应。 |
| **Alpaca SDK (`alpaca-py`)** | `alpacahq/alpaca-py` | Apache-2.0 | 活跃 | **可选环境变量适配器（未强制收费）** | 本项目不执行真实下单，仅在用户主动配置 `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` 后用于增强美股实时快照与可借券标志查询；无密钥时无缝降级至 yfinance + 明确标注借券状态待确认。 |
| **SEC EDGAR CompanyFacts** | `data.sec.gov/api/xbrl` | 美国证监会公开数据 | 官方长期维护 | **直接集成** | 美股经审计 10-K/10-Q 官方 XBRL 财报核心指标（营收、毛利、净利、股东权益、总资产、经营现金流、资本开支、股本），用于计算真实 PE/PB/PS/ROE/ROA/毛利率/增速与自由现金流收益率，明确标注财报期间，无 API Key 且云端不限流。 |
| **Tushare Pro / 中金所官方接口** | `tushare.pro` / `cffex.com.cn` | 商业/分级授权 | 官方维护 | **可选配置接入（需用户自有 Token）** | 遵循“未经允许不注册付费账号”原则：代码预留 `TUSHARE_TOKEN` 标准适配器接口，填入后自动启用更全面的 A 股复权、财务三表及指数成分数据；中金所合约规则（IF/IH/IC/IM 乘数、交割日“到期月份第三个周五”、保证金参考）严格按中金所公开合约标准内置并结合实时行情报价计算。 |
