"""个人模拟盘：委托、撮合、冻结、T+1、条件单都要能用注入的行情复现。"""
import os
import sys
from datetime import datetime

import duckdb
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "quant"))

import personal_sim as psim  # noqa: E402

DT = datetime(2026, 12, 8, 10, 0)       # 周二，交易时段
DT_NEXT = datetime(2026, 12, 9, 10, 0)


@pytest.fixture
def sim(tmp_path, monkeypatch):
    db = tmp_path / "sim.duckdb"
    monkeypatch.setattr(psim, "connect", lambda *a, **k: duckdb.connect(str(db)))
    monkeypatch.setattr(psim, "_last_close", lambda sym: None)
    q = {
        "symbol": "sh600000", "code": "600000", "name": "浦发银行",
        "price": 10.0, "prev_close": 10.0, "change_pct": 0.0,
        "bids": [{"price": 9.99, "volume": 100}],
        "asks": [{"price": 10.01, "volume": 100}],
    }
    monkeypatch.setattr(psim, "_quote_map",
                        lambda syms: {"sh600000": q} if "sh600000" in syms else {})
    psim.reset(1_000_000)
    yield q


def _state(now=DT):
    return psim.get_state(now=now)


def test_limit_buy_waits_then_fills_at_ask(sim):
    order = psim.place_order("600000", "buy", "limit", 10.00, 100, now=DT)
    assert order["status"] == "待成交"
    psim.tick(now=DT, quotes={"sh600000": sim})
    assert psim.get_state(now=DT)["orders"][0]["status"] == "待成交"

    sim["asks"] = [{"price": 9.95, "volume": 100}]
    psim.tick(now=DT, quotes={"sh600000": sim})
    st = _state()
    order = st["orders"][0]
    assert order["status"] == "已成交" and order["filled"] == 100
    assert order["avg_price"] == 9.95
    pos = st["positions"][0]
    assert pos["shares"] == 100 and pos["available"] == 0
    # 100 股 × 9.95 = 995，佣金最低 5 元 + 过户费 0.00995
    assert round(st["cash"], 2) == round(1_000_000 - 995 - 5.01, 2)


def test_t_plus_one_blocks_same_day_sell(sim):
    psim.place_order("600000", "buy", "market", None, 100, now=DT)
    psim.tick(now=DT, quotes={"sh600000": sim})
    with pytest.raises(ValueError, match="可卖数量不足"):
        psim.place_order("600000", "sell", "limit", 9.99, 100, now=DT)

    psim.tick(now=DT_NEXT, quotes={"sh600000": sim})
    st = _state(DT_NEXT)
    assert st["positions"][0]["available"] == 100
    psim.place_order("600000", "sell", "limit", 9.99, 100, now=DT_NEXT)
    psim.tick(now=DT_NEXT, quotes={"sh600000": sim})
    assert _state(DT_NEXT)["positions"] == []
    assert _state(DT_NEXT)["orders"][0]["status"] == "已成交"


def test_partial_fill_keeps_remainder(sim):
    sim["asks"] = [{"price": 10.01, "volume": 1}]      # 一档只有 1 手 = 100 股
    psim.place_order("600000", "buy", "limit", 10.01, 300, now=DT)
    psim.tick(now=DT, quotes={"sh600000": sim})
    order = _state()["orders"][0]
    assert order["status"] == "部分成交" and order["filled"] == 100
    psim.tick(now=DT, quotes={"sh600000": sim})
    assert _state()["orders"][0]["filled"] == 200
    assert _state()["orders"][0]["status"] == "部分成交"


def test_cancel_releases_frozen_cash(sim):
    order = psim.place_order("600000", "buy", "limit", 9.90, 100, now=DT)
    assert _state()["frozen"] > 0
    psim.cancel_order(order["id"])
    st = _state()
    assert st["frozen"] == 0
    assert st["cash"] == 1_000_000
    assert st["orders"][0]["status"] == "已撤"


def test_market_order_without_opponent_stays_pending(sim):
    sim["asks"] = []
    order = psim.place_order("600000", "buy", "market", None, 100, now=DT)
    psim.tick(now=DT, quotes={"sh600000": sim})
    order = _state()["orders"][0]
    assert order["status"] == "待成交" and order["filled"] == 0
    assert "无对手盘" in (order["note"] or "")


def test_rejects_price_outside_limit_and_bad_lot(sim):
    with pytest.raises(ValueError, match="涨跌停"):
        psim.place_order("600000", "buy", "limit", 11.50, 100, now=DT)
    with pytest.raises(ValueError, match="100 的整数倍"):
        psim.place_order("600000", "buy", "limit", 10.00, 150, now=DT)


def test_day_order_expires_and_unfreezes(sim):
    psim.place_order("600000", "buy", "limit", 9.90, 100, now=DT)
    psim.tick(now=datetime(2026, 12, 9, 8, 0), quotes={"sh600000": sim})
    st = _state(DT_NEXT)
    assert st["orders"][0]["status"] == "已失效"
    assert st["frozen"] == 0 and st["cash"] == 1_000_000


def test_condition_breakout_creates_and_fills_order(sim):
    cond = psim.add_condition("600000", "buy", "突破", 10.50, "market", None, 100, now=DT)
    assert cond["status"] == "监控中"
    sim["price"] = 10.60
    sim["asks"] = [{"price": 10.60, "volume": 100}]
    psim.tick(now=DT, quotes={"sh600000": sim})
    conds = _state()["conditions"]
    assert conds[0]["status"] == "已触发" and conds[0]["order_id"]
    assert _state()["positions"][0]["shares"] == 100


def test_condition_failure_is_visible(sim):
    psim.add_condition("600000", "sell", "止损", 9.50, "market", None, 100, now=DT)
    sim["price"] = 9.40
    sim["bids"] = [{"price": 9.40, "volume": 100}]
    psim.tick(now=DT, quotes={"sh600000": sim})
    cond = _state()["conditions"][0]
    assert cond["status"] == "触发失败"
    assert "可卖数量不足" in (cond["note"] or "")


def test_state_persists_across_reads(sim):
    psim.place_order("600000", "buy", "limit", 9.90, 100, now=DT)
    first = _state()
    second = _state()
    assert first["orders"][0]["id"] == second["orders"][0]["id"]
    assert first["initial"] == second["initial"] == 1_000_000


def test_tencent_five_level_parse():
    import realtime as rt
    parts = [""] * 40
    parts[9], parts[10] = "10.00", "12"
    parts[11], parts[12] = "9.99", "8"
    parts[19], parts[20] = "10.01", "5"
    parts[21], parts[22] = "10.02", "7"
    bids = rt._parse_levels(parts, 9)
    asks = rt._parse_levels(parts, 19)
    assert bids == [{"price": 10.0, "volume": 12}, {"price": 9.99, "volume": 8}]
    assert asks == [{"price": 10.01, "volume": 5}, {"price": 10.02, "volume": 7}]


def test_partial_fills_charge_min_commission_once(sim):
    """同一委托分多笔成交时，5 元最低佣金只能扣一次。"""
    sim["asks"] = [{"price": 10.01, "volume": 1}]     # 每 tick 只成交 1 手
    psim.place_order("600000", "buy", "limit", 10.01, 300, now=DT)
    psim.tick(now=DT, quotes={"sh600000": sim})
    psim.tick(now=DT, quotes={"sh600000": sim})
    st = _state()
    fees = sorted(t["fee"] for t in st["trades"])      # trades 按 id 倒序返回
    assert len(fees) == 2
    assert fees[0] < 1.0                              # 第二笔只按费率
    assert fees[1] == pytest.approx(5.01, abs=0.011)   # 首笔含 5 元最低佣金
    # 1,000,000 - 2×1001 - (5.01 + 0.26)；未成交部分的冻结仍在 frozen 里
    assert round(st["cash"] + st["frozen"], 2) == 997992.73


def test_condition_does_not_trigger_on_stale_close(sim, monkeypatch):
    """行情缺失时事件单不能拿昨收判定触发。"""
    monkeypatch.setattr(psim, "_last_close", lambda sym: 8.0)   # 昨收远低于止损价
    psim.add_condition("600000", "sell", "止损", 9.50, "market", None, 100, now=DT)
    stale = {"symbol": "sh600000", "price": None, "prev_close": 10.0}
    psim.tick(now=DT, quotes={"sh600000": stale})
    assert _state()["conditions"][0]["status"] == "监控中"


def test_etf_limit_band_uses_tick_precision(sim, monkeypatch):
    """ETF 涨跌停价是 3 位小数，不能按 0.01 取整放宽/收紧。"""
    etf = {"symbol": "sh510300", "code": "510300", "name": "沪深300ETF",
           "price": 1.005, "prev_close": 1.005,
           "asks": [{"price": 1.01, "volume": 10}],
           "bids": [{"price": 1.00, "volume": 10}]}
    monkeypatch.setattr(psim, "_quote_map", lambda syms: {"sh510300": etf})
    down, up = psim._limits(etf, "sh510300")
    assert (down, up) == (0.904, 1.106)       # 旧实现 up=round(1.1055,2)=1.11
    with pytest.raises(ValueError, match="涨跌停"):
        psim.place_order("510300", "buy", "limit", 1.108, 100, now=DT)
    assert psim.place_order("510300", "buy", "limit", 1.106, 100, now=DT)["status"] == "待成交"


def test_closed_state_does_not_write_next_session_equity(sim):
    """盘后 get_state 不得把今天的估值写成下一交易日的权益点。"""
    psim.place_order("600000", "buy", "market", None, 100, now=DT)
    psim.tick(now=DT, quotes={"sh600000": sim})
    after_close = datetime(2026, 12, 8, 15, 30)
    curve = {c["date"]: c["equity"] for c in psim.get_state(now=after_close)["curve"]}
    assert "2026-12-08" in curve          # 盘中 tick 写入的当日点仍在
    assert "2026-12-09" not in curve      # 盘后不得给下一交易日写点
