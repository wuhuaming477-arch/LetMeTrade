# AI 自动合约交易（aibtc）

基于 OKX / Binance USDT-M 永续合约的 AI 自动交易系统：对账 → 快照 → AI 决策 → 风控校验 → 下单/平仓/反手 → 落账 → 邮件报告。
支持两种运行模式：**激进高频（aggressive）** 与 **平稳小时（steady）**，由 `.env` 的 `TRADING_MODE` 一个开关切换，邮件网页里会显示当前模式与全部生效参数。
支持**多币种并行持仓**：自动筛选高流动性、高波动的 USDT 永续合约，同时管理多个仓位。

## 目录结构

| 路径 | 用途 |
|---|---|
| `.env` | 交易所 / AI / SMTP 密钥与模式参数（**只放这里**） |
| `config.json` | 平稳模式参数、`aggressive` 覆盖段、品种与调度 |
| `aibtc/` | Python 包（engine / broker / prompt / memory 等） |
| `run_aggressive.cmd` | 激进模式定时任务入口（每 15 分钟） |
| `run_hourly.cmd` | 平稳模式定时任务入口（每小时，当前已禁用） |
| `run_weekly.cmd` | 周报任务入口 |
| `state/` | 持仓镜像、决策/成交/权益记录、当日风控状态 |
| `memory/` | 精简交易记忆：`principles*.md` / `patterns.md` / `evolution.md` / `evolution.json` / `lessons/` / `history/` |
| `outbox/` | 已渲染的 HTML 报告 |
| `logs/` | 运行日志 |

## 两种模式

| 参数 | 激进高频 `aggressive` | 平稳 `steady` |
|---|---|---|
| 决策间隔 | 15 分钟（`TRADE_INTERVAL_MIN`） | 60 分钟 |
| 是否允许空仓 | 否，`ALLOW_FLAT=0`，每轮必开仓，用反手代替 FLAT | 是，允许 FLAT |
| 单笔风险 | 2.5%，复利上限 5% | 1% |
| 杠杆上限 | 20x | 10x |
| 止损区间 / 盈亏比 | 0.2%~6.0% / ≥1.0 | 0.3%~4.0% / ≥1.3 |
| 最大名目 / 日亏上限 | 800% / 8% | 300% / 3% |
| 每日开仓 / 冷却 | 96 次 / 0 分钟 | 8 次 / 10 分钟 |
| 开仓方式 | 市价，确保 15 分钟内成交 | Maker 限价（可配置） |
| 复利 | 开，权益高于基准时放大风险，回撤自动回落 | 关 |
| 复盘 | 每笔平仓后更新胜率与策略（自动迭代） | 仅每周归并 |
| 套利 | 允许依据基差/费率/多空数据做反手类操作 | 不注入套利提示 |

**切换模式**：编辑 `.env`：

```ini
TRADING_MODE=aggressive   # 改成 steady 即自动回退全部平稳参数
TRADE_INTERVAL_MIN=15     # 仅激进模式生效
ALLOW_FLAT=0              # 0=强制开仓；1=允许空仓（仅激进模式生效）
AGG_EVOLVE=1              # 每笔平仓后自动复盘
AGG_COMPOUND=1            # 复利
AGG_ARBITRAGE=1           # 套利类操作提示
```

`TRADING_MODE=steady` 时，`TRADE_INTERVAL_MIN` / `ALLOW_FLAT` / 全部 `AGG_*` 自动失效；如需单独覆盖平稳模式，用 `STEADY_INTERVAL_MIN` / `STEADY_ALLOW_FLAT`。

激进风险数值可用 `.env` 覆盖：`AGG_RISK_PCT`、`AGG_MAX_RISK_PCT`、`AGG_MAX_LEVERAGE`、`AGG_MIN_STOP_PCT`、`AGG_MAX_STOP_PCT`、`AGG_MIN_RR`、`AGG_MAX_NOTIONAL_PCT`、`AGG_DAILY_LOSS_LIMIT_PCT`、`AGG_MAX_TRADES_PER_DAY`、`AGG_COOLDOWN_MIN`。默认不开模拟盘：如需只读验证，设置 `DRY_RUN=1` 或 `OKX_DEMO=1`。

## 多币种并行交易

开启后每轮会**自动从全市场筛选**流动性高、波动大的 USDT 永续合约，对选中的每个币种依次执行完整交易循环（对账 → 决策 → 风控 → 下单），可同时持有多个币种的仓位。

**筛选逻辑**（`universe.py`）：取交易所 24h 异动榜 → 过滤最小成交额与最小涨跌幅 → 按 `√成交额 + |涨跌幅|×8 + 涨幅×1.5` 评分排序 → 取前 `max_positions` 个。单币种数据源不可用时自动跳过，不中断整轮运行。

**配置**（`config.json`）：

```json
"multi_symbol": {
  "enabled": true,          // 开关
  "max_positions": 3,       // 最多同时交易的币种数
  "min_quote_volume": 5000000,  // 最小 24h 成交额（USDT）
  "min_change_pct": 0.8,     // 最小 24h 涨跌幅（%）
  "candidate_limit": 6
}
```

**命令**：

```bat
python -m aibtc multi --enable          :: 启用（写回 config.json）
python -m aibtc multi --disable         :: 禁用
python -m aibtc multi --status          :: 查看状态
```

支持任意 `*USDT` 永续（BTC/ETH/DOGE/SOL/ADA/DOT 等已预置外部行情映射，其余自动推导）。

## Maker 挂单自动核对

本地 Maker 挂单记录（`state/pending.json`）每轮运行开始时都会与交易所真实状态核对，**与当前运行币种无关**：

- 挂单已撤/被拒/过期 → 自动清除本地记录
- 挂单已成交且仓位已平 → 按交易所成交记录补记盈亏入账本，并清除记录
- 挂单已成交但仍有持仓 → 保留，由该币种的同步流程接管
- 挂单仍在等待成交 → 保留

```bat
python -m aibtc pending              :: 查看本地挂单记录
python -m aibtc pending --check      :: 与交易所核对并自动清理
python -m aibtc pending --clear      :: 强制清除本地记录
```

## 常用命令

在本目录执行（Python 路径见 `.cmd` 文件）：

```bat
python -m aibtc trade --mail        :: 立即执行一次决策并发送邮件
python -m aibtc status              :: 查看交易所持仓、挂单、模式/间隔/复利/复盘状态
python -m aibtc sync                :: 对账并补挂丢失的保护单
python -m aibtc close --yes         :: 手动平掉当前持仓
python -m aibtc memory              :: 查看当前注入提示词的记忆
python -m aibtc history --trades    :: 查看已平仓成交记录
python -m aibtc weekly --mail       :: 生成近 7 天周报并归并记忆
python -m aibtc macro --json        :: 查看当天宏观简报（--refresh 强制刷新）
python -m aibtc multi --status      :: 多币种模式状态
python -m aibtc pending --check     :: 核对/清理本地挂单记录
python -m aibtc config              :: 查看配置与密钥是否就绪（不显示密钥）
python -m aibtc ai test             :: 测试 AI 主/备通道
```

## 平仓与自动迭代

- 开仓成功后立即在交易所挂 `STOP_MARKET` / `TAKE_PROFIT_MARKET`（`closePosition`），定时任务中断也不失去止损；挂单失败会按配置立即市价平仓。
- 每次运行先对账：已触发的止盈/止损、外部反手、手动平仓都会落账并记录 `close_reason`；AI 目标方向相反时先平后开。
- 硬刹车：当日已实现+未实现亏损达到 `daily_loss_limit_pct` 时强平并停止当日开仓；其余情况（激进模式）不再空仓。
- 每笔平仓后调用 `memory.review_trade()`：记录累计胜率/盈亏/样本到 `memory/evolution.json`，整体重写 `memory/evolution.md`（**不堆叠历史**），更新 `principles_aggressive.md` 与 `patterns.md`，并在邮件中加入“本笔复盘 · 自动迭代”板块。同一笔只复盘一次。
- AI 不可用时，复盘降级为规则版；决策在激进模式下会用 15m/1h ATR 规则兜底开仓，保证每轮有仓。
- 周报仍保留：周教训只留最近 2 份、历史快照留 8 份。

## 每日宏观简报与上下文管理

- 每轮决策前 `engine.snapshot()` 都会读取 `macro.daily_brief()`：**当天第一次**运行才请求跨资产（美元/美债/股指/VIX/对手币）与财经日历接口，之后 15 分钟轮次只读 `cache/macro_YYYY-MM-DD.json`，不再重复请求接口。
- 原始数据由 AI 压成 220 字内精简摘要（AI 不可用则降级规则版），连同风险偏好 `risk_on/risk_off/mixed` 与当日关键事件窗口，一起注入每轮提示词；激进模式以 15m/1h 为主信号，但不再脱离宏观与事件窗口。邮件「宏观与跨资产」板块显示当天同一份摘要。
- 上下文预算由 `context.py` 统一管理：记忆 / 新闻 / 战绩 / 决策 / 跨资产分段限额，整份提示词总量封顶（激进 4200 字、平稳 12000 字，可在 `config.json` 的 `context` / `context_aggressive` 调整）。超限时从最新内容向前裁剪，并强制保留「硬约束 + 输出 JSON」尾部。
- 宏观只保留当天一份、不堆叠历史；结合已有的记忆精简（原则 ≤12/6 条、模式 ≤6 条、教训 2 份、历史快照 8 份），上下文不会随运行次数增长。

## 定时任务（Windows 任务计划程序）

| 任务名 | 触发 | 脚本 | 当前状态 |
|---|---|---|---|
| `AibtcAggressive` | 每天 00:00 起每 15 分钟（`PT15M`） | `run_aggressive.cmd` | 已启用 |
| `AibtcHourly` | 每小时第 1 分钟 | `run_hourly.cmd` | 已禁用 |
| `AibtcWeekly` | 每周日 10:00 | `run_weekly.cmd` | 已启用 |

切回平稳模式时同时切换任务：

```powershell
Disable-ScheduledTask -TaskName AibtcAggressive
Enable-ScheduledTask  -TaskName AibtcHourly
```

模式只由 `.env` 决定，两个 `.cmd` 都执行同一条 `python -m aibtc trade --mail`；不要同时启用两个交易任务，否则会重复下单。

## 邮件网页

`outbox/trade_*.html` 与 `outbox/weekly_*.html` 顶部有 **“运行模式与生效参数”** 板块，发出前已写入：交易模式（激进高频/平稳小时）、间隔、是否允许空仓、复利、逐笔复盘、单笔风险/杠杆、止损区间/盈亏比、名目/日亏上限、每日开仓数/冷却、开仓方式与套利许可。运行失败邮件同样带该板块。

## 风险提示

实盘使用杠杆，参数按激进模式配置（最高 20x、单笔风险 2.5%、复利上限 5%、日亏上限 8%）。历史胜率不代表未来收益；止损/止盈为交易所条件单，跳空或极端行情不保证成交价。上线前建议先用 `DRY_RUN=1` 验证，确认 `.env` 中的交易所密钥权限仅含交易、不含提现。
