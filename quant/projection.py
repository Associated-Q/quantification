"""图表用的前瞻推演：预测浪路径 + 支撑/压力位。

与评分模块的边界：
- 本模块输出的每个数字都只用于画图，绝不进入评分、信号或交易计划，
  免得「推演」被当成「判断」；
- 预测浪只走书里最常见的两条路：五浪已完成后推 ABC 调整、浪1-4 完成后
  推浪5 目标再推 ABC；不做多解枚举，也不画「如果又创新高」的备选分支；
- 结构不成立时宁可不画：返回 ok=False 并写明原因，而不是硬凑一条线；
- 支撑/压力来自摆动点聚类、均线、斐波那契与近 120 日极值，规则与
  plan.py 一致（同一价位簇按 ATR 容差合并、按来源加权），但独立计算，
  因为它要跟着当前 K 线周期走（周线图不该用日线均线）。
"""
import math

import pandas as pd

import wave as wv

MAX_PROJ_BARS = 60          # 预测区最多占多少根，防止画到屏幕外
MIN_PROJ_BARS = 8
LEVEL_MAX = 3               # 支撑/压力各留几条
LEVEL_LOOKBACK = 250        # 摆动点回看根数
LEVEL_TOL_ATR = 0.25        # 同一价位簇的容差：ATR 与现价百分比取大者
PARTIAL_RECENT = 20         # 浪4 转折点在这么多根内才算「正在进行中的浪5」


# ------------------------------------------------------------------ 支撑/压力
def _swing_points(df, pct=None, lookback=LEVEL_LOOKBACK):
    """返回 [(绝对索引, 价格, 'H'|'L')]，索引对齐整段 df。

    找支撑/压力用的阈值比数浪小（1.2 ATR 而非 2.5 ATR）：聚类需要更多摆动点，
    数浪则要求级别足够，两者目的不同。
    """
    sub = df.tail(lookback).reset_index(drop=True)
    if pct is None:
        cur = float(df["close"].iloc[-1])
        atr = wv._atr(df)
        pct = min(0.08, max(0.03, 1.2 * atr / cur)) if cur > 0 else 0.05
    piv = wv.clean_zigzag(wv.zigzag(sub["high"].to_numpy(),
                                    sub["low"].to_numpy(), pct))
    off = len(df) - len(sub)
    return [(off + int(i), float(p), k) for i, p, k in piv], pct


def key_levels(df, structure=None, cur=None, atr=None, max_n=LEVEL_MAX):
    """把各路价位聚成带来源与强度的支撑/压力。

    structure 传当前五浪的六个端点 [(i, price), ...] 时，会把它的斐波那契
    回撤位也算进去（0.382 / 0.618 权重加倍），这是浪型给出的位置。
    """
    if df is None or len(df) < 20:
        return {"support": [], "resistance": [], "atr": None}
    close = df["close"].astype(float)
    cur = float(cur if cur is not None else close.iloc[-1])
    if not math.isfinite(cur) or cur <= 0:
        return {"support": [], "resistance": [], "atr": None}
    atr = float(atr if atr is not None else wv._atr(df))
    tol = max(LEVEL_TOL_ATR * atr, cur * 0.004)
    cands = []

    def add(price, source, weight):
        try:
            p = float(price)
        except (TypeError, ValueError):
            return
        if not math.isfinite(p) or p <= 0:
            return
        # 离现价太远的位置没有决策意义；区间放宽到 0.45~1.9 倍，
        # 是为了暴跌后仍能看到上方的密集成交区（那时全是压力）。
        if p < cur * 0.45 or p > cur * 1.9:
            return
        cands.append({"price": p, "source": source, "weight": float(weight)})

    for window, weight in ((20, 1.2), (60, 1.5), (250, 1.5)):
        if len(close) >= window:
            ma = close.rolling(window).mean().iloc[-1]
            if pd.notna(ma):
                add(ma, f"MA{window}", weight)

    piv, th = _swing_points(df)
    n = len(df)
    for i, price, kind in piv:
        age = n - 1 - i
        # 越近的转折点越有效；被反复触及的价格会在聚类里自然叠高强度
        weight = 1.0 + (0.4 if age <= 60 else 0.0) + (0.3 if age <= 20 else 0.0)
        add(price, "摆动高" if kind == "H" else "摆动低", weight)

    win = df.tail(120)
    add(float(win["low"].min()), "120日低", 1.0)
    add(float(win["high"].max()), "120日高", 1.0)

    if structure and len(structure) == 6:
        p0, p5 = float(structure[0][1]), float(structure[-1][1])
        for lv in wv.fib_levels(p0, p5):
            strong = lv["ratio"] in (0.382, 0.618)
            add(lv["price"], f"斐波{lv['ratio']:.3f}", 2.0 if strong else 1.0)

    clusters = []
    for c in sorted(cands, key=lambda x: x["price"]):
        if clusters and c["price"] - clusters[-1]["last"] <= tol:
            clusters[-1]["items"].append(c)
            clusters[-1]["last"] = c["price"]
        else:
            clusters.append({"last": c["price"], "items": [c]})

    out = []
    for cl in clusters:
        items = cl["items"]
        total = sum(x["weight"] for x in items)
        avg = sum(x["price"] * x["weight"] for x in items) / total
        sources, seen = [], set()
        for x in items:
            if x["source"] not in seen:
                seen.add(x["source"])
                sources.append(x["source"])
        out.append({
            "price": round(avg, 3),
            "strength": round(total, 1),
            "sources": sources[:4],
            "touches": len(items),
            "distance_pct": round((avg - cur) / cur * 100, 2),
            "distance_atr": round(abs(avg - cur) / atr, 2) if atr else None,
        })

    support = sorted([x for x in out if x["price"] < cur * 0.997],
                     key=lambda x: cur - x["price"])[:max_n]
    resistance = sorted([x for x in out if x["price"] > cur * 1.003],
                        key=lambda x: x["price"] - cur)[:max_n]

    # 摆动点跨过现价后角色反转：原来的高点被突破就是支撑，原来的低点跌破就是压力
    def relabel(items, swap_from, swap_to):
        for x in items:
            x["sources"] = [swap_to if s == swap_from else s for s in x["sources"]]

    relabel(support, "摆动高", "前高转支撑")
    relabel(resistance, "摆动低", "前低转压力")

    note = ""
    if not support:
        note = "现价下方没有历史支撑（正在创新低），跌破后只能靠前低延伸位判断"
    elif not resistance:
        note = "现价上方没有历史压力（正在创新高）"
    return {"support": support, "resistance": resistance,
            "atr": round(atr, 3) if atr else None,
            "tol": round(tol, 3), "swing_pct": round(float(th), 3),
            "price": round(cur, 3), "note": note}


# -------------------------------------------------------------------- 预测浪
def _leg_bars(span_bars, legs=5, lo=3, hi=15):
    try:
        v = int(round(float(span_bars) / max(1, legs)))
    except (TypeError, ValueError):
        v = 6
    return max(lo, min(hi, v))


def _partial(df, n, cur):
    """找「浪1-4 已完成、浪5 正在走」的结构，用来预测浪5 目标。

    只认最近 PARTIAL_RECENT 根内出现浪4 转折点、且现价已朝浪5 方向离开
    浪4 的形态；浪4 一旦被反向击穿就不算，避免把失败的第五浪继续推演。
    """
    best = None
    for th in wv._scan_pcts(df):
        piv = wv.clean_zigzag(wv.zigzag(df["high"].to_numpy(),
                                        df["low"].to_numpy(), th))
        if len(piv) < 5:
            continue
        for end in range(len(piv) - 1, 3, -1):
            p = piv[end - 4:end + 1]
            kinds = "".join(x[2] for x in p)
            if kinds not in ("LHLHL", "HLHLH"):
                continue
            up = kinds == "LHLHL"
            p0, p1, p2, p3, p4 = [x[1] for x in p]
            w1, w3 = abs(p1 - p0), abs(p3 - p2)
            if w3 <= w1:                       # 浪3 不能是最短的推动浪
                continue
            if up:
                ok = p2 > p0 and p3 > p1 and p4 > p1 and p4 < p3 and cur > p4
            else:
                ok = p2 < p0 and p3 < p1 and p4 < p1 and p4 > p3 and cur < p4
            if not ok:
                continue
            since = n - 1 - int(p[-1][0])
            if since > PARTIAL_RECENT:
                continue
            cand = {"points": [(int(i), float(v), k) for i, v, k in p],
                    "up": up, "end_i": int(p[-1][0]), "since": since, "th": th,
                    "span_bars": int(p[-1][0] - p[0][0])}
            if best is None or cand["since"] < best["since"]:
                best = cand
    return best


def _five_confidence(five):
    """5 段结构的置信度：结构成立且终点在评分新鲜度内才算「中」。

    评分路径只认终点在 RECENT_BARS 根内的结构；画图这边若把 17~120 根前的
    5 段也算「中」，会出现「评分不认、默认却照画」的矛盾。
    """
    if five.get("strict") and int(five.get("since", 10 ** 9)) <= wv.RECENT_BARS:
        return "中"
    return "低"


def _bad_rules(five):
    """把没通过的铁律翻成一句人话，给 note 用。"""
    up = five["up"]
    out = []
    for name, ok in (five["rules"] or {}).items():
        if ok:
            continue
        if name.startswith("浪2"):
            out.append("浪2 已越过起点" if up else "浪2 涨过了起点")
        elif name.startswith("浪4"):
            out.append("浪4 回到了浪1 的价格区")
        elif name.startswith("浪3"):
            out.append("浪3 是两段推动浪里更短的那段")
    return "；".join(out) or "比例不合"


def _five_swing(df, n, cur):
    """最近 6 个转折点若构成完整的 5 段式，就当作推演的基准。

    与 wave.analyze_wave 的分工：那边给评分用，必须过三条铁律；这里只服务
    画图与推演，认的是「图上确实走出了 5 段」——浪4 与浪1 重叠、浪3 略短
    这类瑕疵照认，但会在 note 里写明按推动浪不成立，并按 5 段结构处理。
    """
    if len(df) < 20:
        return None
    atr = wv._atr(df)
    best = None
    for th in wv._scan_pcts(df):
        piv = wv.clean_zigzag(wv.zigzag(df["high"].to_numpy(),
                                        df["low"].to_numpy(), th))
        if len(piv) < 6:
            continue
        for end in range(len(piv) - 1, 4, -1):
            p = piv[end - 5:end + 1]
            kinds = "".join(x[2] for x in p)
            if kinds not in ("LHLHLH", "HLHLHL"):
                continue
            up = kinds == "LHLHLH"
            vals = [float(x[1]) for x in p]
            span = max(vals) - min(vals)
            if span <= 0:
                continue
            # 级别：整段至少 8% 或 2.5 倍 ATR，和评分的口径一致
            if span < 0.08 * cur or (atr and span < 2.5 * atr):
                continue
            # 首尾必须是这段的极值，否则只是六段杂波
            if up:
                if vals[0] > min(vals) + 1e-9 or vals[-1] < max(vals) - 1e-9:
                    continue
                # 涨破浪5 高点（还在延伸）或跌回浪1 起点（整段推倒）都不认
                if cur > vals[-1] * 1.02 or cur < vals[0] * 0.98:
                    continue
            else:
                if vals[0] < max(vals) - 1e-9 or vals[-1] > min(vals) + 1e-9:
                    continue
                if cur < vals[-1] * 0.98 or cur > vals[0] * 1.02:
                    continue
            # 浪3 不越过浪1 终点，连"5 段"都算不上，只是来回震荡
            if up:
                if vals[3] <= vals[1] or vals[2] <= vals[0]:
                    continue
            elif vals[3] >= vals[1] or vals[2] >= vals[0]:
                continue
            since = n - 1 - int(p[-1][0])
            if since > 120:
                continue
            pattern, rules, _ = wv._structure(p, up)
            r2, r4, newext, legs = wv._ratios(p, up)
            if pattern is None:
                reason = _bad_rules({"up": up, "rules": rules})
            else:
                reason = wv._quality_reason(pattern, r2, r4, legs) or ""
            cand = {"points": [(int(i), v, k) for (i, v, k) in p],
                    "up": up, "vals": vals, "span": span, "since": since,
                    "span_bars": int(p[-1][0] - p[0][0]), "th": th,
                    "strict": pattern is not None and not reason,
                    "pattern": pattern, "rules": rules, "reason": reason}
            if best is None or cand["since"] < best["since"]:
                best = cand
    return best


def _swing_abc(df, n, cur):
    """最近一段 a→b 走完后，按这一段的斐波那契回撤推演。

    只画「回撤」不画「等幅延续」：一段下跌刚走完就按 AB=CD 再往下量一段，
    等于在最恐慌的位置看空，方向就错了。
    """
    sw = wv.last_swing(df)
    if not sw:
        return None
    a, b, th = sw
    if a[0] >= b[0]:
        return None
    swing = float(b[1]) - float(a[1])
    if swing == 0:
        return None
    return {"a": a, "b": b, "up": swing > 0, "span": abs(swing),
            "bars": int(max(3, min(20, round(b[0] - a[0])))), "pct": th}


def build_forecast(df, result, groups=None):
    """给出未来若干根的推演路径。

    返回 {"ok", "basis", "phase", "points": [...], "targets": [...],
          "bars", "note", "invalid_at"}；points 的 i 可以超过最后一根 K 线，
    前端据此把横轴向右延长。
    """
    if df is None or len(df) < 8:
        return {"ok": False, "why": "K 线不足 8 根，无法推演"}
    n = len(df)
    cur = float(df["close"].iloc[-1])
    if not math.isfinite(cur) or cur <= 0:
        return {"ok": False, "why": "现价不可用"}

    points, targets, note = [], [], ""
    basis, phase, confidence = "", "", "中"
    invalid_at = None

    def add_point(i, price, label, kind):
        points.append({"i": int(i), "price": round(float(price), 3),
                       "label": label, "kind": kind})

    valid = bool(result.get("valid")) and len(result.get("pivots") or []) == 6
    partial = None if valid else _partial(df, n, cur)
    five = None if (valid or partial) else _five_swing(df, n, cur)

    if valid:
        p = [(int(i), float(v)) for i, v in result["pivots"]]
        p0, p1, p2, p3, p4, p5 = [x[1] for x in p]
        up = p5 > p0
        span = abs(p5 - p0)
        leg = _leg_bars(p[-1][0] - p[0][0])
        turned = (cur < p5 * (1 - wv.TURN_PCT)) if up else (cur > p5 * (1 + wv.TURN_PCT))
        basis = f"当前{'上升' if up else '下降'}五浪"
        phase = "五浪已完成，推演 ABC 调整" if turned else "五浪末端，反转待确认"
        confidence = "较高" if turned else "中"
        invalid_at = {"price": round(p5, 3),
                      "label": "重回浪5终点则调整推演作废" if up else "重回浪5终点则反弹推演作废"}
    elif partial:
        p = partial["points"]
        p0, p1, p2, p3, p4 = [x[1] for x in p]
        up = partial["up"]
        w1 = abs(p1 - p0)
        basis = f"浪1-4 已完成（{partial['th']:.1%} 阈值）"
        phase = "浪5 进行中，推演目标后接 ABC"
        confidence = "中"
        t1 = p4 + (0.618 * w1 if up else -0.618 * w1)
        t2 = p4 + (w1 if up else -w1)
        t3 = p4 + (1.618 * w1 if up else -1.618 * w1)
        targets.extend([
            {"price": round(t1, 3), "label": "浪5 最小", "role": _role(t1, cur)},
            {"price": round(t2, 3), "label": "浪5 常规", "role": _role(t2, cur)},
            {"price": round(t3, 3), "label": "浪5 延伸", "role": _role(t3, cur)},
        ])
        leg = _leg_bars(partial["span_bars"], legs=4)
        reached = (cur >= t2) if up else (cur <= t2)
        if not reached:
            frac = abs(t2 - cur) / max(abs(t2 - p4), 1e-9)
            step = max(2, int(round(leg * max(0.25, min(1.0, frac)))))
            add_point(n - 1 + step, t2, "5", "impulse")
            p5 = t2
        else:
            p5 = cur
            note = "浪5 常规目标已在现价之上，直接推调整"
        span = abs(p5 - p0)
        invalid_at = {"price": round(p4, 3),
                      "label": "跌回浪4 低点则浪5 推演作废" if up else "涨回浪4 高点则浪5 推演作废"}
    elif five:
        # 图上确实走出了 6 个交替转折点（5 段），但可能过不了推动浪的铁律。
        # 这种情况仍然按「5 段已完成」推反向的 ABC，绝不顺着原方向再量一段。
        p0, p5 = five["vals"][0], five["vals"][-1]
        up = five["up"]
        span = five["span"]
        leg = _leg_bars(five["span_bars"])
        basis = f"最近 5 段{'上涨' if up else '下跌'}（{p0:.3f} → {p5:.3f}）"
        confidence = _five_confidence(five)
        if five.get("strict"):
            phase = "五段结构成立，推演 ABC 调整"
            note = ""
            invalid_at = {"price": round(p5, 3),
                          "label": "重回浪5终点则调整推演作废"}
        else:
            phase = ("五段下跌已完成，推演反弹" if not up else "五段上涨已完成，推演回撤")
            note = "该段没通过推动浪校验（%s），按 5 段结构推演" % (five.get("reason") or "比例不合")
            invalid_at = {"price": round(p5, 3),
                          "label": "跌破浪5 低点则反弹推演作废" if not up
                          else "突破浪5 高点则回撤推演作废"}
    else:
        groups = groups or []

        # 挑「还能用」的那组：终点没被价格穿透、且不算太旧。
        # 两个条件缺一不可 —— 走穿的结构代表数法已经错，太旧的结构跟现价无关。
        def bars_ago_of(g):
            return n - 1 - int(g["pivots"][-1][0])

        def broken(g):
            p0, p5 = g["pivots"][0][1], g["pivots"][-1][1]
            up = p5 > p0
            # 越过浪5 终点（还在延伸）或回到浪1 起点（整段被推倒），都算这组数法失效
            if up:
                return cur > p5 * 1.02 or cur < p0 * 0.98
            return cur < p5 * 0.98 or cur > p0 * 1.02

        # 「旧」要相对于结构自身的长度：周线上 280 周前结束的结构，
        # 按绝对根数看着不算多，实际上已经是五年前的事。要求终点落在
        # 结构自身时长的 80% 以内，另加绝对上下限兜底。
        def too_old(g):
            span_bars = max(1, int(g.get("span_bars") or (g["pivots"][-1][0] - g["pivots"][0][0])))
            limit = max(30, min(180, int(0.8 * span_bars)))
            return bars_ago_of(g) > limit

        fresh = [g for g in groups if not broken(g) and not too_old(g)]
        if fresh:
            g = max(fresh, key=lambda x: x["pivots"][-1][0])
            p = [(int(i), float(v)) for i, v, _ in g["pivots"]]
            p0, p5 = p[0][1], p[-1][1]
            up = p5 > p0
            span = abs(p5 - p0)
            leg = _leg_bars(g.get("span_bars") or (p[-1][0] - p[0][0]))
            bars_ago = n - 1 - p[-1][0]
            basis = f"最近一组{g['degree_name']}级别五浪（{bars_ago} 根前完成）"
            confidence = "低"
            if bars_ago <= 15:
                phase = "五浪刚完成，推演 ABC 调整"
                note = "结构刚刚走完，调整浪通常先回撤 38.2%"
            elif bars_ago <= 60:
                phase = f"五浪完成 {bars_ago} 根，推演剩余调整"
                note = "调整已在进行，目标按剩余幅度推算"
            else:
                phase = "结构已陈旧，按 ABC 调整粗略推演"
                note = "结构较旧，仅作形态参考，不构成判断"
            invalid_at = {"price": round(p5, 3), "label": "重回浪5终点则推演作废"}
        else:
            # 一组能用的浪组都没有：按最近一段已走完的波段做回撤推演。
            sw = _swing_abc(df, n, cur)
            if sw:
                a, b = sw["a"], sw["b"]
                p0, p5 = float(a[1]), float(b[1])
                up = sw["up"]
                span = sw["span"]
                leg = sw["bars"]
                basis = f"最近一波段回撤（{p0:.3f} → {p5:.3f}）"
                phase = ("上涨段已走完，推演回撤" if up else "下跌段已走完，推演反弹")
                confidence = "低"
                note = "没有可用浪组，只按这一段的高低点给回撤位，不含浪型判断"
                invalid_at = {"price": round(p0, 3),
                              "label": "回到这段起点（回撤走满）"}
            else:
                if not groups:
                    return {"ok": False, "why": "没有可用浪型，只画支撑/压力"}
                old = min(groups, key=bars_ago_of)
                why = (f"最近一组五浪在 {bars_ago_of(old)} 根前完成，价格已走穿这组结构，不据此推演"
                       if broken(old) else
                       f"最近一组五浪在 {bars_ago_of(old)} 根前完成，结构太旧，不据此推演")
                return {"ok": False, "why": why}

    # ---- 组装 ABC 三段
    # 逐段判断，不能单看「现价与目标的高低」：调整浪是 A↓B↑C↓ 的折返，
    # B 常常落在现价下方却还没轮到，必须先确认 A 已走完才轮到它。
    # 预算：一条腿的幅度不该超过该周期波动率的合理范围，否则画出来的线
    # 虽然「数学上」是 38.2% 回撤，现实中二三十根根本走不到（多为跨年级别结构）。
    atr = wv._atr(df)
    # 双重上限：波动率给的下限之外，再加一道 30% 的绝对上限，
    # 免得高波动标的画出「一步翻倍」的推演线
    budget = min(2.0 * atr * math.sqrt(max(6.0, leg * 2.2)), 0.30 * cur) if atr > 0 else None
    targets_prices = _abc_targets(p5, span, up)
    if budget and abs(targets_prices[0][1] - cur) > budget:
        # 38.2% 够不到时退到 23.6%，仍是斐波那契位，不算生造数字
        alt = _abc_targets(p5, span, up, ratio=0.236)
        if abs(alt[0][1] - cur) <= budget:
            targets_prices = alt
            note = (note + "；" if note else "") + "38.2% 回撤超出该周期波动率范围，改按 23.6% 推演"
    last_i = points[-1]["i"] if points else n - 1
    passed_until = True
    far = 0
    for label, price, mult in targets_prices:
        if budget and abs(price - cur) > budget:
            far += 1
            if not points:
                continue
            break
        leg_up = (label == "B") if up else (label != "B")
        reached = (cur >= price) if leg_up else (cur <= price)
        if passed_until and reached:
            continue                      # 这一段已经走完，从下一段接着画
        passed_until = False
        last_i += max(2, int(round(leg * mult)))
        add_point(last_i, price, label, "corrective")
        targets.append({"price": round(price, 3), "label": f"{label} 目标",
                        "role": _role(price, cur)})
    if far and not note:
        note = f"{far} 个目标位超出该周期波动率可及范围，未画"

    if not points:
        why = ("目标位超出该周期波动率可及范围，不画" if far
               else "调整目标均已在现价内走完，暂不推演")
        return {"ok": False, "why": why, "basis": basis, "phase": phase, "note": note}

    # 根数超预算就等比压缩，起点保持不动
    total = last_i - (n - 1)
    if total > MAX_PROJ_BARS:
        scale = MAX_PROJ_BARS / total
        for q in points:
            q["i"] = n - 1 + max(1, int(round((q["i"] - (n - 1)) * scale)))
        total = points[-1]["i"] - (n - 1)

    return {
        "ok": True, "basis": basis, "phase": phase, "confidence": confidence,
        "bars": int(max(MIN_PROJ_BARS, total)),
        "from": {"i": n - 1, "price": round(cur, 3)},
        "points": points, "targets": targets, "note": note,
        "invalid_at": invalid_at, "up": up,
    }


def _role(price, cur):
    return "support" if price < cur else "resistance"


def _abc_targets(p5, span, up, ratio=0.382):
    """A/B/C 三个目标价与各自大致耗时（相对单腿根数的倍数）。"""
    if up:
        a = p5 - ratio * span
        b = a + 0.5 * (p5 - a)
        c = a - 0.618 * (b - a)
    else:
        a = p5 + ratio * span
        b = a - 0.5 * (a - p5)
        c = a + 0.618 * (a - b)
    return [("A", a, 0.7), ("B", b, 0.5), ("C", c, 0.9)]
