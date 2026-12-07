"""把电脑上跑的那套代码与数据搬进 APK 的 python 目录。

产出（都在 app/src/main/python/server 下）：
    web/app.py, web/static/index.html
    quant/*.py + market.duckdb（sqlite 格式，文件名沿用旧名以免改代码）
    _distill/rag/search.py + children.jsonl + parents.jsonl
    _distill/out/b*.md（只有文件名有用，做成空壳省 5 MB）

用法： python prepare_assets.py [--clean]
"""
import argparse
import os
import shutil
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))          # 项目根
DEFAULT_DEST = os.path.join("app", "src", "main", "python", "server")

COPY_PY = ["data_source.py", "engine.py", "book_rules.py", "wave.py", "projection.py",
           "wave_ai.py", "plan.py", "gann7.py", "multi_tf.py", "paper.py",
           "position.py", "snapshot.py", "realtime.py", "ai_analyst.py",
           # 2026-12 新增：app.py 顶部 import personal_sim/fund_source，
           # position→fund_source、data_source→global_source（指数K线）也会连带加载；
           # 漏拷任何一个，安卓端启动即 ImportError。
           "personal_sim.py", "fund_source.py", "global_source.py"]


def say(msg):
    print("[assets] " + msg)


def to_sql_dates(df):
    """DuckDB 的 DATE 到 pandas 是 object(datetime.date)，统一写成字符串。"""
    import datetime as dt
    for col in df.columns:
        s = df[col]
        if str(s.dtype).startswith("datetime64"):
            if (s.dt.hour == 0).all() and (s.dt.minute == 0).all() and (s.dt.second == 0).all():
                df[col] = s.dt.strftime("%Y-%m-%d")
            else:
                df[col] = s.dt.strftime("%Y-%m-%d %H:%M:%S")
        elif s.dtype == object and len(s) and isinstance(s.iloc[0], (dt.date, dt.datetime)):
            df[col] = s.map(lambda v: v.isoformat(sep=" ") if isinstance(v, dt.datetime)
                            else (v.isoformat() if v is not None else None))
    return df


SQL_TYPES = {
    "INTEGER": "INTEGER", "BIGINT": "INTEGER", "SMALLINT": "INTEGER",
    "DOUBLE": "REAL", "FLOAT": "REAL", "DECIMAL": "REAL", "REAL": "REAL",
    "VARCHAR": "TEXT", "TEXT": "TEXT", "BLOB": "BLOB",
    "DATE": "DATE", "TIMESTAMP": "TIMESTAMP", "BOOLEAN": "INTEGER",
}


def build_market(src_db, out_db):
    """把 duckdb 里的表搬到 sqlite。

    类型名照抄 duckdb 的（DATE 就是 DATE），shim 打开时带 PARSE_DECLTYPES，
    读出来还是 datetime.date —— 上层代码里 .isoformat() 之类的调用才不会炸。
    """
    import datetime as dt
    import duckdb

    con = duckdb.connect(src_db, read_only=True)
    tables = [t for (t,) in con.execute("show tables").fetchall()]
    if os.path.exists(out_db):
        os.remove(out_db)
    sq = sqlite3.connect(out_db)
    total = 0
    for t in tables:
        cols = con.execute("describe %s" % t).fetchall()   # name, type, ...
        ddl_cols = []
        names = []
        for row in cols:
            name, dtype = row[0], str(row[1]).upper()
            names.append(name)
            ddl_cols.append("%s %s" % (name, SQL_TYPES.get(dtype, "TEXT")))
        sq.execute("CREATE TABLE %s (%s)" % (t, ", ".join(ddl_cols)))

        df = con.execute("select * from %s" % t).df()
        rows = []
        for rec in df[names].itertuples(index=False, name=None):
            out = []
            for v in rec:
                if isinstance(v, dt.datetime):
                    out.append(v.isoformat(sep=" "))
                elif isinstance(v, dt.date):
                    out.append(v.isoformat())
                elif v is None:
                    out.append(None)
                elif isinstance(v, (int, float, str)):
                    out.append(v)
                else:
                    out.append(str(v))
            rows.append(tuple(out))
        if rows:
            sq.executemany("INSERT INTO %s VALUES (%s)" % (t, ",".join("?" * len(names))), rows)
        total += len(rows)
        say("  %-18s %6d 行" % (t, len(rows)))
    # 行情表加索引，手机上一次查几百上千根 K 线才不至于全表扫
    for t in ("kline_daily", "kline_weekly", "kline_monthly"):
        try:
            sq.execute("CREATE INDEX IF NOT EXISTS idx_%s ON %s(symbol, trade_date)" % (t, t))
        except sqlite3.Error:
            pass
    sq.commit()
    sq.close()
    con.close()
    say("market 共 %d 行 -> %s (%.1f MB)" % (total, os.path.basename(out_db),
                                            os.path.getsize(out_db) / 1048576))


def main():
    global DEST
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean", action="store_true")
    ap.add_argument("--dest", default=os.path.join(HERE, DEFAULT_DEST),
                    help="server 目录落点（默认 app/src/main/python/server）")
    args = ap.parse_args()
    DEST = os.path.abspath(args.dest)

    if args.clean and os.path.isdir(DEST):
        shutil.rmtree(DEST)
    say("落点 %s" % DEST)

    for sub in ("web/static", "quant", "_distill/rag", "_distill/out"):
        os.makedirs(os.path.join(DEST, sub), exist_ok=True)

    say("拷贝后端代码")
    shutil.copy2(os.path.join(ROOT, "web", "app.py"), os.path.join(DEST, "web", "app.py"))
    shutil.copy2(os.path.join(ROOT, "web", "static", "index.html"),
                 os.path.join(DEST, "web", "static", "index.html"))
    for name in COPY_PY:
        src = os.path.join(ROOT, "quant", name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(DEST, "quant", name))
    shutil.copy2(os.path.join(ROOT, "_distill", "rag", "search.py"),
                 os.path.join(DEST, "_distill", "rag", "search.py"))

    say("拷贝检索索引")
    for name in ("children.jsonl", "parents.jsonl"):
        src = os.path.join(ROOT, "_distill", "rag", name)
        dst = os.path.join(DEST, "_distill", "rag", name)
        if os.path.exists(src):
            shutil.copy2(src, dst)
            say("  %s %.1f MB" % (name, os.path.getsize(dst) / 1048576))

    say("书目空壳（只用到文件名）")
    out_dir = os.path.join(DEST, "_distill", "out")
    n = 0
    for p in sorted(os.listdir(os.path.join(ROOT, "_distill", "out"))):
        if p.startswith("b") and p.endswith(".md"):
            open(os.path.join(out_dir, p), "w", encoding="utf-8").close()
            n += 1
    say("  %d 个 md" % n)

    say("转换行情库 duckdb -> sqlite")
    build_market(os.path.join(ROOT, "quant", "market.duckdb"),
                 os.path.join(DEST, "quant", "market.duckdb"))

    size = 0
    for dirpath, _, files in os.walk(DEST):
        for f in files:
            size += os.path.getsize(os.path.join(dirpath, f))
    say("资源合计 %.1f MB" % (size / 1048576))
    return 0


if __name__ == "__main__":
    sys.exit(main())
