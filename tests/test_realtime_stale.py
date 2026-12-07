"""周/月线的过期判定：周期内的数据不算过期，不能每次加载都重抓。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "quant"))

import realtime as rt  # noqa: E402


@pytest.fixture(autouse=True)
def _market_date(monkeypatch):
    monkeypatch.setattr(rt, "market_last_date", lambda ttl=600: "2026-12-07")


def test_daily_stale_when_behind_market():
    assert rt.is_stale("sh510300", "2026-12-04", "kline_daily") is True
    assert rt.is_stale("sh510300", "2026-12-07", "kline_daily") is False


def test_weekly_inside_period_is_fresh():
    # 12-04 是上一个完整周；周线在整个下周都不该被视为过期
    assert rt.is_stale("cni980120", "2026-12-04", "kline_weekly") is False
    # 落后一个完整周以上才重抓
    assert rt.is_stale("cni980120", "2026-11-27", "kline_weekly") is True


def test_monthly_inside_period_is_fresh():
    # 11-28 是上月最后一个交易日；12 月内不重抓
    assert rt.is_stale("csi931152", "2026-11-28", "kline_monthly") is False
    # 缺了上个月的数据才重抓
    assert rt.is_stale("csi931152", "2026-10-31", "kline_monthly") is True


def test_unknown_date_is_not_stale(monkeypatch):
    monkeypatch.setattr(rt, "market_last_date", lambda ttl=600: None)
    assert rt.is_stale("cni980120", "2026-12-04", "kline_weekly") is False
    assert rt.is_stale("cni980120", None, "kline_weekly") is False


def test_index_quote_fallback_uses_last_close(monkeypatch):
    # 官网行情未就绪时用日线最后收盘兜底，并标注行情日期
    import pandas as pd
    df = pd.DataFrame({"trade_date": ["2026-12-04", "2026-12-07"],
                       "close": [100.0, 102.0]})
    monkeypatch.setattr(rt, "period_history", lambda s, t="kline_daily": df)
    q = rt._fallback_index_quotes(["cni980120"])["cni980120"]
    assert q["price"] == 102.0
    assert q["change_pct"] == 2.0
    assert q["realtime"] is False
    assert q["price_date"] == "2026-12-07"


def test_long_stale_index_cache_is_not_marked_realtime(monkeypatch):
    """官网持续失败时，缓存价照给但不能再冒充实时价。"""
    import time

    monkeypatch.setattr(rt, "_INDEX_QUOTE_CACHE",
                        {"cni980120": {"symbol": "cni980120", "price": 100.0,
                                       "realtime": True, "price_date": None}})
    monkeypatch.setattr(rt, "_INDEX_QUOTE_FETCHED",
                        {"cni980120": time.time() - 3600})
    monkeypatch.setattr(rt, "_INDEX_QUOTE_TS", time.time() - 3600)
    monkeypatch.setattr(rt, "_INDEX_QUOTE_REFRESHING", True)   # 阻止真的起刷新线程
    q = rt._index_quotes(["cni980120"])["cni980120"]
    assert q["realtime"] is False
    assert q["stale_seconds"] >= 3000
    assert q["price_date"]                       # 补上抓取日期


def test_fresh_index_cache_keeps_realtime_flag(monkeypatch):
    import time

    monkeypatch.setattr(rt, "_INDEX_QUOTE_CACHE",
                        {"cni980120": {"symbol": "cni980120", "price": 100.0,
                                       "realtime": True, "price_date": None}})
    monkeypatch.setattr(rt, "_INDEX_QUOTE_FETCHED", {"cni980120": time.time() - 30})
    monkeypatch.setattr(rt, "_INDEX_QUOTE_TS", time.time() - 30)
    monkeypatch.setattr(rt, "_INDEX_QUOTE_REFRESHING", True)
    q = rt._index_quotes(["cni980120"])["cni980120"]
    assert q["realtime"] is True
    assert "stale_seconds" not in q
