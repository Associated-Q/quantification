"""用 sqlite3 顶替 DuckDB 的最小实现（只覆盖本项目实际用到的 API）。

项目里对 duckdb 的全部依赖：connect() / execute() / executemany 很少 / fetchone() /
fetchall() / df() / close()，SQL 也是标准写法（CREATE TABLE IF NOT EXISTS、INSERT OR REPLACE、
DELETE、UPDATE、JOIN、聚合、? 占位符）。唯一不标准的是 data_source.save() 里的
`INSERT ... SELECT ... FROM df`（DuckDB 的 DataFrame 替换扫描），那一处在 main.py 里被替换掉了。

数据库文件是打包时从 market.duckdb 转出来的 sqlite（同名文件，内容不同），日期一律存 TEXT。
"""
import datetime as dt
import os
import sqlite3
import threading

import pandas as pd


class Error(Exception):
    """对应 duckdb.Error。"""


class IOException(Error):
    """对应 duckdb.IOException（锁冲突等）。"""


# 库里 DATE / TIMESTAMP 列的声明类型由 prepare_assets.py 原样保留，
# 带上 PARSE_DECLTYPES 就能读回 datetime.date / datetime，和 duckdb 的行为一致
def _conv_date(raw):
    return dt.date.fromisoformat(raw.decode("utf-8")[:10])


def _conv_ts(raw):
    return dt.datetime.fromisoformat(raw.decode("utf-8"))


sqlite3.register_converter("DATE", _conv_date)
sqlite3.register_converter("TIMESTAMP", _conv_ts)
sqlite3.register_adapter(dt.date, lambda d: d.isoformat())
sqlite3.register_adapter(dt.datetime, lambda d: d.isoformat(sep=" "))


class _Cursor:
    def __init__(self, cur):
        self._cur = cur

    @property
    def description(self):
        return self._cur.description

    @property
    def rowcount(self):
        return self._cur.rowcount

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def fetchmany(self, n=1):
        return self._cur.fetchmany(n)

    def df(self):
        rows = self._cur.fetchall()
        cols = [d[0] for d in (self._cur.description or [])]
        return pd.DataFrame(rows, columns=cols)


class Connection:
    def __init__(self, path, read_only=False):
        if read_only and not os.path.exists(path):
            raise IOException("database does not exist: %s" % path)
        try:
            self._c = sqlite3.connect(str(path), isolation_level=None, timeout=5.0,
                                      check_same_thread=False,
                                      detect_types=sqlite3.PARSE_DECLTYPES)
        except sqlite3.Error as e:  # pragma: no cover - 只在文件损坏时出现
            raise IOException(str(e))
        self._lock = threading.RLock()
        if not read_only:
            with self._lock:
                try:
                    self._c.execute("PRAGMA journal_mode=WAL")
                    self._c.execute("PRAGMA synchronous=NORMAL")
                except sqlite3.Error:
                    pass

    def execute(self, sql, params=None):
        with self._lock:
            cur = self._c.cursor()
            cur.execute(sql, tuple(params) if params is not None else ())
            return _Cursor(cur)

    def executemany(self, sql, rows):
        with self._lock:
            cur = self._c.cursor()
            cur.executemany(sql, rows)
            return _Cursor(cur)

    def executescript(self, sql):
        with self._lock:
            cur = self._c.cursor()
            cur.executescript(sql)
            return _Cursor(cur)

    def commit(self):
        with self._lock:
            self._c.commit()

    def rollback(self):
        with self._lock:
            self._c.rollback()

    def close(self):
        with self._lock:
            try:
                self._c.close()
            except sqlite3.Error:
                pass


def connect(database=":memory:", read_only=False, config=None):
    return Connection(database, read_only=read_only)
