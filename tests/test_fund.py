"""基金数据与持仓的离线测试：名称归一化、代码解析、份额/成本校验。"""
import pytest

import fund_source as fs
import multi_tf as mtf
import position as pos


def test_action_for_score_thresholds():
    assert mtf.action_for_score(2.0)[0] == "加仓"
    assert mtf.action_for_score(0.5)[0] == "持有偏多"
    assert mtf.action_for_score(0.0)[0] == "观望"
    assert mtf.action_for_score(-1.0)[0] == "减仓"
    assert mtf.action_for_score(-2.0)[0] == "清仓"


def test_parse_holdings_keeps_a_shares_only():
    datas = {"fundStocks": [
        {"GPDM": "603259", "GPJC": "药明康德", "JZBL": "8.72", "TEXCH": "1",
         "PCTNVCHGTYPE": "减持", "PCTNVCHG": "-1.32", "INDEXNAME": "医药生物"},
        {"GPDM": "300347", "GPJC": "泰格医药", "JZBL": "7.89", "TEXCH": "2"},
        {"GPDM": "BOND01", "GPJC": "某债券", "JZBL": "3.00", "TEXCH": ""},
    ]}
    rows = fs._parse_holdings(datas)
    assert [r["symbol"] for r in rows] == ["sh603259", "sz300347"]
    assert rows[0]["weight"] == 8.72
    assert rows[0]["change_type"] == "减持"


def test_parse_holdings_distinguishes_empty_from_field_drift():
    # 债券/FOF 本就没有股票持仓：返回 [] 是合法结果
    assert fs._parse_holdings({"fundStocks": []}) == []
    assert fs._parse_holdings({}) == []
    # 有记录但 GPDM/JZBL 全部无法解析（上游字段改名）必须硬报错，不能返回 [] 并缓存
    with pytest.raises(fs.FundError, match="无法解析"):
        fs._parse_holdings({"fundStocks": [
            {"代码": "603259", "占净值比例": "8.72"},
            {"代码": "300347", "占净值比例": "7.89"},
        ]})


def test_norm_name_ignores_common_suffix():
    assert fs._norm_name("博时中证传媒指数发起式C") == fs._norm_name("博时中证传媒指数C")
    assert fs._norm_name("某基金（LOF）A") == fs._norm_name("某基金A")


def test_num_handles_percent_and_placeholders():
    assert fs._num("-3.62%") == -3.62
    assert fs._num("1,234.5") == 1234.5
    assert fs._num("--") is None
    assert fs._num("") is None


def test_resolve_accepts_code_and_suffix_name(monkeypatch):
    hits = [{"code": "020184", "name": "博时中证传媒指数发起式C", "type": "指数型"},
            {"code": "020183", "name": "博时中证传媒指数发起式A", "type": "指数型"}]
    monkeypatch.setattr(fs, "search", lambda q, limit=10: hits)
    assert fs.resolve("020184") == "020184"
    assert fs.resolve("博时中证传媒指数C") == "020184"


def test_resolve_rejects_ambiguous_name(monkeypatch):
    hits = [{"code": "159622", "name": "创新药ETF东财", "type": ""},
            {"code": "159748", "name": "创新药ETF富国", "type": ""}]
    monkeypatch.setattr(fs, "search", lambda q, limit=10: hits)
    with pytest.raises(ValueError) as e:
        fs.resolve("创新药")
    assert "159622" in str(e.value)


def test_fund_share_and_cost_validation():
    assert pos._validate_fund_shares(100.5) == 100.5
    with pytest.raises(ValueError):
        pos._validate_fund_shares(0)
    with pytest.raises(ValueError):
        pos._validate_fund_shares(-1)
    assert pos._validate_fund_cost(1.2345) == 1.2345
    with pytest.raises(ValueError):
        pos._validate_fund_cost(0)


def test_fund_code_validation():
    assert pos._norm_fund_code("000960") == "000960"
    with pytest.raises(ValueError):
        pos._norm_fund_code("600519.SH")
