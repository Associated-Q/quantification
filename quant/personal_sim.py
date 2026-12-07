"""个人模拟盘：委托驱动的 A 股买卖模拟。

与 paper.py（AI 自动调仓）完全分离：
    sim_account / sim_positions / sim_orders / sim_trades / sim_conditions / sim_equity

规则：
- 交易时段 9:15-11:30 / 13:00-15:00 才撮合，盘后委托挂到下一交易时段；
- 限价单按对手一档价成交，市价单按对手价成交，均受一档挂单量限制；
- 买单冻结现金，卖单冻结可用股份，撤单/失效归还；
- T+1：当日买入不可卖，跨交易日恢复；委托当日有效，跨日失效；
- 费用沿用 engine.Costs，涨跌停用 engine.infer_limit。
"""
import logging
import math
import os
import sys
import threading
import time
from datetime import date, datetime, time as dtime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import data_source  # noqa: E402
import engine  # noqa: E402
import realtime  # noqa: E402
from position import connect  # noqa: E402

logger = logging.getLogger("technical-analysis.personal_sim")

DEFAULT_INITIAL = 1_000_000.0
COSTS = engine.Costs()
LOT = COSTS.lot
CN_TZ = timezone(timedelta(hours=8))
ACTIVE = ("待成交", "部分成交")
LOCK = threading.RLock()


def _now():
    return datetime.now(CN_TZ).replace(tzinfo=None)


def _is_trading_day(day):
    return day.weekday() < 5 and day not in engine.CN_MARKET_HOLIDAYS


def _session_date(now):
    """当前/下一交易时段所属交易日；收盘后与周末算到下一个交易日。"""
    day = now.date()
    if _is_trading_day(day) and now.time() < dtime(15, 0):
        return day
    day += timedelta(days=1)
    while not _is_trading_day(day):
        day += timedelta(days=1)
    return day


def is_market_open(now=None):
    now = now or _now()
    if not _is_trading_day(now.date()):
        return False
    t = now.time()
    return (dtime(9, 15) <= t <= dtime(11, 30)) or (dtime(13, 0) <= t <= dtime(15, 0))


def ensure(con):
    con.execute("""
        CREATE TABLE IF NOT EXISTS sim_account (
            id INTEGER PRIMARY KEY,
            initial DOUBLE,
            cash DOUBLE,
            frozen DOUBLE,
            created_at TIMESTAMP
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS sim_positions (
            symbol VARCHAR PRIMARY KEY,
            shares INTEGER NOT NULL,
            available INTEGER NOT NULL,
            cost DOUBLE NOT NULL,
            last_buy_date DATE,
            roll_date DATE,
            updated_at TIMESTAMP
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS sim_orders (
            id INTEGER PRIMARY KEY,
            created_at TIMESTAMP,
            trade_date DATE,
            symbol VARCHAR,
            side VARCHAR,
            order_type VARCHAR,
            price DOUBLE,
            shares INTEGER,
            filled INTEGER DEFAULT 0,
            avg_price DOUBLE,
            status VARCHAR,
            frozen_amount DOUBLE DEFAULT 0,
            source VARCHAR,
            condition_id INTEGER,
            note VARCHAR
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS sim_trades (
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
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS sim_conditions (
            id INTEGER PRIMARY KEY,
            created_at TIMESTAMP,
            symbol VARCHAR,
            side VARCHAR,
            trigger_type VARCHAR,
            trigger_price DOUBLE,
            order_type VARCHAR,
            order_price DOUBLE,
            shares INTEGER,
            status VARCHAR,
            triggered_at TIMESTAMP,
            order_id INTEGER,
            note VARCHAR
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS sim_equity (
            trade_date DATE PRIMARY KEY,
            equity DOUBLE
        )
    """)


def _tx(con):
    con.execute("BEGIN TRANSACTION")


def _next_id(con, table):
    return int(con.execute(f"SELECT coalesce(max(id), 0) + 1 FROM {table}").fetchone()[0])


def _validate_initial(value):
    try:
        initial = float(value)
    except (TypeError, ValueError):
        raise ValueError("初始资金必须为正数") from None
    if not math.isfinite(initial) or initial <= 0:
        raise ValueError("初始资金必须为正数")
    return initial


def _load_account(con, initial=DEFAULT_INITIAL):
    row = con.execute(
        "SELECT id, initial, cash, frozen, created_at FROM sim_account WHERE id = 1"
    ).fetchone()
    if row is None:
        con.execute(
            "INSERT INTO sim_account (id, initial, cash, frozen, created_at) "
            "VALUES (1, ?, ?, 0, current_timestamp)", [initial, initial])
        row = con.execute(
            "SELECT id, initial, cash, frozen, created_at FROM sim_account WHERE id = 1"
        ).fetchone()
    return {"initial": float(row[1]), "cash": float(row[2]), "frozen": float(row[3]),
            "created_at": row[4]}


def reset(initial=DEFAULT_INITIAL):
    initial = _validate_initial(initial)
    with LOCK:
        con = connect()
        try:
            ensure(con)
            _tx(con)
            for table in ("sim_positions", "sim_orders", "sim_trades",
                          "sim_conditions", "sim_equity", "sim_account"):
                con.execute(f"DELETE FROM {table}")
            con.execute(
                "INSERT INTO sim_account (id, initial, cash, frozen, created_at) "
                "VALUES (1, ?, ?, 0, current_timestamp)", [initial, initial])
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()
    return {"ok": True, "equity": round(initial, 2)}


def _to_symbol(raw):
    sym = data_source.to_symbol(str(raw or "").strip())
    if engine.is_index(sym) or not sym[:2] in ("sh", "sz", "bj"):
        raise ValueError(f"{raw} 不是可交易的 A 股/ETF")
    if not (len(sym) == 8 and sym[2:].isdigit()):
        raise ValueError(f"{raw} 不是可交易的 A 股/ETF")
    return sym


def _tick_size(sym):
    return engine.tick_size(sym) or 0.01


def _round_price(sym, price):
    tick = _tick_size(sym)
    value = round(float(price) / tick) * tick
    return round(value, 3 if tick < 0.01 else 2)


def _quote_map(symbols):
    if not symbols:
        return {}
    try:
        return realtime.fetch_quotes(sorted(set(symbols)))
    except Exception as e:  # noqa: BLE001
        logger.warning("个人模拟盘行情获取失败: %s", e)
        return {}


def _pending_symbols(session):
    """撮合前预取行情用：当日活动委托、监控中条件单、全部持仓的标的并集。

    只读快照，不加 LOCK；与撮合瞬间的集合可能差一笔刚下的单，
    差的那只由 tick 内的补抓兜底。
    """
    con = connect()
    try:
        ensure(con)
        syms = {r[0] for r in con.execute(
            "SELECT DISTINCT symbol FROM sim_orders "
            "WHERE status IN ('待成交', '部分成交') AND trade_date = ?", [session])}
        syms |= {r[0] for r in con.execute(
            "SELECT DISTINCT symbol FROM sim_conditions WHERE status = '监控中'")}
        syms |= {r[0] for r in con.execute("SELECT symbol FROM sim_positions")}
        return sorted(syms)
    finally:
        con.close()


def _last_close(sym):
    con = connect()
    try:
        row = con.execute(
            "SELECT close FROM kline_daily WHERE symbol = ? "
            "ORDER BY trade_date DESC LIMIT 1", [sym]).fetchone()
    finally:
        con.close()
    if row is None or row[0] is None:
        return None
    value = float(row[0])
    return value if math.isfinite(value) and value > 0 else None


def _valuation_price(sym, quote):
    """持仓估值用：实时价缺失时回退昨日收盘（只用于算市值/盈亏，不用于触发交易）。"""
    q = quote or {}
    price = q.get("price")
    if price is None or not math.isfinite(float(price)) or float(price) <= 0:
        price = _last_close(sym)
    return float(price) if price is not None else None


def _live_price(quote):
    """只取实时报价里的现价；缺失返回 None。

    条件单触发与委托前校验不能用昨收回退：行情接口抖动时拿昨天的收盘价
    去判止损/止盈，会用旧值冒充现价触发交易。
    """
    price = (quote or {}).get("price")
    if price is None:
        return None
    try:
        value = float(price)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value


def _limits(quote, sym):
    prev = (quote or {}).get("prev_close")
    if prev is None or float(prev) <= 0:
        raise ValueError(f"{sym} 缺少昨收价，无法校验涨跌停")
    ratio = engine.infer_limit(sym, (quote or {}).get("name"))
    # 涨跌停价与委托价同精度：ETF/LOF 是 0.001，股票是 0.01。
    # 固定 round(...,2) 会让 ETF 的合法/非法三位小数价被误判。
    return (_round_price(sym, float(prev) * (1 - ratio)),
            _round_price(sym, float(prev) * (1 + ratio)))


def _book_best(quote, side):
    levels = (quote or {}).get("asks" if side == "buy" else "bids") or []
    if not levels:
        return None
    best = levels[0]
    try:
        price = float(best.get("price"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None
    volume = int(best.get("volume") or 0) * 100
    return {"price": price, "volume": volume}


def _row_order(r):
    return {"id": int(r[0]), "created_at": r[1], "trade_date": r[2],
            "symbol": r[3], "side": r[4], "order_type": r[5], "price": r[6],
            "shares": int(r[7]), "filled": int(r[8]), "avg_price": r[9],
            "status": r[10], "frozen_amount": float(r[11] or 0),
            "source": r[12], "condition_id": r[13], "note": r[14]}


def _load_order(con, order_id):
    r = con.execute(
        "SELECT id, created_at, trade_date, symbol, side, order_type, price, "
        "shares, filled, avg_price, status, frozen_amount, source, condition_id, note "
        "FROM sim_orders WHERE id = ?", [order_id]).fetchone()
    return _row_order(r) if r else None


def _load_orders(con, active_only=False, limit=None):
    where = "WHERE status IN ('待成交','部分成交')" if active_only else ""
    sql = ("SELECT id, created_at, trade_date, symbol, side, order_type, price, "
           "shares, filled, avg_price, status, frozen_amount, source, condition_id, note "
           f"FROM sim_orders {where} ORDER BY id")
    if limit:
        sql += f" DESC LIMIT {int(limit)}"
    return [_row_order(r) for r in con.execute(sql).fetchall()]


def _roll_positions(con, session):
    """新交易日把昨日持仓置为可卖；同时扣掉仍在排队的卖单占用。"""
    rows = con.execute(
        "SELECT symbol, shares, roll_date FROM sim_positions").fetchall()
    for sym, shares, rolled in rows:
        if rolled is not None and rolled >= session:
            continue
        frozen_sell = con.execute(
            "SELECT coalesce(sum(shares - filled), 0) FROM sim_orders "
            "WHERE symbol = ? AND side = 'sell' AND status IN ('待成交','部分成交')",
            [sym]).fetchone()[0]
        available = max(0, int(shares) - int(frozen_sell or 0))
        con.execute(
            "UPDATE sim_positions SET available = ?, roll_date = ?, "
            "updated_at = current_timestamp WHERE symbol = ?",
            [available, session, sym])


def _release_order(con, order, status, note=None):
    """撤单/失效：归还冻结现金或可用股份。"""
    if order["side"] == "buy" and order["frozen_amount"] > 0:
        con.execute(
            "UPDATE sim_account SET cash = cash + ?, frozen = frozen - ? WHERE id = 1",
            [order["frozen_amount"], order["frozen_amount"]])
    elif order["side"] == "sell":
        remain = order["shares"] - order["filled"]
        if remain > 0:
            con.execute(
                "UPDATE sim_positions SET available = available + ?, "
                "updated_at = current_timestamp WHERE symbol = ?", [remain, order["symbol"]])
    con.execute(
        "UPDATE sim_orders SET status = ?, frozen_amount = 0, note = coalesce(?, note) "
        "WHERE id = ?", [status, note, order["id"]])


def _expire_orders(con, session):
    rows = con.execute(
        "SELECT id FROM sim_orders WHERE status IN ('待成交','部分成交') "
        "AND trade_date < ?", [session]).fetchall()
    for (oid,) in rows:
        order = _load_order(con, oid)
        if order:
            _release_order(con, order, "已失效", "跨交易日未成交，自动失效")


def _position_row(con, sym):
    r = con.execute(
        "SELECT symbol, shares, available, cost, last_buy_date, roll_date "
        "FROM sim_positions WHERE symbol = ?", [sym]).fetchone()
    if not r:
        return None
    return {"symbol": r[0], "shares": int(r[1]), "available": int(r[2]),
            "cost": float(r[3]), "last_buy_date": r[4], "roll_date": r[5]}


def _save_position(con, sym, shares, available, cost, last_buy_date, roll_date):
    con.execute("""
        INSERT INTO sim_positions (symbol, shares, available, cost,
                                   last_buy_date, roll_date, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, current_timestamp)
        ON CONFLICT (symbol) DO UPDATE SET
            shares = excluded.shares, available = excluded.available,
            cost = excluded.cost, last_buy_date = excluded.last_buy_date,
            roll_date = excluded.roll_date, updated_at = excluded.updated_at
    """, [sym, shares, available, cost, last_buy_date, roll_date])


def _fill_fee(order, amount, sell):
    """本笔成交应扣的费用。

    最低佣金是「每笔委托」一次：首笔按 max(金额×佣金率, 5 元)，同一委托的
    后续分笔只按金额×佣金率。否则一个分 10 笔成交的市价单会被扣 10 次 5 元。
    """
    c = COSTS
    fee = amount * c.commission + amount * c.transfer_fee
    if order["filled"] == 0:
        fee = max(amount * c.commission, c.min_commission) + amount * c.transfer_fee
    if sell:
        fee += amount * c.stamp_tax
    return fee


def _write_trade(con, order, shares, price, now, session, fee=None):
    amount = round(shares * price, 2)
    if fee is None:
        fee = engine._fees(amount, COSTS, order["side"] == "sell")
    fee = round(fee, 2)
    con.execute(
        "INSERT INTO sim_trades (id, order_id, created_at, trade_date, symbol, side, "
        "shares, price, amount, fee) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [_next_id(con, "sim_trades"), order["id"], now, session, order["symbol"],
         order["side"], shares, price, amount, fee])
    return amount, fee


def _place_order(con, sym, side, order_type, price, shares, now, session,
                 source="manual", condition_id=None, quote=None):
    if side not in ("buy", "sell"):
        raise ValueError("方向必须是 buy 或 sell")
    if order_type not in ("limit", "market"):
        raise ValueError("委托类型必须是 limit 或 market")
    if shares <= 0:
        raise ValueError("委托数量必须为正数")
    if side == "buy" and shares % LOT != 0:
        raise ValueError(f"买入数量必须是 {LOT} 的整数倍")
    if shares % 1 != 0:
        raise ValueError("委托数量必须是整数")
    shares = int(shares)

    quote = quote or _quote_map([sym]).get(sym) or {}
    qty_price = None
    if order_type == "limit":
        if price is None or float(price) <= 0:
            raise ValueError("限价委托必须填写委托价")
        price = _round_price(sym, price)
        down, up = _limits(quote, sym)
        if not (down <= price <= up):
            raise ValueError(f"委托价 {price} 超出涨跌停范围 {down}~{up}")
        qty_price = price
    else:
        best = _book_best(quote, side)
        ref = best["price"] if best else quote.get("price")
        if ref is None or not math.isfinite(float(ref)) or float(ref) <= 0:
            raise ValueError("无行情，市价委托暂不能提交")
        qty_price = float(ref)

    acc = _load_account(con)
    pos = _position_row(con, sym)
    if side == "sell":
        if pos is None or pos["available"] < shares:
            available = 0 if pos is None else pos["available"]
            raise ValueError(f"可卖数量不足：可卖 {available}，委托 {shares}")
        con.execute(
            "UPDATE sim_positions SET available = available - ?, "
            "updated_at = current_timestamp WHERE symbol = ?", [shares, sym])
        frozen = 0.0
    else:
        amount = qty_price * shares
        need = amount + engine._fees(amount, COSTS, False)
        if acc["cash"] < need - 1e-9:
            raise ValueError(f"可用资金不足：需要 {need:.2f} 元，可用 {acc['cash']:.2f} 元")
        con.execute(
            "UPDATE sim_account SET cash = cash - ?, frozen = frozen + ? WHERE id = 1",
            [need, need])
        frozen = need

    oid = _next_id(con, "sim_orders")
    con.execute(
        "INSERT INTO sim_orders (id, created_at, trade_date, symbol, side, order_type, "
        "price, shares, filled, avg_price, status, frozen_amount, source, condition_id, note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, '待成交', ?, ?, ?, NULL)",
        [oid, now, session, sym, side, order_type,
         price if order_type == "limit" else None, shares, frozen, source, condition_id])
    return oid


def place_order(symbol, side, order_type, price, shares, now=None, quotes=None):
    now = now or _now()
    with LOCK:
        con = connect()
        try:
            ensure(con)
            _tx(con)
            session = _session_date(now)
            sym = _to_symbol(symbol)
            quote = (quotes or {}).get(sym) or _quote_map([sym]).get(sym) or {}
            oid = _place_order(con, sym, side, order_type, price, shares, now, session,
                               quote=quote)
            con.execute("COMMIT")
            return _load_order(con, oid)
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()


def cancel_order(order_id, now=None):
    with LOCK:
        con = connect()
        try:
            ensure(con)
            _tx(con)
            order = _load_order(con, int(order_id))
            if order is None:
                raise ValueError(f"委托 {order_id} 不存在")
            if order["status"] not in ACTIVE:
                raise ValueError(f"委托当前状态为「{order['status']}」，不能撤单")
            _release_order(con, order, "已撤")
            con.execute("COMMIT")
            return _load_order(con, order["id"])
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()


def _fill(con, order, qty, price, now, session):
    """按成交量记账；返回实际成交股数，0 表示资金不足未成交。"""
    qty = int(min(qty, order["shares"] - order["filled"]))
    if qty <= 0:
        return 0
    acc = _load_account(con)
    if order["side"] == "buy":
        while qty > 0:
            amount = qty * price
            fee = _fill_fee(order, amount, False)
            if amount + fee <= order["frozen_amount"] + acc["cash"] + 1e-9:
                break
            qty -= LOT
        if qty <= 0:
            return 0
        amount = round(qty * price, 2)
        fee = round(_fill_fee(order, amount, False), 2)
        take = min(order["frozen_amount"], amount + fee)
        con.execute(
            "UPDATE sim_account SET cash = cash - ?, frozen = frozen - ? WHERE id = 1",
            [amount + fee - take, take])
        pos = _position_row(con, order["symbol"])
        old_shares = pos["shares"] if pos else 0
        old_cost = pos["cost"] if pos else 0.0
        new_shares = old_shares + qty
        new_cost = (old_shares * old_cost + amount + fee) / new_shares
        _save_position(con, order["symbol"], new_shares,
                       pos["available"] if pos else 0, round(new_cost, 4),
                       session, session)
        order["frozen_amount"] = max(0.0, order["frozen_amount"] - take)
    else:
        pos = _position_row(con, order["symbol"])
        if pos is None or pos["shares"] < qty:
            qty = pos["shares"] if pos else 0
            if qty <= 0:
                return 0
        amount = round(qty * price, 2)
        fee = round(_fill_fee(order, amount, True), 2)
        con.execute("UPDATE sim_account SET cash = cash + ? WHERE id = 1",
                    [amount - fee])
        left = pos["shares"] - qty
        if left <= 0:
            con.execute("DELETE FROM sim_positions WHERE symbol = ?", [order["symbol"]])
        else:
            _save_position(con, order["symbol"], left, pos["available"],
                           pos["cost"], pos["last_buy_date"], pos["roll_date"])

    _write_trade(con, order, qty, price, now, session, fee)
    order["filled"] += qty
    total = (order["avg_price"] or 0) * (order["filled"] - qty) + price * qty
    order["avg_price"] = round(total / order["filled"], 4)
    done = order["filled"] >= order["shares"]
    if done:
        # 买单价差/费用预留的剩余冻结全部退回
        if order["side"] == "buy" and order["frozen_amount"] > 0:
            con.execute(
                "UPDATE sim_account SET cash = cash + ?, frozen = frozen - ? WHERE id = 1",
                [order["frozen_amount"], order["frozen_amount"]])
            order["frozen_amount"] = 0.0
    con.execute(
        "UPDATE sim_orders SET filled = ?, avg_price = ?, status = ?, frozen_amount = ? "
        "WHERE id = ?",
        [order["filled"], order["avg_price"], "已成交" if done else "部分成交",
         order["frozen_amount"], order["id"]])
    return qty


def _match_order(con, order, quote, now, session):
    side = order["side"]
    best = _book_best(quote, side)
    if best is None:
        con.execute("UPDATE sim_orders SET note = ? WHERE id = ?",
                    ["无对手盘报价，等待成交" if side == "buy" else "无买方报价，等待成交",
                     order["id"]])
        return 0
    if order["order_type"] == "limit":
        crossed = (best["price"] <= order["price"]) if side == "buy" \
            else (best["price"] >= order["price"])
        if not crossed:
            return 0
    remaining = order["shares"] - order["filled"]
    qty = best["volume"] if best["volume"] > 0 else remaining
    return _fill(con, order, min(remaining, qty), best["price"], now, session)


def _trigger_condition(con, cond, now, session, quote):
    if cond["status"] != "监控中":
        return
    # 只用实时价判定触发；行情缺失就等下一次 tick，不能用昨收冒充现价。
    price = _live_price(quote)
    if price is None:
        return
    kind = cond["trigger_type"]
    hit = ((kind == "止盈" and price >= cond["trigger_price"])
           or (kind == "止损" and price <= cond["trigger_price"])
           or (kind == "突破" and price >= cond["trigger_price"]))
    if not hit:
        return
    try:
        oid = _place_order(
            con, cond["symbol"], cond["side"], cond["order_type"],
            cond["order_price"], cond["shares"], now, session,
            source="condition", condition_id=cond["id"], quote=quote)
        con.execute(
            "UPDATE sim_conditions SET status = '已触发', triggered_at = ?, "
            "order_id = ?, note = NULL WHERE id = ?", [now, oid, cond["id"]])
    except Exception as e:  # noqa: BLE001 — 触发失败要可见
        con.execute(
            "UPDATE sim_conditions SET status = '触发失败', triggered_at = ?, "
            "note = ? WHERE id = ?", [now, f"{type(e).__name__}: {e}", cond["id"]])


def tick(now=None, quotes=None):
    """撮合一轮：持仓跨日、委托失效、条件单触发、活动委托成交。

    行情请求在锁外完成：LOCK 内做 HTTP（timeout 15s）会把 place_order /
    get_state / /api/sim/state 全部卡住，前端 15 秒超时后重试还会排队堆积。
    锁外预取的行情最多比撮合时刻早一个请求时长，对近似撮合可接受。
    """
    now = now or _now()
    session = _session_date(now)
    if quotes is None and is_market_open(now):
        quotes = _quote_map(_pending_symbols(session))
    with LOCK:
        con = connect()
        try:
            ensure(con)
            _tx(con)
            _roll_positions(con, session)
            _expire_orders(con, session)
            if not is_market_open(now):
                con.execute("COMMIT")
                return {"open": False, "filled": 0, "triggered": 0}
            conds = con.execute(
                "SELECT id, symbol, side, trigger_type, trigger_price, order_type, "
                "order_price, shares, status FROM sim_conditions WHERE status = '监控中'"
            ).fetchall()
            orders = [o for o in _load_orders(con, active_only=True)
                      if o["trade_date"] == session]
            symbols = sorted({o["symbol"] for o in orders}
                             | {r[1] for r in conds})
            if quotes is None:
                quotes = _quote_map(symbols)
            filled = triggered = 0
            for r in conds:
                cond = {"id": int(r[0]), "symbol": r[1], "side": r[2],
                        "trigger_type": r[3], "trigger_price": float(r[4]),
                        "order_type": r[5], "order_price": r[6],
                        "shares": int(r[7]), "status": r[8]}
                before = con.execute(
                    "SELECT status FROM sim_conditions WHERE id = ?", [cond["id"]]
                ).fetchone()
                _trigger_condition(con, cond, now, session, quotes.get(cond["symbol"]) or {})
                after = con.execute(
                    "SELECT status FROM sim_conditions WHERE id = ?", [cond["id"]]
                ).fetchone()
                if before and after and before[0] != after[0] and after[0] == "已触发":
                    triggered += 1
            orders = [o for o in _load_orders(con, active_only=True)
                      if o["trade_date"] == session]
            if quotes is None:
                quotes = _quote_map([o["symbol"] for o in orders])
            for order in orders:
                quote = quotes.get(order["symbol"]) or {}
                filled += _match_order(con, order, quote, now, session)

            pos_syms = [r[0] for r in con.execute(
                "SELECT symbol FROM sim_positions").fetchall()]
            missing = [s for s in pos_syms if s not in quotes]
            if missing and quotes is not None:
                quotes.update(_quote_map(missing))
            prices = {}
            for s in pos_syms:
                px = _valuation_price(s, quotes.get(s) if quotes else {})
                if px is not None:
                    prices[s] = px
            con.execute(
                "INSERT INTO sim_equity (trade_date, equity) VALUES (?, ?) "
                "ON CONFLICT (trade_date) DO UPDATE SET equity = excluded.equity",
                [session, _equity(con, prices)])
            con.execute("COMMIT")
            return {"open": True, "filled": filled, "triggered": triggered}
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            con.close()


def add_condition(symbol, side, trigger_type, trigger_price, order_type,
                  price=None, shares=0, now=None):
    now = now or _now()
    valid = {"止盈": "sell", "止损": "sell", "突破": "buy"}
    if trigger_type not in valid:
        raise ValueError("触发类型必须是 止盈 / 止损 / 突破")
    if side != valid[trigger_type]:
        raise ValueError(f"{trigger_type} 的方向必须是 {valid[trigger_type]}")
    if order_type not in ("limit", "market"):
        raise ValueError("委托类型必须是 limit 或 market")
    if shares <= 0 or shares % 1 != 0:
        raise ValueError("委托数量必须为正整数")
    shares = int(shares)
    with LOCK:
        con = connect()
        try:
            ensure(con)
            _tx(con)
            sym = _to_symbol(symbol)
            quote = _quote_map([sym]).get(sym) or {}
            # 用实时价校验触发方向；拿不到实时价时跳过该校验，
            # 不能用昨收把合法的止损价误判成"高于现价"。
            cur = _live_price(quote)
            if trigger_price is None:
                raise ValueError("必须填写触发价")
            trig = _round_price(sym, trigger_price)
            if cur is not None:
                if trigger_type == "止盈" and trig <= cur:
                    raise ValueError("止盈触发价应高于现价")
                if trigger_type == "止损" and trig >= cur:
                    raise ValueError("止损触发价应低于现价")
                if trigger_type == "突破" and trig <= cur:
                    raise ValueError("突破买入触发价应高于现价")
            cond_price = None
            if order_type == "limit":
                if price is None:
                    raise ValueError("限价条件单必须填写委托价")
                cond_price = _round_price(sym, price)
            cid = _next_id(con, "sim_conditions")
            con.execute(
                "INSERT INTO sim_conditions (id, created_at, symbol, side, trigger_type, "
                "trigger_price, order_type, order_price, shares, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '监控中')",
                [cid, now, sym, side, trigger_type, trig, order_type,
                 cond_price, shares])
            con.execute("COMMIT")
            return _load_condition(con, cid)
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()


def _load_condition(con, cid):
    r = con.execute(
        "SELECT id, created_at, symbol, side, trigger_type, trigger_price, "
        "order_type, order_price, shares, status, triggered_at, order_id, note "
        "FROM sim_conditions WHERE id = ?", [cid]).fetchone()
    if not r:
        return None
    return {"id": int(r[0]), "created_at": r[1], "symbol": r[2], "side": r[3],
            "trigger_type": r[4], "trigger_price": float(r[5]), "order_type": r[6],
            "order_price": r[7], "shares": int(r[8]), "status": r[9],
            "triggered_at": r[10], "order_id": r[11], "note": r[12]}


def list_conditions():
    with LOCK:
        con = connect()
        try:
            ensure(con)
            rows = con.execute(
                "SELECT id, created_at, symbol, side, trigger_type, trigger_price, "
                "order_type, order_price, shares, status, triggered_at, order_id, note "
                "FROM sim_conditions ORDER BY id DESC").fetchall()
        finally:
            con.close()
    return [{"id": int(r[0]), "created_at": r[1], "symbol": r[2], "side": r[3],
             "trigger_type": r[4], "trigger_price": float(r[5]), "order_type": r[6],
             "order_price": r[7], "shares": int(r[8]), "status": r[9],
             "triggered_at": r[10], "order_id": r[11], "note": r[12]} for r in rows]


def cancel_condition(cid, now=None):
    with LOCK:
        con = connect()
        try:
            ensure(con)
            _tx(con)
            cond = _load_condition(con, int(cid))
            if cond is None:
                raise ValueError(f"条件单 {cid} 不存在")
            if cond["status"] != "监控中":
                raise ValueError(f"条件单当前状态为「{cond['status']}」，不能取消")
            con.execute("UPDATE sim_conditions SET status = '已取消' WHERE id = ?", [cid])
            con.execute("COMMIT")
            return _load_condition(con, cid)
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()


def list_trades(limit=200):
    with LOCK:
        con = connect()
        try:
            ensure(con)
            rows = con.execute(
                "SELECT id, order_id, created_at, trade_date, symbol, side, shares, "
                f"price, amount, fee FROM sim_trades ORDER BY id DESC LIMIT {int(limit)}"
            ).fetchall()
        finally:
            con.close()
    return [{"id": int(r[0]), "order_id": int(r[1]), "created_at": r[2],
             "date": r[3].isoformat(), "symbol": r[4], "side": r[5],
             "shares": int(r[6]), "price": float(r[7]), "amount": float(r[8]),
             "fee": float(r[9])} for r in rows]


def _equity(con, prices):
    acc = _load_account(con)
    rows = con.execute("SELECT symbol, shares, cost FROM sim_positions").fetchall()
    value = 0.0
    for sym, shares, cost in rows:
        px = prices.get(sym, float(cost))
        value += int(shares) * float(px)
    return round(acc["cash"] + acc["frozen"] + value, 2)


def get_state(now=None):
    with LOCK:
        now = now or _now()
        session = _session_date(now)
        con = connect()
        try:
            ensure(con)
            _tx(con)
            _roll_positions(con, session)
            _expire_orders(con, session)
            acc = _load_account(con)
            positions = con.execute(
                "SELECT symbol, shares, available, cost, last_buy_date "
                "FROM sim_positions ORDER BY symbol").fetchall()
            orders = _load_orders(con, limit=100)
            trades = con.execute(
                "SELECT id, order_id, created_at, trade_date, symbol, side, shares, "
                "price, amount, fee FROM sim_trades ORDER BY id DESC LIMIT 100").fetchall()
            conditions = con.execute(
                "SELECT id, created_at, symbol, side, trigger_type, trigger_price, "
                "order_type, order_price, shares, status, triggered_at, order_id, note "
                "FROM sim_conditions ORDER BY id DESC LIMIT 100").fetchall()
            curve = con.execute(
                "SELECT trade_date, equity FROM sim_equity ORDER BY trade_date").fetchall()
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    symbols = [r[0] for r in positions]
    quotes = _quote_map(symbols)
    prices = {}
    items = []
    market_value = 0.0
    for sym, shares, available, cost, last_buy_date in positions:
        quote = quotes.get(sym) or {}
        px = _valuation_price(sym, quote)
        if px is None:
            px = float(cost)
        market_value += int(shares) * px
        prices[sym] = px
        items.append({
            "symbol": sym, "shares": int(shares), "available": int(available),
            "cost": round(float(cost), 4), "price": round(float(px), 3),
            "market_value": round(int(shares) * float(px), 2),
            "pnl": round((float(px) - float(cost)) * int(shares), 2),
            "pnl_pct": round((float(px) / float(cost) - 1) * 100, 2) if cost else None,
            "last_buy_date": last_buy_date.isoformat() if last_buy_date else None,
        })
    equity = round(acc["cash"] + acc["frozen"] + market_value, 2)
    # 权益曲线只在交易时段写入：盘后 _session_date 已指向下一交易日，
    # 拿今天的收盘估值给"明天"写点，会在曲线上留下日期在未来、数值是旧价的失真点。
    if is_market_open(now):
        con = connect()
        try:
            con.execute(
                "INSERT INTO sim_equity (trade_date, equity) VALUES (?, ?) "
                "ON CONFLICT (trade_date) DO UPDATE SET equity = excluded.equity",
                [session, equity])
        finally:
            con.close()

    return {
        "equity": equity, "cash": round(acc["cash"], 2),
        "frozen": round(acc["frozen"], 2), "initial": round(acc["initial"], 2),
        "market_value": round(market_value, 2),
        "pnl": round(equity - acc["initial"], 2),
        "pnl_pct": round((equity / acc["initial"] - 1) * 100, 2) if acc["initial"] else None,
        "market_open": is_market_open(now), "session_date": session.isoformat(),
        "created_at": acc["created_at"].isoformat() if acc["created_at"] else None,
        "positions": items,
        "orders": [dict(o, created_at=o["created_at"].isoformat() if o["created_at"] else None,
                        trade_date=o["trade_date"].isoformat() if o["trade_date"] else None)
                   for o in orders],
        "trades": [{"id": int(r[0]), "order_id": int(r[1]),
                    "created_at": r[2].isoformat() if r[2] else None,
                    "date": r[3].isoformat(), "symbol": r[4], "side": r[5],
                    "shares": int(r[6]), "price": float(r[7]),
                    "amount": float(r[8]), "fee": float(r[9])} for r in trades],
        "conditions": [{"id": int(r[0]),
                        "created_at": r[1].isoformat() if r[1] else None,
                        "symbol": r[2], "side": r[3], "trigger_type": r[4],
                        "trigger_price": float(r[5]), "order_type": r[6],
                        "order_price": r[7], "shares": int(r[8]), "status": r[9],
                        "triggered_at": r[10].isoformat() if r[10] else None,
                        "order_id": r[11], "note": r[12]} for r in conditions],
        "curve": [{"date": d.isoformat(), "equity": round(float(e), 2)}
                  for d, e in curve],
    }


def get_quote(symbol):
    sym = _to_symbol(symbol)
    quote = _quote_map([sym]).get(sym) or {}
    if not quote or quote.get("price") is None:
        raise ValueError(f"{sym} 暂无实时行情，无法下单")
    down, up = _limits(quote, sym)
    pos = None
    with LOCK:
        con = connect()
        try:
            ensure(con)
            pos = _position_row(con, sym)
            acc = _load_account(con)
        finally:
            con.close()
    quote = dict(quote)
    quote.update({"symbol": sym, "limit_down": down, "limit_up": up,
                  "available": pos["available"] if pos else 0,
                  "shares": pos["shares"] if pos else 0,
                  "cash": round(acc["cash"], 2),
                  "tick": _tick_size(sym)})
    return quote
