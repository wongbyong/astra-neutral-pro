# ASTRA NEUTRAL PRO
### AI-Powered Multi-Market Trading & Beta-Neutral Hedging Terminal

ASTRA NEUTRAL PRO 是一套面向真实投资者的日常量化决策与 Beta 中性对冲辅助终端，覆盖 **中国A股、中金所股指期货（IF/IH/IC/IM）、美国股票与美国ETF**。系统实现从「市场环境判断 → 机会发现/个股深度分析 → 8大类多因子中性化评分 → 5/20/60日防泄漏预测 → 仓位优化 → 整数手期货/ETF/配对对冲 → 交易候选方案对比 → 私人持仓动态配平 → 12维风险预警与压力测试 → 收盘盈亏归因复盘」的完整操作闭环。

> **合规声明**：本系统不连接真实交易下单权限，不自动执行订单，不构成投资建议或收益承诺。行情接口故障或数据过期时严格拒绝对外生成虚构行情与虚假交易结论。

---

## 核心功能闭环

1. **双模式首页入口（01 今日交易）**：
   - **Mode A（我已经有看好的股票）**：输入代码、资金、周期与已有持仓，一键跑通真实行情、趋势、多因子、多窗口 Beta、对冲比较与三套备选交易方案。
   - **Mode B（帮我寻找值得关注的股票）**：8大内置选股策略实时扫描 A股 / 美股核心流动池，支持横向比较并一键进入多股 CVXPY 组合优化与对冲。
2. **统一真实行情数据中心（无造假降级）**：
   - A股与指数：Tencent (`qt.gtimg.cn` / `web.ifzq.gtimg.cn` 前复权) + AKShare（东财/新浪财务与板块）+ 可选 Tushare Pro (`TUSHARE_TOKEN`)。
   - 中金所股指期货：Sina CFFEX 实盘接口，严格区分主力连续（仅研究参考）与**实际可交易月份合约（IF/IH/IC/IM）**，计算精确基差、年化基差、乘数（300/300/200/200）、保证金与交割倒计时。
   - 美股与ETF：Yahoo Finance v8 Chart + `yfinance` + Stooq 容灾回退 + 可选 Alpaca (`ALPACA_API_KEY` / `ALPACA_SECRET_KEY`) 借券资格校验；未接入券商融券接口时明确标注「借券可行性待确认」。
3. **量化计算核心（全部后端化）**：
   - **Statsmodels OLS**：60/120/252日滚动 Beta、95%置信区间、`R²`、样本外方差缩减检验、美股同行业配对 Engle-Granger 协整检验与价差 Z-Score。
   - **LightGBM + Ridge Purged Walk-Forward**：5/20/60日超额收益滚动验证（严格隔离重叠标签窗口防止未来泄漏）；样本外未达校准门槛时拒绝输出虚假上涨概率和目标价。
   - **CVXPY**：最小方差、风险收益联合优化、风险平价及单股/行业/保证金/换手率约束求解；约束冲突时明确报错诊断，绝不伪造权重。
   - **A股整数手期货对冲**：精确处理向下/向上/0手取整残余风险、扣除已有空头期货计算增量手数、多指数协方差组合搜索；资金不足时明确提示“当前资金规模下没有合适的整数手对冲方案”并给出替代思路。
4. **私人持仓与风控复盘**：
   - 独立账户登录保护（PBKDF2 密码哈希 + Token 会话），私人持仓绝不暴露在公开页面。
   - 人民币 / 美元独立记账 + 实盘 `USD/CNY` 汇率折算，明确区分期货保证金与名义敞口。
   - 待执行清单需用户手工确认成交后才入账；内置动态 Beta 配平、12维风险预警、15项理论与历史危机压力测试及收盘风险因子归因。

---

## 本地一键启动

```bash
python -m venv .venv
# Windows:
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

打开浏览器访问 `http://127.0.0.1:8000` 即可使用。

## 行情接口可选配置（环境变量）

默认开箱即用全部免费公开真实数据源；如需更全面的 A股三表数据或美股实时融券池状态，可按需配置环境变量（本系统绝不未经允许自动注册或付费）：

| 环境变量 | 说明 | 是否必需 |
| :--- | :--- | :--- |
| `TUSHARE_TOKEN` | Tushare Pro API Token（A股财务/复权增强） | 可选 |
| `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` | Alpaca Markets API（美股精确可做空/ETB状态查询） | 可选 |
| `ASTRA_DATA_DIR` | DuckDB 缓存与 SQLite 私有账本存储路径（默认 `./data`） | 可选 |

## 稳定 HTTPS 云端部署（Docker / Render / Cloud Run）

仓库已内置生产级 `Dockerfile` 与 `render.yaml`：
- **Render.com（免费 HTTPS Web Service）**：在 Render 控制台选择 **New → Blueprint**，直接关联本 GitHub 仓库即可基于 `render.yaml` 自动构建并获得永久稳定 `https://<your-app>.onrender.com` 网址。
- **Docker 任意云主机 / Google Cloud Run**：
  ```bash
  docker build -t astra-neutral-pro .
  docker run -p 8000:8000 -e PORT=8000 astra-neutral-pro
  ```

## 开源组件合规审计

详见 [OPEN_SOURCE_AUDIT.md](./OPEN_SOURCE_AUDIT.md)。
