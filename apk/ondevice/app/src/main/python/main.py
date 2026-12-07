"""离线版后端入口：在手机里起一个只监听 127.0.0.1 的 FastAPI 服务。

和电脑上跑的是同一份 app.py / quant / search 代码，只有两处落地适配：
1. duckdb 换成 shim/duckdb.py（sqlite 实现）；
2. 检索降级为纯 BM25（安卓上没有 torch，bge-small-zh 跑不了），接口形状不变。
"""
import json
import os
import sys
import threading

BASE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(BASE, "server")

# shim 必须排在前面，import duckdb 才会命中它
sys.path.insert(0, os.path.join(BASE, "shim"))
# 纯 Python 依赖（fastapi/uvicorn/pydantic/requests/jieba…）放在 _vendor，免掉 Chaquopy 的 pip
sys.path.insert(0, os.path.join(SERVER, "_vendor"))
sys.path.insert(0, os.path.join(SERVER, "web"))
sys.path.insert(0, os.path.join(SERVER, "quant"))
sys.path.insert(0, os.path.join(SERVER, "_distill", "rag"))

_state = {"thread": None, "port": 8000, "error": "", "server": None}
_applied = {"done": False}


def _patch_save():
    """data_source.save 用了 DuckDB 的 `SELECT ... FROM df`，这里换成 executemany。

    口径与电脑版一致：拒绝空表/未知表名，DELETE+INSERT 包在同一事务里，
    并发读不会看到"删了还没插"的空窗口；写库经 data_source._WRITE_LOCK 串行化。
    """
    import duckdb
    import data_source

    def save(df, db=None, table="kline_daily"):
        if df is None or df.empty:
            raise ValueError("save(%s): 传入空表，拒绝清空已有数据" % table)
        if table not in ("kline_daily", "kline_weekly", "kline_monthly"):
            raise ValueError("未知周期表: %s" % table)
        cols = ["symbol", "trade_date", "open", "close", "high", "low", "volume"]
        with data_source._WRITE_LOCK:
            con = duckdb.connect(db or data_source.DB)
            try:
                con.execute(
                    "CREATE TABLE IF NOT EXISTS %s ("
                    "symbol VARCHAR, trade_date DATE,"
                    "open DOUBLE, close DOUBLE, high DOUBLE, low DOUBLE, volume DOUBLE,"
                    "PRIMARY KEY (symbol, trade_date))" % table
                )
                sym = df["symbol"].iloc[0]
                rows = []
                for r in df[cols].itertuples(index=False):
                    rows.append((r[0], str(r[1])[:10], float(r[2]), float(r[3]),
                                 float(r[4]), float(r[5]), float(r[6])))
                con.execute("BEGIN TRANSACTION")
                try:
                    con.execute("DELETE FROM %s WHERE symbol = ?" % table, [sym])
                    con.executemany("INSERT INTO %s VALUES (?,?,?,?,?,?,?)" % table, rows)
                    con.execute("COMMIT")
                except Exception:
                    con.execute("ROLLBACK")
                    raise
                n = con.execute("SELECT count(*) FROM %s WHERE symbol = ?" % table,
                                [sym]).fetchone()[0]
                return n
            finally:
                con.close()

    data_source.save = save


def _patch_search():
    """把 S.Hybrid（BM25+向量+RRF）换成只用 BM25 的同形实现。"""
    import search as S

    class HybridLite:
        """接口对齐 S.Hybrid.search(query, top_k, books, sources, rrf_k)。"""

        def __init__(self, emb_path=None, model_name=None):
            self.idx = S.Index()
            self.backend = "bm25"

        def search(self, query, top_k=5, books=None, sources=None, rrf_k=60):
            cands = self.idx.search(query, max(top_k * 4, 20))
            out = []
            for rank, h in enumerate(cands, 1):
                parent = h["parent"]
                src = parent.get("source", "book")
                if sources and src not in sources:
                    continue
                if books:
                    book = parent.get("book", "")
                    if not any(book.startswith(b) for b in books):
                        continue
                out.append(dict(h, score=1.0 / (rrf_k + rank)))
                if len(out) >= top_k:
                    break
            return out

    S.Hybrid = HybridLite


def _apply():
    if _applied["done"]:
        return
    _patch_save()
    _patch_search()
    _applied["done"] = True


def start(port=8000, api_base="", api_key="", model=""):
    """由 Java 侧调用；返回字符串状态，真正的服务在后台线程里跑。"""
    try:
        port = int(port)
    except Exception:
        port = 8000
    if api_base:
        os.environ["OCR_API_BASE"] = api_base
    if api_key:
        os.environ["OCR_API_KEY"] = api_key
    if model:
        os.environ["LLM_MODEL"] = model
        os.environ["OCR_MODEL"] = model

    if _state["thread"] is not None:
        return "already-running"

    _state["port"] = port

    def _run():
        try:
            _apply()
            import app as web_app
            import uvicorn

            config = uvicorn.Config(web_app.app, host="127.0.0.1", port=port,
                                    log_level="warning", access_log=False)
            server = uvicorn.Server(config)
            # 非主线程不能装信号处理器，这里直接摘掉
            server.install_signal_handlers = lambda: None
            _state["server"] = server
            server.run()
        except BaseException as e:  # noqa: BLE001 - 把失败原因带回 Java 侧展示
            _state["error"] = "%s: %s" % (type(e).__name__, e)

    t = threading.Thread(target=_run, name="ta-uvicorn", daemon=True)
    t.start()
    _state["thread"] = t
    return "starting"


def status():
    ready = False
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % _state["port"],
                                    timeout=1) as r:
            ready = r.status == 200
    except Exception:
        ready = False
    return json.dumps({"ready": ready, "error": _state["error"],
                       "port": _state["port"]}, ensure_ascii=False)


def stop():
    server = _state.get("server")
    if server is not None:
        server.should_exit = True
    return "stopping"


def set_env(key, value):
    """运行中改模型配置：后端每次请求都现读 os.environ，不用重启引擎。"""
    key = str(key)
    value = "" if value is None else str(value)
    if value:
        os.environ[key] = value
    else:
        os.environ.pop(key, None)
    return "ok"
