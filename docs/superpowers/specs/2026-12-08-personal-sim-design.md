# 个人模拟盘设计（同花顺模拟炒股风格）

日期：2026-12-08

## 目标

在现有模拟盘页增加「个人模拟盘」，按 A 股券商的委托驱动流程模拟个人买卖：
下单 → 冻结 → 撮合 → 成交/部分成交 → 撤单/失效，配合同花顺模拟盘常见的
买入卖出、五档盘口、持仓、委托、成交、条件单和资金视图。

AI 模拟盘保持现状：仍由 `multi_tf.analyze()` 的 target_position 自动调仓，
不改表、不改规则、不影响回测。

## 约束与前提

- 本环境网页检索和抓取被拦截，无法核对各券商最新界面；实现按 A 股通用交易
  流程和同花顺模拟盘的已知结构做近似，不声称与某版本客户端逐像素一致。
- 只做 A 股个股与 ETF；指数、期货、港股、美股不可下单。
- 行情用腾讯实时接口；现有报价补五档买卖盘。行情缺失时明确报错，不编造价格。
- 非交易时段不撮合，委托挂到下一交易时段。

## 非目标

银证转账、分红送配/除权、新股申购、融资融券、排行榜/组合比赛、真实委托路由。
这些不在本次范围，后续可单独立项。

## 架构

新增独立模块 `quant/personal_sim.py`，自带表、撮合和估值；不复用
`paper_*` 或 `positions/account` 表，避免与 AI 模拟盘、真实持仓互相污染。

- 数据：与主库同文件，表前缀 `sim_`。
- 接口：`/api/sim/*`，由 `web/app.py` 调用模块函数。
- 撮合线程：服务启动后一个 daemon 线程每 5 秒调用 `tick()`；页面轮询和下单后
  也会主动调用，缩短反馈延迟。
- 前端：模拟盘视图顶部加子页签「AI 模拟盘 / 个人模拟盘」；个人页按同花顺布局。

## 数据表

```sql
sim_account(
  id INTEGER PRIMARY KEY,          -- 固定 1
  initial DOUBLE,                  -- 初始资金
  cash DOUBLE,                     -- 可用现金
  frozen DOUBLE,                   -- 冻结现金（买单占用）
  created_at TIMESTAMP
)

sim_positions(
  symbol VARCHAR PRIMARY KEY,
  shares INTEGER,                  -- 总持仓
  available INTEGER,               -- 可卖（T+1）
  cost DOUBLE,                     -- 摊薄成本（含买入费用）
  last_buy_date DATE,
  updated_at TIMESTAMP
)

sim_orders(
  id INTEGER PRIMARY KEY,
  created_at TIMESTAMP,
  trade_date DATE,
  symbol VARCHAR,
  side VARCHAR,                    -- buy / sell
  order_type VARCHAR,              -- limit / market
  price DOUBLE,                    -- 限价；市价为空
  shares INTEGER,                  -- 委托数量
  filled INTEGER DEFAULT 0,
  avg_price DOUBLE,
  status VARCHAR,                  -- 待成交/部分成交/已成交/已撤/已失效
  frozen_amount DOUBLE,            -- 买单剩余冻结
  source VARCHAR,                  -- manual / condition
  condition_id INTEGER,
  note VARCHAR
)

sim_trades(
  id INTEGER PRIMARY KEY,
  order_id INTEGER,
  created_at TIMESTAMP,
  trade_date DATE,
  symbol VARCHAR,
  side VARCHAR,
  shares INTEGER,
  price DOUBLE,
  amount DOUBLE,
  fee DOUBLE
)

sim_conditions(
  id INTEGER PRIMARY KEY,
  created_at TIMESTAMP,
  symbol VARCHAR,
  side VARCHAR,                    -- buy / sell
  trigger_type VARCHAR,            -- 止盈 / 止损 / 突破
  trigger_price DOUBLE,
  order_type VARCHAR,              -- limit / market
  order_price DOUBLE,
  shares INTEGER,
  status VARCHAR,                  -- 监控中/已触发/已取消/触发失败
  triggered_at TIMESTAMP,
  order_id INTEGER,
  note VARCHAR
)

sim_equity(
  trade_date DATE PRIMARY KEY,
  equity DOUBLE
)
```

## 账户与冻结

- 下单买入：冻结 `委托价 × 数量 + 预估费用`，`cash` 减少、`frozen` 增加。
- 买入成交：从冻结中扣实际成交额与费用；剩余冻结在订单完成/撤销/失效时退回。
- 下单卖出：从 `available` 扣减委托数量（股份仍计入持仓），撤单/失效时归还。
- 卖出成交：持仓 `shares` 与 `available` 同时减少，现金增加成交额减费用。
- 费用沿用 `engine.Costs`：佣金万 2.5（最低 5 元）、印花税卖出 0.05%、
  过户费 0.001%；每笔成交单独计费。
- 估值：实时价 → 最后日线收盘 → 成本价，并在返回中标注价格来源。
- 总资产 = 可用现金 + 冻结现金 + 持仓市值；每日写 `sim_equity`。

## 委托状态机

```
待成交 ──部分成交──> 部分成交 ──全部成交──> 已成交
   │                     │
   ├──撤单──────────────> 已撤
   └──收盘/跨日─────────> 已失效
```

- 委托为当日有效：跨交易日或收盘后仍未成交的，置「已失效」并解冻。
- 撤单只允许「待成交/部分成交」；已成交、已撤、已失效不可撤。
- 所有非法状态转换抛 ValueError，接口返回 422 和中文原因。

## 撮合规则

### 交易时段

- 周一至周五，且不在 `engine.CN_MARKET_HOLIDAYS`。
- 9:15–11:30、13:00–15:00 撮合；其余时间下单只挂起。
- 9:15–9:25 视作集合竞价：限价单可参与，按 9:25 后开盘价/对手价撮合。
  实现上不单独模拟集合竞价撮合，开盘后第一次 tick 统一处理。

### 限价单

- 买入：`卖一价 ≤ 委托价` 才成交，成交价取卖一价；否则挂起。
- 卖出：`买一价 ≥ 委托价` 才成交，成交价取买一价；否则挂起。
- 成交数量 = `min(剩余委托量, 对手盘一档可成交量)`；一档量缺失或为 0
  时按剩余全量成交，避免模拟盘永远无法成交。
- 一档量单位为手，换算为股（×100）。

### 市价单

- 买入按卖一价、卖出按买一价立即尝试成交。
- 涨停无卖一 / 跌停无买一 / 无报价：不成交，订单保留为「待成交」并写明
  原因，不按最后价硬成交。
- 市价单同样受一档量限制，可部分成交。

### 涨跌停与数量

- 委托价必须在当日涨跌停范围内；超出直接拒单（422）。
  涨跌停比例用 `engine.infer_limit()`（主板 10%、创业板/科创板 20%、
  ST 5%、ETF 10%）。
- 买入数量必须为 100 的整数倍；卖出可为任意正整数，但不得超过 `available`。
- 价格按 `engine.tick_size()` 取 0.01（股票）或 0.001（ETF）。

### T+1

- 当日买入不计入 `available`。
- 跨交易日第一次访问时，把所有持仓 `available = shares`。
- 卖出委托占用 `available`，撤单/失效归还。

## 条件单

- 止盈：`side=sell`，现价 ≥ 触发价触发。
- 止损：`side=sell`，现价 ≤ 触发价触发。
- 突破买入：`side=buy`，现价 ≥ 触发价触发。
- 触发后按设定生成市价或限价委托；资金/可卖不足时条件单置「触发失败」，
  `note` 写明原因，不静默跳过。
- 条件单只监控交易时段；盘后不触发。
- 一次触发后即失效，不重复下单。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/sim/state` | 账户、持仓、委托、成交、条件单、资产曲线 |
| GET | `/api/sim/quote/{symbol}` | 现价、五档、涨跌停、可买/可卖参考 |
| POST | `/api/sim/order` | 下买入/卖出委托 |
| POST | `/api/sim/orders/{id}/cancel` | 撤单 |
| POST | `/api/sim/condition` | 新增条件单 |
| POST | `/api/sim/conditions/{id}/cancel` | 取消条件单 |
| POST | `/api/sim/reset` | 清空并恢复初始资金 |
| GET | `/api/sim/trades` | 成交明细（可选分页） |

请求体字段：

- 委托：`symbol, side(buy/sell), order_type(limit/market), price, shares`
- 条件单：`symbol, side, trigger_type(止盈/止损/突破), trigger_price,
  order_type, price, shares`
- 重置：`initial`

错误统一返回 422，`detail` 为中文原因；不返回成功但静默丢单。

## 行情扩展

`realtime.fetch_quotes()` 增加：

```python
"bids": [{"price": 10.00, "volume": 1200}, ...],  # 买一至买五
"asks": [{"price": 10.01, "volume": 800}, ...],
```

腾讯字段 9–18 为买一至买五（价、量），19–28 为卖一至卖五。
字段缺失时 `bids/asks` 为空，撮合按单边报价规则处理并明确降级，不猜价格。

## 页面（同花顺式）

模拟盘视图：

```
AI 模拟盘 | 个人模拟盘
```

个人模拟盘自上而下：

1. 资产栏：总资产、可用资金、冻结、持仓市值、总盈亏。
2. 买卖面板：
   - 买入 / 卖出页签（红 / 绿）
   - 代码输入 + 名称搜索；选中后显示名称、现价、涨跌
   - 左侧五档盘口（卖五至卖一、买一至买五），点击价格填入委托价
   - 委托价、委托数量、可买/可卖、全仓/1/2、1/3、限价/市价
   - 下单按钮；下单前二次确认，成功后提示并刷新
3. 下方页签：
   - 持仓：代码、名称、持仓/可用、成本、现价、市值、盈亏、快捷买/卖
   - 委托：时间、代码、方向、类型、委托价、委托量、成交量、状态、撤单
   - 成交：时间、代码、方向、价格、数量、金额、费用
   - 条件单：触发类型、触发价、状态、取消
   - 资金流水：委托冻结/成交/撤单的现金变动记录（由委托与成交推导）

响应式沿用现有表格横滑与窄屏断点；手机端优先保留资产、买卖、持仓。

## 并发与后台

- `personal_sim` 内部使用模块级 `threading.Lock` 串行化写操作；
  DuckDB 写连接短开短关，沿用 `position.connect()` 的重试。
- 后台 tick 线程与页面请求可能同时触发撮合：锁内先取状态再写，重复 tick 幂等。
- 线程异常写日志并继续下一轮，不让服务崩溃。

## 测试

新增 `tests/test_personal_sim.py`，用临时 DuckDB 与注入的行情/时间：

1. 限价买单未穿越不成交；穿越后按卖一价成交。
2. 限价卖单按买一价成交，T+1 当日买入不可卖。
3. 部分成交：一档量小于委托量，剩余继续挂单；后续 tick 补成交。
4. 撤单：买单退回冻结现金；卖单归还可用股份。
5. 市价单无对手盘不成交，订单保留并注明原因。
6. 涨跌停拒单、非 100 整数倍买入拒单。
7. 费用：佣金最低 5 元、卖出印花税、过户费。
8. 跨日委托失效并解冻；跨日持仓 available 恢复。
9. 条件单止盈/止损/突破触发，生成委托；资金不足时「触发失败」。
10. 重启后账户、持仓、委托、成交、条件单状态保留。

真实行情与浏览器只用于验收：下单、部分成交、撤单、五档、持仓与委托刷新。

## 实施顺序

1. 行情五档扩展 + 单元测试。
2. `personal_sim.py`：建表、账户、下单、撮合、撤单、跨日、条件单。
3. `/api/sim/*` 路由与后台 tick。
4. 前端子页签与同花顺式面板。
5. 测试、浏览器验收、文档。
