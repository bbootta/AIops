"""익스포져 원장 기반 순자본비율 (risk_lib.ncr_exposure).

앞부분은 합성 수치만 쓰는 단위 시험이다. 뒷부분은 저장소에 둔 익명 사례
(KR_SEC_KK, 외부공시)가 공시와 어디까지 맞고 어디서 왜 다른지를 고정한다.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from risk_lib import ncr_exposure as X

_E = 100_000_000


# ----- 위험값 격자와 산식 -------------------------------------------------------

def test_rule_grid_values_follow_the_detailed_rules():
    """별표 5 위험값. 주식은 개별 + 일반(8%), 신용은 <표 13> 거래상대방 격자다."""
    r = {k: v for k, (v, _) in X.RULES.items()}
    assert r["주식:유가·해외적격:충족"] == pytest.approx(0.12)
    assert r["주식:코스닥:미충족"] == pytest.approx(0.18)
    assert r["주식:투자목적"] == 0.20
    assert r["주식:투자목적:조합·창업벤처PEF"] == 0.16
    assert r["외환"] == 0.08
    assert r["집합:신탁방식 별도예치금"] == 0.005
    assert r["집합:판매:시가평가"] == 0.002
    assert r["표13:적격금융기관:AAA~AA-"] == 0.008
    assert r["표13:해외현지법인·역외금융회사:AAA~AA-"] == 0.024
    assert r["기타자산"] == 0.32
    assert all(cite for _, cite in X.RULES.values()), "근거 없는 위험값이 있다"


def test_concentration_add_on_matches_the_worked_example():
    """해설서 예시: 120억원·18% 보유, 개별위험값 20% → 5~15% 구간 50%, 15~18% 구간 100%."""
    got = X.concentration_add_on(120 * _E, 18.0, 0.20)
    per_pct = 120 * _E / 18
    assert got == pytest.approx(10 * per_pct * 0.20 * 0.5 + 3 * per_pct * 0.20 * 1.0)
    assert got == pytest.approx(1_066_666_666.67, abs=1)
    assert X.concentration_add_on(120 * _E, 5.0, 0.20) == 0.0
    assert X.concentration_add_on(10 * _E, 30.0, 0.20) == pytest.approx(
        10 * _E / 30 * 0.20 * (10 * 0.5 + 10 * 1.0 + 5 * 2.0))


@pytest.mark.parametrize("row, want", [
    ({"method": "rv", "amount": 100.0, "rv": 0.12}, 12.0),
    # [신용공여 - 담보 × 50%] × 위험값: 100 - 140 × 0.5 = 30 → 2.4
    ({"method": "신용공여", "amount": 100.0, "rv": 0.08,
      "params": {"collateral_ratio": 1.4}}, 2.4),
    # 담보가 충분하면 0 아래로 내려가지 않는다
    ({"method": "신용공여", "amount": 100.0, "rv": 0.08,
      "params": {"collateral_ratio": 2.5}}, 0.0),
    # [{증권 평가액 × (1 - 시장위험값)} - 매도액] × 위험값
    ({"method": "RP매도", "amount": 100.0, "rv": 0.008,
      "params": {"collateral_net": 110.0}}, 0.08),
    ({"method": "동시결제", "amount": 1_000.0, "rv": 0.008,
      "params": {"market_rv": 0.0125}}, 0.1),
    ({"method": "고정", "amount": None, "params": {"risk": 71.0}}, 71.0),
])
def test_row_risk_methods(row, want):
    base = {"id": "T", "treatment": "신용", "side": "자산"}
    assert X.row_risk({**base, **row}) == pytest.approx(want)


def test_rows_outside_risk_treatment_carry_no_risk():
    for t in ("차감", "가산", "비대상", "외환포지션", "미배정"):
        assert X.row_risk({"id": "T", "treatment": t, "method": "rv",
                           "amount": 100.0, "rv": 0.5}) == 0.0


def test_fx_risk_is_the_larger_of_net_long_and_net_short():
    rows = [
        {"id": "A", "label": "USD 자산", "side": "자산", "amount": 100.0, "ccy": "USD",
         "basis": "공시"},
        {"id": "B", "label": "USD 부채", "side": "부채", "amount": 30.0, "ccy": "USD",
         "basis": "공시"},
        {"id": "C", "label": "JPY 부채", "side": "부채", "amount": 90.0, "ccy": "JPY",
         "basis": "공시"},
        {"id": "D", "label": "원화", "side": "자산", "amount": 1e9, "ccy": "KRW",
         "basis": "공시"},
        {"id": "E", "label": "차감 외화", "side": "자산", "amount": 50.0, "ccy": "USD",
         "fx": False, "basis": "공시"},
    ]
    risk, pos = X.fx_risk(rows)
    assert set(pos["id"]) == {"A", "B", "C"}       # 원화 행과 fx=false 행은 빠진다
    assert risk == pytest.approx(max(70.0, 90.0) * 0.08)


# ----- 합성 원장 한 벌 ----------------------------------------------------------

def _disclosure():
    """손으로 맞춘 공시 입력 (heimdall.ncr_disclosure/1). 엔진 산출을 베끼지 않는다."""
    return {
        "schema": "heimdall.ncr_disclosure/1",
        "institution_label": "합성증권사", "institution_code": "SYN",
        "institution_type": "증권", "asof": "2026-09-30", "data_origin": "합성",
        "balance_sheet": {"total_assets": 1_000 * _E, "total_liabilities": 400 * _E,
                          "total_equity": 600 * _E},
        "deductions": {"유형자산": 50 * _E},
        "additions": {"유동자산 대손충당금": 1 * _E},
        "market_risk_items": {"주식위험액": 12 * _E, "외환위험액": 4 * _E},
        "credit_risk_items": {"예금, 예치금, 콜론": 0.8 * _E, "대고객 신용공여": 2.4 * _E},
        "operational_risk": {"business_line_amount": 30 * _E},
        "licenses": ["1-1-1", "2-1-1"],
        "disclosed": {"net_worth": 600 * _E, "total_deduction": 50 * _E,
                      "total_addition": 1 * _E, "net_operating_capital": 551 * _E,
                      "market_risk": 16 * _E, "credit_risk": 3.2 * _E,
                      "operational_floor": 54 * _E, "operational_risk": 54 * _E,
                      "total_risk": 73.2 * _E, "surplus": 477.8 * _E,
                      "legal_minimum_capital": 540 * _E, "required_capital": 378 * _E,
                      "ncr_pct": 126.40},
        "assumptions": ["합성 입력이다"],
    }


def _ledger():
    """위 공시에 맞춘 합성 원장. 자산 1,000억 = 예치금 500 + 주식 100 + 대출 300 + 유형 50 + 외화 50."""
    def row(i, **kw):
        base = {"id": i, "bs_section": "현금 및 예치금", "account": i, "label": i,
                "side": "자산", "ccy": "KRW", "basis": "공시", "method": None,
                "rule": None, "rv": None}
        base.update(kw)
        return base
    return {
        "schema": X.SCHEMA, "institution_code": "SYN_SEC", "institution_label": "합성증권사",
        "institution_label_en": "Synthetic Securities", "institution_type": "증권",
        "regime": "NCR", "asof": "2026-09-30", "data_origin": "합성",
        "disclosure_input": "SYN.json",
        "balance_sheet": {"total_assets": 1_000 * _E, "total_liabilities": 400 * _E,
                          "total_equity": 600 * _E,
                          "asset_sections": {"현금 및 예치금": 550 * _E, "증권": 100 * _E,
                                             "대출채권": 300 * _E, "유형자산": 50 * _E}},
        "licenses": ["1-1-1", "2-1-1"],
        "operational_risk": {"business_line_amount": 30 * _E},
        "residual_causes": {},
        "rows": [
            row("D1", amount=100 * _E, treatment="신용", item="예금, 예치금, 콜론",
                method="rv", rule="표13:적격금융기관:AAA~AA-", rv=0.008),
            row("D2", amount=400 * _E, treatment="비대상", rule="비대상", rv=0.0),
            row("F1", amount=50 * _E, ccy="USD", treatment="비대상", rule="비대상", rv=0.0),
            row("S1", bs_section="증권", amount=100 * _E, treatment="주식위험액",
                method="rv", rule="주식:유가·해외적격:충족", rv=0.12),
            row("L1", bs_section="대출채권", amount=100 * _E, treatment="신용",
                item="대고객 신용공여", method="신용공여", rule="표13:개인", rv=0.08,
                params={"collateral_ratio": 1.4}),
            row("L2", bs_section="대출채권", amount=200 * _E, treatment="비대상",
                rule="비대상", rv=0.0),
            row("P1", bs_section="유형자산", amount=50 * _E, treatment="차감", item="유형자산"),
            row("A1", side="부외", bs_section="부외", amount=1 * _E, treatment="가산",
                item="유동자산 대손충당금"),
        ],
    }


@pytest.fixture
def syn(tmp_path, monkeypatch):
    d = tmp_path / "disc"
    d.mkdir()
    (d / "SYN.json").write_text(json.dumps(_disclosure(), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(X, "_DISCLOSURE_DIR", d)
    return _ledger()


def test_synthetic_ledger_reproduces_the_hand_computed_disclosure(syn):
    X.validate_ledger(syn)
    run = X.compute(syn)
    n = run.result
    assert run.market_items["주식위험액"] == pytest.approx(12 * _E)
    assert run.market_items["외환위험액"] == pytest.approx(50 * _E * 0.08)   # USD 순매입
    assert run.credit_items == pytest.approx({"예금, 예치금, 콜론": 0.8 * _E,
                                              "대고객 신용공여": 2.4 * _E})
    assert n.noc.net_operating_capital == pytest.approx(551 * _E)
    assert n.risk.operational_risk == pytest.approx(54 * _E)   # 법정자본금 10%가 더 크다
    assert n.ncr == pytest.approx((551 - 73.2) / 378)
    recon = X.reconcile(run)
    assert set(recon["판정"]) == {"일치"}, recon[recon["판정"] != "일치"]
    tie = X.bs_tie(syn)
    assert float(tie["차이"].abs().max()) == 0.0


def test_synthetic_self_validation_passes_and_flags_what_it_cannot_confirm(syn):
    run = X.compute(syn)
    rep = X.self_validation(run)
    c = {x.name: x for x in rep.checks}
    for k in ("ncrx_bs_tie", "ncrx_rv_grid", "ncrx_unassigned", "ncrx_reconcile_items",
              "ncrx_ncr_vs_disclosure", "ncrx_calibration_share"):
        assert c[k].status == "PASS", (k, c[k].detail)
    assert rep.controls_summary().get("FAIL", 0) == 0


def test_self_validation_fails_when_a_rule_row_leaves_the_grid(syn):
    led = copy.deepcopy(syn)
    led["rows"][3]["rv"] = 0.10                     # 규칙은 12% 인데 10% 를 적었다
    rep = X.self_validation(X.compute(led))
    c = {x.name: x for x in rep.checks}
    assert c["ncrx_rv_grid"].status == "FAIL" and "S1" in c["ncrx_rv_grid"].detail


def test_self_validation_fails_when_the_balance_sheet_does_not_tie(syn):
    led = copy.deepcopy(syn)
    led["rows"][1]["amount"] -= 1_000.0
    c = {x.name: x for x in X.self_validation(X.compute(led)).checks}
    assert c["ncrx_bs_tie"].status == "FAIL"


def test_unexplained_difference_fails_and_explained_difference_warns(syn):
    led = copy.deepcopy(syn)
    led["rows"][0]["amount"] = 110 * _E               # 예금 위험액이 공시보다 크다
    led["rows"][1]["amount"] = 390 * _E               # 재무상태표는 그대로 맞춘다
    c = {x.name: x for x in X.self_validation(X.compute(led)).checks}
    assert c["ncrx_reconcile_items"].status == "FAIL", "원인 없는 차이가 통과했다"
    led["residual_causes"] = {k: "합성 차이" for k in (
        "예금, 예치금, 콜론", "신용위험액", "총위험액", "잉여자본", "순자본비율")}
    c = {x.name: x for x in X.self_validation(X.compute(led)).checks}
    assert c["ncrx_reconcile_items"].status == "WARN"
    assert c["ncrx_ncr_vs_disclosure"].status == "WARN"   # 1%p 안의 차이


def test_overrides_do_not_touch_the_ledger(syn):
    before = json.dumps(syn, sort_keys=True, ensure_ascii=False)
    alt = X.compute(syn, overrides={"S1": {"rv": 0.16}})
    assert alt.market_items["주식위험액"] == pytest.approx(16 * _E)
    assert json.dumps(syn, sort_keys=True, ensure_ascii=False) == before
    assert X.compute(syn).fingerprint == X.compute(syn).fingerprint


@pytest.mark.parametrize("mutate, msg", [
    (lambda l: l.update(schema="x"), "스키마"),
    (lambda l: l["rows"][0].update(treatment="없는처리"), "처리 구분"),
    (lambda l: l["rows"][0].update(item="없는 항목"), "신용위험액 항목"),
    (lambda l: l["rows"][6].update(item="없는 차감"), "차감 항목"),
    (lambda l: l["rows"][0].update(rule="없는 규칙"), "위험값 규칙"),
    (lambda l: l["rows"][0].update(basis="역산"), "calibration"),
    (lambda l: l["rows"][1].update(id="D1"), "중복"),
])
def test_malformed_ledger_is_rejected(mutate, msg):
    led = _ledger()
    mutate(led)
    with pytest.raises(ValueError, match=msg):
        X.validate_ledger(led)


# ----- 저장소 사례 (익명 표기, 외부공시) ----------------------------------------

@pytest.fixture(scope="module")
def kk():
    (case,) = X.case_runs()
    return case


def test_bundled_case_is_the_anonymised_securities_firm(kk):
    led = kk.run.ledger
    assert (led["institution_code"], led["institution_label"], led["regime"]) == \
        ("KR_SEC_KK", "KK증권사", "NCR")
    assert X.institution_codes() == ("KR_SEC_KK",)
    assert led["data_origin"] == "외부공시"


def test_bundled_ledger_ties_to_every_balance_sheet_section(kk):
    assert float(kk.tie["차이"].abs().max()) == 0.0
    assert kk.tie.iloc[-1]["대분류"] == "자산총계"
    assert kk.tie.iloc[-1]["원장 합"] == pytest.approx(3_243_519_823_849)


def test_bundled_case_matches_disclosure_except_three_explained_items(kk):
    """공시와 다른 것은 판매 집합투자증권 대용치, 해외 예치금 위험값 가정, 기타 차감 소액
    세 곳(과 그 합계)뿐이고, 원인이 원장에 적혀 있다."""
    r = kk.recon.set_index("항목")
    exact = ["유형자산", "선급금, 선급법인세, 이연법인세자산 및 선급비용",
             "잔존만기 3개월 초과 대출채권", "특수관계인 채권등", "임차보증금 및 전세권 금액",
             "유동자산 대손충당금", "금융리스부채", "가산항목계", "주식위험액", "금리위험액",
             "외환위험액", "환매조건부채권 매도 및 매수", "대고객 신용공여",
             "대여금, 미수금, 미수수익, 기타의 금전채권 등", "기타", "운영위험액",
             "필요유지자기자본"]
    for k in exact:
        assert r.loc[k, "판정"] == "일치", (k, r.loc[k, "차이"])
    gaps = r[r["판정"] == "차이"]
    assert set(gaps.index) == {"기타 차감항목", "차감항목계", "영업용순자본",
                               "집합투자증권등위험액", "시장위험액", "예금, 예치금, 콜론",
                               "신용위험액", "총위험액", "잉여자본", "순자본비율"}
    assert (gaps["원인"].str.len() > 0).all()
    assert r.loc["기타 차감항목", "차이"] == pytest.approx(-3_422_090, abs=0.5)
    assert r.loc["집합투자증권등위험액", "차이"] == pytest.approx(56_812_034, abs=1)
    assert r.loc["예금, 예치금, 콜론", "차이"] == pytest.approx(8_851_043, abs=1)
    assert r.loc["순자본비율", "공시"] == 473.53
    assert r.loc["순자본비율", "차이"] == pytest.approx(-0.16, abs=0.01)


def test_bundled_case_reverse_solved_rows_are_registered(kk):
    reg = kk.register
    rev = {r["id"] for r in kk.run.ledger["rows"] if r["basis"] == "역산"}
    assert set(reg["id"]) == rev
    assert {"S90", "O06", "F03", "F04", "F06", "L01"} <= rev
    # 기준값을 넣으면 순자본비율이 어디로 움직이는지 행마다 남는다 (금리 고정 행은 기준값 없음)
    sens = reg.set_index("id")["기준값 적용 시 순자본비율 차이(%p)"]
    assert sens.drop("F06").notna().all()
    assert 0 < X.calibration_share(kk.run, reg) < 0.25


def test_bundled_case_self_validation_has_no_fail(kk):
    s = kk.report.controls_summary()
    assert s.get("FAIL", 0) == 0
    c = {x.name: x for x in kk.report.checks}
    assert c["ncrx_bs_tie"].status == "PASS"
    assert c["ncrx_rv_grid"].status == "PASS"
    assert c["ncrx_unassigned"].status == "WARN"            # 기타 무형자산 28.5억원
    assert c["ncrx_ncr_vs_disclosure"].status == "WARN"
    line2, line3 = X.validation_lines(kk)
    assert line2.startswith("자체검증 (2선)") and "FAIL 0" in line2
    assert line3.startswith("상시 독립검증 (3선)")


def test_bundled_case_request_targets_the_risk_amounts_and_is_dispatched(kk):
    """위험액 세 값을 3선이 다시 계산하도록 요청에 싣고, 발신 기록이 저장소에 있어야 한다.
    원장이나 엔진이 바뀌어 요청이 달라지면 다시 발신하라고 멈춘다."""
    from risk_lib.validation import independent as iv
    req = kk.request
    keys = [t["key"] for t in req.recalc_targets]
    assert keys == [k for k, _, _ in iv.NCRX_RECALC_SCOPE]
    assert {"ncr_market_risk", "ncr_credit_risk", "ncr_operational_risk"} <= set(keys)
    assert req.run_id == "RUN-20260930-NCRX-KR_SEC_KK"
    d = Path(X.__file__).resolve().parents[1] / iv.DEFAULT_DIR
    assert iv.dispatched(req, d), req.request_id
    if kk.gate.status == "응답대기":
        with pytest.raises(iv.IndependentValidationPending):
            kk.gate.require()


def test_bundled_case_records_that_no_derivatives_are_held(kk):
    dv = kk.run.ledger["derivatives"]
    assert dv["exchange_traded_notional"] == dv["otc_notional"] == 0
    assert dv["underlyings"] == [] and dv["basis"] == "공시"


def test_disclosure_recalculation_and_exposure_run_share_the_regulatory_base(kk):
    """공시 서식 재계산(ncr_disclosure)과 익스포져 산출은 운영위험액·필요유지자기자본이 같다."""
    from risk_lib import ncr_disclosure as D
    (d,) = D.case_runs()
    assert d.result.risk.operational_risk == pytest.approx(kk.run.result.risk.operational_risk)
    assert d.result.required_capital == kk.run.result.required_capital


def test_repository_ledger_carries_no_real_names():
    """실명과 원문 위치는 저장소 밖에 둔다. 피출자 법인은 익명 코드(INV-nn)로만 적는다."""
    import re
    text = (X.CASE_DIR / "KR_SEC_KK_2026-09-30.json").read_text(encoding="utf-8")
    led = json.loads(text)
    inv = [r for r in led["rows"] if r["id"].startswith("INV-")]
    assert len(inv) == 18
    legal_name = re.compile(r"주식회사|\(주\)|Inc\.|LLC|조합 ?제\d+호|투자신탁제|PFV 주식회사")
    leaked = [r["id"] for r in led["rows"]
              if legal_name.search(r["label"]) or legal_name.search(str(r.get("counterparty")))]
    assert leaked == [], leaked
    assert "\u2014" not in text and "\u2013" not in text      # 긴 대시 금지
