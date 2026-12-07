"""2026-12-08 审查修复的回归测试。

守住的口径：
- save() 拒绝空表/未知表名，DELETE+INSERT 原子（并发读不见 0 根）；
- 持仓行情缺失时不给加减手数，总资产标注不完整；
- 已识别标的但取数失败必须硬报错（QueryDataError），不静默降级成方法讲解；
- 非本机 Origin 的写请求 403；本机/无 Origin 放行；
- 行情缓存键与传入顺序无关；
- 分钟线无数据 404、上游故障 502、缺字段不落 500。
"""
import threading

import pandas as pd
import pytest
from fastapi import HTTPException

import app as webapp
import data_source as ds


def _bars(sym="sh600000", n=5, start="2026-01-01"):
    return pd.DataFrame({
        "symbol": [sym] * n,
        "trade_date": pd.date_range(start, periods=n, freq="D"),
        "open": [10.0] * n, "close": [10.0] * n,
        "high": [10.5] * n, "low": [9.5] * n, "volume": [1000.0] * n,
    })


# ---------- data_source.save ----------

def test_save_rejects_empty_and_unknown_table(tmp_path):
    db = str(tmp_path / "t.duckdb")
    with pytest.raises(ValueError):
        ds.save(pd.DataFrame(), db=db)
    with pytest.raises(ValueError):
        ds.save(None, db=db)
    with pytest.raises(ValueError):
        ds.save(_bars(), db=db, table="watchlist")


def test_save_replace_is_atomic_for_readers(tmp_path):
    """写入线程反复替换同一标的时，并发读不应看到 0 根（DELETE/INSERT 已包事务）。"""
    import duckdb

    db = str(tmp_path / "t.duckdb")
    ds.save(_bars(n=30), db=db)
    stop = threading.Event()
    empty_reads = []

    def reader():
        con = duckdb.connect(db)
        try:
            while not stop.is_set():
                n = con.execute(
                    "SELECT count(*) FROM kline_daily WHERE symbol = 'sh600000'"
                ).fetchone()[0]
                if n == 0:
                    empty_reads.append(n)
        finally:
            con.close()

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:
        for _ in range(25):
            ds.save(_bars(n=30), db=db)
    finally:
        stop.set()
        t.join(timeout=5)
    assert not empty_reads, "并发读看到了 DELETE 与 INSERT 之间的空窗口"


# ---------- 持仓 equity 完整性 ----------

def test_positions_missing_quote_suppresses_lots(monkeypatch):
    items = [
        {"symbol": "sh600000", "code": "600000", "name": "浦发", "shares": 1000,
         "cost": 10.0, "price": 10.0, "market_value": 10000.0, "pnl": 0.0, "pnl_pct": 0.0},
        {"symbol": "sh600519", "code": "600519", "name": "茅台", "shares": 100,
         "cost": 1500.0, "price": None, "market_value": None, "pnl": None, "pnl_pct": None},
    ]
    monkeypatch.setattr(webapp.pos, "get_cash", lambda: 50000.0)
    monkeypatch.setattr(webapp.pos, "list_positions", lambda: [dict(i) for i in items])
    monkeypatch.setattr(webapp.mtf, "analyze",
                        lambda sym, price, cite: {"action": "加仓", "target_position": 0.6})
    out = webapp.positions_list()
    assert out["equity_complete"] is False
    assert "sh600519" in out["warning"]
    for it in out["items"]:
        assert it["delta_lots"] is None and it["target_shares"] is None
    # 有报价的那只仍给规则方向
    assert out["items"][0]["rule_action"] == "加仓"


def test_positions_complete_equity_still_gives_lots(monkeypatch):
    items = [{"symbol": "sh600000", "code": "600000", "name": "浦发", "shares": 1000,
              "cost": 10.0, "price": 10.0, "market_value": 10000.0, "pnl": 0.0, "pnl_pct": 0.0}]
    monkeypatch.setattr(webapp.pos, "get_cash", lambda: 50000.0)
    monkeypatch.setattr(webapp.pos, "list_positions", lambda: [dict(i) for i in items])
    monkeypatch.setattr(webapp.mtf, "analyze",
                        lambda sym, price, cite: {"action": "加仓", "target_position": 0.6})
    out = webapp.positions_list()
    assert "equity_complete" not in out
    # equity=60000，目标 60% → 3600 股 → 相差 +26 手
    assert out["items"][0]["target_shares"] == 3600
    assert out["items"][0]["delta_lots"] == 26


# ---------- /api/ask 取数失败硬报错 ----------

def test_query_data_raises_when_symbol_resolved_but_fetch_fails(monkeypatch):
    import realtime as rt

    monkeypatch.setattr(rt, "resolve_symbol",
                        lambda q: {"symbol": "sh600519", "code": "600519", "name": "茅台"})
    def boom(codes):
        raise RuntimeError("上游超时")
    monkeypatch.setattr(rt, "fetch_quotes", boom)
    with pytest.raises(webapp.QueryDataError) as exc:
        webapp._query_data("600519 现在能加仓吗")
    assert exc.value.symbol == "sh600519"


def test_query_data_returns_none_when_no_symbol(monkeypatch):
    import realtime as rt

    monkeypatch.setattr(rt, "resolve_symbol", lambda q: None)
    assert webapp._query_data("什么是凯利公式") == (None, "", [])


def test_ask_endpoint_maps_query_error_to_503(monkeypatch):
    def boom(q):
        raise webapp.QueryDataError("sh600519", "RuntimeError: 上游超时")
    monkeypatch.setattr(webapp, "_query_data", boom)
    req = webapp.AskReq(query="600519 现在能加仓吗")
    with pytest.raises(HTTPException) as exc:
        webapp.ask(req)
    assert exc.value.status_code == 503
    assert exc.value.detail["symbol"] == "sh600519"


# ---------- 跨源写防护 ----------

def test_cross_origin_write_guard():
    from fastapi.testclient import TestClient

    with TestClient(webapp.app) as client:
        # 恶意站点 Origin 的写请求：进路由前被 403，即使 body 非法也不执行
        r = client.post("/api/sim/reset", json={"initial": 1},
                        headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        assert r.json()["error"] == "cross_origin_write"
        # 本机 Origin：过守卫（422 来自参数校验，说明已进路由）
        r = client.post("/api/sim/reset", json={"initial": -1},
                        headers={"Origin": "http://127.0.0.1:8000"})
        assert r.status_code == 422
        # 无 Origin（curl / 同源 / WebView）：过守卫
        r = client.post("/api/sim/reset", json={"initial": -1})
        assert r.status_code == 422
        # GET 不受限
        r = client.get("/api/health", headers={"Origin": "https://evil.example"})
        assert r.status_code == 200


# ---------- 行情缓存键 ----------

def test_cached_quotes_key_order_insensitive(monkeypatch):
    calls = []

    def fake_fetch(syms):
        calls.append(list(syms))
        return {s: {"symbol": s, "price": 1.0} for s in syms}

    monkeypatch.setattr(webapp.rt, "fetch_quotes", fake_fetch)
    webapp._cache.clear()
    a = webapp.cached_quotes(["sh600000", "sh600519"])
    b = webapp.cached_quotes(["sh600519", "sh600000"])
    assert a == b
    assert len(calls) == 1, "同一批标的因顺序不同重复打了行情接口"


# ---------- 分钟线错误分级 ----------

def test_minute_empty_maps_to_404(monkeypatch):
    def empty(sym, scale, datalen):
        raise ValueError(f"{sym} 无 {scale} 分钟数据")
    monkeypatch.setattr(ds, "fetch_minute", empty)
    with pytest.raises(HTTPException) as exc:
        webapp._chart_bars("sh600000", "m5", 200)
    assert exc.value.status_code == 404


def test_minute_upstream_failure_maps_to_502(monkeypatch):
    def boom(sym, scale, datalen):
        raise ConnectionError("connection reset")
    monkeypatch.setattr(ds, "fetch_minute", boom)
    with pytest.raises(HTTPException) as exc:
        webapp._chart_bars("sh600000", "m5", 200)
    assert exc.value.status_code == 502