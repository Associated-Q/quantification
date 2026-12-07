"""逐个标的体检浪型：三档级别各画出几组、当前结构是否成立、为什么没画出来。

默认直接读本地服务的 /api/kline（和 App 里看到的是同一份数据：日线会拉长到 1600 根，
周/月线取库里全部），所以结论和界面一致；`--local` 则只读 market.duckdb（快，但日线只有 801 根）。

用法：
    python scripts/wave_audit.py                       # 全部标的 × 日/周/月，走接口
    python scripts/wave_audit.py --symbols watch       # 只看自选
    python scripts/wave_audit.py --periods day --local # 只读库，日线 801 根
    python scripts/wave_audit.py --csv a.csv
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections import Counter

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "quant"))

DB = os.path.join(ROOT, "quant", "market.duckdb")
API = "http://127.0.0.1:8000"
TABLES = {"day": "kline_daily", "week": "kline_weekly", "month": "kline_monthly"}
# 页面请求的 limit：四个周期都传 1600，周/月线本身没那么多根，自然截断
CHART_LIMIT = 1600
# 每个周期至少多少根才谈得上数浪
MIN_BARS = {"day": 250, "week": 60, "month": 24}


def _get(url, timeout=90):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def via_api(sym, period):
    d = _get("%s/api/kline/%s?period=%s&limit=%d" % (API, sym, period, CHART_LIMIT))
    w = d.get("wave") or {}
    degrees = {x["level"]: x["count"] for x in (w.get("degrees") or [])}
    groups = w.get("groups") or []
    bars = d.get("bars") or []
    fib = w.get("fib") or {}
    return {
        "bars": len(bars),
        "start": bars[0]["t"][:10] if bars else "",
        "end": bars[-1]["t"][:10] if bars else "",
        "valid": bool(w.get("valid")),
        "why": w.get("why") or "",
        "direction": w.get("direction") or "",
        "pattern": w.get("pattern") or "",
        "threshold_pct": None,
        "pivots": len(w.get("pivots") or []) if w.get("valid") else len(w.get("candidate") or []),
        "g_small": degrees.get(0, 0),
        "g_mid": degrees.get(1, 0),
        "g_big": degrees.get(2, 0),
        "n_groups": len(groups),
        "relaxed": len(w.get("relaxed") or []),
        "fib": fib.get("source") or "none",
        "last_group": max((g["pivots"][-1]["t"] for g in groups), default="")[:10],
    }


def via_local(sym, period):
    import duckdb
    import wave as wv

    con = duckdb.connect(DB, read_only=True)
    try:
        df = con.execute(
        "select trade_date, open, high, low, close, volume from %s "
            "where symbol = ? order by trade_date" % TABLES[period], [sym]).df()
    finally:
        con.close()
    if df.empty:
        return {"bars": 0, "start": "", "end": "", "valid": False, "why": "无数据",
                "direction": "", "pattern": "", "threshold_pct": None, "pivots": 0,
                "g_small": 0, "g_mid": 0, "g_big": 0, "n_groups": 0, "relaxed": 0,
                "fib": "none", "last_group": ""}
    df = df.tail(CHART_LIMIT).reset_index(drop=True)
    res = wv.analyze_wave(df)
    strict = wv.wave_groups(df)
    keys = {tuple(int(x[0]) for x in g["pivots"]) for g in strict}
    relaxed = [g for g in wv.wave_groups(df, strict=False)
               if tuple(int(x[0]) for x in g["pivots"]) not in keys]
    counts = {0: 0, 1: 0, 2: 0}
    for g in strict:
        counts[int(g["degree"])] += 1
    return {
        "bars": len(df),
        "start": str(df["trade_date"].iloc[0])[:10],
        "end": str(df["trade_date"].iloc[-1])[:10],
        "valid": bool(res.get("valid")), "why": res.get("why") or "",
        "direction": res.get("direction") or "", "pattern": res.get("pattern") or "",
        "threshold_pct": res.get("threshold_pct"),
        "pivots": len(res.get("pivots") or []),
        "g_small": counts[0], "g_mid": counts[1], "g_big": counts[2],
        "n_groups": len(strict), "relaxed": len(relaxed),
        "fib": "wave" if res.get("valid") else ("group" if strict else "swing"),
        "last_group": max((str(df["trade_date"].iloc[int(g["pivots"][-1][0])])[:10]
                           for g in strict), default=""),
    }


def verdict(row):
    total = row["g_small"] + row["g_mid"] + row["g_big"]
    if row["bars"] == 0:
        return "无数据"
    if row["bars"] < MIN_BARS[row["period"]]:
        return "数据太短"
    if row["valid"]:
        return "够：当前有有效五浪"
    if total > 0:
        return "够看历史：%d 组" % total
    if row["relaxed"]:
        return "只差比例校验"
    if row["fib"] == "swing":
        return "画不出浪"
    return "无可画"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--periods", default="day,week,month")
    ap.add_argument("--symbols", default="all", help="all | watch | 逗号分隔代码")
    ap.add_argument("--local", action="store_true", help="只读本地库，不走接口")
    ap.add_argument("--csv", default="")
    args = ap.parse_args()

    periods = [p.strip() for p in args.periods.split(",") if p.strip()]

    if args.symbols in ("all", "watch"):
        import duckdb
        con = duckdb.connect(DB, read_only=True)
        try:
            sql = ("select distinct symbol from kline_daily order by symbol"
                   if args.symbols == "all" else
                   "select distinct symbol from watch_group_map order by symbol")
            syms = [r[0] for r in con.execute(sql).fetchall()]
        finally:
            con.close()      # DuckDB 单写：别把只读连接挂在整个跑批期间
    else:
        syms = [s.strip() for s in args.symbols.split(",") if s.strip()]

    rows = []
    for sym in syms:
        for period in periods:
            try:
                row = via_local(sym, period) if args.local else via_api(sym, period)
            except Exception as e:                      # noqa: BLE001
                row = {"bars": 0, "start": "", "end": "", "valid": False,
                       "why": "取数失败 %s" % type(e).__name__, "direction": "",
                       "pattern": "", "threshold_pct": None, "pivots": 0,
                       "g_small": 0, "g_mid": 0, "g_big": 0, "n_groups": 0,
                       "relaxed": 0, "fib": "none", "last_group": ""}
            row.update(symbol=sym, period=period)
            row["verdict"] = verdict(row)
            rows.append(row)
        print("  完成 %s" % sym, flush=True)

    df = pd.DataFrame(rows)
    df = df[["symbol", "period", "bars", "start", "end", "valid", "why", "direction",
             "pattern", "pivots", "g_small", "g_mid", "g_big", "relaxed", "fib",
             "last_group", "verdict"]]

    show = df.copy()
    show["why"] = show["why"].fillna("").str.slice(0, 30)
    print()
    print(show.to_string(index=False, max_colwidth=32))

    print("\n=== 按周期 ===")
    for period in periods:
        sub = df[df.period == period]
        total = sub.g_small + sub.g_mid + sub.g_big
        print("%-5s 标的 %2d | 当前有效五浪 %2d | 一组都没有 %2d | 组数 中位 %4.1f / 合计 %3d "
              "| 大级别有组 %2d"
              % (period, len(sub), int(sub.valid.sum()), int((total == 0).sum()),
                 total.median(), int(total.sum()), int((sub.g_big > 0).sum())))

    print("\n=== 三档级别出组率（按 标的×周期 计）===")
    total = len(df)
    for name, col in (("小", "g_small"), ("中", "g_mid"), ("大", "g_big")):
        print("%s级别 %3d/%3d (%.0f%%)" % (name, int((df[col] > 0).sum()), total,
                                           (df[col] > 0).mean() * 100))

    print("\n=== 无效时的原因（前 6）===")
    bad = df[~df.valid]
    for why, cnt in Counter(bad.why.fillna("").str.slice(0, 34)).most_common(6):
        print("  %-36s %3d" % (why or "(空)", cnt))

    if args.csv:
        df.to_csv(args.csv, index=False, encoding="utf-8-sig")
        print("\nCSV ->", args.csv)


if __name__ == "__main__":
    main()
