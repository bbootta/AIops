"""순자본비율 전용 원장 (risk_lib.ncr_ledgers)과 산출 프로그램·산정 일정 (risk_lib.ncr_schedule).

원장 일곱 장은 한 NCRResult 에서 나오고 합계가 결과와 같아야 한다. 일정의 상태는
증빙 원장과 선행 단계로 판정하며, 은행(BIS 체계)은 전 단계가 해당없음이다.
"""

from __future__ import annotations

import copy
import datetime as dt
import importlib
import math

import pandas as pd
import pytest

from risk_lib import ncr_exposure as X
from risk_lib import ncr_ledgers as L
from risk_lib import ncr_schedule as S
from risk_lib.datamodel import catalog as cat
from risk_lib.datamodel.spec import validate
from risk_lib.ncr import compute_ncr_from_result

SPEC = {s.name: s for s in L.SPECS + S.SPECS}


@pytest.fixture(scope="module")
def kk():
    (case,) = X.case_runs()
    return case


@pytest.fixture(scope="module")
def kk_frames(kk):
    led = kk.run.ledger
    return L.ledger_frames(kk.run.result, led["asof"], input_basis="익스포져 원장",
                           exposure_run=kk.run)


def test_specs_are_in_the_catalogue_under_prd_ncr():
    names = {s.name for s in cat.ALL_TABLES}
    assert len(L.SPECS) == 7 and len(S.SPECS) == 2
    for s in L.SPECS + S.SPECS:
        assert s.name in names, s.name
        assert s.product == "PRD-NCR", s.name


# ----- 산출 원장 (KK증권사 2026-09-30, 익스포져 원장) ----------------------------

def test_kk_frames_validate_against_their_specs(kk_frames):
    assert set(kk_frames) == {s.name for s in L.SPECS}
    for name, df in kk_frames.items():
        assert validate(df, SPEC[name]) == [], name
        assert len(df), name


def test_kk_frames_tie_to_the_result(kk, kk_frames):
    n, f = kk.run.result, kk_frames
    assert f["ncr_market_risk"]["amount"].sum() == pytest.approx(n.risk.market_risk, abs=L.TOL)
    assert f["ncr_credit_risk"]["signed_amount"].sum() == pytest.approx(
        n.risk.credit_risk, abs=L.TOL)
    op = f["ncr_op_risk"].set_index("item")["amount"]
    assert op["운영위험액"] == pytest.approx(n.risk.operational_risk, abs=L.TOL)
    assert f["ncr_capital_item"]["signed_amount"].sum() == pytest.approx(
        n.noc.net_operating_capital, abs=L.TOL)
    assert f["ncr_required_capital"]["requirement"].sum() == pytest.approx(
        n.required_capital, abs=L.TOL)
    r = f["ncr_ratio"].iloc[0]
    assert r["ncr"] == pytest.approx(n.ncr, rel=1e-12)
    assert r["surplus"] == pytest.approx(r["net_operating_capital"] - r["total_risk"], abs=L.TOL)
    assert len(f["ncr_exposure"]) == len(kk.run.rows)


def test_kk_exposure_rows_tie_to_the_form_items(kk, kk_frames):
    """서식 항목별 금액이 익스포져 원장 행의 위험액 합과 같다 (외환은 순포지션이라 뺀다)."""
    ex = kk_frames["ncr_exposure"]
    for _, x in kk_frames["ncr_credit_risk"].iterrows():
        got = ex.loc[(ex["treatment"] == "신용") & (ex["item"] == x["item"]), "risk"].sum()
        assert got == pytest.approx(x["amount"], abs=L.TOL), x["item"]
    for _, x in kk_frames["ncr_market_risk"].iterrows():
        if x["item"] == "외환위험액":
            assert x["exposure_rows"] == len(kk.run.fx_positions)
            continue
        # 시장 행은 처리 구분이 곧 서식 항목이다 (item 은 비어 있다)
        got = ex.loc[ex["treatment"] == x["item"], "risk"].sum()
        assert got == pytest.approx(x["amount"], abs=L.TOL), x["item"]


def test_signed_amounts_carry_no_negative_zero(kk_frames):
    for name in ("ncr_credit_risk", "ncr_capital_item"):
        s = kk_frames[name]["signed_amount"]
        assert not any(v == 0 and math.copysign(1.0, v) < 0 for v in s), name


def test_ledgers_refuse_a_result_other_than_the_exposure_run(kk):
    other = copy.deepcopy(kk.run.result)
    with pytest.raises(ValueError, match="다른 NCRResult"):
        L.ledger_frames(other, kk.run.ledger["asof"], input_basis="x", exposure_run=kk.run)


def test_tie_refuses_a_gap_wider_than_half_a_won():
    L._tie("t", 100.0, 100.4)
    with pytest.raises(ValueError):
        L._tie("t", 100.0, 100.6)


def test_bank_synthetic_result_builds_the_summary_ledgers_only(result):
    """은행 실행의 NCR 은 은행 북을 축소한 합성 예시다. 위험액 세부와 익스포져
    원장이 없으므로 그 원장은 0행이고 운영위험액은 합계 한 행이다."""
    n = compute_ncr_from_result(result)
    f = L.ledger_frames(n, "2026-06-11", input_basis="합성 예시 (은행 북 축소)")
    for name, df in f.items():
        assert validate(df, SPEC[name]) == [], name
    assert len(f["ncr_exposure"]) == len(f["ncr_market_risk"]) == len(f["ncr_credit_risk"]) == 0
    assert list(f["ncr_op_risk"]["item"]) == ["운영위험액"]
    assert f["ncr_ratio"].iloc[0]["input_basis"] == "합성 예시 (은행 북 축소)"
    assert f["ncr_capital_item"]["signed_amount"].sum() == pytest.approx(
        n.noc.net_operating_capital, abs=L.TOL)


# ----- 산출 프로그램 ---------------------------------------------------------------

def test_every_program_points_at_a_real_function():
    p = S.program_frame()
    assert validate(p, SPEC["ncr_program"]) == []
    assert p["program_id"].is_unique and p["sequence"].is_unique
    for _, r in p.iterrows():
        mod = importlib.import_module(r["module"])
        assert callable(getattr(mod, r["function"], None)), (r["module"], r["function"])


def test_schedule_programs_and_evidence_tables_exist():
    p = set(S.program_frame()["program_id"])
    names = {s.name for s in cat.ALL_TABLES}
    df = S.build_schedule({}, asof="2026-09-30", applies=True)
    assert set(df["program_id"]) <= p
    assert set(df["evidence_table"]) <= names
    assert {fk.ref_table for fk in SPEC["ncr_calc_schedule"].foreign_keys} == {"ncr_program"}


# ----- 산정·보고 일정 ---------------------------------------------------------------

def _tables(*, ncr=4.73, gate="응답대기", exposure=True):
    t = {"ncr_ratio": pd.DataFrame({"ncr": [ncr]}),
         "val_check": pd.DataFrame({"status": ["PASS"]}),
         "val_independent_request": pd.DataFrame({"status": [gate]}),
         "ncr_capital_item": pd.DataFrame({"item": ["자산총액"]})}
    if exposure:
        t["ncr_exposure"] = pd.DataFrame({"row_id": ["R1"]})
    return t


def _status(df):
    return dict(zip(df["schedule_id"], df["status"]))


def test_bis_and_foreign_institutions_are_not_applicable():
    for itype, country, word in (("은행", "KR", "BIS"), ("증권", "US", "국내"),
                                 (None, "KR", "업권")):
        df = S.schedule_for(_tables(), asof="2026-09-30", institution_type=itype,
                            country=country)
        assert validate(df, SPEC["ncr_calc_schedule"]) == []
        assert set(df["status"]) == {"해당없음"}, itype
        assert df["note"].str.contains(word).all(), (itype, country)
        assert df["due_date"].isna().all()
    assert S.ncr_applies("증권", "KR") and not S.ncr_applies("은행", "KR")


def test_quarter_end_with_the_gate_pending_stops_at_the_gate():
    """3선 응답대기면 게이트 뒤 보고 자료 단계는 막힌다 (fail-closed)."""
    df = S.schedule_for(_tables(), asof="2026-09-30", institution_type="증권", country="KR")
    assert _status(df) == {"NCR-S01": "완료", "NCR-S02": "완료", "NCR-S03": "미완료",
                           "NCR-S04": "미완료", "NCR-S05": "미완료", "NCR-S06": "미완료",
                           "NCR-S07": "해당없음"}
    by = df.set_index("schedule_id")
    assert by.loc["NCR-S04", "blocked_by"] == "NCR-S03"
    assert by.loc["NCR-S06", "blocked_by"] == "NCR-S04"
    assert by.loc["NCR-S04", "due_date"] == "2026-11-02"        # 10-31 이 토요일
    assert by.loc["NCR-S05", "due_date"] == "2026-11-16"        # 분기 말일 + 45일 (11-14 토요일)
    assert "2026-10-31(토)" in by.loc["NCR-S04", "note"]
    assert by.loc["NCR-S01", "due_date"] == "2026-09-30"


def test_due_dates_roll_past_saturdays_and_holidays():
    """민법 제161조: 말일이 토요일·공휴일이면 토요일·공휴일이 아닌 다음 날로 넘긴다."""
    for raw, want in (("2026-11-14", "2026-11-16"),     # 토 → 월
                      ("2026-02-28", "2026-03-03"),     # 토 → 삼일절(일) → 대체공휴일(월) → 화
                      ("2026-02-14", "2026-02-19"),     # 토 → 일 → 설 연휴 16~18일 → 목
                      ("2027-08-14", "2027-08-17"),     # 토 → 광복절(일) → 대체공휴일(월) → 화
                      ("2027-01-31", "2027-02-01"),     # 일 → 월
                      ("2026-11-30", "2026-11-30")):    # 평일은 그대로
        got, why = S._roll(dt.date.fromisoformat(raw))
        assert got.isoformat() == want, raw
        assert (raw in why) == (raw != want), raw
    got, why = S._roll(dt.date(2028, 1, 1))              # 표가 없는 해는 토·일만 본다
    assert got == dt.date(2028, 1, 3) and "2028년 공휴일 표가 없어" in why
    for year, days in S._KR_HOLIDAYS.items():
        assert {dt.date.fromisoformat(x).year for x in days} == {year}
    df = S.schedule_for(_tables(ncr=0.8), asof="2026-09-30", institution_type="증권",
                        country="KR")
    by = df.set_index("schedule_id")
    assert by.loc["NCR-S07", "due_date"] == by.loc["NCR-S01", "due_date"] == "2026-09-30"


def test_reporting_bases_are_checked_against_current_law():
    """보고 단계의 근거는 현행 조문으로 대조했다. 일별 산정만 해설서 근거다."""
    df = S.build_schedule({}, asof="2026-09-30", applies=True).set_index("schedule_id")
    assert df["basis_status"].to_dict() == {
        "NCR-S01": "해설서", "NCR-S02": "내부 기준", "NCR-S03": "내부 기준",
        "NCR-S04": "현행 조문", "NCR-S05": "현행 조문", "NCR-S06": "현행 조문",
        "NCR-S07": "현행 조문"}
    assert df.loc["NCR-S04", "citation"].startswith("자본시장법 제33조④")
    assert df.loc["NCR-S07", "citation"] == "금융투자업규정 제3-26조④1"


def test_a_conditional_gate_still_holds_the_reporting_steps():
    """조건부 통과에는 결재 책임자의 조건부 승인 기록이 필요하고 원장에는 그 기록이 없다."""
    for gate in ("조건부", "부적합"):
        df = S.schedule_for(_tables(gate=gate), asof="2026-09-30", institution_type="증권",
                            country="KR")
        s = _status(df)
        assert s["NCR-S03"] == s["NCR-S04"] == s["NCR-S05"] == s["NCR-S06"] == "미완료", gate


def test_an_approved_gate_releases_the_reporting_steps():
    df = S.schedule_for(_tables(gate="적합"), asof="2026-09-30", institution_type="증권",
                        country="KR")
    assert set(_status(df).values()) - {"해당없음"} == {"완료"}
    df = S.schedule_for(_tables(gate="적합", exposure=False), asof="2026-09-30",
                        institution_type="증권", country="KR")
    assert _status(df)["NCR-S06"] == "미완료"                    # 검토 요청 자료가 없다


def test_month_end_and_mid_month_dates():
    df = S.schedule_for(_tables(gate="적합"), asof="2026-10-31", institution_type="증권",
                        country="KR")
    s = _status(df)
    assert s["NCR-S04"] == "완료" and s["NCR-S05"] == s["NCR-S06"] == "해당없음"
    assert df.set_index("schedule_id").loc["NCR-S04", "due_date"] == "2026-11-30"
    df = S.schedule_for(_tables(gate="적합"), asof="2026-09-29", institution_type="증권",
                        country="KR")
    s = _status(df)
    assert s["NCR-S01"] == "완료"
    assert s["NCR-S04"] == s["NCR-S05"] == s["NCR-S06"] == "해당없음"
    assert df.set_index("schedule_id").loc["NCR-S04", "note"] == "기준일이 월말이 아니다"


def test_below_hundred_percent_report_does_not_wait_for_the_gate():
    df = S.schedule_for(_tables(ncr=0.8), asof="2026-09-29", institution_type="증권",
                        country="KR")
    by = df.set_index("schedule_id")
    assert by.loc["NCR-S03", "status"] == "미완료"
    assert by.loc["NCR-S07", "status"] == "완료"
    assert by.loc["NCR-S07", "due_date"] == "2026-09-29"


# ----- 조립 (화면 payload) -----------------------------------------------------------

def test_kk_studio_carries_every_ncr_ledger_and_the_gate_bound_schedule(kk):
    from risk_lib.ui_studio.studio import build_studio_ncr
    st = build_studio_ncr(kk)
    for s in L.SPECS + S.SPECS:
        assert s.name in st.tables, s.name
    s = _status(st.tables["ncr_calc_schedule"])
    assert s["NCR-S01"] == s["NCR-S02"] == "완료"
    # 3선 17차 판정은 부적합이다 (IVR-6EDA357D894C). 게이트 뒤 단계는 완료가 되지 않는다.
    assert st.tables["val_independent_request"]["status"].iloc[0] == kk.gate.status == "부적합"
    assert s["NCR-S03"] == s["NCR-S04"] == s["NCR-S05"] == s["NCR-S06"] == "미완료"
