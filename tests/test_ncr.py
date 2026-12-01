"""순자본비율(NCR) 산출 테스트 — 금융투자업규정 제3-6조·제3-26조."""

from __future__ import annotations

from pathlib import Path

import pytest

from risk_lib.ncr import (
    compute_ncr, compute_net_operating_capital, compute_total_risk,
    required_capital, prompt_action_grade, reconcile_prior_period,
    compute_ncr_from_result, LICENSE_MINIMUM_CAPITAL, MAINTENANCE_FACTOR,
)
from risk_lib.references import NCR_MIN, NCR_PROMPT_ACTION, NCR_EARLY_WARNING

AGENTS = Path(__file__).resolve().parent.parent / ".claude" / "agents"


# ----- 영업용순자본 ---------------------------------------------------------

def test_noc_identity():
    """영업용순자본 = 자산 − 부채 − 차감 + 가산."""
    noc = compute_net_operating_capital(
        1_000.0, 600.0,
        deductions={"유형자산": 50.0, "임차보증금 및 전세권 금액": 20.0},
        additions={"후순위차입금": 30.0})
    assert noc.net_worth == pytest.approx(400.0)
    assert noc.total_deduction == pytest.approx(70.0)
    assert noc.total_addition == pytest.approx(30.0)
    assert noc.net_operating_capital == pytest.approx(400.0 - 70.0 + 30.0)


def test_noc_lists_all_regulatory_items_even_when_zero():
    """미기재 항목도 표에 남겨 누락과 0원을 구분할 수 있어야 한다."""
    from risk_lib.references import NCR_DEDUCTION_ITEMS, NCR_ADDITION_ITEMS
    noc = compute_net_operating_capital(100.0, 50.0, deductions={"유형자산": 1.0})
    assert list(noc.deductions["item"]) == list(NCR_DEDUCTION_ITEMS)
    assert list(noc.additions["item"]) == list(NCR_ADDITION_ITEMS)


def test_noc_rejects_unknown_and_negative_items():
    with pytest.raises(ValueError, match="규정 외"):
        compute_net_operating_capital(100.0, 50.0, deductions={"임의항목": 1.0})
    with pytest.raises(ValueError, match="음수"):
        compute_net_operating_capital(100.0, 50.0, deductions={"유형자산": -1.0})
    with pytest.raises(ValueError, match="음수"):
        compute_net_operating_capital(-1.0, 50.0)


# ----- 총위험액 -------------------------------------------------------------

def test_total_risk_is_a_simple_sum_no_diversification():
    """분산효과를 인정하지 않는 단순합이어야 한다 (BIS 경제자본과 다른 점)."""
    r = compute_total_risk(100.0, 200.0, 50.0)
    assert r.total == pytest.approx(350.0)
    assert r.total == pytest.approx(r.market_risk + r.credit_risk
                                    + r.operational_risk)
    assert len(r.by_component) == 3


def test_total_risk_rejects_negative():
    with pytest.raises(ValueError, match="음수"):
        compute_total_risk(-1.0, 0.0, 0.0)


# ----- 필요유지자기자본 -----------------------------------------------------

def test_required_capital_applies_maintenance_factor():
    """필요유지자기자본 = 최저자기자본 × 70% (금융투자업규정 제3-6조).

    최저자기자본(진입요건)을 그대로 분모로 쓰면 43% 과대되어 순자본비율이
    그만큼 낮게 나온다.
    """
    total, df = required_capital(["2-1-1", "4-1-1"])     # 투자중개 · 신탁
    minimum = (LICENSE_MINIMUM_CAPITAL["2-1-1"]
               + LICENSE_MINIMUM_CAPITAL["4-1-1"])
    assert MAINTENANCE_FACTOR == 0.70
    assert total == pytest.approx(minimum * MAINTENANCE_FACTOR)
    assert total < minimum
    assert len(df) == 2
    assert (df["requirement"] < df["minimum_capital"]).all()


def test_required_capital_rejects_empty_and_unknown():
    with pytest.raises(ValueError, match="인가업무 단위가 없다"):
        required_capital([])
    with pytest.raises(ValueError, match="미등록"):
        required_capital(["존재하지않는업무"])


def test_required_capital_rejects_zero_and_negative_denominator():
    """분모가 0·음수가 되면 비율 부호가 뒤집혀 자본부족 회사가 통과로 표시된다."""
    with pytest.raises(ValueError, match="양수여야"):
        required_capital({"단위A": 0.0})
    with pytest.raises(ValueError, match="양수여야"):
        required_capital({"단위A": -1e9})


def test_negative_denominator_cannot_flip_the_verdict():
    """음수 분모 경로가 막혔는지 — 순자본 부족인데 통과로 뒤집히면 안 된다."""
    with pytest.raises(ValueError):
        compute_ncr(1_000.0, 900.0,           # 영업용순자본 100
                    market_risk=200.0, credit_risk=0.0, operational_risk=0.0,
                    licenses={"단위A": -100.0})   # 음수 분모 시도


# ----- 순자본비율 · 적기시정조치 --------------------------------------------

def test_ncr_identity():
    """NCR = (영업용순자본 − 총위험액) / 필요유지자기자본."""
    n = compute_ncr(
        1_000.0, 400.0,
        market_risk=100.0, credit_risk=80.0, operational_risk=20.0,
        licenses={"단위A": 200.0},          # 최저자기자본 → 유지 140
        deductions={"유형자산": 100.0}, additions={"후순위차입금": 50.0})
    noc = 1_000 - 400 - 100 + 50            # 550
    req = 200.0 * MAINTENANCE_FACTOR        # 140
    assert n.noc.net_operating_capital == pytest.approx(noc)
    assert n.risk.total == pytest.approx(200.0)
    assert n.surplus == pytest.approx(noc - 200.0)
    assert n.required_capital == pytest.approx(req)
    assert n.ncr == pytest.approx((noc - 200.0) / req)


def test_prompt_action_thresholds_at_the_boundary():
    """100%/50%/0% 경계 — 미만일 때만 조치가 발동한다."""
    assert prompt_action_grade(1.00) == "해당없음"     # 기준선 충족
    assert prompt_action_grade(0.999) == "경영개선권고"
    assert prompt_action_grade(0.50) == "경영개선권고"
    assert prompt_action_grade(0.499) == "경영개선요구"
    assert prompt_action_grade(0.0) == "경영개선요구"
    assert prompt_action_grade(-0.001) == "경영개선명령"


def test_strongest_action_wins():
    """중첩 시 가장 강한 조치를 반환한다."""
    for v, expected in ((-5.0, "경영개선명령"), (0.2, "경영개선요구"),
                        (0.8, "경영개선권고")):
        assert prompt_action_grade(v) == expected


def test_passes_matches_min_and_early_warning_is_internal_only():
    n = compute_ncr(
        1_000.0, 400.0, market_risk=100.0, credit_risk=100.0,
        operational_risk=0.0, licenses={"단위A": 400.0})
    assert n.passes() == (n.ncr >= NCR_MIN)
    assert n.early_warning == (n.ncr < NCR_EARLY_WARNING)
    # 조기경보 임계는 감독 기준(100%)보다 높은 내부 관리값
    assert NCR_EARLY_WARNING > NCR_PROMPT_ACTION["경영개선권고"]


def test_legacy_ncr_is_reported_separately():
    """舊 NCR(영업용순자본/총위험액)은 별도 값이며 신 NCR과 혼용 불가."""
    n = compute_ncr(1_000.0, 400.0, market_risk=100.0, credit_risk=100.0,
                    operational_risk=0.0, licenses={"단위A": 200.0})
    assert n.legacy_ncr == pytest.approx(n.noc.net_operating_capital
                                         / n.risk.total)
    assert n.legacy_ncr != pytest.approx(n.ncr)


# ----- 전월 대사 (SEC-NCR-004) ----------------------------------------------

def test_prior_period_reconciliation(result):
    cur = compute_ncr_from_result(result, seed=42)
    prior = compute_ncr(
        cur.noc.total_assets * 0.97, cur.noc.total_liabilities * 0.975,
        market_risk=cur.risk.market_risk * 1.06,
        credit_risk=cur.risk.credit_risk,
        operational_risk=cur.risk.operational_risk,
        licenses={"단위A": cur.required_capital})
    recon = reconcile_prior_period(cur, prior)
    assert {"항목", "전월", "당월", "증감"} <= set(recon.columns)
    # 증감 = 당월 − 전월
    assert (recon["증감"] == recon["당월"] - recon["전월"]).all()
    # 최상위 두 항목은 NCR 기여도를 갖는다
    contrib = recon.set_index("항목")["NCR 기여(%p, 분모불변 가정)"]
    assert not contrib.loc["영업용순자본"] != contrib.loc["영업용순자본"]  # not NaN
    assert not contrib.loc["총위험액"] != contrib.loc["총위험액"]


# ----- 파이프라인 연계 · 보고서 ---------------------------------------------

def test_ncr_from_result_is_deterministic(result):
    a = compute_ncr_from_result(result, seed=42)
    b = compute_ncr_from_result(result, seed=42)
    assert a.ncr == pytest.approx(b.ncr, rel=1e-12)
    assert a.noc.net_operating_capital == pytest.approx(
        b.noc.net_operating_capital, rel=1e-12)


def test_ncr_page_renders_and_flags_demo_status(result):
    from risk_lib.ops_pages.market_trading import page_ncr
    html = page_ncr(result)
    assert "순자본비율" in html
    assert "적기시정조치" in html
    assert "전월 대비 대사" in html
    # 규제 제출용이 아님을 반드시 표기
    assert "규제 제출용이 아닙니다" in html
    # 舊 NCR과의 체계 차이 경고
    assert "舊 NCR" in html


def test_ncr_page_registered():
    from risk_lib.page_registry import PAGES
    specs = [p for p in PAGES if p.filename == "64_ncr.html"]
    assert len(specs) == 1
    assert callable(specs[0].resolve())


# ----- 담당 에이전트 --------------------------------------------------------

def test_prudential_agent_exists_and_owns_ncr_requirements():
    from risk_lib import rynta
    txt = (AGENTS / "prudential-capital-analyst.md").read_text(encoding="utf-8")
    assert "PRD-NCR" in txt and "SEC-NCR-001~004" in txt
    # BIS와의 혼용 금지가 명시돼야 한다 (분자·분모가 다른 체계)
    assert "BIS 자본비율과 혼용 금지" in txt
    df = rynta.coverage_frame()
    ncr_reqs = df[df["product"] == "PRD-NCR"]
    assert (ncr_reqs["owner"] == "prudential-capital-analyst").all()


def test_no_scoped_requirement_is_unowned():
    """NCR 담당 신설로 미배정 요건이 0이어야 한다."""
    from risk_lib import rynta
    df = rynta.coverage_frame()
    scoped = df[df["status"] != "platform"]
    orphans = list(scoped[scoped["owner"] == ""]["id"])
    assert not orphans, f"미배정 요건: {orphans}"


# ----- 2선 대사 (검수 6단계: NCR 이 run_consistency_checks 에 인자 자체가 없었다) ----

def _ncr_for_check():
    # 원 단위 규모. 필요유지자기자본이 인가 단위 최저자본(수백억 원)이라 작은
    # 수로 만들면 비율이 0 에 붙어 검사가 무엇을 보는지 드러나지 않는다.
    return compute_ncr(
        1.0e12, 7.0e11, market_risk=6.0e10, credit_risk=4.0e10,
        operational_risk=2.0e10, licenses=["1-1-1"],
        deductions={"유형자산": 3.0e10}, additions={"후순위차입금": 1.0e10})


def _run(ncr, itype):
    from risk_lib.validation import consistency as C
    rep = C.ValidationReport()
    C._check_ncr(ncr, {"institution_type": itype}, rep)
    return {c.name: c for c in rep.checks}


def test_ncr_check_passes_on_a_consistent_result():
    out = _run(_ncr_for_check(), "은행")
    assert out["ncr_components_sum"].status == "PASS"
    assert out["ncr_identity"].status == "PASS"
    assert out["ncr_min"].status == "PASS" and "참고치" in out["ncr_min"].detail


def test_ncr_check_recomputes_the_ratio_and_the_grade():
    n = _ncr_for_check()
    n.ncr = n.ncr * 1.10               # 산식과 어긋난 비율을 심는다
    out = _run(n, "증권")
    assert out["ncr_identity"].status == "FAIL"
    assert "재계산" in out["ncr_identity"].detail


def test_ncr_check_catches_a_component_sum_break():
    n = _ncr_for_check()
    n.risk.total = n.risk.total + 5.0e9
    out = _run(n, "증권")
    assert out["ncr_components_sum"].status == "FAIL"
    assert "총위험액" in out["ncr_components_sum"].detail


def test_ncr_shortfall_blocks_approval_only_under_the_ncr_regime():
    n = compute_ncr(
        1.0e12, 9.5e11, market_risk=6.0e10, credit_risk=4.0e10,
        operational_risk=2.0e10, licenses=["1-1-1"])
    assert n.ncr < NCR_MIN
    sec = _run(n, "증권")["ncr_min"]
    assert sec.status == "FAIL" and sec.blocks_approval
    bank = _run(n, "은행")["ncr_min"]
    assert bank.status == "WARN" and not bank.blocks_approval
    unknown = _run(n, None)["ncr_min"]
    assert unknown.status == "WARN" and not unknown.blocks_approval


def test_ncr_check_records_that_it_did_not_run_without_input():
    from risk_lib.validation import consistency as C
    rep = C.ValidationReport()
    C._check_ncr(None, {}, rep)
    assert [c.name for c in rep.checks] == ["ncr_not_run"]
    assert rep.checks[0].status == "WARN"


# ----- 시행령 별표 1 인가업무 단위 · 서식 항목 (2026-12 보완) ------------------

def test_license_units_follow_the_enforcement_decree_table():
    """이전 표는 투자중개업 30억원·집합투자업 80억원이었다. 현행은 40억원·120억원이다."""
    e = 100_000_000
    assert LICENSE_MINIMUM_CAPITAL["1-1-1"] == 500 * e      # 투자매매 · 증권 · 일반·전문
    assert LICENSE_MINIMUM_CAPITAL["2-1-1"] == 40 * e       # 투자중개 · 증권 · 일반·전문
    assert LICENSE_MINIMUM_CAPITAL["3-1-1"] == 120 * e      # 집합투자
    assert LICENSE_MINIMUM_CAPITAL["4-1-1"] == 250 * e      # 신탁
    total, df = required_capital(["2-1-1"])
    assert total == pytest.approx(40 * e * MAINTENANCE_FACTOR)
    assert set(df["source"]) == {"시행령 별표 1"}


def test_required_capital_rejects_double_counting_a_unit():
    with pytest.raises(ValueError, match="두 번"):
        required_capital(["2-1-1", "2-1-1"])


def test_manual_minimum_capital_is_marked_as_manual():
    total, df = required_capital({"등록업무 합계": 10.0e9})
    assert total == pytest.approx(7.0e9)
    assert set(df["source"]) == {"수기입력"}


def test_deduction_and_addition_items_are_the_form_items_with_citations():
    from risk_lib.references import (
        NCR_ADDITION_BASIS, NCR_ADDITION_ITEMS, NCR_DEDUCTION_BASIS, NCR_DEDUCTION_ITEMS,
    )
    assert len(NCR_DEDUCTION_ITEMS) == 12 and len(NCR_ADDITION_ITEMS) == 5
    assert all(NCR_DEDUCTION_BASIS[i] for i in NCR_DEDUCTION_ITEMS)
    assert all(NCR_ADDITION_BASIS[i] for i in NCR_ADDITION_ITEMS)
    # 차감은 제3-14조, 가산은 제3-12조다 (이전 표기는 차감 제3-11조, 가산 제3-14조)
    assert NCR_DEDUCTION_BASIS["유형자산"].startswith("제3-14조")
    assert NCR_ADDITION_BASIS["후순위차입금"].startswith("제3-12조")


def test_informal_item_names_are_rejected():
    for legacy in ("고정자산", "임차보증금"):
        with pytest.raises(ValueError, match="규정 외"):
            compute_net_operating_capital(100.0, 50.0, deductions={legacy: 1.0})


# ----- 위험액 서식 세부 · 운영위험액 산식 (제3-22조 · 제3-23조) ------------------

def test_credit_risk_reduction_is_subtracted_and_detail_must_add_up():
    from risk_lib.ncr import sum_risk_items
    items = {"대고객 신용공여": 100.0, "신용위험액 경감": 30.0}
    assert sum_risk_items("신용위험액", items) == pytest.approx(70.0)
    r = compute_total_risk(10.0, 70.0, 5.0, detail={"신용위험액": items})
    assert r.total == pytest.approx(85.0)
    assert r.detail.set_index("item").loc["신용위험액 경감", "signed_amount"] == \
        pytest.approx(-30.0)
    with pytest.raises(ValueError, match="세부 합"):
        compute_total_risk(10.0, 100.0, 5.0, detail={"신용위험액": items})
    with pytest.raises(ValueError, match="규정 외"):
        sum_risk_items("시장위험액", {"VaR": 1.0})


def test_operational_risk_takes_the_larger_of_business_line_and_floor():
    from risk_lib.ncr import compute_operational_risk
    low = compute_operational_risk(legal_minimum_capital=1_000.0,
                                   business_line_amount=50.0)
    assert low.floor == pytest.approx(100.0) and low.total == pytest.approx(100.0)
    high = compute_operational_risk(legal_minimum_capital=1_000.0,
                                    business_line_amount=150.0,
                                    collective_investment_risk=7.0)
    assert high.base == pytest.approx(150.0) and high.total == pytest.approx(157.0)


def test_operational_risk_business_line_weights_and_negative_average():
    from risk_lib.ncr import business_line_operational_risk
    amt = business_line_operational_risk({"위탁매매": [100.0, 200.0, 300.0],
                                          "자기매매(채권)": [-50.0, -10.0, 30.0]})
    assert amt == pytest.approx(200.0 * 0.12)      # 연평균이 음수인 영업은 0
    with pytest.raises(ValueError, match="별표 9"):
        business_line_operational_risk({"없는 영업": [1.0]})


def test_operational_risk_grade_adjustment_and_argument_rules():
    from risk_lib.ncr import compute_operational_risk
    kw = {"legal_minimum_capital": 1_000.0, "business_line_amount": 200.0}
    g1 = compute_operational_risk(**kw, risk_grade=1)
    assert g1.grade_adjustment == pytest.approx(-24.0) and g1.total == pytest.approx(176.0)
    assert compute_operational_risk(**kw, risk_grade=10).total == pytest.approx(220.0)
    assert compute_operational_risk(**kw, risk_grade=5).grade_adjustment == 0.0
    with pytest.raises(ValueError, match="1~10"):
        compute_operational_risk(**kw, risk_grade=11)
    with pytest.raises(ValueError, match="함께"):
        compute_operational_risk(**kw, risk_grade=1, grade_adjustment=-1.0)
    with pytest.raises(ValueError, match="하나만"):
        compute_operational_risk(legal_minimum_capital=1_000.0)


def test_compute_ncr_carries_the_operational_formula():
    from risk_lib.ncr import compute_operational_risk
    op = compute_operational_risk(legal_minimum_capital=1_000.0,
                                  business_line_amount=30.0)
    n = compute_ncr(1_000.0, 400.0, market_risk=50.0, credit_risk=50.0,
                    operational_risk=op, licenses={"단위A": 200.0})
    assert n.operational is op
    assert n.risk.operational_risk == pytest.approx(100.0)


# ----- 레버리지 축 (별표 10의2) -------------------------------------------------

def test_leverage_ratio_and_its_prompt_action_thresholds():
    from risk_lib.ncr import compute_leverage, leverage_action_grade
    lev = compute_leverage(1_000.0, 100.0, asset_deductions={"투자자예수금": 100.0},
                           asset_additions={"가산": 50.0},
                           equity_deductions={"대손준비금": 10.0})
    assert lev.total_assets == pytest.approx(950.0) and lev.equity == pytest.approx(90.0)
    assert lev.ratio == pytest.approx(950.0 / 90.0)
    assert leverage_action_grade(11.00) == "해당없음"          # 초과해야 조치다
    assert leverage_action_grade(11.01) == "경영개선권고"
    assert leverage_action_grade(13.01) == "경영개선요구"
    assert leverage_action_grade(9.01, consecutive_net_loss=True) == "경영개선권고"
    assert leverage_action_grade(11.01, consecutive_net_loss=True) == "경영개선요구"
    with pytest.raises(ValueError, match="분모"):
        compute_leverage(100.0, 10.0, equity_deductions={"대손준비금": 10.0})


def test_prompt_action_takes_the_stronger_of_the_two_axes():
    from risk_lib.ncr import prompt_action
    assert prompt_action(1.5, 12.0)[0] == "경영개선권고"       # 레버리지 축만 발동
    grade, why = prompt_action(0.3, 12.0)
    assert grade == "경영개선요구" and len(why) == 2           # 순자본비율 축이 더 강하다
    assert prompt_action(-0.1, 14.0)[0] == "경영개선명령"
    assert prompt_action(1.5) == ("해당없음", [])


def test_ncr_check_recomputes_the_grade_on_both_axes():
    from risk_lib.ncr import compute_leverage
    n = compute_ncr(1.0e12, 7.0e11, market_risk=6.0e10, credit_risk=4.0e10,
                    operational_risk=2.0e10, licenses=["1-1-1"],
                    leverage=compute_leverage(1.2e13, 1.0e12))     # 1,200%
    assert n.ncr >= NCR_MIN and n.action == "경영개선권고"
    assert _run(n, "증권")["ncr_identity"].status == "PASS"
    n.action = "해당없음"                                     # 레버리지 축을 빠뜨린 등급
    out = _run(n, "증권")["ncr_identity"]
    assert out.status == "FAIL" and "등급" in out.detail


def test_ncr_component_ledger_translates_fully():
    import re

    import pandas as pd

    from risk_lib.datamodel.catalog import NCR_COMPONENT
    from risk_lib.datamodel.materialize import ncr_component_frame
    from risk_lib.ui_studio import export_en
    tr = export_en.Translator()
    hangul = re.compile(r"[가-힣]")
    df = ncr_component_frame(_ncr_for_check(), "2026-09-30")
    left = [v for col in df.columns for v in pd.unique(df[col].dropna())
            if isinstance(v, str) and hangul.search(tr.text(v))]
    left += [s for s in [NCR_COMPONENT.korean] + [c.korean for c in NCR_COMPONENT.columns]
             if hangul.search(tr.text(s))]
    assert not left, left


# ----- 공시 입력 산출 (risk_lib.ncr_disclosure). 합성 수치만 쓴다 -----------------

_E = 100_000_000


def _disclosure_input(**over):
    inp = {
        "schema": "heimdall.ncr_disclosure/1",
        "institution_label": "합성증권사", "institution_code": "SYN",
        "institution_type": "증권", "asof": "2026-09-30", "data_origin": "합성",
        "balance_sheet": {"total_assets": 20_000 * _E, "total_liabilities": 17_000 * _E,
                          "total_equity": 3_000 * _E},
        "deductions": {"유형자산": 200 * _E,
                       "선급금, 선급법인세, 이연법인세자산 및 선급비용": 50 * _E,
                       "기타 차감항목": 30 * _E},
        "additions": {"유동자산 대손충당금": 10 * _E},
        "market_risk_items": {"주식위험액": 100 * _E, "금리위험액": 300 * _E,
                              "외환위험액": 20 * _E},
        "credit_risk_items": {"대고객 신용공여": 400 * _E, "예금, 예치금, 콜론": 50 * _E,
                              "신용위험액 경감": 150 * _E},
        "operational_risk": {"business_line_amount": 120 * _E,
                             "grade_adjustment": -4.8 * _E},
        "licenses": ["1-1-1", "2-1-1"],
        "leverage": {"bs_total_assets": 20_000 * _E, "bs_equity": 3_000 * _E,
                     "asset_deductions": {"투자자예수금 등": 4_000 * _E}},
        # 손으로 계산한 공시값이다. 엔진 산출을 베끼지 않는다.
        "disclosed": {"net_worth": 3_000 * _E, "total_deduction": 280 * _E,
                      "total_addition": 10 * _E, "net_operating_capital": 2_730 * _E,
                      "market_risk": 420 * _E, "credit_risk": 300 * _E,
                      "operational_floor": 54 * _E, "operational_risk": 115.2 * _E,
                      "total_risk": 835.2 * _E, "surplus": 1_894.8 * _E,
                      "legal_minimum_capital": 540 * _E, "required_capital": 378 * _E,
                      "ncr_pct": 501.27, "leverage_pct": {"value": 533, "decimals": 0}},
        "bs_cross_checks": [
            {"target": "차감:유형자산", "basis": "제3-14조①1", "mapping": "확정",
             "terms": [{"account": "유형자산", "amount": 200 * _E}]},
            {"target": "차감:기타 차감항목", "basis": "제3-14조①12~17", "mapping": "부분",
             "terms": [{"account": "무형자산", "amount": 25 * _E}]},
        ],
        "assumptions": ["합성 입력이다"],
    }
    inp.update(over)
    return inp


def _write(directory, inp, name="in.json"):
    import json
    directory.mkdir(parents=True, exist_ok=True)
    p = directory / name
    p.write_text(json.dumps(inp, ensure_ascii=False), encoding="utf-8")
    return p


def test_disclosure_run_reproduces_hand_computed_figures(tmp_path):
    from risk_lib import ncr_disclosure as D
    from risk_lib.validation import independent as iv
    r = D.run(_write(tmp_path, _disclosure_input()), out_dir=tmp_path / "out")
    assert set(r.recon["판정"]) == {"일치"}
    assert r.result.ncr == pytest.approx(1_894.8 / 378)
    assert r.result.action == "해당없음"
    checks = {c.name: c for c in r.report.checks}
    assert checks["ncr_disclosure_reconciles"].status == "PASS"
    assert checks["ncr_operational_formula"].status == "PASS"
    assert checks["ncr_leverage_axis"].status == "PASS"
    assert checks["ncr_bs_crosscheck"].status == "WARN"       # '부분' 매핑이 남아 있다
    assert "ncr_risk_items_from_disclosure" not in checks     # 합성 입력은 외부공시가 아니다
    # 3선 요청: NCR 재계산 대상 전부를 싣고, 응답 전에는 결재할 수 없다 (fail-closed)
    assert [t["key"] for t in r.request.recalc_targets] == \
        [k for k, _, _ in iv.NCR_RECALC_SCOPE]
    assert r.gate.status == "응답대기"
    with pytest.raises(iv.IndependentValidationPending):
        r.gate.require()
    line2, line3 = D.validation_lines(r)
    assert line2.startswith("자체검증 (2선)") and "FAIL 0" in line2
    assert "응답대기 (IVR-" in line3
    out = tmp_path / "out"
    for suffix in ("_ncr.html", "_reconciliation.csv", "_bs_crosscheck.csv",
                   "_val_check.csv", "_ncr_component.csv", "_summary.json"):
        assert (out / f"SYN_2026-09-30{suffix}").exists(), suffix
    assert (out / f"{r.request.run_id}.request.json").exists()


def test_disclosure_mismatch_fails_and_blocks_approval(tmp_path):
    from risk_lib import ncr_disclosure as D
    inp = _disclosure_input()
    inp["disclosed"]["ncr_pct"] = 501.37                       # 0.1%p 어긋난 공시값
    r = D.run(_write(tmp_path, inp))
    assert r.recon.set_index("key").loc["ncr_pct", "판정"] == "불일치"
    c = {c.name: c for c in r.report.checks}["ncr_disclosure_reconciles"]
    assert c.status == "FAIL" and c.blocks_approval


def test_disclosure_input_is_rejected_when_malformed():
    from risk_lib import ncr_disclosure as D
    with pytest.raises(ValueError, match="스키마"):
        D.validate_input(_disclosure_input(schema="x"))
    with pytest.raises(ValueError, match="market_risk"):
        D.validate_input(_disclosure_input(market_risk=1.0))  # 합계와 세부를 함께 준다
    bs = _disclosure_input()
    bs["balance_sheet"]["total_equity"] += 1_000.0
    with pytest.raises(ValueError, match="자산 - 부채"):
        D.validate_input(bs)


def test_request_id_is_stable_for_the_same_input_and_moves_with_it(tmp_path):
    from risk_lib import ncr_disclosure as D
    a = D.run(_write(tmp_path / "a", _disclosure_input()), out_dir=tmp_path / "a")
    b = D.run(_write(tmp_path / "b", _disclosure_input()), out_dir=tmp_path / "b")
    assert a.request.request_id == b.request.request_id
    inp = _disclosure_input(disclosed={})
    inp["additions"]["유동자산 대손충당금"] = 11 * _E
    c = D.run(_write(tmp_path / "c", inp), out_dir=tmp_path / "c")
    assert c.request.request_id != a.request.request_id
    # 대사할 공시값이 없으면 확인하지 못한 것이다. 통과로 세지 않는다
    assert {x.name: x for x in c.report.checks}[
        "ncr_disclosure_reconciles"].status == "WARN"


def test_disclosure_page_renders_with_prior_quarter_and_no_long_dashes(tmp_path):
    from risk_lib import ncr_disclosure as D
    prior = _disclosure_input(asof="2026-06-30", disclosed={},
                              licenses={"법정자본금 합계": 540 * _E})
    r = D.run(_write(tmp_path, _disclosure_input()),
              prior_path=_write(tmp_path, prior, "prior.json"), out_dir=tmp_path / "out")
    html = (tmp_path / "out" / "SYN_2026-09-30_ncr.html").read_text(encoding="utf-8")
    for s in ("합성증권사", "64-7. 공시 대사", "64-8. 재무상태표 교차검증",
              "64-9. 검증 상태", "전분기 대비 대사", "레버리지비율",
              "규제 제출용이 아닙니다", "응답대기"):
        assert s in html, s
    assert "—" not in html and "–" not in html
    assert (tmp_path / "out" / "SYN_2026-06-30_reconciliation.csv").exists()


# ----- 저장소에 둔 공시 사례 (익명 표기, risk_lib/data/ncr_disclosure) -------------

def test_bundled_case_reconciles_to_its_disclosure():
    from risk_lib import ncr_disclosure as D
    assert [(cur.name, prev.name if prev else None)
            for cur, prev in D.bundled_cases()] == \
        [("KK_2026-09-30.json", "KK_2026-06-30.json")]
    (s,) = D.case_summaries()
    assert (s["label"], s["label_en"], s["asof"]) == \
        ("KK증권사", "KK Securities", "2026-09-30")
    assert s["matched"] == len(s["recon"]) == 15
    assert s["ncr"] == pytest.approx(4.7353, abs=5e-5)          # 공시 473.53%
    assert s["action"] == "해당없음"
    assert s["self_validation"]["FAIL"] == 0
    # 비율은 공시 자릿수대로 적는다 (순자본비율 소수 둘째 자리, 레버리지비율 정수)
    rows = {r[0]: r for r in s["recon"]}
    assert rows["순자본비율"][1:3] == ["473.53%", "473.5340%"]
    assert rows["레버리지비율"][1] == "192%"


def test_bundled_case_request_is_dispatched_and_the_gate_stays_closed():
    """화면에 보이는 사례는 지금 코드·입력으로 만든 3선 요청이 발신돼 있어야 한다.
    입력이나 엔진이 바뀌어 요청이 달라지면 이 검사가 다시 발신하라고 멈춘다."""
    from risk_lib import ncr_disclosure as D
    from risk_lib.validation import independent as iv
    (r,) = D.case_runs()
    d = Path(D.__file__).resolve().parents[1] / iv.DEFAULT_DIR
    assert iv.dispatched(r.request, d), r.request.request_id
    if r.gate.status == "응답대기":
        with pytest.raises(iv.IndependentValidationPending):
            r.gate.require()


def test_ncr_page_shows_the_bundled_disclosure_case(result):
    from risk_lib.ops_pages.market_trading import page_ncr
    html = page_ncr(result)
    card = html[html.index("64-7. 공시 기반 산출 사례"):html.index("근거 규정")]
    for s in ("KK증권사", "473.53%", "15/15 일치", "상시 독립검증 (3선)"):
        assert s in card, s
    assert "—" not in card and "–" not in card
