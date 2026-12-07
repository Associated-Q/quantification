"""条件式计划：价位必须来自真实数据，方向跟随周月趋势，失效位在加仓区下方。"""
import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "quant"))

import plan  # noqa: E402
import wave as wv  # noqa: E402


def make_df(n=320, slope=0.25, amp=4.0):
    i = np.arange(n)
    close = 50 + slope * i + amp * np.sin(i / 9.0)
    return pd.DataFrame({
        "trade_date": pd.bdate_range("2024-01-02", periods=n),
        "open": close,
        "high": close + 1.2,
        "low": close - 1.2,
        "close": close,
        "volume": np.full(n, 1e6),
    })


def _wave_df(points, steps=8, tail=None):
    """按转折点价格构造走势，可追加一段尾部行情，用于浪组锚点测试。"""
    closes = []
    for a, b in zip(points, points[1:]):
        closes.extend(np.linspace(a, b, steps, endpoint=False))
    closes.append(points[-1])
    if tail:
        closes.extend(tail)
    rows = []
    prev = closes[0]
    for c in closes:
        rows.append({"open": prev, "close": c, "high": max(prev, c),
                     "low": min(prev, c), "volume": 1.0})
        prev = c
    return pd.DataFrame(rows)


def fake_analysis(up=True, action="加仓"):
    return {
        "week": {"trend": {"up": up, "ma_fast": 100.0, "ma_slow": 95.0, "bars": 80}},
        "month": {"trend": {"up": up, "ma_fast": 90.0, "ma_slow": 80.0, "bars": 40}},
        "action": action,
        "target_position": 0.6,
    }


def fake_gann(side=1):
    return {"asof": "2026-11-19", "current": {"side": side, "head": "处于江恩 7 循环窗口"},
            "anchors": [{"date": "2026-09-01", "price": 70.0, "label": "低点"}]}


def test_levels_are_real_and_split_around_price():
    day, week = make_df(), make_df(n=120, slope=0.5, amp=3.0)
    price = float(day["close"].iloc[-1])
    levels = plan.build_levels(price, plan._atr(day), day, week, {}, {}, fake_gann())
    assert levels["support"] and levels["resistance"]
    assert all(x["price"] < price and x["price"] > 0 for x in levels["support"])
    assert all(x["price"] > price and x["price"] > 0 for x in levels["resistance"])
    assert all(x["sources"] for x in levels["support"] + levels["resistance"])
    lo, hi = float(day["low"].min()), float(day["high"].max())
    for x in levels["support"] + levels["resistance"]:
        assert lo * 0.9 <= x["price"] <= hi * 1.1


def test_uptrend_plan_adds_on_pullback_with_stop_below():
    day, week = make_df(), make_df(n=120, slope=0.5, amp=3.0)
    price = float(day["close"].iloc[-1])
    out = plan.build("x", "测试", day, week, price, fake_analysis(True),
                     fake_gann(1), {}, {"valid": True, "direction": "上升", "pattern": "推动浪"})
    assert out["long"]["bias"] == "偏多"
    assert out["short"]["bias"] in ("偏多", "偏空", "分歧")
    assert out["levels"]["support"] and out["levels"]["resistance"]
    if out["long"]["add_zone"]:
        z = out["long"]["add_zone"]
        assert z["price"] < price
        if out["long"]["stop"]:
            assert out["long"]["stop"]["price"] <= z["low"] + 1e-9
    assert out["conditions"]
    assert "不构成投资建议" in out["disclaimer"]


def test_downtrend_plan_prefers_reducing_resistance():
    day = make_df(n=200, slope=-0.12, amp=4.0)
    week = make_df(n=120, slope=-0.30, amp=3.0)
    price = float(day["close"].iloc[-1])
    out = plan.build("x", "测试", day, week, price, fake_analysis(False, "减仓"),
                     fake_gann(-1), {}, {"valid": True, "direction": "下降", "pattern": "推动浪"})
    assert out["long"]["bias"] == "偏空"
    assert out["short"]["bias"] in ("偏多", "偏空", "分歧")
    if out["long"]["reduce_zone"]:
        assert out["long"]["reduce_zone"]["price"] > price


def test_missing_gann_and_invalid_waves_do_not_crash():
    day, week = make_df(), make_df(n=120)
    price = float(day["close"].iloc[-1])
    out = plan.build("x", "测试", day, week, price, fake_analysis(True),
                     None, {"valid": False, "why": "结构陈旧"},
                     {"valid": False, "why": "结构陈旧"})
    assert out["long"]["bias"] in ("偏多", "偏空", "分歧")
    assert any("江恩" not in w for w in out["warnings"])
    assert out["levels"]["support"]


def test_invalid_price_hard_errors():
    with pytest.raises(ValueError):
        plan.build_levels(0, 1.0, make_df(), make_df(), {}, {})


def test_long_plan_without_lower_support_does_not_crash():
    levels = {"support": [{"price": 95.0, "strength": 2.0, "sources": ["测试支撑"],
                           "bars_ago": 10, "distance_pct": -5.0, "distance_atr": 1.0}],
              "resistance": [], "atr": 2.0}
    out = plan._long_plan(levels, 100.0, 2.0, fake_analysis(True),
                          {"valid": True, "direction": "上升", "pattern": "推动浪"})
    assert out["bias"] == "偏多"
    # 下方没有更低的失效位：把止损压在加仓区下沿等于没有止损，宁可不给加仓区
    assert out["add_zone"] is None
    assert out["stop"] is None
    assert "失效位" in out["action"]


def test_stop_too_close_refuses_add_zone():
    # 加仓区下沿 94.5，最近的失效位 94.0 只差 0.5 ATR，一次正常回踩就打掉
    levels = {"support": [{"price": 95.0, "strength": 2.0, "sources": ["支撑"],
                           "bars_ago": 5, "distance_pct": -5.0, "distance_atr": 2.5},
                          {"price": 94.0, "strength": 2.0, "sources": ["支撑"],
                           "bars_ago": 20, "distance_pct": -6.0, "distance_atr": 3.0}],
              "resistance": [], "atr": 2.0}
    out = plan._long_plan(levels, 100.0, 2.0, fake_analysis(True), {})
    assert out["bias"] == "偏多"
    assert out["add_zone"] is None
    assert out["stop"] is None
    assert "失效位" in out["action"]


def test_overlapping_zones_keep_trend_side_only():
    # 加仓区 98.7~99.7 与减仓区 100.1~101.1 中心只差 1.4（不足 1 ATR）：
    # 同时给出会变成「回踩加、反弹减」的互相打架指令，只保留趋势方向的加仓区
    levels = {"support": [{"price": 99.2, "strength": 2.5, "sources": ["支撑"],
                           "bars_ago": 3, "distance_pct": -0.8, "distance_atr": 0.4},
                          {"price": 96.0, "strength": 3.0, "sources": ["支撑"],
                           "bars_ago": 30, "distance_pct": -4.0, "distance_atr": 2.0}],
              "resistance": [{"price": 100.6, "strength": 2.5, "sources": ["压力"],
                              "bars_ago": 3, "distance_pct": 0.6, "distance_atr": 0.3}],
              "atr": 2.0}
    out = plan._long_plan(levels, 100.0, 2.0, fake_analysis(True), {})
    assert out["add_zone"] is not None
    assert out["reduce_zone"] is None
    assert out["stop"]["price"] <= out["add_zone"]["low"] - 2.0 + 1e-9
    assert "过近" in out["action"] and "减仓" in out["action"]


def test_short_plan_overlapping_zones_keep_trend_side_only():
    levels = {"support": [{"price": 99.2, "strength": 2.5, "sources": ["支撑"],
                           "bars_ago": 3, "distance_pct": -0.8, "distance_atr": 0.4},
                          {"price": 96.0, "strength": 3.0, "sources": ["支撑"],
                           "bars_ago": 30, "distance_pct": -4.0, "distance_atr": 2.0}],
              "resistance": [{"price": 100.6, "strength": 2.5, "sources": ["压力"],
                              "bars_ago": 3, "distance_pct": 0.6, "distance_atr": 0.3}],
              "atr": 2.0}
    out = plan._short_plan(levels, 100.0, 2.0,
                           {"valid": False, "_ma20": 99.0, "_ma60": 98.0},
                           {"current": {"side": 0}})
    assert out["bias"] == "偏多"
    assert out["add_zone"] is not None
    assert out["reduce_zone"] is None
    assert "过近" in out["action"]


def test_gann_window_does_not_score_short_bias():
    # 江恩 7 循环实测无显著方向优势：只做时间提示，不能把 0.5 分凑成偏多
    levels = {"support": [], "resistance": [], "atr": 2.0}
    out = plan._short_plan(levels, 100.0, 2.0,
                           {"valid": False, "_ma20": 99.0, "_ma60": None},
                           {"current": {"side": 1, "head": "处于江恩 7 循环窗口"}})
    assert out["bias"] == "分歧"
    assert "江恩" in out["why"]
    assert out["gann"] == "处于江恩 7 循环窗口"


def test_disagreement_plan_has_no_actionable_zones():
    day, week = make_df(), make_df(n=120, slope=0.5, amp=3.0)
    price = float(day["close"].iloc[-1])
    analysis = {"week": {"trend": {"up": True}},
                "month": {"trend": {"up": False}},
                "action": "持有偏多", "target_position": 0.45}
    out = plan.build("x", "测试", day, week, price, analysis, None, {}, {})
    assert out["long"]["bias"] == "分歧"
    assert out["long"]["add_zone"] is None
    assert out["long"]["reduce_zone"] is None
    assert not any("长线加仓" in c or "长线减仓" in c for c in out["conditions"])
    assert out["long"]["action"].startswith("观望")


def test_fib_anchor_ignores_stale_wave_group():
    # 五浪在 300 多根前完成，不能拿它的斐波那契回撤位当现价支撑
    df = _wave_df([1.00, 0.80, 0.91, 0.66, 0.78, 0.60],
                  tail=list(np.linspace(0.60, 0.62, 300)))
    assert wv.wave_groups(df), "测试数据本身应能识别出一组浪"
    _a, _b, label = plan._fib_anchor(df, {})
    assert label == "最近波段"


def test_fib_anchor_keeps_fresh_wave_group():
    # 结构刚走完（终点在 15 根内）时仍优先用浪组锚点
    df = _wave_df([1.00, 0.80, 0.91, 0.66, 0.78, 0.60],
                  tail=list(np.linspace(0.60, 0.605, 5)))
    _a, _b, label = plan._fib_anchor(df, {})
    assert "五浪" in label


def test_narrow_range_disagreement_suggests_waiting():
    levels = {"support": [{"price": 99.0, "strength": 2.0, "sources": ["支撑"],
                           "bars_ago": 5, "distance_pct": -0.5, "distance_atr": 0.25}],
              "resistance": [{"price": 100.0, "strength": 2.0, "sources": ["压力"],
                              "bars_ago": 5, "distance_pct": 0.5, "distance_atr": 0.25}],
              "atr": 2.0}
    short = plan._short_plan(levels, 99.5, 2.0, {"valid": False},
                             {"current": {"side": 0}})
    assert short["bias"] == "分歧" and "太窄" in short["action"]
    assert short["add_zone"] is None and short["reduce_zone"] is None
    long_plan = plan._long_plan(
        levels, 99.5, 2.0,
        {"week": {"trend": {"up": True}},
         "month": {"trend": {"up": False, "ma_fast": 1, "ma_slow": 2}}}, {})
    assert long_plan["bias"] == "分歧" and "太窄" in long_plan["action"]
    assert long_plan["add_zone"] is None and long_plan["reduce_zone"] is None


def test_summary_returns_one_action_label():
    # 列表只给动作：偏多且确有加仓区才「加仓」，否则「持有偏多」；偏空「减仓」；分歧「观望」
    assert plan.summarize({"long": {"bias": "偏多",
                                    "add_zone": {"low": 9.4, "high": 9.5}}})["action"] == "加仓"
    assert plan.summarize({"long": {"bias": "偏多", "add_zone": None}})["action"] == "持有偏多"
    assert plan.summarize({"long": {"bias": "偏空"}})["action"] == "减仓"
    assert plan.summarize({"long": {"bias": "分歧"}})["action"] == "观望"


def test_summary_ignores_short_side():
    # 短线方向与价位只在详情页展示，不改变列表的一个动作标签
    s = plan.summarize({"long": {"bias": "偏多", "add_zone": None},
                        "short": {"bias": "偏空",
                                  "reduce_zone": {"low": 9.0, "high": 10.0}}})
    assert s == {"action": "持有偏多"}
