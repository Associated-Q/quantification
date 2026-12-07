"""场外基金数据：名称搜索、基本信息、历史净值。

数据来自天天基金公开接口，零鉴权：
- 搜索：fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx
- 基本资料/最新净值：fundmobapi.eastmoney.com/FundMNewApi/FundMNNBasicInformation
- 历史净值：api.fund.eastmoney.com/f10/lsjz（需要 Referer，否则返回空）

净值按基金公司公布的收盘净值，不含盘中估值；拿不到时抛 FundError，不填假数据。
"""
from __future__ import annotations

import re
import time

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
           "Referer": "https://fund.eastmoney.com/"}
F10_HEADERS = {**HEADERS, "Referer": "https://fundf10.eastmoney.com/"}

SUGGEST_URL = "https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx"
INFO_URL = "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNNBasicInformation"
HOLDING_URL = "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNInverstPosition"
NAV_URL = "https://api.fund.eastmoney.com/f10/lsjz"

_INFO_TTL = 60
_HOLDING_TTL = 6 * 3600
_info_cache: dict[str, tuple[float, dict]] = {}
_holding_cache: dict[str, tuple[float, list]] = {}


class FundError(RuntimeError):
    """基金接口返回空或结构异常；消息点名基金代码/接口。"""


def _get(url: str, params: dict, headers: dict, timeout: int = 15) -> requests.Response:
    last = None
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.5 * (attempt + 1))
    raise FundError(f"请求失败 {url}: {type(last).__name__}: {last}")


def _num(v):
    if v is None:
        return None
    s = str(v).strip().replace("%", "").replace(",", "")
    if not s or s in {"--", "-", "None", "null"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _norm_name(s: str) -> str:
    """去掉「发起式」「LOF」等常见后缀差异，用于名称精确匹配。"""
    s = re.sub(r"\s+", "", str(s)).lower()
    for token in ("发起式", "(lof)", "（lof）", "lof"):
        s = s.replace(token, "")
    return s


def search(keyword: str, limit: int = 10) -> list[dict]:
    """按代码/名称/拼音搜索基金，返回 [{code,name,type}]。"""
    kw = str(keyword).strip()
    if not kw:
        return []
    r = _get(SUGGEST_URL, {"m": "1", "key": kw, "_": int(time.time() * 1000)}, HEADERS)
    try:
        datas = r.json().get("Datas") or []
    except ValueError as e:
        raise FundError(f"基金搜索返回非 JSON: {e}") from e
    out, seen = [], set()
    for d in datas:
        if d.get("CATEGORYDESC") != "基金":
            continue
        code, name = d.get("CODE"), d.get("NAME")
        if not code or not name or code in seen:
            continue
        seen.add(code)
        base = d.get("FundBaseInfo") or {}
        out.append({"code": code, "name": name,
                    "type": base.get("FTYPE") or base.get("FUNDTYPE") or ""})
        if len(out) >= limit:
            break
    return out


def resolve(query: str) -> str:
    """把用户输入的代码或名称解析成 6 位基金代码；多义时直接报候选，不猜。"""
    q = str(query).strip()
    if not q:
        raise ValueError("基金代码或名称不能为空")
    if re.fullmatch(r"\d{6}", q):
        return q
    hits = search(q, limit=10)
    if not hits:
        raise ValueError(f"没有找到基金：{query}")
    exact = [h for h in hits if _norm_name(h["name"]) == _norm_name(q)]
    if len(exact) == 1:
        return exact[0]["code"]
    if len(hits) == 1:
        return hits[0]["code"]
    names = "；".join(f"{h['code']} {h['name']}" for h in hits[:5])
    raise ValueError(f"匹配到多只基金，请改用代码：{names}")


def info(code: str) -> dict:
    """基金名称、类型、最新净值与申购费率；60 秒内缓存。"""
    code = str(code).strip()
    if not re.fullmatch(r"\d{6}", code):
        raise ValueError(f"无效基金代码: {code}")
    cached = _info_cache.get(code)
    if cached and time.time() - cached[0] < _INFO_TTL:
        return cached[1]

    r = _get(INFO_URL, {"FCODE": code, "deviceid": "Wap", "plat": "Wap",
                        "product": "EFund", "version": "2.0.0"}, HEADERS)
    try:
        d = r.json().get("Datas") or {}
    except ValueError as e:
        raise FundError(f"基金 {code} 基本资料返回非 JSON: {e}") from e
    if not d:
        raise FundError(f"基金 {code} 不存在或接口无数据")

    nav = _num(d.get("DWJZ"))
    nav_date = d.get("FSRQ")
    if nav is None:
        rows = nav_history(code, count=1)
        if rows:
            nav, nav_date = rows[0]["nav"], rows[0]["date"]

    out = {
        "code": code,
        "name": d.get("SHORTNAME") or code,
        "type": d.get("FTYPE") or "",
        "company": d.get("JJGS") or "",
        "nav": nav,
        "nav_date": nav_date,
        "change_pct": _num(d.get("RZDF")),
        "purchase_rate": _num(d.get("RATE")),
        "source_rate": _num(d.get("SOURCERATE")),
        "buy_status": d.get("SGZT") or "",
        "sell_status": d.get("SHZT") or "",
        "risk_level": d.get("RISKLEVEL") or "",
        "index_name": d.get("INDEXNAME") or "",
        "as_of": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _info_cache[code] = (time.time(), out)
    return out


def nav_history(code: str, count: int = 120) -> list[dict]:
    """历史净值，按日期倒序：[{date,nav,acc_nav,change_pct}]。"""
    code = str(code).strip()
    if not re.fullmatch(r"\d{6}", code):
        raise ValueError(f"无效基金代码: {code}")
    r = _get(NAV_URL, {"fundCode": code, "pageIndex": "1",
                       "pageSize": str(max(1, int(count)))}, F10_HEADERS)
    try:
        data = r.json().get("Data") or {}
    except ValueError as e:
        raise FundError(f"基金 {code} 净值接口返回非 JSON: {e}") from e
    rows = []
    for x in data.get("LSJZList") or []:
        nav = _num(x.get("DWJZ"))
        if nav is None:
            continue
        rows.append({"date": x.get("FSRQ"), "nav": nav,
                     "acc_nav": _num(x.get("LJJZ")),
                     "change_pct": _num(x.get("JZZZL"))})
    if not rows:
        raise FundError(f"基金 {code} 无历史净值（代码可能不存在）")
    return rows


def _parse_holdings(datas: dict) -> list[dict]:
    """把基金持仓接口的 fundStocks 转成统一结构；只保留 A 股股票持仓。

    有持仓行但一条都解析不出来时抛 FundError，而不是返回 [] 并缓存 6 小时：
    债券/FOF 的 fundStocks 为空是"本就没有股票持仓"（[])，
    接口字段改名导致 GPDM/JZBL 全缺是异常，两者不能混为一谈。
    """
    stocks = (datas or {}).get("fundStocks") or []
    rows = []
    parsed = 0                       # 字段齐全的行数（不论市场）
    for x in stocks:
        code, weight = x.get("GPDM"), _num(x.get("JZBL"))
        if not code or weight is None:
            continue
        parsed += 1
        exch = str(x.get("TEXCH") or "")
        prefix = "sh" if exch == "1" else "sz" if exch == "2" else None
        if prefix is None:           # 港股/美股持仓，按设计只分析 A 股
            continue
        rows.append({
            "symbol": prefix + code, "code": code,
            "name": x.get("GPJC") or code, "weight": weight,
            "change_type": x.get("PCTNVCHGTYPE") or "",
            "change_pct": _num(x.get("PCTNVCHG")),
            "industry": x.get("INDEXNAME") or "",
        })
    if stocks and parsed == 0:
        raise FundError("持仓接口返回了记录但 GPDM/JZBL 均无法解析，"
                        "疑似上游字段变动；不缓存空结果")
    return rows


def holdings(code: str) -> list[dict]:
    """最新披露的前十大股票持仓及占净值比例；缓存 6 小时。

    债券/FOF 基金可能没有股票持仓，此时返回空列表，由调用方明确提示无法按持仓分析。
    """
    code = str(code).strip()
    if not re.fullmatch(r"\d{6}", code):
        raise ValueError(f"无效基金代码: {code}")
    cached = _holding_cache.get(code)
    if cached and time.time() - cached[0] < _HOLDING_TTL:
        return cached[1]
    r = _get(HOLDING_URL, {"FCODE": code, "deviceid": "Wap", "plat": "Wap",
                           "product": "EFund", "version": "2.0.0"}, HEADERS)
    try:
        datas = r.json().get("Datas") or {}
    except ValueError as e:
        raise FundError(f"基金 {code} 持仓接口返回非 JSON: {e}") from e
    rows = _parse_holdings(datas)
    _holding_cache[code] = (time.time(), rows)
    return rows
