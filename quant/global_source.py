"""A股之外的日线数据源：期货、美股、港股、日股、韩股、国证/中证指数。

腾讯/新浪的主接口只覆盖 A 股，港股和美股在腾讯上只有最近一两根日线，
因此这里按市场分别接免费公开接口，统一输出
[symbol, trade_date, open, close, high, low, volume]（前复权或交易所原始口径）。

用法：
    python quant/global_source.py us:AAPL hk:00700 jp:7203 kr:005930 \
        fut:RB0 fut:CL idx:N225 cni:980120 csi:931152

    python quant/global_source.py 特斯拉          # 名称搜索，列出候选
    python quant/global_source.py --search 创新药  # 显式搜索

代码写法：
    us:AAPL / AAPL          美股（新浪，全历史）
    hk:00700 / 00700        港股（腾讯，约 800 根）
    jp:7203 / 7203          日股（Yahoo!ファイナンス，匿名最多约 1 年）
    kr:005930               韩股（Naver，全历史）
    fut:RB0 / RB0           国内期货连续合约（新浪）
    fut:CL                  国际期货（新浪，CL/GC/SI/HG/NG/ES/NQ...）
    idx:HSI / idx:N225 / idx:KOSPI / idx:KOSDAQ / idx:DJI / idx:IXIC / idx:SPX
    cni:980120 / 980120     国证指数（国证官网，全历史）
    csi:931152 / 931152     中证指数（中证官网，全历史）
    sh600519 / 600519       A股（沿用 tencent/sina 主数据源）
"""
from __future__ import annotations

import ast
import csv
import io
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

import pandas as pd
import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
SINA_HEADERS = {**HEADERS, "Referer": "https://finance.sina.com.cn"}
CNI_HEADERS = {**HEADERS, "Referer": "https://www.cnindex.com.cn/"}
CSI_HEADERS = {**HEADERS, "Referer": "https://www.csindex.com.cn/"}
YJ_HEADERS = {**HEADERS, "Referer": "https://finance.yahoo.co.jp/"}
NAVER_HEADERS = {**HEADERS, "Referer": "https://finance.naver.com/"}

COLS = ["symbol", "trade_date", "open", "close", "high", "low", "volume"]

US_INDICES = {"DJI": ".DJI", "IXIC": ".IXIC", "SPX": ".INX", "NDX": ".NDX"}
KR_INDICES = {"KOSPI": "KOSPI", "KOSDAQ": "KOSDAQ"}
GLOBAL_FUTS = {
    "CL", "GC", "SI", "HG", "NG", "ZC", "ZS", "ZW", "SB", "KC", "CT",
    "CC", "ES", "NQ", "YM", "FDAX", "S", "C", "W", "LH", "LE", "HE",
}
CNI_PREFIXES = ("980",)
CSI_PREFIXES = ("930", "931", "932", "933", "950")


class SourceError(RuntimeError):
    """数据源返回空或结构异常。消息里点名市场与来源，避免静默返回空表。"""


def _get(url: str, params: dict, headers: dict, timeout: int = 20) -> requests.Response:
    last = None
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.6 * (attempt + 1))
    raise SourceError(f"请求失败 {url}: {type(last).__name__}: {last}")


def _post(url: str, data: dict, headers: dict, timeout: int = 20) -> requests.Response:
    last = None
    for attempt in range(3):
        try:
            r = requests.post(url, data=data, headers=headers, timeout=timeout)
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.6 * (attempt + 1))
    raise SourceError(f"请求失败 {url}: {type(last).__name__}: {last}")


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s or s in {"-", "--", "None", "null"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _frame(records: list[dict], symbol: str) -> pd.DataFrame:
    rows = []
    for r in records:
        o, h, low, c = (_num(r.get("open")), _num(r.get("high")),
                        _num(r.get("low")), _num(r.get("close")))
        if None in (o, h, low, c):
            continue
        d = str(r.get("trade_date", ""))[:10]
        try:
            d = pd.Timestamp(d).strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            continue
        rows.append({"symbol": symbol, "trade_date": d, "open": o, "close": c,
                     "high": h, "low": low, "volume": _num(r.get("volume"))})
    if not rows:
        raise SourceError(f"{symbol}: 数据源返回空或 OHLC 全为空")
    df = pd.DataFrame(rows, columns=COLS)
    df = df.drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date")
    return df.reset_index(drop=True)


def _literal_array(text: str) -> list:
    """新浪 JSONP / Naver JS 数组：去掉注释和 `var _=(...)` 外壳后取数组。"""
    m = re.search(r"(?:var\s+_\s*=\s*)?\((.*)\)\s*;?\s*$", text, re.S)
    body = (m.group(1) if m else text).strip()
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        pass
    # 新浪空值用 JS 的 null；Naver 用单引号。统一成 Python 字面量再解析。
    body = re.sub(r"\bnull\b", "None", body)
    body = re.sub(r"\btrue\b", "True", body)
    body = re.sub(r"\bfalse\b", "False", body)
    return ast.literal_eval(body)


# ---------------------------------------------------------------- A 股 / 港股

def _tencent_daily(sym: str, period: str = "day", count: int = 800,
                   adjust: str = "qfq") -> pd.DataFrame:
    r = _get("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get",
             {"param": f"{sym},{period},,,{count},{adjust}"}, HEADERS)
    node = (r.json().get("data") or {}).get(sym) or {}
    bars = node.get(f"{adjust}{period}") or node.get(period) or []
    if not bars:
        raise SourceError(f"腾讯 {sym}: 无 {period} K 线（代码不存在或未覆盖）")
    recs = [{"trade_date": b[0], "open": b[1], "close": b[2],
             "high": b[3], "low": b[4], "volume": b[5]} for b in bars]
    return _frame(recs, sym)


def _cn_daily(code: str, period: str, count: int) -> pd.DataFrame:
    code = code.strip()
    if code[:2] in ("sh", "sz", "bj"):
        return _tencent_daily(code, period, count)
    if code[0] in "659":
        return _tencent_daily("sh" + code, period, count)
    if code[0] in "4278":
        try:
            return _tencent_daily("bj" + code, period, count)
        except SourceError:
            return _tencent_daily("sz" + code, period, count)
    # 000xxx 既可能是深市个股，也可能是沪市指数（000300 沪深300），先深后沪。
    if code[0] == "0":
        try:
            return _tencent_daily("sz" + code, period, count)
        except SourceError:
            return _tencent_daily("sh" + code, period, count)
    return _tencent_daily("sz" + code, period, count)


def _hk_daily(code: str, count: int, period: str = "day") -> pd.DataFrame:
    code = re.sub(r"\D", "", code)
    if len(code) > 5:
        raise SourceError(f"港股代码应为 5 位数字: {code}")
    return _tencent_daily("hk" + code.zfill(5), period, count)


# ------------------------------------------------------------------- 美股 / 韩股

def _sina_us_daily(ticker: str, count: int) -> pd.DataFrame:
    ticker = ticker.upper()
    r = _get("https://stock.finance.sina.com.cn/usstock/api/jsonp.php/"
             "var%20_=/US_MinKService.getDailyK",
             {"symbol": ticker}, SINA_HEADERS)
    arr = _literal_array(r.text)
    if not arr:
        raise SourceError(f"新浪美股 {ticker}: 返回空（代码可能不存在）")
    recs = [{"trade_date": x.get("d"), "open": x.get("o"), "high": x.get("h"),
             "low": x.get("l"), "close": x.get("c"), "volume": x.get("v")}
            for x in arr]
    return _frame(recs, "us:" + ticker).tail(count).reset_index(drop=True)


def _naver_daily(symbol: str, count: int) -> pd.DataFrame:
    today = datetime.now().strftime("%Y%m%d")
    r = _get("https://api.finance.naver.com/siseJson.naver",
             {"symbol": symbol, "requestType": "1", "startTime": "19900101",
              "endTime": today, "timeframe": "day"}, NAVER_HEADERS)
    arr = _literal_array(r.text)
    if not arr or len(arr) < 2:
        raise SourceError(f"Naver {symbol}: 返回空（代码可能不存在）")
    recs = []
    for row in arr[1:]:
        if len(row) < 6 or not re.fullmatch(r"\d{8}", str(row[0])):
            continue
        recs.append({"trade_date": str(row[0]), "open": row[1], "high": row[2],
                     "low": row[3], "close": row[4], "volume": row[5]})
    return _frame(recs, "kr:" + symbol).tail(count).reset_index(drop=True)


# ---------------------------------------------------------------------- 日股

_YJ_ROW = re.compile(r'\\"date\\":\\"(\d{4}-\d{2}-\d{2})\\",'
                     r'\\"values\\":\[(.*?)\]\}')
_YJ_VALUE = re.compile(r'\\"value\\":\\"([^"]*)\\"')


def _yahoo_jp_daily(code: str, count: int, max_pages: int = 40) -> pd.DataFrame:
    code = re.sub(r"\D", "", code)
    ticker = f"{code}.T"
    recs: dict[str, dict] = {}
    for page in range(1, max_pages + 1):
        r = _get("https://finance.yahoo.co.jp/quote/{}/history".format(ticker),
                 {"page": page}, YJ_HEADERS)
        rows = _YJ_ROW.findall(r.text)
        if not rows:
            if page == 1:
                raise SourceError(f"Yahoo!ファイナンス {ticker}: 页面无历史数据（代码可能不存在）")
            break
        new = 0
        for d, blob in rows:
            if d in recs:
                continue
            vals = _YJ_VALUE.findall(blob)
            if len(vals) < 5:
                continue
            recs[d] = {"trade_date": d, "open": vals[0], "high": vals[1],
                       "low": vals[2], "close": vals[3], "volume": vals[4]}
            new += 1
        if not new:
            break
        time.sleep(0.3)
    return _frame(list(recs.values()), "jp:" + code).tail(count).reset_index(drop=True)


# ------------------------------------------------------------------- 国内期货

def _cn_fut_daily(symbol: str, count: int) -> pd.DataFrame:
    symbol = symbol.upper()
    r = _get("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
             "var%20_=/InnerFuturesNewService.getDailyKLine",
             {"symbol": symbol}, SINA_HEADERS)
    arr = _literal_array(r.text)
    if not arr:
        raise SourceError(f"新浪国内期货 {symbol}: 返回空（代码可能不存在）")
    recs = [{"trade_date": x.get("d"), "open": x.get("o"), "high": x.get("h"),
             "low": x.get("l"), "close": x.get("c"), "volume": x.get("v")}
            for x in arr]
    return _frame(recs, "fut:" + symbol).tail(count).reset_index(drop=True)


def _global_fut_daily(symbol: str, count: int) -> pd.DataFrame:
    symbol = symbol.upper()
    r = _get("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
             "var%20_=/GlobalFuturesService.getGlobalFuturesDailyKLine",
             {"symbol": symbol}, SINA_HEADERS)
    arr = _literal_array(r.text)
    if not arr:
        raise SourceError(f"新浪国际期货 {symbol}: 返回空（代码可能不存在）")
    recs = [{"trade_date": x.get("date"), "open": x.get("open"), "high": x.get("high"),
             "low": x.get("low"), "close": x.get("close"), "volume": x.get("volume")}
            for x in arr]
    return _frame(recs, "fut:" + symbol).tail(count).reset_index(drop=True)


# ------------------------------------------------------------- 国证 / 中证指数

def _cni_daily(code: str, period: str, count: int) -> pd.DataFrame:
    suffix = {"day": "Daily", "week": "Week", "month": "Month"}.get(period)
    if suffix is None:
        raise SourceError(f"国证指数 {code}: 不支持周期 {period}")
    r = _get("https://www.cnindex.com.cn/market/market/getIndex{}Data".format(suffix),
             {"indexCode": code, "startDate": "1990-01-01",
              "endDate": date.today().isoformat(), "frequency": period}, CNI_HEADERS)
    payload = (r.json() or {}).get("data") or {}
    rows = payload.get("data") or []
    if not rows:
        raise SourceError(f"国证官网 {code}: 返回空（代码可能不存在）")
    # item = timestamp,current,high,open,low,close,chg,percent,amount,volume,avg
    recs = []
    for x in rows:
        ts = x[0] / 1000 if isinstance(x[0], (int, float)) else x[0]
        # 国证时间戳是北京时间零点；加 8 小时后按 UTC 取日期，避免受本机时区影响。
        day = datetime.utcfromtimestamp(ts + 8 * 3600).strftime("%Y-%m-%d")
        recs.append({"trade_date": day,
                     "open": x[3], "high": x[2], "low": x[4], "close": x[5],
                     "volume": x[9] if len(x) > 9 else None})
    return _frame(recs, "cni:" + code).tail(count).reset_index(drop=True)


def _csi_daily(code: str, count: int) -> pd.DataFrame:
    today = datetime.now().strftime("%Y%m%d")
    r = _get("https://www.csindex.com.cn/csindex-home/perf/index-perf",
             {"indexCode": code, "startDate": "19900101", "endDate": today}, CSI_HEADERS)
    rows = (r.json() or {}).get("data") or []
    if not rows:
        raise SourceError(f"中证官网 {code}: 返回空（代码可能不存在）")
    recs = [{"trade_date": x.get("tradeDate"), "open": x.get("open"),
             "high": x.get("high"), "low": x.get("low"), "close": x.get("close"),
             "volume": x.get("tradingVol")} for x in rows]
    return _frame(recs, "csi:" + code).tail(count).reset_index(drop=True)


# ---------------------------------------------------------------------- 指数

def _nikkei_csv(count: int) -> pd.DataFrame:
    r = _get("https://indexes.nikkei.co.jp/nkave/historical/"
             "nikkei_stock_average_daily_jp.csv", {}, HEADERS)
    txt = r.content.decode("cp932", errors="replace")
    recs = []
    for row in csv.reader(io.StringIO(txt)):
        if len(row) < 5 or not re.fullmatch(r"\d{4}/\d{2}/\d{2}", row[0].strip()):
            continue
        recs.append({"trade_date": row[0].replace("/", "-"), "open": row[1],
                     "high": row[2], "low": row[3], "close": row[4]})
    return _frame(recs, "idx:N225").tail(count).reset_index(drop=True)


def _index_daily(name: str, count: int) -> pd.DataFrame:
    key = name.upper()
    if key == "N225":
        return _nikkei_csv(count)
    if key in US_INDICES:
        return _sina_us_daily(US_INDICES[key], count).assign(symbol="idx:" + key)
    if key in KR_INDICES:
        return _naver_daily(KR_INDICES[key], count).assign(symbol="idx:" + key)
    if key == "HSI":
        df = _tencent_daily("hkHSI", count=count)
        return df.assign(symbol="idx:HSI")
    raise SourceError(f"不支持的指数 {name}；可用：N225 / HSI / KOSPI / KOSDAQ / "
                      "DJI / IXIC / SPX / NDX")


def _resample(df: pd.DataFrame, period: str) -> pd.DataFrame:
    """中证官网只给日线；周/月线由日线重采样，口径与个股的交易所周月线接近。

    日期取该周/月最后一个实际交易日，而不是自然周末/月末，避免出现未来日期。
    """
    if period not in ("week", "month") or df.empty:
        return df
    d = df.copy()
    d["trade_date"] = pd.to_datetime(d["trade_date"])
    d["_period"] = d["trade_date"].dt.to_period("W-FRI" if period == "week" else "M")
    out = (d.groupby("_period", as_index=False)
           .agg(trade_date=("trade_date", "last"),
                open=("open", "first"), high=("high", "max"),
                low=("low", "min"), close=("close", "last"),
                volume=("volume", "sum")))
    out["trade_date"] = out["trade_date"].dt.strftime("%Y-%m-%d")
    out["symbol"] = df["symbol"].iloc[0]
    return out[COLS]


_CSI_NAME_CACHE: dict[str, tuple[float, str]] = {}


def _csi_name(code: str) -> str:
    hit = _CSI_NAME_CACHE.get(code)
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    try:
        r = _get("https://www.csindex.com.cn/csindex-home/indexInfo/index-fuzzy-search",
                 {"searchInput": code, "pageNum": 1, "pageSize": 10}, CSI_HEADERS)
        name = code
        for x in r.json().get("data") or []:
            if str(x.get("indexCode")) == code:
                name = x.get("indexName") or code
                break
    except Exception:  # noqa: BLE001 — 名称拿不到就退回代码
        name = code
    _CSI_NAME_CACHE[code] = (time.time(), name)
    return name


def index_quote(spec: str) -> dict:
    """国证/中证指数的最新行情。

    国证有实时接口；中证官网只提供收盘数据，返回最新收盘并标记 realtime=False，
    调用方应显示价格日期，不能当成盘中实时价。
    """
    market, code = resolve(spec)
    if market == "cni":
        try:
            r = _get("https://www.cnindex.com.cn/market/market/getIndexLatestRealTimeData",
                     {"indexCode": code}, CNI_HEADERS)
            d = (r.json() or {}).get("data") or {}
            rows = d.get("data") or []
            if rows:
                row = rows[-1]
                cur, chg = _num(row[1]), _num(row[6])
                if cur is not None:
                    pct = _num(row[7])
                    ts = row[0] / 1000 if isinstance(row[0], (int, float)) else None
                    when = (datetime.utcfromtimestamp(ts + 8 * 3600)
                            if ts else datetime.now())
                    return {"symbol": "cni" + code, "code": code,
                            "name": d.get("indexName") or code,
                            "price": cur,
                            "prev_close": cur - chg if chg is not None else None,
                            "open": _num(row[3]), "high": _num(row[2]),
                            "low": _num(row[4]), "change": chg,
                            "change_pct": pct * 100 if pct is not None else None,
                            "volume": _num(row[9]), "realtime": True,
                            "price_date": when.strftime("%Y-%m-%d")}
        except Exception:  # noqa: BLE001 — 实时接口失败时退回收盘价
            pass
        df = _cni_daily(code, "day", 5)
        name = code
    elif market == "csi":
        df = _csi_daily(code, 5)
        name = _csi_name(code)
    else:
        raise SourceError(f"{spec}: 不是国证/中证指数")

    last = df.iloc[-1]
    prev = _num(df.iloc[-2]["close"]) if len(df) > 1 else None
    price = _num(last["close"])
    change = price - prev if prev is not None and price is not None else None
    pct = change / prev * 100 if prev else None
    return {"symbol": ("cni" if market == "cni" else "csi") + code,
            "code": code, "name": name, "price": price, "prev_close": prev,
            "open": _num(last["open"]), "high": _num(last["high"]),
            "low": _num(last["low"]), "change": change, "change_pct": pct,
            "volume": _num(last["volume"]), "realtime": False,
            "price_date": str(last["trade_date"])[:10]}


# ---------------------------------------------------------------------- 路由

# 常用指数/期货的中文名，搜名字时优先命中，避免依赖外部搜索接口。
INDEX_ALIASES = {
    "上证指数": "sh000001", "上证": "sh000001",
    "深证成指": "399001", "深成指": "399001",
    "创业板指": "399006", "创业板": "399006",
    "沪深300": "000300", "沪深三百": "000300",
    "中证500": "sh000905", "中证1000": "csi:000852",
    "科创50": "sh000688", "上证50": "sh000016",
    "恒生指数": "idx:HSI", "恒指": "idx:HSI",
    "日经225": "idx:N225", "日经": "idx:N225",
    "韩国综合": "idx:KOSPI", "韩国综合指数": "idx:KOSPI",
    "韩国创业板": "idx:KOSDAQ", "科斯达克": "idx:KOSDAQ",
    "道琼斯": "idx:DJI", "道指": "idx:DJI",
    "纳斯达克": "idx:IXIC", "纳指": "idx:IXIC",
    "标普500": "idx:SPX", "标普": "idx:SPX",
    "纳斯达克100": "idx:NDX", "纳指100": "idx:NDX",
}

CN_FUT_NAMES = {
    "螺纹钢": "RB", "热卷": "HC", "铁矿石": "I", "焦炭": "J", "焦煤": "JM",
    "动力煤": "ZC", "原油": "SC", "燃料油": "FU", "沥青": "BU", "天然橡胶": "RU",
    "20号胶": "NR", "纸浆": "SP", "铜": "CU", "铝": "AL", "锌": "ZN", "铅": "PB",
    "镍": "NI", "锡": "SN", "不锈钢": "SS", "氧化铝": "AO", "黄金": "AU",
    "白银": "AG", "玻璃": "FG", "纯碱": "SA", "尿素": "UR", "甲醇": "MA",
    "PTA": "TA", "乙二醇": "EG", "苯乙烯": "EB", "短纤": "PF", "PVC": "V",
    "聚丙烯": "PP", "塑料": "L", "豆粕": "M", "豆油": "Y", "棕榈油": "P",
    "菜粕": "RM", "菜油": "OI", "玉米": "C", "玉米淀粉": "CS", "白糖": "SR",
    "棉花": "CF", "棉纱": "CY", "苹果": "AP", "红枣": "CJ", "花生": "PK",
    "鸡蛋": "JD", "生猪": "LH", "粳米": "RR", "硅铁": "SF", "锰硅": "SM",
    "碳酸锂": "LC", "工业硅": "SI", "多晶硅": "PS", "股指": "IF",
    "上证50股指": "IH", "中证500股指": "IC", "中证1000股指": "IM",
    "国债": "TF", "十年国债": "T", "两年国债": "TS", "三十年国债": "TL",
}

GLOBAL_FUT_NAMES = {
    "原油": "CL", "黄金": "GC", "白银": "SI", "铜": "HG", "天然气": "NG",
    "玉米": "ZC", "大豆": "ZS", "小麦": "ZW", "糖": "SB", "咖啡": "KC",
    "棉花": "CT", "可可": "CC", "标普500期货": "ES", "纳斯达克期货": "NQ",
    "道指期货": "YM", "德国dax": "FDAX",
}

KR_ALIASES = {
    "三星电子": "005930", "三星": "005930", "sk海力士": "000660",
    "sk하이닉스": "000660", "lg新能源": "373220", "现代汽车": "005380",
    "起亚": "000270", "浦项制铁": "005490", "naver": "035420",
    "三星sdi": "006400", "三星生物": "207940", "赛尔群": "068270",
    "韩华航空航天": "012450", "kb金融": "105560", "新韩金融": "055550",
    "现代摩比斯": "012330", "韩国电力": "015760", "斗山能源": "034020",
    "三星物产": "028260", "三星生命": "032830", "大韩航空": "003490",
    "韩美药品": "128940",
}

JP_ALIASES = {
    "丰田": "7203", "索尼": "6758", "任天堂": "7974", "软银": "9984",
    "优衣库": "9983", "迅销": "9983", "本田": "7267", "日产": "7201",
    "武田": "4502", "信越化学": "4063", "基恩士": "6861", "村田": "6981",
    "发那科": "6954", "迪斯科": "6146", "东京电子": "8035",
    "三菱日联": "8306", "三井住友": "8316", "日立": "6501",
    "三菱商事": "8058", "伊藤忠": "8001", "东京海上": "8766",
}


def _looks_like_code(s: str) -> bool:
    return bool(re.fullmatch(r"(?:sh|sz|bj)\d{6}", s)
                or re.fullmatch(r"\d{4,6}", s)
                or re.fullmatch(r"[A-Za-z]{1,6}\d{0,4}", s)
                or re.fullmatch(r"[A-Za-z]{1,5}\.[A-Za-z]{1,2}", s)
                or ":" in s)


def _parse_smartbox(text: str) -> list[dict]:
    r"""腾讯 smartbox：v_hint="市场~代码~名称~拼音~类型^..."，\uXXXX 需解码。"""
    m = re.search(r'v_hint="(.*)"', text, re.S)
    if not m or m.group(1).strip() in ("", "N"):
        return []
    out = []
    for item in m.group(1).split("^"):
        f = item.split("~")
        if len(f) < 5:
            continue
        mkt, code, name, _pinyin, typ = f[:5]
        if typ.startswith("QZ"):
            continue
        try:
            name = json.loads(f'"{name}"')
        except json.JSONDecodeError:
            pass
        if mkt in ("sh", "sz", "bj"):
            out.append({"symbol": code, "name": name, "market": "A股", "source": "腾讯"})
        elif mkt == "hk":
            if re.fullmatch(r"\d{1,5}", code):
                out.append({"symbol": "hk:" + code.zfill(5), "name": name,
                            "market": "港股", "source": "腾讯"})
        elif mkt == "us":
            ticker = re.sub(r"\.(?:oq|n|am|ps|us|ny|pk)$", "", code, flags=re.I).upper()
            out.append({"symbol": "us:" + ticker, "name": name,
                        "market": "美股", "source": "腾讯"})
    return out


def _parse_jp_search(html: str) -> list[dict]:
    """Yahoo!ファイナンス 搜索页：/quote/7203.T + 東証PRM + h2 名称。"""
    out = []
    for block in re.split(r'<li class="SearchList__item', html)[1:]:
        m = re.search(r'href="/quote/(\d{4})\.T"', block)
        if not m:
            continue
        h2 = re.search(r'<h2[^>]*>(.*?)</h2>', block, re.S)
        name = re.sub(r"<[^>]+>", "", h2.group(1)).strip() if h2 else ""
        name = re.sub(r"\s+", " ", name)
        out.append({"symbol": "jp:" + m.group(1), "name": name,
                    "market": "日股", "source": "Yahoo日本"})
    return out


# 韩股目录按需拉取并缓存：Naver 只提供按市值排序的列表，检索前 N 只。
_KR_CACHE: dict = {"ts": 0.0, "rows": []}


def _kr_catalog(pages: int = 3) -> list[dict]:
    if time.time() - _KR_CACHE["ts"] < 600 and _KR_CACHE["rows"]:
        return _KR_CACHE["rows"]

    def fetch(job):
        market, page = job
        try:
            r = _get("https://m.stock.naver.com/api/stocks/marketValue/" + market,
                     {"page": str(page), "pageSize": "100"}, NAVER_HEADERS)
            return [(x.get("itemCode"), x.get("stockName"))
                    for x in (r.json().get("stocks") or [])
                    if x.get("itemCode") and x.get("stockName")]
        except Exception:  # noqa: BLE001
            return []

    jobs = [(m, p) for m in ("KOSPI", "KOSDAQ") for p in range(1, pages + 1)]
    rows = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for part in ex.map(fetch, jobs):
            rows.extend({"symbol": "kr:" + code, "name": name,
                         "market": "韩股", "source": "Naver"} for code, name in part)
    _KR_CACHE.update(ts=time.time(), rows=rows)
    return rows


def _add(results: list[dict], item: dict):
    for r in results:
        if r["symbol"] == item["symbol"]:
            if not r.get("name") and item.get("name"):
                r["name"] = item["name"]
            return
    results.append(item)


def search(keyword: str, limit: int = 20) -> list[dict]:
    """按名称或代码搜索，返回 [{symbol,name,market,source}]，跨市场汇总去重。"""
    kw = keyword.strip()
    if not kw:
        return []
    results: list[dict] = []

    # 腾讯：A股 / 港股 / 美股
    try:
        r = _get("https://smartbox.gtimg.cn/s3/", {"q": kw, "t": "all"}, HEADERS)
        for item in _parse_smartbox(r.text):
            _add(results, item)
    except Exception:  # noqa: BLE001
        pass

    # 国证指数（接口大小写敏感，补一次大写尝试）
    for content in dict.fromkeys([kw, kw.upper()]):
        found = False
        try:
            r = _post("https://www.cnindex.com.cn/index/search",
                      {"content": content, "rows": "20", "pageNum": "1"}, CNI_HEADERS)
            for x in ((r.json().get("data") or {}).get("rows") or []):
                code = x.get("indexcode")
                if code:
                    _add(results, {"symbol": "cni:" + code,
                                   "name": x.get("indexname") or "",
                                   "market": "国证指数", "source": "国证官网"})
                    found = True
        except Exception:  # noqa: BLE001
            pass
        if found:
            break

    # 中证指数
    for text in dict.fromkeys([kw, kw.replace(" ", "")]):
        try:
            r = _get("https://www.csindex.com.cn/csindex-home/indexInfo/index-fuzzy-search",
                     {"searchInput": text, "pageNum": "1", "pageSize": "10"}, CSI_HEADERS)
            for x in (r.json().get("data") or []):
                code = x.get("indexCode")
                if code:
                    _add(results, {"symbol": "csi:" + code,
                                   "name": x.get("indexName") or "",
                                   "market": "中证指数", "source": "中证官网"})
        except Exception:  # noqa: BLE001
            pass

    # 日股
    low = kw.lower()
    try:
        r = _get("https://finance.yahoo.co.jp/search", {"query": kw}, YJ_HEADERS)
        for item in _parse_jp_search(r.text):
            _add(results, item)
    except Exception:  # noqa: BLE001
        pass
    for alias, code in sorted(JP_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if alias in low:
            _add(results, {"symbol": "jp:" + code, "name": alias,
                           "market": "日股", "source": "别名表"})

    # 韩股：中文别名 + 韩文名检索 Naver 市值前 300
    for alias, code in sorted(KR_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if alias in low:
            _add(results, {"symbol": "kr:" + code, "name": alias,
                           "market": "韩股", "source": "别名表"})
    if re.search(r"[가-힣]", kw):
        for item in _kr_catalog():
            if kw in item["name"] or item["name"] in kw:
                _add(results, item)

    # 期货（名称包含匹配）
    for name, code in CN_FUT_NAMES.items():
        if name in kw or kw in name:
            _add(results, {"symbol": "fut:" + code + "0", "name": name + "主连",
                           "market": "国内期货", "source": "新浪期货"})
    for name, code in GLOBAL_FUT_NAMES.items():
        if name in kw or kw in name:
            _add(results, {"symbol": "fut:" + code, "name": name,
                           "market": "国际期货", "source": "新浪期货"})

    # 常用指数
    for name, symbol in INDEX_ALIASES.items():
        if name in kw or kw in name:
            _add(results, {"symbol": symbol, "name": name,
                           "market": "指数", "source": "内置指数表"})

    # 输入本身就是代码时，补一条直达结果
    if _looks_like_code(kw):
        try:
            mkt, code = resolve(kw)
            symbol = kw if mkt == "cn" else mkt + ":" + code
            _add(results, {"symbol": symbol, "name": "",
                           "market": mkt, "source": "代码直达"})
        except ValueError:
            pass

    def _score(x):
        n = (x.get("name") or "").lower()
        s = 0 if n == low else 1 if n.startswith(low) else 2 if low in n else 3
        if any(t in n for t in ("etf", "lof")) and not any(t in low for t in ("etf", "lof")):
            s += 2
        return s

    results.sort(key=_score)
    return results[:limit]


def resolve(spec: str) -> tuple[str, str]:
    """把用户输入解析成 (market, code)。非法输入直接报错，不猜。"""
    s = spec.strip()
    if not s:
        raise ValueError("代码不能为空")
    if ":" in s:
        mkt, code = s.split(":", 1)
        mkt, code = mkt.lower(), code.strip()
        if mkt == "cn":
            return "cn", code
        if mkt == "hk":
            return "hk", re.sub(r"\D", "", code).zfill(5)
        if mkt == "us":
            return "us", code.upper()
        if mkt == "jp":
            return "jp", re.sub(r"\D", "", code)
        if mkt == "kr":
            return "kr", re.sub(r"\D", "", code)
        if mkt == "fut":
            return "fut", _fut_code(code)
        if mkt == "idx":
            return "idx", code.upper()
        if mkt == "cni":
            return "cni", code
        if mkt == "csi":
            return "csi", code
        raise ValueError(f"未知市场前缀 {mkt}:；支持 cn/hk/us/jp/kr/fut/idx/cni/csi")

    if re.fullmatch(r"(?:sh|sz|bj)\d{6}", s):
        return "cn", s
    if re.fullmatch(r"\d{6}", s):
        if s.startswith(CNI_PREFIXES):
            return "cni", s
        if s.startswith(CSI_PREFIXES):
            return "csi", s
        return "cn", s
    if re.fullmatch(r"\d{5}", s):
        return "hk", s
    if re.fullmatch(r"\d{4}", s):
        return "jp", s
    if re.fullmatch(r"[A-Za-z]{1,6}\d{0,4}", s):
        if re.search(r"\d", s):
            return "fut", _fut_code(s)
        return "us", s.upper()
    if re.fullmatch(r"[A-Za-z0-9.\-]+\.(?:US|OQ|N)", s, re.I):
        return "us", s.split(".")[0].upper()
    if re.fullmatch(r"[A-Za-z]{1,5}\.[A-Za-z]{1,2}", s):
        return "us", s.upper()      # BRK.B 这类美股
    raise ValueError(f"无法识别代码 {spec}；请用 us:AAPL / hk:00700 / jp:7203 / "
                     "kr:005930 / fut:RB0 / idx:N225 / cni:980120 / csi:931152")


def _fut_code(code: str) -> str:
    c = code.strip().upper()
    if c in GLOBAL_FUTS:
        return c
    if re.fullmatch(r"[A-Z]{1,2}", c):
        return c + "0"          # AU -> AU0 国内主力连续
    if re.fullmatch(r"[A-Z]{1,2}\d{1,4}", c):
        return c
    raise ValueError(f"无法识别期货代码 {code}；国内用 RB0/IF0/AU0，"
                     "国际用 CL/GC/ES（需 fut: 前缀）")


def fetch_daily(spec: str, count: int = 800, period: str = "day") -> pd.DataFrame:
    """按市场取日线，返回统一列；失败时抛 SourceError 并点名来源。"""
    market, code = resolve(spec)
    if market == "cn":
        return _cn_daily(code, period, count)
    if market == "hk":
        return _hk_daily(code, count, period)
    if market == "us":
        return _sina_us_daily(code, count)
    if market == "jp":
        return _yahoo_jp_daily(code, count)
    if market == "kr":
        return _naver_daily(code, count)
    if market == "fut":
        return _cn_fut_daily(code, count) if code not in GLOBAL_FUTS else _global_fut_daily(code, count)
    if market == "cni":
        return _cni_daily(code, period, count)
    if market == "csi":
        if period == "day":
            return _csi_daily(code, count)
        return _resample(_csi_daily(code, 100000), period).tail(count).reset_index(drop=True)
    if market == "idx":
        return _index_daily(code, count)
    raise ValueError(f"未实现的市场 {market}")


def _print_candidates(items: list[dict]) -> None:
    if not items:
        print("没有找到匹配项；可换关键词，或直接用代码（如 980120 / fut:RB0）")
        return
    print(f"{'代码':<16}{'名称':<24}{'市场':<10}来源")
    for x in items:
        print(f"{x['symbol']:<16}{(x.get('name') or '-'):<24}"
              f"{x.get('market', ''):<10}{x.get('source', '')}")


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = list(argv)
    if args and args[0] in ("-s", "--search"):
        _print_candidates(search(" ".join(args[1:])) if len(args) > 1 else [])
        return 0
    if not args:
        args = ["cni:980120", "csi:931152", "fut:RB0", "us:AAPL"]
    for a in args:
        try:
            df = fetch_daily(a, count=800)
            print(f"{a:14s} {len(df):5d} bars  {df.trade_date.iloc[0]} -> "
                  f"{df.trade_date.iloc[-1]}  last={df.close.iloc[-1]:g}")
        except ValueError:
            # 不是代码，按名称搜索并给出候选列表
            print(f"[{a}] 按名称搜索：")
            _print_candidates(search(a))
        except Exception as e:  # noqa: BLE001
            print(f"{a:14s} FAILED: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
