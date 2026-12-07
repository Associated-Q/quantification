"""多周期分析：日线用完整书内规则，周线/月线用趋势与浪型做方向约束。

组合方式（大周期定方向，小周期定时点）：
- 月线趋势（MA12 与 MA24）权重 1.0
- 周线趋势（MA20 与 MA60）权重 0.75
- 周线浪型（若成立）权重 0.75
日线原有的书内规则保持原权重，最终合并成一个评分。
"""
import logging
import os
import sys
import threading

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import book_rules as br
import data_source
import realtime
import wave as wv

logger = logging.getLogger("technical-analysis.multi_tf")

# 列表计划摘要缓存：日线不变时结构（浪组/支撑簇）不需要每 15 秒重算；
# 现价偏离超过 0.5% 时重新算，避免盘中价格变动后还拿旧价位的建议。
_PLAN_CACHE = {}
_PLAN_CACHE_LOCK = threading.Lock()
PLAN_PRICE_TOL = 0.005
_PLAN_CACHE_MAX = 512

TABLES = {"day": "kline_daily", "week": "kline_weekly", "month": "kline_monthly"}
MIN_BARS = {"day": 70, "week": 70, "month": 30}
FETCH_COUNTS = {"day": 800, "week": 740, "month": 175}


def ensure(sym, period):
    """确保库里有该周期的数据，不够或日线过期就现拉一次（腾讯前复权）。

    写库串行化在 data_source.save 内部（全局写锁 + 事务），
    详情页 rt.history、AI 研判 _refresh 与本函数共用同一把锁。
    """
    table = TABLES[period]
    df = realtime.period_history(sym, table)
    last = None if df.empty else str(df["trade_date"].iloc[-1])[:10]
    stale = realtime.is_stale(sym, last, table)
    if len(df) < MIN_BARS[period] or stale:
        count = FETCH_COUNTS[period]
        data = data_source.fetch_kline(sym, period, count=count)
        data_source.save(data, table=table)
        df = realtime.period_history(sym, table)
    return df


def _trend(df, fast, slow, eps=0.01):
    """快慢均线方向；两者相距不足 eps（默认 1%）视为走平，避免零轴噪声翻转结论。"""
    if len(df) < slow + 2:
        return None
    c = df["close"].astype(float)
    mf, ms = float(c.rolling(fast).mean().iloc[-1]), float(c.rolling(slow).mean().iloc[-1])
    if pd.isna(mf) or pd.isna(ms) or not ms:
        return None
    spread = (mf - ms) / ms
    if abs(spread) < eps:
        up, state = None, "走平"
    else:
        up = mf > ms
        state = "多头" if up else "空头"
    return {"ma_fast": round(mf, 3), "ma_slow": round(ms, 3),
            "up": up, "state": state, "spread": round(spread * 100, 3),
            "bars": len(df)}


def action_for_score(score: float) -> tuple[str, float]:
    """评分到动作/参考仓位的统一映射；个股与基金持仓聚合共用同一口径。"""
    if score >= 2:
        return "加仓", 0.6
    if score >= 0.5:
        return "持有偏多", 0.45
    if score > -0.5:
        return "观望", 0.3
    if score > -2:
        return "减仓", 0.15
    return "清仓", 0.0


def _plan_key(symbol, day_df):
    last = ""
    if "trade_date" in day_df.columns and len(day_df):
        last = str(day_df["trade_date"].iloc[-1])[:10]
    return (symbol, last)


def _plan_lookup(key, price):
    with _PLAN_CACHE_LOCK:
        hit = _PLAN_CACHE.get(key)
    if hit and price and hit[0] > 0 and abs(price / hit[0] - 1) <= PLAN_PRICE_TOL:
        return hit[1]
    return None


def _plan_store(key, price, summary):
    with _PLAN_CACHE_LOCK:
        if len(_PLAN_CACHE) >= _PLAN_CACHE_MAX:
            _PLAN_CACHE.clear()
        _PLAN_CACHE[key] = (price, summary)


def cached_plan(symbol, day_date, price):
    """只读缓存；没算过返回 None，由调用方决定是否后台补算。"""
    if not price:
        return None
    return _plan_lookup((symbol, day_date or ""), price)


def _plan_summary(symbol, day_df, week_df, price, analysis, week_wave, day_wave):
    """列表计划摘要，按「标的 + 日线最后交易日」缓存，现价偏离 0.5% 才重算。"""
    key = _plan_key(symbol, day_df)
    hit = _plan_lookup(key, price)
    if hit is not None:
        return hit

    import gann7
    import plan as plan_mod
    try:
        gann = gann7.analyze(day_df)
    except ValueError as e:
        logger.warning("%s 江恩窗口不可用: %s", symbol, e)
        gann = None
    try:
        full = plan_mod.build(symbol, symbol, day_df, week_df, price, analysis, gann,
                              day_wave, week_wave)
        summary = plan_mod.summarize(full)
    except Exception as e:  # noqa: BLE001 — 摘要失败不能拖垮整行评分，但要显式报错
        logger.exception("%s 交易计划计算失败", symbol)
        return {"error": f"{type(e).__name__}: {e}"}
    _plan_store(key, price, summary)
    return summary


def plan_summary(symbol, price=None):
    """只算列表计划摘要，不做规则投票；供首次加载后的后台补算。

    与 /api/plan 用同一份 plan.build：方向、区间、失效位一致，只是不返回
    完整价位表，也不重复算日线规则评分。
    """
    day = ensure(symbol, "day")
    wk = ensure(symbol, "week")
    mo = ensure(symbol, "month")
    px = float(price if price is not None else day["close"].iloc[-1])
    key = _plan_key(symbol, day)
    hit = _plan_lookup(key, px)
    if hit is not None:
        return hit
    week_wave = wv.analyze_wave(wk)
    analysis = {"week": {"trend": _trend(wk, 20, 60), "wave": week_wave},
                "month": {"trend": _trend(mo, 12, 24)},
                "action": None}
    return _plan_summary(symbol, day, wk, px, analysis, week_wave,
                         wv.analyze_wave(day))


def analyze(symbol, price=None, cite=None):
    """日线完整书内规则 + 周/月趋势；计划摘要走 plan_summary，不阻塞列表首屏。"""
    day_df = ensure(symbol, "day")
    base = br.analyze(day_df, price, cite)

    out = {"day": base, "week": {}, "month": {}, "tf_votes": [], "notes": []}

    wk = ensure(symbol, "week")
    wt = _trend(wk, 20, 60)
    if wt:
        out["week"]["trend"] = wt
        if wt["up"] is None:
            out["notes"].append(f"周线 MA20/MA60 相差 {wt['spread']:+.2f}%，视为走平，不计方向")
        else:
            side = 1 if wt["up"] else -1
            base["votes"].append({
                "key": "tf_week", "rule": f"周线{wt['state']}排列",
                "side": side, "weight": 0.75, "book": "b2", "cite": "移动平均线",
                "evidence": f"周线 MA20 {wt['ma_fast']} {'>' if wt['up'] else '<'} MA60 {wt['ma_slow']}"
                            f"（差 {wt['spread']:+.2f}%，{wt['bars']} 周数据）", "page": None})
    ww = wv.analyze_wave(wk)
    out["week"]["wave"] = ww
    if ww.get("valid") and ww.get("sid"):
        base["votes"].append({
            "key": "tf_week_wave", "rule": f"周线波浪·{ww['position']}",
            "side": ww["sid"], "weight": 0.75, "book": "b5", "cite": "推动浪",
            "evidence": f"周线五浪结构，{ww['bars_since_last_pivot']} 周前完成，"
                        f"转折阈值 {int(ww['threshold_pct'] * 100)}%", "page": None})
    elif ww.get("valid"):
        out["notes"].append("周线五浪为失败五浪（浪5 未有效创新极值），不参与方向投票")

    mo = ensure(symbol, "month")
    mt = _trend(mo, 12, 24)
    if mt:
        out["month"]["trend"] = mt
        if mt["up"] is None:
            out["notes"].append(f"月线 MA12/MA24 相差 {mt['spread']:+.2f}%，视为走平，不计方向")
        else:
            side = 1 if mt["up"] else -1
            base["votes"].append({
                "key": "tf_month", "rule": f"月线{mt['state']}排列",
                "side": side, "weight": 1.0, "book": "b2", "cite": "移动平均线",
                "evidence": f"月线 MA12 {mt['ma_fast']} {'>' if mt['up'] else '<'} MA24 {mt['ma_slow']}"
                            f"（差 {mt['spread']:+.2f}%，{mt['bars']} 月数据）", "page": None})
    else:
        out["notes"].append("月线数据不足 24 根，未参与判断")

    # 大周期共振提示
    w_up = out["week"].get("trend", {}).get("up")
    m_up = out["month"].get("trend", {}).get("up")
    if w_up is not None and m_up is not None:
        if w_up == m_up:
            out["alignment"] = f"周线与月线同向{'向上' if w_up else '向下'}"
        else:
            out["alignment"] = "周线与月线方向分歧，信号减半处理"
    else:
        flat = [name for name, v in (("周线", w_up), ("月线", m_up)) if v is None]
        out["alignment"] = (f"{'、'.join(flat)}走平，未做共振判断"
                            if flat else "周期数据不完整，未做共振判断")

    score = round(sum(v["weight"] * v["side"] for v in base["votes"]), 2)
    action, pos = action_for_score(score)

    # 大周期定方向：极端动作必须有大周期确认，避免日线一天走势直接清仓/加仓
    ups = [v for v in (w_up, m_up) if v is not None]
    long_state = ("多头" if len(ups) == 2 and all(ups)
                  else "空头" if len(ups) == 2 and not any(ups)
                  else "走平/分歧")
    if action == "清仓" and long_state != "空头":
        action, pos = "减仓", 0.15
        out["notes"].append(f"周/月线为{long_state}，未确认空头，把「清仓」降为「减仓」")
    elif action == "加仓" and long_state != "多头":
        action, pos = "持有偏多", 0.45
        out["notes"].append(f"周/月线为{long_state}，未确认多头，把「加仓」降为「持有偏多」")

    base.update({"score": score, "action": action, "target_position": pos})

    if cite:
        for vt in base["votes"]:
            if vt.get("page"):
                continue
            try:
                hit = cite(vt["cite"], vt["book"])
                if hit:
                    vt["book"], vt["page"] = hit["book"], hit["page"]
            except Exception:
                pass

    out["action"] = action
    out["score"] = score
    out["target_position"] = pos
    out["votes"] = base["votes"]
    out["skipped"] = base.get("skipped", [])
    out["metrics"] = base.get("metrics", {})
    if "trade_date" in day_df.columns and len(day_df):
        out["metrics"]["trade_date"] = str(day_df["trade_date"].iloc[-1])[:10]
    out["wave"] = base.get("wave")
    return out
