"""tools.ncr_recalc: 순자본비율 독립 재계산 (3선, 17·18차).

세 가지를 고정한다.

1. 독립성: 2선 계산 코드(risk_lib)를 import 하지 않는다. 정적(AST)·동적(sys.modules) 두 겹.
2. 산식: 해설서(2018.1) 예시와 손으로 만든 작은 예. 규정표에 없는 규칙·역산 행의 무분류는
   조용히 통과하지 않고 예외가 난다 (음성 통제).
3. 응답 정합: 게이트 우편함의 응답은 검증팀 정본을 가리키는 링크이고, 응답의 recalc_matches 는
   이 모듈의 재계산 판정과 같다. 판정을 바꾼 변조 응답은 잡힌다.
"""

from __future__ import annotations

import ast
import copy
import json
import subprocess
import sys
from fractions import Fraction as F
from pathlib import Path

import pytest

from tools import ncr_recalc as nr

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent
LEDGER = REPO / "risk_lib" / "data" / "ncr_exposure" / "KR_SEC_KK_2026-09-30.json"
DISCLOSURE = REPO / "risk_lib" / "data" / "ncr_disclosure" / "KK_2026-09-30.json"
PRIOR = REPO / "risk_lib" / "data" / "ncr_disclosure" / "KK_2026-06-30.json"
MAILBOX = REPO / "docs" / "independent_validation"
SSOT = ROOT / "docs" / "independent_validation"
RUN_X = "RUN-20260930-NCRX-KR_SEC_KK"
RUN_F = "RUN-20260930-NCR-KK"
REQ_X = MAILBOX / f"{RUN_X}.request.json"
REQ_F = MAILBOX / f"{RUN_F}.request.json"

needs_data = pytest.mark.skipif(
    not all(p.exists() for p in (LEDGER, DISCLOSURE, PRIOR, REQ_X, REQ_F)),
    reason="2선 입력 데이터·요청 파일이 없는 체크아웃")


def _load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 1. 독립성
def test_module_does_not_import_risk_lib_statically():
    """import 문 어디에도 risk_lib 가 없다. 동적 import 수단도 쓰지 않는다."""
    src = (ROOT / "tools" / "ncr_recalc.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "__import__":
            pytest.fail("__import__ 호출이 있다")
    assert not [m for m in imported if m == "risk_lib" or m.startswith("risk_lib.")], imported
    assert "importlib" not in imported


def test_module_does_not_load_risk_lib_at_runtime():
    """전 경로를 실제로 돌린 뒤에도 risk_lib 모듈이 메모리에 없다."""
    code = (
        "import sys, json\n"
        "from tools import ncr_recalc as m\n"
        "m.run_self_test()\n"
        f"L = json.load(open({str(LEDGER)!r}, encoding='utf-8')) if {LEDGER.exists()!r} else None\n"
        f"D = json.load(open({str(DISCLOSURE)!r}, encoding='utf-8')) if {DISCLOSURE.exists()!r} else None\n"
        "if L and D:\n"
        "    m.run_exposure(L, D); m.run_form(D)\n"
        "print(sorted(k for k in sys.modules if k.split('.')[0] == 'risk_lib'))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         timeout=300)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]", out.stdout


# ------------------------------------------------------------------ 2. 산식 (손으로 만든 예)
def test_self_test_cases_all_pass():
    rows = nr.run_self_test()
    assert rows and all(r["ok"] for r in rows), [r for r in rows if not r["ok"]]


def test_concentration_bands_are_cumulative():
    # 지분 10%: (10-5)/10 × 336,250,000 × 20% × 50% (INV-02c 의 2선 주장값과 같아야 한다)
    assert nr.equity_concentration_addon(336_250_000, 10, "0.2") == 16_812_500
    # 지분 30%, 1%p 당 10: (10×0.5 + 10×1 + 5×2) × 10 × 0.2 = 50
    assert nr.equity_concentration_addon(300, 30, "0.2") == 50
    assert nr.equity_concentration_addon(300, 5, "0.2") == 0
    with pytest.raises(nr.NcrRecalcError):
        nr.equity_concentration_addon(100, 120, "0.2")


def test_fx_takes_the_larger_of_net_long_and_net_short():
    risk, d = nr.fx_risk([("USD", 100), ("USD", -30), ("JPY", -50)])
    assert d["net_long"] == 70 and d["net_short"] == 50 and risk == F("5.6")
    risk2, _ = nr.fx_risk([("USD", 10), ("EUR", -90)])
    assert risk2 == F("7.2")


def test_credit_extension_uses_half_of_collateral_and_floors_at_zero():
    assert nr.credit_extension_risk(100, 140, "0.08") == F("2.4")    # (100 - 70) × 8%
    assert nr.credit_extension_risk(100, 250, "0.08") == 0           # 신용환산액 음수 → 0


def test_rp_sale_matches_the_guide_example():
    # 해설서 예시 35 ③: 105억 × (1 - 4.15%) - 100억 = 0.6425억, × 1.2%
    assert nr.rp_sale_risk(F(10_500_000_000) * (1 - F("0.0415")), 10_000_000_000, "0.012") == 771_000
    assert nr.rp_sale_risk(90, 100, "0.012") == 0


def test_overdue_receivable_follows_example_38_and_the_day_bands():
    assert nr.overdue_customer_receivable_risk(10_000_000_000, "0.16", "0.08", 2) == 384_000_000
    assert nr.overdue_addon(0) == F("0.16") and nr.overdue_addon(15) == F("0.16")
    assert nr.overdue_addon(16) == F("0.32") and nr.overdue_addon(60) == F("0.48")
    with pytest.raises(nr.NcrRecalcError):
        nr.overdue_addon(61)                                        # 60일 초과는 차감 대상


def test_operational_risk_floor_and_required_capital():
    assert nr.operational_risk(28_200_000_000, 193_500_000_000) == 28_200_000_000
    assert nr.operational_risk(1_000_000_000, 54_000_000_000) == 5_400_000_000   # 하한이 구속
    assert nr.operational_risk(100, 0, grade_adjustment="-0.12") == 88
    assert nr.required_capital(193_500_000_000) == 135_450_000_000


def test_ncr_and_leverage_identities():
    assert nr.ncr_ratio(300, 100, 50) == 4
    assert nr.leverage_ratio(1000, [400, 100], 260, [10]) == 2
    with pytest.raises(nr.NcrRecalcError):
        nr.ncr_ratio(1, 0, 0)


def test_regulation_lookup_and_negative_controls():
    assert nr.regulation_rv("표13:개인") == F("0.08")
    assert nr.regulation_rv("표13:적격금융기관:무등급") == F("0.06")
    assert nr.regulation_rv("표13:일반법인:무등급") == F("0.12")
    assert nr.regulation_rv("주식:유가·해외적격:미충족") == F("0.16")
    assert nr.regulation_rv("주식:투자목적:조합·창업벤처PEF") == F("0.16")
    assert nr.regulation_rv("집합:신탁방식 별도예치금") == F("0.005")
    assert nr.regulation_rv("기타자산") == F("0.32")
    for bad in (None, "", "표13:없는상대방:무등급", "주식:코스닥", "모르는규칙"):
        with pytest.raises(nr.NcrRecalcError):
            nr.regulation_rv(bad)


def test_fitted_row_without_third_line_classification_is_refused():
    row = {"id": "Z99", "treatment": "신용", "item": "기타", "method": "rv", "rv": 0.01,
           "rule": None, "basis": "역산", "amount": 100, "ccy": "KRW", "side": "자산"}
    with pytest.raises(nr.NcrRecalcError):
        nr.spec_independent(row, {})


def test_tolerance_is_one_won_for_amounts_and_relative_for_ratios():
    req = {"recalc_targets": [{"key": "ncr_total_risk", "value": 100.0},
                              {"key": "ncr", "value": 4.0}]}
    _, ok = nr.compare_with_request({"total_risk": F(101), "ncr": F(4)}, req)
    assert ok == {"ncr_total_risk": True, "ncr": True}
    _, ng = nr.compare_with_request({"total_risk": F("101.5"), "ncr": F("4.0000001")}, req)
    assert ng == {"ncr_total_risk": False, "ncr": False}


# ------------------------------------------------------------------ 3. 실제 입력 (17·18차)
@needs_data
def test_reperformance_reproduces_every_exposure_claim():
    rep = nr.run_exposure(_load(LEDGER), _load(DISCLOSURE), _load(REQ_X))
    assert rep["reperform_all_match"], rep["reperform_vs_claim"]


@needs_data
def test_independent_layer_matches_the_17th_round_verdict():
    rep = nr.run_exposure(_load(LEDGER), _load(DISCLOSURE), _load(REQ_X))
    assert rep["matches"] == {
        "ncr": False, "ncr_net_operating_capital": False, "ncr_total_risk": False,
        "ncr_required_capital": True, "ncr_leverage_ratio": True, "ncr_market_risk": False,
        "ncr_credit_risk": False, "ncr_operational_risk": True}
    v = rep["independent"]["values"]
    assert v["noc"] == 226_761_553_265                      # O24 2,849,550,000원 차감
    assert round(float(v["ncr"]) * 100, 2) == 451.36
    # 다리(행별 효과)의 합이 B - A 의 NCR 차이와 같아야 한다 (분해가 임의적이지 않다)
    total_effect = sum(b["ncr_effect"] for b in rep["bridge"])
    assert total_effect == v["ncr"] - rep["reperform"]["values"]["ncr"]
    assert [x["id"] for x in rep["rule_label_check"] if x["status"] != "일치"] == ["S02"]
    assert rep["lineage"]["unassigned"] == ["O24"]
    assert rep["lineage"]["total_assets_diff"] == 0
    assert all(x["diff"] == 0 for x in rep["lineage"]["bs_tie"])


@needs_data
def test_form_layer_reproduces_the_disclosure_case_and_prior_period():
    rep = nr.run_form(_load(DISCLOSURE), _load(REQ_F), _load(PRIOR))
    assert all(rep["matches"].values()), rep["form_vs_claim"]
    assert rep["form"]["all_checks_match"] and rep["prior_form"]["all_checks_match"]
    assert rep["form"]["required_capital_vintage"]["diff"] == 1_000_000_000   # 540억 대 530억


@needs_data
@pytest.mark.parametrize("run, ledger", [(RUN_X, True), (RUN_F, False)])
def test_gate_mailbox_links_to_the_ssot_response(run, ledger):
    """응답과 의견서는 검증팀 하위 경로가 정본이고, 게이트 우편함에는 링크만 둔다."""
    for name in (f"{run}.response.json", f"{run}.opinion.md"):
        assert (SSOT / name).is_file(), name
        link = MAILBOX / name
        assert link.is_symlink(), f"{link} 가 사본이다"
        assert link.resolve() == (SSOT / name).resolve()


@needs_data
@pytest.mark.parametrize("run, use_ledger", [(RUN_X, True), (RUN_F, False)])
def test_response_agrees_with_the_recalculation(run, use_ledger):
    request = _load(MAILBOX / f"{run}.request.json")
    response = _load(MAILBOX / f"{run}.response.json")
    if use_ledger:
        matches = nr.run_exposure(_load(LEDGER), _load(DISCLOSURE), request)["matches"]
    else:
        matches = nr.run_form(_load(DISCLOSURE), request)["matches"]
    assert nr.check_response(request, response, matches) == []


@needs_data
def test_check_response_catches_a_response_that_hides_a_mismatch():
    """변이: 불일치를 일치로 바꾸면 잡혀야 한다 (실패할 수 없는 검사는 통제가 아니다)."""
    request = _load(REQ_X)
    response = copy.deepcopy(_load(MAILBOX / f"{RUN_X}.response.json"))
    response["recalc_matches"]["ncr_market_risk"] = True
    matches = nr.run_exposure(_load(LEDGER), _load(DISCLOSURE), request)["matches"]
    problems = nr.check_response(request, response, matches)
    assert any("ncr_market_risk" in p for p in problems), problems
