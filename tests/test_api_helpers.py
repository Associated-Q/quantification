"""服务层纯函数测试：标的规范化、来源策略、持仓建议冲突标记。"""
import pytest
from fastapi import HTTPException

import app as webapp


def test_effective_sources_defaults_to_books():
    class Req:
        sources = None

    assert webapp._effective_sources(Req()) == ["book"]


def test_effective_sources_respects_explicit_choice():
    class Req:
        sources = ["qa", "comment"]

    assert webapp._effective_sources(Req()) == ["qa", "comment"]


def test_parse_symbol_supports_index_codes():
    assert webapp._parse_symbol("980120") == "cni980120"
    assert webapp._parse_symbol("931152") == "csi931152"
    assert webapp._parse_symbol("cni980120") == "cni980120"
    assert webapp._parse_symbol("csi931152") == "csi931152"
    with pytest.raises(ValueError):
        webapp._parse_symbol("not-a-code")


def test_watch_canonical_symbol_filters_unsupported_markets():
    assert webapp._canonical_watch_symbol("cni:980120") == "cni980120"
    assert webapp._canonical_watch_symbol("csi:931152") == "csi931152"
    assert webapp._canonical_watch_symbol("sz000300") == "sh000300"
    assert webapp._canonical_watch_symbol("sh600519") == "sh600519"
    assert webapp._canonical_watch_symbol("us:AAPL") is None
    assert webapp._canonical_watch_symbol("idx:HSI") is None


def test_normalize_symbol_accepts_code_and_prefixed():
    assert webapp._normalize_symbol("510300") == "sh510300"
    assert webapp._normalize_symbol("sz159915") == "sz159915"


def test_normalize_symbol_rejects_garbage():
    with pytest.raises(HTTPException) as exc:
        webapp._normalize_symbol("abc")
    assert exc.value.status_code == 422


def test_position_suggestion_flags_conflict():
    """规则说减仓、但仓位低于目标需要加仓时，必须标记冲突。"""
    text, conflict = webapp._position_suggestion("减仓", 10)
    assert text == "加 10 手" and conflict is True

    text, conflict = webapp._position_suggestion("减仓", -2)
    assert text == "减 2 手" and conflict is False


def test_position_suggestion_clear_position():
    text, conflict = webapp._position_suggestion("清仓", -3)
    assert text.startswith("清仓") and conflict is False


def test_position_suggestion_no_data():
    text, conflict = webapp._position_suggestion("观望", None)
    assert text == "暂无建议" and conflict is False


def _ohlc(points, steps=8):
    """按转折点构造单调走势，保证 ZigZag 在每个点转向。"""
    import numpy as np
    import pandas as pd

    closes = []
    for a, b in zip(points, points[1:]):
        closes.extend(np.linspace(a, b, steps, endpoint=False))
    closes.append(points[-1])
    rows, prev = [], closes[0]
    for c in closes:
        rows.append({"open": prev, "close": c, "high": max(prev, c),
                     "low": min(prev, c), "volume": 1.0})
        prev = c
    df = pd.DataFrame(rows)
    df["trade_date"] = pd.date_range("2026-01-01", periods=len(df), freq="D")
    return df


def test_wave_overlay_aligns_pivots_with_timestamps():
    df = _ohlc([1.00, 0.80, 0.91, 0.66, 0.78, 0.60])
    res = webapp.wv.analyze_wave(df)
    assert res["valid"] is True
    ov = webapp._wave_overlay(df, res, "trade_date")
    assert ov["valid"] is True and ov["candidate"] == []
    assert isinstance(ov["relaxed"], list)
    assert ov["groups"] and any(g.get("current") for g in ov["groups"])
    for g in ov["groups"]:
        for p in g["pivots"]:
            assert p["t"] == str(df["trade_date"].iloc[p["i"]])
    assert ov["fib"]["source"] == "wave"
    assert len(ov["fib"]["levels"]) == len(webapp.wv.FIB_RATIOS)


def test_wave_overlay_keeps_real_reason_and_swing_fib_when_invalid():
    df = _ohlc([1.00, 0.90, 0.99, 0.79, 0.92, 0.77])
    res = webapp.wv.analyze_wave(df)
    assert res["valid"] is False
    ov = webapp._wave_overlay(df, res, "trade_date")
    assert ov["valid"] is False and "浪4" in ov["why"]
    assert len(ov["candidate"]) == 6
    assert isinstance(ov["relaxed"], list)
    assert ov["fib"]["source"] in ("group", "swing")
    assert len(ov["fib"]["levels"]) == len(webapp.wv.FIB_RATIOS)


def test_facts_text_renders_gap_lower_and_upper():
    facts = {
        "ma5": 10.1, "ma20": 10.0, "ma60": 10.0, "ma250": None,
        "rsi14": 55.0, "volume_ratio": 1.2, "atr14": 0.5,
        "high_20d": 11.5, "low_20d": 9.5,
        "support": {"price": 9.5, "distance_atr": 3.4, "bars_ago": 5, "touches": 2},
        "resistance": {"price": 11.5, "distance_atr": 0.6, "bars_ago": 0, "touches": 1},
        "gap": {"has": True, "direction": "向上", "lower": 10.5, "upper": 11.0,
                "price": 10.75, "size": 0.5, "window": 10},
        "wave": {"valid": False, "why": "测试"},
    }
    data = {"name": "测试", "symbol": "sh600000", "price": 11.2,
            "change_pct": 1.0, "score": 1.0, "action": "持有偏多"}
    txt = webapp._facts_text(data, facts, {"target_position": 0.45, "votes": []}, [])
    assert "向上跳空：10.5~11.0" in txt


def test_resolve_symbol_handles_bare_and_embedded_codes(monkeypatch):
    import realtime as rt

    rt._RESOLVE_CACHE.clear()
    monkeypatch.setattr(
        rt, "_smartbox",
        lambda term: {"symbol": "sh600519", "code": "600519", "name": "贵州茅台", "type": "GP-A"}
        if "600519" in term else None)
    assert rt.resolve_symbol("600519")["symbol"] == "sh600519"
    assert rt.resolve_symbol("sh600519")["symbol"] == "sh600519"
    assert rt.resolve_symbol("600519现在怎么样")["symbol"] == "sh600519"
    assert rt.resolve_symbol("600519现在怎么样")["name"] == "贵州茅台"


def test_kc50_wave_and_hexagram_regressions():
    import os
    import sys
    import pandas as pd

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    from kc50.core import find_pivots
    from kc50.structs import analyze_wave, hexagram

    # 1) 上升五浪结束于 H，下降五浪结束于 L，两者都能被情形 A 识别
    p_up = pd.DataFrame([
        {"idx": 0, "kind": "L", "price": 100.0},
        {"idx": 5, "kind": "H", "price": 120.0},
        {"idx": 10, "kind": "L", "price": 110.0},
        {"idx": 15, "kind": "H", "price": 150.0},
        {"idx": 20, "kind": "L", "price": 135.0},
        {"idx": 25, "kind": "H", "price": 160.0},
    ])
    w_up = analyze_wave(p_up, 158.0)
    assert w_up["state"] == "推动浪第5浪结束（上涨）" and w_up["label_code"] == 5.0

    p_dn = pd.DataFrame([
        {"idx": 0, "kind": "H", "price": 160.0},
        {"idx": 5, "kind": "L", "price": 140.0},
        {"idx": 10, "kind": "H", "price": 150.0},
        {"idx": 15, "kind": "L", "price": 110.0},
        {"idx": 20, "kind": "H", "price": 125.0},
        {"idx": 25, "kind": "L", "price": 100.0},
    ])
    w_dn = analyze_wave(p_dn, 102.0)
    assert w_dn["state"] == "推动浪第5浪结束（下跌）" and w_dn["label_code"] == -5.0

    # 2) 动爻 1..6（含上卦 4/5/6 爻动）均不抛 IndexError
    seen_moving = set()
    for day in range(1, 13):
        hx = hexagram(pd.Timestamp(f"2026-11-{day:02d}"))
        seen_moving.add(hx["moving"])
        assert hx["name"] and hx["changed_name"] and hx["name"] != hx["changed_name"]
    assert seen_moving == {1, 2, 3, 4, 5, 6}

    # 3) 单调序列无分形转折点时返回带完整列的空 DataFrame，不抛 KeyError
    mono = pd.DataFrame({
        "date": pd.bdate_range("2026-01-01", periods=10),
        "high": [10, 9, 8, 7, 6, 5, 4, 3, 2, 1],
        "low": [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
        "close": [9.5] * 10,
        "atr14": [1.0] * 10,
    })
    empty_piv = find_pivots(mono)
    assert empty_piv.empty and "idx" in empty_piv.columns



def test_cite_does_not_block_on_index_build(monkeypatch):
    # 首屏自选不该等后台索引：索引未建好时直接返回 None，也不缓存空结果
    monkeypatch.delitem(webapp._state, "idx", raising=False)
    assert webapp.cite_index(wait=False) is None
    assert "idx" not in webapp._state
    assert webapp.cite("__非阻塞检查__", None, wait=False) is None
    assert "idx" not in webapp._state
