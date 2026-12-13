# AGENTS.md — 黄金日内指令项目

本仓库是一个**只给建议、不自动下单**的黄金（XAUUSD）日内交易指令工具：
每个交易日 09:00 采集一次数据 → 交给 AI 判断 → 生成固定模板 HTML → 发邮件；每 7 天发一次复盘。

## 给 AI 代理的操作约定

1. 本仓库只读行情、只发建议，**没有任何下单代码，也不应添加**（无交易所 API、无密钥）。
2. 修改决策逻辑时，必须同时满足 `gold/README` 中没有的几条硬约束（见下），并跑一次 `python -m gold daily --out outbox/check.html` 验证。
3. 不得把 `.env` 内容、API Key、SMTP 授权码写入代码、日志或提交记录。
4. 需要看当前状态时，用这些命令（全部支持 `--json`）：
   - `python -m gold quote` 现价/昨收/基差
   - `python -m gold daily --json` 今日指令
   - `python -m gold history` 指令账本（最近 20 条）
   - `python -m gold review` 7/30/365 天胜率
   - `python -m gold ai test` / `python -m gold mail test` 通道自检

## 数据链路

| 数据 | 来源 | 说明 |
|---|---|---|
| 伦敦金现价 | 新浪 `hq.sinajs.cn/list=hf_XAU` | 报价口径，邮件里的所有价格都用它 |
| 日线/60分钟K线 | Yahoo `GC=F`（COMEX 黄金） | 指标计算用；XAUUSD=X 在 Yahoo 无数据 |
| 基差 | `XAU现价 - GC最新价` | 指标价位统一加基差后输出，保证与现价同口径 |
| 消息面 | akshare `stock_info_global_sina` | 按黄金/美元/利率/地缘关键词固定过滤，最多 18 条 |
| 跨资产 | Yahoo：DX-Y.NYB、^TNX、^GSPC、SI=F、CL=F、GLD、BTC-USD、^VIX、^GVZ | 判断美元/利率/风险偏好 |
| CFTC 持仓 | cftc.gov 旧版报表 `deacmxsf.htm` | 周频非商业净多、总持仓；Socrata API 在本机 403 |
| 黄金 ETF | akshare `macro_cons_gold` | 全球总库存（吨）与日/5日/20日变化 |
| 央行储备 | akshare `macro_china_foreign_exchange_gold` | 中国黄金储备月度 |
| 财经日历 | 百度股市通 `financecalendar` | 未来 3 天，重要事件优先；金十 CDN 不可达 |
| 模型 | OpenAI 兼容（Gemini 主 / 千问备） | 失败自动降级为规则引擎 |

## 决策硬约束（代码强校验，违反即改判空仓）

- 动作三选一：`LONG` / `SHORT` / `FLAT`，每天只给一个
- 入场区必须在现价 ±1.5% 内，且 `entry_low <= entry_high`
- 多头：`stop < entry_low`、`tp > entry_high`；空头相反
- 止损距离 0.2% ~ `max_stop_pct`（默认 3%）；盈亏比 ≥ `min_rr`（默认 1.2）
- 杠杆 1 ~ `max_leverage`（默认 20）的整数
- 保证金占用 = `risk_budget_pct / (leverage × 止损距离)`，超过 100% 视为无效
- AI 输出不合法 → 自动降级为 `FLAT`，并在报告里写明原因

## 结算与统计

- 次日运行时，用**当日K线**核对昨天指令：未触及入场区 → `no_entry`，视为当日未交易
- 触及入场区后：先看止损（同日双触发按止损计，保守），再看止盈
- 盈亏按杠杆计算：多头 `(exit/entry-1)×杠杆`，空头 `(1-exit/entry)×杠杆`
- 账本：`state/ledger.jsonl`，只存指令与结果，**不存资金与真实持仓**
- 复盘窗口：覆盖满 7 天显示 7 天；满 30 天显示月度；满 365 天显示年度；不足 7 天不发复盘邮件

## 定时任务（Windows 计划任务）

| 任务名 | 时间 | 脚本 |
|---|---|---|
| `GoldDaily0900` | 周一至周五 09:00 | `run_daily.cmd` |
| `GoldReviewWeekly` | 每周日 10:00 | `run_review.cmd` |

日志：`logs/daily.log`、`logs/review.log`。电脑需开机并已登录。

## 文件结构

```
gold/
├── gold/
│   ├── cli.py           命令入口
│   ├── daily.py         采集→决策→渲染→记账→发信
│   ├── datasource.py    新浪现价 + Yahoo K线/跨资产 + 基差
│   ├── indicators.py    四周期指标（15m/1h/1d/1w）+ 关键位
│   ├── flows.py         CFTC持仓 / ETF库存 / 央行储备 / 财经日历
│   ├── news.py          三源快讯合并去重与关键词过滤
│   ├── ai.py            主/备模型调用
│   ├── mailer.py        SMTP（含抄送）
│   ├── ledger.py        JSONL 指令账本与统计
│   ├── review.py        7/30/365 天复盘
│   └── report_html.py   每日指令与复盘模板
├── config.json          风险预算、最大杠杆、盈亏比阈值
├── state/ledger.jsonl   指令记录（自动生成）
├── outbox/              生成的 HTML
└── logs/                定时任务日志
```

## 调整策略时改哪里

- 风险预算（账户百分比）：`config.json` → `risk_budget_pct`（默认 0.5）
- 最大杠杆：`max_leverage`
- 最低盈亏比：`min_rr`
- 最大止损距离：`max_stop_pct`
- 消息关键词：`gold/news.py` → `GOLD_KW`
- 提示词与硬约束文案：`gold/daily.py` → `build_prompt`

改完务必跑：`python -m gold daily --out outbox/check.html`，并检查生成的 HTML 是否有明确的单一动作与价位。