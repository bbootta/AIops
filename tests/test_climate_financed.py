"""금융배출량(risk_lib.climate_financed)과 기후 공시(risk_lib.climate_disclosure).

고정하는 것:
  1) 귀속계수 규칙. 비상장은 자기자본 + 부채, 상장은 EVIC 가 분모다. 음수 자기자본은
     0 으로 두고, 분모를 모르면 총자산으로 대신하며, 재무자료가 없으면 귀속계수를
     내지 않는다. 상한 1 은 통제 가정이라 상한 전 값을 함께 남긴다.
  2) 가상 차주 14개의 계산 예시(Scope 1+2 785,087.86 tCO2e, Scope 3 150,930.87,
     가중 품질 점수 2.0989 · 3.1705, 포함 비율 99.3724%)를 그대로 재현한다.
  3) 원장 14장은 카탈로그 사양과 같고 입력 원장만으로 결과가 다시 나온다. 자체검증
     11종과 독립 재계산 대상 4종에 연결되어 있다.
  4) 공시 적용대상 판정과 공시 사실값의 원천 추적.
  5) 화면(기존·새 UI)과 영문 빌드가 새 원장을 빠짐없이 싣는다.

차주 재무와 배출 자료는 합성 참조 자료이고 설정 수치 일부는 기관 승인 전 예시다.
골든은 바뀌면 알아채야 하는 값이며 기관의 추정치로 쓰지 않는다.
"""

from __future__ import annotations

import re

import pandas as pd
import pytest

from risk_lib import climate_disclosure as cd
from risk_lib import climate_financed as cf
from risk_lib.datamodel import catalog as cat
from risk_lib.governance import unified_run as ur
from risk_lib.references import CLIMATE_DISCLOSURE_PHASES
from risk_lib.ui_studio import export_en
from risk_lib.ui_studio.next import payload_ext
from risk_lib.validation import independent

HANGUL = re.compile(r"[가-힣]")
SPECS = cf.SPECS + cd.SPECS
FINANCED_CHECKS = {
    "financed_factor_reconciles": "PASS", "financed_price_basis_consistent": "PASS",
    "financed_recompute_matches": "PASS", "financed_attribution_bounds": "PASS",
    "financed_coverage_reconciles": "WARN", "financed_exceptions_recorded": "WARN",
    "financed_settings_pending_approval": "WARN", "financed_inputs_synthetic": "WARN",
    "disclosure_fact_traces_to_source": "WARN", "disclosure_applicability_schedule": "WARN",
    "disclosure_reference_evidence": "WARN",
}
FINANCED_TARGETS = ("financed_emissions_s12", "financed_emissions_s3", "financed_dq_s12",
                    "financed_coverage")
SCREENS = ("금융배출량", "기후 공시")
# 차주 단위 원장은 수백 행이라 화면에 미리보기만 싣는다. 나머지는 집계 원장이다.
OBLIGOR_LEVEL = ("clm_fe_borrower_input", "clm_fe_emission_input", "clm_fe_borrower_result")


def _t(result, name):
    return result.ledger_tables[name]


# ---------------------------------------------------------------- 귀속계수

def test_unlisted_attribution_uses_equity_plus_debt():
    """잔액 80억, 자기자본 + 부채 400억이면 귀속계수 0.2, 차주 배출 1만 톤 중 2천 톤이다."""
    af = cf.attribution(8e9, listed=False, equity=1.5e10, debt=2.5e10,
                        total_assets=6e10, evic=None)
    assert (af["basis"], af["denominator"], af["codes"]) == (cf.AF_EQ_DEBT, 4e10, [])
    assert af["raw"] == af["applied"] == pytest.approx(0.2)
    assert af["applied"] * 10_000 == pytest.approx(2_000)


def test_listed_attribution_uses_evic_and_falls_back_to_total_assets():
    af = cf.attribution(8e9, listed=True, equity=1e10, debt=1e10, total_assets=5e10,
                        evic=8e10)
    assert (af["basis"], af["applied"], af["codes"]) == (cf.AF_EVIC, pytest.approx(0.1), [])
    af = cf.attribution(8e9, listed=True, equity=1e10, debt=1e10, total_assets=5e10,
                        evic=None)
    assert (af["basis"], af["codes"]) == (cf.AF_ASSETS, [cf.EX_DENOM])
    assert af["applied"] == pytest.approx(8e9 / 5e10)


def test_negative_equity_is_floored_at_zero_and_recorded():
    af = cf.attribution(5e9, listed=False, equity=-3e9, debt=2.2e10, total_assets=2.3e10,
                        evic=None)
    assert (af["basis"], af["denominator"], af["codes"]) == (cf.AF_EQ_DEBT, 2.2e10,
                                                             [cf.EX_EQ_NEG])


def test_missing_denominator_uses_total_assets_then_gives_up():
    af = cf.attribution(4e10, listed=False, equity=None, debt=None, total_assets=2.6e11,
                        evic=None)
    assert (af["basis"], af["codes"]) == (cf.AF_ASSETS, [cf.EX_DENOM])
    # 자기자본 + 부채가 0 이하이면 분모로 쓰지 않는다
    af = cf.attribution(1e9, listed=False, equity=-5e9, debt=0.0, total_assets=None,
                        evic=None)
    assert af == {"denominator": None, "basis": cf.AF_NONE, "raw": None, "applied": None,
                  "codes": [cf.EX_NO_FIN]}


def test_cap_is_a_control_assumption_that_keeps_the_raw_value():
    af = cf.attribution(9e9, listed=False, equity=2e9, debt=5e9, total_assets=8e9, evic=None)
    assert af["raw"] == pytest.approx(9 / 7)
    assert (af["applied"], af["codes"]) == (1.0, [cf.EX_CAP])
    free = cf.attribution(9e9, listed=False, equity=2e9, debt=5e9, total_assets=8e9,
                          evic=None, cap=None)
    assert (free["applied"], free["codes"]) == (pytest.approx(9 / 7), [])


# ---------------------------------------------------------------- 계수와 환산

def test_sector_factors_reconcile_to_the_published_purchaser_factors():
    f = cf.factor_frame()
    assert len(f) == 20 and int(f["is_electricity"].sum()) == 1
    pub = f[f["ef_purchaser_published"].notna()]
    assert len(pub) == 19
    assert float(pub["recon_diff"].abs().max()) <= 6e-4
    parts = f["ef_s1"] + f["ef_s2"] + f["ef_s3"]
    assert (parts - f["ef_total"]).abs().max() < 1e-12
    assert (f["ef_s3"] >= 0).all()
    assert f["file_sha256"].iloc[0] == cf.factor_file_sha256()


def test_factor_year_mismatch_is_refused():
    raw = dict(cf.load_factor_file(), factor_price_year=2023)
    with pytest.raises(ValueError):
        cf.factor_frame(raw=raw)


def test_currency_and_price_conversion_modes():
    p = cf.DEFAULT_PARAMS
    krw = 1e9
    base = krw / (p.kr_ppi[2025] / p.kr_ppi[2024]) / p.krw_per_usd[2024]
    alt = krw / p.krw_per_usd[2025] / (p.us_ppi[2025] / p.us_ppi[2024])
    assert cf.to_usd(krw) == pytest.approx(base)
    assert cf.to_usd(krw, price="alt") == pytest.approx(alt)
    assert cf.to_usd(krw, price="unadjusted") == pytest.approx(krw / p.krw_per_usd[2025])
    with pytest.raises(ValueError):
        cf.to_usd(krw, price="nominal")


# ---------------------------------------------------------------- 계산 예시 14건

# (차주, 업종 코드, 상장, 잔액, 자기자본, 부채, 총자산, EVIC, 매출) 백만원
_BORROWERS = [
    ("B01", "35113", False, 120000, 1800000, 2300000, 4500000, None, 2600000),
    ("B02", "24111", True, 80000, 3900000, 3300000, 9000000, 7500000, 6200000),
    ("B03", "20111", False, 60000, 900000, 1100000, 2200000, None, 3100000),
    ("B04", "23311", False, 45000, 400000, 380000, 900000, None, 620000),
    ("B05", "26112", False, 30000, 200000, 110000, 350000, None, 280000),
    ("B06", "30399", False, 25000, 60000, 95000, 200000, None, 310000),
    ("B07", "49301", False, 12000, 15000, 28000, 50000, None, 95000),
    ("B08", "58222", False, 8000, 20000, 9000, 30000, None, 45000),
    ("B09", "56111", False, 5000, -3000, 22000, 23000, None, 38000),
    ("B10", "41112", False, 40000, None, None, 260000, None, 410000),
    ("B11", "22299", False, 6000, None, None, None, None, None),
    ("B12", "50112", True, 35000, 600000, 900000, 2100000, 1400000, 1900000),
    ("B13", "85501", False, 3000, 4000, 5000, 10000, None, 12000),
    ("B14", "25924", False, 9000, 2000, 5000, 8000, None, 15000),
]
# (업종 코드, 대응 부문, 대안 부문)
_MAP = [("35113", "221100", None), ("24111", "331110", None), ("20111", "325110", None),
        ("23311", "327310", None), ("26112", "334413", None), ("30399", "336390", "332710"),
        ("49301", "484000", "493000"), ("58222", "511200", "541512"),
        ("56111", "722110", None), ("41112", "233412", None), ("22299", "326190", None),
        ("50112", "483000", None), ("25924", "332710", None), ("85501", None, None)]
# (차주, Scope, tCO2e, 검증 여부)
_REPORTED = [("B01", "s1", 9800000, True), ("B01", "s2", 12000, True),
             ("B01", "s3", 1450000, False), ("B02", "s1", 12400000, True),
             ("B02", "s2", 650000, True), ("B02", "s3", 3100000, False),
             ("B03", "s1", 2150000, False), ("B03", "s2", 480000, False),
             ("B12", "s1", 1250000, False), ("B12", "s2", 4000, False)]
_ACTIVITY = [("B04", "s1", "클링커 생산량", 4500000), ("B04", "s2", "전력 사용량", 520000),
             ("B06", "s2", "전력 사용량", 18000), ("B06", "s1", "액화천연가스 사용량", 60000),
             ("B07", "s1", "경유 사용량", 9500), ("B07", "s2", "전력 사용량", 1200)]


def _mn(x):
    return None if x is None else x * 1e6


def _example(params=cf.DEFAULT_PARAMS):
    factors = cf.factor_frame(params)
    inds = tuple(cf.Industry(c, "예시 업종 " + c, "", 0.0, u, "예시", "M" if u else None,
                             alt_useeio_code=a) for c, u, a in _MAP)
    mapping = cf.sector_map_frame(params, inds)
    b = cf._conform([{"obligor_id": i, "n_exposures": 1, "portfolio_sector": "예시",
                      "industry_code": k, "listed": lst, "balance": _mn(bal),
                      "equity": _mn(eq), "debt": _mn(de), "total_assets": _mn(ta),
                      "evic": _mn(ev), "basis_amount": _mn(rev),
                      "basis_kind": cf.BASIS_REVENUE, "fin_year": str(params.fin_year),
                      "data_origin": "수기등록"}
                     for i, k, lst, bal, eq, de, ta, ev, rev in _BORROWERS],
                    cf.FE_BORROWER_INPUT)
    act = params.activity_by_item()
    e = [{"obligor_id": i, "scope": cf.SCOPE_LABEL[s], "item": cf.ITEM_REPORTED, "quantity": q,
          "unit": "tCO2e", "verified": v, "source": "예시", "data_origin": "수기등록"}
         for i, s, q, v in _REPORTED]
    e += [{"obligor_id": i, "scope": cf.SCOPE_LABEL[s], "item": it, "quantity": q,
           "unit": act[it].unit, "verified": None, "source": "예시", "data_origin": "수기등록"}
          for i, s, it, q in _ACTIVITY]
    return b, cf._conform(e, cf.FE_EMISSION_INPUT), factors, mapping


@pytest.fixture(scope="module")
def example():
    b, e, f, m = _example()
    res, exc = cf.calculate(b, e, f, m)
    total = float(b["balance"].sum())
    s = cf.summarize(res, exposure_total=total, exposure_in_scope=total)
    return b, e, f, m, res.set_index("obligor_id"), exc, s


def test_worked_example_reproduces_the_portfolio_figures(example):
    *_, s = example
    assert s["FE_S12"] == pytest.approx(785_087.86, abs=0.01)
    assert s["FE_S3"] == pytest.approx(150_930.87, abs=0.01)
    assert s["DQ_S12"] == pytest.approx(2.0989, abs=5e-5)
    assert s["DQ_S3"] == pytest.approx(3.1705, abs=5e-5)
    assert s["COV_TOTAL"] == pytest.approx(0.993724, abs=5e-7)
    assert s["INTENSITY_S12"] == pytest.approx(1_652.82, abs=0.005)
    assert s["EXP_EXCLUDED"] == pytest.approx(3e9)
    # 합계 항등식: 총익스포저 = 산출 포함 + 산출 제외 + 미산출 자산군
    assert s["EXP_TOTAL"] == pytest.approx(s["EXP_COVERED"] + s["EXP_EXCLUDED"]
                                           + s["EXP_UNMEASURED"])


def test_worked_example_picks_the_best_data_per_scope(example):
    _b, _e, _f, _m, res, _exc, _s = example
    opts = {o: tuple(res.loc[o, f"option_{s}"] for s in cf.SCOPES)
            for o in ("B01", "B03", "B04", "B07", "B05", "B11")}
    assert opts == {"B01": ("1a", "1a", "1b"), "B03": ("1b", "1b", "3a"),
                    "B04": ("2b", "2a", "3a"), "B07": ("2a", "2a", "3a"),
                    "B05": ("3a", "3a", "3a"), "B11": ("3c", "3c", "3c")}
    # 품질 점수는 Scope 1 과 2 중 낮은 쪽이다 (B04: 2b 3점, 2a 2점 → 3점)
    assert res.loc["B04", "dq_s12"] == 3.0
    # B01: 120,000 / (1,800,000 + 2,300,000) x (9,800,000 + 12,000)
    assert res.loc["B01", "financed_s12"] == pytest.approx(120 / 4100 * 9_812_000)


def test_worked_example_records_each_exception_with_its_handling(example):
    *_, exc, _s = example
    got = sorted(zip(exc["obligor_id"], exc["exception_code"], exc["included"]))
    # 조사 문서의 예시는 B11(재무자료 없음)을 예외로 세지 않고 3c 로만 처리했다.
    # 하임달은 잔액 기반 추정을 적용했다는 사실도 예외 원장에 남긴다.
    assert got == [("B09", cf.EX_EQ_NEG, True), ("B10", cf.EX_DENOM, True),
                   ("B11", cf.EX_NO_FIN, True), ("B13", cf.EX_NO_MAP, False),
                   ("B14", cf.EX_CAP, True)]
    cap = exc[exc["exception_code"] == cf.EX_CAP].iloc[0]
    assert (cap["value_before"], cap["value_after"]) == (pytest.approx(9 / 7), 1.0)


def test_scope3_is_reported_separately_from_scope1_and_2(example):
    _b, _e, _f, _m, res, _exc, s = example
    inc = res[res["included"]]
    assert s["FE_S12"] == pytest.approx(float((inc["financed_s1"] + inc["financed_s2"]).sum()))
    assert s["FE_S12"] == pytest.approx(float(inc["financed_s12"].sum()))
    assert s["FE_S3"] == pytest.approx(float(inc["financed_s3"].sum()))


def test_sensitivity_moves_only_the_estimated_part(example):
    b, e, f, m, *_ = example
    sens = cf._sensitivity_frame(b, e, f, m, cf.DEFAULT_PARAMS).set_index("scenario_id")
    assert list(sens.index) == [sc[0] for sc in cf.SCENARIOS]
    assert sens.loc["BASE", ["chg_s12", "chg_s3", "chg_estimated"]].tolist() == [0, 0, 0]
    assert sens.loc["EF_UP", "chg_estimated"] == pytest.approx(0.2)
    assert sens.loc["EF_DOWN", "chg_estimated"] == pytest.approx(-0.2)
    # 업종 계수를 20% 올리면 보고값과 활동자료로 낸 부분은 그대로이고 추정분만 20% 오른다
    est12 = cf._estimated(example[4][example[4]["included"]], ("s1", "s2"))
    assert sens.loc["EF_UP", "financed_s12"] - sens.loc["BASE", "financed_s12"] == \
        pytest.approx(0.2 * est12)


def test_trade_sectors_use_the_margin_in_the_balance_based_estimate():
    """유통업 부문은 산출액이 유통마진이라 잔액 기반 추정에 유통마진율을 곱한다."""
    p = cf.DEFAULT_PARAMS
    factors = cf.factor_frame(p)
    w1 = next(i for i in cf.INDUSTRIES if i.code == "W1")
    mapping = cf.sector_map_frame(p, (w1,))
    b = cf._conform([{"obligor_id": "T1", "n_exposures": 1, "portfolio_sector": "retail_trade",
                      "industry_code": "W1", "listed": False, "balance": 1e10,
                      "equity": None, "debt": None, "total_assets": None, "evic": None,
                      "basis_amount": None, "basis_kind": cf.BASIS_MARGIN,
                      "fin_year": "2025", "data_origin": "수기등록"}], cf.FE_BORROWER_INPUT)
    res, _ = cf.calculate(b, cf._conform([], cf.FE_EMISSION_INPUT), factors, mapping, p)
    ef = cf.scope_factors(factors)[w1.useeio_code]
    want = cf.to_usd(1e10, p) * p.asset_turnover * w1.margin_rate * ef["s1"] / 1e3
    assert res.iloc[0]["option_s1"] == "3c"
    assert res.iloc[0]["financed_s1"] == pytest.approx(want)


# ---------------------------------------------------------------- 원장

def test_ledgers_are_in_the_catalog_and_materialised(result):
    names = {sp.name for sp in cat.ALL_TABLES}
    assert (len(cf.SPECS), len(cd.SPECS)) == (10, 4)
    for sp in SPECS:
        assert sp.name in names, f"{sp.name} 이 카탈로그에 없다"
        df = _t(result, sp.name)
        assert len(df), f"{sp.name} 이 비었다"
        assert list(df.columns) == [c.name for c in sp.columns], sp.name


def test_results_recompute_from_the_input_ledgers_alone(result):
    t = result.ledger_tables
    params = cf.params_from_ledger(t["clm_fe_param"])
    assert params == cf.DEFAULT_PARAMS
    res, exc = cf.calculate(t["clm_fe_borrower_input"], t["clm_fe_emission_input"],
                            t["clm_fe_sector_factor"], t["clm_fe_sector_map"], params)
    key = ["obligor_id"]
    pd.testing.assert_frame_equal(
        res.sort_values(key).reset_index(drop=True),
        t["clm_fe_borrower_result"].sort_values(key).reset_index(drop=True))
    assert len(exc) == len(t["clm_fe_exception"])


def test_portfolio_is_read_not_changed(portfolio):
    before = portfolio.copy()
    cf.run_financed_emissions(portfolio, asof="2026-06-11")
    pd.testing.assert_frame_equal(portfolio, before)


def test_unmeasured_asset_classes_are_left_blank_not_zero(result):
    bd = _t(result, "clm_fe_breakdown")
    assets = bd[bd["dimension"] == cf.DIM_ASSET].set_index("category")
    assert assets.at[cf.ASSET_CLASS, "status"] == cf.STATUS_MEASURED
    other = assets.drop(index=cf.ASSET_CLASS)
    assert len(other) and set(other["status"]) == {cf.STATUS_UNMEASURED}
    assert other[["financed_s12", "financed_s3", "dq_s12"]].isna().all().all()
    s = _t(result, "clm_fe_summary").set_index("metric_id")["value"]
    assert s["EXP_UNMEASURED"] == pytest.approx(float(other["balance"].sum()))
    assert s["COV_TOTAL"] < s["COV_IN_SCOPE"] <= 1.0


def test_settings_say_which_values_await_institution_approval(result):
    p = _t(result, "clm_fe_param").set_index("param_id")
    assert set(p["setting_status"]) <= set(cf.SETTING_STATUS)
    assert p.index[p["setting_status"] == cf.SET_CONTROL].tolist() == ["AF-CAP"]
    assert (p["setting_status"] == cf.SET_EXAMPLE).sum() > 0
    assert p["basis"].notna().all() and p["evidence_status"].notna().all()


def test_inputs_are_flagged_synthetic(result):
    assert set(_t(result, "clm_fe_borrower_input")["data_origin"]) == {cf.ORIGIN_SYNTHETIC}
    assert set(_t(result, "clm_fe_emission_input")["data_origin"]) == {cf.ORIGIN_SYNTHETIC}


# ---------------------------------------------------------------- 기후 공시

def _det(size, *, domestic=True, listing=None):
    f = cd.applicability_frame(size=size, size_basis=cd.SIZE_INPUT, domestic=domestic,
                               listing=listing)
    return f["determination"].tolist()


def test_applicability_follows_the_phase_thresholds():
    first, second, third = (thr for _p, thr, _y, _c in CLIMATE_DISCLOSURE_PHASES)
    assert _det(first * 1.2, listing=cd.LISTING_KOSPI) == [cd.DET_IN, cd.DET_EARLIER,
                                                           cd.DET_EARLIER]
    assert _det(second, listing=cd.LISTING_KOSPI) == [cd.DET_BELOW, cd.DET_IN, cd.DET_EARLIER]
    # 3단계는 확대 여부를 검토 중이다
    assert _det(third, listing=cd.LISTING_KOSPI) == [cd.DET_BELOW, cd.DET_BELOW,
                                                     cd.DET_IN_REVIEW]
    assert _det(third * 0.5, listing=cd.LISTING_KOSPI) == [cd.DET_BELOW] * 3
    assert _det(first * 1.2, listing=cd.LISTING_OTHER)[0] == cd.DET_OUT
    assert _det(first * 1.2)[0] == cd.DET_HOLD
    assert _det(first * 1.2, domestic=False, listing=cd.LISTING_KOSPI) == [cd.DET_FOREIGN] * 3


def test_applicability_carries_the_scope3_relief_and_legal_status():
    f = cd.applicability_frame(size=1.2e13, size_basis=cd.SIZE_INPUT, domestic=True)
    r = f.iloc[0]
    assert (r["first_disclosure_year"], r["first_fiscal_year"]) == ("2028", "2027")
    assert (r["scope3_disclosure_year"], r["scope3_fiscal_year"]) == ("2031", "2030")
    assert set(f["legal_status"]) == {cd.LEGAL_PENDING, cd.LEGAL_REVIEW}
    assert f["is_cohort"].tolist() == [True, False, False]


def test_institution_code_decides_the_jurisdiction():
    assert cd.is_domestic(None) and cd.is_domestic("KR01") and cd.is_domestic("kr")
    assert not cd.is_domestic("EU01") and not cd.is_domestic("US02")


def test_reference_run_holds_the_determination_until_listing_is_set(result):
    ap = _t(result, "disc_climate_applicability")
    cohort = ap[ap["is_cohort"].astype(bool)]
    assert len(cohort) == 1
    assert cohort.iloc[0]["determination"] == cd.DET_HOLD
    assert set(ap["size_basis"]) == {cd.SIZE_PROXY}


def test_disclosure_facts_trace_to_the_summary_ledger(result):
    ft = _t(result, "disc_climate_fact")
    names = {sp.name for sp in cat.ALL_TABLES}
    assert set(ft["source_table"].dropna()) <= names
    s = _t(result, "clm_fe_summary").set_index("metric_id")["value"]
    from_summary = ft[ft["source_table"] == cd.SRC_SUMMARY]
    assert len(from_summary) == 5
    for r in from_summary.itertuples(index=False):
        assert r.value == pytest.approx(s[r.source_key]), r.fact_id
    assert ft.loc[ft["source_table"].isna(), "value"].isna().all()
    assert ft["status"].value_counts().to_dict() == {
        cd.FACT_PILOT: 6, cd.FACT_PARTIAL: 1, cd.FACT_UNMEASURED: 1,
        cd.FACT_NARRATIVE: 1, cd.FACT_DECISION: 1}


# ---------------------------------------------------------------- 검증 연결

def test_self_validation_carries_the_eleven_checks(result):
    got = {c.name: c for c in result.validation.checks
           if c.name.startswith(("financed_", "disclosure_"))}
    assert {n: c.status for n, c in got.items()} == FINANCED_CHECKS
    assert not any(c.blocks_approval for c in got.values())


def test_missing_ledger_fails_closed(result):
    from risk_lib.validation.consistency import ValidationReport, _check_financed_emissions
    tables = {k: v for k, v in result.ledger_tables.items() if k != "clm_fe_sector_factor"}
    rep = ValidationReport()
    _check_financed_emissions(tables, result.financed_emissions, None, None, rep)
    assert [(c.name, c.status) for c in rep.checks] == [("financed_ledgers_present", "FAIL")]
    assert rep.checks[0].blocks_approval


def test_headline_figures_are_recalculation_targets(result):
    scope = {row[0] for row in independent.RECALC_SCOPE}
    assert set(FINANCED_TARGETS) <= scope
    head = independent._financed_headline(result.ledger_tables)
    assert head == pytest.approx(result.financed_emissions.headline)
    assert all(head[k] is not None for k in FINANCED_TARGETS)


def test_headline_is_none_without_the_ledgers():
    """원장이 없으면 값을 지어내지 않는다."""
    assert independent._financed_headline({}) == dict.fromkeys(FINANCED_TARGETS)


def test_assumptions_disclose_the_synthetic_inputs_and_open_settings():
    joined = " ".join(independent.KNOWN_ASSUMPTIONS)
    for phrase in ("합성 참조 자료", "미국 산업연관 모형(USEEIO v2.6.0)", "통제 가정",
                   "자본시장법 개정이 전제"):
        assert phrase in joined, phrase


def test_new_ledgers_belong_to_a_unified_run_domain():
    """통합 실행 원장이 새 원장을 미매핑으로 잡지 않는다."""
    assert {ur.domain_of(sp.name) for sp in SPECS} == {"STR"}


# ---------------------------------------------------------------- 화면과 영문

@pytest.fixture(scope="module")
def studio(result, portfolio):
    from risk_lib.ui_studio.studio import build_studio
    return build_studio(result, portfolio)


def test_old_ui_carries_the_two_screens_and_full_aggregate_ledgers(studio):
    from risk_lib.ui_studio.app import decode_payload, render
    html = render(studio)
    for label in SCREENS:
        assert f"'{label}'" in html, label
    data = decode_payload(html)["runs"][studio.asof]["data"]
    for sp in SPECS:
        f = data[sp.name]
        assert f["total"] == len(studio.tables[sp.name]), sp.name
        if sp.name not in OBLIGOR_LEVEL:
            assert f["shown"] == f["total"], sp.name


def test_next_ui_registers_the_screen_with_every_ledger_and_target():
    entry = next(e for e in payload_ext.SCREEN_REGISTRY if e["id"] == "financed-emissions")
    assert set(entry["tables"]) == {sp.name for sp in SPECS}
    assert set(entry["recalc"]) == set(FINANCED_TARGETS)
    assert set(entry["legacy"]) == set(SCREENS)


def test_english_build_translates_every_new_ledger_string(result):
    """영문 화면(대외 데모의 기본 언어)에 새 원장의 한글이 남지 않는다."""
    tr = export_en.Translator()
    left = []
    for sp in SPECS:
        for s in [sp.korean] + [c.korean for c in sp.columns]:
            if HANGUL.search(tr.text(s)):
                left.append((sp.name, s))
        df = _t(result, sp.name)
        for col in df.columns:
            for v in pd.unique(df[col].dropna()):
                if isinstance(v, str) and HANGUL.search(tr.text(v)):
                    left.append((sp.name, col, v))
    assert not left, left[:10]


def test_factor_file_fingerprint_is_dropped_from_the_public_build(result):
    f = _t(result, "clm_fe_sector_factor")
    frame = {"columns": list(f.columns), "labels": list(f.columns),
             "rows": f.astype(object).values.tolist()}
    out = export_en.scrub_hashes(frame)
    assert "file_sha256" in frame["columns"] and "file_sha256" not in out["columns"]
