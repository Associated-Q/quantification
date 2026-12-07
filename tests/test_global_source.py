"""global_source 的离线测试：代码路由、JS 字面量解析、统一表结构。"""
import unittest

import pandas as pd

import global_source as g


class ResolveTest(unittest.TestCase):
    def test_cn_and_hk(self):
        self.assertEqual(g.resolve("600519"), ("cn", "600519"))
        self.assertEqual(g.resolve("sh600519"), ("cn", "sh600519"))
        self.assertEqual(g.resolve("00700"), ("hk", "00700"))
        self.assertEqual(g.resolve("hk:700"), ("hk", "00700"))

    def test_indices_route_to_official_sites(self):
        self.assertEqual(g.resolve("980120"), ("cni", "980120"))
        self.assertEqual(g.resolve("931152"), ("csi", "931152"))
        self.assertEqual(g.resolve("csi:000300"), ("csi", "000300"))
        self.assertEqual(g.resolve("idx:n225"), ("idx", "N225"))

    def test_overseas(self):
        self.assertEqual(g.resolve("AAPL"), ("us", "AAPL"))
        self.assertEqual(g.resolve("us:aapl"), ("us", "AAPL"))
        self.assertEqual(g.resolve("BRK.B"), ("us", "BRK.B"))
        self.assertEqual(g.resolve("7203"), ("jp", "7203"))
        self.assertEqual(g.resolve("kr:005930"), ("kr", "005930"))

    def test_futures_prefix_required_for_global(self):
        self.assertEqual(g.resolve("RB0"), ("fut", "RB0"))
        self.assertEqual(g.resolve("fut:AU"), ("fut", "AU0"))
        self.assertEqual(g.resolve("fut:CL"), ("fut", "CL"))
        # 裸 CL 是美股 Colgate，避免误判成原油
        self.assertEqual(g.resolve("CL"), ("us", "CL"))

    def test_bad_input_raises(self):
        with self.assertRaises(ValueError):
            g.resolve("")
        with self.assertRaises(ValueError):
            g.resolve("fut:NOTREAL")
        with self.assertRaises(ValueError):
            g.resolve("xx:123")


class LiteralArrayTest(unittest.TestCase):
    def test_sina_json_with_comment(self):
        text = ("/*<script>location.href='//sina.com';</script>*/ "
                'var _=([{"d":"2024-01-02","o":"10","h":"11","l":"9","c":"10.5","v":"1000"}]);')
        arr = g._literal_array(text)
        self.assertEqual(arr[0]["c"], "10.5")

    def test_js_null_becomes_none(self):
        self.assertIsNone(g._literal_array("var _=(null);"))

    def test_naver_single_quotes(self):
        text = "[['날짜','시가','고가','저가','종가','거래량'], ['20240102', 10, 11, 9, 10.5, 1000], ]"
        arr = g._literal_array(text)
        self.assertEqual(arr[1][0], "20240102")


class SearchParseTest(unittest.TestCase):
    def test_smartbox_markets_and_types(self):
        text = ('v_hint="us~tsla.oq~\\u7279\\u65af\\u62c9~tsl~GP'
                '^hk~00700~\\u817e\\u8baf\\u63a7\\u80a1~txkg~GP'
                '^hk~00HSI~\\u6052\\u751f\\u6307\\u6570~hs~ZS'
                '^sh~600519~\\u8d35\\u5dde\\u8305\\u53f0~gzmt~GP-A'
                '^sh~100000~\\u67d0\\u6743\\u8bc1~qz~QZ"')
        rows = g._parse_smartbox(text)
        self.assertEqual([r["symbol"] for r in rows],
                         ["us:TSLA", "hk:00700", "600519"])
        self.assertEqual(rows[0]["name"], "特斯拉")
        self.assertEqual(rows[1]["name"], "腾讯控股")

    def test_smartbox_empty(self):
        self.assertEqual(g._parse_smartbox('v_hint="N"'), [])
        self.assertEqual(g._parse_smartbox('v_hint=""'), [])

    def test_jp_search_html(self):
        html = ('<li class="SearchList__item__x"><article>'
                '<a href="/quote/7203.T" class="SearchItem__link"><ul>'
                '<li>7203</li><li>東証PRM</li></ul>'
                '<header><h2><strong>トヨタ</strong>自動車(株)</h2></header>'
                '</article></li>')
        rows = g._parse_jp_search(html)
        self.assertEqual(rows, [{"symbol": "jp:7203", "name": "トヨタ自動車(株)",
                                 "market": "日股", "source": "Yahoo日本"}])


class FrameTest(unittest.TestCase):
    def test_dedup_sort_and_drop_bad_rows(self):
        df = g._frame([
            {"trade_date": "2024-01-03", "open": 1, "high": 2, "low": 0.5, "close": 1.5},
            {"trade_date": "2024-01-02", "open": 1, "high": 2, "low": 0.5, "close": 1.5},
            {"trade_date": "2024-01-02", "open": 9, "high": 9, "low": 9, "close": 9},
            {"trade_date": "2024-01-04", "open": None, "high": 2, "low": 0.5, "close": 1.5},
        ], "us:TEST")
        self.assertEqual(len(df), 2)
        self.assertEqual(list(df.trade_date), ["2024-01-02", "2024-01-03"])
        self.assertEqual(df.close.iloc[0], 9.0)   # 后出现的重复日期覆盖前一条
        self.assertTrue(pd.api.types.is_numeric_dtype(df.close))

    def test_empty_raises(self):
        with self.assertRaises(g.SourceError):
            g._frame([], "us:TEST")


if __name__ == "__main__":
    unittest.main()
