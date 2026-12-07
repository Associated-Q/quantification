"""预测浪：只画图不评分，但方向不能错——下降趋势中「浪5 进行中」必须能识别。"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "quant"))

import projection as proj  # noqa: E402


def _df(points, steps=8):
    """按给定转折点价格构造走势，保证 ZigZag 能在每个点转向。"""
    closes = []
    for a, b in zip(points, points[1:]):
        closes.extend(np.linspace(a, b, steps, endpoint=False))
    closes.append(points[-1])
    rows = []
    prev = closes[0]
    for c in closes:
        rows.append({"open": prev, "close": c,
                     "high": max(prev, c), "low": min(prev, c), "volume": 1.0})
        prev = c
    return pd.DataFrame(rows)


def test_partial_wave5_in_progress_downward():
    # 1.20 → 1.00 → 1.10 → 0.85 → 0.95，现价跌回 0.90：下降结构的浪5 正在进行。
    # 原来五种转折点拼成 "HLHLHL"（六个字符）永远匹配不上，下降方向这条路径是死代码。
    df = _df([1.20, 1.00, 1.10, 0.85, 0.95, 0.90])
    cur = float(df["close"].iloc[-1])
    partial = proj._partial(df, len(df), cur)
    assert partial is not None
    assert partial["up"] is False


def test_partial_wave5_in_progress_upward():
    # 上升结构的浪5 正在进行：每段都明显超过 ZigZag 阈值，浪3 长于浪1
    df = _df([0.80, 1.00, 0.91, 1.30, 1.12, 1.17])
    cur = float(df["close"].iloc[-1])
    partial = proj._partial(df, len(df), cur)
    assert partial is not None
    assert partial["up"] is True


def test_forecast_uses_downward_partial_structure():
    df = _df([1.20, 1.00, 1.10, 0.85, 0.95, 0.90])
    fc = proj.build_forecast(df, {})
    assert fc["ok"] is True
    assert fc["basis"].startswith("浪1-4")
    assert fc["up"] is False


def test_five_swing_confidence_requires_fresh_end():
    # 评分路径只认终点在 15 根内的结构；更旧的 5 段不能标「中」、默认画出
    assert proj._five_confidence({"strict": True, "since": 10}) == "中"
    assert proj._five_confidence({"strict": True, "since": 25}) == "低"
    assert proj._five_confidence({"strict": False, "since": 5}) == "低"


def test_stale_five_swing_forecast_is_low_confidence():
    # 5 段下跌在 25 根前结束，之后窄幅反弹（不产生新转折点）。
    df = _df([12.0, 10.0, 11.0, 8.5, 9.5, 8.0], steps=8)
    tail = np.linspace(8.0, 8.15, 26)[1:]
    prev = float(df["close"].iloc[-1])
    rows = []
    for c in tail:
        c = float(c)
        rows.append({"open": prev, "close": c,
                     "high": max(prev, c) + 0.10, "low": min(prev, c) - 0.10,
                     "volume": 1.0})
        prev = c
    df = pd.concat([df, pd.DataFrame(rows)], ignore_index=True)
    five = proj._five_swing(df, len(df), float(df["close"].iloc[-1]))
    assert five is not None and five["strict"] is True
    assert five["since"] > 15
    fc = proj.build_forecast(df, {})
    assert fc["ok"] is True
    assert fc["basis"].startswith("最近 5 段")
    assert fc["confidence"] == "低"

