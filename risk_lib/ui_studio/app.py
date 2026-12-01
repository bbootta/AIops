"""에이전틱 UI 스튜디오 렌더러. 자체 완결 단일 HTML.

외부 CDN·폰트·스크립트를 쓰지 않는다(폐쇄망 전제). 데이터는 Studio 스냅샷을
JSON으로 인라인하고, 화면은 그 JSON만 읽는다. 화면과 원장이 갈라질 여지를
없애기 위해서다. 미리보기 행 수는 상한을 두되 **모집단 건수는 그대로 표시**한다.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import html
import json
import math
import re
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from risk_lib.datamodel import catalog as cat
from risk_lib import commercial as _com
from risk_lib import data_gen_intl as _intl
from risk_lib.ui_studio import i18n as _i18n
from risk_lib.ui_studio.req_trace import build_trace as _req_rows
from risk_lib.ui_studio.req_trace import coverage as _req_coverage
from risk_lib.ui_studio.req_trace_clr import build_trace as _clr_rows
from risk_lib.ui_studio.req_trace_clr import coverage as _clr_coverage
from risk_lib.ui_studio.req_trace_air import build_trace as _air_rows
from risk_lib.ui_studio.req_trace_air import coverage as _air_coverage
from risk_lib import climate_geo as _geo
from risk_lib import ncr_disclosure as _ncrd
from risk_lib.ui_studio.studio import DEMO_PROMPTS, DEMO_QUERIES, Studio

PREVIEW_ROWS = 12

# 배포 상한. 이 파일이 이 크기를 넘으면 아티팩트로 올라가지 않는다. 실행
# 하나가 대략 10MB 이므로 (기관 × 기준일) 두 벌부터 이미 상한을 넘는다.
# 넘겼을 때 화면을 자동으로 줄이지 않고 경고만 남긴다. 무엇을 줄일지는
# 사람이 정할 일이고, 조용히 줄인 원장은 화면에 흔적이 남지 않는다.
DEPLOY_SIZE_LIMIT = 16 * 1024 * 1024

# 화면 안에서 조회·필터를 실제로 돌리기 위한 행 예산. 시연 대상 테이블은
# 넉넉히, 나머지는 미리보기 수준으로만 싣는다.
INTERACTIVE_ROWS = 200
INTERACTIVE_ROWS_DEMO = 3000
DEMO_TABLES = (
    "rdm_asset_quality", "rdm_exposure", "rdm_exposure_balance",
    "rwa_sa_bucket", "rwa_irb_pool", "ecl_result", "crm_ews_signal",
    "alm_lcr_item", "alm_nsfr_item", "mkt_ipv", "opr_loss_event",
    "reg_form_line", "st_capital_path", "st_calc_trace",
    "pru_balance_sheet", "pru_income_statement", "pru_liquidity_ratio",
    "pru_ownership_limit", "pru_camel", "pru_prompt_action",
    # 백테스트 예외 달력은 250 영업일 전체가 있어야 그림이 된다. 200행에서
    # 자르면 달력의 마지막 두 달이 비는데, 그 공백을 예외가 없는 구간으로 오독할 수 있다.
    "mkt_backtest_exception",
    # 코드 마스터는 정렬 기준 원장이다. 잘리면 그 코드셋의 정렬 순서가 어긋나,
    # 어떤 화면은 맞고 어떤 화면은 틀리는 최악의 상태가 된다.
    "rdm_code_master",
)

# ALM 화면이 **집계해서 그리는** 원장. 사다리·워터폴·소진경로는 버킷/일자
# 전체가 있어야 성립한다. 표본으로 그리면 빠진 구간이 "잔액 없음"으로 읽히고,
# 시나리오 축이 잘리면 최악 시나리오가 아예 화면에서 사라진다.
# (tests/test_ui_alm.py 가 이 목록이 전량 실렸는지 고정한다)
ALM_FULL_TABLES = (
    "alm_time_bucket", "alm_product_terms", "alm_behaviour_param",
    "alm_prepay_scurve_param", "alm_behaviour_scenario_mult", "alm_nmd_param",
    "alm_cashflow_bucket", "alm_rate_shock_param", "alm_scenario_def",
    "alm_post_shock_floor", "alm_irrbb_result", "alm_irrbb_bucket_pv",
    "alm_nii_result", "alm_lcr_factor", "alm_lcr_flow", "alm_nsfr_factor",
    "alm_nsfr_item", "alm_maturity_ladder", "alm_liquidity_stress_param",
    "alm_survival_path", "alm_result",
)

# 신규 화면(국내 금리리스크·내부등급법 추정·행동모형·거액익스포져·실측검증)이
# **집계해서 그리는** 원장. 200행 상한에 걸리면 등급·범주 축이 잘려 없는 등급이
# 생기고, 잘렸다는 사실은 집계 결과에 남지 않는다. 여기 적힌 것만 전량 싣는다.
NEW_SCREEN_FULL_TABLES = (
    # AI리스크 · 실행승인·게이트 (승인 결정 × 직무분리 분포)
    "gov_approval",
    # 별표 9-1 국내 금리리스크
    "alm_repricing_gap", "kr_nmd_category", "kr_retail_criteria",
    "kr_retail_behavioural_scope", "kr_irrbb_governance", "kr_auto_option_param",
    "disc_irrbb_table6", "disc_irrbb_table7_qualitative",
    "disc_irrbb_table7_quantitative",
    # 고객행동모형 추정
    "alm_behaviour_model", "alm_behaviour_backtest", "alm_prepay_observation",
    "alm_early_redemption_observation", "alm_nmd_balance_history",
    "alm_nmd_core_method_compare",
    # 내부등급법 추정
    "crm_pd_estimate", "crm_pd_yearly_dr", "crm_lgd_estimate",
    "crm_ccf_estimate", "crm_defaulted_lgd", "crm_moc_component",
    "crm_input_floor", "crm_estimation_run", "crm_estimation_param",
    "crm_model_governance", "crm_backtest_result", "crm_backtest_criteria",
    "crm_lgd_backtest", "crm_ccf_backtest", "crm_representativeness",
    "crm_dev_sample", "crm_lgd_discount_rate", "crm_irb_scope",
    "crm_default_observation", "crm_sample_representativeness",
    # 회수 할인율(CAPM)·부도자산 LGD(BEEL 곡선·PLGD). 관측 산점과 경과월 곡선은
    # 축 전체가 있어야 그림이 된다. 뒤쪽 관측월이 잘리면 그 공백이 관측이 없는
    # 구간으로 읽힌다.
    "crm_capm_observation", "crm_capm_estimate",
    "crm_beel_curve", "crm_plgd", "crm_plgd_sensitivity",
    # 거액익스포져 (position·measure·group 은 만 행대라 _lex_dict 가 집계한다)
    "lex_setting", "lex_aggregate", "lex_exemption", "lex_lookthrough",
    "lex_substitution",
    # 한도 정의
    "lim_limit_definition",
    # AI 사고 스트레스 (분기별 열지도와 결합 경로가 시나리오 x 심도 x 분기 전량을 쓴다)
    "st_ai_path",
    # 금융배출량 예외 (예외 종류별 건수를 센다. 행 수가 포트폴리오에 따라 달라진다)
    "clm_fe_exception",
)

_ENGINE_JS = (Path(__file__).with_name("engine.js")).read_text(encoding="utf-8")


# ---------------------------------------------------------------- 직렬화

def _cell(v):
    if v is None:
        return None
    # numpy 스칼라(np.bool_ · np.int64 · np.float64)는 파이썬 bool·int·float가
    # 아니다. 그대로 두면 아래 isinstance 검사를 빠져나가 str(v)가 되고,
    # 불리언 컬럼이 'False' **문자열**로 실린다. 자바스크립트에서 비어 있지 않은
    # 문자열은 참이므로 화면의 판정이 통째로 뒤집힌다(아웃라이어 판정 6건이
    # 전부 통과로 나오고 있었다). 파이썬 값으로 먼저 되돌린다.
    if isinstance(v, np.generic):
        v = v.item()
        if v is None:
            return None
    if isinstance(v, float):
        return None if math.isnan(v) else v
    if isinstance(v, (int, bool, str)):
        return v
    if v is pd.NA or (hasattr(pd, "isna") and not isinstance(v, (list, tuple))
                      and pd.isna(v)):
        return None
    return str(v)


# 컬럼 표시명은 **카탈로그(ColumnSpec.korean)가 정본**이다. 화면에서 따로
# 지으면 두 벌이 갈라진다. 같은 물리명이 테이블마다 다른 업무 명칭을 갖는
# 컬럼이 50종 있으므로(예: ead → EAD/익스포저, status → 게이트 상태/매핑 상태)
# 전역 사전이 아니라 테이블별로 푼다.
_SPEC_BY_NAME = {sp.name: sp for sp in cat.ALL_TABLES}

# 기관 축 원장 5장은 `catalog.ALL_TABLES` 밖이다(미등재 사유는 카탈로그 소스에
# 적혀 있다). 표시명 조회에만 더한다. 카탈로그 수량·실체화 판정에는 넣지
# 않는다. 여기 없으면 기관 설정 화면의 열 머리가 전부 물리명으로 떨어진다.
_INST_SPECS = (_intl.INST_MASTER_INTL, _intl.INST_PROFILE,
               _intl.INST_PORTFOLIO_MIX, _intl.INST_COUNTRY_MIX,
               _intl.INTL_LABEL_LEXICON)
_INST_TABLES = tuple(sp.name for sp in _INST_SPECS)
for _sp in _INST_SPECS:
    _SPEC_BY_NAME.setdefault(_sp.name, _sp)


def _labels(table: str | None, columns: list[str]) -> list[str | None]:
    sp = _SPEC_BY_NAME.get(table or "")
    m = {c.name: (c.korean or None) for c in sp.columns} if sp else {}
    return [m.get(c) for c in columns]


def _frame(df: pd.DataFrame, limit: int = PREVIEW_ROWS,
           table: str | None = None,
           labels: dict[str, str] | None = None) -> dict:
    head = df.head(limit)
    cols = [str(c) for c in df.columns]
    return {
        "table": table,
        "columns": cols,
        "labels": ([labels.get(c) for c in cols] if labels
                   else _labels(table, cols)),
        "rows": [[_cell(v) for v in row] for row in head.itertuples(index=False)],
        "total": int(len(df)),
        "shown": int(len(head)),
    }


def _adj_frame(s: Studio) -> pd.DataFrame:
    from risk_lib.adjustments import demo_ledger
    led = demo_ledger(s.result, asof=s.asof)
    return pd.DataFrame([{
        "adjustment_id": a.adjustment_id, "figure_id": a.figure_id,
        "label": a.label, "base_value": a.base_value,
        "adjusted_value": a.adjusted_value, "delta": a.delta,
        "reason": a.reason, "evidence_ref": a.evidence_ref,
        "requester": a.requester, "approver": a.approver,
        "expires_on": a.expires_on, "status": a.status,
    } for a in led.adjustments])


def _institution(s: Studio) -> dict:
    """기관 축 원장 조각. 화면의 기관 선택기·기관 설정 화면이 여기만 읽는다.

    선택 기관의 마스터·프로파일 행은 따로 뽑아 준다. 화면에서 원장을 다시
    걸러 찾게 하면 같은 조회가 화면마다 한 벌씩 생기고, 그중 하나가 다른
    기관의 행을 집으면 화면에 남는 흔적이 없다.
    """
    t = s.inst_tables
    code = s.institution_code
    out: dict = {"code": code, "master_row": {}, "profile_row": {},
                 "tables": {}}
    for name in _INST_TABLES:
        df = t.get(name)
        if isinstance(df, pd.DataFrame):
            out["tables"][name] = _frame(df, 200, table=name)
    for key, name in (("master_row", _intl.INST_MASTER_INTL.name),
                      ("profile_row", _intl.INST_PROFILE.name)):
        df = t.get(name)
        if isinstance(df, pd.DataFrame) and "institution_code" in df.columns:
            hit = df[df["institution_code"] == code]
            if len(hit):
                out[key] = {str(k): _cell(v)
                            for k, v in hit.iloc[0].items()}
    return out


def _reverse_dict(s: Studio) -> dict:
    r = s.result.reverse_stress
    return {
        "metric": r.metric, "target_ratio": r.target_ratio,
        "base_ratio": r.base_ratio, "critical_severity": r.critical_severity,
        "resilient": bool(r.resilient), "converged": bool(r.converged),
        "ratio_at_break": r.ratio_at_break,
        "rwa_at_break": r.rwa_total_at_break, "ecl_at_break": r.ecl_at_break,
        "implied_gdp_shock": r.implied_gdp_shock,
        "implied_lgd_addon": r.implied_lgd_addon,
    }


def _country_mix_rows(s: Studio) -> list[tuple[str, float]]:
    """이 기관의 국가별 익스포저 비중 (inst_country_mix). 원장이 없으면 빈 목록."""
    df = (getattr(s, "inst_tables", None) or {}).get("inst_country_mix")
    if df is None or "institution_code" not in df.columns:
        return []
    hit = df[df["institution_code"] == s.institution_code]
    return [(str(r["country"]), float(r["weight"])) for _, r in hit.iterrows()]


def _climate_dict(s: Studio) -> dict | None:
    """기후리스크 화면(기타리스크 · 기후리스크)의 데이터.

    엔진 둘이 낸 것을 그대로 싣는다. risk_lib.climate 는 부문 계수(탄소가격당
    PD 상승, 재해강도당 LGD 상승)로 시나리오별 ECL 상승분을 내고,
    risk_lib.stress.climate_capital 은 NGFS 탄소가격·재해 경로로 2030~2060
    CET1 경로를 낸다. 상세설계(2026-09-06)의 clr_* 원장은 아직 없으므로
    차주·자산·보험 단위 값은 여기 없다. 화면이 그 사실을 적는다.
    """
    r = s.result
    rep = getattr(r, "climate", None)
    cc = (getattr(r, "stress_deep", None) or {}).get("climate_capital")
    if rep is None or cc is None:
        return None
    from risk_lib import scenario_library as sl
    from risk_lib.stress import climate_capital as ccm

    sec_labels = {"sector": "부문", "ead": "EAD", "delta_pd": "PD 상승",
                  "delta_lgd": "LGD 상승", "uplift_ecl": "ECL 상승", "share": "EAD 비중"}

    def leg(x) -> dict:
        return {"scenario": x.scenario, "narrative": x.narrative,
                "total_ear": float(x.total_ear), "base_ecl": float(x.base_ecl),
                "climate_ecl": float(x.climate_ecl), "uplift": float(x.uplift),
                "by_sector": _frame(x.by_sector, 20, labels=sec_labels)}

    path = cc.path.drop(columns=["narrative"])
    path["year"] = path["year"].astype(str)      # 연도는 수가 아니라 라벨이다
    worst = cc.worst_point
    return {
        "transition": [leg(x) for x in rep.transition],
        "physical": [leg(x) for x in rep.physical],
        "worst_transition": rep.worst_transition,
        "worst_physical": rep.worst_physical,
        "capital": {
            "path": _frame(path, 30, labels={
                "scenario": "시나리오", "year": "연도", "co2_price": "CO2 가격 ($/t)",
                "hazard_intensity": "재해강도", "rwa_total": "RWA 합계", "ecl": "ECL",
                "incremental_ecl": "ECL 증분", "cet1_ratio": "보통주자본비율",
                "tier1_ratio": "기본자본비율", "total_ratio": "총자본비율",
                "delta_cet1_pp": "CET1 변화(%p)"}),
            "binding_year": {k: int(v) for k, v in cc.binding_year.items()},
            "worst": {"scenario": str(worst["scenario"]), "year": int(worst["year"]),
                      "cet1_ratio": float(worst["cet1_ratio"]),
                      "delta_cet1_pp": float(worst["delta_cet1_pp"])},
            "base_cet1": float(r.bis.cet1_ratio),
            "required_cet1": float(r.bis.required["cet1"]),
            "horizon": [int(y) for y in ccm.HORIZON_YEARS],
            "co2_paths": {k: [float(v) for v in vs] for k, vs in ccm.NGFS_CO2_PATHS.items()},
            "hazard_paths": {k: [float(v) for v in vs] for k, vs in ccm.NGFS_HAZARD_PATHS.items()},
        },
        "scenarios": [{
            "short": e.short, "name": e.name, "horizon_years": float(e.horizon_years),
            "narrative": e.narrative, "citation": e.citation, "severity": float(e.severity),
            "co2_price": float(e.shocks.co2_price), "gdp_growth": float(e.shocks.gdp_growth),
            "hpi_korea": float(e.shocks.hpi_korea),
        } for e in sl.by_family("climate")],
    }


def _executive_dict(s: Studio) -> dict:
    """경영진 요약 화면의 데이터. `02_reports/executive.html`과 **같은 엔진**.

    `html_exec`의 사실·브리핑·KRI·액션 생성기를 그대로 호출한다. 화면이 자기
    나름대로 다시 계산하면 같은 원장을 두 화면이 각자 그리는 상태가 되고,
    어느 쪽이 맞는지 확인해야 하는 상태가 된다.

    HTML 리포트는 이 dict에 서식을 입힌 것이고, 이 화면은 같은 dict를 브라우저에서
    그린다. 두 산출물의 수치가 갈라질 자리가 없다.
    """
    from risk_lib.attribution import decompose_rwa_detail
    from risk_lib.html_exec import (
        _cro_briefing, _kri_card_data, _top_actions, briefing_facts,
    )

    r = s.result
    seed = int(r.meta.get("seed", 42))
    facts = briefing_facts(r)
    return {
        "facts": facts,
        "briefing": list(_cro_briefing(r)),
        "kris": _kri_card_data(r.raf, seed=seed),
        # RWA 귀속. 리포트 ops/23 이 그리는 것과 같은 산출이다.
        "attribution": [
            {"component": str(x["component"]), "rwa": float(x["rwa"]),
             "share": float(x["share"])}
            for _, x in r.attribution["rwa_components"].iterrows()],
        # 2단 분해. 1단은 위 프레임과 같은 값에서 나오고 2단만 원장 축으로 한
        # 번 더 갈린다. 집계는 서버측 엔진이 하고 브라우저는 그리기만 한다.
        "attribution_detail": [
            {"group": str(x["group"]), "label": str(x["label"]),
             "value": float(x["value"]), "note": str(x["note"])}
            for _, x in decompose_rwa_detail(r, s.tables).iterrows()],
        "actions": list(_top_actions(r, max_actions=5)),
        "source": "risk_lib.html_exec (02_reports/executive.html 과 동일 산출)",
    }


# 이탈 경보 임계. 계열 자기 표준편차의 배수. 산출과 화면 문구가 같은 값을
# 봐야 하므로 여기서 정하고 엔진에 넘긴다.
MACRO_Z = 1.5


def _macro_dict(s: Studio) -> dict:
    """거시·금융지표 모니터링 화면 데이터. 전량 `risk_lib.macro_monitor` 산출.

    최근값·경보·충격 배수를 화면에서 다시 구하지 않도록 여기서 엔진 함수로
    풀어 싣는다. 같은 원장을 화면이 따로 집계하면 어느 쪽이 그 지표의 현재값인지
    사후에 물어야 한다.
    """
    from risk_lib import macro_monitor as mm

    obs, link = s.tables["macro_indicator"], s.tables["macro_scenario_link"]
    # 지표 정의와 시나리오 충격 배수는 **마스터 원장**에서 읽는다. 모듈 상수
    # (INDICATORS · SCENARIO_SHOCK)는 원장으로 옮겨졌고 파생 뷰로만 남아 있어,
    # 그쪽을 읽으면 원장을 고쳐도 화면이 옛 값을 그린다.
    master = s.tables["rdm_macro_indicator_master"]
    shock = s.tables["st_macro_scenario_shock"]
    specs = mm.indicator_specs(master)
    spec = {sp.indicator_id: sp for sp in specs}
    smap = mm.scenario_shock_map(shock)
    lat = mm.latest_observations(obs).set_index("indicator_id")
    keys = ("name", "category", "source", "source_code", "period", "freq",
            "value", "unit", "yoy", "basis")
    return {
        "observations": _frame(obs, 10_000, table="macro_indicator"),
        # 지표 순서는 마스터 원장의 행 순서다. 부문이 이어져 나오도록 원장이
        # 정렬돼 있으므로 화면에서 다시 정렬하지 않는다.
        "latest": [
            {"indicator_id": sp.indicator_id, "drives": sp.drives,
             **{k: _cell(lat.loc[sp.indicator_id, k]) for k in keys}}
            for sp in specs if sp.indicator_id in lat.index],
        "alerts": mm.alerts(obs, z_threshold=MACRO_Z),
        "z_threshold": MACRO_Z,
        # 마스터 원장의 승인·근거 상태. 지표 정의가 수기입력 원장이므로
        # 승인란이 비어 있는지가 화면에 보여야 한다.
        "master": _frame(master, 100, table="rdm_macro_indicator_master"),
        # 충격폭은 지표마다 단위가 다르다. 비교하려면 엔진이 쓴 표준편차 배수가
        # 있어야 하므로 충격 원장 값을 그대로 붙인다. 배수가 원장에 없으면
        # 0으로 채우지 않고 비운다.
        "links": [
            {**{k: _cell(v) for k, v in r.items()},
             "unit": spec[r["indicator_id"]].unit if r["indicator_id"] in spec else "",
             "sigma": smap.get(str(r["scenario"]), {}).get(
                 str(r["indicator_id"]))}
            for _, r in link.iterrows()],
        "basis_mix": {str(k): int(v)
                      for k, v in obs["basis"].value_counts().items()},
    }


def _alm_dict(s: Studio) -> dict:
    """ALM 화면 보조 집계. 화면에 전량을 실을 수 없는 원장 하나뿐이다.

    행동조정 현금흐름은 계약 단위라 1만 행을 넘는다. 화면에 표본 200행만 싣고
    거기서 행동모형별 기여도를 집계하면 기여도가 표본 크기의 함수가 되는데,
    그 사실은 화면에 드러나지 않는다. 그래서 여기서 **원장 전량**을 시나리오 ×
    모형 축으로 합치고 모집단 행수·계약수를 함께 남긴다. 새 수치를 만드는
    것이 아니라 `adjustment_cf`(= 행동 − 계약)를 그대로 더한다.
    """
    b = s.tables.get("alm_cashflow_behavioural")
    if not isinstance(b, pd.DataFrame) or b.empty:
        return {}
    g = (b.groupby(["scenario", "behaviour_model"], as_index=False)
         .agg(adjustment_cf=("adjustment_cf", "sum"),
              principal_cf=("principal_cf", "sum"),
              n_contracts=("contract_id", "nunique"),
              n_rows=("contract_id", "size")))
    return {
        "behaviour_contrib": _frame(g, 10_000, labels={
            "scenario": "시나리오", "behaviour_model": "행동모형",
            "adjustment_cf": "행동조정액 (행동 − 계약)",
            "principal_cf": "행동조정 후 원금흐름",
            "n_contracts": "대상 계약수", "n_rows": "원장 행수"}),
        "behaviour_source": "alm_cashflow_behavioural",
        "behaviour_rows": int(len(b)),
        "behaviour_contracts": int(b["contract_id"].nunique()),
    }


def _sim_dict(s: Studio) -> dict:
    """자본비율 시뮬레이션의 기준값. 전부 파이프라인 산출을 그대로 옮긴다.

    화면이 항등식으로 RWA 총액을 역산하면 구성요소를 나눌 수 없고, 역산값과
    엔진의 `rwa` 산출이 갈라져도 화면에서는 보이지 않는다. 구성요소·자본계층·
    버퍼·레버리지·연동 한도를 여기서 한 벌로 싣고, 화면은 그 값에 사용자가 준
    증감을 더해 비율을 다시 계산할 뿐이다.
    """
    from risk_lib.capital.bis import BIS_MINIMUMS

    r = s.result
    rw = r.rwa
    cap = r.meta["capital"]
    fl = rw["output_floor"]
    ic = r.icaap
    lev = r.leverage
    # 구성요소 라벨은 여기서 정하되 값은 전부 엔진 산출이다. 합계가
    # internal_total 과 맞는지는 tests/test_ui_interactive.py 가 고정한다.
    comps = [
        ("sa", "신용 표준방법"), ("irb", "신용 내부등급법"),
        ("ccr", "거래상대방(CCR)"), ("fund", "집합투자증권"),
        ("securitisation", "유동화"), ("market", "시장리스크"),
        ("op", "운영리스크"),
    ]
    lim = s.tables.get("lim_limit_definition")
    obligor = None
    if isinstance(lim, pd.DataFrame) and len(lim):
        sub = lim[lim["threshold_unit"] == "ratio_tier1"]
        if len(sub):
            row = sub.iloc[0]
            obligor = {
                "limit_id": str(row["limit_id"]),
                "threshold_value": _cell(row["threshold_value"]),
                "threshold_formula": str(row["threshold_formula"]),
                "citation": str(row["citation"]),
                "evidence_status": str(row["evidence_status"]),
            }
    irrbb = None
    ir = s.tables.get("alm_irrbb_result")
    if isinstance(ir, pd.DataFrame) and len(ir):
        w = ir[ir["is_worst"]]
        w = w.iloc[0] if len(w) else ir.iloc[0]
        irrbb = {
            "basis": str(w["basis"]), "scenario": str(w["scenario"]),
            "delta_eve": _cell(w["delta_eve"]), "tier1": _cell(w["tier1"]),
            "ratio": _cell(w["delta_eve_to_tier1"]),
            "outlier_test_pass": bool(w["outlier_test_pass"]),
            "framework_version": str(w["framework_version"]),
        }
    return {
        # 산출에 없는 구성요소는 0으로 채우지 않고 뺀다. 0으로 채우면 그
        # 구성요소가 없다는 뜻과 값이 0이라는 뜻이 한 줄에서 섞인다.
        "components": [{"key": k, "label": lab, "value": float(rw[k])}
                       for k, lab in comps if k in rw],
        "internal_total": float(rw["internal_total"]),
        "standardised_total": float(rw["standardised_total"]),
        "floor_pct": float(fl.floor),
        "floor_amount": float(fl.floor_amount),
        "add_on": float(fl.add_on),
        "binding": bool(fl.is_binding),
        "final_total": float(rw["final_total"]),
        "capital": {"cet1": float(cap.cet1), "at1": float(cap.additional_t1),
                    "t2": float(cap.tier2)},
        "minimums": {k: float(v) for k, v in BIS_MINIMUMS.items()},
        "buffers": {k: float(v) for k, v in r.meta["buffers"].items()},
        "required": {k: float(v) for k, v in r.bis.required.items()},
        "leverage": {"exposure_measure": float(lev.exposure_measure),
                     "required": float(lev.required),
                     "ratio": float(lev.leverage_ratio)},
        "icaap": {"available_capital": float(ic.available_capital),
                  "ec": float(ic.ec_diversified),
                  "buffer": float(ic.buffer),
                  "utilisation": float(ic.utilisation)},
        "single_obligor": obligor,
        "irrbb": irrbb,
    }


def _lex_dict(s: Studio) -> dict:
    """거액익스포져 화면의 집계. 포지션 원장이 8천 행대라 화면에 전량을 실을 수 없다.

    상위 순위·보고대상·소진 분포를 표본 200행에서 집계하면 순위가 표본의
    함수가 된다. 여기서 **원장 전량**을 체계별로 집계하고 모집단 행수를 함께
    남긴다. 새 값을 만들지 않으며 원장 컬럼을 고르고 더할 뿐이다.
    """
    pos = s.tables.get("lex_position")
    if not isinstance(pos, pd.DataFrame) or pos.empty:
        return {}
    keep = ["framework", "group_id", "aggregation_unit", "n_members",
            "denominator_basis", "denominator_amount", "exposure_pre_crm",
            "exposure_measured", "exposure_exempt", "exposure_included",
            "ratio", "counterparty_class", "limit_pct", "limit_amount",
            "utilisation", "headroom", "reportable", "reportable_pre_crm",
            "breach", "limit_citation", "measure_evidence_status"]
    frameworks: list[dict] = []
    tops: dict[str, dict] = {}
    for fw, g in pos.groupby("framework", sort=True):
        g = g.sort_values("utilisation", ascending=False)
        # 소진율 분포는 10%p 폭으로 센다. 경계는 [lo, hi) 이고 마지막 칸만
        # 상한이 열려 있다. 위반은 100% 이상 칸에 들어간다.
        edges = [0.0, 0.25, 0.5, 0.75, 0.9, 1.0]
        hist = []
        for k, lo in enumerate(edges):
            hi = edges[k + 1] if k + 1 < len(edges) else None
            n = int(((g["utilisation"] >= lo) & (
                (g["utilisation"] < hi) if hi is not None else True)).sum())
            hist.append({"lower": lo, "upper": hi, "n": n})
        frameworks.append({
            "framework": str(fw),
            "aggregation_unit": str(g["aggregation_unit"].iloc[0]),
            "denominator_basis": str(g["denominator_basis"].iloc[0]),
            "denominator_amount": _cell(g["denominator_amount"].iloc[0]),
            "limit_pct": _cell(g["limit_pct"].iloc[0]),
            "limit_amount": _cell(g["limit_amount"].iloc[0]),
            "limit_citation": str(g["limit_citation"].iloc[0]),
            "n_positions": int(len(g)),
            "n_reportable": int(g["reportable"].sum()),
            "n_reportable_pre_crm": int(g["reportable_pre_crm"].sum()),
            "n_breach": int(g["breach"].sum()),
            "sum_included": float(g["exposure_included"].sum()),
            "sum_exempt": float(g["exposure_exempt"].sum()),
            "histogram": hist,
        })
        tops[str(fw)] = _frame(g.head(15)[keep], 15, table="lex_position")
    # 대체(substitution)로 보장제공자에게 옮겨 붙은 금액. 그 제공자의 포지션이
    # 한도를 넘었는지는 포지션 원장의 breach 컬럼에서 읽는다.
    prov = []
    sub = s.tables.get("lex_substitution")
    if isinstance(sub, pd.DataFrame) and len(sub):
        agg = (sub.groupby("protection_provider_id", as_index=False)
               .agg(substituted_in=("provider_recognised_amount", "sum"),
                    n_links=("original_counterparty_id", "size")))
        agg = agg[agg["substituted_in"] > 0].sort_values(
            "substituted_in", ascending=False).head(15)
        bygrp = pos.set_index(["framework", "group_id"])
        for _, x in agg.iterrows():
            cid = str(x["protection_provider_id"])
            hit = pos[pos["group_id"].astype(str).str.contains(cid, regex=False)]
            prov.append({
                "provider": cid,
                "substituted_in": float(x["substituted_in"]),
                "n_links": int(x["n_links"]),
                "breach": bool(hit["breach"].any()) if len(hit) else None,
                "max_utilisation": (float(hit["utilisation"].max())
                                    if len(hit) else None),
            })
        del bygrp
    grp = s.tables.get("lex_connected_group")
    groups = {}
    if isinstance(grp, pd.DataFrame) and len(grp):
        basis = (grp.groupby("connection_basis", as_index=False)
                 .agg(n=("counterparty_id", "size")))
        top = (grp[grp["n_members"] > 1]
               .drop_duplicates("group_id")
               .sort_values("n_members", ascending=False).head(12))
        groups = {
            "basis": [{"basis": str(b), "n": int(n)}
                      for b, n in basis.itertuples(index=False)],
            "n_groups": int(grp["group_id"].nunique()),
            "n_multi": int((grp.drop_duplicates("group_id")["n_members"] > 1).sum()),
            "n_review": int(grp["interdep_review_required"].sum()),
            "top": _frame(top[["group_id", "n_members", "connection_basis",
                               "basis_detail", "basis_metric", "linked_to"]],
                          12, table="lex_connected_group"),
        }
    meas = s.tables.get("lex_exposure_measure")
    measure = []
    if isinstance(meas, pd.DataFrame) and len(meas):
        m = (meas.groupby("exposure_type", as_index=False)
             .agg(measured=("measured_amount", "sum"),
                  gross=("gross_amount", "sum"),
                  n=("counterparty_id", "size"))
             .sort_values("measured", ascending=False))
        measure = [{"exposure_type": str(x["exposure_type"]),
                    "measured": float(x["measured"]),
                    "gross": float(x["gross"]), "n": int(x["n"])}
                   for _, x in m.iterrows()]
    return {
        "frameworks": frameworks, "top": tops, "providers": prov,
        "groups": groups, "measure": measure,
        "n_positions": int(len(pos)),
    }


def _irb_dict(s: Studio) -> dict:
    """내부등급법 추정 화면의 집계. 회수이력이 6천 행대라 화면에 전량을 실을 수 없다.

    회수곡선은 부도 후 경과월별 누적회수율이므로 관측 전량이 있어야 곡선이
    된다. 표본으로 그리면 뒤쪽 경과월이 통째로 빠지고, 그 공백은 회수가 끝난
    것으로 읽힌다. 여기서 원장 전량을 경과월 축으로 합친다.
    """
    out: dict = {}
    rec = s.tables.get("crm_recovery_history")
    if isinstance(rec, pd.DataFrame) and len(rec):
        ead = (rec.drop_duplicates("default_id")
               .groupby("segment", as_index=False)
               .agg(ead=("ead_at_default", "sum")))
        base = dict(ead.itertuples(index=False))
        rows = []
        for seg, g in rec.groupby("segment", sort=True):
            tot = float(base.get(seg, 0.0)) or 1.0
            cum = 0.0
            for m, gm in g.groupby("months_since_default", sort=True):
                net = float((gm["recovery_amount"] - gm["direct_cost"]
                             - gm["indirect_cost"]).sum())
                cum += net
                rows.append({"segment": str(seg), "month": int(m),
                             "cum_recovery_rate": cum / tot,
                             "net_amount": net})
        out["recovery_curve"] = rows
        out["recovery_rows"] = int(len(rec))
        out["recovery_defaults"] = int(rec["default_id"].nunique())
    obs = s.tables.get("crm_default_observation")
    if isinstance(obs, pd.DataFrame) and len(obs):
        cens = (obs.groupby(["segment", "censoring_status"], as_index=False)
                .agg(n=("exposure_id", "size"),
                     ead=("ead_at_default", "sum")))
        out["censoring"] = [{"segment": str(x["segment"]),
                             "status": str(x["censoring_status"]),
                             "n": int(x["n"]), "ead": float(x["ead"])}
                            for _, x in cens.iterrows()]
    return out


def _npl_ratio(s: Studio) -> float:
    """고정이하여신비율. 차세대 UI 도 같은 값을 조각으로 실어야 해서 뺐다."""
    aq = s.tables["rdm_asset_quality"]
    npl = float(aq[aq["classification"].isin(("고정", "회수의문", "추정손실"))]
                ["balance"].sum())
    bal = float(aq["balance"].sum()) or 1.0
    return npl / bal


def _kpis(s: Studio) -> list[dict]:
    r = s.result
    t = s.tables
    checks = t["val_check"]
    n_fail = int((checks["status"] == "FAIL").sum())
    n_warn = int((checks["status"] == "WARN").sum())
    reg_checks = t["reg_form_check"]
    trough = r.stress_path_trough
    sev = trough[trough["scenario"] == "severely_adverse"]
    # 콕핏의 자본 신호는 **제약이 되는 계층**을 따른다. CET1만 보고 판정하면
    # CET1이 요구를 넘는 동안 기본자본·총자본이 완충자본을 밑돌아도 화면이
    # 초록으로 남는다. 배당·성과급이 제한되는 상태를 "양호"라고 읽게 된다.
    _KO_TIER = {"cet1": "보통주자본", "tier1": "기본자본", "total": "총자본"}
    _short = {k: v for k, v in r.bis.surplus_shortfall.items() if v < 0}
    _bind = min(r.bis.surplus_shortfall, key=r.bis.surplus_shortfall.get)
    return [
        {"label": "보통주자본비율 (CET1)", "value": f"{r.bis.cet1_ratio:.2%}",
         "sub": (f"요구 {r.bis.required['cet1']:.2%} · 여유 "
                 f"{r.bis.surplus_shortfall['cet1']*100:+.2f}%p"
                 + (f" · 제약 {_KO_TIER[_bind]} "
                    f"{r.bis.surplus_shortfall[_bind]*100:+.2f}%p "
                    f"(완충자본 미달 {len(_short)}종, 배당·성과급 제한)"
                    if _short else " · 전 계층 요구 충족")),
         "tone": "bad" if _short else "good",
         "lineage": "BR-01 / 3100"},
        {"label": "위기상황 CET1 저점",
         "value": f"{float(sev['trough_cet1'].iloc[0]):.2%}" if len(sev) else "-",
         "sub": f"심각 시나리오 · {sev['trough_quarter'].iloc[0]}" if len(sev) else "",
         "tone": "warn" if len(sev) and not bool(sev["passes_all"].iloc[0]) else "good",
         "lineage": "BR-14 / 2300"},
        {"label": "기대신용손실 (ECL)",
         "value": f"{float(r.ecl['total'])/1e8:,.0f}억원",
         "sub": f"고정이하여신비율 {_npl_ratio(s):.2%}",
         "tone": "neutral", "lineage": "BR-11 / 2000"},
        {"label": "유동성커버리지비율 (LCR)",
         "value": f"{float(r.alm['lcr'].lcr):.1%}",
         "sub": f"NSFR {float(r.alm['nsfr'].nsfr):.1%} · 최저 100%",
         "tone": "good" if r.alm["lcr"].lcr >= 1.0 else "bad",
         "lineage": "BR-08 / 5000"},
        {"label": "자체검증", "value": f"FAIL {n_fail} · WARN {n_warn}",
         "sub": f"총 {len(checks)}건", "tone": "good" if n_fail == 0 else "bad",
         "lineage": "val_check"},
        {"label": "업무보고서 대사",
         "value": f"{int((reg_checks['status']=='PASS').sum())}/{len(reg_checks)}",
         "sub": f"서식 {len(t['reg_form'])}장 · 라인 {len(t['reg_form_line'])}행",
         "tone": "good" if not int((reg_checks["status"] == "FAIL").sum()) else "bad",
         "lineage": "reg_form_check"},
    ]


# result 에서만 계산되는 부문. DB 에서 되읽은 스튜디오는 result 가 없으므로
# 적재 시점에 계산한 값(Studio.sections)을 그대로 쓴다. 여기 없는 키는 전부
# 원장 프레임(s.tables·s.inst_tables)과 정적 카탈로그에서 나온다.
SECTION_KEYS = ("kpis", "executive", "plans", "proposals", "forms", "independent",
                "adjustments", "limits", "limits_full", "reverse_stress", "macro",
                "alm", "sim", "lex", "irb", "climate")


def _sections(s: Studio) -> dict:
    t = s.tables
    plans = []
    for p in s.plans:
        res = s.plan_results.get(p.plan_id, pd.DataFrame())
        _vrow = s.view_row(p.view_id)
        _tref = str(_vrow["table_ref"]) if _vrow is not None else None
        plans.append({
            "plan_id": p.plan_id, "view_id": p.view_id, "intent": p.intent,
            "utterance": p.utterance, "population": p.population,
            "ast": p.condition_ast, "policy": p.policy, "hash": p.query_hash,
            "status": p.status, "block_reason": p.block_reason,
            "n_rows": p.n_rows, "result": _frame(res, 8, table=_tref),
            "steps": [
                ("01 의도", p.intent), ("02 기준일", p.asof),
                ("03 모집단", p.population),
                ("04 조건", " ∧ ".join(c.describe() for c in p.conditions) or "-"),
                ("05 정책", p.policy),
            ],
        })

    proposals = []
    for pr in s.proposals:
        # 승인된 제안만 실제 데이터로 미리보기를 만든다. 거부된 제안이
        # 화면에 그려지면 "거부됐다"는 통제가 무의미해진다.
        preview = {"columns": [], "rows": [], "total": 0, "shown": 0}
        if pr.status == "approved":
            vrow = s.view_row(pr.view_id)
            src = t.get(str(vrow["table_ref"])) if vrow is not None else None
            if isinstance(src, pd.DataFrame) and pr.columns:
                cols = [c for c in pr.columns if c in src.columns]
                sub = src[cols]
                num = next((c for c in cols
                            if pd.api.types.is_numeric_dtype(sub[c])), None)
                if num:
                    sub = sub.sort_values(num, ascending=False)
                preview = _frame(sub, min(pr.row_limit, 10),
                                 table=str(vrow["table_ref"]))
                preview["bar_column"] = num
                # 막대 라벨은 **범주형** 열이어야 한다. 숫자 열을 라벨로 쓰면
                # 축과 값이 같은 종류가 되어 차트가 읽히지 않는다.
                preview["label_column"] = next(
                    (c for c in cols
                     if not pd.api.types.is_numeric_dtype(sub[c])), None)
        proposals.append({
            "proposal_id": pr.proposal_id, "view_id": pr.view_id,
            "prompt": pr.prompt, "layout": pr.layout_text(),
            "blocks": list(pr.blocks), "columns": list(pr.columns),
            "row_limit": pr.row_limit, "status": pr.status,
            "preview": preview,
            "checks": [
                ("필드 권한", pr.field_policy_pass),
                ("스키마·단위", pr.schema_pass),
                ("집계 최소단위", pr.aggregation_pass),
                ("사람 적용승인", pr.status == "approved"),
            ],
            "rejected": list(pr.rejected_fields),
        })

    forms = [{
        "form_id": b.spec.form_id, "form_no": b.spec.form_no_display,
        "official": b.spec.form_no.is_official,
        "form_name": b.spec.form_name,
        "frequency": b.spec.frequency, "citation": b.spec.citation,
        "section": b.spec.section,
        "n_lines": len(b.lines), "n_checks": len(b.checks),
        "n_failed": b.n_failed,
        "lines": [{
            "code": ln.line_code, "name": ln.line_name, "level": ln.level,
            "unit": ln.unit,
            "value": _cell(ln.value) if ln.unit != "text" else ln.text_value,
            "formula": ln.formula or "", "citation": ln.citation or "",
            "module": ln.source_module or "", "subtotal": ln.is_subtotal,
        } for ln in b.lines],
    } for b in s.built_forms]

    return {
        "kpis": _kpis(s),
        "executive": _executive_dict(s),
        "plans": plans,
        "proposals": proposals,
        "forms": forms,
        "independent": {
            "status": str(t["val_independent_request"]["status"].iloc[0]),
            "reason": str(t["val_independent_request"]["reason"].iloc[0]),
            "request_id": str(t["val_independent_request"]["request_id"].iloc[0]),
            "requested_to": str(t["val_independent_request"]["requested_to"].iloc[0]),
            "branch": str(t["val_independent_request"]["branch"].iloc[0]),
            "n_targets": int(t["val_independent_request"]["n_recalc_targets"].iloc[0]),
            "self_validation": " · ".join(
                f"{k} {v}" for k, v in sorted(
                    (s.iv_request.self_validation if s.iv_request else {}).items())),
            "assumptions": list(s.iv_request.known_assumptions) if s.iv_request else [],
        },
        "adjustments": _frame(_adj_frame(s), 100, labels={
            "adjustment_id": "조정 식별자", "figure_id": "대상 수치",
            "label": "항목", "base_value": "엔진 산출값",
            "adjusted_value": "조정 후 값", "delta": "조정폭",
            "reason": "사유", "evidence_ref": "증빙 참조",
            "requester": "요청자", "approver": "승인자",
            "expires_on": "만료일", "status": "상태"}),
        "limits": _frame(s.result.limits, 200, labels={
            "limit": "한도명", "dimension": "차원", "bucket": "구간",
            "exposure": "익스포저", "threshold": "한도액",
            "utilisation": "소진율", "severity": "심각도"}),
        "limits_full": _frame(
            s.result.limits_full if s.result.limits_full is not None
            else s.result.limits, 60, labels={
                "limit": "한도명", "dimension": "차원", "bucket": "구간",
                "exposure": "익스포저", "threshold": "한도액",
                "utilisation": "소진율", "severity": "심각도"}),
        "reverse_stress": _reverse_dict(s),
        "macro": _macro_dict(s),
        "alm": _alm_dict(s),
        "sim": _sim_dict(s),
        "lex": _lex_dict(s),
        "irb": _irb_dict(s),
        "climate": _climate_dict(s),
    }


def sections_for(s: Studio) -> dict:
    """DB 적재기가 부른다. 되읽은 스튜디오가 다시 계산할 수 없는 부문 전부."""
    return _sections(s)


def _payload(s: Studio) -> dict:
    t = s.tables
    spec_by_name = {sp.name: sp for sp in cat.ALL_TABLES}
    secs = s.sections if s.sections is not None else _sections(s)

    catalog_rows = []
    for sp in cat.ALL_TABLES:
        df = t.get(sp.name)
        catalog_rows.append({
            "name": sp.name, "korean": sp.korean, "product": sp.product,
            "grain": sp.grain, "columns": len(sp.columns),
            "pk": ", ".join(sp.primary_key) or "-",
            "fk": len(sp.foreign_keys),
            "rows": int(len(df)) if isinstance(df, pd.DataFrame) else 0,
            "materialised": isinstance(df, pd.DataFrame),
        })

    previews = {name: _frame(df, table=name) for name, df in t.items()
                if isinstance(df, pd.DataFrame) and name in spec_by_name}

    # ---- 브라우저에서 실제로 조회·필터가 돌아가려면 데이터가 화면 안에
    # 있어야 한다. 전량을 실으면 파일이 감당이 안 되므로 상한을 두되,
    # **모집단 건수를 함께 남겨** 잘린 사실이 화면에 드러나게 한다.
    views_meta, data = {}, {}
    fp = t["ui_field_policy"]
    policy_by_view: dict[str, list[dict]] = {}
    for _, r in fp.iterrows():
        policy_by_view.setdefault(str(r["view_id"]), []).append({
            "field_name": str(r["field_name"]), "korean": str(r["korean"]),
            "permitted": bool(r["permitted"]), "masking": str(r["masking"]),
            "min_aggregation": int(r["min_aggregation"]),
        })
    for _, v in t["ui_view"].iterrows():
        vid = str(v["view_id"])
        tref = v["table_ref"]
        if not isinstance(tref, str) or tref not in t:
            continue
        df = t[tref]
        budget = (INTERACTIVE_ROWS_DEMO
                  if tref in DEMO_TABLES or tref in ALM_FULL_TABLES
                  or tref in NEW_SCREEN_FULL_TABLES
                  else INTERACTIVE_ROWS)
        views_meta[vid] = {
            "view_id": vid, "view_name": str(v["view_name"]),
            "domain": str(v["domain"]), "table_ref": tref,
            "row_limit": int(v["row_limit"]),
            "fields": policy_by_view.get(vid, []),
            "total_rows": int(len(df)), "embedded_rows": int(min(len(df), budget)),
        }
        if tref not in data:
            data[tref] = _frame(df, budget, table=tref)

    return {
        "meta": {
            "asof": s.asof, "run_id": s.run_id, "digest": s.digest,
            "institution_code": s.institution_code,
            "seed": s.seed,
            "n_tables": len(cat.ALL_TABLES),
            "n_columns": sum(len(sp.columns) for sp in cat.ALL_TABLES),
            "n_rows": int(sum(len(df) for df in t.values()
                              if isinstance(df, pd.DataFrame))),
        },
        "kpis": secs["kpis"],
        # 기관 축 원장. 선택기와 기관 설정 화면의 연결 원장이다.
        "institution": _institution(s),
        # 경영진 요약. html_exec와 같은 생성기에서 나온다 (02_reports/executive.html).
        "executive": secs["executive"],
        "catalog": catalog_rows,
        "previews": previews,
        "views": _frame(t["ui_view"], 10_000, table="ui_view"),
        "field_policy": _frame(t["ui_field_policy"], 10_000, table="ui_field_policy"),
        "view_meta": views_meta,
        "data": data,
        "demo_queries": [
            {"view_id": v, "utterance": u, "intent": i}
            for v, u, i in DEMO_QUERIES if v in views_meta
        ],
        "demo_prompts": [
            {"view_id": v, "prompt": q}
            for v, q in DEMO_PROMPTS if v in views_meta
        ],
        "plans": secs["plans"],
        "proposals": secs["proposals"],
        "forms": secs["forms"],
        "form_checks": _frame(t["reg_form_check"], 200, table="reg_form_check"),
        "agents": _frame(t["agent_registry"], 100, table="agent_registry"),
        "activity": _frame(t["agent_activity"], 100, table="agent_activity"),
        "killswitch": _frame(t["agent_killswitch"], 50, table="agent_killswitch"),
        "evidence_nodes": _frame(t["gov_evidence_node"], 50, table="gov_evidence_node"),
        "evidence_edges": _frame(t["gov_evidence_edge"], 50, table="gov_evidence_edge"),
        "approvals": _frame(t["gov_approval"], 100, table="gov_approval"),
        "changes": _frame(t["chg_change_request"], 50, table="chg_change_request"),
        "change_impacts": _frame(t["chg_impact_map"], 200, table="chg_impact_map"),
        "change_tests": _frame(t["chg_regression_test"], 100, table="chg_regression_test"),
        "reconciliation": _frame(t["rdm_reconciliation"], 50, table="rdm_reconciliation"),
        "contracts": _frame(t["rdm_source_contract"], 50, table="rdm_source_contract"),
        "canonical_map": _frame(t["rdm_canonical_map"], 200, table="rdm_canonical_map"),
        "validation": _frame(t["val_check"], 400, table="val_check"),
        "independent": secs["independent"],
        "independent_targets": _frame(t["val_independent_target"], 50, table="val_independent_target"),
        # v9.6.0 업무요건 추적. 증빙 참조는 tests/test_req_trace.py 가 실재를
        # 검증한다. 여기 실리는 것은 주장 목록이 아니라 검사를 통과한 목록이다.
        "req_trace": {"coverage": _req_coverage(), "rows": _req_rows()},
        # 기후리스크 요건 72건. 같은 계약, 검증은 tests/test_req_trace_clr.py.
        "req_trace_clr": {"coverage": _clr_coverage(), "rows": _clr_rows()},
        # AI 리스크관리 요건 76건. 같은 계약, 검증은 tests/test_req_trace_air.py.
        "req_trace_air": {"coverage": _air_coverage(), "rows": _air_rows()},
        # 오버레이(수동조정) 원장. DAT-006. 엔진 산출값을 사람이 덮어쓴
        # 기록이다. 기록 없는 조정은 재현 불가의 시작이므로 전 건이 사유·증빙·
        # 승인·만료를 갖는다.
        "adjustments": secs["adjustments"],
        "limits": secs["limits"],
        "limits_full": secs["limits_full"],
        "reverse_stress": secs["reverse_stress"],
        "macro": secs["macro"],
        "alm": secs["alm"],
        "sim": secs["sim"],
        "lex": secs["lex"],
        "irb": secs["irb"],
        # 기후리스크(기타리스크). 이 키가 생기기 전에 적재한 DB 실행에는 없다.
        # 그때는 화면이 "적재되지 않았다"고 적는다.
        "climate": secs.get("climate"),
        # 세계지도(지구본 히트맵). geo 는 실행과 무관해 전 기관에 같은 객체가 실리고
        # 임베드 풀이 한 번만 담는다. 익스포저 층만 실행마다 다르다.
        "geo": _geo.payload_from_tables(s.tables),
        "geo_exposure": _geo.exposure_layer(_country_mix_rows(s)),
        # 사업성(COM). 규제 산출물이 아니다. 제출 지문·독립검증 대상에 넣지
        # 않으며, 전 수치가 가정 원장에서 계산으로만 나온다.
        "commercial": {
            "assumptions": _frame(_com.assumption_frame(), 50, labels={
                "assumption_id": "가정 ID", "description": "설명",
                "value": "값", "unit": "단위"}),
            "quotes": _frame(_com.quote_frame(), 10, labels={
                "package": "패키지", "name": "이름", "scope": "포함 범위",
                "build_cost": "순구축대가", "lifecycle_annual": "Lifecycle(연)",
                "arr": "ARR", "year1_total": "1년차 합계", "tco_3y": "3년 TCO",
                "payback_years": "회수기간(년)"}),
            "roi": _frame(_com.roi_frame(), 10, labels={
                "benefit_id": "편익 ID", "description": "설명",
                "assumption_ref": "출처 가정", "annual_value": "연 편익"}),
            "funnel": _frame(_com.funnel_frame(), 10, labels={
                "stage_id": "단계 ID", "stage": "단계", "exit_criteria": "전환 기준"}),
            "double_counting": _com.check_no_double_counting(),
        },
        "domains": sorted({r["product"] for r in catalog_rows}),
    }


# ---------------------------------------------------------------- 금융투자업자(NCR) 기관
#
# 외부공시로 만든 익스포져 원장 기관(risk_lib.ncr_exposure)은 은행 파이프라인 실행이 없다.
# 그래도 선택기에서는 은행 실행과 같은 자리(기관 → 기준일 → payload)에 싣는다. payload 의
# meta.regime 이 'NCR' 이면 화면은 NCR 화면 묶음으로 그리고 은행 원장이 필요한 화면은
# '해당 없음'을 적는다. 값은 엔진 산출 그대로이며 화면은 다시 계산하지 않는다.

def _rows_frame(columns: list[str], rows: list[list]) -> dict:
    """화면이 지은 컬럼명(한국어)의 표. 원장 카탈로그 밖이라 table·labels 가 없다."""
    return {"table": None, "columns": columns, "labels": None,
            "rows": [[_cell(v) for v in r] for r in rows],
            "total": len(rows), "shown": len(rows)}


def _df_rows(df: pd.DataFrame, cols: dict[str, str]) -> dict:
    sub = df[list(cols)]
    return _rows_frame(list(cols.values()), sub.values.tolist())


_NCRX_ROW_COLS = {
    "id": "행 ID", "bs_section": "재무상태표 대분류", "account": "계정과목", "label": "내역",
    "side": "구분", "ccy": "통화", "amount": "금액", "treatment": "처리", "item": "서식 항목",
    "method": "산식", "rule": "위험값 규칙", "rv": "위험값", "risk": "위험액",
    "counterparty": "거래상대방", "basis": "근거", "assumption": "가정", "evidence": "출처",
    "note": "비고"}


def ncr_master_frame(cases) -> pd.DataFrame:
    """NCR 원장 기관의 기관 원장 행. 값은 원장 머리(기관코드·이름·업권·등록 경로)에서 온다."""
    rows, seen = [], set()
    for c in cases:
        led = c.run.ledger
        code = led["institution_code"]
        if code in seen:
            continue
        seen.add(code)
        rows.append({
            "institution_code": code, "name_ko": led["institution_label"],
            "name_en": led.get("institution_label_en"),
            "institution_type": led.get("institution_type", "증권"),
            "region": "국내", "country": "KR", "currency": "KRW", "is_domestic": True,
            "regulatory_regime": "금융투자업규정 (순자본비율)", "size_tier": None,
            "seed_offset": 0, "data_origin": led.get("data_origin", "외부공시"),
            "evidence_status": "원문확인",
            "note": ("외부 공시(업무보고서·검토보고서)로 만든 익스포져 원장으로 순자본비율만 "
                     "산출한다. 은행 파이프라인(BIS·LCR·IRRBB) 산출은 없다. 실명은 싣지 않는다."),
        })
    return pd.DataFrame(rows, columns=list(_intl.INST_MASTER_INTL.column_names))


def _payload_ncr(case, master: dict | None = None) -> dict:
    """익스포져 원장 기관 한 곳의 화면 payload (ncr_exposure.ExposureCase)."""
    from risk_lib import ncr_exposure as _x
    run, led = case.run, case.run.ledger
    n = run.result
    recon = case.recon
    r_ncr = recon[recon["항목"] == "순자본비율"].iloc[0]
    noc_items = recon[recon["구분"].isin(["차감", "가산", "영업용순자본"])]
    disc = run.disclosure["disclosed"]
    frames = {
        "noc": _rows_frame(
            ["구분", "항목", "산출", "공시", "차이", "판정"],
            [["순재산액", "B/S상 순재산액", float(n.noc.net_worth), float(disc["net_worth"]),
              float(n.noc.net_worth) - float(disc["net_worth"]),
              "일치" if abs(float(n.noc.net_worth) - float(disc["net_worth"])) <= 0.5
              else "차이"]]
            + noc_items[["구분", "항목", "산출", "공시", "차이", "판정"]].values.tolist()),
        "recon": _df_rows(recon, {c: c for c in
                                  ["구분", "항목", "단위", "산출", "공시", "차이", "판정", "원인"]}),
        "exposure": _df_rows(run.rows, _NCRX_ROW_COLS),
        "bs_tie": _df_rows(case.tie, {c: c for c in ["대분류", "원장 합", "재무상태표", "차이"]}),
        "treatment": _df_rows(_x.treatment_summary(run),
                              {c: c for c in ["구분", "금액", "위험액", "행수"]}),
        "fx": _df_rows(run.fx_positions, {"ccy": "통화", "id": "행 ID", "label": "내역",
                                          "signed_amount": "포지션(자산 +, 부채 -)",
                                          "basis": "근거"}),
        "calibration": _df_rows(case.register, {"id": "행 ID", "label": "내역", **{
            c: c for c in case.register.columns if c not in ("id", "label")}}),
        "checks": _rows_frame(
            ["체크명", "판정", "상세"],
            [[c.name, c.status, str(c.detail)] for c in case.report.checks]),
        "targets": _rows_frame(
            ["재계산 대상", "설명", "값", "근거"],
            [[t["key"], t["korean"], t["value"], t["citation"]]
             for t in case.request.recalc_targets]),
    }
    opin = led["operational_risk"]
    _, lic = _x.required_capital(led["licenses"])
    legal_min = float(lic["minimum_capital"].sum())
    frames["operational"] = _rows_frame(
        ["항목", "금액", "근거"],
        [["법정자본금 (인가업무 최저자기자본 합계)", legal_min, "인가업무 " + ", ".join(led["licenses"])],
         ["가. 법정자본금의 10%", legal_min * 0.10, "금융투자업규정 제3-23조"],
         ["나. 영업별 영업이익 기준 금액", float(opin.get("business_line_amount") or 0.0),
          opin.get("note", "")],
         ["등급 조정", float(opin.get("grade_adjustment") or 0.0), "경영실태평가 등급 반영분"],
         ["집합투자재산 위험액", float(opin.get("collective_investment_risk") or 0.0), ""],
         ["운영위험액", float(n.risk.operational_risk), "max(가, 나) + 조정"]])
    una = run.rows[(run.rows["treatment"] == "미배정") & (run.rows["side"] == "자산")]
    market_rows = [[k, v, float(run.disclosure["market_risk_items"].get(k, 0.0))]
                   for k, v in run.market_items.items()]
    credit_rows = [[k, v, float(run.disclosure["credit_risk_items"].get(k, 0.0))]
                   for k, v in run.credit_items.items()]
    pos = run.fx_positions
    net = pos.groupby("ccy")["signed_amount"].sum() if len(pos) else pd.Series(dtype=float)
    fx_long, fx_short = float(net[net > 0].sum()), float(-net[net < 0].sum()) + 0.0
    frames["fx_net"] = _rows_frame(
        ["통화", "순포지션", "방향", "행수"],
        [[k, float(v), "순매입" if v > 0 else "순매도", int((pos["ccy"] == k).sum())]
         for k, v in net.items()]
        + [["순매입 합계", fx_long, "", None], ["순매도 합계", fx_short, "", None],
           ["외환위험액 (큰 쪽 × 8%)", float(run.market_items.get("외환위험액", 0.0)), "", None]])
    frames["market_items"] = _rows_frame(
        ["항목", "산출", "공시", "차이"], [r + [r[1] - r[2]] for r in market_rows])
    frames["credit_items"] = _rows_frame(
        ["항목", "산출", "공시", "차이"], [r + [r[1] - r[2]] for r in credit_rows])
    s = case.report.controls_summary()
    val = pd.DataFrame([{
        "asof": led["asof"], "check_name": c.name, "status": c.status,
        "detail": str(c.detail), "domain": "PRD-NCR",
        "is_identity": bool(getattr(c, "is_identity", False)),
        "blocks_approval": bool(getattr(c, "blocks_approval", False))}
        for c in case.report.checks])
    rec = next((x for x in _ncrd.case_summaries()
                if x["label"] == led["institution_label"] and x["asof"] == led["asof"]), None)
    lev = n.leverage
    code = led["institution_code"]
    mrow = {}
    if master and master.get("rows"):
        cols = master["columns"]
        hit = next((r for r in master["rows"] if r[cols.index("institution_code")] == code), None)
        if hit:
            mrow = dict(zip(cols, hit))
    n_rows = len(led["rows"])
    return {
        "meta": {
            "asof": led["asof"], "run_id": _x.run_identifier(led), "digest": run.fingerprint,
            "institution_code": code, "seed": "-", "regime": "NCR",
            "n_tables": len(frames), "n_columns": sum(len(f["columns"]) for f in frames.values()),
            "n_rows": n_rows, "label": led["institution_label"],
            "label_en": led.get("institution_label_en") or led["institution_label"],
            "data_origin": led.get("data_origin", "외부공시"),
        },
        "institution": {"code": code, "master_row": mrow, "profile_row": {},
                        "tables": ({"inst_master": master} if master else {})},
        "validation": _frame(val, 400, table="val_check"),
        "independent": {
            # 사유에 응답 파일 경로를 싣지 않는다 (대외 화면에 저장소 경로가 남는다)
            "status": case.gate.status,
            "reason": (f"{case.request.requested_to} 응답 없음"
                       if case.gate.status == "응답대기" else case.gate.reason),
            "request_id": case.request.request_id,
            "requested_to": case.request.requested_to, "branch": case.request.branch,
            "n_targets": len(case.request.recalc_targets),
            "self_validation": " · ".join(f"{k} {int(s.get(k, 0))}"
                                          for k in ("PASS", "WARN", "FAIL")),
            "assumptions": list(case.request.known_assumptions),
        },
        "view_meta": {}, "data": {}, "previews": {}, "forms": [], "catalog": [],
        "ncr": {
            "headline": {
                "ncr": float(n.ncr), "ncr_disclosed": float(r_ncr["공시"]) / 100.0,
                "ncr_gap_pp": float(r_ncr["차이"]), "action": n.action,
                "net_worth": float(n.noc.net_worth),
                "noc": float(n.noc.net_operating_capital),
                "total_deduction": float(n.noc.total_deduction),
                "total_addition": float(n.noc.total_addition),
                "market": float(n.risk.market_risk), "credit": float(n.risk.credit_risk),
                "operational": float(n.risk.operational_risk),
                "total_risk": float(n.risk.total), "required_capital": float(n.required_capital),
                "surplus": float(n.surplus),
                "leverage": float(lev.ratio) if lev is not None else None,
                "matched": int((recon["판정"] == "일치").sum()), "n_recon": int(len(recon)),
                "calibration_share": float(_x.calibration_share(run, case.register)),
                "n_rows": n_rows,
                "unassigned": float(una["amount"].sum()),
            },
            "frames": frames,
            "derivatives": led.get("derivatives"),
            "sources": list(led.get("sources", [])),
            "disclosure_recalc": rec,
        },
    }


# ---------------------------------------------------------------- HTML

# 팔레트는 두 벌뿐이고, 세 자리(기본·OS 선호·명시 토글)에 같은 값을 쓴다.
# 손으로 세 번 적으면 한 자리만 고치는 날이 온다. 값은 여기 한 번만 둔다.
#
# 색 체계는 RYNTA 브로셔 UI(v9.5.0)의 것을 그대로 쓴다. 딥네이비 바탕에
# **역할 기반** 색: 엔진(결정론적 산출)=파랑, 에이전트(제안)=보라,
# 사람(승인)=앰버, 증빙(계보)=틸. 상태색(ok/watch/danger)과 역할색을
# 상태색과 역할색은 분리한다. 경보색을 장식에 쓰면 경보의 식별력이 떨어진다.
_DARK = {
    "--bg": "#06111d", "--panel": "#0a1928", "--panel2": "#0d2134",
    "--panel3": "#102941", "--line": "rgba(146,188,220,.17)",
    "--text": "#eef7ff", "--muted": "#8ea4b8",
    "--accent": "#42a9ff",            # 엔진 (결정론적 산출)
    "--agent": "#a78bfa",             # 에이전트 (제안 전용)
    "--human": "#f6bb56",             # 사람 (승인 권한)
    "--lineage": "#2dd4bf",           # 증빙 (계보·검증)
    "--good": "#44d19d", "--warn": "#f6bb56", "--bad": "#fb6472",
    "--chip": "rgba(255,255,255,.045)",
    "--on-accent": "#04111b",         # 파랑 위 잉크 (어두운 판은 검정이 선다)
    "--card-grad": "linear-gradient(150deg,#0d2134,rgba(7,20,33,.95))",
    "--shadow": "0 10px 34px rgba(0,0,0,.12)",
}
# 밝은 판은 같은 역할 체계를 종이 위로 옮긴 것이다. 의미색은 채도를 내려야
# 흰 바탕에서 읽히고, 파랑 위 잉크는 흰색이어야 선다.
_LIGHT = {
    **_DARK,
    "--bg": "#f3f7fb", "--panel": "#fff", "--panel2": "#ecf2f8",
    "--panel3": "#e1eaf3", "--line": "#d3dee8",
    "--text": "#14212e", "--muted": "#5c6f81",
    "--accent": "#1264c4", "--agent": "#6d4fd0", "--human": "#8a5a00",
    "--lineage": "#0d7d70",
    "--good": "#177a52", "--warn": "#935f00", "--bad": "#cc2f45",
    "--chip": "#ecf2f8", "--on-accent": "#fff",
    "--card-grad": "linear-gradient(150deg,#fff,#f7fafd)",
    "--shadow": "0 10px 30px rgba(20,45,70,.08)",
}


def _tokens(d: dict[str, str]) -> str:
    return "".join(f"{k}:{v};" for k, v in d.items())


# 뷰어가 테마를 직접 고르는 환경(아티팩트 등)에서는 루트에 data-theme이 찍히고,
# 그 지정이 OS 선호보다 뒤에 와야 두 방향 모두 적용된다.
_PALETTE = f"""
:root{{{_tokens(_DARK)}}}
@media (prefers-color-scheme:light){{:root{{{_tokens(_LIGHT)}}}}}
:root[data-theme="light"]{{{_tokens(_LIGHT)}}}
:root[data-theme="dark"]{{{_tokens(_DARK)}}}
"""

_CSS = _PALETTE + """
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font:13px/1.5 Inter,ui-sans-serif,-apple-system,BlinkMacSystemFont,"Segoe UI",
"Apple SD Gothic Neo","Noto Sans KR","Malgun Gothic",sans-serif}
a{color:var(--accent)}
.topbar{position:sticky;top:0;z-index:20}
header{background:var(--panel);
border-bottom:1px solid var(--line);padding:11px 20px;min-height:50px;
display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.brand{font-weight:800;font-size:15px;letter-spacing:-.01em}
.brand span{color:var(--accent)}
.hchip{background:var(--chip);border:1px solid var(--line);border-radius:8px;
padding:4px 9px;font-size:10.5px;font-weight:650;letter-spacing:.03em;
color:var(--muted)}
label.hchip{display:inline-flex;align-items:center;gap:5px}
.footchips{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px}
.asofsel,.instsel{padding:1px 5px;font-size:11px;border-radius:5px}
.instsel{max-width:26ch}
/* 화면 밝기 토글은 비상정지 버튼 왼쪽에 붙는다. 오른쪽 끝 여백을 이 버튼이
   먼저 차지하고 비상정지가 그 뒤에 온다. */
/* 언어 전환이 밝기 토글 왼쪽에 붙는다. 오른쪽 끝 여백은 둘 중 앞선 것이
   차지한다. */
#langbtn{margin-left:auto}
.theme{background:var(--chip);border:1px solid var(--line);
color:var(--muted);border-radius:8px;padding:5px 11px;font-size:11px;
font-weight:700;letter-spacing:.03em;cursor:pointer;display:inline-flex;
gap:6px;align-items:center}
.theme:hover{border-color:var(--accent);color:var(--text)}
.kill{background:transparent;border:1px solid var(--bad);
color:var(--bad);border-radius:8px;padding:5px 13px;font-size:11px;
font-weight:750;letter-spacing:.03em;cursor:pointer}
.kill.on{background:var(--bad);color:#fff}
.killbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;
padding:10px 20px;background:var(--panel);border-bottom:1px solid var(--bad);
box-shadow:inset 3px 0 0 var(--bad);font-size:11px}
.killbar[hidden]{display:none}
.killbar label{color:var(--bad);font-weight:750}
.killbar input{flex:1 1 320px;min-width:0;background:var(--bg);
color:var(--text);border:1px solid var(--line);border-radius:8px;
padding:6px 10px;font:inherit}
.killbar button{border-radius:8px;padding:6px 12px;font:inherit;cursor:pointer;
border:1px solid var(--line);background:var(--chip);color:var(--text)}
.killbar .killgo{border-color:var(--bad);background:var(--bad);color:#fff}
.killnote{color:var(--muted);flex:1 1 100%}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.layout{display:grid;grid-template-columns:224px minmax(0,1fr);
align-items:start}
nav{position:sticky;top:96px;max-height:calc(100vh - 96px);overflow-y:auto;
display:flex;flex-direction:column;gap:1px;padding:12px 10px 24px;
background:var(--bg);border-right:1px solid var(--line)}
.navgroup{color:var(--text);font-size:10.5px;font-weight:800;
letter-spacing:.08em;padding:7px 8px;margin-top:10px;cursor:pointer;
user-select:none;background:var(--panel2);border:1px solid var(--line);
border-radius:8px}
.navgroup:first-child{margin-top:0}
.navgroup::before{content:'▾ ';color:var(--accent)}
.navgroup.closed::before{content:'▸ ';color:var(--muted)}
nav button{background:transparent;border:none;color:var(--muted);
margin-left:9px;padding:6px 10px 6px 13px;cursor:pointer;font-size:12px;
text-align:left;font-weight:650;font-family:inherit;
border-left:2px solid var(--line);border-radius:0 8px 8px 0}
nav button:hover{color:var(--text);background:var(--chip);
border-left-color:var(--muted)}
nav button.on{background:var(--accent);color:var(--on-accent);
border-left-color:var(--accent);font-weight:750}
nav button[hidden]{display:none}
nav .fhide{display:none}
.navtools{display:flex;flex-direction:column;gap:6px;padding:0 2px 8px}
.navq{width:100%;background:var(--panel);color:var(--text);border:1px solid var(--line);
border-radius:8px;padding:6px 9px;font-family:inherit;font-size:11.5px}
.navq:focus{outline:none;border-color:var(--accent)}
.roles{display:flex;flex-wrap:wrap;gap:4px}
.rchip{font-size:10px;font-weight:700;letter-spacing:.03em;padding:3px 8px;border-radius:6px;
border:1px solid var(--line);color:var(--muted);cursor:pointer;user-select:none}
.rchip:hover{color:var(--text);border-color:var(--accent)}
.rchip.on{background:var(--accent);color:var(--on-accent);border-color:var(--accent)}
.navgroup.sub{margin-left:11px;margin-top:4px;font-size:10px;
background:transparent;border:none;border-left:2px solid var(--line);
border-radius:0;color:var(--muted);padding:5px 8px}
nav button.lvl2{margin-left:22px}
nav button.lvl3{margin-left:34px}
main{padding:20px;min-width:0}
@media(max-width:900px){
  .layout{grid-template-columns:1fr}
  nav{position:static;max-height:none;flex-direction:row;flex-wrap:wrap;
  border-right:none;border-bottom:1px solid var(--line)}
  .navgroup{flex:1 1 100%}
}
section{display:none}section.on{display:block}
h2{font-size:24px;line-height:1.15;letter-spacing:-.03em;margin:2px 0 6px}
.lead{color:var(--muted);font-size:12px;margin:0 0 16px;max-width:96ch}
/* 화면 설명문은 제목 옆 물음표에 접어 둔다 (helpTips). 펼친 상자는 물음표 바로 아래에 뜨고
   위쪽 여백(padding-top)이 물음표와 상자 사이를 잇는다. 닫힘은 잠깐 늦춰 물음표에서 상자로
   비스듬히 옮기는 동안 닫히지 않게 한다 */
.htipw{position:relative;display:inline-block;vertical-align:4px;margin-left:8px}
.htip{width:20px;height:20px;padding:0;border-radius:50%;border:1px solid var(--line);
background:var(--panel2);color:var(--muted);font-family:inherit;font-size:12px;font-weight:800;
line-height:18px;cursor:help}
.htip:hover,.htip:focus-visible,.htipw.open .htip{color:var(--text);border-color:var(--accent)}
.tippos{position:absolute;left:0;top:100%;padding-top:8px;z-index:60;visibility:hidden;opacity:0;
transition:opacity .12s ease .2s,visibility 0s linear .32s}
.htipw:hover .tippos,.htipw:focus-within .tippos,.htipw.open .tippos{visibility:visible;opacity:1;transition-delay:0s}
.htipw.shut .tippos{visibility:hidden;opacity:0;transition:none}
.tipbox{width:min(560px,calc(100vw - 32px));max-height:60vh;overflow:auto;background:var(--panel);
border:1px solid var(--line);border-radius:12px;padding:12px 14px;box-shadow:var(--shadow);
font-size:12px;font-weight:400;line-height:1.55;letter-spacing:0;color:var(--text);text-align:left}
.tipbox .lead{color:var(--text);margin:0 0 8px;max-width:none}
.tipbox .note{margin:0 0 8px}
.tipbox>:last-child{margin-bottom:0}
.grid{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(230px,1fr))}
.card{background:var(--card-grad);border:1px solid var(--line);
border-radius:16px;padding:15px;min-width:0;box-shadow:var(--shadow);
margin:10px 0}
.card .card{box-shadow:none;margin:0}
.card h3{margin:0 0 9px;font-size:13px;font-weight:800;letter-spacing:-.01em}
.kpi .lab{font-size:10.5px;font-weight:700;letter-spacing:.05em;
color:var(--muted)}
.kpi .val{font-size:25px;font-weight:800;letter-spacing:-.02em;margin:6px 0 3px;
font-variant-numeric:tabular-nums}
.kpi .sub{font-size:11px;color:var(--muted)}
.kpi .ln{font-size:10px;color:var(--lineage);font-weight:650;margin-top:7px}
.good{color:var(--good)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.tw{overflow:auto;border:1px solid var(--line);border-radius:11px;margin:10px 0;
max-height:912px}   /* ≈ 30행 + 머리글 (넘치면 그리드 안에서 스크롤) */
table{border-collapse:collapse;width:100%;font-size:11.5px;min-width:520px}
th{background:var(--panel2);color:var(--muted);text-align:left;padding:7px 9px;
font-weight:750;letter-spacing:.02em;border-bottom:1px solid var(--line);
white-space:nowrap;position:sticky;top:0}
td{padding:6px 9px;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:none}
tbody tr:hover td{background:rgba(66,169,255,.06)}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
tr.sub td{background:var(--panel2);font-weight:650}
.pill{display:inline-block;padding:2px 9px;border-radius:7px;font-size:10px;
font-weight:750;letter-spacing:.04em;border:1px solid var(--line);
background:var(--chip);white-space:nowrap}
.pill.good{border-color:var(--good);color:var(--good)}
.pill.warn{border-color:var(--warn);color:var(--warn)}
.pill.bad{border-color:var(--bad);color:var(--bad)}
.meta{font-size:11px;color:var(--muted);margin:6px 0}
.steps{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}
.step{background:var(--chip);border:1px solid var(--line);border-radius:10px;
padding:8px 11px;min-width:130px}
.step b{display:block;font-size:9.5px;color:var(--muted);font-weight:750;
letter-spacing:.06em}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
font-size:11px}
.bar{height:9px;background:var(--chip);border-radius:5px;overflow:hidden}
.bar i{display:block;height:100%;
background:linear-gradient(90deg,var(--accent),var(--lineage))}
.sel{background:var(--panel2);color:var(--text);border:1px solid var(--line);
border-radius:8px;padding:6px 9px;font-family:inherit;font-size:12px}
.split{display:grid;gap:12px;grid-template-columns:minmax(260px,1fr) 2.2fr}
@media(max-width:900px){.split{grid-template-columns:1fr}}
.list{max-height:520px;overflow:auto;border:1px solid var(--line);
border-radius:11px}
.list button{display:block;width:100%;text-align:left;background:transparent;
border:none;border-bottom:1px solid var(--line);color:var(--text);
padding:8px 11px;cursor:pointer;font-family:inherit;font-size:12px}
.list button:hover{background:var(--chip)}
.list button.on{background:var(--accent);color:var(--on-accent)}
.list button small{display:block;color:var(--muted);font-size:10px}
.list button.on small{color:var(--on-accent);opacity:.75}
.listsec{background:var(--panel2);border-bottom:1px solid var(--line);
padding:6px 11px;font-size:10.5px;font-weight:750;letter-spacing:.05em;
color:var(--muted)}
.flow{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:10px 0}
.node{background:var(--chip);border:1px solid var(--line);border-radius:10px;
padding:8px 11px;min-width:120px}
.node b{display:block;font-size:9.5px;color:var(--muted);font-weight:750;
letter-spacing:.05em}
.arrow{color:var(--muted)}
.note{border:1px solid rgba(66,169,255,.27);border-left:3px solid var(--accent);
background:rgba(66,169,255,.055);padding:9px 12px;border-radius:0 10px 10px 0;
font-size:11.5px;color:var(--muted);margin:12px 0}
.note.bad{border-color:rgba(251,100,114,.35);border-left-color:var(--bad);
background:rgba(251,100,114,.06);color:var(--bad)}
.note[hidden]{display:none}
footer{padding:20px;color:var(--muted);font-size:11px;
border-top:1px solid var(--line);margin-top:24px}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start;margin:10px 0}
.input{flex:1;min-width:280px;background:var(--panel);color:var(--text);
border:1px solid var(--line);border-radius:9px;padding:8px 11px;
font-family:inherit;font-size:12.5px}
.input:focus{outline:none;border-color:var(--accent)}
textarea.input{resize:vertical;line-height:1.5}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:2px 0 10px}
.chip{background:var(--chip);border:1px solid var(--line);color:var(--muted);
border-radius:8px;padding:4px 11px;font-size:11px;font-weight:600;
cursor:pointer;font-family:inherit;max-width:100%;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}
.chip:hover{color:var(--text);border-color:var(--accent)}
.chip.on{background:var(--accent);color:var(--on-accent);
border-color:var(--accent)}
.btn{background:var(--chip);border:1px solid var(--line);color:var(--text);
border-radius:8px;padding:6px 13px;font-size:12px;font-weight:650;
cursor:pointer;font-family:inherit}
.btn:hover:not(:disabled){border-color:var(--accent)}
.btn:disabled{opacity:.4;cursor:not-allowed}
.btn.primary{background:var(--accent);border-color:var(--accent);
color:var(--on-accent);font-weight:750}
.spark{width:100%;height:120px;display:block}
.blocks{display:grid;gap:12px;grid-template-columns:repeat(2,minmax(0,1fr));
margin:10px 0;align-items:start}
.blocks .blk{min-width:0;background:var(--chip);border:1px solid var(--line);
border-radius:12px;padding:12px;overflow:hidden}
.blocks .blk.viz-table,.blocks .blk.viz-kpi{grid-column:1/-1}
@media(max-width:1100px){.blocks{grid-template-columns:1fr}}
.blkhead{display:flex;gap:8px;align-items:center;font-size:12px;
font-weight:750;margin:2px 0 8px}
.aisum{display:flex;gap:9px;align-items:baseline;margin:2px 0 12px;
padding:9px 13px;border-radius:10px;font-size:12.5px;
background:var(--chip);border:1px solid var(--line)}
.aisum.good{border-left:3px solid var(--good)}
.aisum.warn{border-left:3px solid var(--warn)}
.aisum.bad{border-left:3px solid var(--bad)}
.aisum-tag{flex:none;font-size:9.5px;font-weight:800;letter-spacing:.08em;
color:var(--lineage)}
.blockhead{display:flex;align-items:center;gap:10px;width:100%;
background:transparent;border:none;color:var(--text);cursor:pointer;
font-family:inherit;font-size:13px;font-weight:750;padding:2px 0;text-align:left}
.blockhead small{margin-left:auto;color:var(--muted);font-weight:400;font-size:11px}
.bnum{background:var(--accent);color:var(--on-accent);border-radius:6px;
padding:2px 7px;font-size:11px;font-weight:750;
font-variant-numeric:tabular-nums}
/* 3선 도전 가정. 항목이 2~6줄 문단이라 그대로 나열하면 읽기 어려운 덩어리가 된다.
   접힌 줄은 한 줄로 잘라 고정하고(nowrap+말줄임) 전문은 펼쳤을 때만 흐른다. */
.asmp-sec{margin:14px 0 0}
.asmp-sec[hidden],.asmp-row[hidden]{display:none}
.asmp-hd{display:flex;gap:8px;align-items:center;padding:0 0 5px;
border-bottom:1px solid var(--line);font-size:10.5px;font-weight:800;
letter-spacing:.06em;color:var(--muted)}
.asmp-row{border-bottom:1px solid var(--line)}
.asmp-row>summary{display:flex;gap:7px;align-items:center;cursor:pointer;
padding:7px 4px;font-size:12px;list-style:none}
.asmp-row>summary::-webkit-details-marker{display:none}
.asmp-row>summary::before{content:'▸';flex:none;color:var(--muted);font-size:10px}
.asmp-row[open]>summary::before{content:'▾';color:var(--accent)}
.asmp-row>summary:hover{background:var(--chip)}
.asmp-row[open]>summary{font-weight:700}
.asmp-sum{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}
.asmp-fid{flex:none;font-size:9.5px;font-weight:750;letter-spacing:.03em;
color:var(--lineage);border:1px solid var(--line);background:var(--chip);
border-radius:6px;padding:1px 6px;font-variant-numeric:tabular-nums}
.asmp-body{padding:0 6px 13px 21px;font-size:12px;line-height:1.7;
color:var(--muted);max-width:92ch}

/* ── 화면 성격별 배치 (컨셉 시안 C01~C12 를 화면 성격에 맞춰 섞어 반영) ──
   콕핏=관제탑, 종합보고서=결재 문서, 한도관리=콘솔, 시뮬레이션=패싯 패널,
   정형 조회=질문 노트북, 검증=파이프라인, 모형 인벤토리=칸반, 위기상황=시간축,
   실행·감사추적=원장 우선. 클래스명은 i18n 게이트(I18N_CLASS)와 겹치지 않는다. */
.gate{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);
border-radius:8px;padding:4px 9px;font-size:10.5px;font-weight:700;
letter-spacing:.02em;color:var(--muted);background:var(--chip);
font-variant-numeric:tabular-nums;white-space:nowrap}
.gate::before{content:'';width:7px;height:7px;border-radius:50%;background:var(--muted)}
.gate.good{color:var(--good);border-color:var(--good)}.gate.good::before{background:var(--good)}
.gate.warn{color:var(--warn);border-color:var(--warn)}.gate.warn::before{background:var(--warn)}
.gate.bad{color:var(--bad);border-color:var(--bad)}.gate.bad::before{background:var(--bad)}
.gate.hard{background:var(--bad);color:#fff;border-color:var(--bad)}.gate.hard::before{background:#fff}
/* 관제탑 (콕핏) */
.ctl{display:grid;gap:12px;grid-template-columns:minmax(0,3fr) minmax(0,5fr) minmax(0,4fr);
align-items:start}
.lights{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 10px}
.light{display:inline-flex;align-items:center;gap:7px;padding:5px 10px;border-radius:8px;
border:1px solid var(--line);background:var(--chip);font-size:11px;font-weight:700;
letter-spacing:.02em}
.light::before{content:'';width:8px;height:8px;border-radius:50%;background:var(--muted)}
.light.good::before{background:var(--good)}.light.warn::before{background:var(--warn)}
.light.bad::before{background:var(--bad)}
.feed{display:flex;flex-direction:column;gap:6px}
.feeditem{display:grid;grid-template-columns:auto minmax(0,1fr);gap:8px;align-items:start;
padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--chip);
font-size:11.5px;line-height:1.45}
.feeditem .sev{font-size:9.5px;font-weight:800;letter-spacing:.06em;padding:2px 6px;
border-radius:5px;border:1px solid var(--line);color:var(--muted);align-self:start;
margin-top:1px}
.feeditem .sev.bad{color:var(--bad);border-color:var(--bad)}
.feeditem .sev.warn{color:var(--warn);border-color:var(--warn)}
.feeditem .sev.good{color:var(--good);border-color:var(--good)}
.feeditem .to{font-size:10px;color:var(--lineage);font-weight:650;margin-top:3px}
.gauges{display:grid;gap:8px;grid-template-columns:repeat(2,minmax(0,1fr))}
.gauges .card{margin:0;padding:10px 12px}
.ticker{display:flex;gap:22px;overflow:hidden;white-space:nowrap;padding:8px 12px;
border:1px solid var(--line);border-radius:8px;background:var(--panel2);font-size:11px;
color:var(--muted);font-variant-numeric:tabular-nums}
.ticker b{color:var(--text);font-weight:700;margin-left:6px}
.ticker .mono{color:var(--lineage)}
/* 결재 문서 (종합보고서) */
.doc{display:grid;gap:22px;grid-template-columns:184px minmax(0,1fr);align-items:start}
.dochead{display:flex;justify-content:space-between;gap:16px;align-items:flex-end;
border-bottom:2px solid var(--text);padding:0 0 12px;margin:0 0 6px}
.dochead .ttl{font-size:20px;font-weight:800;letter-spacing:-.02em;line-height:1.15}
.dochead .sub{color:var(--muted);font-size:11px;margin-top:4px}
.signoff{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1px;
background:var(--line);border:1px solid var(--line);border-radius:8px;overflow:hidden;
min-width:330px}
.signoff .cell{background:var(--panel);padding:7px 10px;font-size:11px}
.signoff .cell b{display:block;font-size:9.5px;color:var(--muted);letter-spacing:.06em;
font-weight:750}
.toc{position:sticky;top:104px;display:flex;flex-direction:column;gap:2px;
border-right:1px solid var(--line);padding-right:10px}
.toc button{display:flex;gap:8px;align-items:baseline;text-align:left;background:transparent;
border:none;border-left:2px solid transparent;color:var(--muted);padding:6px 8px;
cursor:pointer;font-family:inherit;font-size:12px;font-weight:650;border-radius:0 6px 6px 0}
.toc button:hover{color:var(--text);background:var(--chip)}
.toc button.on{color:var(--text);border-left-color:var(--accent)}
.toc button .no{font-size:11px;color:var(--muted);
min-width:14px;font-variant-numeric:tabular-nums}
.toc button .st{margin-left:auto;font-size:9.5px;font-weight:750;letter-spacing:.04em;white-space:nowrap}
.docsec{padding:14px 0 10px;border-top:1px solid var(--line)}
.docsec:first-of-type{border-top:none;padding-top:0}
.docsec .dhead{display:flex;align-items:baseline;gap:10px;margin:0 0 8px}
.docsec .dhead h3{font-size:15px;margin:0;letter-spacing:-.01em}
.docsec .dhead .no{color:var(--muted);font-size:13px;font-variant-numeric:tabular-nums}
.docsec .dhead sup{color:var(--accent);font-size:9px}
.docsec .dhead .st{margin-left:auto;font-size:10px;font-weight:750;letter-spacing:.04em}
.bul{margin:0 0 10px 18px;padding:0;font-size:12.5px;line-height:1.6}
.bul li{margin:0 0 3px}
.bul li.links{list-style:none;margin-left:-18px;display:flex;gap:12px;flex-wrap:wrap;
font-size:11.5px}
.figs{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(380px,1fr))}
.figs .card{margin:0}
.figs .wide{grid-column:1/-1}
.figcap{font-size:10.5px;color:var(--muted);margin:6px 0 0;
font-variant-numeric:tabular-nums}
.footnotes{border-top:1px solid var(--line);padding:12px 0 0;margin:14px 0 0;
font-size:10.5px;color:var(--muted);line-height:1.6;columns:2;column-gap:28px}
.footnotes div{break-inside:avoid;margin:0 0 4px}
.footnotes .no{color:var(--accent);font-weight:700;margin-right:5px}
.bullet{display:grid;grid-template-columns:minmax(120px,.9fr) minmax(0,2fr) auto;gap:10px;
align-items:center;padding:6px 0;border-bottom:1px solid var(--line);font-size:11.5px}
.bullet:last-child{border-bottom:none}
.bullet .bl{font-weight:650}
.bullet .bl small{display:block;color:var(--muted);font-weight:400;font-size:10.5px}
.bullet .bv{font-variant-numeric:tabular-nums;text-align:right;min-width:9ch;font-weight:700}
.bullet svg{display:block;width:100%;height:26px}
/* 추이 행 (KRI 12개월 스파크) */
.trow{display:grid;grid-template-columns:minmax(120px,.9fr) minmax(0,2fr) auto;gap:10px;
align-items:center;padding:6px 0;border-bottom:1px solid var(--line);font-size:11.5px}
.trow:last-of-type{border-bottom:none}
.trow .tl{font-weight:650;min-width:0}
.trow .tl small{display:block;color:var(--muted);font-weight:400;font-size:10.5px;white-space:nowrap;
overflow:hidden;text-overflow:ellipsis}
.trow .tv{font-variant-numeric:tabular-nums;text-align:right;min-width:9ch;font-weight:700}
.trow .tv small{display:block;font-weight:600;font-size:10px}
/* 항목이 적은 차트: 폭을 줄인 도표 + 값 표 */
.chartrow{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-start}
.chartrow>.cbox{min-width:0;max-width:100%}
.chartrow>.tw{flex:1 1 200px;margin:0}
.agrid{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));margin:0 0 10px}
.agrid .card{margin:0}
.gsplit{position:absolute;top:0;bottom:0;width:12px;margin-left:-6px;cursor:col-resize;z-index:2;
touch-action:none;user-select:none}
.gsplit::after{content:'';position:absolute;left:5px;top:50%;height:40px;width:2px;margin-top:-20px;
background:var(--line);border-radius:1px}
.gsplit:hover::after,.gsplit:active::after{background:var(--accent)}
.gsplit[hidden]{display:none}
/* 통계 타일 (항목 넷 이하) */
.stats{display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));margin:6px 0 2px}
.stat{background:var(--chip);border:1px solid var(--line);border-radius:8px;padding:9px 11px;min-width:0}
.stat .sl{font-size:10.5px;color:var(--muted);font-weight:650;letter-spacing:.02em;white-space:nowrap;
overflow:hidden;text-overflow:ellipsis}
.stat .sv{font-size:19px;font-weight:700;letter-spacing:-.01em;margin:3px 0 6px;
font-variant-numeric:tabular-nums}
.stat .sv.bad{color:var(--bad)}.stat .sv.warn{color:var(--warn)}.stat .sv.good{color:var(--good)}
.stat .bar{height:6px}
.stat .ss{font-size:10.5px;color:var(--muted);margin-top:5px;font-variant-numeric:tabular-nums}
.stat .pill{margin:0;max-width:100%;white-space:normal}
.kstats .stat .sl{white-space:normal;overflow:visible;line-height:1.35;min-height:2.7em}
.lkrow{display:grid;grid-template-columns:minmax(0,1fr) 14px minmax(0,1fr) auto;gap:8px;align-items:center;
  padding:7px 0;border-bottom:1px solid var(--line)}
.lkrow:last-of-type{border-bottom:0}
.lkrow b{display:block;font-size:12px;font-weight:650}
.lkrow small{display:block;font-size:10px;color:var(--muted)}
.lkarrow{color:var(--muted);text-align:center}
.lkv{display:flex;gap:6px;align-items:center;justify-content:flex-end;white-space:nowrap;font-size:11.5px}
@media(max-width:620px){.lkrow{grid-template-columns:minmax(0,1fr)}.lkarrow{display:none}.lkv{justify-content:flex-start}}
/* 100% 누적 띠 */
.strips .srow{display:grid;grid-template-columns:minmax(80px,140px) minmax(0,1fr) auto;gap:10px;
align-items:center;padding:5px 0;font-size:11.5px}
.sbar{display:flex;height:14px;border-radius:5px;overflow:hidden;background:var(--chip)}
.sbar i{display:block;height:100%;min-width:1px}
.slegend{display:flex;flex-wrap:wrap;gap:4px 16px;margin-top:6px;font-size:11px;color:var(--muted)}
.slegend .sw{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px;
vertical-align:-1px}
/* 콘솔 (한도관리) */
.console{display:grid;gap:12px;grid-template-columns:minmax(0,1fr) minmax(300px,380px);
align-items:start}
@media(max-width:1100px){.console{grid-template-columns:1fr}}
.cbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0 0 8px;font-size:11px;
color:var(--muted)}
.cbar .keys{margin-left:auto;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
font-size:10px}
.cbar .keys kbd{border:1px solid var(--line);border-radius:4px;padding:0 5px;margin:0 2px}
.cgrid table{font-size:11px;min-width:0}
.cgrid td,.cgrid th{padding:3px 8px;white-space:nowrap}
.cgrid tbody tr{cursor:pointer}
.cgrid tbody tr.on td{background:color-mix(in srgb,var(--accent) 14%,transparent)}
.cgrid tr.bad td{background:color-mix(in srgb,var(--bad) 9%,transparent)}
.cgrid tr.warn td{background:color-mix(in srgb,var(--warn) 9%,transparent)}
.ubar{display:inline-block;width:150px;height:10px;vertical-align:middle;position:relative;
background:var(--chip);border-radius:2px;overflow:hidden}
.ubar i{position:absolute;left:0;top:0;bottom:0;background:var(--accent)}
.ubar i.warn{background:var(--warn)}.ubar i.bad{background:var(--bad)}
.ubar em{position:absolute;top:0;bottom:0;width:1px;background:var(--text);opacity:.55}
.ubar em.soft{opacity:.25}
.drawer{position:sticky;top:104px}
.drawer .card{margin:0 0 10px}
.drawer .big{font-size:22px;font-weight:800;letter-spacing:-.02em;
font-variant-numeric:tabular-nums}
.kv{display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 12px;font-size:11.5px;margin:6px 0}
.kv b{color:var(--muted);font-weight:650;white-space:nowrap}
.hm{display:grid;gap:3px;font-size:11px;font-variant-numeric:tabular-nums}
.hm .hc{padding:5px 6px;border-radius:4px;text-align:center;background:var(--chip)}
.hm .hh{color:var(--muted);font-size:10px;font-weight:700;text-align:center;padding:2px}
.hm .hr{color:var(--muted);font-size:10.5px;font-weight:650;padding:5px 4px}
/* 패싯 패널 (시뮬레이션) */
.facets{display:grid;gap:12px;grid-template-columns:minmax(0,1fr) minmax(300px,360px);
align-items:start}
@media(max-width:1100px){.facets{grid-template-columns:1fr}}
.facets>.facet{grid-column:2;grid-row:1;position:sticky;top:104px}
.facets>.fmain{grid-column:1;grid-row:1;min-width:0}
@media(max-width:1100px){.facets>.facet,.facets>.fmain{grid-column:1;grid-row:auto;position:static}}
.facet .card{margin:0 0 10px}
.facet .card h3{font-size:11px;letter-spacing:.05em;color:var(--muted)}
/* 질문 노트북 (정형 조회) */
.nb{display:grid;gap:18px;grid-template-columns:minmax(0,1fr) 240px;align-items:start}
@media(max-width:1100px){.nb{grid-template-columns:1fr}}
.nb .rail{position:sticky;top:104px;font-size:11.5px}
.nb .rail .card{margin:0 0 10px}
.cell{border-left:3px solid var(--line);padding:4px 0 6px 16px;margin:0 0 18px}
.cell.on{border-left-color:var(--accent)}
.cell .q{font-size:16px;font-weight:750;letter-spacing:-.01em;margin:0 0 6px}
.cell .q .no{color:var(--muted);font-weight:600;margin-right:8px;font-size:12px}
.cell .ans{font-size:13px;line-height:1.6;margin:8px 0}
.cell .card{margin:8px 0}
.qbox{display:flex;gap:8px;align-items:center;background:var(--panel);
border:1px solid var(--line);border-radius:12px;padding:8px 10px 8px 14px;margin:0 0 16px}
.qbox .input{border:none;background:transparent;font-size:15px;flex:1}
.qbox .input:focus{outline:none}
/* 파이프라인 (검증) */
.stepper{display:grid;gap:6px;grid-template-columns:repeat(7,minmax(0,1fr));margin:0 0 12px}
.stage{border:1px solid var(--line);border-radius:6px;padding:8px 10px;background:var(--chip);
font-size:11px;min-width:0}
.stage b{display:block;font-size:9.5px;color:var(--muted);letter-spacing:.06em;font-weight:750}
.stage .n{display:block;font-weight:750;margin:3px 0 2px;white-space:nowrap;overflow:hidden;
text-overflow:ellipsis}
.stage .st{font-size:10px;font-weight:700}
.stage.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}
.stage.bad{border-color:var(--bad)}.stage.warn{border-color:var(--warn)}
.waffle{display:grid;grid-template-columns:repeat(10,15px);gap:3px;margin:8px 0}
.waffle i{display:block;width:15px;height:15px;border-radius:3px;background:var(--good)}
.waffle i.warn{background:var(--warn)}
.waffle i.bad{background:var(--bad);box-shadow:0 0 0 2px var(--bad)}
.dag{display:grid;grid-template-columns:minmax(0,1fr) auto minmax(0,1fr) auto minmax(0,1fr);
gap:10px;align-items:center;margin:10px 0}
.dag .col{display:flex;flex-direction:column;gap:6px}
.dag .dn{border:1px solid var(--line);border-radius:6px;padding:6px 9px;background:var(--chip);
font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11px}
.dag .dn small{display:block;font-family:inherit;color:var(--muted);font-size:10px}
.dag .dn.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}
.dag .dn.bad{border-color:var(--bad)}
.dag .edge{color:var(--muted);font-size:14px}
/* 칸반 (모형 인벤토리) */
.kanban{display:grid;gap:10px;grid-template-columns:repeat(5,minmax(0,1fr));align-items:start;
margin:10px 0}
.kcol.wide{grid-column:span 2}
.kcol.wide .kgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}
.kcol.wide .kgrid .kcard{margin:0}
@media(max-width:1100px){.kanban{grid-template-columns:repeat(2,minmax(0,1fr))}}
.kcol{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:8px}
.kcol .kh{display:flex;justify-content:space-between;font-size:11px;font-weight:750;
letter-spacing:.03em;color:var(--muted);padding:2px 4px 8px}
.kcard{border:1px solid var(--line);border-radius:8px;padding:8px 10px;background:var(--panel);
margin:0 0 6px;cursor:pointer;font-size:11.5px}
.kcard:hover{border-color:var(--muted)}
.kcard.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}
.kcard .kid{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10.5px;
color:var(--lineage);font-weight:700}
.kcard .kn{font-weight:650;margin:2px 0}
.kcard .km{color:var(--muted);font-size:10.5px}
.kempty{color:var(--muted);font-size:11px;padding:8px 4px;text-align:center}
.kb2{display:grid;gap:12px;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);align-items:start}
@media(max-width:1100px){.kb2{grid-template-columns:1fr}}
/* 원장 우선 (실행·감사추적) */
.ledger{display:grid;gap:12px;grid-template-columns:200px minmax(0,1fr) minmax(280px,320px);
align-items:start}
@media(max-width:1100px){.ledger{grid-template-columns:1fr}}
.ltree{display:flex;flex-direction:column;gap:2px;position:sticky;top:104px}
.ltree button{display:flex;justify-content:space-between;gap:8px;text-align:left;
background:transparent;border:1px solid transparent;color:var(--muted);padding:6px 9px;
cursor:pointer;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11px;
border-radius:6px}
.ltree button:hover{color:var(--text);background:var(--chip)}
.ltree button.on{color:var(--text);border-color:var(--accent);background:var(--chip)}
.ltree button small{color:var(--muted);font-variant-numeric:tabular-nums}
.sheet table{font-size:11px}
.sheet td,.sheet th{padding:4px 8px}
.sheet td.rn{color:var(--muted);text-align:right;font-variant-numeric:tabular-nums;width:3ch}
.sheet tbody tr{cursor:pointer}
.sheet tbody tr.on td{background:color-mix(in srgb,var(--accent) 14%,transparent)}
.sheet .ib{display:inline-block;height:8px;background:var(--accent);opacity:.5;
vertical-align:middle;margin-right:6px;border-radius:1px}
.prov{position:sticky;top:104px}
.prov .card{margin:0 0 10px}
.chain{display:flex;flex-direction:column;gap:0;margin:6px 0}
.chain .pnode{border:1px solid var(--line);border-radius:6px;padding:6px 9px;background:var(--chip);
font-size:11px}
.chain .pnode b{display:block;font-size:9.5px;color:var(--muted);letter-spacing:.05em;font-weight:750}
.chain .pnode .mono{color:var(--lineage)}
.chain .plink{width:2px;height:12px;background:var(--line);margin-left:16px}
/* 시간축 레인 */
.lanes svg{display:block;width:100%;height:auto}
/* 세계 지구본 히트맵 (기후 개요). 왼쪽 지구본, 오른쪽 패널 */
.geo2{display:grid;gap:12px;grid-template-columns:minmax(0,1.1fr) minmax(300px,1fr);align-items:start;margin:0 0 10px}
.geo2>.card{margin:0}
@media(max-width:1100px){.geo2{grid-template-columns:1fr}}
.gpanel{display:flex;flex-direction:column;gap:12px}
.gpanel .card{margin:0}
.globe{position:relative}
.globe .gtb{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0}
.globe .seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.globe .seg button{border:none;background:transparent;color:var(--muted);padding:5px 11px;font-size:12px;cursor:pointer}
.globe .seg button.on{background:var(--accent);color:#fff}
.globe .stage{position:relative;border-radius:14px;overflow:hidden;
background:radial-gradient(circle at 50% 45%,color-mix(in srgb,var(--accent) 10%,var(--panel2)),var(--panel2) 62%);
border:1px solid var(--line)}
.globe canvas{display:block;width:100%;height:auto;cursor:grab;touch-action:none;user-select:none}
.globe canvas:active{cursor:grabbing}
.globe .readout{position:absolute;left:10px;bottom:10px;right:10px;font-size:11px;line-height:1.5;
padding:6px 10px;border-radius:8px;background:color-mix(in srgb,var(--panel) 82%,transparent);
backdrop-filter:blur(3px);font-variant-numeric:tabular-nums;pointer-events:none;
display:flex;flex-wrap:wrap;gap:2px 12px;align-items:baseline}
.globe .readout b{font-size:12px}
.globe.flat .readout{position:static;background:transparent;backdrop-filter:none;padding:6px 4px 2px}
.globe .readout i{font-style:normal;color:var(--muted);margin-right:3px}
.globe .gl{margin:10px 0 0;font-size:11px;color:var(--muted);font-variant-numeric:tabular-nums}
.globe .gl .ghead{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:0 0 6px}
.globe .gl .ghead b{color:var(--text);font-size:12px}
.globe .gl .bar{height:9px;border-radius:5px;border:1px solid var(--line)}
.globe .gl .ticks{display:flex;justify-content:space-between;margin:3px 0 0}
.globe .gl .src{margin:6px 0 0;line-height:1.45}
.lgd{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:11px;color:var(--muted);margin:2px 0 0}
.lgd i{display:inline-block;width:10px;height:3px;border-radius:2px;margin:0 5px 3px 0;vertical-align:middle}
/* 메뉴 구조 설정 */
nav .uhide{display:none}
.navedit .nrow{display:flex;gap:6px;align-items:center;padding:3px 0;border-bottom:1px solid var(--line)}
.navedit .nlab{flex:1;font-size:12px}
.navedit .nlab.grp{font-weight:700}
.navedit .nlab.off{opacity:.45;text-decoration:line-through}
.navedit .btn{padding:2px 8px;font-size:11px}
.navedit .btn:disabled{opacity:.35}
/* 규정 인덱스 */
.regidx{display:grid;gap:12px;grid-template-columns:minmax(220px,260px) minmax(0,1fr);align-items:start}
@media(max-width:1100px){.regidx{grid-template-columns:1fr}}
.regtree{position:sticky;top:104px;display:flex;flex-direction:column;gap:2px}
.regtree button{display:flex;gap:8px;align-items:baseline;text-align:left;background:transparent;
border:none;border-left:2px solid var(--line);color:var(--muted);padding:5px 9px;cursor:pointer;
font-family:inherit;font-size:11.5px}
.regtree button:hover{color:var(--text);background:var(--chip)}
.regtree button.on{color:var(--text);border-left-color:var(--accent)}
.regtree button .cnt{margin-left:auto;font-variant-numeric:tabular-nums;font-size:10.5px}

/* AI 관제 데스크. 모노 라벨·촘촘한 격자·살아 움직이는 패널. 값은 전부 원장이고 움직임은 표현이다. */
.desk{display:grid;gap:10px;grid-template-columns:repeat(12,minmax(0,1fr))}
.desk>.card{margin:0;min-width:0}
.desk .c3{grid-column:span 3}.desk .c4{grid-column:span 4}.desk .c5{grid-column:span 5}
.desk .c6{grid-column:span 6}.desk .c7{grid-column:span 7}.desk .c8{grid-column:span 8}.desk .c12{grid-column:span 12}
@media(max-width:1100px){.desk .c3{grid-column:span 6}.desk .c4,.desk .c5,.desk .c6,.desk .c7,.desk .c8{grid-column:span 12}}
@media(max-width:700px){.desk .c3{grid-column:span 12}}
.dk-lab{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:9.5px;letter-spacing:.09em;
text-transform:uppercase;color:var(--muted);display:flex;justify-content:space-between;gap:8px;margin:0 0 6px}
.dk-lab b{color:var(--text);font-weight:750}
.dk-val{font-size:26px;font-weight:800;letter-spacing:-.02em;font-variant-numeric:tabular-nums;line-height:1.1}
.dk-sub{font-size:10.5px;color:var(--muted);margin-top:4px;font-variant-numeric:tabular-nums}
.dk-live{display:inline-flex;align-items:center;gap:6px;background:var(--good);color:#04111b;border-radius:7px;
padding:3px 9px;font-size:10px;font-weight:800;letter-spacing:.08em}
.dk-live::before{content:'';width:7px;height:7px;border-radius:50%;background:#04111b;animation:dkblink 1.2s infinite}
@keyframes dkblink{50%{opacity:.25}}
.dk-seg{display:flex;gap:3px;margin-top:8px}
.dk-seg i{flex:1;height:8px;border-radius:2px;background:var(--chip)}
.dk-seg i.on{background:var(--good)}.dk-seg i.warn{background:var(--warn)}.dk-seg i.bad{background:var(--bad)}
.dk-canvas{display:block;width:100%;height:auto}
.dk-log{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10.5px;line-height:1.55;
height:250px;overflow:hidden;position:relative}
.dk-log.short{height:152px}
.dk-log .row{display:grid;grid-template-columns:44px 52px minmax(0,1fr);gap:8px;padding:1px 0;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis;opacity:.8}
.dk-log .row.new{opacity:1;color:var(--text);background:color-mix(in srgb,var(--accent) 12%,transparent);border-radius:4px}
.dk-log .row .t{color:var(--muted)}.dk-log .row .a{color:var(--accent);font-weight:700}
.dk-log .row.gate-bad .a{color:var(--bad)}.dk-log .row.gate-ok .a{color:var(--good)}
.dk-stats{display:grid;grid-template-columns:auto auto;gap:3px 14px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
font-size:10.5px;align-content:start}
.dk-stats span{color:var(--muted);letter-spacing:.05em;text-transform:uppercase;font-size:9.5px}
.dk-stats b{text-align:right;font-variant-numeric:tabular-nums;font-weight:750}
.dk-two{display:grid;grid-template-columns:168px minmax(0,1fr);gap:12px;align-items:start}
.dk-stats b.dk-wide{grid-column:1/-1;text-align:left;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
@media(max-width:700px){.dk-two{grid-template-columns:1fr}}
.dk-agents{display:flex;gap:8px;overflow-x:auto;padding:4px 2px 8px;scroll-behavior:smooth}
.dk-agent{flex:0 0 96px;border:1px solid var(--line);border-radius:10px;padding:8px 6px;text-align:center;
background:var(--chip);transition:transform .25s,border-color .25s,box-shadow .25s}
.dk-agent.on{border-color:var(--accent);transform:translateY(-3px);box-shadow:0 6px 18px color-mix(in srgb,var(--accent) 30%,transparent)}
.dk-agent .av{width:40px;height:40px;border-radius:50%;margin:0 auto 6px;display:flex;align-items:center;justify-content:center;
font-weight:800;font-size:12px;color:#04111b;letter-spacing:.02em}
.dk-agent .nm{font-size:10px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dk-agent .rl{font-size:9px;color:var(--muted);letter-spacing:.06em;text-transform:uppercase;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dk-agent .tier{font-size:9px;font-weight:800;margin-top:3px}
.dk-agent .tier.bad{color:var(--bad)}.dk-agent .tier.warn{color:var(--warn)}.dk-agent .tier.good{color:var(--good)}
.dk-legend{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:10px;color:var(--muted);margin-top:4px}
.dk-legend i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px;vertical-align:-1px}
.dk-legend .dk-hint{margin-left:auto;font-style:italic}
/* ── 좁은 화면 (폰·작은 태블릿) ──
   격자·플렉스 항목의 자동 최소폭(min-width:auto)이 표·SVG 의 내용 폭으로 커져 페이지가
   옆으로 넘쳤다. 좁은 폭에서는 0 으로 두고, 옆으로 긴 것은 카드 안에서 굴린다. */
.navbtn{display:none}
.cgrid{overflow:auto}
@media(max-width:900px){
  main *{min-width:0}
  table{min-width:520px}     /* 표는 줄이지 않고 .tw·카드 안에서 옆으로 굴린다 */
  .navbtn{display:inline-flex}
  nav{display:none;position:static;max-height:none;border-right:none;
  border-bottom:1px solid var(--line);flex-direction:column}
  body.navopen nav{display:flex}
  .ctl{grid-template-columns:1fr}
  .doc{grid-template-columns:1fr;gap:12px}
  .toc{position:static;flex-direction:row;flex-wrap:wrap;gap:4px;border-right:none;padding:0}
  .toc button{border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:11px}
  .toc button.on{border-color:var(--accent)}
  .toc button .st{margin-left:6px}
  .dochead{flex-direction:column;align-items:stretch}
  .signoff{min-width:0}
}
@media(max-width:760px){
  .figs,.agrid{grid-template-columns:1fr !important}
  .chartrow>.cbox{flex-basis:100% !important}
}
@media(max-width:700px){
  .topbar{position:static}
  header{padding:8px 12px;gap:8px}
  .brand{font-size:13px}
  .instsel{max-width:38vw}
  #langbtn{margin-left:0}
  main{padding:12px;overflow-wrap:anywhere}
  h2{font-size:19px}
  .card{padding:12px;overflow-x:auto;border-radius:12px}
  .bullet,.trow{grid-template-columns:minmax(0,1fr) auto;gap:4px 10px}
  .bullet svg,.bullet .ubar,.trow>div{grid-column:1/-1;width:100%}
  .stepper{grid-template-columns:repeat(2,minmax(0,1fr))}
  .dag{grid-template-columns:1fr}.dag .edge{display:none}
  .kanban{grid-template-columns:1fr}.kcol.wide{grid-column:auto}
  .qbox{flex-wrap:wrap}.qbox .input,.toolbar .input{min-width:0}
  .gauges{grid-template-columns:repeat(2,minmax(0,1fr))}
  .stats{grid-template-columns:repeat(auto-fit,minmax(140px,1fr))}
  footer{padding:14px 12px}
}
"""

_JS = r"""
/* 실린 산출은 (기관, 기준일) 두 축이다. INSTS 가 기관코드 → 기준일 → 실행이고
   RUNS 는 **선택된 기관의** 기준일 축이다. 기관을 바꾸면 RUNS 가 그 기관의
   축으로 통째로 바뀐다. 두 선택기 모두 미리 산출해 실은 실행 사이를 오갈
   뿐이며 화면은 새 산출을 만들지 못한다. */
let RUNS = window.__RYNTA_RUNS__;
/* 원장 값 비교. 공개 영문 빌드는 원장 값을 영어로 옮겨 싣고 그 사전을 __DV__ 로 준다.
   화면의 판정(상태·등급 문자열 비교)은 원문과 옮긴 값 어느 쪽이든 맞아야 한다. */
const DV=window.__DV__||{};
/* '=원문' 키는 문자열 전체가 그 값일 때만 쓰는 번역이다. 등급 값 '중' 은 Medium 인데 조합 문자열의
   '10건 중 3건' 은 of 라서, 같은 낱말에 두 번역이 필요하다. 전체 일치 번역이 있으면 그것이 먼저다. */
function dvExact(s){const t=DV['='+s];return t!==undefined&&dvOk(s)?t:undefined}
function eqv(v,ko){return v===ko||(DV['='+ko]!==undefined&&v===DV['='+ko])||(DV[ko]!==undefined&&v===DV[ko])}
function hasv(v,ko){const t=String(v==null?'':v);return t.indexOf(ko)>=0||(DV[ko]!==undefined&&t.indexOf(DV[ko])>=0)}
/* 공개 영문 빌드의 마지막 안전망. 화면 코드가 rawEl·템플릿 문자열로 직접 박은 한글(KPI 라벨·
   요약 리본·값 서식)은 el() 의 i18n 게이트를 지나지 않는다. 화면이 그려진 뒤 텍스트 노드를 훑어
   export_en 과 같은 규칙(사전 전체 일치 → 숫자 틀 → 'X 1건당 1행' 입도 설명 → 낱말 사전 → 숫자+단위·제N조,
   수가 1이면 단수형 1 row; 하나라도 모르면 원문)으로 옮긴다. 사전이 비어 있으면(국문 빌드) 아무것도 하지 않는다. */
const DV_ON=Object.keys(DV).length>0;
const DV_UNIT={'건':'','종':' types','장':' tables','행':' rows','열':' columns','칸':' cells','쌍':' pairs','구간':' buckets','개':'','명':' people','년':' years','월':'','일':' days','개월':' months','분기':' quarters','회':' times','차':'','호':'','단계':' stages','등급':' grades','층':' layers','곳':'','배':'x','인':' persons','개사':' firms','개국':' countries','좌':' accounts','매':'','점':' points','원':' KRW','억원':'00m KRW','억':'00m','조원':'tn KRW','조':'tn','만원':'0k KRW','만':'0k','천만원':'0m KRW','천만':'0m','천원':'k KRW','천':'k','백만원':'m KRW','백만':'m','십억원':'bn KRW','십억':'bn'};
const DV_LAW={'조':'Article','항':'Paragraph','편':'Part','절':'Section','호':'Item','관':'Subsection','장':'Chapter'};
const DV_SPLIT=/((?:[·;:()\[\]{}\/+×→←↔≥≤=<>|~%&"'*#@!?…、。_\n\t]|,(?!\d)|(?<!\d),)+|\s*-\s+|\s+-\s*|(?<=[가-힣])-|-(?=[가-힣]))/;
const DV_END=/(다\.|다$|이다|한다|없다|않는다|된다|있다|였다|합니다|니다)/,DV_PART=/[가-힣][은는이가을를에로]\s+[가-힣]/;
const DV_UNIT_RE=/^([\d,.]+)(건|종|장|행|열|칸|쌍|구간|개|명|년|월|일|개월|분기|회|차|호|단계|등급|층|곳|배|인|개사|개국|좌|매|점|원|억원|억|조원|조|만원|만|천만원|천만|천원|천|백만원|백만|십억원|십억)$/;
const DVU=new Set(window.__DVU__||[]);
function dvKR(){return !!(D&&D.meta&&String(D.meta.institution_code||'').startsWith('KR'))}
/* 국내 기관을 보는 동안은 원장 값을 건드리지 않는다: 화면 문자열 목록(DVU)에 있는 키만 바꾼다 */
function dvOk(k){return !dvKR()||DVU.has(k)}
/* 억은 1e8 이라 영어 자릿수로 옮기면 '975억원' 이 '97500m KRW' 가 된다. 십억(bn)으로 바꿔 적는다. */
function dvUnit(n,k){if(k==='억원'||k==='억'){const v=Number(n.replace(/,/g,''))/10;if(isFinite(v))return v.toLocaleString('en-US',{maximumFractionDigits:2})+(k==='억원'?'bn KRW':'bn')}return n+DV_UNIT[k]}
const DV_SG={rows:'row',columns:'column',types:'type',tables:'table',cells:'cell',pairs:'pair',buckets:'bucket',people:'person',months:'month',quarters:'quarter',times:'time',stages:'stage',grades:'grade',layers:'layer',persons:'person',firms:'firm',countries:'country',accounts:'account',points:'point',days:'day',years:'year',checks:'check',codes:'code',models:'model',domains:'domain',frameworks:'framework',indicators:'indicator',deviations:'deviation',exceptions:'exception',breaches:'breach',warnings:'warning',limits:'limit',scenarios:'scenario',forms:'form',axes:'axis'};
function dvSing(t){return t.replace(/(^|[^\d.,])1 ([a-z]+)\b/g,(m,p,w)=>DV_SG[w]?p+'1 '+DV_SG[w]:m)}
const DV_GRAIN=/^(.+?)\s+(?:1(?:건|개|명)당\s+)?1행$/;
function dvWord(w){if(DV[w]!==undefined&&dvOk(w))return DV[w];let u=DV_UNIT_RE.exec(w);if(u)return dvUnit(u[1],u[2]);
  u=/^제(\d+)(조|항|편|절|호|관|장)(?:의(\d+))?$/.exec(w);if(u)return DV_LAW[u[2]]+' '+u[1]+(u[3]?'-'+u[3]:'');
  u=/^([가-힣A-Za-z0-9]+)(의|와|과)$/.exec(w);if(u&&DV[u[1]]!==undefined&&dvOk(u[1]))return DV[u[1]]+(u[2]==='의'?'':' and');return null}
function dvSeg(seg){{const x=dvExact(seg);if(x!==undefined)return x}if(DV[seg]!==undefined&&dvOk(seg))return DV[seg];{const fm=dvFamily(seg);if(fm!==null)return fm}const words=seg.split(' '),out=[];let i=0;
  while(i<words.length){let hit=null;
    for(let j=words.length;j>i;j--){const ph=words.slice(i,j).join(' ');if(DV[ph]!==undefined&&dvOk(ph)){hit=DV[ph];i=j;break}}
    if(hit===null){const w=words[i];if(HANGUL.test(w)){hit=dvWord(w);if(hit===null)return null}else hit=w;i++}
    out.push(hit)}
  return out.join(' ')}
const DVF=window.__DVF__||{},DV_NUM=/[\d][\d,.\-%]*/g;
function dvFamily(s){const nums=s.match(DV_NUM);if(!nums)return null;const key=s.replace(DV_NUM,'#'),en=DVF[key];if(en===undefined||!dvOk(key))return null;
  let i=0;return en.replace(/#(\d)?/g,(m,d)=>d&&+d<=nums.length?nums[+d-1]:(i<nums.length?nums[i++]:'#'))}
function dvText(s){const t=dvText0(s);return t===null?null:dvSing(t).replace(/,,/g,',')}
/* 원장 입도 설명('대출 계약 1건당 1행')은 영어 어순이 반대다: 1 row per loan contract */
function dvText0(s){if(!HANGUL.test(s))return s;{const x=dvExact(s);if(x!==undefined)return x}if(DV[s]!==undefined&&dvOk(s))return DV[s];const fm=dvFamily(s);if(fm!==null)return fm;{const gm=DV_GRAIN.exec(s);if(gm&&HANGUL.test(gm[1])){const g=dvText(gm[1]);if(g!==null)return '1 row per '+g.replace(/^([A-Z])(?=[a-z])/,c=>c.toLowerCase())}}if(DV_END.test(s)||DV_PART.test(s))return null;
  const parts=s.split(DV_SPLIT),out=[];
  for(const p of parts){if(p===undefined||p==='')continue;
    if(HANGUL.test(p)){const core=p.trim(),t=dvSeg(core);if(t===null)return null;
      out.push(p.slice(0,p.length-p.trimStart().length)+t+p.slice(p.trimEnd().length))}
    else out.push(p)}
  return out.join('').replace(/ {2,}/g,' ')}
function dvActive(){return DV_ON&&LANG==='en'}
const DV_ATTRS=['title','placeholder','aria-label'];
function dvAttrs(el){if(!el||el.nodeType!==1)return;const els=[el,...el.querySelectorAll('[title],[placeholder],[aria-label]')];
  els.forEach(e=>DV_ATTRS.forEach(a=>{const v=e.getAttribute(a);if(v&&HANGUL.test(v)){const t=dvText(v.trim());if(t!==null&&t!==v)e.setAttribute(a,t)}}))}
function translateDom(root){if(!dvActive()||!root)return;
  const tw=document.createTreeWalker(root,NodeFilter.SHOW_TEXT),nodes=[];let n;
  while((n=tw.nextNode())){if(HANGUL.test(n.data)&&n.parentNode&&!/^(SCRIPT|STYLE)$/.test(n.parentNode.tagName))nodes.push(n)}
  nodes.forEach(nd=>{const v=nd.data,core=v.trim(),t=dvText(core);
    if(t!==null&&t!==core)nd.data=v.slice(0,v.length-v.trimStart().length)+t+v.slice(v.trimEnd().length)});
  dvAttrs(root)}
const INSTS = window.__RYNTA_INSTS__ || {};
let D = window.__RYNTA__;               /* 활성 실행 (기준일 전환 시 재지정) */
const $ = (s,r=document)=>r.querySelector(s);

/* ---- 화면 언어 -----------------------------------------------------------
   기본은 영어다. 사용자가 고르면 그 선택이 이기고 localStorage 에 남는다.
   조회는 한국어 원문 → 영문이다. 화면 소스에 이미 한국어가 적혀 있고 그
   문자열이 그대로 키 노릇을 하므로, 문자열마다 키를 새로 다는 대신 원문으로
   찾는다. 등록되지 않은 문자열은 한국어로 떨어진다. 조용히 떨어지면 누락을
   못 보므로 개발 모드(주소에 ?i18n=debug)에서는 표시를 감싼다. */
const I18N = window.__RYNTA_I18N__ || {map:{},default:'en',langs:['en','ko'],
                                       storage_key:'rynta-lang',debug:false};
const I18N_DEBUG = I18N.debug ||
  (typeof location!=='undefined' && /[?&]i18n=debug/.test(location.search));
/* 누락 문자열은 버리지 않고 모은다. 브라우저 검사가 이 목록으로 화면별
   번역률을 잰다. 사람이 눈으로 세면 빠뜨린다. */
const I18N_MISS = [];
/* 찾은 문자열도 센다. 누락 수만 보면 "몇 건 남았다"는 알아도 "몇 %를 옮겼다"는
   모른다. 화면별 번역률은 두 수가 다 있어야 나온다. */
const I18N_HIT = [];
const HANGUL = /[가-힣]/;
let LANG = I18N.default || 'en';
function T(s){
  if(s==null)return s;
  const k=String(s);
  if(LANG==='ko')return k;
  if(!HANGUL.test(k))return k;          /* 한글이 없으면 옮길 것이 없다 */
  const hit=I18N.map[k];
  if(hit!==undefined){
    if(I18N_HIT.indexOf(k)<0)I18N_HIT.push(k);
    return hit;
  }
  if(I18N_MISS.indexOf(k)<0)I18N_MISS.push(k);
  return I18N_DEBUG?('⟦'+k+'⟧'):k;
}
/* 두 조각을 잇는 자리. '지문 abc' 처럼 라벨과 원장 값이 붙는 문자열은
   통째로 카탈로그에 넣을 수 없다(값이 매번 다르다). 라벨만 옮긴다. */
function TP(label,value){return T(label)+' '+value}
/* 건수 표기. 한국어는 단위를 숫자에 붙이고(30건), 영문은 띄어 쓴다(30 items).
   숫자는 원장 값이라 손대지 않고 단위만 바꾼다. */
function TC(n,unit){
  const s=(typeof n==='number')?n.toLocaleString():String(n);
  return LANG==='ko'?(s+unit):(s+' '+T(unit));
}

/* el() 이 텍스트를 옮기는 자리는 **코드가 지은 이름**뿐이다. 표의 셀(td)과
   원장 컬럼 머리(th)는 손대지 않는다. 원장 값을 옮기면 화면의 이름과 원장의
   이름이 갈라져 감사 추적이 끊긴다. */
const I18N_TAGS={h1:1,h2:1,h3:1,h4:1,button:1,label:1,legend:1,caption:1,
                 figcaption:1,summary:1};
const I18N_CLASS=/(^|\s)(lead|note|meta|pill|hint|navgroup|hchip|kpi|badge|cap)(\s|$)/;
const rawEl=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;
if(x!=null)e.textContent=x;return e};
const el=(t,c,x)=>rawEl(t,c,
  (x!=null&&(I18N_TAGS[t]||(c&&I18N_CLASS.test(c))))?T(x):x);
const esc=s=>String(s==null?'':s);
const fmtNum=v=>typeof v==='number'
  ? (Math.abs(v)>=1000?v.toLocaleString('ko-KR',{maximumFractionDigits:0})
     :v.toLocaleString('ko-KR',{maximumFractionDigits:6})) : esc(v);

/* 컬럼 표시명. 카탈로그 라벨(f.labels)이 기본이고, 설정 화면의 세션 재정의
   (STATE.labelOverrides)가 그 위에 얹힌다. 물리명은 버리지 않고 th.title로
   남긴다. 감사자는 어느 원장 컬럼인지 물리명으로 찾는다.

   원장 프레임(f.table 또는 f.labels 가 있는 것)의 컬럼명은 카탈로그
   ColumnSpec.korean 이 정본이므로 옮기지 않는다. simpleTable() 이 만든
   프레임은 둘 다 없고 컬럼명 자체가 화면이 지은 이름이라 옮긴다. */
function colLabel(f,i){
  const phys=f.columns[i];
  const ovr=f.table&&STATE.labelOverrides[f.table];
  const hit=(ovr&&ovr[phys])||(f.labels&&f.labels[i]);
  if(hit)return hit;
  return (f.table||f.labels)?phys:T(phys);
}

function table(f,{numeric=true,rowClass=null}={}){
  const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
  const isNum=f.columns.map((_,i)=>numeric&&f.rows.some(r=>typeof r[i]==='number'));
  f.columns.forEach((c,i)=>{const lab=colLabel(f,i);
    const h=el('th',isNum[i]?'num':null,lab);
    if(lab!==c)h.title=c;               /* 물리명은 툴팁으로 */
    tr.appendChild(h)});
  th.appendChild(tr);t.appendChild(th);
  const tb=el('tbody');
  f.rows.forEach((r,i)=>{const x=el('tr');
    if(rowClass){const c=rowClass(r,i);if(c)x.className=c}
    r.forEach((v,i)=>{const td=el('td',isNum[i]?'num':null,
      v===null?'-':fmtNum(v));x.appendChild(td)});
    tb.appendChild(x)});
  t.appendChild(tb);w.appendChild(t);
  const box=el('div');box.appendChild(w);
  if(f.total>f.shown){const m=rawEl('div','meta',
    `${T('미리보기')} ${f.shown.toLocaleString()}${T('행')} / ${T('전체')} ${f.total.toLocaleString()}${T('행')}`);
    box.appendChild(m)}
  return box;
}
function pill(txt,tone){const p=el('span','pill'+(tone?' '+tone:''),txt);return p}
function ok(b){return pill(b?'통과':'미통과', b?'good':'bad')}

/* 한도 심각도 어휘는 LimitBreach.severity(risk_lib/limits/limit_engine.py)가
   정본이다. CRITICAL(≥1.20) · BREACH(≥1.00) · WARN(≥0.90) · OK. 화면마다
   문자열을 다시 적으면 대소문자 하나로 판정이 조용히 빗나간다(실제로 콕핏
   인사이트와 한도관리 요약이 위반 2건을 "위반 없음"으로 적고 있었다). */
function limitBreached(sev){return sev==='BREACH'||sev==='CRITICAL'}
function limitTone(sev){
  return limitBreached(sev)?'bad':sev==='WARN'?'warn':'good'}

/* ---- 시각화 헬퍼. 모든 값은 payload 원장에서 그대로 온다 ----
   프레임이 잘려 실렸으면(shown<total) 집계가 모집단과 다르므로, 그 사실을
   차트에 적는다. 절단 사실을 적지 않으면 전량을 집계한 것으로 오독된다. */
/* 금액 단위. 한국어 화면은 조·억, 영문 화면은 tn·bn·m 이다. 배수만 바꾸고
   원래 값은 그대로다. 억을 영문에 그대로 두면 읽는 사람이 자릿수를 잘못
   센다(1억 = 100 million). */
function fmtMoney(v){
  const a=Math.abs(v);
  if(LANG==='ko'){
    if(a>=1e12)return (v/1e12).toFixed(1)+'조';
    if(a>=1e8)return (v/1e8).toFixed(0)+'억';
  }else{
    if(a>=1e12)return (v/1e12).toFixed(2)+'tn';
    if(a>=1e9)return (v/1e9).toFixed(2)+'bn';
    if(a>=1e6)return (v/1e6).toFixed(1)+'m';
  }
  /* 반올림하지 않는다. 위험가중치 0.2를 0으로 보이면 표시가 실제 값과 달라진다 */
  return fmtNum(v);
}
function frameIdx(f){const i={};f.columns.forEach((c,k)=>{i[c]=k});return i}
function srcMeta(f,extra){
  const cut=f.shown<f.total;
  /* 한도·오버레이처럼 엔진 산출을 바로 실은 프레임은 카탈로그 원장명이 없다.
     이름 자리에 null 을 찍으면 없는 원장을 가리키는 것처럼 읽히므로 뺀다. */
  const src=f.table?`${T('원장')} ${f.table} · `:'';
  const body=cut
    ? `${T('표본')} ${f.shown.toLocaleString()}/${f.total.toLocaleString()}${T('행 기준')}`
    : `${f.total.toLocaleString()}${T('행 전량')}`;
  const m=rawEl('div','meta'+(cut?' warn':''),
    `${src}${body}${extra?' · '+T(extra):''}`);
  return m;
}

/* 수평 그라디언트 막대 (구성·기여도) */
function barList(items,{money=true}={}){
  const w=el('div');
  const max=Math.max(...items.map(x=>Math.abs(x.value)))||1;
  items.forEach(x=>{
    const line=el('div');line.style.margin='7px 0';
    const head=el('div','meta');
    head.style.display='flex';head.style.justifyContent='space-between';
    const lab=el('span',null,x.label);if(x.phys)lab.title=x.phys;
    head.appendChild(lab);
    const v=el('span','mono '+(x.tone||''),
      (money?fmtMoney(x.value):fmtNum(x.value))+(x.sub?' · '+x.sub:''));
    head.appendChild(v);line.appendChild(head);
    const b=el('div','bar'),f=el('i');
    f.style.width=(Math.abs(x.value)/max*100).toFixed(1)+'%';
    if(x.tone==='bad')f.style.background='var(--bad)';
    else if(x.tone==='warn')f.style.background='var(--warn)';
    b.appendChild(f);line.appendChild(b);w.appendChild(line)});
  return w;
}
function hbars(items,{title,src,money=true,share=false,fmt}={}){
  const c=el('div','card');
  if(title)c.appendChild(el('h3',null,title));
  c.appendChild(items.length&&items.length<=4
    ?statTiles(items,{money,share,fmt}):barList(items,{money}));
  if(src)c.appendChild(src);
  return c;
}
/* 두 칸 격자의 폭 조절 손잡이. 두 칸 사이를 끌면 왼쪽이 넓어진 만큼 오른쪽이
   좁아진다(합은 그대로). 폭이 좁아 한 칸으로 접힌 격자에서는 손잡이를 감춘다.
   비율은 화면 안에서만 살고 저장하지 않는다. 두 번 누르면 원래 비율로 돌아간다. */
function splitGrid(g,{min=0.2,max=0.8}={}){
  if(!g||g.children.length!==2)return g;
  const a=g.children[0],b=g.children[1];
  const base=g.style.gridTemplateColumns||'';
  const h=rawEl('div','gsplit');h.title=T('끌어서 폭 조절 · 두 번 누르면 원래대로');
  g.style.position='relative';g.appendChild(h);
  let ratio=null,drag=false;
  const place=()=>{
    const gr=g.getBoundingClientRect();
    if(ratio!=null&&gr.width>=760)
      g.style.gridTemplateColumns=`minmax(0,${ratio}fr) minmax(0,${1-ratio}fr)`;
    else g.style.gridTemplateColumns=base;
    const ar=a.getBoundingClientRect(),br=b.getBoundingClientRect();
    const two=gr.width>=760&&Math.abs(ar.top-br.top)<2&&br.left>ar.right;
    h.hidden=!two;
    if(two)h.style.left=((ar.right+br.left)/2-gr.left)+'px';
  };
  h.addEventListener('pointerdown',e=>{drag=true;h.setPointerCapture(e.pointerId);e.preventDefault()});
  h.addEventListener('pointermove',e=>{if(!drag)return;const gr=g.getBoundingClientRect();
    if(gr.width<=0)return;
    ratio=Math.max(min,Math.min(max,(e.clientX-gr.left)/gr.width));place()});
  const stop=()=>{drag=false};
  h.addEventListener('pointerup',stop);h.addEventListener('pointercancel',stop);
  h.addEventListener('dblclick',()=>{ratio=null;place()});
  if(typeof ResizeObserver==='function')new ResizeObserver(place).observe(g);
  place();
  return g;
}
/* 항목이 넷 이하면 막대 목록 대신 통계 타일. 한 줄짜리 막대가 화면 폭을
   가로지르면 값 하나가 빈 판을 차지한다. 타일은 값을 크게, 상대 크기는 짧은
   막대로 보인다. share 는 합산 가능한 금액·건수에서만 켠다. Gini·경과일처럼
   더할 수 없는 값에 켜면 없는 구성비를 만든다. */
function statTiles(items,{money=true,share=false,fmt}={}){
  const g=el('div','stats');
  g.style.maxWidth=(items.length*280)+'px';
  const max=Math.max(...items.map(x=>Math.abs(x.value)))||1;
  const tot=items.reduce((a,x)=>a+Math.abs(x.value),0)||1;
  const f=v=>fmt?fmt(v):(money?fmtMoney(v):fmtNum(v));
  items.forEach((x,k)=>{
    const t=el('div','stat');
    const lab=rawEl('div','sl',String(x.label));if(x.phys)lab.title=x.phys;
    t.appendChild(lab);
    t.appendChild(rawEl('div','sv '+(x.tone||''),f(x.value)));
    const b=el('div','bar'),i=el('i');
    i.style.width=(Math.abs(x.value)/max*100).toFixed(1)+'%';
    i.style.background='var('+(x.tone?'--'+x.tone:CHART_PALETTE[k%CHART_PALETTE.length])+')';
    b.appendChild(i);t.appendChild(b);
    const sub=[];
    if(share)sub.push((Math.abs(x.value)/tot*100).toFixed(1)+'%');
    if(x.sub)sub.push(x.sub);
    if(sub.length)t.appendChild(rawEl('div','ss',sub.join(' · ')));
    g.appendChild(t)});
  return g;
}
/* 100% 누적 띠. rows=[{label,items:[{label,value,tone}]}]. 범주 색을 줄마다
   같은 순서로 쓰므로 줄 사이 구성 비교가 된다. */
function shareStrips(rows,{fmt}={}){
  const w=el('div','strips');
  const f=v=>fmt?fmt(v):fmtNum(v);
  const col=(x,k)=>'var('+(x.tone?'--'+x.tone:CHART_PALETTE[k%CHART_PALETTE.length])+')';
  rows.forEach(r=>{
    const tot=r.items.reduce((a,x)=>a+Math.abs(x.value),0)||1;
    const line=el('div','srow');
    const lab=rawEl('span',null,String(r.label));lab.style.fontWeight='650';
    line.appendChild(lab);
    const bar=el('div','sbar');
    r.items.forEach((x,k)=>{const i=el('i');
      i.style.width=(Math.abs(x.value)/tot*100).toFixed(2)+'%';
      i.style.background=col(x,k);
      i.title=`${x.label}: ${f(x.value)} (${(Math.abs(x.value)/tot*100).toFixed(1)}%)`;
      bar.appendChild(i)});
    line.appendChild(bar);
    line.appendChild(rawEl('span','mono',f(tot)));
    w.appendChild(line)});
  const lg=el('div','slegend');
  (rows[0]?rows[0].items:[]).forEach((x,k)=>{const sp=rawEl('span');
    const sw=el('i','sw');sw.style.background=col(x,k);
    sp.appendChild(sw);sp.appendChild(document.createTextNode(String(x.label)));
    lg.appendChild(sp)});
  w.appendChild(lg);
  return w;
}
/* 항목이 적은 도표는 폭을 항목 수에 맞춰 줄이고 남는 자리에 값 표를 둔다.
   셋짜리 막대를 화면 폭으로 늘리면 그림은 커지고 정보는 그대로다. */
function withTable(box,cols,rows,maxW){
  const row=el('div','chartrow');
  box.classList.add('cbox');box.style.flex='0 1 '+maxW+'px';
  row.appendChild(box);
  row.appendChild(simpleTable(cols,rows));
  return row;
}

/* 영역 곡선. 비정형 '추이' 블록용. 스파크보다 큰 캔버스, 기준선·격자·
   마지막 값 강조. 값은 전부 원장에서 온다. */
function areaLine(values,{height=190,label=null}={}){
  const w=920,h=height,padL=14,padR=64,padT=14,padB=18;
  const max=Math.max(...values,0),min=Math.min(...values,0);
  const span=(max-min)||1;
  const x=k=>padL+k*(w-padL-padR)/Math.max(values.length-1,1);
  const y=v=>h-padB-((v-min)/span)*(h-padT-padB);
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg');
  svg.setAttribute('viewBox',`0 0 ${w} ${h}`);svg.setAttribute('class','spark');
  svg.style.height=height+'px';
  /* 격자 3줄 */
  [0.25,0.5,0.75].forEach(t=>{
    const gy=padT+(h-padT-padB)*t;
    const l=document.createElementNS(ns,'line');
    l.setAttribute('x1',padL);l.setAttribute('x2',w-padR);
    l.setAttribute('y1',gy);l.setAttribute('y2',gy);
    l.setAttribute('stroke','currentColor');l.setAttribute('opacity','.08');
    svg.appendChild(l)});
  const pts=values.map((v,k)=>`${x(k).toFixed(1)},${y(v).toFixed(1)}`);
  /* 면 채움 */
  const area=document.createElementNS(ns,'polygon');
  area.setAttribute('points',
    `${x(0).toFixed(1)},${y(min).toFixed(1)} `+pts.join(' ')+
    ` ${x(values.length-1).toFixed(1)},${y(min).toFixed(1)}`);
  area.setAttribute('fill','var(--accent)');area.setAttribute('opacity','.10');
  svg.appendChild(area);
  const pl=document.createElementNS(ns,'polyline');
  pl.setAttribute('points',pts.join(' '));
  pl.setAttribute('fill','none');pl.setAttribute('stroke','var(--accent)');
  pl.setAttribute('stroke-width','2');svg.appendChild(pl);
  /* 마지막 값 강조 */
  const last=values[values.length-1];
  const dot=document.createElementNS(ns,'circle');
  dot.setAttribute('cx',x(values.length-1));dot.setAttribute('cy',y(last));
  dot.setAttribute('r','4');dot.setAttribute('fill','var(--accent)');
  svg.appendChild(dot);
  const t=document.createElementNS(ns,'text');
  t.setAttribute('x',x(values.length-1)+8);t.setAttribute('y',y(last)+4);
  t.setAttribute('fill','currentColor');t.setAttribute('font-size','11');
  t.setAttribute('font-weight','700');
  t.textContent=(label?label+' ':'')+fmtMoney(last);
  svg.appendChild(t);
  const box=el('div');box.appendChild(svg);return box;
}

/* 진행 미터 (증빙·검증 진행률) */
/* ── 차트 원시함수 ────────────────────────────────────────────────────────
   실무진 보고서(ops/*.html)가 쓰는 시각화 종류를 화면에도 갖춘다. 보고서에는
   bar 81 · hbar 27 · line 25 · stacked 13 · heatmap 8 · donut 7 · waterfall 6 ·
   gauge 3 이 있는데 화면에는 hbars·meter·sparkline·multiLine 넷뿐이었다.
   같은 사실을 보고서는 그림으로, 화면은 표로만 말하고 있었다.

   전부 인라인 SVG다. 외부 라이브러리를 쓰면 아티팩트 CSP에서 차단된다. */
const CHART_PALETTE=['--accent','--agent','--lineage','--human','--good','--warn'];
function svgEl(w,h,title){
  const s=document.createElementNS('http://www.w3.org/2000/svg','svg');
  s.setAttribute('viewBox',`0 0 ${w} ${h}`);
  s.setAttribute('width','100%');s.setAttribute('preserveAspectRatio','xMidYMid meet');
  /* 자연 크기(viewBox 폭)를 상한으로 둔다. 상한이 없으면 넓은 창에서 도넛 같은
     정사각 도형이 창 폭까지 늘어나고 9px 라벨도 같은 배율로 커진다. */
  s.style.cssText='display:block;width:100%;max-width:'+w+'px;height:auto;flex:0 1 auto';
  if(title){const t=document.createElementNS(s.namespaceURI,'title');
    t.textContent=title;s.appendChild(t)}
  return s;
}
function svgNode(p,tag,attrs,txt){
  const e=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const k in attrs)e.setAttribute(k,attrs[k]);
  if(txt!=null)e.textContent=txt;
  p.appendChild(e);return e;
}
function chartBox(svg,title,note){
  const b=el('div');
  if(title)b.appendChild(el('div','meta',title));
  b.appendChild(svg);
  if(note)b.appendChild(el('div','meta',note));
  return b;
}
/* 가로로 늘어나는 차트는 상자 폭을 재서 그 폭으로 다시 그린다. viewBox 만
   늘리면 막대와 함께 9px 라벨까지 같은 배율로 커져 글자가 부풀고, 자연 폭에
   상한을 두면 넓은 창에서 오른쪽이 빈 채로 남는다. 정사각형에 가까운 그림
   (게이지·산점도)은 늘리면 왜곡되므로 그대로 둔다. */
function fluidChart(draw,{ratio=0.31,minH=170,maxH=420,seed=680,title,note,maxW=0,minW=320}={}){
  const box=el('div'),hold=el('div');
  if(title)box.appendChild(el('div','meta',title));
  box.appendChild(hold);
  if(note)box.appendChild(el('div','meta',note));
  let last=0;
  const run=w=>{
    /* minW 보다 좁은 상자에서는 자연 폭으로 그리고 svg 가 축소된다. 배치가 고정된
       그림(자본 지도)을 좁은 폭으로 다시 그리면 라벨이 겹친다. */
    w=Math.max(minW,Math.round(w));
    if(maxW)w=Math.min(w,maxW);
    if(w===last)return;
    last=w;
    const h=Math.max(minH,Math.min(maxH,Math.round(w*ratio)));
    hold.textContent='';const node=draw(w,h);hold.appendChild(node);
    if(maxW&&node.style)node.style.maxWidth=w+'px';
  };
  run(seed);                       /* 붙기 전에는 폭이 0이라 한 번 기본값으로 */
  if(typeof ResizeObserver==='function')
    new ResizeObserver(es=>{const w=es[0]&&es[0].contentRect.width;if(w>0)run(w)})
      .observe(hold);
  return box;
}
/* 세로 막대 (보고서의 bar_chart 대응. items=[{label,value,tone}]) */
function bars(items,opts={}){
  const n=items.length||1,maxW=60+n*120;
  const box=fluidChart((W,H)=>barsSvg(items,W,H,opts),
    {ratio:210/680,minH:190,maxH:n<=4?260:300,seed:Math.min(680,maxW),
     title:opts.title,note:opts.note,maxW});
  if(n>4)return box;
  const f=v=>opts.fmt?opts.fmt(v):fmtNum(v);
  return withTable(box,['항목','값'],items.map(x=>[String(x.label),f(x.value)]),maxW);
}
function barsSvg(items,W,H,{title,note,fmt}={}){
  const n=items.length||1,padL=48,padB=46,padT=12;
  const max=Math.max(...items.map(x=>Math.abs(x.value)),0)||1;
  const s=svgEl(W,H,title||'막대 차트');
  s.style.maxWidth='none';
  const bw=(W-padL-12)/n*0.66,gap=(W-padL-12)/n;
  svgNode(s,'line',{x1:padL,y1:H-padB,x2:W-6,y2:H-padB,
    stroke:'var(--line)','stroke-width':1});
  [0,0.5,1].forEach(f=>{
    const y=padT+(1-f)*(H-padB-padT);
    svgNode(s,'line',{x1:padL,y1:y,x2:W-6,y2:y,stroke:'var(--line)',
      'stroke-width':0.5,'stroke-dasharray':'3 3'});
    svgNode(s,'text',{x:padL-6,y:y+3,'text-anchor':'end','font-size':9,
      fill:'var(--muted)'},fmt?fmt(max*f):fmtNum(max>=10?Math.round(max*f):+(max*f).toFixed(2)))});
  items.forEach((it,i)=>{
    const h=Math.abs(it.value)/max*(H-padB-padT);
    const x=padL+i*gap+(gap-bw)/2;
    svgNode(s,'rect',{x:x,y:H-padB-h,width:bw,height:Math.max(h,1),rx:2,
      fill:'var('+(it.tone?'--'+it.tone:CHART_PALETTE[i%CHART_PALETTE.length])+')'})
      .appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
        `${it.label}: ${fmt?fmt(it.value):fmtNum(it.value)}`;
    const lab=svgNode(s,'text',{x:x+bw/2,y:H-padB+14,'text-anchor':'middle',
      'font-size':9,fill:'var(--muted)'},String(it.label).slice(0,12));
    if(n>7)lab.setAttribute('transform',`rotate(-32 ${x+bw/2} ${H-padB+14})`);
  });
  return s;
}
/* 누적 막대 (stacked_bar 대응. series=[{name,values}], labels=[...]) */
function stackBars(series,labels,opts={}){
  return fluidChart((W,H)=>stackBarsSvg(series,labels,W,H,opts),
    {ratio:220/680,minH:200,maxH:320,title:opts.title,note:opts.note});
}
function stackBarsSvg(series,labels,W,H,{title,note}={}){
  const padL=52,padB=40,padT=12,n=labels.length||1;
  const totals=labels.map((_,i)=>series.reduce((a,s)=>a+(s.values[i]||0),0));
  const max=Math.max(...totals,0)||1;
  const s=svgEl(W,H,title||'누적 막대');
  s.style.maxWidth='none';
  const gap=(W-padL-12)/n,bw=gap*0.62;
  labels.forEach((lb,i)=>{
    let acc=0;
    series.forEach((se,j)=>{
      const v=se.values[i]||0;if(!v)return;
      const h=v/max*(H-padB-padT);
      const y=H-padB-((acc+v)/max)*(H-padB-padT);
      svgNode(s,'rect',{x:padL+i*gap+(gap-bw)/2,y:y,width:bw,height:Math.max(h,1),
        fill:'var('+CHART_PALETTE[j%CHART_PALETTE.length]+')'})
        .appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
          `${lb} · ${se.name}: ${fmtNum(v)}`;
      acc+=v});
    svgNode(s,'text',{x:padL+i*gap+gap/2,y:H-padB+14,'text-anchor':'middle',
      'font-size':9,fill:'var(--muted)'},String(lb).slice(0,12))});
  const box=el('div');
  box.appendChild(s);
  box.appendChild(legend(series.map((se,j)=>({name:se.name,i:j}))));
  return box;
}
function legend(items){
  const w=el('div');w.style.cssText='display:flex;flex-wrap:wrap;gap:10px;margin-top:4px';
  items.forEach(it=>{const r=el('span');
    r.style.cssText='display:inline-flex;align-items:center;gap:4px;font-size:10px;color:var(--muted)';
    const d=el('span');d.style.cssText='width:9px;height:9px;border-radius:2px;background:var('+
      CHART_PALETTE[it.i%CHART_PALETTE.length]+')';
    r.appendChild(d);r.appendChild(el('span',null,it.name));w.appendChild(r)});
  return w;
}
/* 트리맵 (donut_chart 대응). 구역 넓이가 곧 비중이고 라벨을 구역 안에 넣는다.
   범례를 따로 두지 않으므로 이름과 비중을 눈이 한 번에 받는다. */
function squarify(data,rect){
  /* 각 구역이 정사각형에 가깝게 나오도록 행을 끊는다 (Bruls 외 squarified). */
  const out=[],items=data.slice();
  let cur={...rect};
  const ratio=(row,side,scale)=>{
    const a=row.reduce((t,x)=>t+x.v,0)*scale;
    const mx=Math.max(...row.map(x=>x.v))*scale;
    const mn=Math.min(...row.map(x=>x.v))*scale;
    return Math.max(side*side*mx/(a*a),(a*a)/(side*side*mn));
  };
  while(items.length&&cur.w>0.5&&cur.h>0.5){
    const rest=items.reduce((t,x)=>t+x.v,0)||1;
    const scale=(cur.w*cur.h)/rest;
    const side=Math.min(cur.w,cur.h);
    let row=[items.shift()],best=ratio(row,side,scale);
    while(items.length){
      const cand=row.concat([items[0]]),r=ratio(cand,side,scale);
      if(r>best)break;
      best=r;row=cand;items.shift();
    }
    const area=row.reduce((t,x)=>t+x.v,0)*scale,thick=area/side;
    let off=0;
    if(cur.w>=cur.h){
      row.forEach(it=>{const h=(it.v*scale)/thick;
        out.push({...it,x:cur.x,y:cur.y+off,w:thick,h:h});off+=h});
      cur={x:cur.x+thick,y:cur.y,w:cur.w-thick,h:cur.h};
    }else{
      row.forEach(it=>{const w=(it.v*scale)/thick;
        out.push({...it,x:cur.x+off,y:cur.y,w:w,h:thick});off+=w});
      cur={x:cur.x,y:cur.y+thick,w:cur.w,h:cur.h-thick};
    }
  }
  return out;
}
/* 묶음이 있으면 2단으로 그린다. 상위 묶음이 제목띠를 달고 그 안에서 항목이
   다시 넓이로 갈린다. 묶음 색은 팔레트에서 하나씩 가져가고, 그 안의 항목은
   같은 색을 옅게 써서 한 묶음이 한 색 계열로 읽히게 한다.

   글자색이 두 종류인 이유. 제목띠는 불투명해서 --on-accent 가 맞다. 항목은
   투명도를 낮춰 바탕색과 섞이므로 라이트에서는 밝아지고 다크에서는 어두워진다.
   두 경우 모두 --text 가 대비를 유지한다. --on-accent 를 항목에 쓰면 한쪽
   테마에서 읽히지 않는다. */
/* 한 글자를 같은 폭으로 세면 한글에서 어긋난다. 한글·한자·가나는 전각이라
   라틴 문자의 두 배 가까이 넓다. 문자 종류를 나눠 재고, 넘치면 줄이다가
   그래도 안 들어가면 지운다. 잘린 라벨을 남기지 않는다.

   getComputedTextLength() 를 쓰지 않는 것은 의도다. 이 svg 는 아직 문서에
   붙기 전이라 분리된 요소에서는 0 이 나오고, 그러면 검사가 늘 통과한다. */
const textW=(txt,fs)=>{
  let w=0;
  for(const ch of txt)
    w+=/[\u1100-\u11FF\u2E80-\uA4CF\uAC00-\uD7A3\uF900-\uFAFF\uFF00-\uFF60]/
      .test(ch)?1.0:0.55;
  return w*fs;
};
const fitText=(n,maxw,txt,fs)=>{
  if(textW(txt,fs)<=maxw){n.textContent=txt;return true}
  for(let k=txt.length-1;k>0;k--){
    const cand=txt.slice(0,k)+'…';
    if(textW(cand,fs)<=maxw){n.textContent=cand;return true}
  }
  n.remove();return false;
};

function tmCell(s,c,col,op,txtVar,fmt,frac,sub){
  const G=2,pad=7;
  const g=svgNode(s,'g',{});
  svgNode(g,'rect',{x:c.x+G/2,y:c.y+G/2,width:Math.max(c.w-G,1),
    height:Math.max(c.h-G,1),rx:2,fill:'var('+col+')','fill-opacity':op})
    .appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
      `${c.label}: ${fmt?fmt(c.value):fmtNum(c.value)} (${(frac*100).toFixed(1)}%)`;
  /* viewBox 상한이 자연 크기라 확대가 없다. 글자 크기가 화면에 그대로
     나가므로 눈금 라벨과 같은 9~11px 로 두면 작다. 구역 안 라벨은 읽는
     글씨이지 축 눈금이 아니다. */
  const cx=c.x+c.w/2;
  if(c.w>72&&c.h>38){
    const two=c.h>64,maxw=c.w-pad*2;
    fitText(svgNode(g,'text',{x:cx,y:c.y+c.h/2+(two?-4:5),
      'text-anchor':'middle','font-size':15,'font-weight':600,
      fill:'var('+txtVar+')'}),maxw,String(c.label),15);
    if(two)fitText(svgNode(g,'text',{x:cx,y:c.y+c.h/2+16,
      'text-anchor':'middle','font-size':13,fill:'var('+txtVar+')',
      'fill-opacity':0.82}),maxw,sub,13);
  }
}
/* 트리맵은 사각형을 채우는 그림이라 창이 넓어지면 넓어진 만큼 다시 나뉘어야
   한다. viewBox 만 늘리면 칸과 함께 글자도 같은 배율로 커져서 라벨이 부풀고,
   1180px 상한을 두면 넓은 창에서 오른쪽이 빈 채로 남는다. 그래서 상자의 실제
   폭을 재서 그 폭으로 다시 배치하고, 폭이 바뀌면 다시 그린다. */
function donut(items,opts={}){
  const box=el('div','tmwrap');
  const hold=el('div');
  if(opts.title)box.appendChild(el('div','meta',opts.title));
  box.appendChild(hold);
  if(opts.note)box.appendChild(el('div','meta',opts.note));
  /* 항목이 넷 이하면 큰 판이 빈다. 폭을 줄이고 옆에 값 표를 둔다. */
  const few=items.length<=4,capW=480;
  let lastW=0;
  const draw=w=>{
    w=Math.max(few?300:360,Math.round(w));
    if(few)w=Math.min(w,capW);
    if(w===lastW)return;
    lastW=w;
    const h=few?Math.max(220,Math.min(300,Math.round(w*0.5)))
               :Math.max(360,Math.min(620,Math.round(w*0.44)));
    hold.textContent='';
    const sv=donutSvg(items,w,h,opts);
    if(few)sv.style.maxWidth=w+'px';
    hold.appendChild(sv);
  };
  /* 붙기 전에는 폭이 0이라 한 번은 기본 폭으로 그려 둔다. */
  draw(few?capW:1180);
  if(typeof ResizeObserver==='function'){
    const ro=new ResizeObserver(es=>{const w=es[0]&&es[0].contentRect.width;
      if(w>0)draw(w)});
    ro.observe(hold);
  }
  if(!few)return box;
  const tot=items.reduce((a,x)=>a+Math.abs(x.value),0)||1;
  const f=v=>opts.fmt?opts.fmt(v):fmtNum(v);
  const rows=items.slice().sort((a,b)=>Math.abs(b.value)-Math.abs(a.value)).map(x=>[
    (x.group!=null?x.group+' > ':'')+x.label,f(x.value),(Math.abs(x.value)/tot*100).toFixed(1)+'%']);
  return withTable(box,['항목','값','비중'],rows,capW);
}
function donutSvg(items,W,H,{title,note,fmt}={}){
  const HDR=26;
  const tot=items.reduce((a,x)=>a+Math.abs(x.value),0)||1;
  const s=svgEl(W,H,title||'트리맵');
  s.style.maxWidth='none';
  const clean=items.map(it=>({label:String(it.label),group:it.group,
    value:it.value,v:Math.abs(it.value)})).filter(d=>d.v>0);
  if(!clean.length)return s;
  const pct=v=>(v/tot*100).toFixed(1)+'%';
  const money=v=>fmt?fmt(v):fmtNum(v);

  if(!clean.some(d=>d.group!=null)){
    /* 묶음이 없으면 1단이다. */
    clean.sort((a,b)=>b.v-a.v);
    squarify(clean,{x:0,y:0,w:W,h:H}).forEach((c,i)=>
      tmCell(s,c,CHART_PALETTE[i%CHART_PALETTE.length],1,'--on-accent',
        fmt,c.v/tot,money(c.value)+' · '+pct(c.v)));
    return s;
  }

  const m=new Map();
  clean.forEach(d=>{
    const g=d.group==null?'(미지정)':String(d.group);
    if(!m.has(g))m.set(g,{label:g,v:0,value:0,kids:[]});
    const e=m.get(g);e.v+=d.v;e.value+=d.value;e.kids.push(d)});
  const groups=[...m.values()].sort((a,b)=>b.v-a.v);
  groups.forEach(g=>g.kids.sort((a,b)=>b.v-a.v));

  squarify(groups,{x:0,y:0,w:W,h:H}).forEach((gc,gi)=>{
    const col=CHART_PALETTE[gi%CHART_PALETTE.length];
    const G=2;
    /* 제목띠. 묶음이 너무 낮으면 띠를 빼고 항목만 채운다. */
    const band=gc.h>=HDR+26?HDR:0;
    if(band){
      const gg=svgNode(s,'g',{});
      svgNode(gg,'rect',{x:gc.x+G/2,y:gc.y+G/2,width:Math.max(gc.w-G,1),
        height:band-G/2,rx:2,fill:'var('+col+')'})
        .appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
          `${gc.label}: ${money(gc.value)} (${pct(gc.v)})`;
      if(gc.w>70){
        const t=svgNode(gg,'text',{x:gc.x+gc.w/2,y:gc.y+band-8,
          'text-anchor':'middle','font-size':14,'font-weight':700,
          fill:'var(--on-accent)'});
        if(!fitText(t,gc.w-14,gc.label+'  '+pct(gc.v),14))
          fitText(svgNode(gg,'text',{x:gc.x+gc.w/2,y:gc.y+band-8,
            'text-anchor':'middle','font-size':14,'font-weight':700,
            fill:'var(--on-accent)'}),gc.w-14,pct(gc.v),14);
      }
    }
    const inner={x:gc.x,y:gc.y+band,w:gc.w,h:gc.h-band};
    if(inner.h<=1)return;
    const n=gc.kids.length;
    squarify(gc.kids,inner).forEach((c,ki)=>{
      /* 같은 묶음 안에서 큰 항목일수록 진하다. 순위가 색으로도 읽힌다. */
      const op=n<2?0.60:0.60-(ki/(n-1))*0.32;
      tmCell(s,c,col,op,'--text',fmt,c.v/tot,money(c.value)+' · '+pct(c.v));
    });
  });
  return s;
}
/* ── 3D (SVG 투영) ─────────────────────────────────────────────────────
   두 범주 축과 크기 하나를 가진 행렬은 평면 히트맵보다 높이로 읽는 편이
   빠르다. 외부 라이브러리 없이 점을 직접 투영해 SVG 로 그린다. 카메라는
   방위각과 고도각 둘이고 끌면 돈다. 초기 각도는 상수라 두 번 그려도 같다.
   가림은 화가 알고리즘이다. 카메라에서 먼 것부터 그리고, 기둥의 뒷면은
   투영된 다각형의 회전 방향으로 걸러낸다. */
function cam3(az,elv){
  const ca=Math.cos(az),sa=Math.sin(az),ce=Math.cos(elv),se=Math.sin(elv);
  return {
    /* x 오른쪽, y 안쪽(깊이), z 높이. 화면 y 는 아래가 양이라 높이는 뺀다. */
    p:(x,y,z)=>{const xr=x*ca-y*sa,yr=x*sa+y*ca;return [xr,-(z*ce+yr*se)]},
    depth:(x,y,z)=>{const yr=x*sa+y*ca;return yr*ce-z*se}   /* 클수록 멀다 */
  };
}
/* 상자 여덟 모서리를 투영해 W×H 에 맞추는 변환을 돌려준다. */
function fit3(cam,nx,ny,z0,z1,W,H,pad){
  const cs=[];
  [0,nx].forEach(x=>[0,ny].forEach(y=>[z0,z1].forEach(z=>cs.push(cam.p(x,y,z)))));
  const xs=cs.map(c=>c[0]),ys=cs.map(c=>c[1]);
  const x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
  const k=Math.min((W-2*pad)/((x1-x0)||1),(H-2*pad)/((y1-y0)||1));
  const ox=(W-(x1-x0)*k)/2-x0*k,oy=(H-(y1-y0)*k)/2-y0*k;
  return (x,y,z)=>{const q=cam.p(x,y,z);return [q[0]*k+ox,q[1]*k+oy]};
}
const area2=pts=>{let a=0;for(let i=0;i<pts.length;i++){
  const p=pts[i],q=pts[(i+1)%pts.length];a+=p[0]*q[1]-q[0]*p[1]}return a};
const ptsAttr=pts=>pts.map(p=>p[0].toFixed(1)+','+p[1].toFixed(1)).join(' ');
/* 끌어서 돌리는 3D 상자. 폭은 상자에 맞추고(fluidChart 와 같은 규칙), 각도는
   닫힌 상태로 들고 있다가 포인터를 끌면 바꾼다. 이벤트는 바뀌지 않는 겉상자에
   달아야 한다. svg 를 매번 새로 그리므로 svg 에 달면 첫 움직임에서 끊긴다. */
function view3d(drawFn,{ratio=0.56,minH=260,maxH=560,az=-0.62,el:elv=0.50,title,note}={}){
  const st={az:az,el:elv};
  const box=el('div'),hold=el('div');
  if(title)box.appendChild(el('div','meta',title));
  box.appendChild(hold);
  if(note)box.appendChild(el('div','meta',note));
  let W=0,H=0;
  const paint=()=>{hold.textContent='';hold.appendChild(drawFn(W,H,cam3(st.az,st.el)))};
  const size=w=>{w=Math.max(320,Math.round(w));if(w===W)return;
    W=w;H=Math.max(minH,Math.min(maxH,Math.round(w*ratio)));paint()};
  hold.style.cssText='cursor:grab;touch-action:none;user-select:none';
  let drag=null;
  hold.addEventListener('pointerdown',e=>{drag={x:e.clientX,y:e.clientY,az:st.az,el:st.el};
    hold.setPointerCapture(e.pointerId);hold.style.cursor='grabbing'});
  hold.addEventListener('pointermove',e=>{if(!drag)return;
    st.az=drag.az+(e.clientX-drag.x)*0.01;
    st.el=Math.max(0.12,Math.min(1.35,drag.el+(e.clientY-drag.y)*0.01));paint()});
  const stop=()=>{drag=null;hold.style.cursor='grab'};
  hold.addEventListener('pointerup',stop);hold.addEventListener('pointercancel',stop);
  size(680);
  if(typeof ResizeObserver==='function')
    new ResizeObserver(es=>{const w=es[0]&&es[0].contentRect.width;if(w>0)size(w)})
      .observe(hold);
  return box;
}
/* 바닥 격자와 축 라벨. 열 라벨은 앞 모서리, 행 라벨은 오른 모서리, 높이 축은
   뒤 왼쪽 모서리에 선다. 열 라벨이 겹치면 건너뛰어 찍는다. */
function floor3(s,P,nx,ny,rowLabels,colLabels,zAxis,lz=0){
  for(let x=0;x<=nx;x++)svgNode(s,'polyline',{points:ptsAttr([P(x,0,0),P(x,ny,0)]),
    fill:'none',stroke:'var(--line)','stroke-width':x===0||x===nx?1:0.5});
  for(let y=0;y<=ny;y++)svgNode(s,'polyline',{points:ptsAttr([P(0,y,0),P(nx,y,0)]),
    fill:'none',stroke:'var(--line)','stroke-width':y===0||y===ny?1:0.5});
  /* 라벨 높이 lz 는 보통 바닥이지만, 기둥이 아래로 내려가는 자료에서는 가장
     낮은 점이다. 바닥에 두면 글자가 기둥 옆면 위에 얹힌다. */
  const a=P(0.5,-0.4,lz),b=P(1.5,-0.4,lz),gap=Math.hypot(b[0]-a[0],b[1]-a[1]);
  const step=Math.max(1,Math.ceil(34/Math.max(gap,1)));
  colLabels.forEach((c,x)=>{if(x%step&&x!==nx-1)return;const q=P(x+0.5,-0.4,lz);
    svgNode(s,'text',{x:q[0],y:q[1]+4,'text-anchor':'middle','font-size':9,
      fill:'var(--muted)'},String(c).slice(0,13))});
  const ra=P(nx+0.3,0.5,lz),rb=P(nx+0.3,1.5,lz),rgap=Math.hypot(rb[0]-ra[0],rb[1]-ra[1]);
  const rstep=Math.max(1,Math.ceil(11/Math.max(rgap,1)));
  rowLabels.forEach((r,y)=>{if(y%rstep&&y!==ny-1)return;const q=P(nx+0.3,y+0.5,lz);
    svgNode(s,'text',{x:q[0],y:q[1]+4,'text-anchor':'start','font-size':9,
      fill:'var(--muted)'},String(r).slice(0,12))});
  /* 높이 축은 위로 서면 뒤 왼쪽, 아래로 내려가면 앞 왼쪽 모서리에 둔다. 아래로
     내려간 기둥은 뒤 모서리의 축을 가린다. */
  const ay=zAxis&&zAxis.h<0?0:ny;
  if(zAxis){const z0=P(0,ay,0),z1=P(0,ay,zAxis.h);
    svgNode(s,'polyline',{points:ptsAttr([z0,z1]),fill:'none',stroke:'var(--muted)','stroke-width':1});
    svgNode(s,'text',{x:z1[0]-5,y:z1[1]+3,'text-anchor':'end','font-size':9,
      fill:'var(--muted)'},zAxis.label)}
}
/* 3D 기둥. matrix[row][col] 의 행이 깊이, 열이 가로다. 음수는 바닥 아래로
   내린다. tone(v) 가 있으면 색 변수를, 없으면 강조색을 쓴다. */
function bars3d(matrix,rowLabels,colLabels,opts={}){
  const fmt=opts.fmt||fmtNum;
  return view3d((W,H,cam)=>{
    const ny=matrix.length||1,nx=(matrix[0]||[]).length||1;
    const vals=matrix.flat().filter(v=>typeof v==='number'&&isFinite(v));
    const amax=Math.max(...vals.map(Math.abs),0)||1;
    const zs=0.55*Math.max(nx,ny);
    const hz=v=>v/amax*zs;
    const zlo=Math.min(0,...vals.map(hz)),zhi=Math.max(0,...vals.map(hz));
    const s=svgEl(W,H,opts.title||'3D 기둥');s.style.maxWidth='none';
    const P=fit3(cam,nx,ny,zlo,zhi,W,H,44);
    const front=Math.sign(area2([P(0,0,0),P(nx,0,0),P(nx,ny,0),P(0,ny,0)]))||1;
    /* 높이 축은 절대값이 큰 쪽으로 세운다. 손실만 있는 자료면 아래로 선다. */
    const vmax=Math.max(...vals),vmin=Math.min(...vals);
    const ax=!vals.length?null:(zhi>=-zlo?{h:zhi,label:fmt(vmax)}:{h:zlo,label:fmt(vmin)});
    floor3(s,P,nx,ny,rowLabels,colLabels,ax,zlo);
    const cols=[];
    matrix.forEach((row,y)=>row.forEach((v,x)=>{
      if(typeof v!=='number'||!isFinite(v)||v===0)return;
      cols.push({x,y,v,d:cam.depth(x+0.5,y+0.5,0)})}));
    cols.sort((a,b)=>b.d-a.d);
    cols.forEach(c=>{
      const x0=c.x+0.16,x1=c.x+0.84,y0=c.y+0.16,y1=c.y+0.84;
      const h=hz(c.v),z0=Math.min(0,h),z1=Math.max(0,h);
      const col='var('+((opts.tone&&opts.tone(c.v))||'--accent')+')';
      const faces=[
        {v:[[x0,y0,z1],[x1,y0,z1],[x1,y1,z1],[x0,y1,z1]],op:0.95},   /* 윗면 */
        {v:[[x0,y0,z0],[x0,y1,z0],[x1,y1,z0],[x1,y0,z0]],op:0.95},   /* 밑면 */
        {v:[[x0,y0,z0],[x1,y0,z0],[x1,y0,z1],[x0,y0,z1]],op:0.72},   /* 앞 */
        {v:[[x1,y0,z0],[x1,y1,z0],[x1,y1,z1],[x1,y0,z1]],op:0.56},   /* 오른 */
        {v:[[x1,y1,z0],[x0,y1,z0],[x0,y1,z1],[x1,y1,z1]],op:0.72},   /* 뒤 */
        {v:[[x0,y1,z0],[x0,y0,z0],[x0,y0,z1],[x0,y1,z1]],op:0.56}];  /* 왼 */
      const g=svgNode(s,'g',{});
      g.appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
        `${rowLabels[c.y]} × ${colLabels[c.x]}: ${fmt(c.v)}`;
      faces.map(f=>{const pts=f.v.map(q=>P(q[0],q[1],q[2]));
          return {pts,op:f.op,a:area2(pts),
            d:f.v.reduce((acc,q)=>acc+cam.depth(q[0],q[1],q[2]),0)/4}})
        .filter(f=>Math.sign(f.a)===front)
        .sort((a,b)=>b.d-a.d)
        .forEach(f=>svgNode(g,'polygon',{points:ptsAttr(f.pts),fill:col,
          'fill-opacity':f.op,stroke:'var(--bg)','stroke-width':0.6}));
    });
    return s;
  },{ratio:0.56,minH:260,maxH:560,title:opts.title,note:opts.note});
}
/* 3D 표면. z[row][col] 을 격자로 이어 칸마다 사각형을 그린다. tone(v) 가 있으면
   칸 색을 판정으로, 없으면 높이로 칠한다. plane 은 기준 높이의 점선 테두리다. */
function surface3d(z,rowLabels,colLabels,opts={}){
  const fmt=opts.fmt||fmtNum;
  return view3d((W,H,cam)=>{
    const ny=z.length,nx=(z[0]||[]).length;
    const vals=z.flat().filter(v=>typeof v==='number'&&isFinite(v));
    const lo=Math.min(...vals,opts.plane!=null?opts.plane:Infinity);
    const hi=Math.max(...vals,opts.plane!=null?opts.plane:-Infinity);
    /* 기복은 바닥 한 변의 0.45 배. 더 세우면 단조로운 표면이 시선과 나란해져
       종이처럼 얇게 보인다. 고도각도 그래서 기둥보다 높다. */
    const span=(hi-lo)||1,zs=0.45*Math.max(nx-1,ny-1,1);
    const hz=v=>(v-lo)/span*zs;
    const s=svgEl(W,H,opts.title||'3D 표면');s.style.maxWidth='none';
    const P=fit3(cam,nx-1,ny-1,0,zs,W,H,44);
    floor3(s,P,nx-1,ny-1,[],[],null);
    /* 격자 라벨은 점 위치라 반 칸 밀지 않는다 */
    colLabels.forEach((c,x)=>{const q=P(x,-0.4,0);
      svgNode(s,'text',{x:q[0],y:q[1]+4,'text-anchor':'middle','font-size':9,
        fill:'var(--muted)'},String(c).slice(0,10))});
    rowLabels.forEach((r,y)=>{const q=P(nx-1+0.3,y,0);
      svgNode(s,'text',{x:q[0],y:q[1]+4,'text-anchor':'start','font-size':9,
        fill:'var(--muted)'},String(r).slice(0,12))});
    const quads=[];
    for(let y=0;y<ny-1;y++)for(let x=0;x<nx-1;x++){
      const c=[z[y][x],z[y][x+1],z[y+1][x+1],z[y+1][x]];
      if(c.some(v=>typeof v!=='number'||!isFinite(v)))continue;
      const m=(c[0]+c[1]+c[2]+c[3])/4;
      quads.push({x,y,c,m,d:cam.depth(x+0.5,y+0.5,hz(m))})}
    quads.sort((a,b)=>b.d-a.d);
    const paintQuad=q=>{
      const pts=[P(q.x,q.y,hz(q.c[0])),P(q.x+1,q.y,hz(q.c[1])),
        P(q.x+1,q.y+1,hz(q.c[2])),P(q.x,q.y+1,hz(q.c[3]))];
      const t=(q.m-lo)/span;
      const col=opts.tone?'var('+opts.tone(q.m)+')':'var(--accent)';
      const g=svgNode(s,'g',{});
      g.appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
        `${rowLabels[q.y]}~${rowLabels[q.y+1]} × ${colLabels[q.x]}~${colLabels[q.x+1]}: ${fmt(q.m)}`;
      svgNode(g,'polygon',{points:ptsAttr(pts),fill:col,
        'fill-opacity':opts.tone?0.62:(0.22+0.7*t).toFixed(3),
        stroke:'var(--panel)','stroke-width':0.8})};
    /* 기준 평면은 표면을 가른다. 평면 아래 칸을 먼저, 평면, 그 위 칸을 그려야
       내려간 구역이 평면에 가려 보인다. 평면을 먼저 다 그리면 전부 위에 뜬다. */
    const hp=opts.plane!=null?hz(opts.plane):null;
    quads.filter(q=>hp==null||q.m<opts.plane).forEach(paintQuad);
    if(hp!=null){
      const ring=[P(0,0,hp),P(nx-1,0,hp),P(nx-1,ny-1,hp),P(0,ny-1,hp)];
      svgNode(s,'polygon',{points:ptsAttr(ring),fill:'var(--bad)','fill-opacity':0.10,
        stroke:'var(--bad)','stroke-width':1,'stroke-dasharray':'5 3'});
      const q=P(0,0,hp);
      svgNode(s,'text',{x:q[0]-6,y:q[1]+3,'text-anchor':'end','font-size':9,
        fill:'var(--bad)'},(opts.planeLabel||'')+' '+fmt(opts.plane));
      quads.filter(q=>q.m>=opts.plane).forEach(paintQuad)}
    /* 점 값 라벨은 모서리 넷만. 전부 찍으면 표면이 글자에 묻힌다. */
    [[0,0],[nx-1,0],[0,ny-1],[nx-1,ny-1]].forEach(([x,y])=>{const v=z[y][x];
      if(typeof v!=='number')return;const q=P(x,y,hz(v));
      svgNode(s,'text',{x:q[0],y:q[1]-5,'text-anchor':'middle','font-size':9,
        fill:'var(--text)','font-weight':700},fmt(v))});
    return s;
  },{ratio:0.56,minH:280,maxH:560,el:0.78,title:opts.title,note:opts.note});
}
/* 히트맵 (heatmap 대응. rows/cols 라벨 + 값 행렬) */
function heat(matrix,rowLabels,colLabels,opts={}){
  /* 높이는 행 수가 정하므로 폭만 상자에 맞춘다. */
  const H=26+22*(rowLabels.length||1)+8;
  return fluidChart(W=>heatSvg(matrix,rowLabels,colLabels,W,opts),
    {minH:H,maxH:H,seed:680,title:opts.title,note:opts.note});
}
function heatSvg(matrix,rowLabels,colLabels,AW,{title,note,fmt}={}){
  const ch=22,padL=110,padT=26,nc=colLabels.length||1;
  /* 칸은 남는 폭을 나눠 갖되 너무 넓어지지 않게 상한을 둔다. */
  const cw=Math.max(38,Math.min(120,(AW-padL-8)/nc));
  const W=padL+cw*colLabels.length+8,H=padT+ch*rowLabels.length+8;
  const flat=matrix.flat().filter(v=>typeof v==='number');
  const max=Math.max(...flat,0)||1,min=Math.min(...flat,0);
  const s=svgEl(W,H,title||'히트맵');
  s.style.maxWidth='none';
  colLabels.forEach((c,j)=>svgNode(s,'text',{x:padL+j*cw+cw/2,y:padT-8,
    'text-anchor':'middle','font-size':9,fill:'var(--muted)'},String(c).slice(0,10)));
  rowLabels.forEach((r,i)=>{
    svgNode(s,'text',{x:padL-6,y:padT+i*ch+15,'text-anchor':'end','font-size':9,
      fill:'var(--muted)'},String(r).slice(0,16));
    colLabels.forEach((c,j)=>{
      const v=matrix[i][j];
      const t=(v==null)?0:(max===min?0.5:(v-min)/(max-min));
      svgNode(s,'rect',{x:padL+j*cw+1,y:padT+i*ch+1,width:cw-2,height:ch-2,rx:2,
        fill:'var(--accent)','fill-opacity':(0.08+0.82*t).toFixed(3)})
        .appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
          `${r} × ${c}: ${v==null?'-':(fmt?fmt(v):fmtNum(v))}`})});
  return s;
}
/* 폭포 (waterfall 대응. steps=[{label,delta}] + 시작값) */
function waterfall(steps,start,opts={}){
  const n=steps.length+1;
  if(n<=5){
    const maxW=80+n*140;
    const box=fluidChart((W,H)=>waterfallSvg(steps,start,W,H,opts),
      {ratio:220/680,minH:200,maxH:250,seed:maxW,title:opts.title,note:opts.note,maxW});
    const f=v=>opts.fmt?opts.fmt(v):fmtNum(v);
    let acc=start;const rows=[[T('시작'),'',f(start)]];
    steps.forEach(s0=>{acc+=s0.delta;
      rows.push([String(s0.label),(s0.delta>=0?'+':'')+f(s0.delta),f(acc)])});
    return withTable(box,['단계','증감','누계'],rows,maxW);
  }
  return fluidChart((W,H)=>waterfallSvg(steps,start,W,H,opts),
    {ratio:220/680,minH:200,maxH:320,title:opts.title,note:opts.note});
}
function waterfallSvg(steps,start,W,H,{title,note,fmt}={}){
  const padL=56,padB=44,padT=12,n=steps.length+1;
  let acc=start;const pts=[{label:'시작',v:start,d:null}];
  steps.forEach(s0=>{acc+=s0.delta;pts.push({label:s0.label,v:acc,d:s0.delta})});
  const max=Math.max(...pts.map(p=>p.v),start)||1,min=Math.min(...pts.map(p=>p.v),0);
  const span=(max-min)||1;
  const s=svgEl(W,H,title||'폭포 차트');
  s.style.maxWidth='none';
  const gap=(W-padL-12)/n,bw=gap*0.6;
  const Y=v=>H-padB-((v-min)/span)*(H-padB-padT);
  pts.forEach((p,i)=>{
    const x=padL+i*gap+(gap-bw)/2;
    const y0=p.d==null?Y(0):Y(p.v-p.d),y1=Y(p.v);
    const top=Math.min(y0,y1),h=Math.max(Math.abs(y1-y0),1.5);
    const tone=p.d==null?'--accent':(p.d>=0?'--good':'--bad');
    svgNode(s,'rect',{x:x,y:p.d==null?y1:top,width:bw,
      height:p.d==null?Math.max(Y(min)-y1,1.5):h,rx:2,fill:'var('+tone+')'})
      .appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
        `${p.label}: ${fmt?fmt(p.v):fmtNum(p.v)}`+
        (p.d==null?'':` (${p.d>=0?'+':''}${fmt?fmt(p.d):fmtNum(p.d)})`);
    const lab=svgNode(s,'text',{x:x+bw/2,y:H-padB+14,'text-anchor':'middle',
      'font-size':9,fill:'var(--muted)'},String(p.label).slice(0,11));
    if(n>6)lab.setAttribute('transform',`rotate(-30 ${x+bw/2} ${H-padB+14})`)});
  return s;
}
/* 게이지 눈금 상한. 값·요구 중 큰 쪽의 1.2배를 1·1.2·1.5·2·2.5·3·4·5·6·8 계열의
   깔끔한 수로 올린다. 상한을 값에서 그대로 만들면 채움이 늘 같은 각도에 서서
   값이 바뀌어도 그림이 같아 보인다(실제로 그랬다). */
function niceTop(v){
  if(!(v>0))return 1;
  const e=Math.pow(10,Math.floor(Math.log10(v))),m=v/e;
  const k=[1,1.2,1.5,2,2.5,3,4,5,6,8,10].find(x=>x>=m-1e-9)||10;
  return k*e;
}
function gaugeTop(v,min){return niceTop(Math.max(v||0,min||0)*1.2)}
/* 게이지 (gauge 대응) */
function gauge(value,max,{title,note,tone,fmt,min}={}){
  /* 규제 비율 계기판. 눈금은 요구선의 절반에서 시작해 요구선이 왼쪽 1/3 에 서고,
     띠는 요구 미달(위반)·요구선부터 10% 여유까지(조기경보)·그 위(양호) 셋이다.
     값은 바늘이 가리키고 숫자는 가운데 크게 적는다. 요구선이 없으면 회색 띠 하나다. */
  const W=260,H=168,cx=130,cy=126,R=104,r=78;
  /* 요구선은 언제나 가운데다. 왼쪽 반은 요구선의 절반부터 요구선까지, 오른쪽 반은
     요구선부터 상한까지를 각각 선형으로 편다. 레버리지처럼 값이 요구선의 몇 배인
     지표는 상한이 커지지만 요구선 자리는 움직이지 않는다. 요구선이 없으면 한 척도다. */
  const lo=min!=null?min*0.5:0,hi=Math.max(max||0,value,min!=null?min*1.5:0)||1;
  const f=min==null?(v=>Math.max(0,Math.min(1,(v-lo)/((hi-lo)||1))))
    :(v=>v<=min?0.5*Math.max(0,(v-lo)/((min-lo)||1))
                :0.5+0.5*Math.min(1,(v-min)/((hi-min)||1)));
  const s=svgEl(W,H,title||'게이지');
  const P=(ra,an)=>[cx+ra*Math.cos(an),cy+ra*Math.sin(an)];
  const A=fr=>Math.PI+fr*Math.PI;
  const band=(f0,f1,col,op)=>{
    if(f1-f0<=0.0005)return;
    /* 부동소수 오차로 반원(0.5)이 0.5000…01 이 되면 large-arc 가 뒤집혀 띠가 깨진다. */
    const a0=A(f0),a1=A(f1),large=(f1-f0)>0.5+1e-6?1:0;
    const [x0,y0]=P(R,a0),[x1,y1]=P(R,a1),[x2,y2]=P(r,a1),[x3,y3]=P(r,a0);
    svgNode(s,'path',{d:`M${x0},${y0} A${R},${R} 0 ${large},1 ${x1},${y1} `+
      `L${x2},${y2} A${r},${r} 0 ${large},0 ${x3},${y3} Z`,fill:col,'fill-opacity':op==null?1:op})};
  const fm=min!=null?f(min):null,fw=min!=null?f(min*1.1):null;
  if(min!=null){band(0,fm,'var(--bad)',0.55);band(fm,fw,'var(--warn)',0.55);band(fw,1,'var(--good)',0.55)}
  else band(0,1,'var(--line)',1);
  /* 띠 경계선과 눈금 */
  [0,0.25,0.5,0.75,1].forEach(t=>{const an=A(t),[ax,ay]=P(r-3,an),[bx,by]=P(r-9,an);
    svgNode(s,'line',{x1:ax,y1:ay,x2:bx,y2:by,stroke:'var(--muted)','stroke-width':1})});
  const lab=(fr,txt,dy)=>{const an=A(fr),[tx,ty]=P(R+13,an);
    svgNode(s,'text',{x:Math.max(4,Math.min(W-4,tx)),y:ty+(dy||0),
      'text-anchor':tx<44?'start':tx>W-44?'end':fr<0.35?'end':fr>0.65?'start':'middle',
      'font-size':9.5,'font-weight':700,
      fill:'var(--text)'},txt)};
  if(min!=null){const an=A(fm),[ax,ay]=P(r-10,an),[bx,by]=P(R+6,an);
    svgNode(s,'line',{x1:ax,y1:ay,x2:bx,y2:by,stroke:'var(--text)','stroke-width':2.5});
    lab(fm,(fmt?fmt(min):fmtNum(min)),fm>0.2&&fm<0.8?-3:4)}
  /* 바늘 */
  const col='var(--'+(tone||'accent')+')';
  const [nx,ny]=P(R-4,A(f(value)));
  svgNode(s,'line',{x1:cx,y1:cy,x2:nx,y2:ny,stroke:col,'stroke-width':4,'stroke-linecap':'round'});
  svgNode(s,'circle',{cx:cx,cy:cy,r:6,fill:col});
  svgNode(s,'text',{x:cx,y:cy+36,'text-anchor':'middle','font-size':24,'font-weight':800,
    fill:'var(--text)'},fmt?fmt(value):fmtNum(value));
  svgNode(s,'text',{x:cx-R,y:cy+16,'text-anchor':'start','font-size':9,fill:'var(--muted)'},fmt?fmt(lo):fmtNum(lo));
  svgNode(s,'text',{x:cx+R,y:cy+16,'text-anchor':'end','font-size':9,fill:'var(--muted)'},fmt?fmt(hi):fmtNum(hi));
  const box=chartBox(s,title,note);
  if(min!=null)box.appendChild(rawEl('div','meta',
    `${T('위반')} < ${fmt?fmt(min):fmtNum(min)} · ${T('조기경보')} < ${fmt?fmt(min*1.1):fmtNum(min*1.1)} · ${T('양호')}`));
  return box;
}
/* KRI 카드 격자 (viz_advanced.kri_scorecard 대응. 스파크라인·등급 배지 포함) */
function kriCards(kris){
  const g=el('div');
  g.style.cssText='display:grid;gap:10px;margin-top:8px;'+
    'grid-template-columns:repeat(auto-fill,minmax(240px,1fr))';
  const tone={RED:'bad',AMBER:'warn',WATCH:'accent',GREEN:'good'};
  kris.forEach(k=>{
    const t=tone[k.grade]||'muted';
    const c=el('div');
    c.style.cssText='border:1px solid var(--'+t+');border-radius:7px;padding:9px 11px;'+
      'background:color-mix(in srgb, var(--'+t+') 9%, transparent)';
    const hd=el('div');hd.style.cssText='display:flex;align-items:center;gap:6px';
    const cat=rawEl('span','meta',k.category);cat.style.flex='1';
    hd.appendChild(cat);
    const bg=el('span');bg.textContent=k.grade;
    bg.style.cssText='font-size:9.5px;font-weight:700;color:var(--on-accent);'+
      'background:var(--'+t+');border-radius:9px;padding:2px 8px';
    hd.appendChild(bg);c.appendChild(hd);
    const nm=el('div',null,k.name);
    nm.style.cssText='font-size:12px;font-weight:600;margin-top:2px';c.appendChild(nm);
    const row=el('div');row.style.cssText='display:flex;align-items:flex-end;gap:8px';
    const val=el('div',null,k.actual_text);
    val.style.cssText='font-size:19px;font-weight:700;color:var(--'+t+');flex:none';
    row.appendChild(val);
    if(k.spark&&k.spark.length>=3){
      const sp=svgEl(104,30,k.name+' 12개월 추이');
      const mx=Math.max(...k.spark),mn=Math.min(...k.spark),sn=(mx-mn)||1;
      const pts=k.spark.map((v,i,a)=>
        `${(3+i*98/Math.max(a.length-1,1)).toFixed(1)},${(27-((v-mn)/sn)*24).toFixed(1)}`
      ).join(' ');
      svgNode(sp,'polyline',{points:pts,fill:'none',stroke:'var(--muted)','stroke-width':1.3});
      const last=k.spark[k.spark.length-1];
      svgNode(sp,'circle',{cx:101,cy:(27-((last-mn)/sn)*24).toFixed(1),r:2.6,
        fill:'var(--'+t+')'});
      sp.style.flex='1';row.appendChild(sp);
    }
    c.appendChild(row);
    const ft=el('div');ft.style.cssText='display:flex;gap:6px;margin-top:3px';
    const th=rawEl('span','meta',k.threshold_text);th.style.flex='1';ft.appendChild(th);
    if(k.trend)ft.appendChild(el('span','meta '+(eqv(k.trend,'악화')?'bad':'good'),
      '12M '+(eqv(k.trend,'악화')?'↘':'↗')+' '+k.trend));
    c.appendChild(ft);
    g.appendChild(c)});
  return g;
}

function meter(label,num,den,tone){
  const line=el('div');line.style.margin='8px 0';
  const head=el('div','meta');
  head.style.display='flex';head.style.justifyContent='space-between';
  head.appendChild(el('span',null,label));
  head.appendChild(el('span','mono '+(tone||''),`${num} / ${den}`));
  line.appendChild(head);
  const b=el('div','bar'),f=el('i');
  f.style.width=(den?num/den*100:0).toFixed(1)+'%';
  if(tone==='warn')f.style.background='var(--warn)';
  if(tone==='bad')f.style.background='var(--bad)';
  b.appendChild(f);line.appendChild(b);
  return line;
}

/* 색점 상태 큐 (의사결정·KRI) */
function dotlist(items){
  const w=el('div');
  items.forEach(x=>{
    const r=el('div');r.style.cssText=
      'display:flex;gap:9px;align-items:center;padding:6px 2px;'+
      'border-bottom:1px solid var(--line);font-size:11.5px';
    const dot=el('span');dot.style.cssText=
      'width:8px;height:8px;border-radius:50%;flex:none;background:var(--'+
      (x.tone||'muted')+')';
    r.appendChild(dot);
    const lab=el('span',null,x.label);lab.style.flex='1';r.appendChild(lab);
    if(x.right)r.appendChild(el('span','meta '+(x.tone||''),x.right));
    w.appendChild(r)});
  return w;
}

/* 백테스트 예외 달력 (영업일 1칸, 예외는 위반색) */
function calheat(f){
  const i=frameIdx(f);
  const c=el('div','card');
  c.appendChild(el('h3',null,'백테스팅 예외 달력'));
  const wrap=el('div');
  wrap.style.cssText='display:flex;flex-wrap:wrap;gap:3px';
  let nEx=0;
  f.rows.slice().sort((a,b)=>String(a[i.obs_date]).localeCompare(String(b[i.obs_date])))
   .forEach(r=>{
    const ex=!!r[i.exception];if(ex)nEx++;
    const d=el('span');
    d.title=`${r[i.obs_date]} · 손익 ${fmtMoney(r[i.pnl])} · VaR ${fmtMoney(r[i.var_99])}`+
            (ex?' · 예외':'');
    d.style.cssText='width:11px;height:11px;border-radius:3px;background:'+
      (ex?'var(--bad)':'var(--chip)')+';border:1px solid var(--line)';
    wrap.appendChild(d)});
  c.appendChild(wrap);
  c.appendChild(el('div','meta',
    `예외 ${nEx}건 / 관측 ${f.rows.length}일 (신호등 구간은 원장 zone 열)`));
  c.appendChild(srcMeta(f));
  return c;
}

/* 손익 대 VaR 경계 (관측일 순 이중 곡선, 예외는 점) */
function pnlChart(f){
  const i=frameIdx(f);
  const rows=f.rows.slice().sort((a,b)=>
    String(a[i.obs_date]).localeCompare(String(b[i.obs_date])));
  const w=920,h=200,padL=10,padR=10,padT=10,padB=10;
  const pnl=rows.map(r=>r[i.pnl]),neg=rows.map(r=>-r[i.var_99]);
  const all=pnl.concat(neg);
  const max=Math.max(...all),min=Math.min(...all),span=(max-min)||1;
  const x=k=>padL+k*(w-padL-padR)/Math.max(rows.length-1,1);
  const y=v=>h-padB-((v-min)/span)*(h-padT-padB);
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg');
  svg.setAttribute('viewBox',`0 0 ${w} ${h}`);svg.setAttribute('class','spark');
  svg.style.height='200px';
  [[pnl,'var(--accent)'],[neg,'var(--bad)']].forEach(([vs,col])=>{
    const pl=document.createElementNS(ns,'polyline');
    pl.setAttribute('points',vs.map((v,k)=>`${x(k).toFixed(1)},${y(v).toFixed(1)}`).join(' '));
    pl.setAttribute('fill','none');pl.setAttribute('stroke',col);
    pl.setAttribute('stroke-width',col.includes('bad')?'1.4':'1.8');
    if(col.includes('bad'))pl.setAttribute('stroke-dasharray','5 3');
    svg.appendChild(pl)});
  rows.forEach((r,k)=>{
    if(!r[i.exception])return;
    const dot=document.createElementNS(ns,'circle');
    dot.setAttribute('cx',x(k));dot.setAttribute('cy',y(r[i.pnl]));
    dot.setAttribute('r','3.5');dot.setAttribute('fill','var(--bad)');
    svg.appendChild(dot)});
  const c=el('div','card');
  c.appendChild(el('h3',null,'일별 손익 대 VaR 경계 (99%)'));
  c.appendChild(svg);
  c.appendChild(srcMeta(f));
  return c;
}

/* 프레임 → 그룹 합계 (잘린 프레임이면 합계가 모집단이 아님을 호출자가 안다) */
function groupSum(f,keyCol,valCol){
  const i=frameIdx(f),m=new Map();
  f.rows.forEach(r=>{
    const k=r[i[keyCol]];
    const cur=m.get(k)||{sum:0,n:0};
    cur.sum+=(r[i[valCol]]||0);cur.n++;m.set(k,cur)});
  return [...m.entries()].map(([k,v])=>({key:k,sum:v.sum,n:v.n}))
    .sort((a,b)=>b.sum-a.sum);
}

/* ---- 부문별 분석 차트 (원장이 있는 부문에만 그린다) ---- */
const DOMAIN_CHARTS={
  'PRD-RDM':root=>{
    /* 전량이 실린 프레임만 그린다. DQ 판정 원장은 표본이라 분포를 말하지 못한다. */
    const g=el('div','agrid');
    const sc=D.data['rdm_source_contract'];
    if(sc&&sc.shown>=sc.total){const i=frameIdx(sc);
      const bad=new Set(sc.rows.filter(r=>r[i.status]!=='PASS').map(r=>r[i.source_system]));
      g.appendChild(hbars(groupSum(sc,'source_system','actual_rows').map(x=>({
        label:String(x.key),value:x.sum,sub:TC(x.n,'건'),tone:bad.has(x.key)?'bad':undefined})),
        {title:'원천 시스템별 수신 행수',money:false,share:true,src:srcMeta(sc)}))}
    const cm=D.data['rdm_canonical_map'];
    if(cm&&cm.shown>=cm.total){
      g.appendChild(hbars(groupSum(cm,'status',null).map(x=>({label:String(x.key),value:x.n,
        tone:x.key==='mapped'?'good':'bad'})),
        {title:'표준코드 매핑 상태',money:false,share:true,src:srcMeta(cm)}))}
    if(g.children.length){splitGrid(g);root.appendChild(g)}
  },
  'PRD-RWA':root=>{
    const sk=capitalSankey();if(sk)root.appendChild(sk);
    const sa=D.data['rwa_sa_bucket'];
    if(sa){const i=frameIdx(sa);
      root.appendChild(hbars(sa.rows.map(r=>({
        label:`${r[i.asset_class]} · RW ${(r[i.risk_weight]*100).toFixed(0)}%`,
        value:r[i.rwa],sub:`EAD ${fmtMoney(r[i.ead])}`}))
        .sort((a,b)=>b.value-a.value),
        {title:'위험가중자산 구성 (표준방법 자산군×위험가중치)',src:srcMeta(sa)}))}
    const irb=D.data['rwa_irb_pool'];
    if(irb){const i=frameIdx(irb);
      root.appendChild(hbars(irb.rows.map(r=>({
        label:`${r[i.asset_class]} · PD ${r[i.pd_band]}`,
        value:r[i.rwa],sub:`평균 RW ${(r[i.rw_average]*100).toFixed(0)}%`}))
        .sort((a,b)=>b.value-a.value).slice(0,10),
        {title:'내부등급법 풀별 위험가중자산 (PD 구간)',src:srcMeta(irb)}))}
  },
  'PRD-MKT':root=>{
    const bt=D.data['mkt_backtest_exception'];
    if(bt){root.appendChild(pnlChart(bt));root.appendChild(calheat(bt))}
    const ipv=D.data['mkt_ipv'];
    if(ipv){const i=frameIdx(ipv);
      const open=ipv.rows.filter(r=>r[i.is_break]);
      root.appendChild(hbars(open.sort((a,b)=>b[i.days_open]-a[i.days_open])
        .slice(0,8).map(r=>({label:`${r[i.trade_id]} · ${r[i.source]}`,
          value:r[i.days_open],sub:`차이 ${fmtMoney(r[i.diff])}`,
          tone:r[i.days_open]>=5?'bad':'warn'})),
        {title:'독립가격검증(IPV) 미해소 (경과일 상위)',money:false,
         src:srcMeta(ipv,TP('미해소',TC(open.length,'건')))}))}
  },
  'PRD-ECL':root=>{
    const f=D.data['ecl_result'];
    if(!f)return;
    const g=groupSum(f,'stage','ecl');
    root.appendChild(hbars(g.map(x=>({
      label:`Stage ${x.key}${x.key===2?' (SICR 전이)':x.key===3?' (손상)':''}`,
      value:x.sum,sub:`${x.n.toLocaleString()}건`,
      tone:x.key===3?'bad':x.key===2?'warn':undefined})),
      {title:'기대신용손실 구성 (단계별)',share:true,src:srcMeta(f)}));
  },
  'PRD-CRM':root=>{
    const f=D.data['crm_ews_signal'];
    if(!f)return;
    const i=frameIdx(f),g=groupSum(f,'level','ead');
    root.appendChild(hbars(g.map(x=>({
      label:`조기경보 ${x.key}`,value:x.sum,sub:`${x.n.toLocaleString()}건`,
      tone:eqv(x.key,'경보')?'bad':eqv(x.key,'주의')?'warn':undefined})),
      {title:'조기경보 단계별 익스포저(EAD)',share:true,src:srcMeta(f)}));
  },
  'PRD-ALM':root=>{
    const f=D.data['alm_lcr_item'];
    if(!f)return;
    const i=frameIdx(f);
    root.appendChild(hbars(f.rows.map(r=>({
      label:`${r[i.section]} · ${r[i.category]}`,value:Math.abs(r[i.weighted]),
      sub:`적용률 ${(r[i.factor]*100).toFixed(0)}%`,
      tone:r[i.section]==='OUTFLOW'?'warn':undefined}))
      .sort((a,b)=>b.value-a.value),
      {title:'유동성커버리지비율 구성 (가중 후 금액)',src:srcMeta(f)}));
  },
  'PRD-OPR':root=>{
    const f=D.data['opr_loss_event'];
    if(f){const g=groupSum(f,'event_type','net_loss');
      root.appendChild(hbars(g.map(x=>({label:x.key,value:x.sum,
        sub:`${x.n.toLocaleString()}건`})),
        {title:'운영손실 순손실 구성 (사건유형별)',share:true,src:srcMeta(f)}))}
    const k=D.data['opr_kri'];
    if(k){const i=frameIdx(k);
      const c=el('div','card');
      c.appendChild(el('h3',null,'핵심리스크지표(KRI) 상태'));
      c.appendChild(dotlist(k.rows.map(r=>({
        label:r[i.kri_name],
        right:`${fmtNum(r[i.value])} / ${T('경보')} ${fmtNum(r[i.threshold_red])}`,
        tone:r[i.status]==='red'?'bad':r[i.status]==='amber'?'warn':'good'}))));
      c.appendChild(srcMeta(k));root.appendChild(c)}
  },
};


/* ---- 00 콕핏 (관제탑) ----
   상황실 벽면처럼 읽는다. 위에 부문 상태 라이트, 아래 세 구역: 경보 피드 ·
   자본 경로와 역스트레스 · 게이지와 한도 소진, 그 아래 감사원장 티커.
   수치는 전부 payload 원장에서 오고 화면은 배치만 한다. */
function gotoScreen(label){
  const b=[...document.querySelectorAll('nav button')].find(x=>x.dataset.ko===label);
  if(b)b.click();
}
function screenLink(label){
  const a=rawEl('button','to',T(label)+' →');
  a.type='button';a.style.cssText='background:none;border:none;padding:0;cursor:pointer;'+
    'font:inherit;color:var(--lineage);font-size:10px;font-weight:650';
  a.onclick=e=>{e.stopPropagation();gotoScreen(label)};
  return a;
}
/* 인사이트 문장마다 어느 화면에서 이어 보는지. 문장은 규칙이 만들고 화면
   이름은 문장의 주제어로 고른다. */
function insightTarget(t){
  if(/한도/.test(t))return '한도관리';
  if(/역스트레스/.test(t))return '역스트레스';
  if(/위기/.test(t))return '위기상황';
  if(/예외/.test(t))return '예외·조치';
  if(/가격검증/.test(t))return '가격검증·IPV';
  if(/자체검증|서식/.test(t))return '검증';
  return '종합보고서';
}
function cockpit(root){
  const K=D.kpis;
  const word=t=>t==='bad'?'위반':t==='warn'?'주의':t==='good'?'양호':'참고';
  /* --- 부문 상태 라이트 --- */
  const lights=el('div','lights');
  const lm0=D.limits,li0=frameIdx(lm0);
  const nbr=lm0.rows.filter(r=>limitBreached(r[li0.severity])).length;
  const nwr=lm0.rows.filter(r=>r[li0.severity]==='WARN').length;
  [['자본',K[0]&&K[0].tone],['위기상황',K[1]&&K[1].tone],
   ['한도',nbr?'bad':nwr?'warn':'good'],['유동성',K[3]&&K[3].tone],
   ['자체검증(2선)',K[4]&&K[4].tone],['서식 대사',K[5]&&K[5].tone]]
  .forEach(([nm,tone])=>{
    const t=tone==='neutral'?'':tone||'';
    lights.appendChild(rawEl('span','light '+t,T(nm)+' · '+T(word(t))))});
  root.appendChild(lights);

  /* --- KPI 타일 (원장 KPI 그대로) --- */
  const g=el('div','grid');
  K.forEach(k=>{const c=el('div','card kpi');
    c.appendChild(el('div','lab',k.label));
    c.appendChild(el('div','val '+(k.tone||''),k.value));
    c.appendChild(el('div','sub',k.sub));
    c.appendChild(el('div','ln','↗ 계보 · '+k.lineage));
    g.appendChild(c)});
  root.appendChild(g);

  /* --- 관제 3구역 --- */
  const ctl=el('div','ctl');
  /* 왼쪽: 경보 피드 (인사이트 + 예외 스트림) */
  const left=el('div');
  const ins=cockpitInsights();
  const fc=el('div','card');
  fc.appendChild(el('h3',null,'인사이트 (한계 위반·미해소 예외·검증 상태)'));
  const feed=el('div','feed');
  ins.forEach(x=>{
    const it=el('div','feeditem');
    const tone=x.tone==='bad'?'bad':x.tone==='warn'?'warn':'good';
    it.appendChild(rawEl('span','sev '+tone,T(word(tone))));
    const body=el('div');
    body.appendChild(rawEl('div',null,x.t));
    body.appendChild(screenLink(insightTarget(x.t)));
    it.appendChild(body);feed.appendChild(it)});
  if(!ins.length)feed.appendChild(el('div','meta','규칙이 뽑은 문장이 없다.'));
  fc.appendChild(feed);
  left.appendChild(fc);
  const exq=D.data['gov_exception_action'];
  if(exq){const xi=frameIdx(exq);
    const c=el('div','card');
    c.appendChild(el('h3',null,'예외 스트림 (자동상계 금지)'));
    const f2=el('div','feed');
    exq.rows.slice(0,6).forEach(r=>{
      const it=el('div','feeditem');
      const tone=eqv(r[xi.severity],'중대')?'bad':'warn';
      it.appendChild(rawEl('span','sev '+tone,r[xi.severity]));
      const body=el('div');
      body.appendChild(rawEl('div',null,r[xi.exception_id]+' · '+r[xi.finding]));
      body.appendChild(rawEl('div','to',r[xi.status]+' · '+T('기한')+' '+TC(r[xi.due_days],'일')));
      it.appendChild(body);f2.appendChild(it)});
    c.appendChild(f2);
    if(exq.shown<exq.total)c.appendChild(el('div','meta',
      `표시 6건 / 전체 ${exq.total.toLocaleString()}건 (예외·조치 화면에서 전량)`));
    c.appendChild(screenLink('예외·조치'));
    left.appendChild(c)}
  ctl.appendChild(left);

  /* 가운데: 자본 경로 + 역스트레스 미터 */
  const mid=el('div');
  const cp=D.data['st_capital_path'];
  if(cp){const i=frameIdx(cp);
    const scenarios=[...new Set(cp.rows.map(r=>r[i.scenario]))];
    const quarters=[...new Set(cp.rows.map(r=>r[i.quarter]))];
    const series=scenarios.map(sc=>({name:sc,
      values:quarters.map(q=>{const r=cp.rows.find(x=>x[i.scenario]===sc&&
        x[i.quarter]===q);return r?r[i.cet1_ratio]:null})}));
    const c=el('div','card');
    c.appendChild(el('h3',null,'위기상황 보통주자본비율 경로 (3시나리오)'));
    c.appendChild(multiLine(series,quarters,0.08));
    const tr=(K[1]||{});
    c.appendChild(rawEl('div','meta',T('저점')+' '+tr.value+' · '+(tr.sub||'')));
    c.appendChild(srcMeta(cp));
    mid.appendChild(c)}
  const rv=D.reverse_stress;
  if(rv){const c=el('div','card');
    c.appendChild(el('h3',null,'역스트레스 (임계까지의 거리)'));
    c.appendChild(severityMeter(rv));
    c.appendChild(el('div','meta',
      `심도 ${rv.critical_severity.toFixed(3)}에서 ${rv.metric.toUpperCase()} `+
      `${(rv.target_ratio*100).toFixed(0)}% 붕괴 · 함의 GDP `+
      `${(rv.implied_gdp_shock*100).toFixed(2)}% · LGD +`+
      `${(rv.implied_lgd_addon*100).toFixed(2)}%p`));
    c.appendChild(screenLink('역스트레스'));
    mid.appendChild(c)}
  ctl.appendChild(mid);

  /* 오른쪽: 게이지 넷 + 한도 소진 상위 */
  const right=el('div');
  const gz=el('div','gauges');
  const alm=D.data['alm_result'];
  if(alm){const ai=frameIdx(alm);
    ['LCR','NSFR'].forEach(m=>{
      const r=alm.rows.find(x=>x[ai.metric]===m);if(!r)return;
      const v=r[ai.value],mn=r[ai.minimum];
      const c=el('div','card');
      c.appendChild(gauge(v,gaugeTop(v,mn),{title:m,min:mn,
        tone:mn!=null&&v<mn?'bad':'good',fmt:x=>pctv(x,1)}));
      gz.appendChild(c)})}
  const cs=D.data['cap_stack'];
  if(cs){const ci=frameIdx(cs);
    const r=cs.rows.find(x=>x[ci.tier]==='CET1');
    if(r){const v=r[ci.ratio],rq=r[ci.required];
      const c=el('div','card');
      c.appendChild(gauge(v,gaugeTop(v,rq),{title:'CET1',min:rq,
        tone:v<rq?'bad':'good',fmt:x=>pctv(x,2)}));
      gz.appendChild(c)}}
  const S=D.sim;
  if(S&&S.leverage){const v=S.leverage.ratio,rq=S.leverage.required;
    const c=el('div','card');
    c.appendChild(gauge(v,gaugeTop(v,rq),{title:'레버리지',min:rq,
      tone:v<rq?'bad':'good',fmt:x=>pctv(x,2)}));
    gz.appendChild(c)}
  right.appendChild(gz);
  const lm=D.limits_full||D.limits,li2=frameIdx(lm);
  const lc=el('div','card');
  lc.appendChild(el('h3',null,'한도 소진 상위'));
  lm.rows.slice().sort((a,b)=>b[li2.utilisation]-a[li2.utilisation]).slice(0,6)
    .forEach(r=>lc.appendChild(utilRow(r[li2.limit]+' · '+r[li2.bucket],
      r[li2.utilisation],limitTone(r[li2.severity]),r[li2.severity])));
  lc.appendChild(screenLink('한도관리'));
  right.appendChild(lc);
  ctl.appendChild(right);
  root.appendChild(ctl);

  /* --- AI 에이전트 활동 로그 (관제 데스크와 같은 패널) --- */
  const MD=dkModel();
  if(MD&&MD.events.length){const lc2=el('div','card');const lh=rawEl('div','dk-lab');
    lh.appendChild(rawEl('span',null,T('AI 에이전트 활동 로그')+' · '+TC(MD.events.length,'건')));lh.appendChild(rawEl('span','dk-live','LIVE'));lc2.appendChild(lh);
    root.appendChild(lc2);dkLiveLog(lc2,MD,{rows:8,short:true});lc2.appendChild(screenLink('AI 관제 데스크'))}

  /* --- 감사원장 티커 (headline 값과 근거) --- */
  const al=D.data['val_audit_ledger'];
  if(al){const i=frameIdx(al);
    const tk=el('div','ticker');
    const want=['bis.cet1','bis.tier1','bis.total','leverage','rwa.final_total',
      'ecl.pit_weighted','alm.lcr','alm.nsfr'];
    want.forEach(id=>{const r=al.rows.find(x=>x[i.figure_id]===id);if(!r)return;
      const v=r[i.value];
      const txt=(typeof v==='number')?(Math.abs(v)<10?pctv(v,2):fmtMoney(v)):String(v);
      const sp=el('span');sp.appendChild(rawEl('span','mono',id));
      sp.appendChild(rawEl('b',null,txt));sp.title=r[i.citation];
      tk.appendChild(sp)});
    root.appendChild(tk)}

  /* --- 통제 진행 + 의사결정 큐 --- */
  const two=el('div');two.style.cssText=
    'display:grid;gap:12px;grid-template-columns:1.4fr 1fr';
  if(window.matchMedia('(max-width:900px)').matches)
    two.style.gridTemplateColumns='1fr';
  const sa=D.data['rwa_sa_bucket'];
  if(sa){const i=frameIdx(sa);
    two.appendChild(hbars(sa.rows.map(r=>({
      label:`${r[i.asset_class]} · RW ${(r[i.risk_weight]*100).toFixed(0)}%`,
      value:r[i.rwa]})).sort((a,b)=>b.value-a.value).slice(0,7),
      {title:'위험가중자산 구성 (표준방법)',src:srcMeta(sa)}))}
  const ctlc=el('div','card');
  ctlc.appendChild(el('h3',null,'통제 진행 (증빙·대사·검증)'));
  const ev=D.evidence_nodes,evi=frameIdx(ev);
  ctlc.appendChild(meter('증빙 계보 완결',
    ev.rows.filter(r=>eqv(r[evi.status],'완결')).length,ev.rows.length));
  const rc=D.reconciliation,rci=frameIdx(rc);
  ctlc.appendChild(meter('집계·대사 통과',
    rc.rows.filter(r=>r[rci.status]==='PASS').length,rc.rows.length));
  const vl=D.validation,vli=frameIdx(vl);
  const nfail=vl.rows.filter(r=>r[vli.status]==='FAIL').length;
  ctlc.appendChild(meter('자체검증 PASS',
    vl.rows.filter(r=>r[vli.status]==='PASS').length,vl.rows.length,
    nfail?'bad':undefined));
  const ap=D.approvals,api=frameIdx(ap);
  const pend=ap.rows.filter(r=>!eqv(r[api.decision],'승인'));
  ctlc.appendChild(el('h3',null,'의사결정 큐'));
  ctlc.appendChild(dotlist((pend.length?pend:ap.rows).slice(0,6).map(r=>({
    label:`${r[api.subject_type]} · ${r[api.subject_id]}`,
    right:r[api.decision],
    tone:eqv(r[api.decision],'승인')?'good':eqv(r[api.decision],'반려')?'bad':'warn'}))));
  if(ap.shown<ap.total)ctlc.appendChild(el('div','meta',
    `표시 범위 (승인 원장 ${ap.total.toLocaleString()}건 중 ${ap.shown.toLocaleString()}건)`));
  two.appendChild(ctlc);
  root.appendChild(two);

  const c1=el('div','card');c1.appendChild(el('h3',null,'증빙 계보 · 7단계 (단계를 누르면 상세)'));
  const flow=el('div','flow');
  const drill=el('div');                     /* 드릴다운 패널 (PLT-018) */
  D.evidence_nodes.rows.forEach((r,i)=>{
    const [ , nid, stage, label, ref, status]=r;
    const n=el('div','node');n.style.cursor='pointer';
    n.appendChild(el('b',null,`0${i+1} ${stage}`));
    n.appendChild(el('div',null,label));
    const s=el('div');s.appendChild(pill(status,
      eqv(status,'완결')?'good':eqv(status,'검토')?'warn':'bad'));
    n.appendChild(s);flow.appendChild(n);
    n.onclick=()=>{
      drill.innerHTML='';
      const d=el('div','note');
      d.textContent=`단계 ${stage} · ${label} (참조 ${ref||'-'} · 상태 ${status} · 노드 ${nid})`;
      drill.appendChild(d);
      /* 실행 간 대조 (실은 실행 전부의 지문·규모를 나란히 (버전 diff)) */
      const runs=Object.keys(RUNS).sort();
      drill.appendChild(table({columns:
        ['기준일','실행 ID','산출 지문','제출 서식','원장 행수','3선 게이트'],
        rows:runs.map(a=>{const m=RUNS[a].meta,iv=RUNS[a].independent;
          return [a,m.run_id,m.digest.slice(0,16),
                  RUNS[a].forms.length,m.n_rows,iv.status]}),
        total:runs.length,shown:runs.length},{numeric:false}));
      if(runs.length>1){
        const uniq=new Set(runs.map(a=>RUNS[a].meta.digest));
        drill.appendChild(el('div','meta',uniq.size===1
          ?'실행 간 산출 지문 동일'
          :`실행 간 산출 지문 ${uniq.size}종 (실행 ${runs.length}건)`));
      }
    };
    if(i<D.evidence_nodes.rows.length-1)flow.appendChild(el('span','arrow','→'));
  });
  c1.appendChild(flow);
  c1.appendChild(drill);
  c1.appendChild(table(D.evidence_edges));
  root.appendChild(c1);

  const c2=el('div','card');c2.appendChild(el('h3',null,'집계·대사 예외 큐 (자동상계 금지)'));
  c2.appendChild(table(D.reconciliation,{rowClass:r=>r[8]==='FAIL'?'':null}));
  c2.appendChild(el('h3',null,'원천 인터페이스 계약 (Interface Watch)'));
  c2.appendChild(table(D.contracts));
  root.appendChild(c2);

  const c3=el('div','card');c3.appendChild(el('h3',null,'의사결정 큐 · 4-Eyes 승인'));
  c3.appendChild(table(D.approvals));
  root.appendChild(c3);
}
/* 소진율 한 줄. 라벨 · 실척도 막대(경영 경계와 한도선) · 값과 심각도 */
function utilRow(label,u,tone,sev){
  const row=el('div','bullet');
  const lab=rawEl('span','bl',label);lab.title=label;row.appendChild(lab);
  const bar=el('span','ubar');bar.style.width='100%';
  const cap=1.2;
  const fill=el('i',tone==='good'?'':tone);
  fill.style.width=(Math.min(u,cap)/cap*100).toFixed(1)+'%';
  bar.appendChild(fill);
  const m1=el('em','soft');m1.style.left=(0.9/cap*100).toFixed(1)+'%';bar.appendChild(m1);
  const m2=el('em');m2.style.left=(1/cap*100).toFixed(1)+'%';bar.appendChild(m2);
  row.appendChild(bar);
  row.appendChild(rawEl('span','bv '+(tone==='good'?'':tone),pctv(u,1)+(sev?' '+sev:'')));
  return row;
}
/* 역스트레스 심도 미터. 0~1(심각) 눈금 위에 임계 심도를 찍는다. */
function severityMeter(rv){
  return fluidChart((W,H)=>{
    const padL=8,padR=8;
    const s=svgEl(W,H,'역스트레스 임계 심도');s.style.maxWidth='none';
    const x=v=>padL+Math.max(0,Math.min(1,v))*(W-padL-padR);
    svgNode(s,'rect',{x:padL,y:22,width:W-padL-padR,height:8,rx:2,fill:'var(--chip)'});
    const cv=Math.min(rv.critical_severity,1);
    svgNode(s,'rect',{x:padL,y:22,width:Math.max(0,x(cv)-padL),height:8,rx:2,
      fill:rv.critical_severity<1?'var(--bad)':'var(--good)'});
    [0,0.25,0.5,0.75,1].forEach(t=>{
      svgNode(s,'line',{x1:x(t),x2:x(t),y1:30,y2:36,stroke:'var(--muted)','stroke-width':1});
      svgNode(s,'text',{x:x(t),y:48,'text-anchor':t===1?'end':t===0?'start':'middle','font-size':10,
        fill:'var(--muted)'},t===1?'severe 1.0':t.toFixed(2))});
    svgNode(s,'line',{x1:x(cv),x2:x(cv),y1:12,y2:34,stroke:'var(--text)','stroke-width':2});
    svgNode(s,'text',{x:x(cv)+(cv<0.5?4:-4),y:10,'text-anchor':cv<0.5?'start':'end','font-size':11,
      'font-weight':700,fill:'var(--text)'},T('임계')+' '+rv.critical_severity.toFixed(4));
    return s;
  },{ratio:54/560,minH:54,maxH:54,seed:560});
}

/* ---- 정형 조회 스튜디오 (라이브) ---- */
const STATE = {killed: false, killScope: '전사', approved: {}, history: {},
  labelOverrides: {}};

function viewSelect(onChange, filterFn){
  const sel=el('select','sel');
  Object.values(D.view_meta).filter(filterFn||(()=>true))
    .sort((a,b)=>a.domain.localeCompare(b.domain))
    .forEach(v=>{const o=el('option');o.value=v.view_id;
      o.textContent=`${v.domain} · ${v.view_name}`;sel.appendChild(o)});
  sel.onchange=()=>onChange(sel.value);
  return sel;
}
function chips(items, onPick){
  const box=el('div','chips');
  items.forEach(t=>{const b=el('button','chip',t);
    b.onclick=()=>onPick(t);box.appendChild(b)});
  return box;
}

function structured(root){
  /* 질문 노트북. 위에 질의창 하나, 아래에 답 셀이 쌓인다. 첫 셀은 지금 치는
     질문(즉시 다시 컴파일), 그 아래는 실행이 실어 온 조회계획(차단 시연 포함).
     오른쪽 레일은 이 노트가 읽는 원장과 통제 상태다. */
  const qbox=el('div','qbox');
  let viewId=(D.demo_queries[0]||{}).view_id||Object.keys(D.view_meta)[0];
  const sel=viewSelect(v=>{viewId=v;syncMeta();run()});
  sel.value=viewId;
  const input=el('input','input');
  input.type='text';
  input.placeholder='예) 연체일수 30 이상 그리고 잔액 100억 이상';
  input.value=(D.demo_queries[0]||{}).utterance||'';
  qbox.appendChild(sel);qbox.appendChild(input);
  root.appendChild(qbox);
  const presetBox=el('div');root.appendChild(presetBox);

  const nb=el('div','nb');
  const cells=el('div');
  const rail=el('div','rail');
  nb.appendChild(cells);nb.appendChild(rail);
  root.appendChild(nb);
  const live=el('div','cell on');
  const q=el('div','q');
  q.appendChild(rawEl('span','no','01'));
  const qt=rawEl('span',null,'');q.appendChild(qt);
  live.appendChild(q);
  const metaLine=el('div','meta');live.appendChild(metaLine);
  const pane=el('div');live.appendChild(pane);
  cells.appendChild(live);

  /* 실행이 실어 온 조회계획. 같은 엔진이 만든 계획이라 화면이 다시 계산하지
     않고 그대로 보인다. 차단된 계획도 숨기지 않는다. */
  (D.plans||[]).forEach((pl,k)=>{
    const c=el('div','cell');
    const qq=el('div','q');
    qq.appendChild(rawEl('span','no',String(k+2).padStart(2,'0')));
    qq.appendChild(rawEl('span',null,pl.utterance));
    c.appendChild(qq);
    const stp=el('div','steps');
    (pl.steps||[]).forEach(([kk,val])=>{const b2=el('div','step');
      b2.appendChild(el('b',null,kk));b2.appendChild(rawEl('div',null,String(val)));stp.appendChild(b2)});
    c.appendChild(stp);
    const m=el('div','meta');
    m.appendChild(document.createTextNode(T('조회 지문')+' '+pl.hash+' · '+T('계획')+' '+pl.plan_id+' · '));
    m.appendChild(pill(pl.status==='validated'?'Read-only 실행':'차단',
      pl.status==='validated'?'good':'bad'));
    c.appendChild(m);
    c.appendChild(rawEl('div','mono','AST: '+pl.ast));
    if(pl.block_reason)c.appendChild(rawEl('div','note bad',T('차단 사유')+' ('+pl.block_reason+')'));
    if(pl.status==='validated'&&pl.result&&pl.result.columns.length){
      c.appendChild(rawEl('div','ans',
        `${T('모집단')} ${(pl.n_rows||0).toLocaleString()}${T('건')} · ${T('미리보기')} ${pl.result.shown}${T('행')}`));
      c.appendChild(table(pl.result))}
    const again=el('button','btn','이 질문으로 다시 조회');again.type='button';
    again.onclick=()=>{if(D.view_meta[pl.view_id]){viewId=pl.view_id;sel.value=viewId;syncMeta()}
      input.value=pl.utterance;run();live.scrollIntoView({behavior:'smooth',block:'start'})};
    c.appendChild(again);
    cells.appendChild(c)});

  function syncMeta(){
    const v=D.view_meta[viewId];
    presetBox.innerHTML='';
    const mine=D.demo_queries.filter(q2=>q2.view_id===viewId).map(q2=>q2.utterance);
    const usable=v.fields.filter(f=>f.permitted&&f.min_aggregation===1);
    const num=usable.filter(f=>D.data[v.table_ref].rows.some(
      r=>typeof r[D.data[v.table_ref].columns.indexOf(f.field_name)]==='number'));
    const fallback=[];
    if(num.length>=2)fallback.push(`${num[0].korean} 0 초과 그리고 ${num[1].korean} 0 이상`);
    usable.slice(0,2).forEach(f=>fallback.push(`${f.korean} 0 이상`));
    /* 차단 시연. 마스킹 필드가 있으면 그것을 조건으로 쓰는 문장을 하나 준다.
       통제가 실제로 걸리는 걸 눈으로 보여주는 게 시연의 핵심이다. */
    const masked=v.fields.find(f=>f.masking!=='none'||!f.permitted);
    fallback.push(masked
      ? `${masked.korean} X0001  ← 차단 시연`
      /* 마스킹 필드가 없는 View라도 차단 경로는 보여줄 수 있어야 한다.
         조건 없는 문장은 전건 조회로 통과하지 않는다. */
      : '전부 다 보여줘  ← 차단 시연');
    presetBox.appendChild(chips(mine.concat(fallback),t=>{
      input.value=t.replace(/\s*←.*$/,'');run()}));
    metaLine.textContent=
      `View ${v.view_id} · 원장 ${v.table_ref} · 조회 가능 필드 `+
      `${v.fields.filter(f=>f.permitted).length}/${v.fields.length} · 화면 내 데이터 `+
      `${v.embedded_rows.toLocaleString()}행 (모집단 ${v.total_rows.toLocaleString()}행) · 행 상한 ${v.row_limit}`;
    /* 레일: 이 노트의 출처 */
    rail.innerHTML='';
    const r1=el('div','card');
    r1.appendChild(el('h3',null,'이 노트의 출처'));
    const kv=el('div','kv');
    [['View',v.view_id],['원장',v.table_ref],['조회 가능 필드',
      `${v.fields.filter(f=>f.permitted).length}/${v.fields.length}`],
     ['화면 내 데이터',`${v.embedded_rows.toLocaleString()} / ${v.total_rows.toLocaleString()}`],
     ['행 상한',String(v.row_limit)]].forEach(([k,val])=>{
      kv.appendChild(rawEl('b',null,T(k)));kv.appendChild(rawEl('span','mono',val))});
    r1.appendChild(kv);
    rail.appendChild(r1);
    const r2=el('div','card');
    r2.appendChild(el('h3',null,'조회 거버넌스'));
    const masks=v.fields.filter(f=>f.masking!=='none').length;
    const denied=v.fields.filter(f=>!f.permitted).length;
    const agg=v.fields.filter(f=>f.min_aggregation>1).length;
    r2.appendChild(dotlist([
      {label:T('Read-only 실행'),tone:'good'},
      {label:T('필드 정책')+' · '+T('차단')+' '+denied,tone:denied?'warn':'good'},
      {label:T('PII 마스킹')+' '+masks,tone:masks?'warn':'good'},
      {label:T('집계 최소단위')+' '+agg,tone:agg?'warn':'good'}]));
    rail.appendChild(r2);
    const gs=gateState();
    const r3=el('div','card');
    r3.appendChild(el('h3',null,'검증 상태'));
    r3.appendChild(dotlist([
      {label:`${T('자체검증 (2선)')} FAIL ${gs.n.FAIL} · WARN ${gs.n.WARN}`,tone:gs.n.FAIL?'bad':'warn'},
      {label:`${T('상시 독립검증 (3선)')} ${T(gs.iv.status)}`,tone:gs.ok?'good':'bad'}]));
    rail.appendChild(r3);
  }

  function run(){
    const v=D.view_meta[viewId];
    qt.textContent=input.value||T('조회');
    const plan=RY.compileQuery(input.value,{viewId:v.view_id,asof:D.meta.asof,
      fields:v.fields, population:v.view_name});
    const res=RY.execute(plan, D.data[v.table_ref], v.row_limit);
    renderLivePlan(pane, res.plan, res, v);
  }
  input.addEventListener('input',run);
  syncMeta();run();
}

function renderLivePlan(pane, plan, res, v){
  pane.innerHTML='';
  const c=el('div','card');
  const killed=killedFor(v.domain);       /* 범위형 (부문 밖 조회는 산다) */
  const st=el('div','steps');
  const cond=plan.conditions.map(RY.describe).join(' ∧ ')||'-';
  [['01 의도',plan.utterance.slice(0,40)||'조회'],['02 기준일',plan.asof],
   ['03 모집단',v.view_name],['04 조건',cond],['05 정책',plan.policy]]
   .forEach(([k,val])=>{const b=el('div','step');
     b.appendChild(el('b',null,k));b.appendChild(el('div',null,val));st.appendChild(b)});
  c.appendChild(st);

  const m=el('div','meta');
  m.appendChild(document.createTextNode('조회 지문 '+plan.query_hash+' · 계획 '+plan.plan_id+' · '));
  m.appendChild(pill(killed?'비상정지 (실행 차단)'
    :plan.status==='validated'?'Read-only 실행':'차단',
    killed?'bad':plan.status==='validated'?'good':'bad'));
  c.appendChild(m);
  c.appendChild(el('div','mono','AST: '+plan.ast));
  if(plan.block_reason)c.appendChild(el('div','note','차단 사유 ('+plan.block_reason+')'));
  if(killed)c.appendChild(el('div','note',
    'Kill Switch가 걸려 있어 신규 조회를 실행하지 않는다. 진행 중이던 결정론적 계산은 완료 후 중단된다.'));

  if(plan.status==='validated'&&!killed){
    c.appendChild(el('h3',null,
      `고정 컬럼 결과 · 모집단 ${plan.n_rows.toLocaleString()}건`));
    const src=D.data[v.table_ref];
    c.appendChild(table({table:src.table,columns:res.columns,
      labels:res.columns.map(x=>colLabel(src,src.columns.indexOf(x))),
      rows:res.rows,total:plan.n_rows,shown:res.rows.length}));
    if(v.embedded_rows<v.total_rows)c.appendChild(el('div','meta',
      `※ 화면에는 원장 ${v.total_rows.toLocaleString()}행 중 ${v.embedded_rows.toLocaleString()}행이 실려 있다. 위 건수는 그 범위 기준이다.`));
  }
  pane.appendChild(c);
}

/* ---- 비정형 Adaptive UI (라이브) ---- */
function adaptive(root){

  const bar=el('div','toolbar');
  let viewId=(D.demo_prompts[0]||{}).view_id||Object.keys(D.view_meta)[0];
  const sel=viewSelect(v=>{viewId=v;syncMeta();run()});
  sel.value=viewId;
  const ta=el('textarea','input');
  ta.rows=2;
  ta.placeholder='예) 자산군별 기여도를 막대차트로 보여주고 아래에 EAD·위험가중치 검토 표를 배치해줘. 상위 10건.';
  ta.value=(D.demo_prompts[0]||{}).prompt||'';
  bar.appendChild(sel);bar.appendChild(ta);
  root.appendChild(bar);

  const presetBox=el('div');root.appendChild(presetBox);
  const fieldHint=el('div','meta');root.appendChild(fieldHint);
  const pane=el('div');root.appendChild(pane);

  function syncMeta(){
    const v=D.view_meta[viewId];
    presetBox.innerHTML='';
    const mine=D.demo_prompts.filter(q=>q.view_id===viewId).map(q=>q.prompt);
    /* 예시 문장은 열 타입을 보고 만든다. 앞에서 4개를 자르면 기준일·식별자
       같은 열이 문장에 들어가 막대에 값 열이 없거나 라벨이 전부 같은,
       요청 의도가 드러나지 않는 레이아웃이 된다 (검수 지적). */
    const frame=D.data[v.table_ref];
    const fi={};frame.columns.forEach((c,k)=>{fi[c]=k});
    const usable=v.fields.filter(f=>f.permitted&&f.masking==='none'
      &&f.field_name in fi);
    const distinct=f=>new Set(frame.rows.slice(0,50)
      .map(r=>r[fi[f.field_name]])).size>1;
    const nums=usable.filter(f=>frame.rows.some(
      r=>typeof r[fi[f.field_name]]==='number')&&distinct(f));
    const cats=usable.filter(f=>frame.rows.some(
      r=>typeof r[fi[f.field_name]]==='string')&&distinct(f));
    const fallback=[];
    if(cats[0]&&nums[0])fallback.push(
      `${cats[0].korean}별 ${nums[0].korean} 기여도를 막대차트로 보여주고 아래에 `+
      `${nums.slice(0,3).map(f=>f.korean).join('·')} 검토 표를 배치해줘. 상위 10건.`);
    if(nums[0])fallback.push(`${nums[0].korean} 추이를 보여줘`);
    if(nums.length>=2)fallback.push(
      `${nums.slice(0,3).map(f=>f.korean).join('와 ')}를 카드로 보여줘`);
    else if(cats[0]&&nums[0])fallback.push(
      `${cats[0].korean}와 ${nums[0].korean}를 카드로 보여줘`);
    presetBox.appendChild(chips(mine.concat(fallback),t=>{ta.value=t;run()}));
    fieldHint.textContent='사용 가능한 열 '+v.fields
      .filter(f=>f.permitted&&f.masking==='none').map(f=>f.korean).join(' · ');
  }
  function run(){
    const v=D.view_meta[viewId];
    const pr=RY.compose(ta.value,{viewId:v.view_id,fields:v.fields,
      rowLimit:v.row_limit});
    renderProposal(pane, pr, v, run);
  }
  ta.addEventListener('input',run);
  syncMeta();run();
}

function renderProposal(pane, pr, v, rerun){
  pane.innerHTML='';
  const approved=STATE.approved[v.view_id];
  const c=el('div','card');
  c.appendChild(el('h3',null,pr.proposal_id+' · '+v.view_name));
  const st=el('div','steps');
  [['필드 권한',pr.field_policy_pass],['스키마·단위',pr.schema_pass],
   ['집계 최소단위',pr.aggregation_pass],
   ['사람 적용승인',!!(approved&&approved.proposal_id===pr.proposal_id)]]
   .forEach(([k,val])=>{const b=el('div','step');
     b.appendChild(el('b',null,k));const d=el('div');d.appendChild(ok(val));
     b.appendChild(d);st.appendChild(b)});
  c.appendChild(st);
  const m=el('div','meta');
  m.appendChild(document.createTextNode('제안 레이아웃 '));
  m.appendChild(el('span','mono',pr.layout_text));
  c.appendChild(m);

  const acts=el('div','toolbar');
  const bPrev=el('button','btn','미리보기 생성');
  const bApp=el('button','btn primary','승인 적용');
  const bRb=el('button','btn','Rollback');
  /* 비상정지는 이 탭에도 미친다. 정형 조회만 막고 여기를 열어 두면
     "정지"가 화면 절반에만 걸린 통제가 된다. */
  bApp.disabled=!pr.all_pass||killedFor(v.domain);
  bRb.disabled=!STATE.history[v.view_id]||!STATE.history[v.view_id].length;
  acts.appendChild(bPrev);acts.appendChild(bApp);acts.appendChild(bRb);
  c.appendChild(acts);

  const status=el('div','meta');
  status.appendChild(pill(
    approved&&approved.proposal_id===pr.proposal_id?'승인 적용':
    pr.all_pass?'미리보기 · 승인 대기':'정책 거부',
    approved&&approved.proposal_id===pr.proposal_id?'good':
    pr.all_pass?'warn':'bad'));
  c.appendChild(status);

  if(pr.rejected_fields.length)c.appendChild(el('div','note',
    '차단된 열 '+pr.rejected_fields.join(', ')+' (미승인 필드는 레이아웃에 세울 수 없다)'));
  else if(!pr.aggregation_pass)c.appendChild(el('div','note',
    '집계 최소단위 위반 (마스킹 필드를 행 단위 열로 세울 수 없다)'));
  else if(!pr.schema_pass)c.appendChild(el('div','note',
    '승인된 열을 하나도 짚지 못했다. 위 "사용 가능한 열"의 이름을 문장에 포함할 것'));

  /* 거부 사유는 화면에 적는다. alert()은 샌드박스 iframe에서 차단되므로
     승인이 거부돼도 아무 말 없이 끝난다. 거부 사실을 보지 못한 채 다음 단계로 넘어간다. */
  const errBox=el('div','note bad');errBox.hidden=true;
  c.appendChild(errBox);

  const previewBox=el('div');
  c.appendChild(previewBox);
  pane.appendChild(c);

  function draw(applied){
    previewBox.innerHTML='';
    if(killedFor(v.domain)){previewBox.appendChild(el('div','note',
      'Kill Switch가 걸려 있어 미리보기·승인을 실행하지 않는다.'));return}
    if(!pr.all_pass){previewBox.appendChild(el('div','note',
      '정책검증 미통과. 미리보기를 그리지 않는다.'));return}
    previewBox.appendChild(el('h3',null,
      applied?'승인 적용 화면':'미리보기 (운영 반영 전)'));
    renderBlocks(previewBox, pr, v);
  }
  bPrev.onclick=()=>{errBox.hidden=true;draw(false);};
  bApp.onclick=()=>{
    try{
      const a=RY.approve(pr,'리스크관리부장');
      (STATE.history[v.view_id]=STATE.history[v.view_id]||[])
        .push(STATE.approved[v.view_id]||null);
      STATE.approved[v.view_id]=a;
      errBox.hidden=true;
      rerun();
    }catch(e){
      errBox.textContent='승인 거부 ('+e.message+')';
      errBox.hidden=false;
    }
  };
  bRb.onclick=()=>{
    const h=STATE.history[v.view_id]||[];
    STATE.approved[v.view_id]=h.pop()||null;
    rerun();
  };
  if(approved&&approved.proposal_id===pr.proposal_id)draw(true);
  else if(pr.all_pass)draw(false);
  else draw(false);
}

function renderBlocks(box, pr, v){
  const frame=D.data[v.table_ref];
  const idx={};frame.columns.forEach((c,i)=>{idx[c]=i});
  const lab=c=>colLabel(frame, idx[c]);          /* 물리명 → 표시명 */
  const cols=pr.columns.filter(c=>c in idx);
  let numCol=cols.find(c=>frame.rows.some(r=>typeof r[idx[c]]==='number'));
  /* "기여도를 막대로"처럼 값 열이 문장에 없으면 요청한 레이아웃 자체가
     사라진다. 이 View의 승인·비마스킹 숫자 열 중 첫 번째로 그리되,
     기본 열을 썼다는 사실을 블록에 공시한다. 조용한 대체는 없다. */
  let numFallback=false;
  if(!numCol){
    const ok=new Set(v.fields.filter(f=>f.permitted&&f.masking==='none')
      .map(f=>f.field_name));
    numCol=frame.columns.find(c=>ok.has(c)&&
      frame.rows.some(r=>typeof r[idx[c]]==='number'));
    if(numCol)numFallback=true;
  }
  const isLabelish=c=>c!==numCol&&
    frame.rows.some(r=>typeof r[idx[c]]==='string')&&
    new Set(frame.rows.slice(0,50).map(r=>r[idx[c]])).size>1; /* 고유값 1개는 라벨이 아니다 */
  let labCol=cols.find(isLabelish)||frame.columns.find(isLabelish)||
    cols.find(c=>c!==numCol&&frame.rows.some(r=>typeof r[idx[c]]==='string'));
  let rows=frame.rows.slice();
  if(numCol)rows.sort((a,b)=>(b[idx[numCol]]||0)-(a[idx[numCol]]||0));
  rows=rows.slice(0,pr.row_limit);
  const sub={table:frame.table,columns:cols,labels:cols.map(lab),
             rows:rows.map(r=>cols.map(c=>r[idx[c]])),
             total:frame.total,shown:rows.length};

  /* 블록 순서는 프롬프트에 나온 순서 그대로다. 사용자가 "위에 차트, 아래에 표"
     라고 쓰면 그 순서로 배치돼야 레이아웃이 바뀐 것으로 읽힌다.
     배치는 2열 그리드다: 차트(막대·추이)는 반 폭으로 나란히 서고, 카드 줄과
     표는 전체 폭을 쓴다. 실무 요청("차트 옆에 차트, 아래 검토 표")의 기본
     구도다. 좁은 화면은 1열로 내려간다. */
  const grid=el('div','blocks');
  const blkHead=(kind,text,phys)=>{
    const h=el('div','blkhead');
    const b=el('span','pill',kind);
    h.appendChild(b);
    const t=el('span',null,text);if(phys)t.title=phys;
    h.appendChild(t);
    return h;
  };
  pr.blocks.forEach(([viz,title])=>{
    const blk=el('div','blk viz-'+viz);  /* 'bar' 원클래스는 막대 트랙(.bar)과 충돌한다 */
    if(viz==='kpi'){
      const g=el('div','grid');
      cols.slice(0,4).forEach(cName=>{
        const j=idx[cName];
        const nums=rows.map(r=>r[j]).filter(x=>typeof x==='number');
        const card=el('div','card kpi');
        const kl=el('div','lab',lab(cName));kl.title=cName;
        card.appendChild(kl);
        if(nums.length){
          const sum=nums.reduce((a,b)=>a+b,0);
          card.appendChild(el('div','val',fmtMoney(sum)));
          card.appendChild(el('div','sub',
            `평균 ${fmtMoney(sum/nums.length)} · 최대 ${fmtMoney(Math.max(...nums))} · ${nums.length}건`));
        } else {
          card.appendChild(el('div','val',String(rows.length)+'행'));
          card.appendChild(el('div','sub','건수'));
        }
        card.appendChild(el('div','ln','↗ 원장 · '+v.table_ref+'.'+cName));
        g.appendChild(card)});
      blk.appendChild(blkHead('카드',title||'핵심 지표'));
      blk.appendChild(g);
    } else if(viz==='bar'&&numCol){
      blk.appendChild(blkHead('막대',`${title} · ${lab(numCol)}`,numCol));
      if(numFallback)blk.appendChild(el('div','meta',
        `값 열이 문장에 없어 이 View의 기본 값 열(${lab(numCol)})로 그렸다. 다른 열은 문장에 이름을 적으면 된다`));
      const top=rows.slice(0,10).map((r,i)=>({
        label:labCol?esc(r[idx[labCol]]):'#'+(i+1),
        value:r[idx[numCol]]||0,
        phys:labCol}));
      /* 상위 밖은 버리지 않고 합쳐 보인다. 조용한 절단 금지 */
      if(rows.length>10){
        const rest=rows.slice(10).reduce((a,r)=>a+(r[idx[numCol]]||0),0);
        top.push({label:`그 외 ${rows.length-10}건`,value:rest,tone:'warn'});
      }
      blk.appendChild(barList(top));
    } else if(viz==='line'&&numCol){
      blk.appendChild(blkHead('추이',`${title} · ${lab(numCol)}`,numCol));
      if(numFallback)blk.appendChild(el('div','meta',
        `값 열이 문장에 없어 이 View의 기본 값 열(${lab(numCol)})로 그렸다`));
      blk.appendChild(areaLine(rows.map(r=>r[idx[numCol]]||0).slice(0,60),
        {label:lab(numCol)}));
    } else if((viz==='bar'||viz==='line')&&!numCol){
      /* 숫자 열이 안 잡혔는데 차트를 조용히 표로 바꾸면 사용자는 요청이
         무시된 줄 모른다. 무엇이 빠졌고 어떻게 고치는지 그 자리에 적는다. */
      blk.appendChild(blkHead(viz==='bar'?'막대':'추이',title||''));
      blk.appendChild(el('div','note',
        (viz==='bar'?'막대차트':'추이')+'는 숫자 열이 필요하다. 문장에 값 열'+
        '(예: '+v.fields.filter(f=>f.permitted&&f.masking==='none')
          .slice(0,3).map(f=>f.korean).join(' · ')+')을 함께 적으면 그린다.'));
      blk.classList.add('viz-table');
    } else {
      blk.appendChild(blkHead('표',title||'검토 표'));
      blk.appendChild(table(sub));
      blk.classList.add('viz-table');
    }
    grid.appendChild(blk);
  });
  box.appendChild(grid);
  box.appendChild(el('div','meta',
    `원장 ${v.table_ref} · 화면 내 ${frame.shown.toLocaleString()}행`+
    (frame.shown<frame.total?` (모집단 ${frame.total.toLocaleString()}행 중)`:' 전량')+
    ` · 정렬 ${numCol?lab(numCol)+' 내림차순':'원장 순'}`));
}

function sparkline(values, title, phys){
  const w=680,h=120,pad=6;
  const max=Math.max(...values,0),min=Math.min(...values,0);
  const span=(max-min)||1;
  const pts=values.slice(0,60).map((v,i,arr)=>{
    const x=pad+i*(w-2*pad)/Math.max(arr.length-1,1);
    const y=h-pad-((v-min)/span)*(h-2*pad);
    return `${x.toFixed(1)},${y.toFixed(1)}`}).join(' ');
  const box=el('div');
  const mt=el('div','meta',title);if(phys)mt.title=phys;
  box.appendChild(mt);
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg');
  svg.setAttribute('viewBox',`0 0 ${w} ${h}`);
  svg.setAttribute('class','spark');
  const pl=document.createElementNS(ns,'polyline');
  pl.setAttribute('points',pts);
  pl.setAttribute('fill','none');
  pl.setAttribute('stroke','var(--accent)');
  pl.setAttribute('stroke-width','2');
  svg.appendChild(pl);box.appendChild(svg);
  return box;
}


/* ---- E 위기상황: 심각도별 전 단계 산출과정 ---- */
const TRACE_BLOCKS=['거시','충격축','신용파라미터','신용RWA','시장','은행계정금리',
  '운영','유동성','손익','자본','RWA합계','비율','판정'];

function traceRows(){
  const f=D.data['st_calc_trace'];
  if(!f)return null;
  const i={};f.columns.forEach((c,k)=>{i[c]=k});
  return {f,i};
}
function stressDeepDive(root){
  const T=traceRows();
  if(!T){root.appendChild(el('div','note','추적표가 없다.'));return}
  const {f,i}=T;

  const scenarios=[...new Set(f.rows.map(r=>r[i.scenario]))];
  const quarters=[...new Set(f.rows.map(r=>r[i.quarter]))];
  let scenario=scenarios[scenarios.length-1], quarter=quarters[0];
  const collapsed=new Set();

  /* 저점 분기 = 선택 시나리오의 보통주자본비율 최솟값 분기 */
  function troughQuarter(sc){
    let best=null,bv=Infinity;
    f.rows.forEach(r=>{
      if(r[i.scenario]===sc&&eqv(r[i.step],'보통주자본비율')&&r[i.value]<bv){
        bv=r[i.value];best=r[i.quarter]}});
    return best;
  }
  quarter=troughQuarter(scenario)||quarters[0];

  const bar=el('div','toolbar');
  const scBox=el('div','chips');
  scenarios.forEach(sc=>{const b=el('button','chip',sc);
    b.onclick=()=>{scenario=sc;quarter=troughQuarter(sc)||quarters[0];draw()};
    scBox.appendChild(b)});
  const qsel=el('select','sel');
  quarters.forEach(q=>{const o=el('option');o.value=q;o.textContent=q;qsel.appendChild(o)});
  qsel.onchange=()=>{quarter=qsel.value;draw()};
  const btnTrough=el('button','btn','저점 분기로');
  btnTrough.onclick=()=>{quarter=troughQuarter(scenario);draw()};
  bar.appendChild(scBox);bar.appendChild(qsel);bar.appendChild(btnTrough);
  root.appendChild(bar);

  const pane=el('div');root.appendChild(pane);

  function pick(sc,q,step){
    const r=f.rows.find(x=>x[i.scenario]===sc&&x[i.quarter]===q&&x[i.step]===step);
    return r?r[i.value]:null;
  }
  function fmtUnit(v,u){
    if(v===null)return '-';
    if(u==='ratio')return (v*100).toFixed(4)+'%';
    if(u==='count')return fmtNum(v);
    return fmtNum(v);
  }

  function draw(){
    [...scBox.children].forEach(b=>b.classList.toggle('on',b.textContent===scenario));
    qsel.value=quarter;
    pane.innerHTML='';

    /* --- 심각도 비교: 같은 분기, 모든 시나리오 --- */
    const cmp=el('div','card');
    cmp.appendChild(el('h3',null,`심각도 비교 · ${quarter}`));
    /* 비율 열은 %로 환산해 둔다. 0.0819를 그대로 두면 금액 열과 자릿수가
       섞여 읽히지 않는다. 열 이름에 단위를 박아 오해를 없앤다. */
    const pc=v=>v===null?null:v*100;
    cmp.appendChild(table({
      columns:['시나리오','충격 심도','PD(충격) %','LGD(충격) %','충당금 전입',
               '트레이딩 손익','운영손실','당기순이익','RWA 합계','LCR %',
               'CET1 %','총자본비율 %','요구치 충족'],
      rows:scenarios.map(sc=>[sc,
        pick(sc,quarter,'충격 심도 (severity)'),
        pc(pick(sc,quarter,'PD (충격 후)')),
        pc(pick(sc,quarter,'LGD (충격 후)')),
        pick(sc,quarter,'충당금 전입'),
        pick(sc,quarter,'트레이딩 손익 합계'),
        pick(sc,quarter,'운영손실 (연간)'),
        pick(sc,quarter,'당기순이익'),
        pick(sc,quarter,'위험가중자산 합계'),
        pc(pick(sc,quarter,'유동성커버리지비율')),
        pc(pick(sc,quarter,'보통주자본비율')),
        pc(pick(sc,quarter,'총자본비율')),
        pick(sc,quarter,'요구치 충족')===1?'충족':'침범']),
      total:scenarios.length,shown:scenarios.length}));
    pane.appendChild(cmp);

    /* --- CET1 경로: 시나리오별 --- */
    const path=el('div','card');
    path.appendChild(el('h3',null,'보통주자본비율 경로 · 심각도별'));
    const series=scenarios.map(sc=>({name:sc,
      values:quarters.map(q=>pick(sc,q,'보통주자본비율'))}));
    const req=pick(scenario,quarter,'보통주자본 요구비율');
    path.appendChild(multiLine(series,quarters,req));
    pane.appendChild(path);

    /* --- 전 단계 워터폴 --- */
    const steps=f.rows.filter(r=>r[i.scenario]===scenario&&r[i.quarter]===quarter)
                      .sort((a,b)=>a[i.seq]-b[i.seq]);
    TRACE_BLOCKS.forEach(bk=>{
      const rows=steps.filter(r=>r[i.block]===bk);
      if(!rows.length)return;
      const c=el('div','card');
      const h=el('button','blockhead');
      h.appendChild(el('span','bnum',String(TRACE_BLOCKS.indexOf(bk)+1).padStart(2,'0')));
      h.appendChild(document.createTextNode(' '+bk));
      h.appendChild(el('small',null,`${rows.length}단계`));
      const body=el('div');
      const open=!collapsed.has(bk);
      h.onclick=()=>{collapsed.has(bk)?collapsed.delete(bk):collapsed.add(bk);draw()};
      c.appendChild(h);
      if(open){
        body.appendChild(table({
          columns:['#','단계','산출값','단위','산식','투입값','근거'],
          rows:rows.map(r=>[r[i.seq],r[i.step],
            fmtUnit(r[i.value],r[i.unit]),r[i.unit],r[i.formula],
            r[i.inputs],r[i.citation]]),
          total:rows.length,shown:rows.length},{numeric:false}));
        c.appendChild(body);
      }
      pane.appendChild(c);
    });

  }
  draw();
}

function multiLine(series, labels, threshold){
  return fluidChart((W,H)=>multiLineSvg(series,labels,threshold,W,H),
    {ratio:240/900,minH:200,maxH:340,seed:900});
}
function multiLineSvg(series, labels, threshold, w, h){
  const padL=56,padR=88,padT=12,padB=26;
  const all=series.flatMap(s=>s.values).filter(v=>v!==null);
  if(threshold!==null&&threshold!==undefined)all.push(threshold);
  const max=Math.max(...all),min=Math.min(...all);
  const span=(max-min)||1;
  const x=k=>padL+k*(w-padL-padR)/Math.max(labels.length-1,1);
  const y=v=>h-padB-((v-min)/span)*(h-padT-padB);
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg');
  svg.setAttribute('viewBox',`0 0 ${w} ${h}`);
  svg.setAttribute('class','spark');
  svg.style.height=h+'px';
  /* ok·watch·danger·engine (상태 3색 + 엔진 파랑 (v9.5.0 역할 팔레트)) */
  const colors=['#44d19d','#f6bb56','#fb6472','#42a9ff'];
  /* 세로 눈금 넷. 값 라벨이 있어야 축이 척도로 읽힌다. */
  [0,1/3,2/3,1].forEach(t=>{const v=min+span*t;
    const l=document.createElementNS(ns,'line');
    l.setAttribute('x1',padL);l.setAttribute('x2',w-padR);
    l.setAttribute('y1',y(v));l.setAttribute('y2',y(v));
    l.setAttribute('stroke','currentColor');l.setAttribute('opacity','.08');
    svg.appendChild(l);
    const tx=document.createElementNS(ns,'text');
    tx.setAttribute('x',padL-6);tx.setAttribute('y',y(v)+3);
    tx.setAttribute('text-anchor','end');tx.setAttribute('font-size','10');
    tx.setAttribute('fill','currentColor');tx.setAttribute('opacity','.6');
    tx.textContent=(v*100).toFixed(1)+'%';svg.appendChild(tx)});
  if(threshold!==null&&threshold!==undefined){
    const l=document.createElementNS(ns,'line');
    l.setAttribute('x1',padL);l.setAttribute('x2',w-padR);
    l.setAttribute('y1',y(threshold));l.setAttribute('y2',y(threshold));
    l.setAttribute('stroke','currentColor');l.setAttribute('stroke-dasharray','4 3');
    l.setAttribute('opacity','.5');svg.appendChild(l);
    const t=document.createElementNS(ns,'text');
    t.setAttribute('x',padL+4);t.setAttribute('y',y(threshold)+12);
    t.setAttribute('fill','currentColor');t.setAttribute('font-size','10');
    t.setAttribute('opacity','.7');
    t.textContent=`${T('요구')} ${(threshold*100).toFixed(2)}%`;svg.appendChild(t);
  }
  series.forEach((s,si)=>{
    const pts=s.values.map((v,k)=>v===null?null:`${x(k)},${y(v)}`)
                      .filter(Boolean).join(' ');
    const pl=document.createElementNS(ns,'polyline');
    pl.setAttribute('points',pts);pl.setAttribute('fill','none');
    pl.setAttribute('stroke',colors[si%colors.length]);
    pl.setAttribute('stroke-width','2');svg.appendChild(pl);
    /* 저점에 점을 찍는다. 경로의 뜻은 저점이 어디냐다. */
    let mi=-1,mv=Infinity;
    s.values.forEach((v,k)=>{if(v!==null&&v<mv){mv=v;mi=k}});
    if(mi>=0&&mv<(s.values[0]==null?Infinity:s.values[0])){
      const c=document.createElementNS(ns,'circle');
      c.setAttribute('cx',x(mi));c.setAttribute('cy',y(mv));c.setAttribute('r','3.5');
      c.setAttribute('fill',colors[si%colors.length]);svg.appendChild(c)}
    const last=s.values[s.values.length-1];
    const t=document.createElementNS(ns,'text');
    t.setAttribute('x',x(labels.length-1)+6);t.setAttribute('y',y(last)+3);
    t.setAttribute('font-size','10');
    t.setAttribute('fill',colors[si%colors.length]);
    t.textContent=s.name;svg.appendChild(t);
  });
  labels.forEach((lb,k)=>{
    if(k%2)return;
    const t=document.createElementNS(ns,'text');
    t.setAttribute('x',x(k));t.setAttribute('y',h-8);
    t.setAttribute('text-anchor','middle');t.setAttribute('font-size','10');
    t.setAttribute('fill','currentColor');t.setAttribute('opacity','.6');
    t.textContent=lb;svg.appendChild(t);
  });
  return svg;
}

/* ---- 부문 뷰 ---- */
function domain(root, product, title, lead){
  if(lead)root.appendChild(el('p','lead',lead));
  /* 캡처(v9.5.0)식 분석 모듈 (이 부문 원장이 payload에 있으면 그린다) */
  if(DOMAIN_CHARTS[product])DOMAIN_CHARTS[product](root);
  const wrap=el('div','split');
  const list=el('div','list');const pane=el('div');
  const rows=D.catalog.filter(r=>r.product===product);
  rows.forEach((r,i)=>{
    const b=el('button');b.appendChild(document.createTextNode(r.korean));
    b.appendChild(el('small',null,`${r.name} · ${r.rows.toLocaleString()}행 · ${r.columns}열`));
    b.onclick=()=>{[...list.children].forEach(x=>x.classList.remove('on'));
      b.classList.add('on');renderTable(pane,r)};
    list.appendChild(b);
    if(i===0){b.classList.add('on');renderTable(pane,r)}
  });
  wrap.appendChild(list);wrap.appendChild(pane);splitGrid(wrap);root.appendChild(wrap);
}
/* 원장 하나를 그림으로도 말한다. 실무진 보고서가 그리는 것을 화면도 그린다.
   부문별 전용 차트(DOMAIN_CHARTS)는 그 부문의 헤드라인을 다루고, 여기는 **선택한
   원장 그 자체**를 다룬다. 원장 107장을 손으로 차트 붙이는 대신 스펙에서 축을
   고른다. 새 원장이 늘어도 자동으로 그려진다.

   축 선택 규칙: 범주형 1열(카디널리티 2~24) × 금액/수치 1열. 규칙에 맞는 축이
   없으면 그리지 않는다. 축을 고를 수 없는 원장에 차트를 붙이면 잘못 읽힌다. */
function autoChart(f,r){
  /* 미리보기(12행)로 분포를 그리면 원장을 잘못 말한다. 2,980행 익스포저
     원장의 12행짜리 막대는 표본이지 분포가 아니다. 전량이 실린 프레임
     (D.data, 107장 중 92장)을 우선 쓰고, 그것이 잘려 있으면 그리지 않는다.
     "축이 없어서" 안 그리는 것과 "표본이라 못 그리는" 것은 다르고, 후자를
     그럴듯하게 그리는 쪽이 더 나쁘다. */
  const full=D.data&&D.data[r.name];
  if(full&&full.shown>=full.total)f=full;
  else if(!f||f.shown<f.total)return null;
  if(!f||!f.rows||f.rows.length<2)return null;
  const cols=f.columns;
  const isNum=i=>f.rows.some(x=>typeof x[i]==='number');
  const uniq=i=>new Set(f.rows.map(x=>x[i])).size;
  /* 기준일·식별자 축은 범주가 아니다. 그리면 의미 없는 막대가 된다 */
  const skip=/(_id|asof|date|digest|hash|note|detail|reason)$/i;
  let cat=-1;
  for(let i=0;i<cols.length;i++){
    if(isNum(i)||skip.test(cols[i]))continue;
    const u=uniq(i);
    if(u>=2&&u<=24){cat=i;break}}
  if(cat<0)return null;
  /* 수치축은 **우선순위 순**으로 고른다. 컬럼 순서로 첫 매치를 잡으면
     `n_exposures`가 `rwa`보다 앞에 있다는 이유로 RWA 원장이 "익스포저 수"를
     그린다. 실제로 그랬다. 건수는 금액이 하나도 없을 때만 쓴다. */
  const PREF=[/^rwa$|_rwa$|^rwa_/i, /^ead|_ead$/i, /exposure_amount|^amount$|_amount$/i,
              /^balance$|_balance$/i, /^ecl$|_ecl$/i, /loss$/i, /notional/i,
              /^value$|_value$/i, /ratio$|share$/i, /^n_|count$/i];
  const nums=cols.map((c,i)=>i).filter(i=>isNum(i)&&!skip.test(cols[i]));
  let val=-1;
  for(const rx of PREF){const hit=nums.find(i=>rx.test(cols[i]));
    if(hit!=null){val=hit;break}}
  if(val<0&&nums.length)val=nums[0];
  if(val<0)return null;

  /* 범주형이 하나 더 있고 그것이 cat 보다 성기면 상위 묶음으로 쓴다. 묶음이
     있으면 트리맵이 2단이 되어 "어느 묶음의 어느 항목인지"를 같이 말한다.
     cat 선택 규칙은 건드리지 않는다. 묶음만 얹는다. */
  const uCat=uniq(cat);
  let grp=-1;
  for(let i=0;i<cols.length;i++){
    if(i===cat||isNum(i)||skip.test(cols[i]))continue;
    const u=uniq(i);
    if(u>=2&&u<=8&&u<uCat){grp=i;break}}

  const agg=new Map();
  f.rows.forEach(x=>{
    const g=grp>=0?String(x[grp]):null;
    const k=String(x[cat]),v=typeof x[val]==='number'?x[val]:0;
    const key=g==null?k:g+'\x00'+k;
    const e=agg.get(key);
    if(e)e.value+=v;else agg.set(key,{group:g,label:k,value:v})});
  let items=[...agg.values()]
    .filter(x=>x.value!==0).sort((a,b)=>Math.abs(b.value)-Math.abs(a.value));
  if(items.length<2)return null;
  const label=(i)=>colLabel(f,i);
  const axis=grp>=0?`${label(grp)} > ${label(cat)}`:label(cat);
  const note=`축 ${axis} × ${label(val)} (스펙에서 자동 선택) · `+
    `원장 전량 ${f.total.toLocaleString()}행 집계`;
  const title=`${r.korean} (${label(val)} 구성)`;
  /* 전부 같은 부호면 구성비를 넓이로 읽는 편이 낫다. 그 외는 막대다 */
  const allPos=items.every(x=>x.value>0);
  if(allPos&&items.length<=24)return donut(items,{title,note});
  return bars(items.slice(0,14),{title,note});
}

function renderTable(pane,r){
  pane.innerHTML='';
  const c=el('div','card');
  c.appendChild(el('h3',null,`${r.korean} · ${r.name}`));
  /* 입도·기본키 문구는 라벨만 옮긴다. 입도 본문·기본키 컬럼명은 TableSpec
     이 정본이라 옮기면 스펙과 화면의 이름이 갈라진다. 수치가 섞인 문장은
     통째로 카탈로그에 넣을 수 없어(값이 원장마다 다르다) 라벨을 따로 잇는다. */
  c.appendChild(rawEl('div','meta',`${T('입도')} (${r.grain})`));
  c.appendChild(rawEl('div','meta',
    `${T('기본키')} ${r.pk} · ${T('외래키')} ${r.fk} · ${T('컬럼')} ${r.columns}`));
  const f=D.previews[r.name];
  if(f){
    const ch=autoChart(f,r);
    if(ch){const box=el('div');box.style.cssText='margin:8px 0 12px';
      box.appendChild(ch);c.appendChild(box)}
    c.appendChild(table(f));
  }else c.appendChild(el('div','note','미실체화 테이블'));
  pane.appendChild(c);
}

/* ---- 감독보고 ---- */
function regulatory(root){
  /* 서식 검증 요약. 실패가 있으면 그 부문만 띠로 보인다. */
  if(D.forms.length){const c=el('div','card');
    c.appendChild(el('h3',null,'서식 검증 상태'));
    const fails=D.forms.filter(f=>f.n_failed>0);
    const sum=k=>D.forms.reduce((a,f)=>a+(f[k]||0),0);
    c.appendChild(statTiles([
      {label:T('서식'),value:D.forms.length},
      {label:T('검증 통과 서식'),value:D.forms.length-fails.length,tone:'good'},
      {label:T('검증 실패 서식'),value:fails.length,tone:fails.length?'bad':'good'},
      {label:T('검증 항목'),value:sum('n_checks'),sub:T('실패')+' '+sum('n_failed')}],{money:false}));
    const secs=[...new Set(fails.map(f=>f.section))];
    if(secs.length)c.appendChild(shareStrips(secs.map(sc=>{const fs=D.forms.filter(f=>f.section===sc);
      return {label:sc,items:[
        {label:T('통과'),value:fs.filter(f=>!f.n_failed).length,tone:'good'},
        {label:T('실패'),value:fs.filter(f=>f.n_failed>0).length,tone:'bad'}]}})));
    root.appendChild(c)}
  const wrap=el('div','split');
  const list=el('div','list');const pane=el('div');
  let sec=null;
  D.forms.forEach((f,i)=>{
    if(f.section!==sec){sec=f.section;list.appendChild(el('div','listsec',sec))}
    const b=el('button');b.appendChild(document.createTextNode(`${f.form_no} ${f.form_name}`));
    b.appendChild(el('small',null,`${f.form_id} · ${f.frequency} · ${f.n_lines}행 · 검증 ${f.n_checks}건 실패 ${f.n_failed}`));
    b.onclick=()=>{[...list.children].forEach(x=>x.classList.remove('on'));
      b.classList.add('on');renderForm(pane,f)};
    list.appendChild(b);
    if(i===0){b.classList.add('on');renderForm(pane,f)}
  });
  wrap.appendChild(list);wrap.appendChild(pane);splitGrid(wrap);root.appendChild(wrap);
  const c=el('div','card');c.appendChild(el('h3',null,'서식 자체 대사'));
  c.appendChild(table(D.form_checks,{rowClass:r=>r[6]==='FAIL'?'bad':null}));
  root.appendChild(c);
}
function renderForm(pane,f){
  pane.innerHTML='';
  const c=el('div','card');
  c.appendChild(el('h3',null,`[${f.form_no}] ${f.form_name}`));
  c.appendChild(rawEl('div','meta',`${f.section} · ${T('내부 ID')} ${f.form_id} · ${T('제출주기')} ${f.frequency} · ${T('근거')} ${f.citation}`));

  const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
  ['라인','항목명','단위','값','산식','규정 근거'].forEach(x=>tr.appendChild(el('th',null,x)));
  th.appendChild(tr);t.appendChild(th);
  const tb=el('tbody');
  f.lines.forEach(ln=>{
    const x=el('tr',ln.subtotal?'sub':null);
    x.appendChild(el('td',null,ln.code));
    x.appendChild(el('td',null,' '.repeat(ln.level*4)+ln.name));
    x.appendChild(el('td',null,ln.unit));
    let v=ln.value;
    if(ln.unit==='ratio'&&typeof v==='number')v=(v*100).toFixed(4)+'%';
    else if(typeof v==='number')v=fmtNum(v);
    x.appendChild(el('td','num',v==null?'-':v));
    x.appendChild(el('td',null,ln.formula));
    x.appendChild(el('td',null,ln.citation));
    tb.appendChild(x)});
  t.appendChild(tb);w.appendChild(t);c.appendChild(w);
  pane.appendChild(c);
}

/* ---- 검증 · 에이전트 · 변경 · 카탈로그 ---- */

/* 3선 도전 가정 목록.

   원문(D.independent.assumptions)은 요청 패키지의 known_assumptions 그대로다.
   같은 문자열이 3선에 요청 지문으로 넘어가므로 화면에서 문장을 고치지 않는다.
   여기서 만드는 것은 접힌 줄에 쓸 요약과 부문 분류뿐이고, 펼치면 원문이 나온다.

   부문은 원문에 없다. 지적번호(F-xxx)와 키워드로 화면이 붙이는 것이라 정확한
   소관 구분이 아니며, 어느 부문에도 안 걸린 항목은 '기타'로 남기고 숨기지
   않는다. 걸러 버리면 분류 규칙이 놓친 가정이 화면에서 사라진다. */
const ASMP_CATS=[
  ['자본',['자본금','CET1','보통주자본','자기자본','레버리지비율','레버리지',
           'AT1','이익잉여금','자본비율','발행자본','완충자본','자본 가정',
           '자본 수준','자본 원장','기본자본','합성 자본']],
  ['RWA',['RWA','위험가중','위험계수','산출하한','output floor','CRM','CVA',
          '신용위험경감','표준방법','내부모형','시장리스크','집합투자','유동화',
          '익스포저']],
  ['ECL',['ECL','기대신용손실','기대손실','Stage','충당금','대손','커버리지',
          '자산건전성','연체일수','PD 스케일']],
  ['서식',['서식','FINES','업무보고서','제출대상','서식번호','가맹점수수료']],
  ['검증통제',['검증','통제','기준선','회귀','항진명제','지문','request_id',
              '대조','대사','등록','게이트','인용']],
  ['데이터',['원장','파생','실측','합성','시드','provenance','난수','통화 구분',
            '대용']],
];

/* 걸린 키워드가 가장 많은 부문. 동점이면 위에 선언된 부문을 쓴다.
   선언 순서가 곧 우선순위이고, 화면 표시 순서도 같다. */
function asmpCat(text){
  const low=text.toLowerCase();
  let best='기타',n=0;
  ASMP_CATS.forEach(([name,kws])=>{
    const hit=kws.reduce((a,k)=>a+(low.includes(k.toLowerCase())?1:0),0);
    if(hit>n){n=hit;best=name}});
  return best;
}

/* 요약 한 줄. 첫 문장을 쓰되 80자를 넘으면 자른다. 문장 끝 마침표는 뒤가
   공백이거나 끝인 것만 인정한다. 소수점(8.1%)·모듈 경로(risk_lib.stress.axes)의
   마침표는 뒤에 글자가 붙어 있어 여기서 걸리지 않는다.
   강조 표시(**)는 접힌 줄에서 잡음이라 요약에서만 뗀다. 전문은 원문 그대로다. */
function asmpSummary(text){
  const t=text.replace(/\*\*/g,'').replace(/\s+/g,' ').trim();
  const m=t.match(/^.*?\.(?=\s|$)/);
  let head=m?m[0]:t;
  if(head.length>80)head=head.slice(0,80).trim()+'…';
  return head;
}

function assumptionList(list){
  const wrap=el('div');
  const rows=list.map(text=>({
    text:text, low:text.toLowerCase(), cat:asmpCat(text),
    ids:[...new Set(text.match(/\bF-[0-9A-Z]{3}\b/g)||[])]}));
  const nId=rows.filter(r=>r.ids.length).length;
  wrap.appendChild(el('div','meta',
    `총 ${rows.length}건 · 지적번호가 붙은 항목 ${nId}건. 접힌 줄은 요약이고 `+
    `펼치면 요청서 원문이 나온다. 부문은 지적번호와 키워드로 나눈 화면 분류이며, `+
    `3선에 넘어가는 문장은 원문 그대로다.`));

  const bar=el('div','toolbar');
  const q=el('input','input');q.type='search';
  q.placeholder='가정 검색 (예: 합성 · 레버리지 · F-603)';
  const bOpen=el('button','btn','전체 펼치기');
  const bShut=el('button','btn','전체 접기');
  bar.appendChild(q);bar.appendChild(bOpen);bar.appendChild(bShut);
  wrap.appendChild(bar);
  const hit=el('div','meta');hit.hidden=true;
  wrap.appendChild(hit);

  const secs=[];
  [...ASMP_CATS.map(c=>c[0]),'기타'].forEach(name=>{
    const mine=rows.filter(r=>r.cat===name);
    if(!mine.length)return;
    const sec=el('div','asmp-sec');
    const hd=el('div','asmp-hd');
    hd.appendChild(el('span',null,name));
    const badge=rawEl('span','pill',TC(mine.length,'건'));
    hd.appendChild(badge);
    sec.appendChild(hd);
    const items=mine.map(r=>{
      const d=el('details','asmp-row');
      const sm=el('summary');
      r.ids.forEach(f=>sm.appendChild(el('span','asmp-fid',f)));
      sm.appendChild(el('span','asmp-sum',asmpSummary(r.text)));
      d.appendChild(sm);
      d.appendChild(el('div','asmp-body',r.text));
      sec.appendChild(d);
      return {node:d,row:r}});
    secs.push({node:sec,badge:badge,items:items,total:mine.length});
    wrap.appendChild(sec)});

  let hadKw=false;
  function apply(){
    const kw=q.value.trim().toLowerCase();
    let vis=0;
    secs.forEach(s=>{
      let n=0;
      s.items.forEach(it=>{
        const on=!kw||it.row.low.includes(kw);
        it.node.hidden=!on;
        /* 검색어가 접힌 전문에만 있으면 요약 줄만 보고는 왜 걸렸는지 알 수
           없다. 걸린 항목은 펴서 보여주고, 검색어를 지우면 도로 접는다. */
        if(kw)it.node.open=on; else if(hadKw)it.node.open=false;
        if(on)n++});
      s.node.hidden=n===0;
      s.badge.textContent=(kw&&n<s.total)?(n+'/'+TC(s.total,'건')):TC(s.total,'건');
      vis+=n});
    hit.textContent=`검색어 '${q.value.trim()}' (${rows.length}건 중 ${vis}건)`;
    hit.hidden=!kw;
    hadKw=!!kw;
  }
  q.addEventListener('input',apply);
  bOpen.onclick=()=>secs.forEach(s=>s.items.forEach(
    it=>{if(!it.node.hidden)it.node.open=true}));
  bShut.onclick=()=>secs.forEach(s=>s.items.forEach(it=>{it.node.open=false}));
  apply();
  return wrap;
}

function validation(root){
  const iv=D.independent;
  const G=gateState();
  /* --- 산출 파이프라인 7단계. 메뉴가 도메인이 아니라 산출이 흐르는 순서다.
     각 칸은 상태와 핵심 숫자 하나를 품고, 이 화면은 여섯째 칸(2선)이다. --- */
  const nEx=D.data['gov_exception_action']?D.data['gov_exception_action'].total:0;
  const nModel=D.data['crm_model']?D.data['crm_model'].total:0;
  const S=D.sim||{};
  const K=D.kpis||[];
  const stages=[
    ['원천 데이터',`${T('테이블')} ${D.meta.n_tables}${T('장')}`,'good'],
    ['데이터 품질',`${T('예외')} ${nEx}${T('건')}`,nEx?'warn':'good'],
    ['모형',`${nModel}${T('개')}`,'good'],
    ['RWA · ECL',(S.final_total?fmtMoney(S.final_total):'-')+' · '+(K[2]?K[2].value:'-'),'good'],
    ['자본 · 유동성',(K[0]?K[0].value:'-')+' · '+(K[3]?K[3].value:'-'),K[0]&&K[0].tone==='bad'?'bad':'good'],
    ['자체검증 (2선)',`FAIL ${G.n.FAIL} · WARN ${G.n.WARN}`,G.n.FAIL?'bad':G.n.WARN?'warn':'good'],
    ['독립검증 (3선) · 결재',T(iv.status)+' · '+T(G.ok?'결재 가능':G.cond?'결재 조건부':'결재 불가'),G.ok?'good':G.cond?'warn':'bad']];
  const sp=el('div','stepper');
  stages.forEach(([nm,val,tone],k)=>{
    const st=el('div','stage'+(k===5?' on':'')+(tone==='bad'?' bad':tone==='warn'?' warn':''));
    st.appendChild(rawEl('b',null,String(k+1).padStart(2,'0')+' '+T(nm)));
    st.appendChild(rawEl('span','n',val));
    st.appendChild(rawEl('span','st '+tone,T(tone==='bad'?'실패':tone==='warn'?'경고':'완료')));
    sp.appendChild(st)});
  root.appendChild(sp);

  /* --- 2선 결과를 100칸 격자로. 칸 하나가 검사 하나다. --- */
  const two=el('div');two.style.cssText='display:grid;gap:12px;grid-template-columns:minmax(0,1fr) minmax(0,1.4fr)';
  if(window.matchMedia('(max-width:900px)').matches)two.style.gridTemplateColumns='1fr';
  const wc=el('div','card');
  wc.appendChild(el('h3',null,'자체검증 (2선) 결과 (같은 코드·같은 가정)'));
  const v=D.validation,vi=frameIdx(v);
  const wf=el('div','waffle');
  const order={FAIL:0,WARN:1,PASS:2};
  v.rows.slice().sort((x,y)=>(order[x[vi.status]]??3)-(order[y[vi.status]]??3)).forEach(r=>{
    const c=el('i',r[vi.status]==='FAIL'?'bad':r[vi.status]==='WARN'?'warn':'');
    c.title=r[vi.check_name]+' · '+r[vi.status]+(r[vi.detail]?' · '+r[vi.detail]:'');
    wf.appendChild(c)});
  wc.appendChild(wf);
  wc.appendChild(rawEl('div','meta',`PASS ${G.n.PASS} · WARN ${G.n.WARN} · FAIL ${G.n.FAIL} · ${T('총')} ${v.rows.length}${T('건')}`));
  const fails=v.rows.filter(r=>r[vi.status]==='FAIL');
  fails.forEach(r=>wc.appendChild(rawEl('div','note bad',
    r[vi.check_name]+(r[vi.blocks_approval]?' · '+T('결재 차단'):'')+(r[vi.detail]?' · '+r[vi.detail]:''))));
  two.appendChild(wc);
  /* --- 계보. 입력 원장 → val_check → 산출 근거 원장 · 3선 요청 --- */
  const dc=el('div','card');
  dc.appendChild(el('h3',null,'검증 계보 (입력 원장 → 검사 → 근거 원장 · 3선 요청)'));
  const dag=el('div','dag');
  const col1=el('div','col');
  const ins=['rwa_result','ecl_result','cap_stack','alm_result','reg_form_check'];
  ins.forEach(n=>{const f=D.data[n];const dn=rawEl('div','dn',n);
    dn.appendChild(rawEl('small',null,f?f.total.toLocaleString()+T('행'):T('미탑재')));col1.appendChild(dn)});
  dag.appendChild(col1);
  dag.appendChild(rawEl('div','edge','→'));
  const col2=el('div','col');
  const mid=rawEl('div','dn on'+(G.n.FAIL?' bad':''),'val_check');
  mid.appendChild(rawEl('small',null,`PASS ${G.n.PASS} · WARN ${G.n.WARN} · FAIL ${G.n.FAIL}`));
  col2.appendChild(mid);dag.appendChild(col2);
  dag.appendChild(rawEl('div','edge','→'));
  const col3=el('div','col');
  const al=D.data['val_audit_ledger'];
  const o1=rawEl('div','dn','val_audit_ledger');o1.appendChild(rawEl('small',null,(al?al.total:0)+' headline'));
  const o2=rawEl('div','dn'+(G.ok?'':' bad'),iv.request_id);o2.appendChild(rawEl('small',null,T('독립검증 요청')+' · '+T(iv.status)));
  col3.appendChild(o1);col3.appendChild(o2);dag.appendChild(col3);
  dc.appendChild(dag);

  two.appendChild(dc);
  root.appendChild(two);

  /* --- 3선 게이트 --- */
  const g=el('div','card');
  g.appendChild(el('h3',null,'상시 독립검증 (3선) 게이트'));
  const tone=eqv(iv.status,'적합')?'good':eqv(iv.status,'부적합')?'bad':'warn';
  const kg=el('div','grid');
  [['게이트 상태',iv.status,tone],['요청 식별자',iv.request_id,''],
   ['수신 팀',iv.requested_to,''],['수신 브랜치',iv.branch,''],
   ['재계산 대상',iv.n_targets+'종',''],
   ['자체검증(2선)',iv.self_validation,'']].forEach(([k,val,t])=>{
    const c=el('div','card kpi');
    c.appendChild(el('div','lab',k));
    c.appendChild(el('div','val '+(t||''),String(val)));
    kg.appendChild(c)});
  g.appendChild(kg);
  const gl=el('ul','bul');
  [rawEl('li',null,iv.reason),
   el('li',null,'게이트 fail-closed · 응답 없음 = 응답대기 · 결재 상신 차단'),
   el('li',null,'경부적합 = 조건부 · 잔여위험·후속조건·이행기한·배포 범위 기록 후 통과'),
   el('li',null,'조건부 ≠ 적합 · 후속조건 이행 전제')].forEach(x=>gl.appendChild(x));
  g.appendChild(gl);
  g.appendChild(el('h3',null,'독립 재계산 대상'));
  const it=D.independent_targets,ii=frameIdx(it);
  if(it&&ii.matched!==undefined){
    const mis=it.rows.filter(r=>r[ii.matched]===false);
    g.appendChild(rawEl('div','meta',`${T('대상')} ${it.total} · ${T('불일치')} ${mis.length}`));
    g.appendChild(table(D.independent_targets,{rowClass:r=>r[ii.matched]===false?'bad':null}))}
  else g.appendChild(table(D.independent_targets));
  g.appendChild(el('h3',null,
    `3선이 도전해야 할 가정 (${iv.assumptions.length}건)`));
  g.appendChild(iv.assumptions.length
    ? assumptionList(iv.assumptions)
    : el('div','note bad',
        '가정 목록이 비어 있다. 독립검증 요청 패키지가 만들어지지 않았다.'));
  root.appendChild(g);

  const c=el('div','card');
  c.appendChild(el('h3',null,'자체검증 (2선) 검사 목록'));
  c.appendChild(table(D.validation,{rowClass:r=>r[2]==='FAIL'?'bad':null}));
  root.appendChild(c);
}
function agents(root){
  aiAgentCharts(root);
  const a=el('div','card');a.appendChild(el('h3',null,'에이전트 레지스트리 · 최소 권한'));
  a.appendChild(table(D.agents));root.appendChild(a);
  const b=el('div','card');b.appendChild(el('h3',null,'활동 원장 (주체·도구·출력·게이트)'));
  b.appendChild(table(D.activity));root.appendChild(b);
  const k=el('div','card');k.appendChild(el('h3',null,'범위형 비상정지 이력'));
  k.appendChild(table(D.killswitch));
  root.appendChild(k);
}
function changes(root){
  [['변경 요청',D.changes],['영향도 맵 · 데이터→산식→보고→담당자',D.change_impacts],
   ['회귀테스트 매트릭스',D.change_tests]].forEach(([t,f])=>{
    const c=el('div','card');c.appendChild(el('h3',null,t));
    c.appendChild(table(f));root.appendChild(c)});
  const m=el('div','card');m.appendChild(el('h3',null,'표준코드 매핑 (미매핑은 산출 누락으로 직결)'));
  m.appendChild(table(D.canonical_map));root.appendChild(m);
}
function catalogView(root){
  root.appendChild(el('p','lead',
    `정규 테이블 ${D.meta.n_tables}장 · 컬럼 ${D.meta.n_columns}개 · 실체화 행 ${D.meta.n_rows.toLocaleString()}행. `+
    '각 View의 필드 권한과 마스킹 정책이 조회 가능 범위를 결정한다.'));
  const sel=el('select','sel');
  const opt=el('option');opt.value='';opt.textContent='전체 부문';sel.appendChild(opt);
  D.domains.forEach(d=>{const o=el('option');o.value=d;o.textContent=d;sel.appendChild(o)});
  root.appendChild(sel);
  const c=el('div','card');root.appendChild(c);
  const draw=()=>{c.innerHTML='';
    const rows=D.catalog.filter(r=>!sel.value||r.product===sel.value);
    c.appendChild(el('h3',null,`테이블 ${rows.length}장`));
    c.appendChild(table({columns:['테이블','한글명','부문','입도','컬럼','기본키','FK','행'],
      rows:rows.map(r=>[r.name,r.korean,r.product,r.grain,r.columns,r.pk,r.fk,r.rows]),
      total:rows.length,shown:rows.length}))};
  sel.onchange=draw;draw();
  const p=el('div','card');p.appendChild(el('h3',null,'승인 View 원장'));
  p.appendChild(table(D.views));root.appendChild(p);
}

/* ---- ⚙ 설정 ----
   설정 화면의 원칙: **화면은 계산기가 아니다.** 표시명·기준일 전환은 세션
   안에서 즉시 적용되지만(산출값 무관), 서식번호 매핑·시나리오 파라미터는
   산출물의 정체를 바꾸므로 화면에서 적용하지 않는다. 변경 제안서를 만들어
   주고, 적용은 코드 반영 + 파이프라인 재실행(2선 자체검증 + 3선 재요청)으로만
   이뤄진다. 화면에서 바꾼 값이 제출 지문과 다른 수치를 그리는 순간 그 화면은
   산출물이 아니라 조작이 된다. */

function runRegistry(root){
  const c=el('div','card set-runs');
  c.appendChild(el('h3',null,'실은 실행 (기준일 전환 대상)'));
  c.appendChild(table({columns:['기준일','실행 ID','산출 지문','시드',
      '3선 요청','게이트','자체검증(2선)'],
    rows:Object.keys(RUNS).sort().map(a=>{const r=RUNS[a];
      return [a,r.meta.run_id,r.meta.digest.slice(0,12),r.meta.seed,
        r.independent.request_id,r.independent.status,
        r.independent.self_validation]}),
    total:Object.keys(RUNS).length,shown:Object.keys(RUNS).length},
    {numeric:false}));
  root.appendChild(c);
}

function labelSettings(root){
  const c=el('div','card set-labels');
  c.appendChild(el('h3',null,'컬럼 표시명 매핑'));
  const bar=el('div','toolbar');
  const sel=el('select','sel');
  Object.keys(D.data).sort().forEach(t=>{const o=el('option');
    o.value=t;o.textContent=t;sel.appendChild(o)});
  bar.appendChild(sel);c.appendChild(bar);
  const pane=el('div');c.appendChild(pane);
  function draw(){
    pane.innerHTML='';
    const f=D.data[sel.value];
    const ovr=STATE.labelOverrides[sel.value]||{};
    const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
    ['물리명','카탈로그 표시명','세션 재정의'].forEach(x=>tr.appendChild(el('th',null,x)));
    th.appendChild(tr);t.appendChild(th);
    const tb=el('tbody'), inputs={};
    f.columns.forEach((cName,i)=>{
      const x=el('tr');
      x.appendChild(el('td','mono',cName));
      x.appendChild(el('td',null,(f.labels&&f.labels[i])||'-'));
      const td=el('td');
      const inp=el('input','input');inp.type='text';
      inp.value=ovr[cName]||'';inp.placeholder='(카탈로그 표시명 사용)';
      inp.style.minWidth='140px';
      inputs[cName]=inp;td.appendChild(inp);x.appendChild(td);
      tb.appendChild(x)});
    t.appendChild(tb);w.appendChild(t);pane.appendChild(w);
    const acts=el('div','toolbar');
    const apply=el('button','btn primary','세션에 적용');
    const reset=el('button','btn','재정의 지우기');
    apply.onclick=()=>{
      const m={};
      Object.entries(inputs).forEach(([k,inp])=>{
        const v=inp.value.trim();if(v)m[k]=v});
      if(Object.keys(m).length)STATE.labelOverrides[sel.value]=m;
      else delete STATE.labelOverrides[sel.value];
      repaintAll();};
    reset.onclick=()=>{delete STATE.labelOverrides[sel.value];repaintAll();};
    acts.appendChild(apply);acts.appendChild(reset);pane.appendChild(acts);
  }
  sel.onchange=draw;draw();
  root.appendChild(c);
}

/* FINES 서식번호 형식. 배포 코드는 B/BA/BF + 숫자 3~5자리(+ -가지번호),
   내부 관리 서식은 RM-####. 마스터(fss_master)의 실존 형식에서 온 규칙이다.
   B10101(금리인하요구권)·B11101~07(투자자문업)처럼 5자리 숫자부가 실재하므로
   4자리로 자르면 실코드 9종이 형식 위반으로 거부된다. */
const FORM_NO_RE=/^(?:B[AF]?\d{3,5}(?:-\d+)?|RM-\d{4})$/;
/* 중복 비교는 표시문자열이 아니라 코드로 한다. 내부관리 서식의 form_no는
   "RM-6401 (내부관리)"처럼 접미사가 붙어, 그대로 키로 쓰면 "RM-6401" 입력이
   중복 검사를 지나간다. */
const formNoKey=s=>String(s).split(' ')[0];

function formMapSettings(root){
  const c=el('div','card set-formmap');
  c.appendChild(el('h3',null,'서식번호 매핑 (내부 코드 ↔ 금감원 배포 서식번호)'));
  const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
  ['내부 코드','서식명','현행 서식번호','배포본 확정','변경 제안'].forEach(
    x=>tr.appendChild(el('th',null,x)));
  th.appendChild(tr);t.appendChild(th);
  const tb=el('tbody'), inputs={};
  D.forms.forEach(f=>{
    const x=el('tr');
    x.appendChild(el('td','mono',f.form_id));
    x.appendChild(el('td',null,f.form_name));
    x.appendChild(el('td','mono',f.form_no));
    const td0=el('td');td0.appendChild(pill(f.official?'확정':'내부 배정',
      f.official?'good':'warn'));x.appendChild(td0);
    const td=el('td');
    const inp=el('input','input');inp.type='text';inp.placeholder='(유지)';
    inp.style.minWidth='110px';inputs[f.form_id]=inp;
    td.appendChild(inp);x.appendChild(td);
    tb.appendChild(x)});
  t.appendChild(tb);w.appendChild(t);c.appendChild(w);

  const acts=el('div','toolbar');
  const gen=el('button','btn primary','변경 제안 생성');
  acts.appendChild(gen);c.appendChild(acts);
  const err=el('div','note bad');err.hidden=true;c.appendChild(err);
  const out=el('pre','mono');out.style.whiteSpace='pre-wrap';c.appendChild(out);
  gen.onclick=()=>{
    err.hidden=true;out.textContent='';
    if(STATE.killed){err.textContent='비상정지 중. 변경 제안을 만들지 않는다.';
      err.hidden=false;return}
    const changes=[],bad=[];
    const used={};D.forms.forEach(f=>{used[formNoKey(f.form_no)]=f.form_id});
    Object.entries(inputs).forEach(([fid,inp])=>{
      const v=inp.value.trim();if(!v)return;
      if(!FORM_NO_RE.test(v)){bad.push(`${fid}: '${v}' (형식 위반 (B/BA/BF+숫자(-가지) 또는 RM-####))`);return}
      if(used[formNoKey(v)]&&used[formNoKey(v)]!==fid){bad.push(`${fid}: '${v}' (${used[formNoKey(v)]}가 이미 사용)`);return}
      const cur=D.forms.find(f=>f.form_id===fid);
      used[formNoKey(v)]=fid;       /* 제안값끼리의 충돌도 잡는다 */
      changes.push({form_id:fid,from:cur.form_no,to:v})});
    if(bad.length){err.textContent='검증 실패 '+bad.length+'건 ('+bad.join(' · ')+')';
      err.hidden=false;return}
    if(!changes.length){err.textContent='변경된 행이 없다.';err.hidden=false;return}
    out.textContent=JSON.stringify({
      proposal:'서식번호 매핑 변경',asof:D.meta.asof,run_id:D.meta.run_id,
      changes,
      apply_path:'risk_lib/regulatory/form_ids.py',
      procedure:['코드 반영','파이프라인 재실행','자체검증(2선) FAIL 0 확인',
                 '독립검증(3선) 재요청','게이트 통과 후 결재']},null,2);
  };
  root.appendChild(c);
}

function scenarioSettings(root){
  const T=traceRows();
  const c=el('div','card set-scenario');
  c.appendChild(el('h3',null,'위기상황 시나리오 설정 (충격 축 파라미터)'));
  if(!T){c.appendChild(el('div','note','추적표가 없다.'));root.appendChild(c);return}
  const {f,i}=T;
  const scenarios=[...new Set(f.rows.map(r=>r[i.scenario]))];
  /* 축별 단위충격은 산식 문자열('심도 × 단위충격(0.05 ratio)')에서 읽는다.
     추적표가 정본이고, 여기 따로 적으면 두 벌이 갈라진다. */
  const axes=[];const seen=new Set();
  f.rows.forEach(r=>{
    if(!eqv(r[i.block],'충격축')||seen.has(r[i.step]))return;
    seen.add(r[i.step]);
    const m=/단위충격\(([-\d.]+)\s*(\S+)\)/.exec(r[i.formula]||'');
    axes.push({step:r[i.step],unit:m?m[2]:r[i.unit],base:m?parseFloat(m[1]):null})});
  /* 심도는 분기마다 다르고 정점까지 선형 상승한다. 첫 행(1분기)을 집으면
     시나리오 정의 심도를 최대 4~5배 과소 표기한다. 검토자가 단위충격 × 심도로
     정점 충격을 어림하는 화면이므로 **정점(최대) 심도**를 뽑는다. */
  const sever={};
  scenarios.forEach(sc=>{
    let mx=null;
    f.rows.forEach(x=>{
      if(x[i.scenario]===sc&&/심도/.test(x[i.step])&&typeof x[i.value]==='number')
        mx=mx===null?x[i.value]:Math.max(mx,x[i.value])});
    sever[sc]=mx});

  const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
  ['충격 축','단위','현행 단위충격','제안 단위충격'].forEach(
    x=>tr.appendChild(el('th',null,x)));
  th.appendChild(tr);t.appendChild(th);
  const tb=el('tbody'),inputs={};
  axes.forEach(a=>{
    const x=el('tr');
    x.appendChild(el('td',null,a.step));
    x.appendChild(el('td','mono',a.unit));
    x.appendChild(el('td','num',a.base===null?'-':String(a.base)));
    const td=el('td');
    const inp=el('input','input');inp.type='text';inp.placeholder='(유지)';
    inp.style.minWidth='90px';inputs[a.step]=inp;
    td.appendChild(inp);x.appendChild(td);tb.appendChild(x)});
  t.appendChild(tb);w.appendChild(t);c.appendChild(w);
  c.appendChild(el('div','meta','시나리오별 정점 심도 '+scenarios.map(
    sc=>`${sc} ${sever[sc]===null?'-':sever[sc]}`).join(' · ')+
    ' (분기별 심도는 정점까지 선형 상승)'));

  const acts=el('div','toolbar');
  const gen=el('button','btn primary','변경 제안 생성');
  acts.appendChild(gen);c.appendChild(acts);
  const err=el('div','note bad');err.hidden=true;c.appendChild(err);
  const out=el('pre','mono');out.style.whiteSpace='pre-wrap';c.appendChild(out);
  gen.onclick=()=>{
    err.hidden=true;out.textContent='';
    if(STATE.killed){err.textContent='비상정지 중. 변경 제안을 만들지 않는다.';
      err.hidden=false;return}
    const changes=[],bad=[];
    Object.entries(inputs).forEach(([step,inp])=>{
      const v=inp.value.trim();if(!v)return;
      if(!/^-?\d+(?:\.\d+)?$/.test(v)){bad.push(`${step}: '${v}' (숫자가 아니다)`);return}
      const cur=axes.find(a=>a.step===step);
      changes.push({axis:step,unit:cur.unit,from:cur.base,to:parseFloat(v)})});
    if(bad.length){err.textContent='검증 실패 ('+bad.join(' · ')+')';
      err.hidden=false;return}
    if(!changes.length){err.textContent='변경된 축이 없다.';err.hidden=false;return}
    out.textContent=JSON.stringify({
      proposal:'위기상황 시나리오 충격 축 변경',asof:D.meta.asof,
      run_id:D.meta.run_id,changes,
      impact:['신용파라미터→신용RWA→시장→은행계정금리→운영→유동성→손익→자본→비율→판정 전 단계',
              '업무보고서 위기상황 서식','자본계획·회복계획 연계 경보'],
      apply_path:'risk_lib/stress/axes.py (충격 축 · 심도 정의)',
      procedure:['코드 반영','파이프라인 재실행','자체검증(2선) FAIL 0 확인',
                 '독립검증(3선) 재요청','게이트 통과 후 결재'],
      note:'화면은 재계산하지 않는다.'},null,2);
  };
  root.appendChild(c);
}

/* ---- 요건 추적 (v9.6.0 BRD 131건 · 기후리스크 72건 · AI리스크 76건 대비 구현 재고조사) ---- */
/* ---- 기타리스크 · 기후리스크 (개요 · 전환위험 · 물리적 위험 · 자본 경로) ----
   엔진은 둘이다. risk_lib.climate 가 부문 계수로 ECL 상승분을 내고,
   risk_lib.stress.climate_capital 이 NGFS 탄소가격·재해 경로로 CET1 경로를 낸다.
   상세설계(2026-09-06)의 clr_* 원장 36장은 아직 카탈로그에 없으므로 차주·자산·
   보험 단위 화면(F01~F08)은 만들지 않는다. 없는 것은 없다고 적는다. */
const CLR_SCEN_KO={orderly:'질서있는 전환',disorderly:'무질서한 전환',hot_house:'온난화 지속',
  current:'현행 경로',moderate:'중간 경로',severe:'심각 경로'};
function clrName(k){return T(CLR_SCEN_KO[k]||k)}
/* transition_orderly_2030 → 질서있는 전환 · 2030, physical_severe → 심각 경로.
   막대 축 라벨은 12자에서 잘리므로 짧은 꼴(질서 · 2030)을 따로 둔다. */
const CLR_SCEN_SHORT={orderly:'질서',disorderly:'무질서',hot_house:'온난화',current:'현행',moderate:'중간',severe:'심각'};
function clrParts(l){
  const p=l.scenario.split('_'),last=p[p.length-1],hasYear=/^\d{4}$/.test(last);
  return [p.slice(1,hasYear?p.length-1:p.length).join('_'),hasYear?last:'']}
function clrLegLabel(l){const [k,y]=clrParts(l);return clrName(k)+(y?' · '+y:'')}
function clrShort(l){const [k,y]=clrParts(l);return T(CLR_SCEN_SHORT[k]||k)+(y?' · '+y:'')}
function clrGate(root){
  if(D.climate)return true;
  root.appendChild(el('div','note bad','이 실행에는 기후 부문이 실려 있지 않다. DB 적재본이면 db-load 로 다시 적재해야 한다.'));
  return false}
function clrLegSummary(l){
  return hbars([{label:T('위험 노출 EAD'),value:l.total_ear},{label:T('기준 ECL'),value:l.base_ecl},
    {label:T('기후 ECL'),value:l.climate_ecl},{label:T('ECL 상승분'),value:l.uplift,tone:'warn'}],
    {title:'선택 시나리오 요약'})}
function clrSectorCard(l){
  const f=l.by_sector,i=frameIdx(f);
  const c=el('div','card');c.appendChild(el('h3',null,'부문별 ECL 상승분'));
  const items=f.rows.filter(r=>r[i.uplift_ecl]>0).map(r=>({label:r[i.sector],value:r[i.uplift_ecl]}));
  if(items.length)c.appendChild(bars(items,{fmt:fmtMoney}));
  c.appendChild(table(f));
  return c}
function clrSelectPane(root,legs,initial){
  const bar=el('div','toolbar');
  const sel=almSelect(bar,'시나리오',legs.map(l=>l.scenario),initial);
  root.appendChild(bar);
  const pane=el('div');root.appendChild(pane);
  function draw(){pane.innerHTML='';
    const l=legs.find(x=>x.scenario===sel.value);
    pane.appendChild(rawEl('div','meta',clrLegLabel(l)+' · '+l.narrative));
    pane.appendChild(clrLegSummary(l));
    pane.appendChild(clrSectorCard(l))}
  sel.onchange=draw;draw()}
function clrPathTable(K,key,title,fmt){
  const c=el('div','card');c.appendChild(el('h3',null,title));
  const scen=Object.keys(K[key]);
  c.appendChild(simpleTable([T('연도')].concat(scen.map(clrName)),
    K.horizon.map((y,k)=>[String(y)].concat(scen.map(sc=>fmt(K[key][sc][k]))))));
  return c}

/* ---- 세계 지구본 히트맵 ----
   외부 타일·라이브러리 없이 canvas 로 그린다. 국경은 Natural Earth 1:110m(공개 저작권),
   나라 색은 D.geo.layers(전부 실측)와 실행별 익스포저 층의 값이다. 정사영(지구본)과
   등장방형(평면) 두 투영, 드래그 회전(이동)·휠 확대·클릭 확대(누른 지점을 가운데로).
   나라는 국경 다각형을 벡터로 채우므로 어느 배율에서도 해안선이 매끈하다. 마우스가 가리키는
   나라는 0.5도 국가 격자에서 역투영으로 찾는다(다각형 판정 없음). 난수·시각을 쓰지 않는다. */
/* 채도를 낮춘 팔레트. 원색 채우기는 구면 음영과 싸워 값싸 보인다. */
const GLOBE_PAL={
  temp:[[52,74,128],[78,132,178],[150,196,204],[234,226,190],[230,166,104],[196,88,70],[118,38,48]],
  warm:[[250,236,216],[240,196,152],[224,142,106],[188,82,72],[118,36,46]],
  precip:[[242,245,230],[188,220,194],[112,180,188],[56,120,160],[26,62,102]],
  heat:[[250,240,204],[242,196,112],[222,132,74],[160,72,62],[82,32,52]],
  green:[[238,244,214],[178,212,150],[100,168,112],[34,110,72]],
  accent:[[226,238,250],[102,177,255],[13,71,161]]};
function cssRgb(name,fallback){
  const v=getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const m=/^#([0-9a-f]{6})$/i.exec(v);
  if(m)return [parseInt(m[1].slice(0,2),16),parseInt(m[1].slice(2,4),16),parseInt(m[1].slice(4,6),16)];
  return fallback}
function palColor(pal,t){
  const n=pal.length-1,x=Math.max(0,Math.min(1,t))*n,i=Math.min(n-1,Math.floor(x)),f=x-i;
  return [pal[i][0]+(pal[i+1][0]-pal[i][0])*f,pal[i][1]+(pal[i+1][1]-pal[i][1])*f,pal[i][2]+(pal[i+1][2]-pal[i][2])*f]}
function worldGlobe(root,layers,opts){
  opts=opts||{};
  const G=D.geo,R=G.raster,C=G.countries,DEG=Math.PI/180;
  const grid=new Uint16Array(R.w*R.h);
  R.rle.forEach((row,y)=>{let x=0;for(let k=0;k<row.length;k+=2){const v=row[k],n=row[k+1];
    for(let j=0;j<n;j++)grid[y*R.w+x+j]=v;x+=n}});
  const idxOf={};C.forEach((c,i)=>{idxOf[c.iso3]=i+1});
  const SZ=960,K=SZ/640;           /* 640 기준 선 굵기·글자 배율 */
  /* 처음은 한국 중심, 지구본 */
  const st={lon:127,lat:36,zoom:0.8,mode:'globe',layer:layers[0].key,draws:0,selected:null,hover:0};
  window.__GLOBE__=st;
  const wrap=el('div','globe');
  const bar=el('div','gtb');
  const selL=el('select','sel');
  layers.forEach(l=>{const o=rawEl('option');o.value=l.key;o.textContent=T(l.label)+' · '+T(l.kind);selL.appendChild(o)});
  bar.appendChild(selL);
  const seg=rawEl('div','seg');
  const segBtn={};
  [['globe','지구본'],['flat','평면']].forEach(([v,lab])=>{const b=el('button',null,lab);b.type='button';
    b.onclick=()=>{st.mode=v;Object.values(segBtn).forEach(x=>x.classList.remove('on'));b.classList.add('on');draw()};
    segBtn[v]=b;seg.appendChild(b)});
  segBtn.globe.classList.add('on');bar.appendChild(seg);
  const btn=(lab,fn)=>{const b=el('button','btn',lab);b.type='button';b.onclick=fn;bar.appendChild(b);return b};
  btn('확대',()=>{st.zoom=Math.min(16,st.zoom*1.5);draw()});
  btn('축소',()=>{st.zoom=Math.max(0.6,st.zoom/1.5);draw()});
  btn('처음으로',()=>{st.lon=127;st.lat=36;st.zoom=0.8;draw()});
  wrap.appendChild(bar);
  const stage=rawEl('div','stage');
  const cv=rawEl('canvas');cv.width=SZ;cv.height=SZ;stage.appendChild(cv);
  const readout=rawEl('div','readout');stage.appendChild(readout);
  wrap.appendChild(stage);
  const legend=el('div','gl');wrap.appendChild(legend);
  const ctx=cv.getContext('2d');
  const bg=cssRgb('--bg',[11,18,32]),dark=(bg[0]*0.299+bg[1]*0.587+bg[2]*0.114)<128;
  const panel=cssRgb('--panel2',dark?[13,33,52]:[232,238,246]);
  const deep=dark?[14,34,66]:[198,216,236];
  const ocean=[0,1,2].map(k=>panel[k]*0.45+deep[k]*0.55);
  const nodata=dark?[58,66,80]:[196,200,208];
  const acc=cssRgb('--accent',[66,169,255]);
  const ink=dark?'rgba(255,255,255,':'rgba(24,32,48,';
  let layer=layers[0],vals=null;
  function setLayer(k){
    layer=layers.find(l=>l.key===k)||layers[0];st.layer=layer.key;
    if(selL.value!==layer.key)selL.value=layer.key;
    vals=new Float32Array(C.length+1).fill(NaN);
    C.forEach((c,i)=>{const v=layer.values[c.iso3];if(v!=null)vals[i+1]=layer.log?Math.log10(Math.max(v,1e-9)):v});
    const [lo,hi]=layer.log?[Math.log10(Math.max(layer.domain[0],1e-9)),Math.log10(Math.max(layer.domain[1],1e-9))]:layer.domain;
    layer._lo=lo;layer._hi=(hi-lo)||1;
    legend.innerHTML='';
    const pal=GLOBE_PAL[layer.palette]||GLOBE_PAL.heat;
    const head=rawEl('div','ghead');
    head.appendChild(rawEl('b',null,T(layer.label)));
    head.appendChild(rawEl('span','pill',T(layer.kind)));
    if(layer.year)head.appendChild(rawEl('span',null,String(layer.year)));
    head.appendChild(rawEl('span',null,TC(Object.keys(layer.values).length,'개국')));
    legend.appendChild(head);
    const b=rawEl('div','bar');
    b.style.background='linear-gradient(90deg,'+pal.map(c=>'rgb('+c.map(Math.round).join(',')+')').join(',')+')';
    legend.appendChild(b);
    const ticks=rawEl('div','ticks');
    const mid=layer.log?Math.sqrt(layer.domain[0]*layer.domain[1]):(layer.domain[0]+layer.domain[1])/2;
    [layer.domain[0],mid,layer.domain[1]].forEach(v=>ticks.appendChild(rawEl('span',null,fmtNum(v))));
    legend.appendChild(ticks);
    legend.appendChild(rawEl('div','src',layer.unit+(layer.log?' · '+T('로그 눈금'):'')+' · '+layer.source+
      (layer.unmatched&&layer.unmatched.length?' · '+T('지도에 없는 지역')+' '+layer.unmatched.join(', '):'')));
    if(opts.onLayer)opts.onLayer(layer);
  }
  function colorOf(ci){
    const v=vals[ci];if(isNaN(v))return nodata;
    return palColor(GLOBE_PAL[layer.palette]||GLOBE_PAL.heat,(v-layer._lo)/layer._hi)}
  /* 화면 좌표 → 경위도. 지구본 밖이면 null */
  function invert(x,y){
    if(st.mode==='flat'){const k=SZ/360*st.zoom,cx=SZ/2,cy=SZ/4;
      const lat=st.lat-(y-cy)/k;if(lat>90||lat<-90)return null;
      let lon=st.lon+(x-cx)/k;lon=((lon+540)%360)-180;return [lon,lat]}
    const Rg=SZ/2*0.94*st.zoom,X=(x-SZ/2)/Rg,Y=-(y-SZ/2)/Rg,r2=X*X+Y*Y;if(r2>1)return null;
    const rho=Math.sqrt(r2),c=Math.asin(rho),sc=Math.sin(c),cc=Math.cos(c),la0=st.lat*DEG,lo0=st.lon*DEG;
    const lat=rho===0?la0:Math.asin(cc*Math.sin(la0)+Y*sc*Math.cos(la0)/rho);
    const lon=lo0+Math.atan2(X*sc,rho*cc*Math.cos(la0)-Y*sc*Math.sin(la0));
    return [((lon/DEG+540)%360)-180,lat/DEG]}
  /* 경위도 → 화면 좌표. 보이지 않는 반구면 null */
  function project(lon,lat){
    if(st.mode==='flat'){const k=SZ/360*st.zoom;let dl=((lon-st.lon+540)%360)-180;
      return [SZ/2+dl*k,SZ/4-(lat-st.lat)*k]}
    const Rg=SZ/2*0.94*st.zoom,la=lat*DEG,lo=(lon-st.lon)*DEG,la0=st.lat*DEG;
    const cosc=Math.sin(la0)*Math.sin(la)+Math.cos(la0)*Math.cos(la)*Math.cos(lo);if(cosc<0)return null;
    return [SZ/2+Rg*Math.cos(la)*Math.sin(lo),SZ/2-Rg*(Math.cos(la0)*Math.sin(la)-Math.sin(la0)*Math.cos(la)*Math.cos(lo))]}
  function cellAt(lon,lat){const gx=Math.min(R.w-1,Math.floor((lon+180)/R.deg)),gy=Math.min(R.h-1,Math.max(0,Math.floor((90-lat)/R.deg)));return grid[gy*R.w+gx]}
  /* 경위도 점열을 선으로. 뒷면·평면 이음매에서 펜을 뗀다 */
  function trace(pts){
    const flat=st.mode==='flat';let pen=false,px=0;
    pts.forEach(([lo,la])=>{const p=project(lo,la);
      if(!p||(flat&&pen&&Math.abs(p[0]-px)>SZ/2)){pen=false;return}
      if(!pen){ctx.moveTo(p[0],p[1]);pen=true}else ctx.lineTo(p[0],p[1]);px=p[0]})}
  function outline(ci,color,width){
    const c=C[ci-1];if(!c)return;
    ctx.beginPath();ctx.lineWidth=width;ctx.strokeStyle=color;ctx.lineJoin='round';
    c.rings.forEach(trace);ctx.stroke()}
  /* 경위도 → 화면 좌표, 뒷면 점은 가장자리 원 위로 눌러 붙인다 (채우기용) */
  function projClamp(lon,lat,Rg){
    const la=lat*DEG,lo=(lon-st.lon)*DEG,la0=st.lat*DEG;
    const cosc=Math.sin(la0)*Math.sin(la)+Math.cos(la0)*Math.cos(la)*Math.cos(lo);
    let x=Rg*Math.cos(la)*Math.sin(lo),y=-Rg*(Math.cos(la0)*Math.sin(la)-Math.sin(la0)*Math.cos(la)*Math.cos(lo));
    if(cosc<0){const r=Math.hypot(x,y)||1;x=x/r*Rg;y=y/r*Rg}
    return [SZ/2+x,SZ/2+y]}
  function ringPath(ring,flat,Rg,k){
    if(!flat){
      /* 전부 뒷면인 고리는 그리지 않는다. 가장자리 원에 눌러 붙인 점들이 원판을 채워
         돌릴 때마다 번쩍인다. 일부만 보이는 고리는 뒷면 점을 가장자리로 눌러 실루엣이 된다. */
      const la0=st.lat*DEG,sla=Math.sin(la0),cla=Math.cos(la0);
      if(!ring.some(([lo,la])=>sla*Math.sin(la*DEG)+cla*Math.cos(la*DEG)*Math.cos((lo-st.lon)*DEG)>=0))return;
      ring.forEach(([lo,la],j)=>{const p=projClamp(lo,la,Rg);if(j)ctx.lineTo(p[0],p[1]);else ctx.moveTo(p[0],p[1])});ctx.closePath();return}
    /* 평면: 경도를 이어 붙여 이음매를 없애고, 좌우 한 바퀴씩 더 그려 잘린 나라를 채운다 */
    let prev=null;const pts=[];
    ring.forEach(([lo,la])=>{let dl=((lo-st.lon+540)%360)-180;
      if(prev!=null){if(dl-prev>180)dl-=360;else if(prev-dl>180)dl+=360}prev=dl;pts.push([dl,la])});
    [-360,0,360].forEach(off=>{pts.forEach(([dl,la],j)=>{const x=SZ/2+(dl+off)*k,y=SZ/4-(la-st.lat)*k;
      if(j)ctx.lineTo(x,y);else ctx.moveTo(x,y)});ctx.closePath()})}
  const rgb=c=>'rgb('+Math.round(c[0])+','+Math.round(c[1])+','+Math.round(c[2])+')';
  function paint(){
    const flat=st.mode==='flat',H=flat?SZ/2:SZ;if(cv.height!==H)cv.height=H;
    wrap.classList.toggle('flat',flat);
    const Rg=SZ/2*0.94*st.zoom,k=SZ/360*st.zoom,cx=SZ/2,cy=SZ/2,ac='rgba('+acc.join(',')+',';
    ctx.clearRect(0,0,SZ,H);
    ctx.save();
    if(flat){ctx.fillStyle=rgb(ocean);ctx.fillRect(0,0,SZ,H)}
    else{
      /* 바깥 글로우와 그림자를 먼저 깔고 원판을 오린다 */
      ctx.restore();ctx.save();
      let g=ctx.createRadialGradient(cx,cy,Rg*0.98,cx,cy,Rg*1.16);
      g.addColorStop(0,ac+(dark?'.42)':'.30)'));g.addColorStop(0.45,ac+(dark?'.12)':'.08)'));g.addColorStop(1,ac+'0)');
      ctx.fillStyle=g;ctx.fillRect(0,0,SZ,H);
      ctx.beginPath();ctx.arc(cx,cy,Rg,0,2*Math.PI);ctx.clip();
      const og=ctx.createRadialGradient(cx-Rg*0.35,cy-Rg*0.35,Rg*0.05,cx,cy,Rg*1.05);
      og.addColorStop(0,rgb(ocean.map(v=>v*1.35+(dark?22:8))));og.addColorStop(0.6,rgb(ocean));og.addColorStop(1,rgb(ocean.map(v=>v*0.55)));
      ctx.fillStyle=og;ctx.fillRect(0,0,SZ,H)}
    /* 나라 채우기 (벡터) */
    C.forEach((c,i)=>{ctx.fillStyle=rgb(colorOf(i+1));ctx.beginPath();c.rings.forEach(r=>ringPath(r,flat,Rg,k));ctx.fill('evenodd')});
    /* 해안선 밝은 띠: 땅과 바다의 경계가 부드럽게 빛난다 */
    ctx.beginPath();ctx.lineWidth=2.4*K;ctx.strokeStyle=(dark?'rgba(255,255,255,':'rgba(255,255,255,')+(dark?'.10)':'.55)');ctx.lineJoin='round';
    C.forEach(c=>c.rings.forEach(trace));ctx.stroke();
    /* 구면 음영: 가장자리 어둡게, 왼쪽 위 하이라이트 */
    if(!flat){
      let g=ctx.createRadialGradient(cx,cy,Rg*0.45,cx,cy,Rg);
      g.addColorStop(0,'rgba(0,0,0,0)');g.addColorStop(0.75,'rgba(0,0,0,.16)');g.addColorStop(0.94,'rgba(0,0,0,.42)');g.addColorStop(1,'rgba(0,0,0,.62)');
      ctx.fillStyle=g;ctx.fillRect(0,0,SZ,H);
      g=ctx.createRadialGradient(cx-Rg*0.4,cy-Rg*0.45,0,cx-Rg*0.4,cy-Rg*0.45,Rg*0.95);
      g.addColorStop(0,'rgba(255,255,255,.16)');g.addColorStop(1,'rgba(255,255,255,0)');
      ctx.fillStyle=g;ctx.fillRect(0,0,SZ,H)}
    ctx.restore();
    /* 경위선 30도 */
    ctx.beginPath();ctx.lineWidth=0.7*K;ctx.strokeStyle=ink+(dark?'.09)':'.10)');
    for(let lo=-180;lo<180;lo+=30){const pts=[];for(let la=-90;la<=90;la+=3)pts.push([lo,la]);trace(pts)}
    for(let la=-60;la<=60;la+=30){const pts=[];for(let lo=-180;lo<=180;lo+=3)pts.push([lo,la]);trace(pts)}
    ctx.stroke();
    /* 국경: 가늘게 */
    ctx.beginPath();ctx.lineWidth=Math.min(1.2,0.4+0.16*st.zoom)*K;ctx.strokeStyle=ink+(dark?'.30)':'.38)');ctx.lineJoin='round';
    C.forEach(c=>c.rings.forEach(trace));ctx.stroke();
    if(!flat){
      /* 대기: 안쪽 림 */
      let g=ctx.createRadialGradient(cx,cy,Rg*0.84,cx,cy,Rg);
      g.addColorStop(0,ac+'0)');g.addColorStop(0.85,ac+(dark?'.16)':'.10)'));g.addColorStop(1,ac+(dark?'.5)':'.3)'));
      ctx.save();ctx.beginPath();ctx.arc(cx,cy,Rg,0,2*Math.PI);ctx.clip();ctx.fillStyle=g;ctx.fillRect(0,0,SZ,SZ);ctx.restore();
      ctx.beginPath();ctx.arc(cx,cy,Rg,0,2*Math.PI);ctx.strokeStyle=ac+(dark?'.7)':'.45)');ctx.lineWidth=1.2*K;ctx.stroke()}
    /* 선택·강조 국가: 은은한 빛 테두리 */
    const selI=st.selected?idxOf[st.selected]:0;
    ctx.save();ctx.shadowColor='rgba('+acc.join(',')+',.9)';ctx.shadowBlur=10*K;
    if(selI)outline(selI,'rgba('+acc.join(',')+',.95)',2.2*K);
    ctx.restore();
    if(st.hover&&st.hover!==selI)outline(st.hover,ink+'.85)',1.5*K);
    /* 확대하면 나라 이름. 중심점이 그 나라 격자 위에 있을 때만 (군도는 바다 위에 찍힌다) */
    if(st.zoom>=2.2){
      ctx.font='600 '+Math.round(11*K)+'px system-ui,sans-serif';ctx.textAlign='center';ctx.textBaseline='middle';
      ctx.fillStyle=ink+'.92)';ctx.shadowColor=dark?'rgba(0,0,0,.8)':'rgba(255,255,255,.9)';ctx.shadowBlur=3*K;
      C.forEach((c,i)=>{if(cellAt(c.c[0],c.c[1])!==i+1)return;const p=project(c.c[0],c.c[1]);
        if(!p||p[0]<0||p[0]>SZ||p[1]<0||p[1]>cv.height)return;ctx.fillText(c.name,p[0],p[1])});
      ctx.shadowBlur=0}
    st.draws++;
  }
  /* 그리기는 프레임마다 한 번. 드래그 중 포인터 이벤트마다 그리면 프레임이 밀려 번쩍인다. */
  let pending=false;
  function draw(){if(pending)return;pending=true;requestAnimationFrame(()=>{pending=false;paint()})}
  function describe(ci,lon,lat){
    readout.innerHTML='';
    if(!ci){readout.appendChild(rawEl('b',null,lon!=null?lon.toFixed(1)+'°, '+lat.toFixed(1)+'°':''));
      readout.appendChild(rawEl('span',null,T('바다')));return}
    const c=C[ci-1];
    readout.appendChild(rawEl('b',null,c.name+' · '+c.iso3));
    [layer].concat(layers.slice(0,4).filter(l=>l!==layer)).forEach(l=>{const v=l.values[c.iso3];if(v==null)return;
      const s=rawEl('span',null);s.appendChild(rawEl('i',null,T(l.label)));
      s.appendChild(document.createTextNode(' '+fmtNum(v)+' '+l.unit));readout.appendChild(s)});
  }
  function select(iso3){
    st.selected=iso3;draw();
    const c=C.find(x=>x.iso3===iso3)||null;
    if(opts.onSelect)opts.onSelect(c);
    if(c)describe(idxOf[iso3]);
  }
  const pos=e=>{const b=cv.getBoundingClientRect();return [(e.clientX-b.left)*SZ/b.width,(e.clientY-b.top)*SZ/b.width]};
  let dragging=null;
  cv.addEventListener('pointerdown',e=>{dragging={x:e.clientX,y:e.clientY,lon:st.lon,lat:st.lat,moved:false};cv.setPointerCapture(e.pointerId)});
  cv.addEventListener('pointermove',e=>{
    const [x,y]=pos(e);
    if(dragging){const dx=e.clientX-dragging.x,dy=e.clientY-dragging.y;
      if(Math.abs(dx)+Math.abs(dy)>4)dragging.moved=true;
      const b=cv.getBoundingClientRect(),s=SZ/b.width;
      const per=st.mode==='flat'?1/(SZ/360*st.zoom):1/(SZ/2*0.94*st.zoom)/DEG;
      st.lon=((dragging.lon-dx*s*per+540)%360)-180;st.lat=Math.max(-85,Math.min(85,dragging.lat+dy*s*per));
      draw();return}
    const ll=invert(x,y);const ci=ll?cellAt(ll[0],ll[1]):0;
    if(ci!==st.hover){st.hover=ci;draw()}
    if(ll)describe(ci,ll[0],ll[1]);else if(st.selected)describe(idxOf[st.selected])});
  cv.addEventListener('pointerleave',()=>{if(st.hover){st.hover=0;draw()}if(st.selected)describe(idxOf[st.selected])});
  const up=e=>{if(!dragging)return;const d=dragging;dragging=null;
    if(!d.moved){const [x,y]=pos(e),ll=invert(x,y);
      if(ll){st.lon=ll[0];st.lat=Math.max(-85,Math.min(85,ll[1]));st.zoom=Math.min(16,st.zoom*1.5);
        const ci=cellAt(ll[0],ll[1]);st.selected=ci?C[ci-1].iso3:st.selected;draw();
        if(ci){select(C[ci-1].iso3)}}}};
  cv.addEventListener('pointerup',up);cv.addEventListener('pointercancel',()=>{dragging=null});
  cv.addEventListener('wheel',e=>{e.preventDefault();st.zoom=Math.max(0.6,Math.min(16,st.zoom*(e.deltaY<0?1.2:1/1.2)));draw()},{passive:false});
  selL.onchange=()=>{setLayer(selL.value);draw()};
  setLayer(st.layer);draw();
  root.appendChild(wrap);
  const api={wrap,state:st,setLayer:k=>{setLayer(k);draw()},select,layerOf:()=>layer,countries:C};
  if(opts.select){st.selected=opts.select;draw();const c=C.find(x=>x.iso3===opts.select);if(c){describe(idxOf[opts.select]);if(opts.onSelect)opts.onSelect(c)}}
  return api;
}

/* 값 단위가 자유로운 선 그래프 (multiLine 은 비율 전용이다). series=[{name,values}],
   labels 는 x 눈금. fmt 가 y 눈금 서식, every 개마다 x 라벨. 0 선은 값 범위에 0 이 들면 긋는다. */
function lineChart(series,labels,{fmt,every=10,title,note,minH=200,maxH=300}={}){
  fmt=fmt||fmtNum;
  const many=series.length>1;
  const box=fluidChart((w,h)=>{
    const padL=54,padR=many?16:84,padT=10,padB=24;
    const all=series.flatMap(s=>s.values).filter(v=>v!=null);
    const max=Math.max(...all),min=Math.min(...all),span=(max-min)||1;
    const x=k=>padL+k*(w-padL-padR)/Math.max(labels.length-1,1);
    const y=v=>h-padB-((v-min)/span)*(h-padT-padB);
    const s=svgEl(w,h,title||'');s.style.maxWidth='none';
    [0,1/3,2/3,1].forEach(t=>{const v=min+span*t;
      svgNode(s,'line',{x1:padL,x2:w-padR,y1:y(v),y2:y(v),stroke:'currentColor',opacity:.08});
      svgNode(s,'text',{x:padL-6,y:y(v)+3,'text-anchor':'end','font-size':10,fill:'currentColor',opacity:.6},fmt(v))});
    if(min<0&&max>0)svgNode(s,'line',{x1:padL,x2:w-padR,y1:y(0),y2:y(0),stroke:'currentColor',opacity:.35,'stroke-dasharray':'4 3'});
    series.forEach((sr,si)=>{
      const col='var('+CHART_PALETTE[si%CHART_PALETTE.length]+')';
      const pts=sr.values.map((v,k)=>v==null?null:x(k)+','+y(v)).filter(Boolean).join(' ');
      svgNode(s,'polyline',{points:pts,fill:'none',stroke:col,'stroke-width':sr.width||1.8,'stroke-linejoin':'round'});
      let lk=-1;sr.values.forEach((v,k)=>{if(v!=null)lk=k});
      if(lk>=0){svgNode(s,'circle',{cx:x(lk),cy:y(sr.values[lk]),r:3,fill:col});
        if(!many)svgNode(s,'text',{x:x(lk)+6,y:y(sr.values[lk])+3,'font-size':10,fill:col},sr.name)}});
    labels.forEach((lb,k)=>{if(k%every)return;
      svgNode(s,'text',{x:x(k),y:h-7,'text-anchor':'middle','font-size':10,fill:'currentColor',opacity:.6},lb)});
    return s},{ratio:0.42,minH,maxH,seed:640,title:null,note});
  if(many){const lg=rawEl('div','lgd');
    series.forEach((sr,si)=>{const it=rawEl('span');const dot=rawEl('i');dot.style.background='var('+CHART_PALETTE[si%CHART_PALETTE.length]+')';
      it.appendChild(dot);it.appendChild(document.createTextNode(sr.name));lg.appendChild(it)});
    box.appendChild(lg)}
  return box;
}

/* 기후 개요의 오른쪽 패널. 지구본이 고른 층·국가에 따라 다시 그린다. */
function geoPanel(root,layers,exposure){
  const G=D.geo,S=G.series||{},C=G.countries,byIso={};C.forEach(c=>{byIso[c.iso3]=c});
  const wrap=rawEl('div','gpanel');root.appendChild(wrap);
  const topCard=el('div','card'),expCard=el('div','card'),warmCard=el('div','card');
  wrap.appendChild(topCard);
  if(S.global_temp_anomaly){
    const c=el('div','card');c.appendChild(el('h3',null,'지구 평균 기온 편차 (1850년~, 1951~1980 기준)'));
    const g=S.global_temp_anomaly;
    c.appendChild(lineChart([{name:T('세계'),values:g.values}],g.years.map(String),{fmt:v=>v.toFixed(1)+'°C',every:25}));
    c.appendChild(rawEl('div','meta',T('마지막 연도')+' '+g.years[g.years.length-1]+' · '+fmtNum(g.values[g.values.length-1])+'°C · Berkeley Earth Land+Ocean · '+T('원장')+' rdm_ext_climate_series'));
    wrap.appendChild(c)}
  if(S.country_warming)wrap.appendChild(warmCard);
  if(S.disaster_global){
    const c=el('div','card');c.appendChild(el('h3',null,'세계 재해 피해 인구 (연도별 · 홍수·폭풍·가뭄·극한기온)'));
    const g=S.disaster_global,nm={flood:'홍수',storm:'폭풍',drought:'가뭄',extreme_temperature:'극한기온'};
    c.appendChild(lineChart(Object.keys(nm).map(k=>({name:T(nm[k]),values:g.values[k].map(v=>v==null?null:v/1e6)})),
      g.years.map(String),{fmt:v=>Math.round(v)+'M',every:10}));
    c.appendChild(rawEl('div','meta',T('단위 백만 명')+' · EM-DAT (CRED) · Gapminder · '+T('원장')+' rdm_ext_climate_series'));
    wrap.appendChild(c)}
  function onLayer(layer){
    topCard.innerHTML='';
    topCard.appendChild(el('h3',null,'선택 층 상위 12개국'));
    const items=Object.entries(layer.values).map(([iso,v])=>({iso,value:v})).sort((a,b)=>b.value-a.value).slice(0,12)
      .map(x=>{const ex=exposure&&exposure.values[x.iso];
        return {label:(byIso[x.iso]?byIso[x.iso].name:x.iso)+(ex?' ● '+T('익스포저')+' '+fmtNum(ex)+'%':''),value:x.value}});
    topCard.appendChild(barList(items,{money:false}));
    topCard.appendChild(rawEl('div','meta',T(layer.label)+' · '+layer.unit+(layer.year?' · '+layer.year:'')+' · ● '+T('이 기관의 익스포저 국가')));
    if(exposure&&Object.keys(exposure.values).length){
      expCard.innerHTML='';
      expCard.appendChild(el('h3',null,'익스포저 가중 기후 노출 (이 기관의 국가 구성 기준)'));
      const rows=[];
      layers.filter(l=>l.key!=='exposure').forEach(l=>{
        let sw=0,sv=0;Object.entries(exposure.values).forEach(([iso,w])=>{const v=l.values[iso];if(v!=null){sw+=w;sv+=w*v}});
        if(!sw)return;
        const xs=Object.values(l.values).sort((a,b)=>a-b),med=xs[Math.floor(xs.length/2)];
        const wa=sv/sw,ratio=med?wa/med:null;
        const r2=v=>Math.abs(v)>=100?Math.round(v):+v.toFixed(2);
        rows.push([T(l.label),fmtNum(r2(wa))+' '+l.unit,fmtNum(r2(med))+' '+l.unit,ratio==null?'-':ratio.toFixed(2)+'x',fmtNum(r2(sw))+'%'])});
      expCard.appendChild(simpleTable(['지표','익스포저 가중 평균','세계 중앙값','배율','매칭 익스포저'],rows))}
  }
  function onSelect(c){
    if(!S.country_warming)return;
    warmCard.innerHTML='';
    const cw=S.country_warming,vals=c?cw.values[c.iso3]:null;
    warmCard.appendChild(el('h3',null,'선택 국가의 온난화 경로 (10년 평균 기온 편차)'));
    if(!vals){warmCard.appendChild(el('div','note','지구본에서 나라를 누르면 그 나라의 1900년대 이후 10년 평균 기온 편차가 나온다. 이 나라는 Berkeley Earth 지표 기온 자료가 없다.'));return}
    warmCard.appendChild(rawEl('div','meta',c.name+' · '+c.iso3+' · '+T('1951~1980 기준')));
    warmCard.appendChild(bars(cw.years.map((y,k)=>({label:y+'s',value:vals[k]==null?0:vals[k],tone:vals[k]>0?'bad':'accent'})),{fmt:v=>v.toFixed(2)+'°C'}));
    warmCard.appendChild(rawEl('div','meta','Berkeley Earth · '+T('원장')+' rdm_ext_climate_series'));
  }
  return {onLayer,onSelect,expCard:exposure&&Object.keys(exposure.values).length?expCard:null};
}

function climateOverview(root){
  if(!clrGate(root))return;
  const C=D.climate,K=C.capital,Q=D.req_trace_clr.coverage;
  root.appendChild(el('p','lead','전환·물리적 위험의 ECL 상승분, NGFS 자본 경로, 시나리오 카탈로그, ICAAP 인벤토리의 기후 항목, 요건 커버리지를 한 화면에서 본다.'));
  if(D.geo){
    const two=rawEl('div','geo2');
    const gc=el('div','card');gc.appendChild(el('h3',null,'세계 기후리스크 지도 (지구본 히트맵)'));
    gc.appendChild(el('div','meta','드래그로 돌리고, 휠로 확대·축소하고, 누르면 그 나라를 골라 가운데로 확대한다. 층은 전부 실측이다: 기온은 Berkeley Earth, 강수·물리위험은 World Bank WDI, 재해는 EM-DAT, CO2·에너지는 Our World in Data, 익스포저는 이 기관의 국가 구성이다.'));
    const exposure=D.geo_exposure&&Object.keys(D.geo_exposure.values).length?D.geo_exposure:null;
    const layers=D.geo.layers.concat(exposure?[exposure]:[]);
    two.appendChild(gc);
    const panel=geoPanel(two,layers,exposure);
    worldGlobe(gc,layers,{onLayer:panel.onLayer,onSelect:panel.onSelect,select:'KOR'});
    gc.appendChild(rawEl('div','meta',D.geo.licences.map(l=>T(l.item)+': '+l.text).join(' · ')));
    root.appendChild(two);
    if(panel.expCard)root.appendChild(panel.expCard);
    /* 외부 자료는 RDM 을 거친다. 원천 파일 등록과 지표·시계열 원장을 그대로 보인다. */
    [['외부 원천 파일 등록 (RDM 인터페이스)','rdm_ext_source'],['국가별 기후 지표 원장','rdm_ext_climate_indicator'],
     ['기후 시계열 원장 (세계·국가)','rdm_ext_climate_series']].forEach(([t,key])=>{
      const f=D.data[key];if(!f)return;const c=el('div','card');c.appendChild(el('h3',null,t));
      c.appendChild(table(f));c.appendChild(srcMeta(f));root.appendChild(c)})}
  else root.appendChild(el('div','note bad','RDM 원장에 외부 기후 자료(rdm_ext_*)가 없다. DB 적재본이면 db-init 뒤 db-load 로 다시 적재해야 한다.'));
  const wt=C.transition.find(l=>l.scenario===C.worst_transition);
  const wp=C.physical.find(l=>l.scenario===C.worst_physical);
  const g=el('div','grid');
  const tile=(lab,val,sub,tone)=>{const c=el('div','card kpi');
    c.appendChild(el('div','lab',lab));c.appendChild(rawEl('div','val '+(tone||''),val));
    if(sub)c.appendChild(rawEl('div','sub',sub));g.appendChild(c)};
  tile('전환위험 최대 ECL 상승',fmtMoney(wt.uplift),clrLegLabel(wt),'warn');
  tile('물리적 위험 최대 ECL 상승',fmtMoney(wp.uplift),clrLegLabel(wp),'warn');
  tile('NGFS 경로 최저 보통주자본비율',pctv(K.worst.cet1_ratio,2),
    clrName(K.worst.scenario)+' · '+K.worst.year+' · '+T('요구')+' '+pctv(K.required_cet1,1),
    K.worst.cet1_ratio<K.required_cet1?'bad':'good');
  tile('기후 요건 커버리지',TC(Q['부분'],'건')+' / '+TC(Q.n,'건'),
    T('부분')+' '+Q['부분']+' · '+T('미반영')+' '+Q['미반영'],Q['반영']?'good':'warn');
  root.appendChild(g);

  const ag=el('div','agrid');
  const c1=el('div','card');c1.appendChild(el('h3',null,'시나리오별 ECL 상승분 (전환 6 · 물리 3)'));
  c1.appendChild(bars(C.transition.concat(C.physical).map(l=>({label:clrShort(l),value:l.uplift})),{fmt:fmtMoney}));
  ag.appendChild(c1);
  const tx=D.data['icaap_risk_taxonomy'];
  const c2=el('div','card');c2.appendChild(el('h3',null,'ICAAP 인벤토리의 기후 항목'));
  if(tx){const i=frameIdx(tx);
    const rows=tx.rows.filter(r=>/CLM|기후/.test(String(r[i.risk_id])+String(r[i.risk_name])));
    c2.appendChild(table({columns:tx.columns,labels:tx.labels,rows:rows,total:rows.length,shown:rows.length}));
    c2.appendChild(srcMeta(tx))}
  else c2.appendChild(el('div','note','원장 icaap_risk_taxonomy 이 payload에 없다'));
  ag.appendChild(c2);
  root.appendChild(ag);

  const sc=el('div','card');sc.appendChild(el('h3',null,'기후 시나리오 카탈로그 (scenario_library · climate 계열)'));
  sc.appendChild(simpleTable(['코드','이름','시계(년)','CO2 가격 ($/t)','GDP 성장 충격','주택가격 충격','심각도','인용'],
    C.scenarios.map(x=>[x.short,x.name,x.horizon_years,x.co2_price,pctv(x.gdp_growth,1),
      pctv(x.hpi_korea,1),x.severity,x.citation])));
  root.appendChild(sc);

  /* 요건 커버리지를 장별 100% 띠로. 레지스터는 요건 추적 화면과 같은 payload 다. */
  const rq=el('div','card');rq.appendChild(el('h3',null,'기후 요건 72건 · 장별 커버리지'));
  const rows=Q.chapters.map(ch=>{const pre='CLR-'+ch.no+'-';
    const n=st=>D.req_trace_clr.rows.filter(r=>r.id.startsWith(pre)&&r.status===st).length;
    return {label:ch.no+' · '+ch.title,items:[{label:T('반영'),value:n('반영'),tone:'good'},
      {label:T('부분'),value:n('부분'),tone:'warn'},{label:T('미반영'),value:n('미반영'),tone:'bad'}]}});
  rq.appendChild(shareStrips(rows,{}));
  root.appendChild(rq);
}

function climateTransition(root){
  if(!clrGate(root))return;
  const C=D.climate,K=C.capital;
  root.appendChild(el('p','lead','탄소가격이 부문별 PD 를 올리고 그만큼 ECL 이 오른다. 시나리오 셋 × 시계 둘(2030·2050)의 상승분, 고른 시나리오의 부문 분해, NGFS 탄소가격 경로를 본다.'));
  const c1=el('div','card');c1.appendChild(el('h3',null,'시나리오·시계별 ECL 상승분'));
  c1.appendChild(bars(C.transition.map(l=>({label:clrShort(l),value:l.uplift})),{fmt:fmtMoney}));
  root.appendChild(c1);
  clrSelectPane(root,C.transition,C.worst_transition);
  root.appendChild(clrPathTable(K,'co2_paths','NGFS 탄소가격 경로 ($/tCO2 · 5년 간격)',v=>fmtNum(v)));
}

function climatePhysical(root){
  if(!clrGate(root))return;
  const C=D.climate,K=C.capital;
  root.appendChild(el('p','lead','재해강도가 부문별 LGD 를 올리고 그만큼 ECL 이 오른다. 경로 셋의 상승분, 고른 경로의 부문 분해, NGFS 재해강도 경로를 본다.'));
  const c1=el('div','card');c1.appendChild(el('h3',null,'경로별 ECL 상승분'));
  c1.appendChild(hbars(C.physical.map(l=>({label:clrLegLabel(l),value:l.uplift,sub:l.narrative})),{}));
  root.appendChild(c1);
  clrSelectPane(root,C.physical,C.worst_physical);
  const c3=el('div','card');c3.appendChild(el('h3',null,'NGFS 재해강도 경로 (누적, 5년 간격)'));
  c3.appendChild(multiLine(Object.keys(K.hazard_paths).map(k=>({name:clrName(k),values:K.hazard_paths[k]})),
    K.horizon.map(String),null));
  root.appendChild(c3);
}

function climateCapital(root){
  if(!clrGate(root))return;
  const K=D.climate.capital,f=K.path,i=frameIdx(f);
  root.appendChild(el('p','lead','NGFS 시나리오 셋을 2030년부터 2060년까지 5년 간격으로 밀어 보통주자본비율 경로를 그린다. 탄소가격이 PD 를, 재해강도가 LGD 를 올려 ECL 증분만큼 자본이 줄고 RWA 가 는다. 요구선은 최저비율에 버퍼를 더한 값이다.'));
  const scen=[...new Set(f.rows.map(r=>r[i.scenario]))];
  const years=[...new Set(f.rows.map(r=>r[i.year]))];
  const at=(sc,y)=>f.rows.find(r=>r[i.scenario]===sc&&r[i.year]===y);
  const c1=el('div','card');c1.appendChild(el('h3',null,'보통주자본비율 경로 · NGFS 3시나리오'));
  c1.appendChild(multiLine(scen.map(sc=>({name:clrName(sc),
    values:years.map(y=>{const r=at(sc,y);return r?r[i.cet1_ratio]:null})})),years.map(String),K.required_cet1));
  c1.appendChild(rawEl('div','meta',TP('기준 보통주자본비율',pctv(K.base_cet1,2))+' · '+TP('요구',pctv(K.required_cet1,2))));
  root.appendChild(c1);
  const c2=el('div','card');c2.appendChild(el('h3',null,'시나리오별 최저점'));
  c2.appendChild(statTiles(scen.map(sc=>{const y=K.binding_year[sc],r=at(sc,String(y));
    return {label:clrName(sc),value:r?r[i.cet1_ratio]:0,
      sub:TP('최저 연도',y)+' · '+r[i.delta_cet1_pp].toFixed(2)+'%p',
      tone:r&&r[i.cet1_ratio]<K.required_cet1?'bad':'good'}}),{money:false,fmt:v=>pctv(v,2)}));
  root.appendChild(c2);
  const c3=el('div','card');c3.appendChild(el('h3',null,'경로 원표 (시나리오 × 연도)'));
  c3.appendChild(table(f));
  root.appendChild(c3);
}

/* ---- 기후리스크 · 금융배출량과 기후 공시 (PCAF Part A 5.2 기업대출, 한국 지속가능성 공시기준 제2호 문단 B62).
   값·상태·범주 이름은 clm_fe_* 10장과 disc_climate_* 4장의 원장 값이고 화면은 고르고 세기만 한다.
   금융배출량을 다시 계산하지 않으며, 차주 단위 원장(미리보기)은 집계하지 않는다. 차주 재무와 배출 자료는
   합성이고 설정값은 기관 승인 전이다. 상세설계의 clr_* 표준 원장 형식(행 버전·해시·실행 참조)은 아니다. ---- */
function feVal(v,u){
  if(v==null)return '-';
  if(u==='ratio')return pctv(v,1);
  if(u==='KRW')return fmtMoney(v);
  return (Number.isInteger(v)||Math.abs(v)>=1000)?fmtNum(Math.round(v)):v.toFixed(2)}
function feSummary(){const f=aiFull('clm_fe_summary');if(!f)return null;const i=frameIdx(f),m={};
  f.rows.forEach(r=>{m[r[i.metric_id]]={name:r[i.metric_name],v:r[i.value],u:r[i.unit],note:r[i.note]}});
  return {f,m}}
/* 단위가 서로 다른 지표 타일. 막대를 그리지 않는다: 점수·비율·배수를 한 척도에 두면 없는 비교가 생긴다. */
function feTiles(S,ids){const g=rawEl('div','stats kstats');
  ids.forEach(id=>{const x=S.m[id];if(!x)return;const t=rawEl('div','stat');
    const lab=rawEl('div','sl',String(x.name));lab.title=String(x.note||'');t.appendChild(lab);
    t.appendChild(rawEl('div','sv',feVal(x.v,x.u)));
    if(x.u!=='ratio'&&x.u!=='KRW')t.appendChild(rawEl('div','ss',String(x.u)));
    g.appendChild(t)});
  return g}
const FE_OPT_TONE=c=>c==='Option 1'?'good':c==='Option 2'?'accent':'warn';
/* 금융배출량: Scope별 타일, 산출 범위, 품질·집중도 지표, 세부 업종 막대, 부문 구성 띠, 자료 유형 띠, 민감도, 예외 */
function financedCharts(root){
  const S=feSummary();
  if(S){const tile=(id,tone)=>({label:String(S.m[id].name),value:S.m[id].v,tone});
    const has=ids=>ids.filter(k=>S.m[k[0]]);
    const a=aiCard('금융배출량 (Scope별, tCO2e)',statTiles(has([['FE_S1'],['FE_S2'],['FE_S3']]).map(k=>tile(k[0])),
      {money:false,fmt:v=>fmtNum(Math.round(v))}),S.f);
    const b=aiCard('산출 범위 (대출잔액)',statTiles(has([['EXP_COVERED','good'],['EXP_EXCLUDED','bad'],['EXP_UNMEASURED','warn']])
      .map(k=>tile(k[0],k[1])),{share:true}),S.f);
    agtPair(root,[a,b]);
    root.appendChild(aiCard('데이터 품질, 산출 포함 비율, 집중도',feTiles(S,['DQ_S12','DQ_S3','COV_IN_SCOPE','COV_TOTAL',
      'INTENSITY_S12','TOP10_SHARE_S12','TOP10_SHARE_BALANCE','CHALLENGER_RATIO']),S.f))}
  const bd=aiFull('clm_fe_breakdown');
  if(bd){const i=frameIdx(bd);const dim=d=>bd.rows.filter(r=>eqv(r[i.dimension],d));
    const ind=dim('세부 업종').filter(r=>r[i.financed_s12]!=null).sort((x,y)=>y[i.financed_s12]-x[i.financed_s12]);
    const sec=dim('포트폴리오 부문');
    const part=col=>sec.map(r=>({label:String(r[i.category_name]),value:r[i[col]]||0}));
    const opt=d=>dim(d).map(r=>({label:String(r[i.category_name]),value:r[i.balance]||0,tone:FE_OPT_TONE(r[i.category])}));
    /* 오른쪽 칸에 구성 띠 둘을 쌓는다. 왼쪽 막대 목록이 길어 한 장만 두면 칸이 빈다. */
    const right=rawEl('div');right.style.cssText='display:grid;gap:10px;align-content:start';
    right.appendChild(aiCard('부문별 구성: 대출잔액 대 금융배출량',shareStrips([{label:T('대출잔액'),items:part('balance_share')},
      {label:'Scope 1+2',items:part('s12_share')}],{fmt:v=>pctv(v,1)}),bd));
    right.appendChild(aiCard('자료 유형별 대출잔액 구성',shareStrips([{label:'Scope 1+2',items:opt('자료 유형 (Scope 1+2)')},
      {label:'Scope 3',items:opt('자료 유형 (Scope 3)')}],{fmt:fmtMoney}),bd));
    agtPair(root,[hbars(ind.map(r=>({label:String(r[i.category_name]),value:r[i.financed_s12]})),
      {title:'세부 업종별 금융배출량 Scope 1+2 (tCO2e)',money:false,src:srcMeta(bd)}),right])}
  const sn=aiFull('clm_fe_sensitivity'),ex=aiFull('clm_fe_exception'),low=[];
  if(sn){const i=frameIdx(sn);const rows=sn.rows.filter(r=>r[i.scenario_id]!=='BASE');
    low.push(aiCard('민감도: 기준 대비 변화율',heatGrid(rows.map(r=>String(r[i.scenario_name])),
      ['Scope 1+2','Scope 3',T('추정분')],rows.map(r=>[r[i.chg_s12]||0,r[i.chg_s3]||0,r[i.chg_estimated]||0]),
      {fmt:v=>{const t=(v*100).toFixed(1);return (+t>0?'+':'')+(+t===0?'0.0':t)+'%'},tone:v=>v>0?'warn':'accent'}),sn))}
  if(ex&&ex.total){const x=aiCross(ex,'exception_name','handling');
    low.push(hbars(x.rows.map(n=>({label:n,value:x.rowTot.get(n)})),{title:'예외 종류별 건수',money:false,src:srcMeta(ex)}))}
  agtPair(root,low);
}
const DISC_DET_TONE=v=>(eqv(v,'공시 대상')||eqv(v,'공시 대상 (확대 여부 검토 중)')||eqv(v,'판정 보류 (상장 여부 미설정)'))?'warn':'';
const DISC_FACT_TONE=v=>eqv(v,'시범 산출')?'':eqv(v,'미산출')?'bad':'warn';
const DISC_CAL_RANK=v=>eqv(v,'완료')?0:eqv(v,'확정')?1:eqv(v,'예정')?2:3;
/* 기후 공시: 단계별 적용 판정 타일, 구분 × 연도 일정, 공시 요구 항목 상태, 일정 상태, 관할권 근거 상태 */
function disclosureCharts(root){
  const ap=aiFull('disc_climate_applicability');
  if(ap&&ap.total){const i=frameIdx(ap);const g=rawEl('div','stats kstats');
    ap.rows.forEach(r=>{const t=rawEl('div','stat');
      t.appendChild(rawEl('div','sl',T('적용 단계')+' '+r[i.phase]+' · '+T('연결자산총액 기준')+' '+fmtMoney(r[i.asset_threshold])));
      t.appendChild(rawEl('div','sv',String(r[i.first_disclosure_year])));
      t.appendChild(rawEl('span','pill '+DISC_DET_TONE(r[i.determination]),String(r[i.determination])));
      t.appendChild(rawEl('div','ss',T('Scope 3 최초 공시')+' '+r[i.scope3_disclosure_year]+' · '+r[i.legal_status]));
      g.appendChild(t)});
    const r0=ap.rows[0];
    const c=cardOf('적용 단계와 이 기관의 판정 (큰 숫자는 최초 공시 연도)',g);
    c.appendChild(rawEl('div','meta',T('규모 판정 기준')+' '+r0[i.size_basis]+' '+fmtMoney(r0[i.size_amount])
      +' · '+T('상장 여부')+' '+r0[i.listing_status]));
    c.appendChild(srcMeta(ap));root.appendChild(c)}
  const cal=aiFull('disc_climate_calendar'),ft=aiFull('disc_climate_fact'),cards=[];
  if(cal){const x=aiCross(cal,'topic','event_year',{rankCol:v=>+v});
    cards.push(aiCard('구분 × 연도 일정 수',heatGrid(x.rows,x.cols,x.matrix,{}),cal))}
  if(ft){const x=aiCross(ft,'status','standard');
    cards.push(hbars(x.rows.map(s=>({label:s,value:x.rowTot.get(s),tone:DISC_FACT_TONE(s)})),
      {title:'공시 요구 항목의 상태별 건수',money:false,src:srcMeta(ft)}))}
  agtPair(root,cards);
  const jr=aiFull('disc_climate_jurisdiction'),low=[];
  if(cal){const x=aiCross(cal,'status','topic',{rankRow:DISC_CAL_RANK});
    low.push(aiCard('일정의 확인일 현재 상태',statTiles(x.rows.map(s=>({label:s,value:x.rowTot.get(s),
      tone:eqv(s,'완료')?'good':eqv(s,'법 개정 전제')?'warn':'accent'})),{money:false,share:true}),cal))}
  if(jr){const x=aiCross(jr,'evidence_status','jurisdiction');
    low.push(aiCard('관할권 비교의 근거 상태',statTiles(x.rows.map(s=>({label:s,value:x.rowTot.get(s),
      tone:eqv(s,'원문확인')?'good':'warn'})),{money:false,share:true}),jr))}
  agtPair(root,low);
}

/* ---- AI리스크 · 개요 (해설서 UI-01 현황판에 해당) ----
   이 하네스는 언어모형을 호출하지 않는 결정론 산출 라이브러리다. AI 리스크 통제로
   실재하는 것은 에이전트 레지스트리·활동·추적 사슬·마스킹 규칙·범위형 비상정지·
   4-Eyes 승인·접근 판정 원장이다. 해설서의 엔티티 테이블 43장은 카탈로그에 없고,
   UI-01~12 가운데 원장이 없는 화면(고객권리 등)은 만들지 않는다. */
const AI_UI_MAP=[
  ['UI-01','현황판','BR-001 · 045~048','AI 리스크 개요'],
  ['UI-02','자산등록','BR-009~012','AI 인벤토리·위험분류'],
  ['UI-03','적용성·위험','BR-006 · 010','AI 인벤토리·위험분류 (법적 적용성 판정 없음)'],
  ['UI-04','데이터·공급망','BR-013~020 · 053~055','정보흐름·마스킹 (공급자 계약 원장 없음)'],
  ['UI-05','검증계획/결과','BR-021~032','모형 인벤토리 · 검증 일정 (생성형 AI 평가 없음)'],
  ['UI-06','실행승인','BR-033~036','실행승인·게이트'],
  ['UI-07','정책·배포','BR-037~044','변경통제 · 모형 수명주기'],
  ['UI-08','실행 추적','BR-065~066','AI 거버넌스 · 실행·감사추적'],
  ['UI-09','사고·중단','BR-049~052','사고·경보·중단'],
  ['UI-10','고객권리','BR-057~060','없음 (요청 원장·통지 없음)'],
  ['UI-11','감사·보고','BR-061~068','실행·감사추적 · 감독보고'],
  ['UI-12','설정·예외','BR-003 · 007~008','예외·조치 (통제 예외 원장 없음)']];
/* ---- AI리스크 시각화. 3D 기둥은 원장 두 축의 교차 집계, 2D 는 열지도·누적선·타일이다.
   전부 payload 원장에서 센 값이고 화면이 새 수치를 만들지 않는다. 원장이 전량 실리지 않은
   표(shown < total)는 집계하지 않고 건너뛴다. 조용히 일부만 세면 표와 그림이 어긋난다. ---- */
function aiFull(key){const f=D.data[key];return (f&&f.shown>=f.total)?f:null}
const AI_SEP=' ⟂ ';
/* 두 열의 교차 집계. split 이 있으면 열 값을 그 구분자로 쪼개 여러 칸에 센다(도구 목록).
   val 이 있으면 건수 대신 그 열의 합이다. rankRow/rankCol 은 라벨 정렬 함수다. */
function aiCross(f,rowCol,colCol,{val,split,rankCol,rankRow,topRows,topCols}={}){
  const i=frameIdx(f);const R=new Map(),C=new Map(),M=new Map();
  f.rows.forEach(r=>{const rk=String(r[i[rowCol]]==null?'-':r[i[rowCol]]);
    const raw=r[i[colCol]];
    const cs=split?String(raw||'').split(split).map(x=>x.trim()).filter(Boolean):[String(raw==null?'-':raw)];
    const w=val?(+r[i[val]]||0):1;
    cs.forEach(ck=>{R.set(rk,(R.get(rk)||0)+w);C.set(ck,(C.get(ck)||0)+w);
      const k=rk+AI_SEP+ck;M.set(k,(M.get(k)||0)+w)})});
  let rows=[...R.keys()].sort((a,b)=>R.get(b)-R.get(a)),cols=[...C.keys()].sort((a,b)=>C.get(b)-C.get(a));
  if(rankRow)rows.sort((a,b)=>rankRow(a)-rankRow(b));
  if(rankCol)cols.sort((a,b)=>rankCol(a)-rankCol(b));
  if(topRows)rows=rows.slice(0,topRows);if(topCols)cols=cols.slice(0,topCols);
  return {rows,cols,matrix:rows.map(r=>cols.map(c=>M.get(r+AI_SEP+c)||0)),rowTot:R,colTot:C};
}
/* 2D 열지도. 값이 클수록 진하고, tone(v,row,col) 이 있으면 그 색 변수로 칠한다. 라벨은
   원장 값이라 T() 를 거치지 않는다(영문 빌드는 즉석 변환기가 옮긴다). */
function heatGrid(rows,cols,matrix,{fmt,tone}={}){
  const f=fmt||fmtNum;const max=Math.max(...matrix.flat().map(Math.abs))||1;
  const hm=el('div','hm');hm.style.gridTemplateColumns='auto repeat('+cols.length+',minmax(0,1fr))';
  hm.appendChild(rawEl('span','hh',''));
  cols.forEach(c=>{const h=rawEl('span','hh',String(c).slice(0,14));h.title=String(c);hm.appendChild(h)});
  rows.forEach((r,y)=>{const h=rawEl('span','hr',String(r).slice(0,22));h.title=String(r);hm.appendChild(h);
    cols.forEach((c,x)=>{const v=matrix[y][x];const cell=rawEl('span','hc',v?f(v):'·');
      cell.title=r+' × '+c+': '+f(v);
      if(v){const pct=Math.round(Math.abs(v)/max*55)+12;
        cell.style.background='color-mix(in srgb, var(--'+((tone&&tone(v,r,c))||'accent')+') '+pct+'%, transparent)'}
      hm.appendChild(cell)})});
  return hm;
}
function aiCard(title,child,f){const c=cardOf(title,child);if(f)c.appendChild(srcMeta(f));return c}
/* 칸이 적은 3D 기둥은 폭을 줄인다. 2×3 격자를 화면 폭으로 늘리면 기둥만 커지고 정보는 그대로다. */
function ai3d(matrix,rows,cols,opts){const b=bars3d(matrix,rows,cols,opts);const n=matrix.length*((matrix[0]||[]).length);
  b.style.maxWidth=n<=12?'640px':n<=40?'860px':'none';return b}
/* 행위자 열을 에이전트 레지스트리와 이어 도메인·위험등급 열을 덧붙인 프레임. 추적·활동 원장은
   행위자마다 행 수가 같아 행위자 축 자체로는 기복이 없다. 레지스트리의 도메인 축으로 접어야 분포가 보인다. */
function aiWithAgentMeta(f,actorCol){
  const reg=aiFull('agent_registry');if(!reg||!f)return null;
  const ri=frameIdx(reg),fi=frameIdx(f);const meta=new Map();
  reg.rows.forEach(r=>{meta.set(String(r[ri.agent_name]),[r[ri.domain],r[ri.risk_tier]]);meta.set(String(r[ri.agent_id]),[r[ri.domain],r[ri.risk_tier]])});
  const rows=f.rows.map(r=>{const m=meta.get(String(r[fi[actorCol]]))||['-','-'];return r.concat(m)});
  return {columns:f.columns.concat(['agent_domain','agent_tier']),rows,total:f.total,shown:f.shown};
}
function aiPair(a,b){const g=el('div','agrid');g.appendChild(a);g.appendChild(b);splitGrid(g);return g}
const AI_TIER_RANK=v=>eqv(v,'고')?0:eqv(v,'중')?1:eqv(v,'저')?2:3;
const AI_TIER_TONE=v=>eqv(v,'고')?'bad':eqv(v,'중')?'warn':eqv(v,'저')?'good':'';
const AI_SEV_RANK=v=>eqv(v,'중대')?0:eqv(v,'상')?1:eqv(v,'중')?2:3;
const AI_ST_RANK=v=>eqv(v,'반영')?0:eqv(v,'부분')?1:2;
/* 에이전트 인벤토리: 도메인 × 위험등급 3D, 모드 × 위험등급 열지도, 도구별 보유 수, 도구 × 도메인 3D */
function aiInventoryCharts(root){
  const reg=aiFull('agent_registry');if(!reg)return;
  const dt=aiCross(reg,'domain','risk_tier',{rankCol:AI_TIER_RANK});
  root.appendChild(aiCard('도메인 × 위험등급 에이전트 수 (3D)',
    ai3d(dt.matrix,dt.rows,dt.cols,{fmt:fmtNum}),reg));
  const mt=aiCross(reg,'mode','risk_tier',{rankCol:AI_TIER_RANK});
  const left=aiCard('모드 × 위험등급 에이전트 수',heatGrid(mt.rows,mt.cols,mt.matrix,
    {tone:(v,r,c)=>AI_TIER_TONE(c)||'accent'}),reg);
  const tl=aiCross(reg,'domain','tools',{split:',',topCols:10});
  const items=tl.cols.map(t=>({label:t,value:tl.colTot.get(t)}));
  root.appendChild(aiPair(left,hbars(items,{title:'도구별 보유 에이전트 수',money:false,src:srcMeta(reg)})));
  const tx=aiCross(reg,'domain','tools',{split:',',topCols:8});
  root.appendChild(aiCard('도구 × 도메인 에이전트 수 (3D)',
    ai3d(tx.cols.map((t,x)=>tx.rows.map((d,y)=>tx.matrix[y][x])),tx.cols,tx.rows,{fmt:fmtNum}),reg));
}
/* 실행승인·게이트: 승인 대상 × 결정 3D, 승인 깔때기, 자원 × 접근 판정, 직무분리 충돌 */
function aiApprovalCharts(root){
  const ap=aiFull('gov_approval');
  if(ap){const i=frameIdx(ap);
    const sd=aiCross(ap,'subject_type','decision');
    root.appendChild(aiCard('승인 대상 × 결정 (3D)',ai3d(sd.matrix,sd.rows,sd.cols,{fmt:fmtNum}),ap));
    const n=pred=>ap.rows.filter(pred).length;
    const tiles=statTiles([
      {label:T('승인 기록'),value:ap.total,tone:'accent'},
      {label:T('직무분리 충족'),value:n(r=>r[i.segregation_ok]===true),tone:'good'},
      {label:T('결정 승인'),value:n(r=>eqv(r[i.decision],'승인')),tone:'good'},
      {label:T('결정 대기'),value:n(r=>eqv(r[i.decision],'대기')),tone:'warn'}],{money:false,share:true});
    root.appendChild(aiCard('승인 깔때기',tiles,ap))}
  const ac=aiFull('gov_access_decision'),sod=aiFull('gov_sod_conflict');
  const cards=[];
  if(ac){const rd=aiCross(ac,'resource_kind','decision');
    cards.push(aiCard('자원 종류 × 접근 판정',heatGrid(rd.rows,rd.cols,rd.matrix,
      {tone:(v,r,c)=>eqv(c,'허용')?'good':'bad'}),ac))}
  if(sod){const i=frameIdx(sod);const roles=[...new Set(sod.rows.flatMap(r=>[r[i.role_a],r[i.role_b]]))].sort();
    const sev=new Map();sod.rows.forEach(r=>{sev.set(r[i.role_a]+AI_SEP+r[i.role_b],r[i.severity]);sev.set(r[i.role_b]+AI_SEP+r[i.role_a],r[i.severity])});
    const m=roles.map(a=>roles.map(b=>{const v=sev.get(a+AI_SEP+b);return v==null?0:(eqv(v,'중대')?2:1)}));
    cards.push(aiCard('직무분리 충돌 (역할 × 역할, 중대는 붉게)',heatGrid(roles,roles,m,
      {fmt:v=>v===2?T('중대'):v===1?T('충돌'):'·',tone:v=>v===2?'bad':'warn'}),sod))}
  if(cards.length===2)root.appendChild(aiPair(cards[0],cards[1]));else cards.forEach(c=>root.appendChild(c));
}
/* 정보흐름·마스킹: 행위자 × 구간 적중 3D, 누적 적중선, 게이트 × 구간 */
function aiFlowCharts(root){
  const tr=aiFull('aig_agent_trace');if(!tr)return;
  const i=frameIdx(tr);
  const trm=aiWithAgentMeta(tr,'actor')||tr;
  const at=aiCross(trm,trm.columns.indexOf('agent_domain')>=0?'agent_domain':'actor','tool');
  root.appendChild(aiCard('도메인 × 도구 추적 건수 (3D)',ai3d(at.matrix,at.rows,at.cols,{fmt:fmtNum}),tr));
  const hits=tr.rows.reduce((a,r)=>a+(+r[i.redaction_hits]||0),0);
  let left;
  if(hits){
    const seq=tr.rows.slice().sort((a,b)=>(a[i.seq]||0)-(b[i.seq]||0));
    let acc=0;const cum=seq.map(r=>{acc+=(+r[i.redaction_hits]||0);return acc});
    const labels=seq.map(r=>String(r[i.seq]));
    left=aiCard('추적 순서에 따른 누적 마스킹 적중',
      lineChart([{name:T('누적 적중'),values:cum}],labels,{fmt:fmtNum,every:Math.max(1,Math.ceil(labels.length/12))}),tr);
  } else {
    /* 적중이 없으면 빈 선을 그리지 않는다. 0 만 있는 누적선은 축 눈금만 남아 그림이 아니라 잡음이다. */
    const ah=aiCross(tr,'actor','phase',{val:'redaction_hits'});
    left=aiCard('추적 순서에 따른 누적 마스킹 적중',el('div','note','마스킹 적중 0건. 이 실행은 언어모형을 호출하지 않아 외부로 나간 본문이 없고, 규칙은 등록만 되어 있다.'),tr)}
  const tp=aiCross(tr,'tool','phase');
  const heat=aiCard('도구 × 추적 구간 건수',heatGrid(tp.rows,tp.cols,tp.matrix,{}),tr);
  root.appendChild(aiPair(left,heat));
}
/* 사고·경보·중단: 심각도 × 상태 3D, 원천 원장 × 심각도, 기한 분포 */
function aiIncidentCharts(root){
  const ex=aiFull('gov_exception_action');if(!ex)return;
  const i=frameIdx(ex);
  const ss=aiCross(ex,'severity','status',{rankRow:AI_SEV_RANK});
  root.appendChild(aiCard('심각도 × 상태 예외 건수 (3D)',ai3d(ss.matrix,ss.rows,ss.cols,{fmt:fmtNum}),ex));
  const ls=aiCross(ex,'source_ledger','severity',{rankCol:AI_SEV_RANK});
  const heat=aiCard('원천 원장 × 심각도',heatGrid(ls.rows,ls.cols,ls.matrix,
    {tone:(v,r,c)=>eqv(c,'중대')?'bad':'warn'}),ex);
  const dd=ex.rows.map(r=>+r[i.due_days]||0);
  const bucket=[{label:T('3일 이내'),value:dd.filter(d=>d<=3).length,tone:'bad'},
                {label:T('4~7일'),value:dd.filter(d=>d>3&&d<=7).length,tone:'warn'},
                {label:T('8일 이상'),value:dd.filter(d=>d>7).length,tone:'good'}];
  root.appendChild(aiPair(heat,aiCard('기한 분포 (일)',statTiles(bucket,{money:false,share:true}),ex)));
}
/* 에이전트 운영: 행위자 × 게이트 3D, 도구 × 게이트, 도구별 활동 */
function aiAgentCharts(root){
  const act=aiFull('agent_activity');if(!act)return;
  const am=aiWithAgentMeta(act,'actor')||act,dk=am.columns.indexOf('agent_domain')>=0?'agent_domain':'actor';
  const ag=aiCross(am,dk,'tool');
  root.appendChild(aiCard('도메인 × 도구 활동 건수 (3D)',ai3d(ag.matrix,ag.rows,ag.cols,{fmt:fmtNum}),act));
  const dg=aiCross(am,dk,'gate');
  const heat=aiCard('도메인 × 게이트 건수',heatGrid(dg.rows,dg.cols,dg.matrix,
    {tone:(v,r,c)=>eqv(c,'대기')?'warn':eqv(c,'차단')?'bad':'good'}),act);
  const tg=aiCross(act,'tool','gate');
  const items=tg.rows.map(t=>({label:t,value:tg.rowTot.get(t)}));
  root.appendChild(aiPair(heat,hbars(items,{title:'도구별 활동 건수',money:false,src:srcMeta(act)})));
}
/* AI 거버넌스: 도구 × 구간 추적량 3D, 수동조정 증감, 규칙 근거 상태 × 조치 */
function aiGovCharts(root){
  const tr=aiFull('aig_agent_trace');
  if(tr){const trm=aiWithAgentMeta(tr,'actor')||tr,tk=trm.columns.indexOf('agent_tier')>=0?'agent_tier':'actor';
    const tp=aiCross(trm,tk,'tool',{rankRow:AI_TIER_RANK});
    root.appendChild(aiCard('위험등급 × 도구 추적 건수 (3D)',ai3d(tp.matrix,tp.rows,tp.cols,{fmt:fmtNum}),tr))}
  const adj=aiFull('aig_adjustment'),rules=aiFull('aig_redaction_rule');
  const cards=[];
  if(adj){const i=frameIdx(adj);
    const items=adj.rows.map(r=>({label:String(r[i.figure_id]),value:+r[i.delta]||0,tone:(+r[i.delta]||0)<0?'bad':'good'}));
    cards.push(hbars(items,{title:'수동조정 증감 (조정 후 - 기준)',money:true,src:srcMeta(adj)}))}
  if(rules){const ea=aiCross(rules,'evidence_status','action');
    cards.push(aiCard('마스킹 규칙 근거 상태 × 조치',heatGrid(ea.rows,ea.cols,ea.matrix,
      {tone:(v,r,c)=>eqv(c,'차단')?'bad':'warn'}),rules))}
  if(cards.length===2)root.appendChild(aiPair(cards[0],cards[1]));else cards.forEach(c=>root.appendChild(c));
}
/* AI 리스크 개요: 도메인 × 위험등급 3D 와 요건 우선순위 × 반영 상태 열지도 */
function aiOverviewCharts(root){
  const reg=aiFull('agent_registry');
  const cards=[];
  if(reg){const dt=aiCross(reg,'domain','risk_tier',{rankCol:AI_TIER_RANK});
    cards.push(aiCard('도메인 × 위험등급 에이전트 수 (3D)',ai3d(dt.matrix,dt.rows,dt.cols,{fmt:fmtNum}),reg))}
  const R=D.req_trace_air&&D.req_trace_air.rows;
  if(R&&R.length){const pr=[...new Set(R.map(r=>r.priority))].sort(),st=[...new Set(R.map(r=>r.status))].sort((a,b)=>AI_ST_RANK(a)-AI_ST_RANK(b));
    const m=pr.map(p=>st.map(x=>R.filter(r=>r.priority===p&&r.status===x).length));
    const c=cardOf('요건 우선순위 × 반영 상태',heatGrid(pr,st,m,
      {tone:(v,r,c)=>eqv(c,'반영')?'good':eqv(c,'부분')?'warn':'bad'}));
    c.appendChild(rawEl('div','meta',T('요건')+' '+TC(R.length,'건')));cards.push(c)}
  cards.forEach(c=>root.appendChild(c));
}

/* ---- AI 관제 데스크. 활동·추적·승인·요건 원장을 한 화면에서 살아 움직이는 패널로 본다.
   숫자는 전부 원장 집계이고, 움직임(로그 흐름·선 그리기·회전·역학 시뮬레이션)은 표현이다.
   난수는 실행 식별자에서 씨앗을 뽑은 결정론 생성기만 쓴다. 화면이 보이지 않으면 멈춘다. ---- */
function dkRand(seed){let a=seed>>>0;return()=>{a=(a+0x6D2B79F5)>>>0;let t=a;t=Math.imul(t^(t>>>15),t|1);t^=t+Math.imul(t^(t>>>7),t|61);return((t^(t>>>14))>>>0)/4294967296}}
function dkSeed(str){let h=2166136261;for(const ch of String(str)){h^=ch.charCodeAt(0);h=Math.imul(h,16777619)}return h>>>0}
function dkCode(name){const w=String(name).replace(/[^A-Za-z0-9가-힣]+/g,' ').trim().split(' ');
  const c=(w.length>=2?w[0].slice(0,2)+w[1].slice(0,2):w[0].slice(0,4));return c.toUpperCase()}
const DK_DOM_COL=['--accent','--agent','--lineage','--human','--good','--warn','--bad'];
function dkCss(v){return getComputedStyle(document.documentElement).getPropertyValue(v).trim()||'#888'}
function dkCanvas(host,ratio,minH,maxH){
  const cv=rawEl('canvas','dk-canvas');host.appendChild(cv);
  const st={w:0,h:0,dpr:Math.min(2,window.devicePixelRatio||1)};
  const size=w=>{w=Math.max(280,Math.round(w));const h=Math.max(minH,Math.min(maxH,Math.round(w*ratio)));
    if(w===st.w&&h===st.h)return;st.w=w;st.h=h;cv.width=Math.round(w*st.dpr);cv.height=Math.round(h*st.dpr);
    cv.style.height=h+'px'};
  size(host.clientWidth||640);
  if(typeof ResizeObserver==='function')new ResizeObserver(es=>{const w=es[0]&&es[0].contentRect.width;if(w>0)size(w)}).observe(host);
  return {cv,st,ctx:()=>{const c=cv.getContext('2d');c.setTransform(st.dpr,0,0,st.dpr,0,0);return c}};
}
/* 원장을 데스크가 쓰는 모양으로 편다. 도메인·등급은 레지스트리에서, 순서는 활동·추적 seq 에서 온다. */
function dkModel(){
  const reg=aiFull('agent_registry'),act=aiFull('agent_activity'),tr=aiFull('aig_agent_trace'),
        ap=aiFull('gov_approval'),ks=D.data['agent_killswitch'],ex=aiFull('gov_exception_action');
  if(!reg)return null;
  const ri=frameIdx(reg);
  const agents=reg.rows.map(r=>({id:String(r[ri.agent_id]),name:String(r[ri.agent_name]),mode:r[ri.mode],tier:r[ri.risk_tier],
    tools:String(r[ri.tools]||'').split(',').map(x=>x.trim()).filter(Boolean),write:r[ri.write_allowed]===true,domain:String(r[ri.domain]||'-')}));
  const byName=new Map();agents.forEach(a=>{byName.set(a.name,a);byName.set(a.id,a)});
  const domains=[...new Set(agents.map(a=>a.domain))].sort();
  const dcol=d=>'var('+DK_DOM_COL[Math.max(0,domains.indexOf(d))%DK_DOM_COL.length]+')';
  const tierTone=t=>AI_TIER_TONE(t)||'good';
  let events=[];
  if(tr){const i=frameIdx(tr);events=tr.rows.map(r=>({seq:+r[i.seq]||0,actor:String(r[i.actor]),phase:String(r[i.phase]),tool:String(r[i.tool]||'-'),
      gate:r[i.gate],hits:+r[i.redaction_hits]||0,asof:String(r[i.asof]||'')})).sort((a,b)=>a.seq-b.seq)}
  else if(act){const i=frameIdx(act);events=act.rows.map(r=>({seq:+r[i.seq]||0,actor:String(r[i.actor]),phase:'activity',tool:String(r[i.tool]||'-'),
      gate:r[i.gate],hits:0,asof:''})).sort((a,b)=>a.seq-b.seq)}
  events.forEach(e=>{const a=byName.get(e.actor);e.domain=a?a.domain:'-';e.code=dkCode(e.actor)});
  /* 인계: 활동 순서에서 연속한 두 행위자. 같은 행위자가 이어지면 인계가 아니다. */
  let hand=[];
  if(act){const i=frameIdx(act);const seq=act.rows.slice().sort((a,b)=>(+a[i.seq]||0)-(+b[i.seq]||0));
    for(let k=1;k<seq.length;k++){const a=String(seq[k-1][i.actor]),b=String(seq[k][i.actor]);if(a===b)continue;
      const A=byName.get(a),B=byName.get(b);hand.push({from:a,to:b,fd:A?A.domain:'-',td:B?B.domain:'-',gate:seq[k][i.gate]})}}
  const approvals={total:0,ok:0,wait:0,no:0,byType:new Map()};
  if(ap){const i=frameIdx(ap);ap.rows.forEach(r=>{approvals.total++;const d=r[i.decision];
    if(eqv(d,'승인'))approvals.ok++;else if(eqv(d,'대기'))approvals.wait++;else approvals.no++;
    const t=String(r[i.subject_type]);approvals.byType.set(t,(approvals.byType.get(t)||0)+1)})}
  const R=(D.req_trace_air&&D.req_trace_air.rows)||[];
  const cov=[];let acc=0;R.slice().sort((a,b)=>String(a.id).localeCompare(String(b.id))).forEach(r=>{acc+=eqv(r.status,'반영')?1:eqv(r.status,'부분')?0.5:0;cov.push({id:r.id,v:acc})});
  return {reg,act,tr,ap,ks,ex,agents,byName,domains,dcol,tierTone,events,hand,approvals,cov,seed:dkSeed(D.meta.run_id||'rynta')};
}
/* 관계 그래프 시뮬레이션. 에이전트·도구·도메인을 힘 기반으로 배치한다. 화면이 보이는 동안 계속 돌고,
   노드를 끌면 간선의 장력이 이웃을 함께 끌어온다. 씨앗은 실행 식별자라 같은 실행이면 같은 첫 그림이다. */
function dkGraph(card,M){
  const wrap=rawEl('div','dk-two');const gs=rawEl('div','dk-stats');const gh=el('div');wrap.appendChild(gs);wrap.appendChild(gh);card.appendChild(wrap);
  const graph=dkCanvas(gh,0.42,300,380);
  const kv=(k,v)=>{gs.appendChild(rawEl('span',null,T(k)));gs.appendChild(rawEl('b',null,String(v)))};
  const rnd=dkRand(M.seed);
  const tools=[...new Set(M.agents.flatMap(a=>a.tools))].sort();
  const nodes=[],edges=[],idx=new Map();
  const addN=(id,kind,col,r,label)=>{idx.set(id,nodes.length);nodes.push({id,kind,col,r,label,x:(rnd()-0.5)*400,y:(rnd()-0.5)*200,vx:0,vy:0,deg:0})};
  M.domains.forEach(d=>addN('D:'+d,'domain',M.dcol(d),9,d.replace(/^[A-Z] · /,'')));
  tools.forEach(t=>addN('T:'+t,'tool','var(--muted)',6,t));
  M.agents.forEach(a=>{addN('A:'+a.id,'agent',M.dcol(a.domain),3+(eqv(a.tier,'고')?2:0),a.name);
    edges.push([idx.get('A:'+a.id),idx.get('D:'+a.domain),0.9]);
    a.tools.forEach(t=>{if(idx.has('T:'+t))edges.push([idx.get('A:'+a.id),idx.get('T:'+t),0.35])})});
  edges.forEach(([i,j])=>{nodes[i].deg++;nodes[j].deg++});
  kv('노드',nodes.length);kv('간선',edges.length);const conv=rawEl('b',null,'0%');gs.appendChild(rawEl('span',null,T('수렴')));gs.appendChild(conv);
  kv('에이전트',M.agents.length);kv('도구',tools.length);kv('제안 전용 비율',(M.agents.filter(a=>eqv(a.mode,'제안전용')).length/Math.max(1,M.agents.length)*100).toFixed(0)+'%');
  gs.appendChild(rawEl('span',null,T('선택')));gs.appendChild(rawEl('b'));const hov=rawEl('b','dk-wide','-');gs.appendChild(hov);
  const lg=rawEl('div','dk-legend');M.domains.forEach(d=>{const sp=rawEl('span');const i=rawEl('i');i.style.background=M.dcol(d);sp.appendChild(i);sp.appendChild(document.createTextNode(d));lg.appendChild(sp)});
  const sp2=rawEl('span');const i2=rawEl('i');i2.style.background='var(--muted)';sp2.appendChild(i2);sp2.appendChild(document.createTextNode(T('도구')));lg.appendChild(sp2);
  lg.appendChild(rawEl('span','dk-hint',T('노드를 끌면 이웃이 장력으로 따라온다')));card.appendChild(lg);
  let energy=1,hover=-1,drag=-1,view=null;
  const X=x=>view.ox+x*view.sc,Y=y=>view.oy+y*view.sc,IX=px=>(px-view.ox)/view.sc,IY=py=>(py-view.oy)/view.sc;
  function step(){const k=0.02,rep=1400,damp=0.86;let ke=0;
    for(let i=0;i<nodes.length;i++){const a=nodes[i];let fx=-a.x*0.004,fy=-a.y*0.004;
      for(let j=0;j<nodes.length;j++){if(i===j)continue;const b=nodes[j];let dx=a.x-b.x,dy=a.y-b.y;const d2=dx*dx+dy*dy+40;const f=rep/d2;fx+=dx*f/Math.sqrt(d2);fy+=dy*f/Math.sqrt(d2)}
      a.fx=fx;a.fy=fy}
    edges.forEach(([i,j,w])=>{const a=nodes[i],b=nodes[j];const dx=b.x-a.x,dy=b.y-a.y;const d=Math.sqrt(dx*dx+dy*dy)+0.01;const f=(d-60)*k*w;
      a.fx+=dx/d*f;a.fy+=dy/d*f;b.fx-=dx/d*f;b.fy-=dy/d*f});
    nodes.forEach((n,i)=>{if(i===drag){n.vx=0;n.vy=0;return}n.vx=(n.vx+n.fx)*damp;n.vy=(n.vy+n.fy)*damp;n.x+=n.vx;n.y+=n.vy;ke+=n.vx*n.vx+n.vy*n.vy});
    energy=ke/nodes.length}
  /* 화면 맞춤: 끌고 있는 동안은 고정하고, 놓으면 새 경계상자로 부드럽게 돌아간다 */
  function fit(){const W=graph.st.w,H=graph.st.h;
    const xs=nodes.map(n=>n.x),ys=nodes.map(n=>n.y);const x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
    const sc=Math.min(3,(W-48)/Math.max(1,x1-x0),(H-40)/Math.max(1,y1-y0));
    const t={sc,ox:W/2-(x0+x1)/2*sc,oy:H/2-(y0+y1)/2*sc};
    if(!view){view=t;return}
    if(drag>=0)return;
    const f=energy>0.5?0.25:0.06;view.sc+=(t.sc-view.sc)*f;view.ox+=(t.ox-view.ox)*f;view.oy+=(t.oy-view.oy)*f}
  function draw(){const c=graph.ctx(),W=graph.st.w,H=graph.st.h;c.clearRect(0,0,W,H);
    const col=n=>n.col.startsWith('var(')?dkCss(n.col.slice(4,-1)):n.col;const on=drag>=0?drag:hover;
    c.lineWidth=0.7;c.strokeStyle=dkCss('--line');
    edges.forEach(([i,j])=>{if(on>=0&&(i===on||j===on))return;
      c.beginPath();c.moveTo(X(nodes[i].x),Y(nodes[i].y));c.lineTo(X(nodes[j].x),Y(nodes[j].y));c.stroke()});
    if(on>=0){c.lineWidth=1.6;c.strokeStyle=dkCss('--accent');
      edges.forEach(([i,j])=>{if(i!==on&&j!==on)return;c.beginPath();c.moveTo(X(nodes[i].x),Y(nodes[i].y));c.lineTo(X(nodes[j].x),Y(nodes[j].y));c.stroke()})}
    nodes.forEach((n,k)=>{c.beginPath();c.arc(X(n.x),Y(n.y),k===on?n.r+3:n.r,0,Math.PI*2);c.fillStyle=col(n);c.fill();
      if(k===on){c.lineWidth=2;c.strokeStyle=dkCss('--text');c.stroke()}
      if(n.kind!=='agent'||k===on){c.fillStyle=dkCss('--text');c.font=(k===on?'bold ':'')+'9px ui-monospace,monospace';c.fillText(n.label.slice(0,22),X(n.x)+n.r+4,Y(n.y)+3)}});
    conv.textContent=Math.max(0,Math.min(100,Math.round(100-energy*40)))+'%'}
  const pos=e=>{const r=graph.cv.getBoundingClientRect();return [e.clientX-r.left,e.clientY-r.top]};
  const pick=(mx,my)=>{let best=-1,bd=14;nodes.forEach((n,k)=>{const d=Math.hypot(X(n.x)-mx,Y(n.y)-my);if(d<bd){bd=d;best=k}});return best};
  const setHover=k=>{if(k===hover)return;hover=k;const n=k>=0?nodes[k]:null;hov.textContent=n?n.label.slice(0,26)+' · '+n.deg:'-';graph.cv.style.cursor=k>=0?'grab':''};
  graph.cv.style.touchAction='none';graph.cv.dkNode=k=>view?[X(nodes[k].x),Y(nodes[k].y),nodes[k].label]:null;
  graph.cv.addEventListener('pointerdown',e=>{if(!view)return;const [mx,my]=pos(e);const k=pick(mx,my);if(k<0)return;
    drag=k;setHover(k);graph.cv.style.cursor='grabbing';graph.cv.setPointerCapture(e.pointerId);e.preventDefault()});
  graph.cv.addEventListener('pointermove',e=>{if(!view)return;const [mx,my]=pos(e);
    if(drag>=0){const n=nodes[drag];n.x=IX(mx);n.y=IY(my);n.vx=0;n.vy=0;return}
    setHover(pick(mx,my))});
  const drop=()=>{if(drag<0)return;drag=-1;graph.cv.style.cursor=hover>=0?'grab':''};
  graph.cv.addEventListener('pointerup',drop);graph.cv.addEventListener('pointercancel',drop);
  graph.cv.addEventListener('pointerleave',()=>{if(drag<0)setHover(-1)});
  const alive=()=>{const sec=card.closest('section');return sec&&sec.classList.contains('on')&&!document.hidden};
  (function loop(){if(alive()){step();fit();draw()}requestAnimationFrame(loop)})();
  return {nodes,edges,drag:k=>{drag=k}};
}
/* 흐르는 활동 로그. 추적 원장을 순서대로 한 줄씩 더하고 끝나면 처음으로 돈다. 데스크와 콕핏이 같이 쓴다. */
function dkLiveLog(host,M,{rows=14,short=false,onEvent}={}){
  const log=rawEl('div','dk-log'+(short?' short':''));host.appendChild(log);
  const st={li:0};let last=null;
  const alive=()=>{const sec=host.closest('section');return sec&&sec.classList.contains('on')&&!document.hidden};
  const push=()=>{if(!alive()||!M.events.length)return;const e=M.events[st.li%M.events.length];st.li++;
    const r=rawEl('div','row new'+(eqv(e.gate,'차단')?' gate-bad':eqv(e.gate,'승인')?' gate-ok':''));
    r.appendChild(rawEl('span','t',String(e.seq).padStart(3,'0')));r.appendChild(rawEl('span','a',e.code));
    r.appendChild(rawEl('span',null,e.phase+' / '+e.tool+(e.hits?' / '+T('마스킹')+' '+e.hits:'')+' / '+(e.domain||'-')));
    if(last)last.classList.remove('new');last=r;log.appendChild(r);
    while(log.children.length>rows)log.removeChild(log.firstChild);
    if(onEvent)onEvent(e)};
  for(let k=0;k<Math.min(8,rows);k++)push();
  setInterval(push,900);
  return st;
}
/* AI 사고 스트레스: 시나리오 x 심도 최대 CET1비율 하락 3D, 심각 심도의 분기별 하락 열지도,
   결합 시나리오 CET1비율 경로(거시 단독·요구치 함께). 수치는 전부 st_ai_* 원장에서 온다. */
function aiStressCharts(root){
  const im=aiFull('st_ai_impact');
  if(im){const i=frameIdx(im);
    const rows=im.rows.filter(r=>r[i.severity_key]!=='combined');
    const sc=[...new Set(rows.map(r=>r[i.scenario_id]))];
    const sv=[...new Set(rows.map(r=>r[i.severity_label]))];
    const m=sc.map(s=>sv.map(v=>{const r=rows.find(x=>x[i.scenario_id]===s&&x[i.severity_label]===v);
      return r?-r[i.delta_cet1_bp]:0}));
    root.appendChild(aiCard('시나리오 × 심도 최대 CET1비율 하락 (bp, 3D)',
      ai3d(m,sc,sv,{fmt:v=>v.toFixed(1)}),im))}
  const p=aiFull('st_ai_path');if(!p)return;
  const i=frameIdx(p);
  const qs=[...new Set(p.rows.map(r=>r[i.quarter]))];
  const at=(rows,s,q)=>rows.find(x=>x[i.scenario_id]===s&&x[i.quarter]===q);
  const sev=p.rows.filter(r=>r[i.severity_key]==='severely_adverse');
  const sc=[...new Set(sev.map(r=>r[i.scenario_id]))];
  const hm=sc.map(s=>qs.map(q=>{const r=at(sev,s,q);return r?r[i.delta_cet1_bp]:0}));
  const left=aiCard('심각 심도 분기별 CET1비율 변화 (bp)',
    heatGrid(sc,qs,hm,{fmt:v=>v.toFixed(1),tone:v=>v<0?'bad':'good'}),p);
  const comb=p.rows.filter(r=>r[i.severity_key]==='combined');
  const ids=[...new Set(comb.map(r=>r[i.scenario_id]))];
  if(!ids.length){root.appendChild(left);return}
  const ser=ids.map(s=>({name:s,values:qs.map(q=>{const r=at(comb,s,q);return r?r[i.cet1_ratio]:null})}));
  ser.push({name:T('거시 단독'),values:qs.map(q=>{const r=at(comb,ids[0],q);return r?r[i.cet1_ratio_macro]:null})});
  const r0=at(comb,ids[0],qs[0]);
  const req=r0&&r0[i.rwa_total]?(r0[i.cet1]-r0[i.cet1_surplus])/r0[i.rwa_total]:null;
  root.appendChild(aiPair(left,aiCard('결합 시나리오 CET1비율 경로',multiLine(ser,qs,req),p)));
}
/* ---- Agent 위험도 등급과 등급별 위험 관리 (RL-17, 요건정의서 v0.94 4.9·4.11~4.13). 등급·단계·상태·
   지표 이름·연결 방향은 원장 값이고 화면은 세기만 한다. 등급을 다시 산정하거나 임계치를 다시
   판정하지 않는다. 등급 값은 낱말 하나('중')라 다른 글자와 한 문자열로 잇지 않고 따로 적는다. ---- */
const AGT_TIERS=['저','중','고','미확정','불허'];
const AGT_TIER_RANK=v=>{const k=AGT_TIERS.findIndex(t=>eqv(v,t));return k<0?9:k};
const AGT_STAGE_RANK=v=>eqv(v,'예정')?0:eqv(v,'확정')?1:eqv(v,'운영')?2:3;
const AGT_ST_TONE=v=>(eqv(v,'범위 내')||eqv(v,'한도 내')||eqv(v,'발동 없음')||eqv(v,'대상 없음'))?'good'
  :(eqv(v,'조기경보 초과')||eqv(v,'대상 있음')||eqv(v,'기관 승인 전'))?'warn'
  :(eqv(v,'경영진 상향 기준 초과')||eqv(v,'이사회 한도 초과')||eqv(v,'조정 대상')||eqv(v,'한도 초과')||eqv(v,'발동'))?'bad':'';
function agtVal(v,unit){
  if(v==null)return '-';
  if(eqv(unit,'비율'))return (v*100).toFixed(Math.abs(v)<0.05?3:1)+'%';
  if(unit==='KRW')return fmtMoney(v);
  return fmtNum(Math.round(v*100)/100)}
/* 집계 대상 산정 단위: 단독 Agent 와 Agent 시스템. 시스템의 구성원과 접수 반려 건은 세지 않는다. */
function agtCounted(){const u=aiFull('aig_agent_unit');if(!u)return null;const i=frameIdx(u);
  return new Set(u.rows.filter(r=>r[i.counted]===true).map(r=>String(r[i.unit_id])))}
function agtPair(root,cards){
  if(cards.length===2)root.appendChild(aiPair(cards[0],cards[1]));else cards.forEach(c=>root.appendChild(c))}
/* Agent 위험도 등급: 운영 등급 타일, 영향 × 노출 격자, 단계 × 등급, 등급 이행, 등급 봉투 점검 */
function agentTierCharts(root){
  const ta=aiFull('aig_tier_assessment'),cs=agtCounted();
  if(!ta||!cs)return;
  const i=frameIdx(ta);
  const mine=ta.rows.filter(r=>cs.has(String(r[i.unit_id])));
  const op=mine.filter(r=>eqv(r[i.stage],'운영'));
  const n=t=>op.filter(r=>eqv(r[i.residual_tier],t)).length;
  root.appendChild(aiCard('운영 등급별 Agent 수',statTiles(['고','중','저','미확정']
    .map(t=>({label:t,value:n(t),tone:AI_TIER_TONE(t)})),{money:false,share:true}),ta));
  const lv=[3,2,1],ev=[1,2,3];
  const m=lv.map(a=>ev.map(b=>op.filter(r=>r[i.impact_level]===a&&r[i.exposure_level]===b).length));
  const cell=(a,b)=>{const r=ta.rows.find(x=>x[i.impact_level]===a&&x[i.exposure_level]===b);return r?r[i.matrix_tier]:null};
  const left=aiCard('영향 × 노출 Agent 수 (운영)',heatGrid(lv.map(a=>T('영향')+' '+a),ev.map(b=>T('노출')+' '+b),m,
    {tone:(v,r,c)=>AI_TIER_TONE(cell(+String(r).slice(-1),+String(c).slice(-1)))||'accent'}),ta);
  const st=aiCross({columns:ta.columns,rows:mine},'stage','residual_tier',{rankRow:AGT_STAGE_RANK,rankCol:AGT_TIER_RANK});
  agtPair(root,[left,aiCard('단계 × 등급 Agent 수',heatGrid(st.rows,st.cols,st.matrix,
    {tone:(v,r,c)=>AI_TIER_TONE(c)||'accent'}),ta)]);
  const mg=aiFull('aig_tier_migration'),en=aiFull('aig_tier_envelope'),cards=[];
  if(mg){const x=aiCross(mg,'from_tier','to_tier',{val:'n_units',rankRow:AGT_TIER_RANK,rankCol:AGT_TIER_RANK});
    cards.push(aiCard('등급 이행 (기간 초 → 기간 말)',heatGrid(x.rows,x.cols,x.matrix,
      {tone:(v,r,c)=>AGT_TIER_RANK(c)>AGT_TIER_RANK(r)?'bad':AGT_TIER_RANK(c)<AGT_TIER_RANK(r)?'good':'accent'}),mg))}
  if(en){const k=frameIdx(en);const c=col=>en.rows.filter(r=>r[k[col]]===true).length;
    const gap=en.rows.filter(r=>!eqv(r[k.declared_gap],'일치')).length;
    cards.push(aiCard('등급 봉투 점검',statTiles([
      {label:T('점검 항목'),value:en.total,tone:'accent'},
      {label:T('봉투 이탈'),value:c('envelope_breach'),tone:c('envelope_breach')?'bad':'good'},
      {label:T('선언 대 실측 차이'),value:gap,tone:gap?'warn':'good'},
      {label:T('관측 결손'),value:c('observation_missing'),tone:c('observation_missing')?'warn':'good'}],{money:false}),en))}
  agtPair(root,cards);
}
/* Agent 위험 관리: 감내수준 지표 타일, 한도 계층, 위험가중 사용량, 사고 전이 열지도, 내부 관리 가산 */
function agentRiskCharts(root){
  const ap=aiFull('aig_risk_appetite');
  if(ap){const i=frameIdx(ap);const g=rawEl('div','stats kstats');
    ap.rows.forEach(r=>{const t=rawEl('div','stat'),tone=AGT_ST_TONE(r[i.status]),u=r[i.value_unit];
      const lab=rawEl('div','sl',r[i.indicator_id]+' · '+r[i.indicator_name]);lab.title=String(r[i.definition]);
      t.appendChild(lab);
      t.appendChild(rawEl('div','sv '+tone,agtVal(r[i.value],u)));
      t.appendChild(rawEl('span','pill '+tone,String(r[i.status])));
      if(r[i.threshold_early]!=null)t.appendChild(rawEl('div','ss',
        [r[i.threshold_early],r[i.threshold_mgmt],r[i.threshold_board]].map(x=>agtVal(x,u)).join(' / ')));
      g.appendChild(t)});
    const c=cardOf('위험 감내수준 지표 (K1~K9)',g,'임계치: 조기경보 / 경영진 상향 / 이사회 한도');
    c.appendChild(srcMeta(ap));root.appendChild(c)}
  const ly=aiFull('aig_limit_layer'),wu=aiFull('aig_weighted_usage'),cards=[];
  if(ly){const i=frameIdx(ly);const w=rawEl('div');
    ly.rows.filter(r=>r[i.limit_amount]!=null).forEach(r=>{const tone=AGT_ST_TONE(r[i.status]);
      const line=rawEl('div');line.style.margin='8px 0';
      const head=rawEl('div','meta');head.style.display='flex';head.style.gap='6px';
      head.appendChild(rawEl('span',null,T('한도 계층')+' '+r[i.layer]));
      head.appendChild(rawEl('b',null,String(r[i.scope])));
      const v=rawEl('span','mono '+tone,fmtMoney(r[i.granted_amount])+' / '+fmtMoney(r[i.limit_amount]));
      v.style.marginLeft='auto';head.appendChild(v);
      head.appendChild(rawEl('span','pill '+tone,String(r[i.status])));
      line.appendChild(head);
      const b=rawEl('div','bar'),f=rawEl('i');f.style.width=Math.min(100,(r[i.utilisation]||0)*100).toFixed(1)+'%';
      if(tone==='bad')f.style.background='var(--bad)';
      b.appendChild(f);line.appendChild(b);w.appendChild(line)});
    cards.push(aiCard('한도 계층 (부여 합계 / 한도)',w,ly))}
  if(wu){const i=frameIdx(wu);const keys=[];
    wu.rows.forEach(r=>{const k=r[i.tier_basis]+AI_SEP+r[i.amount_basis];if(keys.indexOf(k)<0)keys.push(k)});
    const rows=keys.map(k=>{const [tb,ab]=k.split(AI_SEP);
      return {label:tb+' · '+ab,items:wu.rows.filter(r=>r[i.tier_basis]===tb&&r[i.amount_basis]===ab&&!eqv(r[i.tier],'합계'))
        .map(r=>({label:String(r[i.tier]),value:r[i.weighted_amount],tone:AI_TIER_TONE(r[i.tier])}))}});
    cards.push(aiCard('위험가중 사용량 (등급별 구성)',shareStrips(rows,{fmt:fmtMoney}),wu))}
  agtPair(root,cards);
  const cg=aiFull('aig_contagion'),ad=aiFull('aig_internal_addon'),low=[];
  if(cg){const i=frameIdx(cg);const names=[],tiers=[];
    cg.rows.forEach(r=>{if(names.indexOf(r[i.incident_name])<0)names.push(r[i.incident_name]);
      if(tiers.indexOf(r[i.tier])<0)tiers.push(r[i.tier])});
    tiers.sort((a,b)=>AGT_TIER_RANK(a)-AGT_TIER_RANK(b));
    const m=names.map(nm=>tiers.map(t=>{const r=cg.rows.find(x=>x[i.incident_name]===nm&&x[i.tier]===t);
      return r&&r[i.delta_cet1_bp]!=null?-r[i.delta_cet1_bp]:0}));
    low.push(aiCard('사고 유형 × 등급 CET1비율 하락 (bp, 조건부 크기)',
      heatGrid(names,tiers,m,{fmt:v=>v.toFixed(1),tone:()=>'bad'}),cg))}
  if(ad){const i=frameIdx(ad);const tot=ad.rows.find(r=>eqv(r[i.addon_kind],'합계'));
    if(tot)low.push(aiCard('내부 관리 가산 (규제 자본비율과 분리)',statTiles([
      {label:T('규제 위험가중자산'),value:tot[i.rwa_regulatory],tone:'accent'},
      {label:T('내부 관리 위험가중자산'),value:tot[i.rwa_internal],tone:'accent'},
      {label:T('내부 위험가중 가산'),value:tot[i.addon_rwa],tone:'warn'},
      {label:T('내부자본 가산'),value:tot[i.addon_capital],tone:'warn'}]),ad))}
  agtPair(root,low);
}
/* 실행 통제 연계: RYNTA Bifrost 의 통제 기록이 RYNTA Heimdall 지표로 오는 연결과, 지표 초과가
   차단장치 조건으로 돌아가는 연결. 값과 상태는 연결 원장이 출처 원장에서 옮겨 적은 것이다. */
function agentLinkCharts(root){
  const lk=aiFull('aig_control_link');
  if(lk){const i=frameIdx(lk);const dirs=[];
    lk.rows.forEach(r=>{if(dirs.indexOf(r[i.direction])<0)dirs.push(r[i.direction])});
    agtPair(root,dirs.map((d,k)=>{const w=rawEl('div');
      lk.rows.filter(r=>r[i.direction]===d).forEach(r=>{const tone=AGT_ST_TONE(r[i.state]),u=r[i.value_unit];
        const side=(name,ref)=>{const x=rawEl('div');x.appendChild(rawEl('b',null,String(name)));
          x.appendChild(rawEl('small',null,String(ref)));return x};
        const a=side(r[i.bifrost_control],r[i.bifrost_requirement]),b=side(r[i.heimdall_item],r[i.heimdall_requirement]);
        const row=rawEl('div','lkrow');row.title=String(r[i.signal]);
        row.appendChild(k?b:a);row.appendChild(rawEl('span','lkarrow','→'));row.appendChild(k?a:b);
        const v=rawEl('div','lkv');v.appendChild(rawEl('span','mono',agtVal(r[i.current_value],u)));
        if(!eqv(u,'비율')&&u!=='KRW')v.appendChild(rawEl('small',null,String(u)));
        v.appendChild(rawEl('span','pill '+tone,String(r[i.state])));
        row.appendChild(v);w.appendChild(row)});
      const c=rawEl('div','card');c.appendChild(rawEl('h3',null,String(d)));c.appendChild(w);c.appendChild(srcMeta(lk));return c}))}
  const lm=aiFull('aig_agent_limit');
  if(lm){const i=frameIdx(lm);const rows=lm.rows.filter(r=>r[i.breaker_start_stage]!=null);
    const cards=[];
    if(rows.length)cards.push(aiCard('차단장치 시작 단계 (Agent별)',heatGrid(rows.map(r=>String(r[i.unit_id])),['T2','T10',T('적용')],
      rows.map(r=>[r[i.t2_start_stage]||0,r[i.t10_start_stage]||0,r[i.breaker_start_stage]||0]),
      {tone:v=>v>=4?'bad':v>=3?'warn':'good'}),lm));
    const t2=lm.rows.filter(r=>r[i.t2_triggered]===true).length,hold=lm.rows.filter(r=>r[i.new_limit_hold]===true).length;
    const t10=rows.length?Math.max(...rows.map(r=>r[i.t10_start_stage]||0)):0;
    cards.push(aiCard('차단장치 조건',statTiles([
      {label:T('T2 발동 Agent'),value:t2,tone:t2?'bad':'good'},
      {label:T('T10 최고 시작 단계'),value:t10,tone:t10>=4?'bad':t10?'warn':'good'},
      {label:T('신규 한도 보류'),value:hold,tone:hold?'warn':'good'}],{money:false}),lm));
    agtPair(root,cards)}
}
function aiDesk(root){
  const M=dkModel();
  if(!M){root.appendChild(el('div','note','원장 agent_registry 가 payload 에 없다'));return}
  const grid=el('div','desk');root.appendChild(grid);
  const card=(cls,lab,right)=>{const c=el('div','card '+cls);const h=rawEl('div','dk-lab');
    h.appendChild(rawEl('span',null,T(lab)));if(right!==undefined)h.appendChild(typeof right==='string'?rawEl('b',null,right):right);
    c.appendChild(h);grid.appendChild(c);return c};
  const timers=[];const alive=()=>root.closest('section')&&root.closest('section').classList.contains('on')&&!document.hidden;
  /* 1. 상단 계기판 */
  const c1=card('c3','등록 에이전트',T('전량'));c1.appendChild(rawEl('div','dk-val',String(M.agents.length)));
  c1.appendChild(rawEl('div','dk-sub',T('운영 반영 권한')+' '+TC(M.agents.filter(a=>a.write).length,'건')+' · '+T('위험등급 고')+' '+TC(M.agents.filter(a=>eqv(a.tier,'고')).length,'건')));
  const c2=card('c3','활동·추적 이벤트',M.tr?'aig_agent_trace':'agent_activity');c2.appendChild(rawEl('div','dk-val',String(M.events.length)));
  c2.appendChild(rawEl('div','dk-sub',T('인계')+' '+TC(M.hand.length,'건')+' · '+T('마스킹 적중')+' '+TC(M.events.reduce((a,e)=>a+e.hits,0),'건')));
  const live=rawEl('span','dk-live','LIVE');
  const c3=card('c3','세션 시계',live);const clk=rawEl('div','dk-val','00:00:00');c3.appendChild(clk);
  c3.appendChild(rawEl('div','dk-sub',T('기준일')+' '+D.meta.asof+' · '+T('실행')+' '+(D.meta.run_id||'-')));
  const t0=Date.now();timers.push(setInterval(()=>{if(!alive())return;const s=Math.floor((Date.now()-t0)/1000);
    clk.textContent=[s/3600,(s/60)%60,s%60].map(x=>String(Math.floor(x)).padStart(2,'0')).join(':')},1000));
  const gateTone=M.approvals.ok===M.approvals.total?'good':M.approvals.no?'bad':'warn';
  const c4=card('c3','승인 게이트',rawEl('b',null,M.approvals.total?T(M.approvals.ok===M.approvals.total?'통과':'대기'):'-'));
  c4.appendChild(rawEl('div','dk-val '+gateTone,M.approvals.total?fmtNum(M.approvals.ok)+' / '+fmtNum(M.approvals.total):'-'));
  const seg=rawEl('div','dk-seg');const N=20;for(let k=0;k<N;k++){const i=rawEl('i');
    const okN=Math.round(M.approvals.ok/Math.max(1,M.approvals.total)*N),noN=Math.round(M.approvals.no/Math.max(1,M.approvals.total)*N);
    if(k<okN)i.className='on';else if(k>=N-noN)i.className='bad';else i.className='warn';seg.appendChild(i)}
  c4.appendChild(seg);c4.appendChild(rawEl('div','dk-sub',T('승인')+' '+M.approvals.ok+' · '+T('대기')+' '+M.approvals.wait+' · '+T('반려')+' '+M.approvals.no+' · '+T('비상정지 이력')+' '+TC(M.ks?M.ks.total:0,'건')));
  /* 2. 요건 커버리지 경로 (선이 자라난다) + 활동 로그 (흐른다) */
  const c5=card('c7','요건 커버리지 경로',T('요건')+' '+TC(M.cov.length,'건'));
  const hist=dkCanvas(c5,0.40,180,300);
  const c6=card('c5','활동 로그',TC(M.events.length,'건'));
  /* 3. 도메인 활동 능선 */
  const c7=card('c12','도메인 활동 능선',T('추적 순서 축')+' · '+T('도메인')+' '+TC(M.domains.length,'종'));
  const ridgeWrap=rawEl('div','dk-two');const rs=rawEl('div','dk-stats');ridgeWrap.appendChild(rs);const rh=el('div');ridgeWrap.appendChild(rh);c7.appendChild(ridgeWrap);
  const ridge=dkCanvas(rh,0.32,220,280);
  const kv=(box,k,v)=>{box.appendChild(rawEl('span',null,T(k)));box.appendChild(rawEl('b',null,String(v)))};
  const topDom=M.domains.map(d=>[d,M.events.filter(e=>e.domain===d).length]).sort((a,b)=>b[1]-a[1])[0];
  kv(rs,'이벤트',M.events.length);kv(rs,'도메인',M.domains.length);kv(rs,'최다 도메인',topDom?topDom[0].split(' ')[0]:'-');
  kv(rs,'최다 건수',topDom?topDom[1]:0);kv(rs,'게이트 대기',M.events.filter(e=>eqv(e.gate,'대기')).length);
  /* 4. 인계 현 + 5D 속성 격자 */
  const c8=card('c6','인계 현 (도메인 → 도메인)',TC(M.hand.length,'건'));
  const chordWrap=rawEl('div','dk-two');const cs=rawEl('div','dk-stats');const ch=el('div');chordWrap.appendChild(cs);chordWrap.appendChild(ch);c8.appendChild(chordWrap);
  const chord=dkCanvas(ch,0.62,220,340);
  kv(cs,'인계',M.hand.length);kv(cs,'차단',M.hand.filter(h=>eqv(h.gate,'차단')).length);kv(cs,'도메인 간',M.hand.filter(h=>h.fd!==h.td).length);
  kv(cs,'도메인 내',M.hand.filter(h=>h.fd===h.td).length);cs.appendChild(rawEl('span',null,T('현재')));cs.appendChild(rawEl('b'));const cur=rawEl('b','dk-wide','-');cs.appendChild(cur);
  const c9=card('c6','5차원 속성 격자 (펜터랙트)',T('꼭짓점')+' 32 · '+T('모서리')+' 80');
  const latWrap=rawEl('div','dk-two');const ls=rawEl('div','dk-stats');const lh=el('div');latWrap.appendChild(ls);latWrap.appendChild(lh);c9.appendChild(latWrap);
  const lat=dkCanvas(lh,0.62,220,340);
  /* 축 다섯: 운영 반영 권한, 위험등급 고, 제안 전용, Bash 보유, Write 보유. 에이전트마다 꼭짓점 하나. */
  const AX=[['운영 반영 권한',a=>a.write],['위험등급 고',a=>eqv(a.tier,'고')],['제안 전용',a=>eqv(a.mode,'제안전용')],
            ['Bash 보유',a=>a.tools.indexOf('Bash')>=0],['Write 보유',a=>a.tools.indexOf('Write')>=0]];
  const occ=new Map();M.agents.forEach(a=>{let v=0;AX.forEach(([,f],k)=>{if(f(a))v|=(1<<k)});occ.set(v,(occ.get(v)||0)+1)});
  kv(ls,'차원',AX.length+' / 5');kv(ls,'점유 꼭짓점',occ.size+' / 32');kv(ls,'에이전트',M.agents.length);
  const rot=rawEl('b',null,'0°');ls.appendChild(rawEl('span',null,T('회전')));ls.appendChild(rot);
  const lg=rawEl('div','dk-legend');AX.forEach(([n],k)=>{const sp=rawEl('span',null,'d'+(k+1)+' '+T(n));lg.appendChild(sp)});c9.appendChild(lg);
  /* 5. 관계 그래프 시뮬레이션 */
  const c10=card('c12','관계 그래프 시뮬레이션 (에이전트 · 도구 · 도메인)',T('결정론 씨앗')+' '+M.seed.toString(16));
  dkGraph(c10,M);
  /* 6. 에이전트 카드 열 */
  const c11=card('c12','에이전트',TC(M.agents.length,'건'));const row=rawEl('div','dk-agents');c11.appendChild(row);
  const cards=new Map();
  M.agents.forEach(a=>{const c=rawEl('div','dk-agent');const av=rawEl('div','av',dkCode(a.name).slice(0,3));av.style.background=M.dcol(a.domain);
    c.appendChild(av);const nm=rawEl('div','nm',a.name);nm.title=a.name;c.appendChild(nm);
    const rl=rawEl('div','rl',a.domain.replace(/^[A-Z] · /,''));c.appendChild(rl);
    c.appendChild(rawEl('div','tier '+M.tierTone(a.tier),T(String(a.mode))+' · '+T(String(a.tier))));
    row.appendChild(c);cards.set(a.name,c)});

  /* ---- 움직임 ---- */
  /* 로그: 현재 행위자의 카드가 떠오르고 카드 열이 그리로 미끄러진다 */
  const lst=dkLiveLog(c6,M,{rows:14,onEvent:e=>{cards.forEach(c=>c.classList.remove('on'));const c=cards.get(e.actor);if(c){c.classList.add('on');
      const x=c.offsetLeft-row.clientWidth/2+c.clientWidth/2;row.scrollTo({left:Math.max(0,x),behavior:'smooth'})}}});
  /* 인계 현재 항목 */
  let hi=0;timers.push(setInterval(()=>{if(!alive()||!M.hand.length)return;hi=(hi+1)%M.hand.length;const h=M.hand[hi];cur.textContent=dkCode(h.from)+' → '+dkCode(h.to)},1400));
  /* 능선: 도메인별 이벤트 밀도(추적 순서 축, 가우스 평활). 한 도메인이 한 능선이다. */
  const NB=48,dens=M.domains.map(d=>{const v=new Array(NB).fill(0);const n=Math.max(1,M.events.length);
    M.events.forEach((e,k)=>{if(e.domain!==d)return;const c=k/n*NB;for(let b=0;b<NB;b++){const z=(b-c)/2.2;v[b]+=Math.exp(-z*z/2)}});return v});
  /* 능선마다 제 최댓값으로 정규화한다. 한 도메인이 전체의 대부분이면 다른 능선이 납작해져 시간 분포가 안 보인다.
     건수는 라벨에 적는다. */
  const dmaxs=dens.map(v=>Math.max(0.01,...v));const dcnt=M.domains.map(d=>M.events.filter(e=>e.domain===d).length);
  function drawRidge(t){const c=ridge.ctx(),W=ridge.st.w,H=ridge.st.h;c.clearRect(0,0,W,H);const n=M.domains.length;
    const padL=8,padR=8,gap=(H-30)/Math.max(1,n),amp=gap*1.6;
    M.domains.forEach((d,r)=>{const base=22+gap*(r+1);const col=dkCss(DK_DOM_COL[r%DK_DOM_COL.length]);
      c.beginPath();c.moveTo(padL,base);
      for(let b=0;b<NB;b++){const x=padL+b/(NB-1)*(W-padL-padR);const wob=1+0.06*Math.sin(t/900+b*0.35+r);const y=base-dens[r][b]/dmaxs[r]*amp*wob;c.lineTo(x,y)}
      c.lineTo(W-padR,base);c.closePath();c.fillStyle=col;c.globalAlpha=0.16;c.fill();c.globalAlpha=1;c.strokeStyle=col;c.lineWidth=1.3;c.stroke()});
    M.domains.forEach((d,r)=>{const base=22+gap*(r+1);c.fillStyle=dkCss('--text');c.font='9px ui-monospace,monospace';c.textAlign='right';
      c.fillText(d.replace(/^[A-Z] · /,'').slice(0,12)+' '+dcnt[r],W-padR,base-4);c.textAlign='left'});
    const cx=padL+((lst.li%Math.max(1,M.events.length))/Math.max(1,M.events.length))*(W-padL-padR);
    c.strokeStyle=dkCss('--accent');c.setLineDash([3,3]);c.beginPath();c.moveTo(cx,10);c.lineTo(cx,H-4);c.stroke();c.setLineDash([])}
  /* 커버리지 경로: 요건 번호 순으로 누적 (반영 1 · 부분 0.5). 선이 처음부터 자라난다. */
  let drawn=0;
  function drawHist(){const c=hist.ctx(),W=hist.st.w,H=hist.st.h;c.clearRect(0,0,W,H);const n=M.cov.length;if(!n)return;
    const padL=34,padR=54,padT=14,padB=22;const mx=Math.max(1,M.cov[n-1].v,n);const X=k=>padL+k/(n-1)*(W-padL-padR),Y=v=>H-padB-v/mx*(H-padT-padB);
    c.strokeStyle=dkCss('--line');c.lineWidth=0.6;[0,0.5,1].forEach(f=>{c.beginPath();c.moveTo(padL,Y(mx*f));c.lineTo(W-padR,Y(mx*f));c.stroke();
      c.fillStyle=dkCss('--muted');c.font='9px ui-monospace,monospace';c.fillText(String(Math.round(mx*f)),4,Y(mx*f)+3)});
    /* 전부 반영이면 닿는 상한선 */
    c.setLineDash([4,3]);c.strokeStyle=dkCss('--muted');c.beginPath();c.moveTo(padL,Y(0));c.lineTo(W-padR,Y(n));c.stroke();c.setLineDash([]);
    const upto=Math.min(n,Math.max(2,Math.floor(drawn)));
    c.beginPath();c.moveTo(X(0),Y(0));for(let k=0;k<upto;k++)c.lineTo(X(k),Y(M.cov[k].v));
    const grad=c.createLinearGradient(0,padT,0,H-padB);grad.addColorStop(0,dkCss('--accent'));grad.addColorStop(1,'rgba(0,0,0,0)');
    c.lineTo(X(upto-1),Y(0));c.closePath();c.fillStyle=grad;c.globalAlpha=0.18;c.fill();c.globalAlpha=1;
    c.beginPath();c.moveTo(X(0),Y(0));for(let k=0;k<upto;k++)c.lineTo(X(k),Y(M.cov[k].v));c.strokeStyle=dkCss('--text');c.lineWidth=1.6;c.stroke();
    const last=M.cov[upto-1];c.fillStyle=dkCss('--accent');c.beginPath();c.arc(X(upto-1),Y(last.v),3.2,0,Math.PI*2);c.fill();
    c.fillStyle=dkCss('--bad');c.font='bold 10px ui-monospace,monospace';c.fillText(last.v.toFixed(1),X(upto-1)+7,Y(last.v)-6);
    c.fillStyle=dkCss('--muted');c.font='9px ui-monospace,monospace';c.fillText(String(M.cov[0].id),padL,H-7);c.textAlign='right';c.fillText(String(M.cov[n-1].id),W-padR,H-7);c.textAlign='left';
    if(drawn<n)drawn+=n/240;else if(drawn<n+600)drawn+=1;else drawn=0}
  /* 인계 현: 도메인을 원둘레에 놓고 인계를 이차 베지어로 잇는다. 현재 인계가 밝게 빛난다. */
  const dpos=new Map();
  function drawChord(){const c=chord.ctx(),W=chord.st.w,H=chord.st.h;c.clearRect(0,0,W,H);const n=M.domains.length;if(!n)return;
    const cx=W/2,cy=H/2,R=Math.min(W,H)/2-34;
    M.domains.forEach((d,k)=>{const a=-Math.PI/2+k/n*Math.PI*2;dpos.set(d,[cx+Math.cos(a)*R,cy+Math.sin(a)*R,a])});
    const cnt=new Map();M.hand.forEach(h=>{const k=h.fd+'>'+h.td;cnt.set(k,(cnt.get(k)||0)+1)});
    const curH=M.hand.length?M.hand[hi]:null;
    M.hand.forEach((h,k)=>{const A=dpos.get(h.fd),B=dpos.get(h.td);if(!A||!B)return;const on=curH&&h===curH;
      c.beginPath();c.moveTo(A[0],A[1]);c.quadraticCurveTo(cx,cy,B[0],B[1]);
      c.strokeStyle=on?dkCss('--accent'):dkCss(DK_DOM_COL[M.domains.indexOf(h.fd)%DK_DOM_COL.length]);c.globalAlpha=on?1:0.18;c.lineWidth=on?2.4:0.9;c.stroke();c.globalAlpha=1});
    M.domains.forEach((d,k)=>{const [x,y,a]=dpos.get(d);const col=dkCss(DK_DOM_COL[k%DK_DOM_COL.length]);
      const deg=M.hand.filter(h=>h.fd===d||h.td===d).length;
      c.beginPath();c.lineWidth=5;c.strokeStyle=col;c.arc(cx,cy,R+8,a-0.22,a+0.22);c.stroke();
      c.fillStyle=dkCss('--text');c.font='bold 9px ui-monospace,monospace';c.textAlign=Math.cos(a)>0.2?'left':Math.cos(a)<-0.2?'right':'center';
      c.fillText(d.replace(/^[A-Z] · /,'').slice(0,10)+' '+deg,x+Math.cos(a)*22,y+Math.sin(a)*22+3)});c.textAlign='left'}
  /* 펜터랙트: 5차원 초입방체를 두 평면에서 돌려 2D 로 투영. 점유 꼭짓점은 에이전트 수만큼 크다. */
  const verts=[];for(let v=0;v<32;v++)verts.push([0,1,2,3,4].map(k=>(v>>k)&1?1:-1));
  const ledges=[];for(let v=0;v<32;v++)for(let k=0;k<5;k++){const u=v^(1<<k);if(u>v)ledges.push([v,u])}
  function drawLattice(t){const c=lat.ctx(),W=lat.st.w,H=lat.st.h;c.clearRect(0,0,W,H);
    const a1=t/2600,a2=t/4100,a3=t/6300;rot.textContent=Math.round((a1*180/Math.PI)%360)+'°';
    const P=v=>{let [x,y,z,w,q]=v;
      let x1=x*Math.cos(a1)-w*Math.sin(a1),w1=x*Math.sin(a1)+w*Math.cos(a1);x=x1;w=w1;
      let y1=y*Math.cos(a2)-q*Math.sin(a2),q1=y*Math.sin(a2)+q*Math.cos(a2);y=y1;q=q1;
      let z1=z*Math.cos(a3)-x*Math.sin(a3),x2=z*Math.sin(a3)+x*Math.cos(a3);z=z1;x=x2;
      const d4=1/(3.2-w*0.7-q*0.55),sc=Math.min(W,H)*1.15*d4;return [W/2+x*sc+z*sc*0.25,H/2+y*sc-z*sc*0.2,d4]};
    const pts=verts.map(P);
    ledges.forEach(([a,b])=>{c.beginPath();c.moveTo(pts[a][0],pts[a][1]);c.lineTo(pts[b][0],pts[b][1]);
      c.strokeStyle=dkCss('--agent');c.globalAlpha=0.25+0.35*Math.min(pts[a][2],pts[b][2]);c.lineWidth=0.8;c.stroke()});c.globalAlpha=1;
    verts.forEach((v,k)=>{const n=occ.get(k)||0;const [x,y,d]=pts[k];const r=n?3+Math.sqrt(n)*2.2:1.4;
      c.beginPath();c.arc(x,y,r*(0.7+d*0.6),0,Math.PI*2);c.fillStyle=n?dkCss(k&2?'--bad':k&1?'--warn':'--good'):dkCss('--muted');c.globalAlpha=n?0.9:0.5;c.fill();c.globalAlpha=1;
      if(n>=3){c.fillStyle=dkCss('--text');c.font='9px ui-monospace,monospace';c.fillText(String(n),x+r+2,y+3)}})}
  /* 프레임 루프. 화면이 보이지 않으면 아무것도 그리지 않는다. */
  function loop(t){if(alive()){drawRidge(t);drawHist();drawChord();drawLattice(t)}requestAnimationFrame(loop)}
  requestAnimationFrame(loop);
}
function aiOverview(root){
  const reg=D.data['agent_registry'],act=D.data['agent_activity'],ks=D.data['agent_killswitch'],
        ap=D.data['gov_approval'],tr=D.data['aig_agent_trace'],rules=D.data['aig_redaction_rule'],
        Q=D.req_trace_air.coverage;
  root.appendChild(el('p','lead','에이전트 인벤토리와 권한, 활동과 게이트, 비상정지, 4-Eyes 승인, 마스킹 적중, 요건 76건 커버리지, 해설서 화면 12종과의 대응을 한 화면에서 본다.'));
  const full=f=>f&&f.shown>=f.total;
  const cnt=(f,col,pred)=>{if(!f)return 0;const i=frameIdx(f);return f.rows.filter(r=>pred(r[i[col]])).length};
  const g=el('div','grid');
  const tile=(lab,val,sub,tone)=>{const c=el('div','card kpi');
    c.appendChild(el('div','lab',lab));c.appendChild(rawEl('div','val '+(tone||''),val));
    if(sub)c.appendChild(rawEl('div','sub',sub));g.appendChild(c)};
  if(reg){const w=cnt(reg,'write_allowed',v=>v===true);
    tile('등록 에이전트',String(reg.total),T('운영 반영 권한')+' '+TC(w,'건'),w?'bad':'good');
    tile('위험등급 고',String(cnt(reg,'risk_tier',v=>eqv(v,'고'))),T('영향 × 노출 기준'),'warn')}
  if(act)tile('활동 기록',String(act.total),T('게이트 대기')+' '+TC(cnt(act,'gate',v=>eqv(v,'대기')),'건'),'');
  if(ks)tile('비상정지 이력',String(ks.total),T('2차 확인 없음')+' '+TC(cnt(ks,'confirmed_by',v=>v==null||v===''),'건'),ks.total?'warn':'good');
  if(ap)tile('4-Eyes 승인',String(ap.total),T('직무분리 충족')+' '+TC(cnt(ap,'segregation_ok',v=>v===true),'건'),'good');
  if(full(tr)){const i=frameIdx(tr);const hits=tr.rows.reduce((a,r)=>a+(r[i.redaction_hits]||0),0);
    tile('마스킹 적중',String(hits),T('규칙')+' '+TC(rules?rules.total:0,'건')+' · '+T('추적 행')+' '+TC(tr.total,'건'),hits?'warn':'good')}
  root.appendChild(g);
  aiOverviewCharts(root);

  if(full(reg)){const i=frameIdx(reg);
    const by=col=>{const m=new Map();reg.rows.forEach(r=>{const k=r[i[col]];m.set(k,(m.get(k)||0)+1)});
      return [...m.entries()].map(([k,v])=>({label:k,value:v})).sort((a,b)=>b.value-a.value)};
    const ag=el('div','agrid');
    ag.appendChild(hbars(by('domain').slice(0,10),{title:'도메인별 에이전트 수',money:false,src:srcMeta(reg)}));
    ag.appendChild(hbars(by('mode'),{title:'모드별 에이전트 수 (조회전용·제안전용)',money:false,src:srcMeta(reg)}));
    splitGrid(ag);root.appendChild(ag)}

  const rq=el('div','card');rq.appendChild(el('h3',null,'AI리스크 요건 76건 · 장별 커버리지'));
  rq.appendChild(shareStrips(Q.chapters.map(ch=>{
    const n=st=>D.req_trace_air.rows.filter(r=>r.area===ch.no&&r.status===st).length;
    return {label:ch.no+' · '+ch.title,items:[{label:T('반영'),value:n('반영'),tone:'good'},
      {label:T('부분'),value:n('부분'),tone:'warn'},{label:T('미반영'),value:n('미반영'),tone:'bad'}]}}),{}));
  rq.appendChild(rawEl('div','meta',T('반영')+' '+Q['반영']+' · '+T('부분')+' '+Q['부분']+' · '+T('미반영')+' '+Q['미반영']+
    ' · '+TP('해설서 엔티티 테이블',TC(Q.n_tables,'장'))+' · '+TP('카탈로그 등재',TC(Q.n_tables_registered,'장'))));
  root.appendChild(rq);

  const um=el('div','card');um.appendChild(el('h3',null,'해설서 화면 UI-01~12 와 이 하네스 화면의 대응'));
  um.appendChild(simpleTable(['해설서 화면','이름','요건','이 하네스의 화면'],AI_UI_MAP.map(r=>r.slice())));
  root.appendChild(um);
}

/* 경영진 요약. 02_reports/executive.html 과 **같은 생성기**(risk_lib.html_exec)
   에서 나온 값을 그린다. 화면이 따로 계산하지 않으므로 두 산출물의 수치가
   갈라질 자리가 없다. 서식이 달라도 같은 생성기의 산출값을 쓴다. */
/* 브리핑·액션 문장에 박힌 딥링크는 리포트 페이지(ops/*.html)를 가리킨다. 화면에는
   그 파일이 없으므로 스튜디오 화면으로 바꿔 건다. 대응 화면이 없는 셋(자본 스택·
   귀속분석·RAF)은 이 화면 안에 절로 두고 그리로 스크롤한다. */
const EXEC_LINKS={
  'ops/32_capital_stack.html':          {sec:'sec-capital-stack'},
  'ops/23_attribution.html':            {sec:'sec-rwa-attr'},
  'ops/19_raf.html':                    {sec:'sec-raf'},
  'ops/37_macro_scenario.html':         {tab:'ECL'},
  'ops/38_provisioning_attribution.html':{tab:'ECL'},
  'ops/18_concentration_deep.html':     {tab:'한도관리'},
  'ops/49_ccar_path.html':              {tab:'위기상황'},
  'ops/48_reverse_stress_multi.html':   {tab:'역스트레스'},
  'ops/11b_lcr.html':                   {tab:'유동성리스크'},
  'ops/61_intraday.html':               {tab:'유동성리스크'},
  'ops/17_model_risk.html':             {tab:'모형리스크'},
};
function wireExecLinks(scope){
  scope.querySelectorAll('a[href]').forEach(a=>{
    const raw=a.getAttribute('href')||'';
    const key=Object.keys(EXEC_LINKS).find(k=>raw.indexOf(k)>=0);
    if(!key){                       /* 매핑이 없으면 링크를 없앤다. 죽은 링크를
                                       남기면 눌러 보고 나서야 없다는 걸 안다 */
      const t=el('span','meta',a.textContent);a.replaceWith(t);return}
    const to=EXEC_LINKS[key];
    a.removeAttribute('href');a.style.cursor='pointer';
    a.title=to.tab?`${to.tab} 화면으로 이동`:'아래 절로 이동';
    a.onclick=e=>{e.preventDefault();
      /* nav 버튼 순서는 NAVGROUPS 트리 순서라 TABS 인덱스와 다르다.
         인덱스로 집으면 엉뚱한 화면이 열린다(실제로 LCR이 코드 매핑으로 갔다).
         라벨로 찾는다. */
      if(to.tab){const btn=[...document.querySelectorAll('nav button')]
          .find(b=>b.textContent.trim()===to.tab);
        if(btn)btn.click()}
      else{const s=document.getElementById(to.sec);
        if(s)s.scrollIntoView({behavior:'smooth',block:'start'})}};
  });
}

function executiveReport(root){
  const E=D.executive;
  if(!E){return}
  const F=E.facts;
  const pct=v=>(v*100).toFixed(2)+'%';
  const pp=v=>(v>=0?'+':'')+v.toFixed(3)+'%p';
  const G=gateState();

  /* --- 문서 머리. 제목·실행 신원·결재선 세 칸 (작성 / 2선 / 3선) --- */
  const hd=el('div','dochead');
  const tl=el('div');
  tl.appendChild(rawEl('div','ttl',T('리스크 종합보고서')+' · '+D.meta.asof));
  tl.appendChild(rawEl('div','sub',
    `${D.meta.institution_code||'-'} · ${T('기준일')} ${D.meta.asof} · ${D.meta.run_id} · `+
    `${T('지문')} ${D.meta.digest.slice(0,12)} · seed ${D.meta.seed}`));
  hd.appendChild(tl);
  const so=el('div','signoff');
  const cell=(k,v,tone)=>{const c=rawEl('div','cell');c.appendChild(rawEl('b',null,T(k)));
    const t=rawEl('span',tone||'',v);c.appendChild(t);return c};
  so.appendChild(cell('작성 (엔진 산출)',T('리스크관리부')+' · '+D.meta.run_id.slice(0,12)));
  so.appendChild(cell('자체검증 (2선)',
    `PASS ${G.n.PASS} · WARN ${G.n.WARN} · FAIL ${G.n.FAIL}`,G.n.FAIL?'bad':G.n.WARN?'warn':'good'));
  so.appendChild(cell('상시 독립검증 (3선)',
    T(G.iv.status)+' · '+T(G.ok?'결재 가능':G.cond?'결재 조건부':'결재 불가'),
    G.ok?'good':G.cond?'warn':'bad'));
  hd.appendChild(so);
  root.appendChild(hd);

  /* --- 자본·유동성 한눈에 (KPI 타일) --- */
  const g=el('div','grid');
  [['보통주자본비율(CET1)',pct(F.cet1),
    '최저 대비 '+pp(F.cet1_surplus_pp),F.cet1_surplus_pp<0?'bad':'good'],
   ['최대 RWA 구성',F.top_rwa_component,
    '비중 '+pct(F.top_rwa_share),''],
   /* 바로 아래 CRO 브리핑이 십억원으로 말한다. 같은 화면에서 같은 수치가
      두 표기로 나오면 읽는 사람이 둘을 다른 값으로 본다. */
   ['ECL, PIT(확률가중)',(F.pit/1e9).toFixed(1)+'십억원',
    'TTC '+(F.ttc/1e9).toFixed(1)+'십억원 대비 '
    +(F.gap_pct>=0?'+':'')+F.gap_pct.toFixed(1)+'%',''],
   ['유동성커버리지(LCR)',pct(F.lcr),
    'NSFR '+pct(F.nsfr),F.lcr<1?'bad':'good'],
   ['집중도 최대 축',F.conc_dim,
    'HHI '+F.conc_hhi.toFixed(4)+' · 최대 '+pct(F.conc_top1),''],
   ['역스트레스 임계 심도',F.rev_severity.toFixed(4),
    '함의 GDP 충격 '+(F.rev_gdp*100).toFixed(2)+'%',
    F.rev_severity<1?'bad':'good']
  ].forEach(([lab,val,sub,tone])=>{
    const c=el('div','card kpi');
    c.appendChild(el('div','lab',lab));
    c.appendChild(el('div','val '+(tone||''),val));
    c.appendChild(el('div','sub',sub));
    g.appendChild(c)});
  root.appendChild(g);

  /* --- 본문: 목차 + 절. 절은 제목 → 개조식 요점 → 도표 순으로 쌓인다. --- */
  const doc=el('div','doc');
  const toc=el('div','toc');
  const body=el('div');
  doc.appendChild(toc);doc.appendChild(body);
  root.appendChild(doc);
  const notes=[];                       /* 각주 (figure_id · 근거) */
  const al=D.data['val_audit_ledger'];
  const ali=al?frameIdx(al):null;
  function fn(figureId){
    if(!al)return null;
    const r=al.rows.find(x=>x[ali.figure_id]===figureId);
    if(!r)return null;
    let k=notes.findIndex(n=>n.id===figureId);
    if(k<0){notes.push({id:figureId,label:r[ali.label],cit:r[ali.citation],
      value:r[ali.value]});k=notes.length-1}
    return {n:k+1,title:r[ali.citation]};
  }
  /* 브리핑 문장은 엔진이 만든다. 수치는 손대지 않고 문장 단위로 잘라 개조식으로
     놓는다. 앞머리 주제어와 긴 대시는 떼고, 링크는 마지막 항목에 모은다. */
  const brief=(E.briefing||[]).slice();
  const take=re=>{const out=[];for(let k=brief.length-1;k>=0;k--){
    if(re.test(brief[k].replace(/<[^>]+>/g,'')))out.unshift(brief.splice(k,1)[0])}
    return out};
  const B={stress:take(/스트레스 회복력|역스트레스/),liq:take(/^유동성|LCR|NSFR/),
    ecl:take(/충당금|ECL/),conc:take(/집중리스크|HHI/),model:take(/모형|RAF|AMBER|RED/),
    cap:take(/자본|CET1|RWA/)};
  function bullets(items){
    const ul=el('ul','bul');
    const links=[];
    items.forEach(html=>{
      const tmp=document.createElement('div');tmp.innerHTML=html;
      tmp.querySelectorAll('a').forEach(a2=>{links.push(a2.cloneNode(true));a2.remove()});
      let t=tmp.innerHTML.replace(/^\s*(<b>[^<]*<\/b>)\s*\u2014\s*/,'')
        .replace(/\s+\u2014\s+/g,'. ').replace(/\s*·\s*$/,'').trim();
      t.split(/\.\s+(?=<b>|\[|[가-힣A-Za-z0-9])/).map(x=>x.replace(/\.\s*$/,'').trim())
        .filter(Boolean).forEach(x=>{const li=el('li');li.innerHTML=x;ul.appendChild(li)})});
    if(links.length){const li=el('li','links');links.forEach(a2=>li.appendChild(a2));ul.appendChild(li)}
    return ul.children.length?ul:null;
  }
  const secs=[];
  function section(no,title,tone,items,figs,fids,cols){
    const sec=el('div','docsec');sec.id='doc-'+no;
    const hd=el('div','dhead');
    hd.appendChild(rawEl('span','no',String(no)));
    const h=el('h3',null,title);
    const sups=(fids||[]).map(fn).filter(Boolean);
    if(sups.length){const sp=rawEl('sup',null,sups.map(x=>x.n).join('·'));
      sp.title=sups.map(x=>x.title).join(' / ');h.appendChild(sp)}
    hd.appendChild(h);
    hd.appendChild(rawEl('span','st '+(tone||''),T(tone==='bad'?'위반':tone==='warn'?'주의':'양호')));
    sec.appendChild(hd);
    const ul=bullets(items||[]);if(ul)sec.appendChild(ul);
    const fg=el('div','figs');
    (figs||[]).forEach(x=>{if(!x)return;const [node,wide]=Array.isArray(x)?x:[x,true];
      if(!node)return;if(wide)node.classList.add('wide');fg.appendChild(node)});
    if(cols)fg.style.gridTemplateColumns=cols;
    if(fg.children.length)sec.appendChild(fg);
    if(fg.children.length===2&&![...fg.children].some(x=>x.classList.contains('wide')))splitGrid(fg);
    body.appendChild(sec);
    const tb=rawEl('button');tb.type='button';
    tb.appendChild(rawEl('span','no',String(no)));
    tb.appendChild(rawEl('span',null,T(title)));
    tb.appendChild(rawEl('span','st '+(tone||''),T(tone==='bad'?'위반':tone==='warn'?'주의':'양호')));
    tb.onclick=()=>{secs.forEach(x=>x.classList.remove('on'));tb.classList.add('on');
      sec.scrollIntoView({behavior:'smooth',block:'start'})};
    toc.appendChild(tb);secs.push(tb);
    return sec;
  }
  const cap=(no,title,src)=>rawEl('div','figcap',`${T('그림')} ${no} · ${T(title)} · ${T('원장')} ${src}`);
  const kris=E.kris||[];
  const kriBy=n=>kris.find(k=>k.name===n);

  /* 1 KRI 스코어카드. 경영진이 먼저 보는 판이라 맨 위에 둔다. */
  if(kris.length){
    const c=el('div','card');c.id='sec-raf';
    c.appendChild(el('h3',null,'KRI 스코어카드 (Risk Appetite Framework)'));
    c.appendChild(kriCards(kris));
    const n=gd=>kris.filter(k=>k.grade===gd).length;
    c.appendChild(rawEl('div','figcap',
      `RED ${n('RED')} · AMBER ${n('AMBER')} · WATCH ${n('WATCH')} · GREEN ${n('GREEN')} · ${T('전체')} ${kris.length} · ${T('원장')} raf`));
    section(1,'KRI 스코어카드',F.raf_red.length?'bad':F.raf_amber.length?'warn':'good',B.model,[c],[]);
  }

  /* 2 자본. 요구 대비 비율(불릿)과 12개월 추이(RAF 스파크)를 나란히 둔다. */
  const cs=D.data&&D.data['cap_stack'];
  const bullets1=el('div','card');bullets1.id='sec-capital-stack';
  bullets1.appendChild(el('h3',null,'규제 요구 대비 자본비율'));
  let capTone='good';
  if(cs&&cs.rows.length){const i=frameIdx(cs);
    const nm={CET1:'CET1 비율',AT1:'Tier1 비율',T2:'총자본 비율'};
    cs.rows.forEach(r=>{
      const k=kriBy(nm[r[i.tier]]);
      const marks=[{v:r[i.required],label:T('요구'),kind:'req'}];
      if(k&&k.board!=null)marks.push({v:k.board,label:'board',kind:'board'});
      if(k&&k.management!=null)marks.push({v:k.management,label:'mgmt',kind:'mgmt'});
      const tone=r[i.surplus]<0?'bad':'good';if(tone==='bad')capTone='bad';
      bullets1.appendChild(bulletRow(nm[r[i.tier]]||r[i.tier],r[i.ratio],marks,
        {fmt:v=>pctv(v,2),tone,delta:pp(r[i.surplus]*100),
         sub:fmtMoney(r[i.amount])}))});
    const short=cs.rows.filter(r=>r[i.surplus]<0).map(r=>r[i.tier]);
    if(short.length)bullets1.appendChild(rawEl('div','meta bad',
      T('요구 미달')+' · '+short.join(' · ')+' · '+T('배당·성과급 제한')));
    bullets1.appendChild(cap('2a','규제 요구 대비 자본비율','cap_stack'))}
  const capTrend=trendCard('자본비율 12M 추이',
    ['CET1 비율','Tier1 비율','총자본 비율','레버리지 비율'],kris);
  if(capTrend)capTrend.appendChild(cap('2b','자본비율 12M 추이','raf'));
  section(2,'자본',capTone,B.cap,[[bullets1,false],[capTrend,false]],
    ['bis.cet1','bis.tier1','bis.total']);

  /* 3 유동성·금리 */
  const alm=D.data['alm_result'];
  const liq=el('div','card');
  liq.appendChild(el('h3',null,'유동성 비율과 최저 기준'));
  let liqTone='good';
  if(alm){const i=frameIdx(alm);
    alm.rows.filter(r=>r[i.minimum]!=null).forEach(r=>{
      const k=kriBy(r[i.metric]);
      const marks=[{v:r[i.minimum],label:T('최저'),kind:'req'}];
      if(k&&k.management!=null)marks.push({v:k.management,label:'mgmt',kind:'mgmt'});
      const tone=r[i.value]<r[i.minimum]?'bad':'good';if(tone==='bad')liqTone='bad';
      liq.appendChild(bulletRow(r[i.metric],r[i.value],marks,
        {fmt:v=>pctv(v,2),tone,delta:pp((r[i.value]-r[i.minimum])*100),
         sub:fmtMoney(r[i.numerator])+' / '+fmtMoney(r[i.denominator])}))});
    const ir=alm.rows.find(r=>r[i.metric]==='IRRBB_EVE');
    const kk=kriBy('IRRBB ΔEVE/Tier1');
    if(ir&&kk){const marks=[];
      if(kk.management!=null)marks.push({v:kk.management,label:'mgmt',kind:'mgmt'});
      if(kk.board!=null)marks.push({v:kk.board,label:'board',kind:'req'});
      liq.appendChild(bulletRow('IRRBB ΔEVE/Tier1',Math.abs(ir[i.value]),marks,
        {fmt:v=>pctv(v,2),upper:true,
         tone:kk.grade==='RED'?'bad':kk.grade==='AMBER'?'warn':'good'}))}
    liq.appendChild(cap('3a','유동성 비율과 최저 기준','alm_result'))}
  const liqTrend=trendCard('유동성·금리 12M 추이',['LCR','NSFR','IRRBB ΔEVE/Tier1'],kris);
  if(liqTrend)liqTrend.appendChild(cap('3b','유동성·금리 12M 추이','raf'));
  section(3,'유동성·금리',liqTone,B.liq,[[liq,false],[liqTrend,false]],
    ['alm.lcr','alm.nsfr','alm.irrbb_worst_pct_tier1']);

  /* 4 신용·충당금. 단계별 EAD 대 ECL 구성(100% 띠)과 단계 전이. */
  const ecl=D.data['ecl_result'];
  let eclFig=null;
  if(ecl){
    const gE=groupSum(ecl,'stage','ecl'),gA=groupSum(ecl,'stage','ead');
    const stages=[1,2,3].filter(st=>gE.some(x=>x.key===st));
    const nm=st=>`Stage ${st}${st===2?' (SICR)':st===3?' (손상)':''}`;
    const tn=st=>st===3?'bad':st===2?'warn':'accent';
    const pick=(g,st)=>(g.find(x=>x.key===st)||{sum:0,n:0});
    eclFig=el('div','card');
    eclFig.appendChild(el('h3',null,'기대신용손실 구성 (단계별)'));
    eclFig.appendChild(shareStrips([
      {label:'EAD',items:stages.map(st=>({label:nm(st),value:pick(gA,st).sum,tone:tn(st)}))},
      {label:'ECL',items:stages.map(st=>({label:nm(st),value:pick(gE,st).sum,tone:tn(st)}))}],
      {fmt:fmtMoney}));
    eclFig.appendChild(simpleTable(['단계','건수','EAD','ECL','커버리지'],stages.map(st=>{
      const a2=pick(gA,st),e2=pick(gE,st);
      return [nm(st),a2.n.toLocaleString(),fmtMoney(a2.sum),fmtMoney(e2.sum),
        a2.sum?(e2.sum/a2.sum*100).toFixed(2)+'%':'-']})));
    eclFig.appendChild(cap('4a','기대신용손실 구성 (단계별)','ecl_result'))}
  const trf=D.data['ecl_stage_transition'];
  let trFig=null;
  if(trf&&trf.rows.length){const i=frameIdx(trf);
    trFig=el('div','card');
    trFig.appendChild(el('h3',null,'단계 전이 (기준일)'));
    trFig.appendChild(simpleTable(['전이','건수','EAD','ECL 증감'],trf.rows.map(r=>[
      `Stage ${r[i.from_stage]} → Stage ${r[i.to_stage]}`,(r[i.n_exposures]||0).toLocaleString(),
      fmtMoney(r[i.ead]),fmtMoney(r[i.ecl_delta])])));
    trFig.appendChild(cap('4b','단계 전이 (기준일)','ecl_stage_transition'))}
  section(4,'신용·충당금',F.gap_pct>0?'warn':'good',B.ecl,[[eclFig,false],[trFig,false]],
    ['ecl.ttc_total','ecl.pit_weighted']);

  /* 5 위기상황 */
  const cp=D.data['st_capital_path'];
  let pathFig=null;
  if(cp){const i=frameIdx(cp);
    const scenarios=[...new Set(cp.rows.map(r=>r[i.scenario]))];
    const quarters=[...new Set(cp.rows.map(r=>r[i.quarter]))];
    const series=scenarios.map(sc=>({name:sc,
      values:quarters.map(q=>{const r=cp.rows.find(x=>x[i.scenario]===sc&&
        x[i.quarter]===q);return r?r[i.cet1_ratio]:null})}));
    pathFig=el('div','card');
    pathFig.appendChild(el('h3',null,'위기상황 보통주자본비율 경로 (3시나리오)'));
    pathFig.appendChild(multiLine(series,quarters,0.08));
    pathFig.appendChild(cap(5,'위기상황 보통주자본비율 경로 (3시나리오)','st_capital_path'))}
  const sevBox=F.sev?(()=>{const c=el('div','card');
    c.appendChild(el('h3',null,'심각 시나리오 (자본 저점)'));
    c.appendChild(dotlist([
      {label:'CET1 저점 '+pct(F.sev.trough)+' ('+F.sev.trough_q+')',
       tone:F.sev.first_breach?'bad':'good'},
      {label:'종료 시점 CET1 '+pct(F.sev.end),tone:'muted'},
      {label:F.sev.first_breach
        ? '최초 침범 '+F.sev.first_breach+' (침범 비율 '+(F.sev.breach_ratio||'-')+')'
        : '요구 비율 침범 없음',
       tone:F.sev.first_breach?'bad':'good'},
      {label:T('역스트레스 임계 심도')+' '+F.rev_severity.toFixed(4),tone:F.rev_severity<1?'bad':'good'},
    ]));return c})():null;
  section(5,'위기상황',(F.sev&&F.sev.first_breach)||F.rev_severity<1?'bad':'good',
    B.stress,[[pathFig,false],[sevBox,false]],['stress.trough_cet1','reverse_stress.severity'],
    'minmax(0,2fr) minmax(300px,1fr)');

  /* 6 한도·집중. 소진 상위와 차원별 상태 건수. */
  const lm=D.limits_full||D.limits,li=frameIdx(lm);
  const lc=el('div','card');
  lc.appendChild(el('h3',null,'한도 소진 상위'));
  const brc=lm.rows.filter(r=>limitBreached(r[li.severity])).length;
  lm.rows.slice().sort((a2,b2)=>b2[li.utilisation]-a2[li.utilisation]).slice(0,6)
    .forEach(r=>lc.appendChild(utilRow(r[li.limit]+' · '+r[li.bucket],
      r[li.utilisation],limitTone(r[li.severity]),r[li.severity])));
  lc.appendChild(cap('6a','한도 소진 상위',(lm.table||'limits')+' · '+lm.total+T('건')));
  const dims=[...new Set(lm.rows.map(r=>r[li.dimension]))];
  const sevs=['CRITICAL','BREACH','WARN','OK'].filter(sv=>lm.rows.some(r=>r[li.severity]===sv));
  const dimFig=el('div','card');
  dimFig.appendChild(el('h3',null,'차원별 한도 상태 (건수)'));
  dimFig.appendChild(shareStrips(dims.map(d=>({label:d,items:sevs.map(sv=>({label:sv,
    value:lm.rows.filter(r=>r[li.dimension]===d&&r[li.severity]===sv).length,
    tone:limitTone(sv)}))}))));
  dimFig.appendChild(cap('6b','차원별 한도 상태 (건수)',lm.table||'limits'));
  section(6,'한도·집중',brc?'bad':'good',B.conc,[[lc,false],[dimFig,false]],['concentration.worst_hhi']);

  /* 7 위험가중자산 귀속 */
  const at=E.attribution,atd=E.attribution_detail;
  let rwaFig=null;
  if(at&&at.length){
    rwaFig=el('div','card');rwaFig.id='sec-rwa-attr';
    rwaFig.appendChild(el('h3',null,'위험가중자산 귀속 (구성요소별 비중)'));
    const src=(atd&&atd.length)?atd
      :at.map(x=>({group:x.component,label:x.component,value:x.rwa,note:''}));
    rwaFig.appendChild(donut(src.map(x=>({group:x.group,label:x.label,
      value:x.value}))));
    rwaFig.appendChild(cap('7b','위험가중자산 귀속 (구성요소별 비중)','rwa'))}
  const sank=capitalSankey();
  if(sank)sank.appendChild(cap('7a','자본 지도 (자본 스택 → 최종 위험가중자산 → 구성요소)','cap_stack · rwa'));
  section(7,'위험가중자산 귀속','good',[],[[sank,false],[rwaFig,false]],['rwa.final_total'],
    'minmax(0,3fr) minmax(0,2fr)');

  /* 8 기후리스크. 기후 개요 화면과 같은 payload(D.climate)이고, 지구 기온 편차는 RDM 시계열 원장이다. */
  if(D.climate&&D.req_trace_clr){
    const Cc=D.climate,Kc=Cc.capital,Qc=D.req_trace_clr.coverage;
    const wt=Cc.transition.find(l=>l.scenario===Cc.worst_transition),wp=Cc.physical.find(l=>l.scenario===Cc.worst_physical);
    const items=[
      T('전환위험 최대 ECL 상승')+' '+fmtMoney(wt.uplift)+' ('+clrLegLabel(wt)+')',
      T('물리적 위험 최대 ECL 상승')+' '+fmtMoney(wp.uplift)+' ('+clrLegLabel(wp)+')',
      T('NGFS 경로 최저 보통주자본비율')+' '+pctv(Kc.worst.cet1_ratio,2)+' ('+clrName(Kc.worst.scenario)+' '+Kc.worst.year+', '+T('요구')+' '+pctv(Kc.required_cet1,1)+')',
      T('기후 요건 72건 커버리지')+': '+T('반영')+' '+Qc['반영']+' · '+T('부분')+' '+Qc['부분']+' · '+T('미반영')+' '+Qc['미반영']];
    const gt=D.geo&&D.geo.series&&D.geo.series.global_temp_anomaly;
    if(gt)items.push(T('지구 평균 기온 편차')+' '+gt.values[gt.values.length-1].toFixed(2)+'°C ('+gt.years[gt.years.length-1]+', Berkeley Earth, 1951~1980 '+T('기준')+')');
    const c1=el('div','card');c1.appendChild(el('h3',null,'시나리오별 ECL 상승분 (전환 6 · 물리 3)'));
    c1.appendChild(bars(Cc.transition.concat(Cc.physical).map(l=>({label:clrShort(l),value:l.uplift})),{fmt:fmtMoney}));
    c1.appendChild(cap('8a','시나리오별 ECL 상승분 (전환 6 · 물리 3)','risk_lib.climate (부문 계수)'));
    const pf=Kc.path,pi=frameIdx(pf);
    const scen=[...new Set(pf.rows.map(r=>r[pi.scenario]))],years=[...new Set(pf.rows.map(r=>r[pi.year]))];
    const c2=el('div','card');c2.appendChild(el('h3',null,'보통주자본비율 경로 · NGFS 3시나리오'));
    c2.appendChild(multiLine(scen.map(sc=>({name:clrName(sc),values:years.map(y=>{const r=pf.rows.find(x=>x[pi.scenario]===sc&&x[pi.year]===y);return r?r[pi.cet1_ratio]:null})})),years.map(String),Kc.required_cet1));
    c2.appendChild(cap('8b','보통주자본비율 경로 · NGFS 3시나리오',pf.table||'climate_capital'));
    section(8,'기후리스크',Kc.worst.cet1_ratio<Kc.required_cet1?'bad':'warn',items,[[c1,false],[c2,false]],[]);
  }

  /* 9 AI리스크. AI 리스크 개요 화면과 같은 원장(에이전트·활동·비상정지·승인·추적)이다. */
  if(D.req_trace_air){
    const reg=D.data['agent_registry'],act=D.data['agent_activity'],ks=D.data['agent_killswitch'],
          ap=D.data['gov_approval'],tr=D.data['aig_agent_trace'],rules=D.data['aig_redaction_rule'],Qa=D.req_trace_air.coverage;
    const cnt=(f,col,pred)=>{if(!f)return 0;const i=frameIdx(f);return f.rows.filter(r=>pred(r[i[col]])).length};
    const items=[];let tone='good';
    if(reg){const w=cnt(reg,'write_allowed',v=>v===true);if(w)tone='bad';
      items.push(T('등록 에이전트')+' '+TC(reg.total,'건')+' ('+T('운영 반영 권한')+' '+TC(w,'건')+', '+T('위험등급 고')+' '+TC(cnt(reg,'risk_tier',v=>eqv(v,'고')),'건')+')')}
    if(act)items.push(T('활동 기록')+' '+TC(act.total,'건')+' ('+T('게이트 대기')+' '+TC(cnt(act,'gate',v=>eqv(v,'대기')),'건')+')');
    if(ks){const u=cnt(ks,'confirmed_by',v=>v==null||v==='');if(u&&tone==='good')tone='warn';
      items.push(T('비상정지 이력')+' '+TC(ks.total,'건')+' ('+T('2차 확인 없음')+' '+TC(u,'건')+')')}
    if(ap)items.push(T('4-Eyes 승인')+' '+TC(ap.total,'건')+' ('+T('직무분리 충족')+' '+TC(cnt(ap,'segregation_ok',v=>v===true),'건')+')');
    if(tr&&tr.shown>=tr.total){const i=frameIdx(tr);const hits=tr.rows.reduce((a,r)=>a+(r[i.redaction_hits]||0),0);
      items.push(T('마스킹 적중')+' '+TC(hits,'건')+' ('+T('규칙')+' '+TC(rules?rules.total:0,'건')+')')}
    {const ka=D.data['aig_risk_appetite'];
      if(ka&&ka.shown>=ka.total){const i=frameIdx(ka);const b=ka.rows.filter(r=>r[i.breach_level]>0).length;
        if(b&&tone==='good')tone='warn';
        items.push(T('Agent 감내수준 지표')+' '+TC(ka.total,'건')+' ('+T('임계치 초과')+' '+TC(b,'건')+')')}}
    items.push(T('AI리스크 요건 76건 커버리지')+': '+T('반영')+' '+Qa['반영']+' · '+T('부분')+' '+Qa['부분']+' · '+T('미반영')+' '+Qa['미반영']);
    let c2=null;
    if(reg&&reg.shown>=reg.total){const i=frameIdx(reg);const m=new Map();
      reg.rows.forEach(r=>{const k=r[i.domain];m.set(k,(m.get(k)||0)+1)});
      c2=hbars([...m.entries()].map(([k,v])=>({label:k,value:v})).sort((a,b)=>b.value-a.value).slice(0,10),{title:'도메인별 에이전트 수',money:false});
      c2.appendChild(cap('9a','도메인별 에이전트 수','agent_registry'))}
    let c3=null;const MD=dkModel();
    if(MD){c3=el('div','card');c3.appendChild(el('h3',null,'관계 그래프 시뮬레이션 (에이전트 · 도구 · 도메인)'));
      dkGraph(c3,MD);c3.appendChild(cap('9b','관계 그래프 시뮬레이션 (에이전트 · 도구 · 도메인)','agent_registry'))}
    section(9,'AI리스크',tone,items,[[c2,false],[c3,true]],[]);
  }

  /* 10 CRO 액션 + 남은 브리핑. 액션 문장의 긴 대시는 콜론으로 바꿔 개조식으로. */
  const acts=(E.actions||[]).map(t=>t.replace(/\s+\u2014\s+/g,': '));
  if(acts.length||brief.length){
    const sec=section(10,'CRO 액션 (즉시·단기 조치)','warn',brief,[],[]);
    if(acts.length){const ul=el('ul','bul');
      acts.forEach(t=>{const li2=el('li');li2.innerHTML=t;ul.appendChild(li2)});
      sec.appendChild(ul)}
  }
  if(secs.length)secs[0].classList.add('on');

  /* --- 각주: 본문이 인용한 감사원장 수치와 규제 근거 --- */
  if(notes.length){
    const fnb=el('div','footnotes');
    notes.forEach((n,k)=>{const d=rawEl('div');
      d.appendChild(rawEl('span','no',String(k+1)));
      d.appendChild(document.createTextNode(`${n.id} · ${n.label} · ${n.cit}`));
      fnb.appendChild(d)});
    root.appendChild(fnb)}
  root.appendChild(el('div','meta','출처 '+E.source));
  wireExecLinks(root);
}
/* 불릿 차트 한 줄. 실제값 막대 위에 요구·이사회·경영 눈금선을 세운다.
   척도는 그 줄의 최대값(값·눈금 중 큰 것)의 1.15배다. */
function bulletRow(label,value,marks,{fmt,tone,delta,sub,upper=false}={}){
  const row=el('div','bullet');
  const bl=rawEl('span','bl',label);
  if(sub)bl.appendChild(rawEl('small',null,sub));
  row.appendChild(bl);
  const W=300,H=26;
  const s=svgEl(W,H,label);s.style.maxWidth='none';
  const top=Math.max(value,...marks.map(m=>m.v))*1.15||1;
  const x=v=>Math.max(0,Math.min(1,v/top))*W;
  /* 요구선 좌우 구간 띠. 하한 기준은 왼쪽이 위반, 상한(upper) 기준은 오른쪽이 위반. */
  const req=marks.find(m=>m.kind==='req');
  if(req){const xr=x(req.v);
    svgNode(s,'rect',{x:0,y:5,width:xr,height:16,rx:2,
      fill:upper?'var(--good)':'var(--bad)','fill-opacity':0.10});
    svgNode(s,'rect',{x:xr,y:5,width:W-xr,height:16,rx:2,
      fill:upper?'var(--bad)':'var(--good)','fill-opacity':0.10})}
  svgNode(s,'rect',{x:0,y:9,width:W,height:8,rx:2,fill:'var(--chip)'});
  svgNode(s,'rect',{x:0,y:9,width:x(value),height:8,rx:2,
    fill:tone==='bad'?'var(--bad)':tone==='warn'?'var(--warn)':'var(--accent)'});
  marks.forEach(m=>{
    const g=svgNode(s,'g',{});
    g.appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
      m.label+' '+(fmt?fmt(m.v):fmtNum(m.v));
    svgNode(g,'line',{x1:x(m.v),x2:x(m.v),y1:m.kind==='req'?2:6,y2:m.kind==='req'?24:20,
      stroke:'var(--text)','stroke-width':m.kind==='req'?2:1.2,
      'stroke-dasharray':m.kind==='mgmt'?'2 2':m.kind==='board'?'4 2':'none'})});
  row.appendChild(s);
  row.appendChild(rawEl('span','bv '+(tone||''),(fmt?fmt(value):fmtNum(value))+
    (delta?' ('+delta+')':'')));
  return row;
}
/* 폭을 재서 그리는 작은 칸. fluidChart 는 320px 아래로 줄지 않아 표 안의
   스파크 칸에는 맞지 않는다. */
function fluidCell(draw,H,seed){
  const hold=el('div');hold.style.cssText='min-width:0;height:'+H+'px';
  let last=0;
  const run=w=>{w=Math.max(60,Math.round(w));if(w===last)return;last=w;
    hold.textContent='';hold.appendChild(draw(w,H))};
  run(seed||240);
  if(typeof ResizeObserver==='function')
    new ResizeObserver(es=>{const w=es[0]&&es[0].contentRect.width;if(w>0)run(w)})
      .observe(hold);
  return hold;
}
/* KRI 12개월 추이 행. 이름·임계, 추이선, 현재값·방향. 값은 RAF 원장의 스파크
   배열 그대로다. */
function trendCard(title,names,kris){
  const rows=names.map(n=>kris.find(k=>k.name===n))
    .filter(k=>k&&k.spark&&k.spark.length>=3);
  if(!rows.length)return null;
  const c=el('div','card');
  c.appendChild(el('h3',null,title));
  const tones={RED:'bad',AMBER:'warn',WATCH:'accent',GREEN:'good'};
  rows.forEach(k=>{
    const t=tones[k.grade]||'muted';
    const row=el('div','trow');
    const lab=rawEl('span','tl',k.name);
    lab.appendChild(rawEl('small',null,k.threshold_text));
    row.appendChild(lab);
    row.appendChild(fluidCell((W,H)=>{
      const sp=svgEl(W,H,k.name+' 12M');sp.style.maxWidth='none';
      const mx=Math.max(...k.spark),mn=Math.min(...k.spark),sn=(mx-mn)||1;
      const X=i=>4+i*(W-8)/Math.max(k.spark.length-1,1),Y=v=>H-5-((v-mn)/sn)*(H-10);
      const pts=k.spark.map((v,i)=>`${X(i).toFixed(1)},${Y(v).toFixed(1)}`);
      svgNode(sp,'polygon',{points:`${X(0).toFixed(1)},${H-4} `+pts.join(' ')+
        ` ${X(k.spark.length-1).toFixed(1)},${H-4}`,fill:'var(--'+t+')','fill-opacity':0.12});
      svgNode(sp,'polyline',{points:pts.join(' '),fill:'none',stroke:'var(--'+t+')',
        'stroke-width':1.6});
      svgNode(sp,'circle',{cx:X(k.spark.length-1),cy:Y(k.spark[k.spark.length-1]),r:2.8,
        fill:'var(--'+t+')'});
      return sp},34));
    const v=rawEl('span','tv '+(t==='accent'||t==='muted'?'':t),k.actual_text);
    if(k.trend)v.appendChild(rawEl('small','meta '+(eqv(k.trend,'악화')?'bad':'good'),
      '12M '+(eqv(k.trend,'악화')?'↘':'↗')+' '+T(k.trend)));
    row.appendChild(v);
    c.appendChild(row)});
  return c;
}
/* 자본 지도. 왼쪽 자본 스택 세 층이 최종 위험가중자산 허브로 모이고, 허브에서
   오른쪽 구성요소로 갈라진다. 띠 두께는 금액에 비례하고 두 변의 척도는 같다.
   수치는 시뮬레이션 기준값(D.sim, 전부 엔진 산출)에서 온다. */
function capitalSankey(){
  const S=D.sim;
  if(!S||!S.components)return null;
  const left=[['CET1',S.capital.cet1],['AT1',S.capital.at1],['T2',S.capital.t2]]
    .filter(x=>x[1]>0);
  const right=S.components.map(c=>({label:c.label,key:c.key,value:c.value}))
    .filter(x=>x.value>0).sort((a,b)=>b.value-a.value);
  const capTot=left.reduce((a,x)=>a+x[1],0),rwaTot=right.reduce((a,x)=>a+x.value,0);
  const box=fluidChart((W,H)=>{
    const s=svgEl(W,H,'자본 지도');s.style.maxWidth='none';
    const padT=18,padB=14,gap=10,nodeW=14;
    const xL=140,xH=W/2-nodeW/2,xR=W-260;
    const usable=H-padT-padB;
    /* 두 변을 같은 척도로 그리면 자본이 위험가중자산 옆에서 얇은 띠로 보인다.
       그 대비가 곧 자본비율이다. 척도는 오른쪽(큰 쪽) 합계로 잡는다. */
    const k=(usable-gap*(right.length-1))/rwaTot;
    /* 라벨은 노드 가운데에 두되 얇은 노드가 붙어 있으면 아래로 밀어 겹치지
       않게 한다. 노드에서 라벨까지 가는 실선을 그려 짝을 잃지 않는다. */
    const spread=(ys,minGap,lo,hi)=>{const out=ys.slice();
      for(let i=1;i<out.length;i++)if(out[i]<out[i-1]+minGap)out[i]=out[i-1]+minGap;
      const over=out[out.length-1]-hi;if(over>0)for(let i=0;i<out.length;i++)out[i]-=over;
      for(let i=0;i<out.length;i++)if(out[i]<lo)out[i]=lo;return out};
    const drawCol=(items,x0,val,anchor)=>{
      let y=padT+(usable-(items.reduce((a,it)=>a+val(it),0)*k+gap*(items.length-1)))/2;
      const out=[];
      items.forEach(it=>{const h=Math.max(1,val(it)*k);
        svgNode(s,'rect',{x:x0,y,width:nodeW,height:h,fill:'var(--accent)','fill-opacity':0.85});
        out.push({y0:y,y1:y+h,it});y+=h+gap});
      const ly=spread(out.map(n=>(n.y0+n.y1)/2),30,padT+8,H-padB-14);
      out.forEach((n,idx)=>{const it=n.it,cy0=(n.y0+n.y1)/2,ty=ly[idx];
        const lab=anchor==='end'?it[0]:it.label;
        const tx=anchor==='end'?x0-14:x0+nodeW+14;
        svgNode(s,'line',{x1:anchor==='end'?x0-2:x0+nodeW+2,y1:cy0,x2:anchor==='end'?x0-10:x0+nodeW+10,
          y2:ty,stroke:'var(--muted)','stroke-width':0.8});
        svgNode(s,'text',{x:tx,y:ty,'text-anchor':anchor,
          'font-size':11,fill:'var(--text)','font-weight':650},lab);
        svgNode(s,'text',{x:tx,y:ty+12,'text-anchor':anchor,
          'font-size':10,fill:'var(--muted)'},fmtMoney(val(it))+
          (anchor==='start'?' · '+pctv(val(it)/rwaTot,1):''))});
      return out};
    const L=drawCol(left,xL,it=>it[1],'end');
    const R=drawCol(right,xR,it=>it.value,'start');
    /* 허브 */
    const hubH=rwaTot*k,hubY=padT+(usable-hubH)/2;
    svgNode(s,'rect',{x:xH,y:hubY,width:nodeW,height:hubH,fill:'var(--lineage)','fill-opacity':0.9});
    svgNode(s,'text',{x:xH+nodeW/2,y:padT-6,'text-anchor':'middle','font-size':11,
      fill:'var(--text)','font-weight':700},T('최종 위험가중자산')+' '+fmtMoney(S.final_total));
    const capH=capTot*k,capY=hubY+(hubH-capH)/2;
    svgNode(s,'rect',{x:xH,y:capY,width:nodeW,height:capH,fill:'var(--human)'});
    const rib=(x0,ya,yb,x1,yc,yd,col,op)=>{
      const cx=(x0+x1)/2;
      svgNode(s,'path',{d:`M${x0},${ya} C${cx},${ya} ${cx},${yc} ${x1},${yc} L${x1},${yd} `+
        `C${cx},${yd} ${cx},${yb} ${x0},${yb} Z`,fill:col,'fill-opacity':op})};
    let cy=capY;
    L.forEach(n=>{const h=n.y1-n.y0;rib(xL+nodeW,n.y0,n.y1,xH,cy,cy+h,'var(--human)',0.35);cy+=h});
    let ry=hubY;
    R.forEach(n=>{const h=n.y1-n.y0;rib(xH+nodeW,ry,ry+h,xR,n.y0,n.y1,'var(--accent)',0.28);ry+=h});
    svgNode(s,'text',{x:xL+nodeW/2,y:H-2,'text-anchor':'middle','font-size':10,fill:'var(--muted)'},
      T('자본')+' '+fmtMoney(capTot)+' · '+pctv(capTot/rwaTot,2));
    svgNode(s,'text',{x:xR+nodeW/2,y:H-2,'text-anchor':'middle','font-size':10,fill:'var(--muted)'},
      T('구성요소 합')+' '+fmtMoney(rwaTot)+(S.binding?' · '+T('하한 구속'):' · '+T('하한 미구속')));
    return s;
  },{ratio:0.42,minH:320,maxH:420,seed:900,minW:620,title:'자본 지도 (자본 스택 → 최종 위험가중자산 → 구성요소)'});
  const c=el('div','card');c.appendChild(box);
  return c;
}

function reqTrace(root){
  /* 레지스터 셋: v9.6.0 BRD 131건, 기후리스크 요건 72건, AI리스크 요건 76건.
     계약(상태·증빙·비고)이 같아 한 화면이 그린다. 영역 축만 다르다. v9.6.0 은
     접두(AIG·BNK-CRE …), 기후는 장(CLR-06 …), AI 는 행이 가진 장 번호(area)다. */
  const REGS=[['v960',D.req_trace,'v9.6.0 업무요건'],['clr',D.req_trace_clr,'기후리스크 요건'],
    ['air',D.req_trace_air,'AI리스크 요건']];
  const sw=el('div','toolbar'),body=el('div');
  let cur='v960';
  const btns=REGS.map(([k,R,lab])=>{
    const b=el('button','btn'+(k===cur?' primary':''),lab);b.type='button';
    b.appendChild(rawEl('span',null,' '+TC(R.coverage.n,'건')));
    b.onclick=()=>{cur=k;btns.forEach(x=>x.classList.toggle('primary',x===b));
      body.innerHTML='';reqRegister(body,R,k)};
    sw.appendChild(b);return b});
  root.appendChild(sw);root.appendChild(body);
  reqRegister(body,D.req_trace,'v960');
}
function reqRegister(root,R,kind){
  const areaOf=r=>r.area||(kind==='clr'?r.id.slice(0,6):r.id.split('-')[0]);
  const chap={};(R.coverage.chapters||[]).forEach(c=>{chap[(kind==='clr'?'CLR-':'')+c.no]=c.title});

  const c0=el('div','card');
  c0.appendChild(rawEl('h3',null,TP('커버리지',R.coverage.source)));
  const g=el('div','grid');
  [['반영',R.coverage['반영'],'good'],['부분',R.coverage['부분'],'warn'],
   ['미반영',R.coverage['미반영'],'bad'],
   ['검증된 증빙 참조',R.coverage.n_evidence,'']].forEach(([k,v,t])=>{
    const c=el('div','card kpi');
    c.appendChild(el('div','lab',k));
    c.appendChild(el('div','val '+t,String(v)));
    if(!eqv(k,'검증된 증빙 참조'))
      c.appendChild(el('div','sub',(v/R.coverage.n*100).toFixed(0)+'% / '+R.coverage.n+'건'));
    g.appendChild(c)});
  c0.appendChild(g);
  c0.appendChild(meter('반영(부분 포함 안 함)',R.coverage['반영'],R.coverage.n));
  if(R.coverage.sources){
    /* 기후 레지스터는 문서 두 장(개요·상세설계)에서 나온다. 둘 다 지문을 남긴다. */
    R.coverage.sources.forEach(s=>c0.appendChild(rawEl('div','meta',
      s.role+' · '+s.title+' · SHA-256 '+s.sha256.slice(0,16)+'…')));
    c0.appendChild(rawEl('div','meta',T('레지스터는 원문에서 생성한다')+' · '+R.coverage.generator));
    c0.appendChild(rawEl('div','meta',TP(R.coverage.tables_label,TC(R.coverage.n_tables,'장'))+' · '+
      TP('카탈로그 등재',TC(R.coverage.n_tables_registered,'장'))));
  }else
    c0.appendChild(el('div','meta','원문 SHA-256 '+R.coverage.source_sha256.slice(0,16)+
      '… (레지스터는 tools/gen_requirements.py 가 원문에서 생성한다)'));
  root.appendChild(c0);

  const bar=el('div','toolbar');
  const fSt=el('select','sel');
  ['전체 상태','반영','부분','미반영'].forEach(x=>{const o=el('option');
    o.value=eqv(x,'전체 상태')?'':x;o.textContent=x;fSt.appendChild(o)});
  const fPr=el('select','sel');
  const areas=[...new Set(R.rows.map(areaOf))].sort();
  ['전체 영역'].concat(areas)
    .forEach(x=>{const o=el('option');o.value=eqv(x,'전체 영역')?'':x;
      o.textContent=x;fPr.appendChild(o)});
  const q=el('input','input');q.type='text';q.placeholder='ID·제목 검색';
  bar.appendChild(fSt);bar.appendChild(fPr);bar.appendChild(q);
  root.appendChild(bar);

  /* 규정 인덱스. 왼쪽은 요건 영역 트리(영역마다 건수와 상태 분포), 오른쪽은
     영역 × 상태 매트릭스와 요건 표. 영역을 누르면 필터가 그 영역으로 간다. */
  const idx=el('div','regidx');
  const tree=el('div','regtree');
  const right=el('div');
  idx.appendChild(tree);idx.appendChild(right);
  root.appendChild(idx);
  const cntOf=(a,st)=>R.rows.filter(r=>(!a||areaOf(r)===a)&&(!st||r.status===st)).length;
  function drawTree(){
    tree.innerHTML='';
    [['',T('전체 영역')]].concat(areas.map(a=>[a,a])).forEach(([a,lab])=>{
      const b=rawEl('button');b.type='button';
      b.classList.toggle('on',fPr.value===a);
      b.appendChild(rawEl('span',null,chap[a]?(kind==='clr'?a.slice(4):a)+' · '+chap[a]:lab));
      const bad=cntOf(a,'미반영'),part=cntOf(a,'부분');
      b.appendChild(rawEl('span','cnt '+(bad?'bad':part?'warn':'good'),
        cntOf(a,'')+(bad?' · '+T('미반영')+' '+bad:part?' · '+T('부분')+' '+part:'')));
      b.onclick=()=>{fPr.value=a;draw()};
      tree.appendChild(b)});
  }
  const mx=el('div','card');
  mx.appendChild(el('h3',null,'영역 × 상태 매트릭스'));
  const hm=el('div','hm');hm.style.gridTemplateColumns='auto repeat(3,minmax(0,1fr))';
  hm.appendChild(rawEl('span','hh',''));
  ['반영','부분','미반영'].forEach(st=>hm.appendChild(rawEl('span','hh',T(st))));
  areas.forEach(a=>{hm.appendChild(rawEl('span','hr',a));
    ['반영','부분','미반영'].forEach(st=>{const n=cntOf(a,st);
      const cell=rawEl('span','hc',String(n));cell.style.cursor='pointer';
      if(n&&!eqv(st,'반영'))cell.style.background='color-mix(in srgb, var(--'+(eqv(st,'미반영')?'bad':'warn')+') 22%, transparent)';
      cell.onclick=()=>{fPr.value=a;fSt.value=st;draw()};
      hm.appendChild(cell)})});
  mx.appendChild(hm);
  right.appendChild(mx);

  const pane=el('div','card');right.appendChild(pane);
  function draw(){
    drawTree();
    pane.innerHTML='';
    const kw=q.value.trim().toLowerCase();
    const rows=R.rows.filter(r=>
      (!fSt.value||r.status===fSt.value)&&
      (!fPr.value||areaOf(r)===fPr.value)&&
      (!kw||(r.id+' '+r.title).toLowerCase().includes(kw)));
    pane.appendChild(rawEl('h3',null,TP('요건',TC(rows.length,'건'))));
    const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
    ['요건','업권','우선순위','상태','증빙 (검증됨)','비고'].forEach(
      x=>tr.appendChild(el('th',null,x)));
    th.appendChild(tr);t.appendChild(th);
    const tb=el('tbody');
    rows.forEach(r=>{
      const x=el('tr');
      const td0=el('td');td0.appendChild(el('div','mono',r.id));
      td0.appendChild(el('div',null,r.title));x.appendChild(td0);
      x.appendChild(el('td',null,r.sector));
      x.appendChild(el('td',null,r.priority));
      const td3=el('td');td3.appendChild(pill(r.status,
        eqv(r.status,'반영')?'good':eqv(r.status,'부분')?'warn':'bad'));
      x.appendChild(td3);
      const td4=el('td');
      r.evidence.forEach(e=>{
        const s=el('span','pill');s.style.marginRight='4px';
        s.textContent=e.kind+' · '+e.ref;s.title=e.kind;td4.appendChild(s)});
      if(!r.evidence.length)td4.appendChild(el('span','meta','-'));
      x.appendChild(td4);
      /* 비고는 요건 레지스터(req_trace.py)가 원문에서 생성한 값이다. 옮기면
         화면의 문장과 레지스터의 문장이 갈라져 BRD 대조가 끊긴다. */
      x.appendChild(rawEl('td','meta',r.note||''));
      tb.appendChild(x)});
    t.appendChild(tb);w.appendChild(t);pane.appendChild(w);
  }
  fSt.onchange=draw;fPr.onchange=draw;q.addEventListener('input',draw);
  draw();
}

/* ---- 오버레이 (인간 수정) (기록 없는 조정은 재현 불가의 시작이다) ---- */
function overlay(root){
  const f=D.adjustments;
  const c0=el('div','card');
  c0.appendChild(el('h3',null,'수동조정 원장'));
  c0.appendChild(table(f));c0.appendChild(srcMeta(f));
  root.appendChild(c0);

  const c=el('div','card set-overlay');
  c.appendChild(el('h3',null,'새 오버레이 제안'));
  const bar=el('div','toolbar');
  const sel=el('select','sel');
  D.kpis.forEach(k=>{const o=el('option');o.value=k.label;
    o.textContent=k.label+' (현재 '+k.value+')';sel.appendChild(o)});
  const val=el('input','input');val.type='text';val.placeholder='수정값';
  val.style.maxWidth='160px';
  const why=el('input','input');why.type='text';
  why.placeholder='사유 (필수, 데이터 지연·일회성 사건·모형 한계 등)';
  const ev=el('input','input');ev.type='text';
  ev.placeholder='증빙 참조 (필수, 문서번호·티켓)';ev.style.maxWidth='220px';
  bar.appendChild(sel);bar.appendChild(val);bar.appendChild(why);bar.appendChild(ev);
  c.appendChild(bar);
  const gen=el('button','btn primary','오버레이 제안 생성');
  c.appendChild(gen);
  const err=el('div','note bad');err.hidden=true;c.appendChild(err);
  const out=el('pre','mono');out.style.whiteSpace='pre-wrap';c.appendChild(out);
  gen.onclick=()=>{
    err.hidden=true;out.textContent='';
    if(STATE.killed&&eqv(STATE.killScope,'전사')){
      err.textContent='비상정지 중. 제안을 만들지 않는다.';err.hidden=false;return}
    if(!why.value.trim()||!ev.value.trim()){
      err.textContent='사유와 증빙 참조는 필수다.';
      err.hidden=false;return}
    if(!val.value.trim()){err.textContent='수정값이 비어 있다.';err.hidden=false;return}
    const k=D.kpis.find(x=>x.label===sel.value);
    out.textContent=JSON.stringify({
      proposal:'수동조정(오버레이)',asof:D.meta.asof,run_id:D.meta.run_id,
      target:k.label,engine_value:k.value,proposed_value:val.value.trim(),
      reason:why.value.trim(),evidence_ref:ev.value.trim(),
      apply_path:'risk_lib/adjustments.py (ManualAdjustment 등재)',
      procedure:['원장 등재(승인자·만료일 포함)','4-Eyes 승인',
                 '파이프라인 재실행','자체검증(2선)','독립검증(3선) 재요청'],
      note:'화면 값은 바뀌지 않는다.'},null,2);
  };
  root.appendChild(c);
}

/* ---- 코드 마스터 관리. 코드그룹 / 코드 2단 구성 ----
   왼쪽은 코드그룹(코드셋) 목록과 그 속성, 오른쪽은 선택한 그룹의 코드 목록.
   그룹을 고르지 않고 코드만 나열하면 91개 코드셋 428행이 한 표에 섞여
   "어느 그룹의 코드인가"를 사람이 눈으로 세게 된다. */
function codeMasterAdmin(root){
  const f=D.data['rdm_code_master'];
  const i=frameIdx(f);
  STATE.codeOverride=STATE.codeOverride||{};

  /* 그룹 요약 (코드 수·출처 테이블·재정의 여부) */
  const groups={};
  f.rows.forEach(r=>{
    const g=r[i.code_set];
    (groups[g]=groups[g]||{n:0,src:new Set()});
    groups[g].n++;groups[g].src.add(r[i.source_table]);
  });
  const names=Object.keys(groups).sort();
  let sel=names[0];

  const wrap=el('div','split');
  const left=el('div','card set-codegroup');
  const right=el('div','card set-codemaster');
  wrap.appendChild(left);wrap.appendChild(right);
  root.appendChild(wrap);

  function drawGroups(){
    left.innerHTML='';
    left.appendChild(el('h3',null,`코드그룹 ${names.length}종`));
    const q=el('input','input');q.type='search';
    q.placeholder='그룹명 검색 (예: grade · status)';
    left.appendChild(q);
    const list=el('div','list');list.style.marginTop='8px';
    function fill(){
      list.innerHTML='';
      const kw=q.value.trim().toLowerCase();
      names.filter(g=>!kw||g.toLowerCase().includes(kw)).forEach(g=>{
        const b=el('button');
        b.appendChild(document.createTextNode(g));
        const ovr=STATE.codeOverride[g]?' · 재정의됨':'';
        b.appendChild(el('small',null,
          `코드 ${groups[g].n}개 · 출처 ${[...groups[g].src][0]}${ovr}`));
        if(g===sel)b.classList.add('on');
        b.onclick=()=>{sel=g;fill();drawCodes()};
        list.appendChild(b)});
    }
    q.addEventListener('input',fill);fill();
    left.appendChild(list);
    left.appendChild(el('div','meta',
      `총 코드 ${f.total.toLocaleString()}행 (카탈로그 allowed 선언에서 생성)`));
  }

  function currentCodes(){
    const ovr=STATE.codeOverride[sel];
    if(ovr)return [...ovr];
    return f.rows.filter(r=>r[i.code_set]===sel)
      .sort((a,b)=>a[i.sort_order]-b[i.sort_order]).map(r=>r[i.code]);
  }

  function drawCodes(){
    right.innerHTML='';
    right.appendChild(el('h3',null,`코드 (${sel})`));
    right.appendChild(el('div','meta',
      `출처 ${[...groups[sel].src].join(' · ')} · 정렬은 카탈로그 선언 순서를 따른다`));
    const codes=currentCodes();
    const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
    ['순서','코드','이동'].forEach(x=>tr.appendChild(el('th',null,x)));
    th.appendChild(tr);t.appendChild(th);
    const tb=el('tbody');
    codes.forEach((code,k)=>{
      const x=el('tr');
      x.appendChild(el('td','num',String(k)));
      x.appendChild(el('td','mono',code));
      const td=el('td');
      const up=el('button','btn','↑');up.disabled=k===0;
      const dn=el('button','btn','↓');dn.disabled=k===codes.length-1;
      up.onclick=()=>{const c2=[...codes];[c2[k-1],c2[k]]=[c2[k],c2[k-1]];
        STATE.codeOverride[sel]=c2;drawCodes()};
      dn.onclick=()=>{const c2=[...codes];[c2[k+1],c2[k]]=[c2[k],c2[k+1]];
        STATE.codeOverride[sel]=c2;drawCodes()};
      td.appendChild(up);td.appendChild(dn);x.appendChild(td);
      tb.appendChild(x)});
    t.appendChild(tb);w.appendChild(t);right.appendChild(w);

    const acts=el('div','toolbar');
    const apply=el('button','btn primary','세션에 적용');
    const reset=el('button','btn','재정의 지우기');
    const gen=el('button','btn','정본 변경 제안');
    const outBox=el('pre','mono');outBox.style.whiteSpace='pre-wrap';
    apply.onclick=()=>{
      _CODE_ORDER=null;
      const ovr=STATE.codeOverride[sel];
      if(ovr){codeRank('','');_CODE_ORDER[sel]=
        Object.fromEntries(ovr.map((c2,k)=>[c2,k]))}
      repaintAll();};
    reset.onclick=()=>{delete STATE.codeOverride[sel];
      _CODE_ORDER=null;repaintAll();};
    gen.onclick=()=>{
      const ovr=STATE.codeOverride[sel];
      outBox.textContent=JSON.stringify({
        proposal:'코드 마스터 순서 변경',code_set:sel,
        from:f.rows.filter(r=>r[i.code_set]===sel)
          .sort((a,b)=>a[i.sort_order]-b[i.sort_order]).map(r=>r[i.code]),
        to:ovr||'(변경 없음)',
        apply_path:'risk_lib/datamodel/catalog.py (allowed 선언 순서)'},null,2);
    };
    acts.appendChild(apply);acts.appendChild(reset);acts.appendChild(gen);
    right.appendChild(acts);right.appendChild(outBox);
  }
  drawGroups();drawCodes();
}

/* ---- 거시·금융지표 모니터링 ----
   최근값·경보·충격 배수는 payload(D.macro)가 들고 있는 엔진 산출을 그대로
   쓴다. 화면은 고르고 그릴 뿐 다시 집계하지 않는다. */
function macroFmt(v,u){
  if(v===null||v===undefined)return '-';
  if(eqv(u,'원'))return fmtNum(Math.round(v))+'원';
  if(eqv(u,'지수'))return v.toFixed(1);
  if(u==='bp')return v.toFixed(1)+'bp';
  return v.toFixed(2)+u;                 /* % · %p */
}
function macroMonitor(root){
  const M=D.macro;
  if(!M){root.appendChild(el('div','note','거시지표 원장이 payload에 없다'));return}
  root.appendChild(el('div','note',
    '값의 근거는 '+Object.entries(M.basis_mix)
      .map(([k,v])=>k+' '+v.toLocaleString()+'행').join(' · ')+
    '이다. 이 환경은 외부 통계 API 로 나가는 통신이 막혀 있어 실측 피드가 없다. '+
    '출처 코드(한국은행 ECOS 통계표코드 · 통계청 KOSIS 표ID)는 실제 계열을 '+
    '가리키므로, 피드가 열리면 macro_monitor 의 관측치만 교체하면 된다.'));

  const g=el('div','grid');
  [['모니터링 지표',M.latest.length+'종',''],
   ['관측',M.observations.total.toLocaleString()+'행',''],
   ['이탈 경보 (|z| ≥ '+M.z_threshold+')',String(M.alerts.length),
    M.alerts.length?'warn':'good'],
   ['시나리오 연결',
    new Set(M.links.map(x=>x.scenario)).size+'종 · '+M.links.length+'행','']]
  .forEach(([k,v,t])=>{
    const c=el('div','card kpi');c.appendChild(el('div','lab',k));
    c.appendChild(el('div','val '+t,v));g.appendChild(c)});
  root.appendChild(g);

  /* --- 1. 경보 --- */
  const ac=el('div','card');
  ac.appendChild(el('h3',null,'이탈 경보 (최근 관측이 자기 계열의 평소 범위를 벗어난 지표)'));
  if(!M.alerts.length){
    ac.appendChild(el('div','meta','이탈 지표 없음'));
  }else{
    const w=el('div','tw'),t=el('table'),th=el('thead'),htr=el('tr');
    ['지표','부문','관측시점','값','z','움직이는 축'].forEach((x,k)=>
      htr.appendChild(el('th',k===4?'num':null,x)));
    th.appendChild(htr);t.appendChild(th);
    const tb=el('tbody');
    M.alerts.forEach(a=>{
      const r=el('tr');
      r.appendChild(el('td',null,a.name));
      r.appendChild(el('td',null,a.category));
      r.appendChild(el('td','mono',a.period));
      r.appendChild(el('td','mono',macroFmt(a.value,a.unit)));
      const zd=el('td','num');
      zd.appendChild(pill((a.z>0?'+':'')+a.z.toFixed(2),
        Math.abs(a.z)>=2?'bad':'warn'));
      r.appendChild(zd);
      /* 지표명·부문·움직이는 축은 지표 마스터 원장(macro_monitor.py)의 값이다.
         옮기면 화면의 이름과 원장의 이름이 갈라진다. */
      r.appendChild(rawEl('td','meta',a.drives));
      tb.appendChild(r)});
    t.appendChild(tb);w.appendChild(t);ac.appendChild(w);
  }
  root.appendChild(ac);

  /* --- 3. 시계열 (표에서 지표를 눌러도 여기로 온다) --- */
  const sc=el('div','card');
  sc.appendChild(el('h3',null,'계열 추이'));
  const bar=el('div','toolbar');
  const sel=el('select','sel');
  M.latest.forEach(x=>{const o=el('option');o.value=x.indicator_id;
    o.textContent=x.category+' · '+x.name;sel.appendChild(o)});
  bar.appendChild(sel);sc.appendChild(bar);
  const spane=el('div');sc.appendChild(spane);
  const oi=frameIdx(M.observations);
  function drawSeries(){
    spane.innerHTML='';
    const id=sel.value;
    const m=M.latest.find(x=>x.indicator_id===id);
    const rows=M.observations.rows.filter(r=>r[oi.indicator_id]===id);
    if(!m||!rows.length){spane.appendChild(el('div','meta','계열이 없다'));return}
    const labels=rows.map(r=>r[oi.period]);
    spane.appendChild(multiLine(
      [{name:m.name+' ('+m.unit+')',values:rows.map(r=>r[oi.value])}],labels,null));
    spane.appendChild(el('div','meta',
      labels[0]+'~'+labels[labels.length-1]+' '+rows.length+'기 · 주기 '+m.freq+
      ' · 최근값 '+macroFmt(m.value,m.unit)+
      ' · 전년동기대비 '+(m.yoy==null?'-':(m.yoy>=0?'+':'')+(m.yoy*100).toFixed(1)+'%')+
      ' · 출처 '+m.source+' '+m.source_code+' · 근거 '+m.basis+
      ' · 움직이는 축 '+m.drives));
    const al=M.alerts.find(a=>a.indicator_id===id);
    if(al)spane.appendChild(el('div','note',
      '이탈 경보. 최근값이 직전 구간 평균에서 표준편차의 '+al.z.toFixed(2)+
      '배만큼 떨어져 있다.'));
  }
  sel.onchange=drawSeries;

  /* --- 2. 부문별 지표 표 --- */
  const tc=el('div','card');
  tc.appendChild(el('h3',null,'부문별 지표 (최근값)'));
  const byCat=new Map();
  M.latest.forEach(x=>{if(!byCat.has(x.category))byCat.set(x.category,[]);
    byCat.get(x.category).push(x)});
  const tw=el('div','tw'),tt=el('table'),tth=el('thead'),thr=el('tr');
  ['지표','최근값','전년동기대비','관측시점','주기','출처','출처코드','움직이는 축']
    .forEach((x,k)=>thr.appendChild(el('th',(k===1||k===2)?'num':null,x)));
  tth.appendChild(thr);tt.appendChild(tth);
  const ttb=el('tbody');
  byCat.forEach((list,cat)=>{
    const hr=el('tr'),hd=el('td','listsec',cat+' · '+list.length+'종');
    hd.colSpan=8;hr.appendChild(hd);ttb.appendChild(hr);
    list.forEach(x=>{
      const r=el('tr'),nd=el('td');
      /* 표에서 바로 계열을 고른다. select 하나만 두면 표에서 눈에 띈 지표를
         목록에서 다시 찾아야 한다 */
      const b=rawEl('button','chip',x.name);   /* 지표명은 원장 값이다 */
      b.onclick=()=>{sel.value=x.indicator_id;drawSeries();
        sc.scrollIntoView({block:'nearest'})};
      nd.appendChild(b);r.appendChild(nd);
      r.appendChild(el('td','num mono',macroFmt(x.value,x.unit)));
      r.appendChild(el('td','num mono',
        x.yoy==null?'-':(x.yoy>=0?'+':'')+(x.yoy*100).toFixed(1)+'%'));
      r.appendChild(el('td','mono',x.period));
      r.appendChild(el('td',null,x.freq));
      r.appendChild(el('td',null,x.source));
      r.appendChild(el('td','mono',x.source_code));
      r.appendChild(rawEl('td','meta',x.drives));
      ttb.appendChild(r)})});
  tt.appendChild(ttb);tw.appendChild(tt);tc.appendChild(tw);
  /* 수준이 %인 지표(금리·실업률)는 전년동기대비를 %p 차이로 읽기 쉬워, 원장
     yoy 의 정의를 표 밑에 적는다. */
  tc.appendChild(srcMeta(M.observations,'지표 '+M.latest.length+'종의 최근 1행'));
  root.appendChild(tc);
  root.appendChild(sc);
  drawSeries();

  /* --- 4. 시나리오 연결 --- */
  const lc=el('div','card');
  lc.appendChild(el('h3',null,'시나리오 연결 (가정값이 어느 지표에서 나왔나)'));
  const chips=el('div','chips');
  const scens=[...new Set(M.links.map(x=>x.scenario))];
  let scen=scens[scens.length-1];
  scens.forEach(s0=>{const b=rawEl('button','chip',s0);  /* 시나리오명은 원장 값 */
    b.onclick=()=>{scen=s0;drawLinks()};chips.appendChild(b)});
  lc.appendChild(chips);
  const lpane=el('div');lc.appendChild(lpane);
  function drawLinks(){
    [...chips.children].forEach(b=>b.classList.toggle('on',b.textContent===scen));
    lpane.innerHTML='';
    const rows=M.links.filter(x=>x.scenario===scen);
    /* 배수가 원장에 없는 행은 0으로 채우지 않는다. 0으로 채우면 충격이
       없다는 뜻과 배수를 모른다는 뜻이 한 칸에서 섞인다. */
    const moved=rows.filter(x=>x.sigma!=null&&x.sigma!==0)
      .sort((a,b)=>Math.abs(b.sigma)-Math.abs(a.sigma));
    if(moved.length){
      lpane.appendChild(hbars(moved.map(x=>({label:x.name,value:x.sigma,
        sub:macroFmt(x.latest,x.unit)+' → '+macroFmt(x.scenario_value,x.unit)})),
        {title:'충격 배수 (표준편차 단위, 음수는 하락, 양수는 상승)',money:false}));
    }else{
      const unknown=rows.filter(x=>x.sigma==null).length;
      lpane.appendChild(el('div','meta',
        unknown?('배수가 원장에 없는 지표 '+unknown+'종. 값을 채우지 않는다.')
               :'충격 없음. 관측값을 그대로 가정값으로 쓴다.'));
    }
    lpane.appendChild(table({
      columns:['지표','최근 관측','시나리오 가정','충격폭','배수(σ)','움직이는 축'],
      rows:rows.map(x=>[x.name,macroFmt(x.latest,x.unit),
        macroFmt(x.scenario_value,x.unit),
        (x.shock>0?'+':'')+macroFmt(x.shock,x.unit),
        x.sigma==null?'-':(x.sigma>0?'+':'')+x.sigma.toFixed(1),x.drives]),
      total:rows.length,shown:rows.length},{numeric:false}));
  }
  drawLinks();
  root.appendChild(lc);

  /* 지표 정의 마스터. 수기입력 원장이므로 승인란과 근거 판정이 보여야 한다. */
  if(M.master){
    const f=M.master,i=frameIdx(f);
    const mc=el('div','card');
    mc.appendChild(el('h3',null,'지표 정의 마스터 (승인·근거)'));
    const rows=f.rows.map(r=>[r[i.indicator_id],r[i.name],r[i.category],
      r[i.source],r[i.source_code],r[i.unit],r[i.freq],r[i.drives],
      r[i.input_source],r[i.entered_by]||'-',r[i.approved_by]||'(미승인)',
      r[i.approved_on]||'-',r[i.evidence_status]]);
    const AP=10;
    mc.appendChild(table({columns:['지표','명칭','부문','출처','출처 코드',
      '단위','주기','움직이는 축','입력출처','입력자','승인자','승인일','근거'],
      rows:rows,total:rows.length,shown:rows.length},
      {numeric:false,rowClass:r=>r[AP]==='(미승인)'?'warn':null}));
    mc.appendChild(srcMeta(f));
    root.appendChild(mc)}
}

/* ---- 역스트레스 ---- */
function reverseStress(root){
  const r=D.reverse_stress;
  const g=el('div','grid');
  [['대상 지표',r.metric.toUpperCase()+' 비율',''],
   ['임계 비율',(r.target_ratio*100).toFixed(2)+'%',''],
   ['현행 비율',(r.base_ratio*100).toFixed(2)+'%','good'],
   ['임계 심도',r.critical_severity.toFixed(3),r.resilient?'good':'warn'],
   ['파열점 비율',(r.ratio_at_break*100).toFixed(3)+'%','warn'],
   ['함의 GDP 충격',(r.implied_gdp_shock*100).toFixed(2)+'%','bad'],
  ].forEach(([k,v,t])=>{
    const c=el('div','card kpi');
    c.appendChild(el('div','lab',k));
    c.appendChild(el('div','val '+t,String(v)));
    g.appendChild(c)});
  root.appendChild(g);
  const sm=el('div','card');
  sm.appendChild(el('h3',null,'임계 심도 (심각=1.0 기준)'));
  sm.appendChild(severityMeter(r));
  root.appendChild(sm);
  const tl=timelineLanes({title:'시간축 · 자본 경로 위의 임계 심도'});
  if(tl)root.appendChild(tl);
  const c=el('div','card');
  c.appendChild(el('h3',null,'파열점의 산출 상태'));
  c.appendChild(table({columns:['항목','값'],rows:[
    ['수렴 여부',r.converged?'수렴':'미수렴'],
    ['현행이 이미 임계 이하인가',r.resilient===false&&r.base_ratio>r.target_ratio?'아니오':'검토'],
    ['파열점 위험가중자산',fmtMoney(r.rwa_at_break)],
    ['파열점 기대신용손실',fmtMoney(r.ecl_at_break)],
    ['함의 LGD 가산',(r.implied_lgd_addon*100).toFixed(2)+'%p'],
  ],total:5,shown:5},{numeric:false}));
  root.appendChild(c);
}

/* ---- 코드 매핑 (계정·상품 × 리스크 대상·특성 (공통=RDM, 그 외=각 스키마)) */
function codeScope(root){
  const bar=el('div','toolbar');
  const mode=el('select','sel');
  [['account','계정코드'],['product','상품코드']].forEach(([v,t])=>{
    const o=el('option');o.value=v;o.textContent=t;mode.appendChild(o)});
  bar.appendChild(mode);root.appendChild(bar);
  const pane=el('div');root.appendChild(pane);
  const yn=v=>pill(v?'대상':'제외', v?'good':undefined);
  function draw(){
    pane.innerHTML='';
    if(mode.value==='account'){
      const am=D.data['rdm_account_master'],ai=frameIdx(am);
      const cr=D.data['crm_code_scope'],ci=frameIdx(cr);
      const al=D.data['alm_code_scope'],li=frameIdx(al);
      const crBy={};cr.rows.forEach(r=>{crBy[r[ci.account_code]]=r});
      const alBy={};al.rows.forEach(r=>{alBy[r[li.account_code]]=r});
      const c=el('div','card');
      c.appendChild(el('h3',null,'계정코드 × 리스크 대상·엔진 연계 매트릭스'));
      const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
      ['계정','명칭','신용','자산군·접근법','위험가중',
       '신용환산(CCF)','모집단 실측','금리','유동성','LCR 분류·적용률']
        .forEach(x=>tr.appendChild(el('th',null,x)));
      th.appendChild(tr);t.appendChild(th);
      const tb=el('tbody');
      am.rows.forEach(r=>{
        const code=r[ai.account_code];
        const c2=crBy[code],l2=alBy[code];
        const x=el('tr');
        x.appendChild(el('td','mono',code));
        x.appendChild(el('td',null,r[ai.account_name]));
        const td0=el('td');td0.appendChild(yn(!!(c2&&c2[ci.in_scope])));x.appendChild(td0);
        x.appendChild(rawEl('td','meta',c2&&c2[ci.asset_class]!=='-'
          ?c2[ci.asset_class]+' · '+c2[ci.approach]:'-'));
        x.appendChild(rawEl('td','meta',c2?c2[ci.rw_range]:'-'));
        x.appendChild(rawEl('td','meta',c2&&c2[ci.ccf_type]!=='-'
          ?c2[ci.ccf_type]+' · '+(c2[ci.ccf_rate]*100).toFixed(0)+'%':'-'));
        x.appendChild(rawEl('td','meta',c2&&c2[ci.n_exposures]
          ?TC(c2[ci.n_exposures],'건')+' · '+fmtMoney(c2[ci.ead_total]):'-'));
        [[l2&&l2[li.irrbb_scope]],[l2&&l2[li.liquidity_scope]]]
          .forEach(([v])=>{const td=el('td');td.appendChild(yn(!!v));x.appendChild(td)});
        x.appendChild(rawEl('td','meta',l2&&l2[li.lcr_category]!=='-'
          ?l2[li.lcr_category]+(l2[li.lcr_factor]!=null
            ?' · '+(l2[li.lcr_factor]*100).toFixed(0)+'%':''):'-'));
        tb.appendChild(x)});
      t.appendChild(tb);w.appendChild(t);c.appendChild(w);
      c.appendChild(srcMeta(am,'대상여부: crm_code_scope · alm_code_scope (규칙 파생)'));
      pane.appendChild(c);
    } else {
      const pm=D.data['rdm_product_master'],pi=frameIdx(pm);
      const mk=D.data['mkt_code_scope'],mi=frameIdx(mk);
      const op=D.data['opr_code_scope'],oi=frameIdx(op);
      const mkBy={};mk.rows.forEach(r=>{mkBy[r[mi.product_code]]=r});
      const opBy={};op.rows.forEach(r=>{opBy[r[oi.product_code]]=r});
      const c=el('div','card');
      c.appendChild(el('h3',null,'상품코드 × 리스크 대상 매트릭스'));
      const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
      ['상품','명칭','북','시장','FRTB 위험군','거래 실측','운영',
       '손실사건 매핑·실측','산출방법']
        .forEach(x=>tr.appendChild(el('th',null,x)));
      th.appendChild(tr);t.appendChild(th);
      const tb=el('tbody');
      pm.rows.forEach(r=>{
        const code=r[pi.product_code];
        const m2=mkBy[code],o2=opBy[code];
        const x=el('tr');
        x.appendChild(el('td','mono',code));
        x.appendChild(el('td',null,r[pi.product_name]));
        x.appendChild(el('td',null,r[pi.book]));
        const td0=el('td');td0.appendChild(yn(!!(m2&&m2[mi.in_scope])));x.appendChild(td0);
        x.appendChild(rawEl('td','meta',m2?m2[mi.frtb_class]:'-'));
        x.appendChild(rawEl('td','meta',m2&&m2[mi.n_trades]
          ?m2[mi.trade_kind]+' · '+TC(m2[mi.n_trades],'건'):'-'));
        const td1=el('td');td1.appendChild(yn(!!(o2&&o2[oi.in_scope])));x.appendChild(td1);
        x.appendChild(rawEl('td','meta',o2
          ?o2[oi.event_mapping]+' · '+TC(o2[oi.n_events],'건'):'-'));
        x.appendChild(rawEl('td','meta',o2?o2[oi.capital_method]:'-'));
        tb.appendChild(x)});
      t.appendChild(tb);w.appendChild(t);c.appendChild(w);
      c.appendChild(srcMeta(pm,'대상여부: mkt_code_scope · opr_code_scope (규칙 파생)'));
      pane.appendChild(c);
    }
    /* 예외 제안 */
    const c3=el('div','card set-codescope');
    c3.appendChild(el('h3',null,'대상여부 예외 제안'));
    const b2=el('div','toolbar');
    const code=el('input','input');code.type='text';code.placeholder='코드 (예: 1340 / P-CRD)';
    code.style.maxWidth='170px';
    const risk=el('select','sel');
    ['신용','시장','운영','금리(IRRBB)','유동성'].forEach(x=>{
      const o=el('option');o.value=x;o.textContent=x;risk.appendChild(o)});
    const to=el('select','sel');
    [['true','대상 포함'],['false','대상 제외']].forEach(([v,t2])=>{
      const o=el('option');o.value=v;o.textContent=t2;to.appendChild(o)});
    const why=el('input','input');why.type='text';why.placeholder='사유 (필수)';
    b2.appendChild(code);b2.appendChild(risk);b2.appendChild(to);b2.appendChild(why);
    c3.appendChild(b2);
    const gen=el('button','btn primary','예외 제안 생성');c3.appendChild(gen);
    const err=el('div','note bad');err.hidden=true;c3.appendChild(err);
    const out=el('pre','mono');out.style.whiteSpace='pre-wrap';c3.appendChild(out);
    gen.onclick=()=>{
      err.hidden=true;out.textContent='';
      if(!code.value.trim()||!why.value.trim()){
        err.textContent='코드와 사유는 필수다.';err.hidden=false;return}
      out.textContent=JSON.stringify({
        proposal:'코드 대상여부 예외',code:code.value.trim(),
        risk:risk.value,to_in_scope:to.value==='true',reason:why.value.trim(),
        apply_path:'risk_lib/datamodel/code_scope.py (규칙 또는 예외 등재)',
        procedure:['규칙·예외 반영','파이프라인 재실행','자체검증(2선)',
                   '독립검증(3선) 재요청']},null,2);
    };
    pane.appendChild(c3);
  }
  mode.onchange=draw;draw();
}

/* ---- 화면 요약. 조회 순간의 데이터에서 규칙으로 뽑는 한 줄 ----
   외부 LLM 호출은 하지 않는다(폐쇄망·CSP 차단·재현성). 같은 데이터면 같은
   문장이 나온다. 요약도 산출물이므로 결정론이어야 한다. */
function cockpitInsights(){
  const out=[];
  try{
    /* 완충자본 미달은 콕핏에서 제일 먼저 읽혀야 한다. 배당·성과급이 제한되는
       상태다. 판정은 KPI 원장에서 그대로 가져온다(별계산 금지). */
    const cap=D.kpis[0];
    if(cap&&cap.tone==='bad')
      out.push({t:`${cap.label} ${cap.value} (${cap.sub})`,tone:'bad'});
    const sev=D.kpis.find(k=>hasv(k.label,'위기상황'));
    if(sev&&sev.tone==='warn')out.push({t:`위기 ${sev.label.replace(' CET1 저점','')} 저점 ${sev.value} (요구비율 침범, 자본계획·회복계획 연계 대상)`,tone:'bad'});
    const rv=D.reverse_stress;
    if(rv&&rv.critical_severity<1)out.push({t:`역스트레스 임계 심도 ${rv.critical_severity.toFixed(2)} (심각(1.0)보다 약한 충격에 임계 붕괴)`,tone:'bad'});
    const lm=D.limits,li=frameIdx(lm);
    const br=lm.rows.filter(r=>limitBreached(r[li.severity]));
    if(br.length){
      /* 최고 소진율과 한도명은 **같은 행**에서 뽑는다. 원장은 소진율 순이
         아니라서 br[0] 이름에 전체 최대값을 붙이면 엉뚱한 한도가 115%
         소진된 것으로 오독된다. */
      const top=lm.rows.reduce((a,b)=>b[li.utilisation]>a[li.utilisation]?b:a);
      out.push({t:`한도 위반 ${br.length}건. 최고 소진 ${(top[li.utilisation]*100).toFixed(0)}% (${top[li.limit]} · ${top[li.bucket]})`,tone:'bad'});
    }
    const ex=D.data['gov_exception_action'];
    if(ex){const xi=frameIdx(ex);
      const grave=ex.rows.filter(r=>eqv(r[xi.severity],'중대')).length;
      if(grave)out.push({t:`미해소 예외 ${ex.total}건 중 중대 ${grave}건 (예외·조치 화면에서 기한 추적)`,tone:'warn'})}
    const ipv=D.data['mkt_ipv'];
    if(ipv){const ii=frameIdx(ipv);
      const old=ipv.rows.filter(r=>r[ii.is_break]&&r[ii.days_open]>=5).length;
      if(old)out.push({t:`가격검증 미해소 5일 초과 ${old}건 (상위보고 대상)`,tone:'warn'})}
    const v=D.validation,vi=frameIdx(v);
    if(!v.rows.some(r=>r[vi.status]==='FAIL'))
      out.push({t:`자체검증 ${v.rows.length}건 FAIL 0 · 서식 대사 ${D.form_checks.total.toLocaleString()}건 실패 0 (3선 게이트 ${D.independent.status})`,tone:'good'});
  }catch(e){}
  return out;
}
const SUMMARIES={
  '콕핏':()=>cockpitInsights()[0],
  /* 요약은 화면 본문과 같은 프레임(전량)을 세야 한다. D.limits 는 90% 이상만
     담은 위반 보고서라, 그걸 세면 "한도 4건" 이 25행 원장 위에 붙는다. */
  '한도관리':()=>{const f=D.limits_full||D.limits,i=frameIdx(f);
    const br=f.rows.filter(r=>limitBreached(r[i.severity])).length;
    const wr=f.rows.filter(r=>r[i.severity]==='WARN').length;
    return br?{t:`한도 ${f.total}건 중 위반 ${br} · 경보 ${wr}`,tone:'bad'}
      :{t:`한도 ${f.total}건 (위반 없음 · 경보 ${wr}건)`,tone:wr?'warn':'good'}},
  '역스트레스':()=>{const r=D.reverse_stress;
    return {t:`임계 심도 ${r.critical_severity.toFixed(2)}에서 ${r.metric.toUpperCase()} ${(r.target_ratio*100).toFixed(0)}% 붕괴 (함의 GDP ${(r.implied_gdp_shock*100).toFixed(1)}%)`,
      tone:r.critical_severity<1?'bad':'good'}},
  '오버레이':()=>{const f=D.adjustments,i=frameIdx(f);
    const pend=f.rows.filter(r=>r[i.status]!=='approved').length;
    return {t:`수동조정 ${f.total}건 (미승인 ${pend}건 · 전 건 사유·증빙·만료 보유)`,
      tone:pend?'warn':'good'}},
  '예외·조치':()=>{const f=D.data['gov_exception_action'],i=frameIdx(f);
    const g=f.rows.filter(r=>eqv(r[i.severity],'중대')).length;
    return {t:`예외 ${f.total}건 (중대 ${g}). 자동상계 금지, 종결은 사람 승인 후`,
      tone:g?'warn':'good'}},
  '백테스팅':()=>{const f=D.data['mkt_backtest_exception'],i=frameIdx(f);
    const n=f.rows.filter(r=>r[i.exception]).length;
    return {t:`관측 ${f.rows.length}일 중 예외 ${n}건 (${n<=4?'녹색':'주의'} 구간)`,
      tone:n<=4?'good':'warn'}},
  /* ALM 여섯 화면의 요약은 ALM 구간에서 붙인다(ALM_SUMMARIES). 요약도 원장
     컬럼에서만 나와야 하므로 화면 코드와 같은 자리에 둔다. */
  '모형 인벤토리':()=>{const f=D.data['crm_model'];if(!f)return null;
    const i=frameIdx(f);
    const dom=new Set(f.rows.map(r=>r[i.domain])).size;
    const over=f.rows.filter(r=>r[i.is_overdue]).length;
    return {t:`모형 ${f.total}건 · 도메인 ${dom}종 (검증 기한 초과 ${over}건)`,
      tone:over?'bad':'good'}},
  '검증 일정':()=>{const f=D.data['crm_model'];if(!f)return null;
    const i=frameIdx(f);
    const nxt=f.rows.slice().sort((a,b)=>String(a[i.next_due]).localeCompare(String(b[i.next_due])))[0];
    return {t:`가장 이른 차기 기한 ${nxt[i.next_due]} (${nxt[i.model_id]})`,tone:'warn'}},
  '변별력·안정성':()=>{const f=D.data['crm_performance'];if(!f)return null;
    const i=frameIdx(f);
    const low=f.rows.filter(r=>(r[i.gini]||0)<0.4).length;
    return {t:`성능 ${f.total}건 (Gini 양호기준(40%) 미달 ${low}건)`,
      tone:low?'warn':'good'}},
  '등급 보정':()=>{const f=D.data['crm_pd_calibration'];if(!f)return null;
    const i=frameIdx(f);
    const bad=f.rows.filter(r=>!r[i.within_tolerance]).length;
    return {t:`등급 ${f.total}건 중 허용범위 밖 ${bad}건 (O/E 괴리가 기준을 넘은 등급은 재보정 대상)`,
      tone:bad?'warn':'good'}},
  '모형리스크':()=>({t:'Tier 1 은 연 1회 독립검증·챌린저 모형 유지 (검증 주기는 등급이 정한다)',tone:'good'}),
  /* 이 원장은 "등급 유지" 와 "부도(D) 전이" 만 만든다. 등급 간 상·하향은
     관측 구조상 존재할 수 없다. 상향 0건을 발견처럼 적으면 재등급을 측정해
     보니 없더라는 뜻이 되어 읽는 사람을 속인다. 있는 것만 말한다. */
  '등급 전이':()=>{const f=D.data['crm_rating_migration'];if(!f)return null;
    const i=frameIdx(f);
    const seg=new Set(f.rows.map(r=>r[i.segment])).size;
    const dflt=f.rows.filter(r=>r[i.to_grade]==='D');
    const mx=dflt.reduce((a,r)=>(r[i.share]||0)>(a?a[i.share]||0:0)?r:a,null);
    return {t:mx
      ? `세그먼트 ${seg}종 · 전이 ${f.total}쌍 (등급 유지 대 부도). 최대 부도전이 ${mx[i.segment]} ${mx[i.from_grade]}→D ${((mx[i.share]||0)*100).toFixed(1)}%`
      : `세그먼트 ${seg}종 · 전이 ${f.total}쌍 (관측 부도전이 없음)`,
      tone:mx&&(mx[i.share]||0)>=0.1?'warn':'good'}},
  '집합투자증권':()=>{const f=D.data['rwa_fund_result'];if(!f)return null;
    const i=frameIdx(f);const m={};
    f.rows.forEach(r=>{m[r[i.adopted_method]]=(m[r[i.adopted_method]]||0)+1});
    return {t:`펀드 ${f.total}건 (채택 ${Object.entries(m).map(([k,v])=>k+' '+v).join(' · ')} · 정보 부족은 1250% fallback)`,tone:'good'}},
  '유동화':()=>{const f=D.data['rwa_sec_result'];if(!f)return null;
    const i=frameIdx(f);
    const fl=f.rows.filter(r=>r[i.floor_applied]).length;
    return {t:`트렌치 ${f.total}건. 하한 적용 ${fl}건 (15%, STC 선순위 10%), 계층 IRBA→ERBA→SA`,tone:'good'}},
  '파생상품':()=>{const f=D.data['rdm_derivative_master'];if(!f)return null;
    const i=frameIdx(f);
    const n=f.rows.reduce((a,r)=>a+(r[i.notional]||0),0);
    return {t:`거래 ${f.total}건 · 명목 ${fmtMoney(n)} (SA-CCR 은 기존 엔진(α=1.4) 재사용)`,tone:'good'}},
  '집계 원장':()=>{const f=D.data['agg_credit_exposure'];if(!f)return null;
    const i=frameIdx(f);
    const e=f.rows.reduce((a,r)=>a+(r[i.ead]||0),0);
    return {t:`신용 축 집계 ${f.total}행 · EAD ${fmtMoney(e)} (도메인마다 축이 다르다)`,tone:'good'}},
  '거시지표 모니터링':()=>{const M=D.macro;if(!M)return null;
    const n=M.alerts.length;
    return {t:`지표 ${M.latest.length}종 · 관측 ${M.observations.total}행 (이탈 ${n}건)`+
      (n?` (최대 ${M.alerts[0].name} z ${M.alerts[0].z.toFixed(2)})`:'')+
      ` · 근거 `+Object.entries(M.basis_mix).map(([k,v])=>k+' '+v+'행').join(' · '),
      tone:n?'warn':'good'}},
  '산출 방법론':()=>({t:'원장에 세 방법 결과가 다 있다. 방법 변경 영향을 재계산 없이 본다. 적용은 재실행·검증 두 층',tone:'warn'}),
  '코드 매핑':()=>{const cr=D.data['crm_code_scope'],i=frameIdx(cr);
    const n=cr.rows.filter(r=>r[i.in_scope]).length;
    return {t:`계정 ${cr.total}종 중 신용 대상 ${n} (대상여부는 규칙 파생, 예외는 제안으로만)`,tone:'good'}},
  '시뮬레이션':()=>({t:'설명용 산술 (승인·제출값 아님. 실제 영향은 재실행·검증으로만 확정된다)',tone:'warn'}),
  '상업성':()=>{const q=D.commercial.quotes,i=frameIdx(q);
    const best=q.rows.reduce((a,r)=>r[i.payback_years]<a[i.payback_years]?r:a,q.rows[0]);
    return {t:`회수기간 최단 ${best[i.name]} ${best[i.payback_years]}년 (전 수치 가정 원장 파생·이중계상 검증 통과)`,tone:'good'}},
  'AI 리스크 개요':()=>{const reg=D.data['agent_registry'],ks=D.data['agent_killswitch'],Q=D.req_trace_air.coverage;if(!reg)return null;
    const i=frameIdx(reg),w=reg.rows.filter(r=>r[i.write_allowed]===true).length;
    return {t:`에이전트 ${reg.total}건 · 운영 반영 권한 ${w}건 · 비상정지 ${ks?ks.total:0}건 · 요건 76건 중 반영 ${Q['반영']} · 부분 ${Q['부분']} · 미반영 ${Q['미반영']} (언어모형 미호출, 엔티티 테이블 43장 미등재)`,tone:w?'bad':'warn'}},
  'Agent 위험도 등급':()=>{const ta=aiFull('aig_tier_assessment'),cs=agtCounted();if(!ta||!cs)return null;
    const i=frameIdx(ta),op=ta.rows.filter(r=>eqv(r[i.stage],'운영')&&cs.has(String(r[i.unit_id])));
    const n=t=>op.filter(r=>eqv(r[i.residual_tier],t)).length;
    return {t:`운영 Agent ${op.length}건 가운데 고 등급 ${n('고')}건, 미확정 ${n('미확정')}건 (예시 설정값, 기관 승인 전)`,
      tone:n('미확정')?'warn':'good'}},
  'Agent 위험 관리':()=>{const ap=aiFull('aig_risk_appetite');if(!ap)return null;
    const i=frameIdx(ap),b=ap.rows.filter(r=>r[i.breach_level]>0).length,u=ap.rows.filter(r=>eqv(r[i.status],'미설정')).length;
    return {t:`감내수준 지표 ${ap.total}건 가운데 임계치 초과 ${b}건, 미설정 ${u}건 (예시 설정값, 기관 승인 전)`,tone:b?'warn':'good'}},
  '실행 통제 연계':()=>{const lk=aiFull('aig_control_link');if(!lk)return null;
    const i=frameIdx(lk),k=lk.rows.filter(r=>eqv(r[i.state],'발동')).length;
    return {t:`연결 ${lk.total}건, 차단장치 조건 발동 ${k}건 (T2 한도 소진율, T10 감내수준 초과)`,tone:k?'warn':'good'}},
  '기후 개요':()=>{const C=D.climate;if(!C)return null;
    const K=C.capital,w=C.transition.find(l=>l.scenario===C.worst_transition);
    return {t:`전환 최대 ECL 상승 ${fmtMoney(w.uplift)} (${clrLegLabel(w)}) · NGFS 최저 CET1 ${pctv(K.worst.cet1_ratio,2)} (${clrName(K.worst.scenario)} ${K.worst.year}, 요구 ${pctv(K.required_cet1,1)}) · 부문 계수 수준, clr_* 원장 없음`,
      tone:K.worst.cet1_ratio<K.required_cet1?'bad':'warn'}},
  '기후 자본 경로':()=>{const C=D.climate;if(!C)return null;const K=C.capital;
    return {t:`3시나리오 × ${K.horizon.length}시점 · 최저 ${pctv(K.worst.cet1_ratio,2)} (${clrName(K.worst.scenario)} ${K.worst.year}) · 기준 ${pctv(K.base_cet1,2)} · 요구 ${pctv(K.required_cet1,2)}`,
      tone:K.worst.cet1_ratio<K.required_cet1?'bad':'good'}},
  '금융배출량':()=>{const S=feSummary();if(!S||!S.m.FE_S12)return null;const m=S.m,n=k=>fmtNum(Math.round(m[k].v));
    return {t:`Scope 1+2 ${n('FE_S12')} tCO2e, Scope 3 ${n('FE_S3')} tCO2e, 산출 포함 비율 ${pctv(m.COV_TOTAL.v,1)}, 품질 점수 ${m.DQ_S12.v.toFixed(2)} (합성 자료, 예시 설정값, 기관 승인 전)`,tone:'warn'}},
  '기후 공시':()=>{const ap=aiFull('disc_climate_applicability');if(!ap||!ap.total)return null;
    const i=frameIdx(ap),r=ap.rows.find(x=>x[i.is_cohort]===true);
    if(!r)return {t:String(ap.rows[0][i.determination]),tone:'good'};
    return {t:`적용 단계 ${r[i.phase]}, 최초 공시 ${r[i.first_disclosure_year]}년, Scope 3 최초 공시 ${r[i.scope3_disclosure_year]}년 (법 개정 전제, 규모는 대용값)`,tone:'warn'}},
  '요건 추적':()=>{const c=D.req_trace.coverage;
    const k=D.req_trace_clr.coverage,a=D.req_trace_air.coverage;
    return {t:`131건 중 반영 ${c['반영']} · 부분 ${c['부분']} · 미반영 ${c['미반영']} (증빙 ${c.n_evidence}건 전부 기계 검증) · 기후 ${k.n}건 중 부분 ${k['부분']} · 미반영 ${k['미반영']} · AI ${a.n}건 중 반영 ${a['반영']} · 부분 ${a['부분']} · 미반영 ${a['미반영']}`,tone:'good'}},
  '감독보고':()=>({t:`서식 ${D.forms.length}장 · 검증 ${D.form_checks.total.toLocaleString()}건 실패 ${D.forms.reduce((a,f)=>a+f.n_failed,0)} (편제·라인·인용 기준선 고정)`,tone:'good'}),
  '검증':()=>({t:`2선 ${D.independent.self_validation} · 3선 게이트 ${D.independent.status} (게이트는 fail-closed)`,
    tone:eqv(D.independent.status,'적합')?'good':'warn'}),
};
function insertSummary(label,section){
  const f=SUMMARIES[label];
  if(!f)return;
  let sm=null;try{sm=f()}catch(e){return}
  if(!sm)return;
  const d=el('div','aisum '+(sm.tone||''));
  d.appendChild(el('span','aisum-tag','요약'));
  d.appendChild(el('span',null,sm.t));
  d.title='규칙 기반 자동 분석. 같은 데이터면 같은 문장이 나오는 결정론이며, 폐쇄망이라 외부 LLM 을 호출하지 않는다';
  const h2=section.querySelector('h2');
  h2?h2.after(d):section.prepend(d);
}
/* 화면 설명문 접기. 제목 아래 설명 문단(lead)은 화면을 열 때마다 같은 말이라 제목 옆 물음표에
   접어 두고, 마우스를 올리거나 초점을 주거나 누르면 펼친다. note 는 접지 않는다: 검사 결과·대용 데이터
   안내·합성데이터 고지(reviewNotice)처럼 판정과 함께 읽어야 하는 문구라 화면에 그대로 둔다. */
function helpTips(s){
  const h2=s.querySelector(':scope>h2');
  if(!h2)return;
  const take=[...s.children].filter(c=>c.matches('p.lead'));
  if(!take.length)return;
  const w=rawEl('span','htipw'),b=rawEl('button','htip','?'),pos=rawEl('div','tippos'),box=rawEl('div','tipbox');
  b.type='button';b.setAttribute('aria-label',T('설명 보기'));b.setAttribute('aria-expanded','false');
  box.id=s.id+'-tip';box.setAttribute('role','tooltip');b.setAttribute('aria-describedby',box.id);
  take.forEach(c=>box.appendChild(c));
  /* 물음표가 오른쪽 끝에 있으면 상자를 왼쪽으로 당겨 화면 안에 둔다 */
  const place=()=>{w.classList.remove('shut');
    const r=b.getBoundingClientRect(),W=box.getBoundingClientRect().width||Math.min(560,innerWidth-32);
    pos.style.left=Math.min(0,innerWidth-16-W-r.left)+'px'};
  w.addEventListener('mouseenter',place);
  w.addEventListener('focusin',place);
  b.onclick=e=>{e.stopPropagation();const on=!w.classList.contains('open');
    w.classList.toggle('open',on);b.setAttribute('aria-expanded',String(on));if(on)place()};
  pos.appendChild(box);w.append(b,pos);h2.appendChild(w);
}
/* 펼친 설명은 바깥을 누르면 닫히고, Esc 는 마우스·초점이 머문 채로도 닫는다 */
document.addEventListener('click',e=>{document.querySelectorAll('.htipw.open').forEach(w=>{
  if(!w.contains(e.target)){w.classList.remove('open');w.firstChild.setAttribute('aria-expanded','false')}})});
document.addEventListener('keydown',e=>{if(e.key!=='Escape')return;
  document.querySelectorAll('.htipw').forEach(w=>{if(w.classList.contains('open')||w.matches(':hover,:focus-within')){
    w.classList.remove('open');w.classList.add('shut');w.firstChild.setAttribute('aria-expanded','false')}})});

/* ══════════════ ALM 화면 (시작) ═══════════════════════════════════════════
   금리리스크(IRRBB) · 현금흐름 원장 · 유동성 사다리 · LCR/NSFR 상세 ·
   생존기간 · 계수 원장. 여섯 화면.

   이 구간에는 수치 리터럴을 두지 않는다. 충격폭·계수·상한·버킷 경계·유출률은
   전부 원장 컬럼에서 읽는다. 화면에 적어 두면 원장이 바뀌어도 화면은 옛 값을
   말하고, 그 어긋남은 감사에서 가장 늦게 발견된다.

   근거가 미확인인 값은 숨기지 않는다. 특히 금리충격폭은 원화 계정이 비어
   있어 USD 계정을 대용하고 있으므로, 그 사실을 화면 위쪽에 적는다. 감독당국이
   화면만 보고 원화 계정 산출로 읽는 것이 이 화면이 낼 수 있는 최악의 결과다.
   (tests/test_ui_alm.py 가 이 구간을 스캔해 고정한다) */

function almF(n){return D.data[n]||null}

/* 연결 원장. 화면이 읽는 원장과 실린 행수를 화면 안에 적는다. 표본으로
   그린 그림은 모집단으로 읽히므로 잘림 여부를 같이 남긴다. */
function almSources(names,note){
  const c=el('div','card');
  c.appendChild(el('h3',null,'연결 원장 (이 화면의 모든 수치가 나오는 곳)'));
  const cols=['원장','명칭','입도','모집단','화면 탑재'];
  const POP=cols.indexOf('모집단');
  const rows=names.map(n=>{
    const f=almF(n),m=D.catalog.find(x=>x.name===n);
    return [n,m?m.korean:'-',m?m.grain:'-',
            f?f.total.toLocaleString()+'행':'미탑재',
            f?(f.shown>=f.total?'전량':'표본 '+f.shown.toLocaleString()+'행'):'-']});
  c.appendChild(table({columns:cols,rows:rows,
    total:rows.length,shown:rows.length},
    {numeric:false,rowClass:r=>eqv(r[POP],'미탑재')?'bad':null}));
  if(note)c.appendChild(el('div','note',note));
  return c;
}
/* 원장이 없으면 빈 화면을 그리지 않는다. 빈 화면은 해당 사항이 없는 것으로 오독된다. */
function almHas(root,names){
  const miss=names.filter(n=>!almF(n));
  if(miss.length){const n=el('div','note bad');
    n.textContent='원장 미탑재 '+miss.join(' · ')+'. 그림을 그리지 않는다.';
    root.appendChild(n)}
  return miss.length===0;
}
/* 근거 판정 분포. evidence_status 컬럼을 가진 원장을 그대로 센다. */
function almEvidence(names){
  const rows=[];
  names.forEach(n=>{const f=almF(n);if(!f)return;const i=frameIdx(f);
    if(i.evidence_status===undefined)return;
    const m=new Map();
    f.rows.forEach(r=>{
      const k=r[i.evidence_status]==null?'-':String(r[i.evidence_status]);
      m.set(k,(m.get(k)||0)+1)});
    [...m.entries()].sort(([,x],[,y])=>y-x)
      .forEach(([k,v])=>rows.push([n,k,v]))});
  const c=el('div','card');
  c.appendChild(el('h3',null,'근거 상태 (원장 evidence_status 그대로)'));
  const cols=['원장','근거 판정','행수'],EV=cols.indexOf('근거 판정');
  c.appendChild(table({columns:cols,rows:rows,
    total:rows.length,shown:rows.length},
    {rowClass:r=>eqv(r[EV],'미확인')?'bad':null}));
  return c;
}
/* 시나리오 순서는 정의 원장이 정한다. 화면에서 다시 적으면 원장에 시나리오가
   늘어도 화면만 옛 순서로 남는다. */
function almScenOrder(){
  const d=almF('alm_scenario_def');
  return d?d.rows.map(r=>r[frameIdx(d).scenario]):[]}
/* 정의 원장에 없는 시나리오는 충격을 주지 않은 기준선(base)이다. 뒤로
   밀면 화면의 기본 선택이 충격 시나리오가 되어, 사다리·현금흐름을 처음 열 때
   충격 후 그림을 무충격으로 읽게 된다. 앞에 둔다. */
function almSortScen(list){
  const ord=almScenOrder();
  const rank=v=>{const k=ord.indexOf(v);return k<0?-1:k};
  return list.slice().sort((a,b)=>rank(a)-rank(b))}
/* 버킷 순서는 seq 컬럼이다. 라벨을 문자열로 정렬하면 10y+ 가 1-2y 앞에 온다. */
function almBuckets(i,rows){
  const m=new Map();
  rows.forEach(r=>m.set(r[i.bucket],r[i.seq]));
  return [...m.entries()].sort(([,x],[,y])=>x-y).map(([k])=>k)}
function almSelect(bar,label,values,initial){
  const w=el('label','meta');
  w.style.cssText='display:flex;gap:6px;align-items:center';
  w.appendChild(el('span',null,label));
  const s=el('select','sel');
  values.forEach(v=>{const o=el('option');o.value=v;o.textContent=v;
    s.appendChild(o)});
  if(initial!=null&&values.indexOf(initial)>=0)s.value=initial;
  w.appendChild(s);bar.appendChild(w);return s}
function almCard(title,child,src){
  const c=el('div','card');
  if(title)c.appendChild(el('h3',null,title));
  if(child)c.appendChild(child);
  if(src)c.appendChild(src);
  return c}

/* ---- ① 금리리스크(IRRBB) ------------------------------------------------ */

/* 헤드라인 기준(계약/행동조정)은 종합 원장의 IRRBB_EVE 분자와 맞는 쪽이다.
   화면이 따로 고르면 콕핏·종합보고서와 다른 기준을 그린다. */
function almHeadlineBasis(f,i){
  const cand=f.rows.filter(r=>r[i.is_worst]);
  if(!cand.length)return f.rows[0][i.basis];
  const a=almF('alm_result');
  if(a){const ai=frameIdx(a);
    const row=a.rows.find(r=>String(r[ai.metric]).indexOf('IRRBB_EVE')>=0);
    if(row&&row[ai.numerator]!=null){
      const num=Math.abs(row[ai.numerator]);
      const gap=r=>Math.abs(Math.abs(r[i.delta_eve])-num);
      return cand.reduce((x,r)=>gap(r)<gap(x)?r:x,cand[0])[i.basis]}}
  return cand[0][i.basis];
}
/* 충격폭 고지. 프록시 사용과 공란을 화면 위쪽에 적는다. */
function almShockDisclosure(root){
  const p=almF('alm_rate_shock_param');if(!p)return;
  const i=frameIdx(p);
  const c=el('div','card');
  c.appendChild(el('h3',null,'충격폭의 근거'));
  const res=almF('alm_irrbb_result');
  if(res){const ri=frameIdx(res),r0=res.rows[0];
    const m=el('div','meta');
    m.textContent='적용 계정 '+r0[ri.framework_version]+' ('+
      r0[ri.framework_status]+') · 충격 출처 '+r0[ri.shock_source]+
      ' · 근거 판정 '+r0[ri.evidence_status];
    c.appendChild(m)}
  /* 프록시는 다른 통화 충격폭을 대용한 경우다. 대용이 없으면 이 문단이
     나오지 않는다. 대용 사실을 화면에 남기는 것이 이 문단의 목적이다. */
  const proxy=p.rows.filter(r=>r[i.proxy_for_ccy]!=null);
  if(proxy.length){const n=el('div','note bad');
    n.textContent='프록시 '+proxy.map(r=>r[i.ccy]+' '+r[i.shock_type]+' '+
      fmtNum(r[i.shock_bp])+'bp 를 '+r[i.proxy_for_ccy]+' 산출에 대용한다')
      .join(' · ')+'. 그 통화의 ΔEVE는 자기 계정 충격폭으로 낸 값이 아니다.';
    c.appendChild(n)}
  /* 공란은 두 종류다. 폐지된 계정에는 충격표가 존재하지 않아 비어 있고,
     그 외의 공란은 1차자료를 확인하지 못한 것이다. 두 사유를 구분해 적는다. */
  const empty=p.rows.filter(r=>r[i.shock_bp]==null);
  const dead=empty.filter(r=>eqv(r[i.status],'폐지'));
  const unknown=empty.filter(r=>!eqv(r[i.status],'폐지'));
  if(dead.length){const n=el('div','note');
    n.textContent='폐지 계정 '+[...new Set(dead.map(r=>r[i.framework_version]))]
      .join(' · ')+' 의 충격폭 '+dead.length+'칸이 비어 있다. 그 체계에는 '+
      '통화별 금리충격표가 없다. 이력 보존용이며 산출에 쓰지 않는다.';
    c.appendChild(n)}
  if(unknown.length){const n=el('div','note bad');
    n.textContent='공란 '+unknown.map(r=>r[i.framework_version]+' '+r[i.ccy]+' '+
      r[i.shock_type]).join(' · ')+' 의 충격폭이 원장에서 비어 있다. 1차자료를 '+
      '확인하지 못했으므로 값을 지어 채우지 않는다.';
    c.appendChild(n)}
  c.appendChild(table(p));c.appendChild(srcMeta(p));
  root.appendChild(c);
}
/* 아웃라이어 판정은 산출 원장 컬럼이다. 화면이 임계를 다시 적어 판정하면
   원장과 화면이 서로 다른 판정을 갖게 된다. */
function almOutlierCard(root){
  const f=almF('alm_irrbb_result');if(!f)return;
  const i=frameIdx(f);
  if(i.outlier_test_pass===undefined)return;
  const fail=f.rows.filter(r=>r[i.outlier_test_pass]===false);
  const w=f.rows.reduce((a,r)=>
    Math.abs(r[i.delta_eve])>Math.abs(a[i.delta_eve])?r:a,f.rows[0]);
  const c=el('div','card');
  c.appendChild(el('h3',null,'아웃라이어 판정'));
  const n=el('div','note'+(fail.length?' bad':' '));
  n.textContent=fail.length
    ? ('판정 미통과 '+fail.length+'/'+f.rows.length+' 시나리오. 최대는 '+
       w[i.basis]+' 기준 '+w[i.scenario]+' 이고 기본자본 대비 '+
       ((w[i.delta_eve_to_tier1]||0)*100).toFixed(2)+'%다.')
    : ('전 시나리오 판정 통과. 최대는 '+w[i.basis]+' 기준 '+w[i.scenario]+
       ' 이고 기본자본 대비 '+((w[i.delta_eve_to_tier1]||0)*100).toFixed(2)+'%다.');
  c.appendChild(n);
  const cols=['기준','시나리오','ΔEVE','기본자본 대비','최대','판정'];
  const V=cols.indexOf('판정');
  const rows=f.rows.map(r=>[r[i.basis],r[i.scenario],r[i.delta_eve],
    r[i.delta_eve_to_tier1],r[i.is_worst]?'최대':'',
    r[i.outlier_test_pass]?'통과':'미통과']);
  c.appendChild(table({columns:cols,
    rows:rows,total:rows.length,shown:rows.length},
    {rowClass:r=>eqv(r[V],'미통과')?'bad':null}));
  const duty=f.rows.filter(r=>r[i.outlier_duty]!=null);
  if(duty.length)c.appendChild(el('div','meta','초과 시 의무: '+
    duty[0][i.outlier_duty]));
  c.appendChild(srcMeta(f));
  root.appendChild(c);
}
function almIrrbbCharts(root){
  root.appendChild(almSources(['alm_irrbb_result','alm_irrbb_bucket_pv',
    'alm_nii_result','alm_rate_shock_param','alm_scenario_def',
    'alm_post_shock_floor','alm_result']));
  if(!almHas(root,['alm_irrbb_result']))return;
  almOutlierCard(root);
  almShockDisclosure(root);
  const f=almF('alm_irrbb_result'),i=frameIdx(f);
  const bases=[...new Set(f.rows.map(r=>r[i.basis]))];
  const scen=almSortScen([...new Set(f.rows.map(r=>r[i.scenario]))]);

  /* 기준 대비는 토글과 무관하게 늘 둘 다 보인다. 비만기예금이 계약상 익일물
     이라 두 기준의 ΔEVE가 자릿수로 갈리고, 감독당국이 비교하는 것이 그 차이다. */
  const mat=bases.map(b=>scen.map(sc=>{
    const r=f.rows.find(x=>x[i.basis]===b&&x[i.scenario]===sc);
    return r?r[i.delta_eve_to_tier1]:null}));
  const hc=almCard('계약기준 대 행동조정 (기본자본 대비 ΔEVE)',
    bars3d(mat,bases,scen,{fmt:v=>(v*100).toFixed(2)+'%'}),srcMeta(f));
  root.appendChild(hc);

  const bar=el('div','toolbar');root.appendChild(bar);
  const sel=almSelect(bar,'산출기준',bases,almHeadlineBasis(f,i));
  const pane=el('div');root.appendChild(pane);
  function draw(){
    pane.innerHTML='';
    const b=sel.value;
    const rows=scen.map(sc=>f.rows.find(x=>x[i.basis]===b&&x[i.scenario]===sc))
                   .filter(Boolean);
    if(!rows.length)return;
    const worst=rows.find(r=>r[i.is_worst])||rows[0];
    const tier1=worst[i.tier1];
    const decline=Math.max(-worst[i.delta_eve],0);
    const pass=worst[i.outlier_test_pass];
    const g=el('div','grid');
    [['최악 시나리오',worst[i.scenario],b+' 기준 · is_worst','warn'],
     ['ΔEVE',fmtMoney(worst[i.delta_eve]),worst[i.margin_treatment],
      worst[i.delta_eve]<0?'bad':'good'],
     ['기본자본 대비',(worst[i.delta_eve_to_tier1]*100).toFixed(2)+'%',
      '기본자본 '+fmtMoney(tier1),worst[i.delta_eve_to_tier1]<0?'bad':'good'],
     ['아웃라이어 판정',pass==null?'미판정':(pass?'통과':'미통과'),
      pass==null?'판정 기준값이 원장에 없다':'원장 outlier_test_pass',
      pass==null?'warn':(pass?'good':'bad')],
    ].forEach(([lab,val,sub,tone])=>{const c=el('div','card kpi');
      c.appendChild(el('div','lab',lab));
      c.appendChild(el('div','val '+tone,String(val)));
      c.appendChild(el('div','sub',String(sub)));g.appendChild(c)});
    pane.appendChild(g);

    pane.appendChild(almCard(null,gauge(decline,tier1,
      {title:'ΔEVE 감소 대 기본자본(Tier1)',fmt:fmtMoney,
       tone:decline?'bad':'good',
       note:'감소액 '+fmtMoney(decline)+' / 기본자본 '+fmtMoney(tier1)+' = '+
         (tier1?(decline/tier1*100).toFixed(2):'-')+'%. 감소가 아닌 시나리오는 '+
         '0으로 둔다. 아웃라이어 판정 기준값은 원장에 없다.'}),srcMeta(f)));

    pane.appendChild(almCard(null,bars(rows.map(r=>({label:r[i.scenario],
      value:r[i.delta_eve],tone:r[i.delta_eve]<0?'bad':'good'})),
      {title:'시나리오별 ΔEVE ('+b+' 기준)',fmt:fmtMoney}),
      srcMeta(f)));

    const pv=almF('alm_irrbb_bucket_pv');
    if(pv){const pi=frameIdx(pv);
      const sub=pv.rows.filter(r=>r[pi.basis]===b&&
        r[pi.scenario]===worst[i.scenario]);
      if(sub.length){
        const bks=almBuckets(pi,sub);
        const base=sub.reduce((a,r)=>a+(r[pi.pv_base]||0),0);
        const steps=bks.map(k=>({label:k,
          delta:sub.filter(r=>r[pi.bucket]===k)
                   .reduce((a,r)=>a+(r[pi.delta_pv]||0),0)}));
        pane.appendChild(almCard(null,waterfall(steps,base,
          {title:'버킷별 현재가치 효과 ('+worst[i.scenario]+' · '+b+' 기준)',
           fmt:fmtMoney}),srcMeta(pv)))}}

    const ni=almF('alm_nii_result');
    if(ni){const xi=frameIdx(ni);
      const c=almCard(null,bars(ni.rows.map(r=>({label:r[xi.scenario],
        value:r[xi.delta_nii],tone:r[xi.delta_nii]<0?'bad':'good'})),
        {title:'ΔNII (평행충격)',fmt:fmtMoney}),srcMeta(ni));
      const d=almF('alm_scenario_def');
      const n=d?d.rows.filter(r=>r[frameIdx(d).applies_to_nii]).length:null;
      c.appendChild(el('div','meta','시계 '+fmtNum(ni.rows[0][xi.horizon_years])+
        '년 · '+ni.rows[0][xi.balance_sheet_assumption]+' · 상업마진 '+
        ni.rows[0][xi.margin_treatment]+
        (n==null?'':' · 정의 원장이 ΔNII 대상으로 표시한 시나리오 '+n+'개')));
      c.appendChild(rawEl('div','meta',String(ni.rows[0][xi.citation])));
      pane.appendChild(c)}
  }
  sel.onchange=draw;draw();
}

/* ---- ② 현금흐름 원장 ---------------------------------------------------- */
function almCashflowCharts(root){
  root.appendChild(almSources(['alm_cashflow_bucket','alm_cashflow_contract',
    'alm_cashflow_behavioural','alm_contract','alm_time_bucket'],
    '계약·행동조정 현금흐름은 계약 단위라 화면에는 표본만 실린다. 그림은 버킷 '+
    '집계 원장과, 파이프라인이 행동조정 원장 전량을 집계한 기여도로 그린다.'));
  if(!almHas(root,['alm_cashflow_bucket']))return;
  const f=almF('alm_cashflow_bucket'),i=frameIdx(f);
  const scens=almSortScen([...new Set(f.rows.map(r=>r[i.scenario]))]);
  const bases=[...new Set(f.rows.map(r=>r[i.basis]))];
  const sides=[...new Set(f.rows.map(r=>r[i.side]))];
  const bar=el('div','toolbar');root.appendChild(bar);
  const ss=almSelect(bar,'시나리오',scens,scens[0]);
  const sd=almSelect(bar,'측',sides,sides[0]);
  const sb=almSelect(bar,'산출기준',bases,bases[bases.length-1]);
  const pane=el('div');root.appendChild(pane);
  function draw(){
    pane.innerHTML='';
    const sub=f.rows.filter(r=>r[i.scenario]===ss.value&&r[i.side]===sd.value);
    if(!sub.length)return;
    const bks=almBuckets(i,sub);
    const val=(b,k,col)=>{
      const r=sub.find(x=>x[i.basis]===b&&x[i.bucket]===k);
      return r?(r[col]||0):0};
    const c1=almCard('계약 현금흐름 대 행동조정 현금흐름',
      multiLine(bases.map(b=>({name:b,values:bks.map(k=>val(b,k,i.total_cf))})),
        bks,null),srcMeta(f));
    pane.appendChild(c1);
    pane.appendChild(almCard(null,stackBars([
      {name:'원금',values:bks.map(k=>val(sb.value,k,i.principal_cf))},
      {name:'이자(상업마진 제외)',
       values:bks.map(k=>val(sb.value,k,i.interest_cf_ex_margin))},
      {name:'상업마진',values:bks.map(k=>val(sb.value,k,i.margin_cf))}],bks,
      {title:'현금흐름 구성 ('+sb.value+' 기준 · '+sd.value+')'}),srcMeta(f)));
    const A=D.alm&&D.alm.behaviour_contrib;
    if(A){const ai=frameIdx(A);
      const rows=A.rows.filter(r=>r[ai.scenario]===ss.value);
      if(rows.length){
        const c3=almCard(null,bars(rows.map(r=>({label:r[ai.behaviour_model],
          value:r[ai.adjustment_cf],
          tone:r[ai.adjustment_cf]<0?'bad':'good'})),
          {title:'행동모형별 조정액 ('+ss.value+', 행동 − 계약)',fmt:fmtMoney}));
        c3.appendChild(table({columns:A.columns,labels:A.labels,rows:rows,
          total:rows.length,shown:rows.length}));
        c3.appendChild(el('div','meta','원장 '+D.alm.behaviour_source+' 전량 집계, '+
          D.alm.behaviour_rows.toLocaleString()+'행 · 계약 '+
          D.alm.behaviour_contracts.toLocaleString()+'건. 조정액은 원장 '+
          'adjustment_cf 를 그대로 더한 값이다.'));
        pane.appendChild(c3)}}
  }
  ss.onchange=draw;sd.onchange=draw;sb.onchange=draw;draw();
}

/* ---- ③ 유동성 사다리 ---------------------------------------------------- */
function almLadderCharts(root){
  root.appendChild(almSources(['alm_maturity_ladder','alm_time_bucket'],
    '만기 사다리는 잔존만기 축이다. 리프라이싱 축과 다른 축이며, 10년 변동금리 '+
    '대출은 최단 버킷에서 금리가 재설정되지만 그 기간에 현금화되지 않는다. '+
    '두 축을 한 원장으로 합치면 유동성비율 분자가 구조적으로 부풀려진다.'));
  if(!almHas(root,['alm_maturity_ladder']))return;
  const f=almF('alm_maturity_ladder'),i=frameIdx(f);
  const scens=almSortScen([...new Set(f.rows.map(r=>r[i.scenario]))]);
  const bases=[...new Set(f.rows.map(r=>r[i.basis]))];
  const bar=el('div','toolbar');root.appendChild(bar);
  const ss=almSelect(bar,'시나리오',scens,scens[0]);
  const sb=almSelect(bar,'산출기준',bases,bases[0]);
  const pane=el('div');root.appendChild(pane);
  function draw(){
    pane.innerHTML='';
    const all=f.rows.filter(r=>r[i.scenario]===ss.value);
    const sub=all.filter(r=>r[i.basis]===sb.value);
    if(!sub.length)return;
    const bks=almBuckets(i,sub);
    const at=(b,k)=>all.find(r=>r[i.basis]===b&&r[i.bucket]===k);
    const c1=almCard(null,heat(
      [bks.map(k=>{const r=at(sb.value,k);return r?r[i.inflow]:null}),
       bks.map(k=>{const r=at(sb.value,k);return r?r[i.outflow]:null})],
      ['유입','유출'],bks,
      {title:'버킷별 유입·유출 ('+sb.value+' 기준 · '+ss.value+')',fmt:fmtMoney}));
    c1.appendChild(bars(bks.map(k=>{const r=at(sb.value,k);
      return {label:k,value:r?r[i.net_gap]:0,
              tone:(r&&r[i.net_gap]<0)?'bad':'good'}}),
      {title:'버킷별 순갭 (유입 − 유출)',fmt:fmtMoney}));
    c1.appendChild(srcMeta(f));pane.appendChild(c1);
    /* 위 두 그림은 고른 시나리오 하나다. 시나리오를 깊이 축에 세워 한 번에 본다. */
    const gapM=scens.map(sc=>bks.map(k=>{const r=f.rows.find(x=>x[i.scenario]===sc&&
      x[i.basis]===sb.value&&x[i.bucket]===k);return r?r[i.net_gap]:null}));
    pane.appendChild(almCard('시나리오 × 버킷 순갭 ('+sb.value+' 기준)',
      bars3d(gapM,scens,bks,{fmt:fmtMoney,tone:v=>v<0?'--bad':'--good'}),srcMeta(f)));
    const c2=almCard('누적갭 (계약기준 대 행동조정)',
      multiLine(bases.map(b=>({name:b,values:bks.map(k=>{
        const r=at(b,k);return r?r[i.cumulative_gap]:null})})),bks,null),
      srcMeta(f));
    pane.appendChild(c2);
    const cbc=sub.reduce((a,r)=>a+(r[i.counterbalancing_capacity]||0),0);
    const worst=sub.reduce((a,r)=>Math.min(a,r[i.cumulative_gap]),0);
    const g=el('div','grid');
    [['반대매매가능자산',fmtMoney(cbc),'전 버킷 합계 · counterbalancing_capacity',''],
     ['최대 누적부족',fmtMoney(worst),'누적갭 최저점',worst<0?'bad':'good'],
     ['차감 후 잔량',fmtMoney(cbc+Math.min(worst,0)),
      '두 원장 컬럼의 합 (소진 경로는 생존기간 화면이 낸다)',
      cbc+Math.min(worst,0)<0?'bad':'good'],
    ].forEach(([lab,val,sub,tone])=>{const c=el('div','card kpi');
      c.appendChild(el('div','lab',lab));
      c.appendChild(el('div','val '+tone,String(val)));
      c.appendChild(el('div','sub',String(sub)));g.appendChild(c)});
    pane.appendChild(g);
    pane.appendChild(almCard('사다리 원장 ('+ss.value+' · '+sb.value+' 기준)',
      table({columns:f.columns,labels:f.labels,rows:sub,
        total:sub.length,shown:sub.length}),srcMeta(f)));
  }
  ss.onchange=draw;sb.onchange=draw;draw();
}

/* ---- ④ LCR·NSFR 상세 ---------------------------------------------------- */
function almLcrDetail(root){
  const f=almF('alm_lcr_flow'),i=frameIdx(f);
  const k=almF('alm_lcr_factor'),ki=frameIdx(k);
  const kby=new Map();
  k.rows.forEach(r=>kby.set(r[ki.section]+'|'+r[ki.category],r));
  const rows=f.rows.map(r=>{
    const kr=kby.get(r[i.section]+'|'+r[i.category]);
    return [r[i.section],r[i.category],r[i.balance],r[i.factor],r[i.weighted],
            r[i.factor_source],r[i.evidence_status],
            kr?kr[ki.citation_bcbs]:'-',kr?kr[ki.citation_kr]:'-']});
  const cols=['구분','항목','잔액','적용계수','가중액','계수 출처','근거 판정',
    'BCBS 근거','국내 근거'];
  const EV=cols.indexOf('근거 판정');
  const c=almCard('유동성커버리지비율 (항목별 잔액 × 계수 = 가중액)',
    table({columns:cols,rows:rows,total:rows.length,shown:rows.length},
      {rowClass:r=>eqv(r[EV],'미확인')?'bad':null}),srcMeta(f));
  const secs=[...new Set(f.rows.map(r=>r[i.section]))];
  const wsum=rs=>rs.reduce((a,r)=>a+(r[i.weighted]||0),0);
  const rec=secs.map(s=>['구분 소계 · '+s,
    fmtMoney(wsum(f.rows.filter(r=>r[i.section]===s))),'alm_lcr_flow']);
  const a=almF('alm_result');
  if(a){const ai=frameIdx(a);
    const row=a.rows.find(r=>r[ai.metric]==='LCR');
    if(row){
      rec.push(['비율 분자 (고유동성자산)',fmtMoney(row[ai.numerator]),'alm_result']);
      rec.push(['비율 분모 (순현금유출)',fmtMoney(row[ai.denominator]),'alm_result']);
      rec.push(['LCR',(row[ai.value]*100).toFixed(1)+'%',
        '최저 '+(row[ai.minimum]*100).toFixed(0)+'%'])}}
  c.appendChild(table({columns:['항목','금액','출처'],rows:rec,
    total:rec.length,shown:rec.length},{numeric:false}));
  root.appendChild(c);
}
/* 상한이 문 자리. 계수는 상한 원장에서 읽는다. 상한 적용은 엔진이 하고
   화면은 어느 상한이 물었는지만 대조한다. */
function almLcrCaps(root){
  const f=almF('alm_lcr_flow'),i=frameIdx(f);
  const k=almF('alm_lcr_factor'),ki=frameIdx(k);
  const flowSecs=new Set(f.rows.map(r=>r[i.section]));
  const caps=k.rows.filter(r=>!flowSecs.has(r[ki.section]));
  if(!caps.length)return;
  const wsum=rs=>rs.reduce((a,r)=>a+(r[i.weighted]||0),0);
  const hq=f.rows.filter(r=>/^level_/.test(String(r[i.category])));
  const SPEC={
    cap_l2b:{what:'Level 2B 대 고유동성자산',base:()=>wsum(hq),
             act:()=>wsum(hq.filter(r=>/2b/.test(String(r[i.category]))))},
    cap_l2:{what:'Level 2 대 고유동성자산',base:()=>wsum(hq),
            act:()=>wsum(hq.filter(r=>/2a|2b/.test(String(r[i.category]))))},
    cap_inflow:{what:'인정 유입 대 총유출',
                base:()=>wsum(f.rows.filter(r=>/유출/.test(String(r[i.section])))),
                act:()=>wsum(f.rows.filter(r=>/유입/.test(String(r[i.section]))))}};
  const rows=[],unknown=[];
  caps.forEach(r=>{const s=SPEC[r[ki.category]];
    if(!s){unknown.push(String(r[ki.category]));return}
    const lim=(r[ki.factor]||0)*s.base(),act=s.act();
    rows.push([r[ki.category],s.what,(r[ki.factor]*100).toFixed(0)+'%',
      fmtMoney(lim),fmtMoney(act),act>lim?'구속':'미구속',r[ki.citation_bcbs]])});
  const cols=['상한','대상','계수','상한액','산출액','판정','근거'];
  const JD=cols.indexOf('판정');
  const c=almCard('상한 (어느 상한이 물었는가)',
    table({columns:cols,rows:rows,total:rows.length,shown:rows.length},
      {numeric:false,rowClass:r=>eqv(r[JD],'구속')?'bad':null}),srcMeta(k));
  if(unknown.length)c.appendChild(el('div','note',
    '대조 규칙이 없는 상한 '+unknown.join(' · ')+'. 원장에는 있으나 화면이 '+
    '대상 집계를 정하지 못한다.'));
  root.appendChild(c);
}
/* 등재됐지만 산출에 들어가지 않은 항목. 부재가 보여야 한다. 분모에 아예
   없는 유출 항목은 화면에서도 없던 일이 된다. */
function almNotComputed(root){
  const f=almF('alm_lcr_flow'),i=frameIdx(f);
  const k=almF('alm_lcr_factor'),ki=frameIdx(k);
  const flowSecs=new Set(f.rows.map(r=>r[i.section]));
  const used=new Set(f.rows.map(r=>r[i.section]+'|'+r[i.category]));
  const miss=k.rows.filter(r=>flowSecs.has(r[ki.section])&&
    !used.has(r[ki.section]+'|'+r[ki.category]));
  if(!miss.length)return;
  const rows=miss.map(r=>[r[ki.section],r[ki.category],r[ki.factor],
    r[ki.source],r[ki.evidence_status],r[ki.citation_bcbs]]);
  const cols=['구분','항목','계수','산출 상태','근거 판정','BCBS 근거'];
  const EV=cols.indexOf('근거 판정');
  const c=almCard('계수 원장에 등재됐으나 산출에 들어가지 않은 항목',
    table({columns:cols,rows:rows,total:rows.length,shown:rows.length},
      {rowClass:r=>eqv(r[EV],'미확인')?'bad':null}),srcMeta(k));
  root.appendChild(c);
}
function almNsfrDetail(root){
  const f=almF('alm_nsfr_item'),i=frameIdx(f);
  const k=almF('alm_nsfr_factor'),ki=frameIdx(k);
  const secs=[...new Set(f.rows.map(r=>r[i.section]))];
  const wsum=rs=>rs.reduce((a,r)=>a+(r[i.weighted]||0),0);
  const c=almCard('순안정자금조달비율 (항목별 금액 × 계수 = 가중액)',
    bars(secs.map(s=>({label:s,
      value:wsum(f.rows.filter(r=>r[i.section]===s))})),
      {title:'구분별 가중 후 금액',fmt:fmtMoney}),srcMeta(f));
  const cols=['구분','항목','금액','적용계수','가중액','만기구간','근거 판정','근거'];
  const EV=cols.indexOf('근거 판정');
  c.appendChild(table({columns:cols,
    rows:f.rows.map(r=>[r[i.section],r[i.category],r[i.amount],r[i.factor],
      r[i.weighted],r[i.maturity_band],r[i.evidence_status],r[i.citation]]),
    total:f.rows.length,shown:f.rows.length},
    {rowClass:r=>eqv(r[EV],'미확인')?'bad':null}));
  const a=almF('alm_result');
  if(a){const ai=frameIdx(a);
    const row=a.rows.find(r=>r[ai.metric]==='NSFR');
    if(row)c.appendChild(el('div','meta','NSFR '+(row[ai.value]*100).toFixed(1)+
      '% (분자 '+fmtMoney(row[ai.numerator])+' / 분모 '+
      fmtMoney(row[ai.denominator])+') · 최저 '+
      (row[ai.minimum]*100).toFixed(0)+'% (원장 alm_result)'))}
  const nul=k.rows.filter(r=>r[ki.factor]==null);
  if(nul.length){const n=el('div','note bad');
    n.textContent='계수 공란 '+nul.map(r=>r[ki.section]+' '+r[ki.category])
      .join(' · ')+'. 국내 채택값을 확인하지 못해 비워 두었고, 그 항목은 산출에 '+
      '들어가지 않는다.';
    c.appendChild(n)}
  root.appendChild(c);
}
function almLiquidityCharts(root){
  root.appendChild(almSources(['alm_lcr_flow','alm_lcr_factor','alm_nsfr_item',
    'alm_nsfr_factor','alm_result']));
  if(!almHas(root,['alm_lcr_flow','alm_lcr_factor','alm_nsfr_item',
    'alm_nsfr_factor']))return;
  almLcrDetail(root);almLcrCaps(root);almNotComputed(root);almNsfrDetail(root);
  root.appendChild(almEvidence(['alm_lcr_factor','alm_lcr_flow',
    'alm_nsfr_factor','alm_nsfr_item']));
}

/* ---- ⑤ 생존기간 --------------------------------------------------------- */
function almSurvivalCharts(root){
  root.appendChild(almSources(['alm_survival_path','alm_liquidity_stress_param']));
  if(!almHas(root,['alm_survival_path']))return;
  const f=almF('alm_survival_path'),i=frameIdx(f);
  const scens=[...new Set(f.rows.map(r=>r[i.scenario]))];
  const days=[...new Set(f.rows.map(r=>r[i.day]))].sort((a,b)=>a-b);
  const at=(s,d)=>f.rows.find(x=>x[i.scenario]===s&&x[i.day]===d);
  const c=almCard('스트레스별 반대매매가능자산 잔량 경로',
    multiLine(scens.map(s=>({name:s,
      values:days.map(d=>{const r=at(s,d);return r?r[i.cbc_remaining]:null})})),
      days.map(d=>d%10?'':String(d)),null),srcMeta(f));
  root.appendChild(c);
  const p=almF('alm_liquidity_stress_param');
  const pi=p?frameIdx(p):null;
  const horizon=s=>{if(!p)return null;
    const r=p.rows.find(x=>x[pi.stress_scenario]===s);
    return r?r[pi.horizon_days]:null};
  const rows=scens.map(s=>{
    const path=f.rows.filter(x=>x[i.scenario]===s)
                     .slice().sort((a,b)=>a[i.day]-b[i.day]);
    const brk=path.find(x=>x[i.survived]===false);
    const last=path[path.length-1];
    return [s,brk?fmtNum(brk[i.day])+'일차 소진':'관측 구간 내 미소진',
            fmtNum(last[i.day])+'일',fmtMoney(last[i.cbc_remaining]),
            fmtMoney(last[i.net_outflow_cum]),
            horizon(s)==null?'-':fmtNum(horizon(s))+'일']});
  const cols=['스트레스','소진','관측 마지막','최종 잔량','누적 순유출','원장 시계'];
  const BK=cols.indexOf('소진');
  const c2=almCard('시나리오별 소진일',
    table({columns:cols,rows:rows,total:rows.length,shown:rows.length},
      {numeric:false,rowClass:r=>/소진$/.test(r[BK])?'bad':null}),srcMeta(f));
  root.appendChild(c2);
  if(p){
    const defined=[...new Set(p.rows.map(r=>r[pi.stress_scenario]))];
    const gone=defined.filter(s=>scens.indexOf(s)<0);
    const c3=almCard('스트레스 유출률 (시나리오 × 항목)',
      table(p,{rowClass:r=>r[frameIdx(p).cum_runoff_rate]==null?'bad':null}),
      srcMeta(p));
    if(gone.length){const n=el('div','note bad');
      n.textContent='경로가 없는 스트레스 '+gone.join(' · ')+
        '. 유출률이 원장에서 비어 있어(근거 미확인) 엔진이 산출을 건너뛰었다. '+
        '0으로 채우지 않는다.';
      c3.appendChild(n)}
    root.appendChild(c3)}
}

/* ---- ⑥ ALM 계수 원장 ---------------------------------------------------- */
const ALM_PARAM_TABLES=['alm_time_bucket','alm_product_terms',
  'alm_behaviour_param','alm_prepay_scurve_param','alm_behaviour_scenario_mult',
  'alm_nmd_param','alm_rate_shock_param','alm_scenario_def',
  'alm_post_shock_floor','alm_liquidity_stress_param'];
/* 승인 이력. 수기입력 원장은 입력자·승인자·승인일이 채워져야 결재 대상이다.
   비어 있으면 비어 있다고 적는다. */
function almApproval(names){
  const KEY=['input_source','entered_by','approved_by','approved_on'];
  const rows=[];
  names.forEach(n=>{const f=almF(n);if(!f)return;const i=frameIdx(f);
    if(!KEY.some(c=>i[c]!==undefined))return;
    rows.push([n,f.rows.length].concat(KEY.map(c=>i[c]===undefined?'-':
      (f.rows.filter(r=>r[i[c]]!=null).length+' / '+f.rows.length))))});
  const c=almCard('수기입력 원장의 승인 상태 (기입된 행 / 전체 행)',
    table({columns:['원장','행수','입력 출처','입력자','승인자','승인일'],
      rows:rows,total:rows.length,shown:rows.length},{numeric:false}));
  return c;
}
/* 빈칸. 미확인은 화면에서도 비어 보여야 한다. */
function almBlanks(names){
  const rows=[];
  names.forEach(n=>{const f=almF(n);if(!f)return;
    f.columns.forEach((col,k)=>{
      const nul=f.rows.filter(r=>r[k]==null).length;
      if(nul)rows.push([n,col,colLabel(f,k),nul+' / '+f.rows.length])})});
  const c=almCard('빈칸 재고 (어느 원장의 어느 칸이 비어 있는가)',
    table({columns:['원장','컬럼','표시명','빈칸 / 행수'],rows:rows,
      total:rows.length,shown:rows.length},{numeric:false}));
  return c;
}
function almParamCharts(root){
  root.appendChild(almSources(ALM_PARAM_TABLES));
  root.appendChild(almApproval(ALM_PARAM_TABLES));
  root.appendChild(almBlanks(ALM_PARAM_TABLES));
  root.appendChild(almEvidence(ALM_PARAM_TABLES));
}

/* ---- 화면 정의 ---------------------------------------------------------- */
const almIrrbbScreen=screenOf({
  charts:almIrrbbCharts,
  tables:[['IRRBB 시나리오별 결과','alm_irrbb_result'],
          ['버킷별 현재가치 효과','alm_irrbb_bucket_pv'],
          ['ΔNII 12개월 전방','alm_nii_result'],
          ['금리 시나리오 정의','alm_scenario_def'],
          ['충격후 금리하한','alm_post_shock_floor'],
          /* 리프라이싱 갭은 금리 재설정 축이다. 잔존만기 축(만기 사다리)은
             유동성 사다리 화면에 있다. 두 축을 한 화면에 나란히 두면 같은
             사다리의 두 판본으로 오독된다. */
          ['리프라이싱 갭','alm_repricing_gap'],
          ['ALM 종합','alm_result']]});
const almCashflowScreen=screenOf({
  charts:almCashflowCharts,
  tables:[['버킷 집계 현금흐름','alm_cashflow_bucket'],
          ['계약 현금흐름','alm_cashflow_contract'],
          ['행동조정 현금흐름','alm_cashflow_behavioural'],
          ['ALM 계약 원장','alm_contract']]});
const almLadderScreen=screenOf({
  charts:almLadderCharts,
  tables:[['만기 사다리','alm_maturity_ladder'],['시간버킷 정의','alm_time_bucket']]});
const almLiquidityScreen=screenOf({
  charts:almLiquidityCharts,
  tables:[['LCR 유출입','alm_lcr_flow'],['LCR 계수 원장','alm_lcr_factor'],
          ['NSFR 항목','alm_nsfr_item'],['NSFR 계수 원장','alm_nsfr_factor']]});
const almSurvivalScreen=screenOf({
  charts:almSurvivalCharts,
  tables:[['생존기간 경로','alm_survival_path'],
          ['유동성 스트레스 유출률','alm_liquidity_stress_param']]});
const almParamScreen=screenOf({
  charts:almParamCharts,
  tables:[['시간버킷 정의','alm_time_bucket'],['상품 상환·이자 관행','alm_product_terms'],
          ['행동모형 기준 파라미터','alm_behaviour_param'],
          ['조기상환 S-curve 계수','alm_prepay_scurve_param'],
          ['행동모형 시나리오 승수','alm_behaviour_scenario_mult'],
          ['비만기예금 코어 분해','alm_nmd_param'],
          ['금리충격 모수','alm_rate_shock_param']]});

/* ALM 요약. 요약도 원장 컬럼에서만 나와야 하므로 화면과 같은 자리에 둔다. */
Object.assign(SUMMARIES,{
  '금리리스크':()=>{const f=almF('alm_irrbb_result');if(!f)return null;
    const i=frameIdx(f),b=almHeadlineBasis(f,i);
    const w=f.rows.find(r=>r[i.basis]===b&&r[i.is_worst]);
    if(!w)return null;
    /* 폐지 계정에는 충격표가 없어 칸이 비어 있다. 그것을 미확인 공란과 같이
       세면 요약이 근거 없는 산출을 한 것처럼 읽힌다. 폐지분은 뺀다. */
    const p=almF('alm_rate_shock_param');
    const pi=p?frameIdx(p):null;
    const un=p?p.rows.filter(r=>r[pi.shock_bp]==null&&!eqv(r[pi.status],'폐지')).length
             :null;
    const fail=f.rows.filter(r=>r[i.outlier_test_pass]===false).length;
    return {t:'최악 '+w[i.scenario]+' ('+b+' 기준). ΔEVE '+fmtMoney(w[i.delta_eve])+
      ' · 기본자본 대비 '+(w[i.delta_eve_to_tier1]*100).toFixed(2)+'% · 충격 출처 '+
      w[i.shock_source]+' · 아웃라이어 미통과 '+fail+'/'+f.rows.length+
      (un?' · 충격폭 공란 '+un+'행':''),
      tone:'warn'}},
  '현금흐름 원장':()=>{const A=D.alm&&D.alm.behaviour_contrib;if(!A)return null;
    const i=frameIdx(A);
    const m=[...new Set(A.rows.map(r=>r[i.behaviour_model]))];
    return {t:'행동조정 원장 '+D.alm.behaviour_rows.toLocaleString()+'행 · 계약 '+
      D.alm.behaviour_contracts.toLocaleString()+'건, 적용 모형 '+m.join(' · ')+
      '. 계약 현금흐름은 시나리오와 무관한 한 벌이다.',tone:'good'}},
  '유동성 사다리':()=>{const f=almF('alm_maturity_ladder');if(!f)return null;
    const i=frameIdx(f);
    const w=f.rows.reduce((a,r)=>r[i.cumulative_gap]<a[i.cumulative_gap]?r:a,
      f.rows[0]);
    return {t:'누적갭 최저 '+fmtMoney(w[i.cumulative_gap])+' ('+w[i.bucket]+
      ' 버킷, '+w[i.basis]+' 기준 · '+w[i.scenario]+'). 잔존만기 축이며 '+
      '리프라이싱 축과 다르다',tone:w[i.cumulative_gap]<0?'warn':'good'}},
  '유동성리스크':()=>{const f=almF('alm_result');if(!f)return null;
    const i=frameIdx(f);
    const bad=f.rows.filter(r=>r[i.passes]===false).length;
    const k=almF('alm_lcr_factor');
    const un=k?k.rows.filter(r=>r[frameIdx(k).factor]==null).length:null;
    return {t:(bad?'유동성 지표 '+bad+'건 최저치 미달':'LCR·NSFR 최저치 상회')+
      (un==null?'':' · LCR 계수 공란 '+un+'행(관할재량 미확인)'),
      tone:bad?'bad':'warn'}},
  '생존기간':()=>{const f=almF('alm_survival_path');if(!f)return null;
    const i=frameIdx(f);
    const brk=f.rows.filter(r=>r[i.survived]===false);
    const n=new Set(f.rows.map(r=>r[i.scenario])).size;
    return {t:brk.length?'소진 관측 '+brk.length+'행, 최초 '+
        fmtNum(brk[0][i.day])+'일차 ('+brk[0][i.scenario]+')'
      :'스트레스 '+n+'종 모두 관측 구간 내 미소진 (판정 기준은 이사회 승인 사항)',
      tone:brk.length?'bad':'warn'}},
  'ALM 계수 원장':()=>{
    let tot=0,un=0;
    ALM_PARAM_TABLES.forEach(n=>{const f=almF(n);if(!f)return;
      const i=frameIdx(f);if(i.evidence_status===undefined)return;
      tot+=f.rows.length;
      un+=f.rows.filter(r=>eqv(r[i.evidence_status],'미확인')).length});
    return {t:'계수 원장 '+tot+'행 중 근거 미확인 '+un+'행. 미확인 값은 '+
      '채우지 않는다',tone:un?'warn':'good'}},
});
/* ══════════════ ALM 화면 (끝) ═══════════════════════════════════════════ */

/* ══════════════ 공통 헬퍼 (신규 화면) ══════════════════════════════════ */

/* 표 하나를 만들 때마다 total·shown 을 손으로 채우면 언젠가 한 곳이 틀린다.
   화면에서 만든 배열은 잘린 프레임이 아니므로 두 값이 같다. */
function simpleTable(cols,rows,opt){
  return table({columns:cols,rows:rows,total:rows.length,shown:rows.length},
               opt||{numeric:false})}
function cardOf(title,child,note){
  const c=el('div','card');
  if(title)c.appendChild(el('h3',null,title));
  if(child)c.appendChild(child);
  if(note)c.appendChild(el('div','meta',note));
  return c}
/* 판정 컬럼이 비어 있으면 판정하지 않는다. 임계가 승인되지 않았거나 표본이
   모자라면 원장이 그 사유를 judgment_status 에 담고 판정 컬럼을 비운다.
   비어 있는 판정을 미통과로 찍으면 화면이 원장에 없는 판정을 만든다. */
function judgeCell(flag,status){
  if(flag===null||flag===undefined)return status||'미판정';
  return flag?'통과':'미통과'}
function judgeTone(v){return eqv(v,'미통과')?'bad':(eqv(v,'통과')?null:'warn')}
function pctv(v,d){
  return (v===null||v===undefined)?'-':(v*100).toFixed(d===undefined?2:d)+'%'}
function numOrDash(v,d){
  return (v===null||v===undefined)?'-':(d===undefined?fmtNum(v):v.toFixed(d))}
function moneyOrDash(v){return (v===null||v===undefined)?'-':fmtMoney(v)}
/* 판정 임계가 원장에 없으면 통과·미통과를 찍지 않는다. 임계 없는 판정은
   화면이 만든 값이 된다. */
function verdictPill(v){
  if(v===null||v===undefined)return pill('미판정','warn');
  return pill(v?'통과':'미통과', v?'good':'bad')}

/* 소관 부서는 원장에서 읽는다. 실행 도메인 원장(gov_run_domain)의 도메인
   라벨로 시작하는 역할을 역할 원장(gov_role)에서 찾는 규칙이다. 화면에
   부서명을 적어 두면 조직이 바뀔 때 화면만 옛 이름으로 남는다. */
function ownerRoles(domainCode){
  const d=almF('gov_run_domain'),g=almF('gov_role');
  if(!d||!g)return null;
  const di=frameIdx(d),gi=frameIdx(g);
  const row=d.rows.find(r=>r[di.domain]===domainCode);
  if(!row)return null;
  const label=String(row[di.domain_label]||'');
  if(!label)return null;
  /* 두 규칙을 쓴다. 역할 식별자가 'R-'+도메인코드인 역할, 또는 역할명이
     도메인 라벨로 시작하는 역할. 도메인과 역할을 잇는 원장이 따로 없어
     두 원장의 키 규칙에서 파생한다. */
  const key='R-'+domainCode;
  const hit=g.rows.filter(r=>String(r[gi.role_id])===key||
    String(r[gi.role_name]).indexOf(label)===0);
  return {label:label,
    rows:hit.map(r=>[r[gi.org_unit],r[gi.role_name],r[gi.line_of_defence],
                     r[gi.description]])};
}
/* 합성데이터 고지. 이 하네스의 모든 수치는 생성된 포트폴리오에서 나오므로,
   화면을 보는 사람이 실적 수치로 오인하지 않도록 화면 맨 위에 적는다. */
function reviewNotice(root,domainCode){
  const c=el('div','card');
  c.appendChild(el('h3',null,'검토 안내'));
  const n=el('div','note warn');
  n.textContent='이 화면의 수치는 LLM 이 생성한 합성데이터를 파이프라인에 '+
    '넣어 낸 산출이다. 실제 기관 수치가 아니며, 사용하기 전에 소관 부서의 '+
    '검토를 거쳐야 한다. 검토 결과는 승인 원장에 남는다.';
  c.appendChild(n);
  const o=ownerRoles(domainCode);
  if(o&&o.rows.length){
    c.appendChild(simpleTable(['소관 부서','역할','방어선','권한 범위'],o.rows));
  }else{
    c.appendChild(el('div','note',
      '소관 부서를 원장에서 확정하지 못했다. 도메인과 역할을 잇는 원장이 '+
      '없으므로 부서명을 화면에 적지 않는다.'));
  }
  root.appendChild(c);
}

/* ══════════════ 국내 금리리스크 [별표 9-1] ═════════════════════════════ */

const KR_IRRBB_TABLES=['alm_rate_shock_param','alm_post_shock_floor',
  'alm_time_bucket','alm_repricing_gap','alm_irrbb_result','alm_nii_result',
  'kr_nmd_category','alm_nmd_param','kr_retail_criteria',
  'kr_retail_behavioural_scope','kr_auto_option_param','kr_irrbb_governance',
  'disc_irrbb_table6','disc_irrbb_table7_qualitative',
  'disc_irrbb_table7_quantitative'];

/* 산출 통화는 버킷 현재가치 원장에 실제로 나타난 통화다. 화면에서 통화를
   적어 두면 포트폴리오 통화가 바뀌어도 화면만 옛 통화를 그린다. */
function krPortfolioCcy(){
  const b=almF('alm_irrbb_bucket_pv');
  if(!b)return null;
  const i=frameIdx(b);
  const m=new Map();
  b.rows.forEach(r=>{const k=r[i.ccy];
    m.set(k,(m.get(k)||0)+Math.abs(r[i.delta_pv]||0))});
  const e=[...m.entries()].sort((a,b2)=>b2[1]-a[1]);
  return e.length?e[0][0]:null;
}
function krFrameworkTable(root){
  const p=almF('alm_rate_shock_param');if(!p)return;
  const i=frameIdx(p);
  const fl=almF('alm_post_shock_floor');
  const fi=fl?frameIdx(fl):null;
  const ccys=[...new Set(p.rows.map(r=>r[i.ccy]))].sort();
  const home=krPortfolioCcy();
  const bar=el('div','toolbar');
  const sel=almSelect(bar,'통화',ccys,
    (home&&ccys.indexOf(home)>=0)?home:ccys[0]);
  const pane=el('div');
  function draw(){
    pane.innerHTML='';
    const rows=[];
    const vers=[];
    p.rows.forEach(r=>{if(vers.indexOf(r[i.framework_version])<0)
      vers.push(r[i.framework_version])});
    vers.forEach(v=>{
      const sub=p.rows.filter(r=>r[i.framework_version]===v&&r[i.ccy]===sel.value);
      if(!sub.length)return;
      const bp=k=>{const x=sub.find(r=>r[i.shock_type]===k);
        return x&&x[i.shock_bp]!=null?fmtNum(x[i.shock_bp])+'bp':'-'};
      const f0=fl?fl.rows.find(r=>r[fi.framework_version]===v):null;
      rows.push([v,sub[0][i.status],sub[0][i.effective_from],
        sub[0][i.effective_to]||'-',sub[0][i.superseded_by]||'-',
        bp('parallel'),bp('short'),bp('long'),
        f0?(f0[fi.floor_on_bp]==null?'-':fmtNum(f0[fi.floor_on_bp])+'bp'):'미등재',
        f0?f0[fi.evidence_status]:'-',sub[0][i.evidence_status]])});
    const ST=1;
    pane.appendChild(simpleTable(
      ['계정','상태','시행','종료','대체 계정','평행','단기','장기',
       '충격후 하한','하한 근거','충격폭 근거'],rows,
      {numeric:false,rowClass:r=>eqv(r[ST],'폐지')?'bad':(eqv(r[ST],'현행')?null:'warn')}));
    const dead=p.rows.filter(r=>eqv(r[i.status],'폐지')&&r[i.ccy]===sel.value);
    if(dead.length){
      const n=el('div','note');
      n.textContent='폐지 계정의 근거: '+dead[0][i.source_ref];
      pane.appendChild(n)}
  }
  sel.onchange=draw;draw();
  const c=cardOf('금리충격 계정 대비 (통화별 <표5>)',null);
  c.appendChild(bar);c.appendChild(pane);
  c.appendChild(srcMeta(p));
  root.appendChild(c);
}
/* 아웃라이어 판정은 산출 원장의 컬럼(outlier_test_pass·outlier_duty)이다.
   화면이 임계를 다시 적어 판정하면 원장과 화면이 두 판정을 갖게 된다. */
function krOutlierCard(root){
  const f=almF('alm_irrbb_result');if(!f)return;
  const i=frameIdx(f);
  const g=el('div','grid');
  const bases=[...new Set(f.rows.map(r=>r[i.basis]))];
  bases.forEach(b=>{
    const sub=f.rows.filter(r=>r[i.basis]===b);
    const w=sub.reduce((a,r)=>
      Math.abs(r[i.delta_eve])>Math.abs(a[i.delta_eve])?r:a,sub[0]);
    const fail=sub.filter(r=>r[i.outlier_test_pass]===false);
    const c=el('div','card kpi');
    c.appendChild(el('div','lab',b+' 기준 ΔEVE / 기본자본'));
    c.appendChild(el('div','val '+(fail.length?'bad':'good'),
      pctv(w[i.delta_eve_to_tier1])));
    c.appendChild(el('div','sub',
      '최대 '+w[i.scenario]+' · ΔEVE '+moneyOrDash(w[i.delta_eve])+
      ' · 기본자본 '+moneyOrDash(w[i.tier1])));
    c.appendChild(el('div','ln','판정 미통과 '+fail.length+'/'+sub.length+
      ' 시나리오'));
    g.appendChild(c)});
  root.appendChild(g);
  const rows=f.rows.map(r=>[r[i.basis],r[i.scenario],r[i.delta_eve],
    r[i.delta_eve_to_tier1],r[i.delta_nii],
    r[i.is_worst]?'최대':'',r[i.outlier_test_pass]?'통과':'미통과']);
  const PASS=6;
  const c2=cardOf('아웃라이어 판정 (원장 컬럼 그대로)',
    simpleTable(['기준','시나리오','ΔEVE','기본자본 대비','ΔNII','최대','판정'],
      rows,{numeric:true,rowClass:r=>eqv(r[PASS],'미통과')?'bad':null}));
  const duty=f.rows.filter(r=>r[i.outlier_duty]!=null);
  if(duty.length){
    const n=el('div','note bad');
    n.textContent='초과 시 의무: '+duty[0][i.outlier_duty];
    c2.appendChild(n)}
  c2.appendChild(el('div','meta',
    '적용 계정 '+f.rows[0][i.framework_version]+' ('+
    f.rows[0][i.framework_status]+') · 충격 출처 '+f.rows[0][i.shock_source]+
    ' · 근거 '+f.rows[0][i.evidence_status]+' · '+f.rows[0][i.citation]));
  c2.appendChild(srcMeta(f));
  root.appendChild(c2);
}
function krGapChart(root){
  const f=almF('alm_repricing_gap');if(!f)return;
  const i=frameIdx(f);
  const rows=f.rows.slice().sort((a,b)=>a[i.seq]-b[i.seq]);
  const c=el('div','card');
  c.appendChild(el('h3',null,'금리개정(리프라이싱) 갭 (<표2> 만기구간)'));
  c.appendChild(bars(rows.map(r=>({label:r[i.bucket],value:r[i.gap],
    tone:r[i.gap]<0?'bad':undefined})),
    {title:null,fmt:fmtMoney}));
  c.appendChild(bars(rows.map(r=>({label:r[i.bucket],value:r[i.cumulative_gap],
    tone:r[i.cumulative_gap]<0?'bad':undefined})),
    {title:'누적 갭',fmt:fmtMoney}));
  c.appendChild(simpleTable(['구간','자산','부채','갭','누적갭'],
    rows.map(r=>[r[i.bucket],r[i.asset],r[i.liability],r[i.gap],
      r[i.cumulative_gap]]),{numeric:true}));
  c.appendChild(srcMeta(f));
  const tb=almF('alm_time_bucket');
  if(tb){const ti=frameIdx(tb);
    c.appendChild(el('div','meta','만기구간 정의 '+tb.rows[0][ti.framework_version]+
      ' · '+tb.rows.length+'구간 · '+tb.rows[0][ti.citation]))}
  root.appendChild(c);
}
function krNmdCard(root){
  const p=almF('alm_nmd_param');
  const k=almF('kr_nmd_category');
  if(p){
    const i=frameIdx(p);
    const rows=p.rows.map(r=>[r[i.nmd_category],r[i.korean],
      pctv(r[i.core_ratio]),pctv(r[i.core_ratio_cap]),
      (r[i.core_ratio]!=null&&r[i.core_ratio_cap]!=null
        &&r[i.core_ratio]>=r[i.core_ratio_cap])?'상한 적용':'',
      numOrDash(r[i.avg_maturity_years],2),
      numOrDash(r[i.avg_maturity_cap_years],2),
      (r[i.avg_maturity_years]!=null&&r[i.avg_maturity_cap_years]!=null
        &&r[i.avg_maturity_years]>=r[i.avg_maturity_cap_years])?'상한 적용':'',
      r[i.slotting_method],r[i.non_core_bucket_label],r[i.evidence_status]]);
    const B1=4,B2=7;
    const c=cardOf('비만기성예금 범주별 코어 (<표3> 상한)',
      simpleTable(['범주','명칭','코어비율','코어 상한','','평균만기(년)',
                   '만기 상한(년)','','배분방법','비코어 배분','근거'],rows,
        {numeric:false,rowClass:r=>(r[B1]||r[B2])?'warn':null}));
    c.appendChild(srcMeta(p));
    root.appendChild(c)}
  if(k){
    const i=frameIdx(k);
    const rows=k.rows.map(r=>[r[i.account_id],r[i.depositor_type],
      r[i.balance],r[i.is_retail]?'예':'아니오',
      r[i.is_retail_like]?'예':'아니오',
      moneyOrDash(r[i.funding_total_amount]),
      moneyOrDash(r[i.threshold_amount]),
      r[i.has_regular_transaction]?'예':'아니오',
      r[i.category],r[i.rule_code],r[i.evidence_status]]);
    const c=cardOf('범주 판정 (제8항 가)',
      simpleTable(['계정','예금자','잔액','소매','소매 유사','조달총액',
                   '기준금액','정기거래','범주','규칙','근거'],rows,
        {numeric:false}));
    c.appendChild(rawEl('div','meta',T('규칙 적용 근거')+': '+k.rows[0][i.citation]));
    c.appendChild(srcMeta(k));
    root.appendChild(c)}
}
function krRetailScopeCard(root){
  const f=almF('kr_retail_behavioural_scope');
  const cr=almF('kr_retail_criteria');
  if(cr){
    const i=frameIdx(cr);
    const c=cardOf('소매 판정 기준 (제9항·제10항)',
      simpleTable(['규칙','기준명','대상','측정','기준금액','비교','연결기준','근거'],
        cr.rows.map(r=>[r[i.rule_code],r[i.rule_name],r[i.applies_to],
          r[i.measure],moneyOrDash(r[i.threshold_amount]),r[i.comparison],
          r[i.consolidation_basis],r[i.evidence_status]])));
    c.appendChild(rawEl('div','meta',cr.rows[0][i.citation]));
    root.appendChild(c)}
  if(!f)return;
  const i=frameIdx(f);
  const m=new Map();
  f.rows.forEach(r=>{
    const key=r[i.behaviour_class]+' · '+(r[i.in_scope]?'대상':'제외')+' · '+
      (r[i.treatment]||'-');
    const cur=m.get(key)||{n:0,amt:0};
    cur.n+=1;cur.amt+=(r[i.notional]||0);m.set(key,cur)});
  const rows=[...m.entries()].sort((a,b)=>b[1].amt-a[1].amt)
    .map(([k2,v])=>[k2,v.n,v.amt]);
  const c=cardOf('행동옵션 표준화 적합도 판정',
    simpleTable(['행동유형 · 대상여부 · 처리','건수','명목'],rows,{numeric:true}));
  const outs=f.rows.filter(r=>!r[i.in_scope]&&r[i.excluded_reason]!=null);
  if(outs.length){
    const m2=new Map();
    outs.forEach(r=>m2.set(r[i.excluded_reason],(m2.get(r[i.excluded_reason])||0)+1));
    c.appendChild(el('div','meta','제외 사유: '+[...m2.entries()]
      .map(([k2,v])=>k2+' '+v+'건').join(' · ')))}
  c.appendChild(srcMeta(f));
  root.appendChild(c);
}
function krAutoOptionCard(root){
  const f=almF('kr_auto_option_param');if(!f)return;
  const i=frameIdx(f);
  const c=cardOf('자동금리옵션 계수 (제11항)',
    simpleTable(['계정','코드','명칭','값','단위','적용','근거'],
      f.rows.map(r=>[r[i.framework_version],r[i.param_code],r[i.param_name],
        numOrDash(r[i.value]),r[i.value_unit],r[i.application],
        r[i.evidence_status]])));
  c.appendChild(el('div','note warn',
    '옵션 계약 인벤토리(계약별 종류·행사금리·내재변동성) 원장이 저장소에 '+
    '없어 재평가를 산출하지 않는다. 계수만 등재돼 있고 ΔEVE 에 옵션 리스크가 '+
    '더해지지 않았다.'));
  c.appendChild(rawEl('div','meta',f.rows[0][i.citation]));
  c.appendChild(srcMeta(f));
  root.appendChild(c);
}
function krGovernanceCard(root){
  const f=almF('kr_irrbb_governance');if(!f)return;
  const i=frameIdx(f);
  const rows=f.rows.map(r=>[r[i.requirement_code],r[i.clause],r[i.requirement],
    r[i.responsible_body],r[i.frequency_text],
    numOrDash(r[i.min_count_per_year]),numOrDash(r[i.count_in_period]),
    r[i.last_fulfilled_date]||'-',
    r[i.is_fulfilled]===null?'미판정':(r[i.is_fulfilled]?'이행':'미이행'),
    r[i.verdict_reason]||'']);
  const V=8;
  const c=cardOf('관리체계 이행 (제15항~제20항)',
    simpleTable(['요건','조문','내용','책임주체','주기','최소횟수','기간내 횟수',
                 '최근 이행','판정','사유'],rows,
      {numeric:false,rowClass:r=>eqv(r[V],'미이행')?'bad':(eqv(r[V],'미판정')?'warn':null)}));
  c.appendChild(srcMeta(f));
  root.appendChild(c);
}
function krDisclosureCard(root){
  const t6=almF('disc_irrbb_table6');
  if(t6){
    const i=frameIdx(t6);
    const c=cardOf('<표6> 금리리스크 수준 공시',table(t6));
    const blank=t6.rows.filter(r=>r[i.value]==null&&r[i.blank_reason]!=null);
    if(blank.length){
      const m=new Map();
      blank.forEach(r=>m.set(r[i.blank_reason],(m.get(r[i.blank_reason])||0)+1));
      const n=el('div','note warn');
      n.textContent='공란 '+blank.length+'칸. 사유: '+[...m.entries()]
        .map(([k,v])=>k+' '+v+'칸').join(' · ');
      c.appendChild(n)}
    const adj=t6.rows.filter(r=>r[i.is_adjustable]===false).length;

    c.appendChild(srcMeta(t6));
    root.appendChild(c)}
  const q=almF('disc_irrbb_table7_qualitative');
  if(q){
    const i=frameIdx(q);
    const rows=q.rows.map(r=>[r[i.item_no],r[i.item_name],
      r[i.is_optional]?'선택':'필수',
      r[i.is_disclosed]?'작성':'미작성',
      r[i.input_by]||'-',r[i.approved_by]||'-',r[i.approved_date]||'-',
      r[i.is_approved]?'승인':'미승인']);
    const D2=3,A=7;
    const c=cardOf('<표7> 정성공시 8항목',
      simpleTable(['번호','항목','구분','작성','입력자','승인자','승인일','승인'],
        rows,{numeric:false,
          rowClass:r=>(eqv(r[D2],'미작성')||eqv(r[A],'미승인'))?'warn':null}));
    c.appendChild(srcMeta(q));
    root.appendChild(c)}
  const qn=almF('disc_irrbb_table7_quantitative');
  if(qn){
    const i=frameIdx(qn);
    const c=cardOf('<표7> 정량공시',
      simpleTable(['코드','항목','값','단위','기준','공시','근거'],
        qn.rows.map(r=>[r[i.item_code],r[i.item_name],numOrDash(r[i.value],2),
          r[i.value_unit],r[i.basis]||'-',r[i.is_disclosed]?'공시':'미공시',
          r[i.evidence_status]])));
    c.appendChild(srcMeta(qn));
    root.appendChild(c)}
}
function krIrrbbCharts(root){
  root.appendChild(almSources(KR_IRRBB_TABLES,
    '국내 감독기준 [별표 9-1] 금리리스크 산출기준(개정 2026.1.29)의 화면이다. '+
    'BCBS 계정으로 낸 산출은 ALM > 금리리스크 화면에 있다. 두 화면은 같은 '+
    '엔진을 쓰되 적용 계정이 다르므로 섞어 읽지 않는다.'));
  if(!almHas(root,['alm_irrbb_result','alm_rate_shock_param']))return;
  krOutlierCard(root);
  krFrameworkTable(root);
  krGapChart(root);
  krNmdCard(root);
  krRetailScopeCard(root);
  krAutoOptionCard(root);
  krGovernanceCard(root);
  krDisclosureCard(root);
  root.appendChild(almEvidence(KR_IRRBB_TABLES));
}
const krIrrbbScreen=screenOf({
  charts:krIrrbbCharts,
  tables:[['금리충격 계수','alm_rate_shock_param'],
          ['충격후 금리 하한','alm_post_shock_floor'],
          ['만기구간 정의','alm_time_bucket'],
          ['금리개정 갭','alm_repricing_gap'],
          ['소매 행동옵션 범위','kr_retail_behavioural_scope'],
          ['관리체계 이행','kr_irrbb_governance']]});

/* ══════════════ 내부등급법 추정 ═══════════════════════════════════════ */

const IRB_COMMON=['crm_estimation_run','crm_estimation_param','crm_input_floor',
  'crm_moc_component','crm_irb_scope','crm_dev_sample'];

/* 추정 실행 원장 한 줄을 화면 위에 편다. 관측기간·최소요건·MoC·하한·검토기한이
   한 화면에서 같이 보여야 그 추정치를 쓸 수 있는지 판단할 수 있다. */
function irbRunCard(root,param){
  const f=almF('crm_estimation_run');if(!f)return;
  const i=frameIdx(f);
  const rows=f.rows.filter(r=>r[i.parameter]===param);
  if(!rows.length){root.appendChild(el('div','note',
    '추정 실행 원장에 '+param+' 행이 없다.'));return}
  const MEET=5;
  const c=cardOf(param+' 추정 실행',
    simpleTable(['세그먼트','익스포저군','방법','관측기간','최소요건','충족',
                 'MoC','하한 적용','미해소 입력','차기 검토','상태'],
      rows.map(r=>[r[i.segment],r[i.exposure_class],r[i.method],
        numOrDash(r[i.observation_years],1)+'년',
        numOrDash(r[i.min_observation_years],1)+'년',
        r[i.meets_minimum]===null?'미판정':(r[i.meets_minimum]?'충족':'미달'),
        r[i.moc_status]||'-',
        r[i.floor_applied]?('적용 · 건 '+numOrDash(r[i.n_floor_binding])):'미적용',
        r[i.unresolved_inputs]||'-',r[i.next_review_due]||'-',r[i.status]]),
      {numeric:false,rowClass:r=>eqv(r[MEET],'미달')?'bad':
        (eqv(r[MEET],'미판정')?'warn':null)}));
  c.appendChild(el('div','meta',
    '부도 정의 '+(rows[0][i.default_definition]||'-')+
    ' · 모집단 정합 '+(rows[0][i.population_alignment]||'-')+
    ' · 검토주기 '+numOrDash(rows[0][i.review_interval_months])+'개월'));
  c.appendChild(srcMeta(f));
  root.appendChild(c);
}
/* 하한 원장. 값이 비어 있으면 그 자리를 비워 두고 하한이 걸리지 않았다는
   사실을 남긴다. 화면이 기본값을 채우면 산출과 화면이 다른 하한을 말한다. */
function irbFloorCard(root,param){
  const f=almF('crm_input_floor');if(!f)return;
  const i=frameIdx(f);
  const rows=f.rows.filter(r=>r[i.parameter]===param);
  if(!rows.length)return;
  const ST=4;
  const c=cardOf(param+' 입력 하한 원장',
    simpleTable(['계정','익스포저군','담보유형','하한값','상태','근거 판정','비고'],
      rows.map(r=>[r[i.framework_version],r[i.exposure_class],
        r[i.collateral_type]||'-',
        r[i.floor_value]==null?'(비어 있음)':pctv(r[i.floor_value],3),
        r[i.floor_status],r[i.evidence_status],r[i.note]||'']),
      {numeric:false,rowClass:r=>eqv(r[ST],'미확인')?'warn':null}));
  c.appendChild(srcMeta(f));
  root.appendChild(c);
}
/* 원시추정 → 하한 → MoC → 최종의 단계별 폭포. 단계값은 전부 원장 컬럼이다. */
function irbWaterfall(root,f,i,rows,label,fmt){
  if(!rows.length)return;
  const bar=el('div','toolbar');
  const keys=rows.map(r=>r[i.segment]+(i.grade!==undefined?' · '+r[i.grade]:''));
  const sel=almSelect(bar,'대상',keys,keys[0]);
  const pane=el('div');
  function draw(){
    pane.innerHTML='';
    const r=rows[keys.indexOf(sel.value)];
    if(!r)return;
    const raw=r[i.raw_estimate];
    const steps=[];
    if(r[i.after_floor]!=null)steps.push({label:'하한 적용',
      delta:r[i.after_floor]-raw});
    if(r[i.seasoning_addon]!=null&&r[i.seasoning_addon]!==0)
      steps.push({label:'경과효과 가산',delta:r[i.seasoning_addon]});
    if(r[i.after_moc]!=null&&r[i.after_floor]!=null)
      steps.push({label:'MoC 가산',delta:r[i.after_moc]-r[i.after_floor]});
    if(r[i.final_applied]!=null&&r[i.after_moc]!=null&&
       r[i.final_applied]!==r[i.after_moc])
      steps.push({label:'기타 조정',delta:r[i.final_applied]-r[i.after_moc]});
    pane.appendChild(waterfall(steps,raw,{title:label+' 단계별 폭포',
      fmt:fmt}));
    const rowsx=[['원시추정',fmt(raw)],
      ['하한값',r[i.floor_value]==null?'(비어 있음)':fmt(r[i.floor_value])],
      ['하한 적용 후',r[i.after_floor]==null?'-':fmt(r[i.after_floor])],
      ['하한이 물었는가',r[i.floor_binding]?'예':'아니오'],
      ['MoC',r[i.moc_amount]==null?'-':fmt(r[i.moc_amount])],
      ['MoC 적용 후',r[i.after_moc]==null?'-':fmt(r[i.after_moc])],
      ['최종 적용값',r[i.final_applied]==null?'-':fmt(r[i.final_applied])]];
    pane.appendChild(simpleTable(['단계','값'],rowsx));
  }
  sel.onchange=draw;draw();
  const c=cardOf(label+' 추정 단계',null);
  c.appendChild(bar);c.appendChild(pane);c.appendChild(srcMeta(f));
  root.appendChild(c);
}
function irbMocCard(root,param){
  const f=almF('crm_moc_component');if(!f)return;
  const i=frameIdx(f);
  const rows=f.rows.filter(r=>r[i.parameter]===param);
  if(!rows.length)return;
  const AV=6;
  const c=cardOf(param+' MoC 구성요소',
    simpleTable(['세그먼트','등급','원인','점추정','MoC','산식','모수 확보'],
      rows.map(r=>[r[i.segment],r[i.grade]||'-',r[i.moc_driver],
        numOrDash(r[i.point_estimate],5),numOrDash(r[i.moc_amount],5),
        r[i.moc_formula]||'-',r[i.param_available]?'확보':'미확보']),
      {numeric:false,rowClass:r=>eqv(r[AV],'미확보')?'warn':null}));
  c.appendChild(srcMeta(f));
  root.appendChild(c);
}

function pdEstimateScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(['crm_pd_estimate','crm_pd_yearly_dr'].concat(IRB_COMMON),
    '등급별 장기평균 부도율과 그 재료가 되는 연도별 실적이다. 하한·MoC 적용 '+
    '전후 값이 원장에 각각 있으므로 어느 단계에서 값이 움직였는지 볼 수 있다.'));
  if(!almHas(root,['crm_pd_estimate']))return;
  const f=almF('crm_pd_estimate'),i=frameIdx(f);
  const g=el('div','grid');
  const bind=f.rows.filter(r=>r[i.floor_binding]).length;
  const moc=f.rows.filter(r=>r[i.moc_amount]>0).length;
  [['추정 등급 수',String(f.rows.length),''],
   ['하한이 문 등급',String(bind),bind?'warn':'good'],
   ['MoC 가산 등급',String(moc),''],
   ['관측기간',(f.rows[0][i.observation_years]==null?'-':
     numOrDash(f.rows[0][i.observation_years],1)+'년'),'']]
  .forEach(([k,v,t])=>{const c=el('div','card kpi');
    c.appendChild(el('div','lab',k));c.appendChild(el('div','val '+t,v));
    g.appendChild(c)});
  root.appendChild(g);

  const rows=f.rows.slice().sort((a,b)=>String(a[i.grade])<String(b[i.grade])?-1:1);
  const c1=cardOf('등급별 PD 추정',
    simpleTable(['세그먼트','등급','추정방법','산출기준','차주수','부도수',
                 '원시추정','하한','하한 적용','MoC','최종 적용','익스포저'],
      rows.map(r=>[r[i.segment],r[i.grade],r[i.estimation_method],
        r[i.estimation_basis],r[i.n_obligors],r[i.n_defaults],
        pctv(r[i.raw_estimate],3),
        r[i.floor_value]==null?'(비어 있음)':pctv(r[i.floor_value],3),
        r[i.floor_binding]?'적용':'',
        numOrDash(r[i.moc_amount],5),pctv(r[i.final_applied],3),
        r[i.exposure_amount]]),
      {numeric:false,rowClass:r=>eqv(r[8],'적용')?'warn':null}));
  c1.appendChild(srcMeta(f));
  root.appendChild(c1);

  root.appendChild(hbars(rows.map(r=>({label:r[i.segment]+' · '+r[i.grade],
    value:+((r[i.final_applied]||0)*100).toFixed(3),
    sub:'원시 '+pctv(r[i.raw_estimate],3),
    tone:r[i.floor_binding]?'warn':undefined})),
    {title:'등급별 최종 적용 PD (%)',money:false,src:srcMeta(f)}));

  const y=almF('crm_pd_yearly_dr');
  if(y){
    const yi=frameIdx(y);
    const segs=[...new Set(y.rows.map(r=>r[yi.segment]))];
    const bar=el('div','toolbar');
    const ssel=almSelect(bar,'세그먼트',segs,segs[0]);
    const pane=el('div');
    function draw(){
      pane.innerHTML='';
      const sub=y.rows.filter(r=>r[yi.segment]===ssel.value);
      const grades=[...new Set(sub.map(r=>r[yi.grade]))].sort();
      const years=[...new Set(sub.map(r=>r[yi.cohort_year]))].sort();
      const matrix=grades.map(gr=>years.map(yr=>{
        const r=sub.find(x=>x[yi.grade]===gr&&x[yi.cohort_year]===yr);
        return r?r[yi.default_rate]:null}));
      pane.appendChild(bars3d(matrix,grades,years,
        {title:'등급 × 코호트연도 실적 부도율',
         fmt:v=>pctv(v,2)}));
      const out=sub.filter(r=>r[yi.in_estimation_sample]===false);
      if(out.length)pane.appendChild(el('div','meta',
        '추정표본 제외 관측 '+out.length+'행 (연도 '+
        [...new Set(out.map(r=>r[yi.cohort_year]))].join(' · ')+')'));
    }
    ssel.onchange=draw;draw();
    const c=cardOf('연도별 실적 부도율',null);
    c.appendChild(bar);c.appendChild(pane);c.appendChild(srcMeta(y));
    root.appendChild(c)}

  irbWaterfall(root,f,i,rows,'PD',v=>pctv(v,4));
  irbFloorCard(root,'PD');
  irbMocCard(root,'PD');
  irbRunCard(root,'PD');
  const ds=almF('crm_dev_sample');
  if(ds){const di=frameIdx(ds);
    const M=6;
    root.appendChild(cardOf('개발표본과 최소 관측기간',
      simpleTable(['모형','세그먼트','관측 시작','관측 종료','관측연수',
                   '최소요건','충족','관측수','부도수','부도율','목표정의','근거'],
        ds.rows.map(r=>[r[di.model_id],r[di.segment],r[di.observation_start],
          r[di.observation_end],numOrDash(r[di.observation_years],1),
          numOrDash(r[di.min_observation_years],1),
          r[di.meets_minimum]?'충족':'미달',r[di.n_obs],r[di.n_default],
          pctv(r[di.default_rate],2),r[di.target_definition],
          r[di.evidence_status]]),
        {numeric:false,rowClass:r=>eqv(r[M],'미달')?'bad':null}),
      '최소 관측기간 요건은 원장 컬럼이며 개정 전 판본 값이라는 사실이 '+
      '근거 판정에 실려 있다.'));
  }
  root.appendChild(almEvidence(['crm_input_floor','crm_estimation_param',
    'crm_irb_scope','crm_dev_sample']));
}

function lgdEstimateScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(['crm_lgd_estimate','crm_lgd_discount_rate',
    'crm_recovery_history','crm_default_observation'].concat(IRB_COMMON),
    '회수곡선과 담보유형별 LGD, 경기침체 LGD, 하한이 문 자리, 관측중단의 영향을 '+
    '한 화면에서 본다. 회수곡선은 회수이력 원장 전량 집계다.'));
  if(!almHas(root,['crm_lgd_estimate']))return;
  const f=almF('crm_lgd_estimate'),i=frameIdx(f);
  const g=el('div','grid');
  f.rows.forEach(r=>{
    const c=el('div','card kpi');
    c.appendChild(el('div','lab',r[i.segment]+' 최종 적용 LGD'));
    c.appendChild(el('div','val '+(r[i.floor_binding]?'warn':''),
      pctv(r[i.final_applied],2)));
    c.appendChild(el('div','sub','장기 부도가중평균 '+
      pctv(r[i.longrun_default_weighted_lgd],2)+' · 경기침체 '+
      pctv(r[i.downturn_lgd],2)));
    c.appendChild(el('div','ln','관측중단 '+numOrDash(r[i.n_censored])+'건 · '+
      '종결 '+numOrDash(r[i.n_closed])+'건'));
    g.appendChild(c)});
  root.appendChild(g);

  const c1=cardOf('LGD 추정 (관측중단 처리 전후)',
    simpleTable(['세그먼트','할인율','할인율 근거','부도건수','종결','관측중단',
                 '중단 제외 LGD','중단 포함 LGD','차이','장기평균','경기침체',
                 '하한','하한 적용','MoC','최종'],
      f.rows.map(r=>[r[i.segment],pctv(r[i.discount_rate],2),
        r[i.discount_rate_status],r[i.n_defaults],r[i.n_closed],r[i.n_censored],
        pctv(r[i.lgd_excl_censored],2),pctv(r[i.lgd_incl_censored],2),
        numOrDash(r[i.censoring_impact],4),
        pctv(r[i.longrun_default_weighted_lgd],2),pctv(r[i.downturn_lgd],2),
        r[i.floor_value]==null?'(비어 있음)':pctv(r[i.floor_value],2),
        r[i.floor_binding]?'적용':'',numOrDash(r[i.moc_amount],4),
        pctv(r[i.final_applied],2)])));
  c1.appendChild(srcMeta(f));
  root.appendChild(c1);

  const R=D.irb&&D.irb.recovery_curve;
  if(R&&R.length){
    const segs=[...new Set(R.map(x=>x.segment))];
    const bar=el('div','toolbar');
    const sel=almSelect(bar,'세그먼트',segs,segs[0]);
    const pane=el('div');
    function draw(){
      pane.innerHTML='';
      const sub=R.filter(x=>x.segment===sel.value)
        .sort((a,b)=>a.month-b.month);
      pane.appendChild(areaLine(
        sub.map(x=>+(x.cum_recovery_rate*100).toFixed(2)),
        {label:'누적 회수율 (%)'}));
    }
    sel.onchange=draw;draw();
    const c=cardOf('회수곡선',null);
    c.appendChild(bar);c.appendChild(pane);
    c.appendChild(el('div','meta','회수이력 원장 전량 '+
      D.irb.recovery_rows.toLocaleString()+'행 · 부도건 '+
      D.irb.recovery_defaults.toLocaleString()+'건 집계'));
    root.appendChild(c)}

  const obs=almF('crm_default_observation');
  if(obs){
    const oi=frameIdx(obs);
    const m=new Map();
    obs.rows.forEach(r=>{
      const k=r[oi.collateral_type]||'(무담보)';
      const cur=m.get(k)||{n:0,sum:0,est:0};
      cur.n+=1;cur.sum+=(r[oi.lgd_realized]||0);cur.est+=(r[oi.lgd_estimated]||0);
      m.set(k,cur)});
    const rows=[...m.entries()].sort((a,b)=>b[1].n-a[1].n)
      .map(([k,v])=>[k,v.n,pctv(v.est/v.n,2),pctv(v.sum/v.n,2),
        numOrDash(v.sum/v.n-v.est/v.n,4)]);
    root.appendChild(cardOf('담보유형별 실현 LGD 대 추정 LGD',
      simpleTable(['담보유형','부도건수','추정 평균','실현 평균','편의'],rows),
      '담보유형은 부도관측 원장 컬럼이다. 편의는 실현에서 추정을 뺀 값이며 '+
      '양수가 과소추정이다.'));
    const C=D.irb&&D.irb.censoring;
    if(C&&C.length){
      root.appendChild(cardOf('관측중단 현황',
        simpleTable(['세그먼트','관측상태','건수','부도시 익스포저'],
          C.map(x=>[x.segment,x.status,x.n,x.ead]),{numeric:true}),
        '워크아웃이 끝나지 않은 건을 제외하고 추정하면 회수가 긴 건이 빠져 '+
        'LGD 가 낮게 나온다. 위 추정표는 두 방식을 모두 싣는다.'))}
  }
  irbWaterfall(root,f,i,f.rows,'LGD',v=>pctv(v,3));
  irbFloorCard(root,'LGD');
  irbMocCard(root,'LGD');
  irbRunCard(root,'LGD');
  const dr=almF('crm_lgd_discount_rate');
  if(dr){const di=frameIdx(dr);
    root.appendChild(cardOf('회수 할인율',
      simpleTable(['세그먼트','회수범위','할인율','산정근거','무위험금리 출처',
                   '베타 출처','추정기간','입력출처','근거 판정'],
        dr.rows.map(r=>[r[di.segment],r[di.recovery_scope],
          pctv(r[di.discount_rate],2),r[di.basis],r[di.rf_source],
          r[di.beta_source],r[di.estimation_period],r[di.input_source],
          r[di.evidence_status]]))))}
}

function ccfEstimateScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(['crm_ccf_estimate','crm_ccf_backtest',
    'crm_facility_drawdown_history'].concat(IRB_COMMON),
    '상품유형별 CCF 실측과 적용값, 관측설계(코호트 대 고정시계), 분모 이상치 '+
    '처리 건수, 부도율과 EAD 의 상관에 따른 추가 보수화 여부를 본다.'));
  if(!almHas(root,['crm_ccf_estimate']))return;
  const f=almF('crm_ccf_estimate'),i=frameIdx(f);
  const EX=10;
  const c1=cardOf('CCF 추정',
    simpleTable(['세그먼트','CCF 유형','관측설계','산출기준','관측연수','한도수',
                 '유효','원시추정','경기침체','하한','하한 적용','MoC','최종',
                 '상관계수','추가 보수화'],
      f.rows.map(r=>[r[i.segment],r[i.ccf_type],r[i.observation_design],
        r[i.estimation_basis],numOrDash(r[i.observation_years],1),
        r[i.n_facilities],r[i.n_valid],pctv(r[i.raw_estimate],2),
        r[i.downturn_applied]?pctv(r[i.downturn_ccf],2):'미적용',
        r[i.floor_value]==null?'(비어 있음)':pctv(r[i.floor_value],2),
        r[i.floor_binding]?'적용':'',numOrDash(r[i.moc_amount],4),
        pctv(r[i.final_applied],2),numOrDash(r[i.pd_ead_correlation],3),
        r[i.extra_conservatism_required]?'필요':'불필요']),
      {numeric:false,rowClass:r=>eqv(r[14],'필요')?'warn':null}));
  c1.appendChild(el('div','meta',
    '분모 0 건 '+f.rows.reduce((a,r)=>a+(r[i.n_zero_denominator]||0),0)+
    ' · 분모 음수 건 '+f.rows.reduce((a,r)=>a+(r[i.n_negative_denominator]||0),0)+
    ' · CCF 0 미만 '+f.rows.reduce((a,r)=>a+(r[i.n_ccf_below_zero]||0),0)+
    ' · CCF 1 초과 '+f.rows.reduce((a,r)=>a+(r[i.n_ccf_above_one]||0),0)+
    ' · 제외 익스포저 '+fmtMoney(f.rows.reduce((a,r)=>
      a+(r[i.excluded_exposure_amount]||0),0))));
  c1.appendChild(el('div','meta',
    '부도 후 추가인출 처리 '+(f.rows[0][i.post_default_drawdown_treatment]||'-')+
    ' · 자체추정 허용 '+(f.rows[0][i.self_estimation_allowed]?'예':'아니오')));
  c1.appendChild(srcMeta(f));
  root.appendChild(c1);
  const dsg=new Map();
  f.rows.forEach(r=>{const k=r[i.observation_design]||'-';
    dsg.set(k,(dsg.get(k)||0)+1)});
  root.appendChild(hbars([...dsg.entries()].map(([k,v])=>({label:k,value:v})),
    {title:'관측설계별 추정 건수',money:false,src:srcMeta(f)}));
  const b=almF('crm_ccf_backtest');
  if(b){
    const bi=frameIdx(b);
    root.appendChild(cardOf('CCF 유형·등급별 실측 대 적용',
      simpleTable(['CCF 유형','등급대','한도수','기준시 인출','기준시 미인출',
                   '부도시 인출','실측 CCF','적용 CCF','편의','판정'],
        b.rows.map(r=>[r[bi.ccf_type],r[bi.grade_band],r[bi.n_facilities],
          r[bi.drawn_at_ref],r[bi.undrawn_at_ref],r[bi.drawn_at_default],
          pctv(r[bi.ccf_realized_mean],2),pctv(r[bi.ccf_applied],2),
          numOrDash(r[bi.bias],4),
          judgeCell(r[bi.pass_flag],r[bi.judgment_status])]),
        {numeric:false,rowClass:r=>judgeTone(r[9])}),
      '판정 임계는 내부기준이며 원장 crm_backtest_criteria 에 있다. '+
      '임계가 비어 있으면 미판정으로 둔다.'));
    root.appendChild(hbars(b.rows.map(r=>({
      label:r[bi.ccf_type]+' · '+r[bi.grade_band],
      value:+((r[bi.ccf_realized_mean]||0)*100).toFixed(2),
      sub:'적용 '+pctv(r[bi.ccf_applied],1),
      tone:(r[bi.ccf_realized_mean]||0)>(r[bi.ccf_applied]||0)?'warn':undefined})),
      {title:'실측 CCF (%) · 적용값 대비',money:false,src:srcMeta(b)}))}
  irbWaterfall(root,f,i,f.rows,'CCF',v=>pctv(v,3));
  irbFloorCard(root,'CCF');
  irbMocCard(root,'CCF');
  irbRunCard(root,'CCF');
}

function defaultedLgdScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(['crm_defaulted_lgd','crm_default_observation',
    'crm_recovery_history'],
    '부도자산의 예상손실 최적추정치(ELBE)와 부도자산 LGD 다. 개별충당금과 '+
    '부분상각 합계와의 비교가 원장에 있고, 최적추정치가 더 작으면 정당화 '+
    '대상으로 표시된다.'));
  if(!almHas(root,['crm_defaulted_lgd']))return;
  const f=almF('crm_defaulted_lgd'),i=frameIdx(f);
  const g=el('div','grid');
  f.rows.forEach(r=>{
    const c=el('div','card kpi');
    c.appendChild(el('div','lab',r[i.segment]+' ELBE'));
    c.appendChild(el('div','val '+(r[i.justification_required]?'bad':''),
      pctv(r[i.elbe],2)));
    c.appendChild(el('div','sub','부도자산 LGD '+pctv(r[i.lgd_in_default],2)+
      ' · 예상외손실 가산 '+numOrDash(r[i.unexpected_loss_addon],4)));
    c.appendChild(el('div','ln','미종결 부도 '+numOrDash(r[i.n_defaulted_open])+'건'));
    g.appendChild(c)});
  root.appendChild(g);
  const J=6;
  const c1=cardOf('ELBE 와 개별충당금 + 부분상각 비교',
    simpleTable(['세그먼트','ELBE 금액','개별충당금','부분상각','합계','차액',
                 '정당화 필요','증빙','산출방법','상태'],
      f.rows.map(r=>[r[i.segment],r[i.elbe_amount],r[i.specific_provision],
        r[i.partial_writeoff],
        (r[i.specific_provision]||0)+(r[i.partial_writeoff]||0),
        r[i.shortfall],r[i.justification_required]?'필요':'불필요',
        r[i.justification_ref]||'(없음)',r[i.elbe_method],r[i.status]]),
      {numeric:false,rowClass:r=>eqv(r[J],'필요')?'bad':null}));
  c1.appendChild(srcMeta(f));
  root.appendChild(c1);
  const obs=almF('crm_default_observation');
  if(obs){
    const oi=frameIdx(obs);
    /* 이 화면은 경과월 분포와 산출방법만 싣는다. 곡선 자체는 곡선 원장
       (crm_beel_curve)이 만들고 BEEL·PLGD 화면이 그린다. 두 화면이 같은
       곡선을 각자 그리면 두 벌이 된다. */
    const open=obs.rows.filter(r=>r[oi.workout_complete]===false);
    const m=new Map();
    open.forEach(r=>{const k=r[oi.months_since_default];
      m.set(k,(m.get(k)||0)+1)});
    const pts=[...m.entries()].sort((a,b)=>a[0]-b[0]);
    if(pts.length){
      const c=cardOf('미종결 부도의 경과월 분포',
        bars(pts.map(([k,v])=>({label:k+'개월',value:v})),
          {fmt:v=>fmtNum(v)}),
        '미종결 부도관측 '+open.length+'건의 부도 후 경과월 분포다.');
      /* 산출방법은 원장 값이다. 화면이 지은 문장만 옮기고 원장 값은 원문
         그대로 잇는다. */
      c.appendChild(rawEl('div','meta',
        T('산출방법')+': '+
        (f.rows.length?f.rows[0][i.elbe_method]:T('(원장 없음)'))));
      root.appendChild(c)}
    const cure=obs.rows.filter(r=>hasv(r[oi.censoring_status],'정상화'));
    root.appendChild(cardOf('정상화(cure) 인식',
      simpleTable(['관측상태','건수','평균 실현 LGD'],
        [...new Set(obs.rows.map(r=>r[oi.censoring_status]))].map(st=>{
          const sub=obs.rows.filter(r=>r[oi.censoring_status]===st);
          return [st,sub.length,pctv(sub.reduce((a,r)=>
            a+(r[oi.lgd_realized]||0),0)/sub.length,2)]})),
      cure.length?('정상화 '+cure.length+'건이 실현 LGD 평균을 끌어내린다.')
        :'정상화로 분류된 관측이 원장에 없다.'));
  }
  root.appendChild(cardOf('PLGD 는 어디에 있나',null,
    'PLGD(Potential LGD)는 BEEL 분포의 일정 신뢰수준 극단값이다. 곡선·분모 '+
    '판정·신뢰수준 민감도는 BEEL·PLGD 화면이 낸다. 신뢰수준 q 는 1차자료에 '+
    '없는 내부기준이라 승인 전에는 PLGD 값이 비어 있고, 그 상태도 그 화면이 '+
    '표시한다.'));
}

/* ---- 회수 할인율 (CAPM) ------------------------------------------------ */

/* 할인율 한 칸이 비면 LGD·BEEL 곡선·PLGD가 통째로 산출불가로 멈춘다. 그래서
   관측·추정·승인·적용을 한 화면에 두고 값이 어느 단계에서 왔는지 화면에서
   바로 읽히게 한다. 회귀선은 추정 원장의 절편·기울기를 그대로 긋는다. 화면이
   점에서 다시 회귀하면 원장의 베타와 화면의 선이 갈라져도 드러나지 않는다. */

const CAPM_TABLES=['crm_capm_observation','crm_capm_estimate',
  'crm_lgd_discount_rate','crm_lgd_estimate'];

function capmDiscountScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(CAPM_TABLES,
    '회수 할인율의 관측·추정·승인·적용이다. [별표 3] 184.(1)은 회수기간에 '+
    '따른 할인효과를 고려하라고만 정하고 할인율의 수준·산식·세그먼트 구분을 '+
    '주지 않으므로, 값과 승인 기록이 원장에 함께 있어야 한다.'));
  if(!almHas(root,['crm_capm_estimate','crm_capm_observation',
                   'crm_lgd_discount_rate']))return;
  const e=almF('crm_capm_estimate'),ei=frameIdx(e);
  if(!e.rows.length){
    root.appendChild(el('div','note bad','추정 원장에 행이 없다.'));return}
  const r=e.rows[0];
  const prem=r[ei.market_premium];
  const g=el('div','grid');
  /* 'lab'·'sub' 는 el() 이 옮기는 클래스가 아니므로 T() 를 직접 부른다.
     원장 값(추정 상태·출처)은 옮기지 않고 원문 그대로 붙인다. */
  [['무위험이자율 R_f',pctv(r[ei.riskfree_annual],4),
    T('관측 만기수익률 평균'),''],
   ['시장수익률 R_M',pctv(r[ei.market_return_applied],4),
    TP('출처',String(r[ei.market_return_source]||'-')),''],
   ['위험프리미엄',pctv(prem,4),T('시장수익률에서 무위험이자율을 뺀 값'),
    (prem!=null&&prem<=0)?'bad':''],
   ['베타',numOrDash(r[ei.beta],4),
    TP('표준오차',numOrDash(r[ei.beta_stderr],4)),''],
   ['자기자본비용 k_e',pctv(r[ei.cost_of_equity],4),
    String(r[ei.ke_status]||''),r[ei.cost_of_equity]==null?'bad':'']]
  .forEach(([k,v,s,t])=>{
    const c=el('div','card kpi');
    c.appendChild(rawEl('div','lab',T(k)));
    c.appendChild(el('div','val '+t,v));
    c.appendChild(rawEl('div','sub',s));
    g.appendChild(c)});
  root.appendChild(g);

  /* 산점은 백분율 축으로 그린다. 초과수익률은 소수점 두세 자리라 비율 그대로
     그리면 눈금 라벨이 전부 같은 값으로 찍힌다. 기울기는 축을 같은 배수로
     늘려도 그대로이고 절편만 같은 배수를 곱한다. */
  const o=almF('crm_capm_observation'),oi=frameIdx(o);
  const pts=o.rows.filter(x=>x[oi.excess_market_return]!=null
                          &&x[oi.excess_bank_return]!=null)
    .map(x=>({x:x[oi.excess_market_return]*100,
              y:x[oi.excess_bank_return]*100,
              label:String(x[oi.period])}));
  if(pts.length){
    const c2=cardOf('베타 회귀 (초과수익률 산점과 적합선)',
      scatterXY(pts,{xlabel:T('시장 초과수익률 (백분율)'),
        ylabel:T('은행주 초과수익률 (백분율)'),
        fit:{slope:r[ei.beta],intercept:(r[ei.alpha]||0)*100},
        tick:v=>v.toFixed(1)}));
    c2.appendChild(simpleTable(
      ['관측수','산출대상기간','기울기 (베타)','표준오차','t 값','결정계수',
       '절편 (월)'],
      [[r[ei.n_observations],r[ei.estimation_period],numOrDash(r[ei.beta],4),
        numOrDash(r[ei.beta_stderr],4),numOrDash(r[ei.beta_tstat],2),
        numOrDash(r[ei.beta_r2],4),numOrDash(r[ei.alpha],6)]]));
    c2.appendChild(srcMeta(o));
    root.appendChild(c2)}

  /* 근거 고지. 관측 계열 자체가 합성이라 여기서 나온 베타는 실측 베타와 같은
     칸에 둘 수 없다. 원장의 출처 문구를 그대로 싣는다. */
  const c3=el('div','card');
  c3.appendChild(el('h3',null,'근거와 산출 상태'));
  c3.appendChild(simpleTable(['항목','원장 값'],
    [['무위험이자율 출처',String(r[ei.rf_source]||'-')],
     ['베타 출처',String(r[ei.beta_source]||'-')],
     ['시장수익률 출처',String(r[ei.market_return_source]||'-')],
     ['자기자본비용 상태',String(r[ei.ke_status]||'-')],
     ['근거 판정',String(r[ei.evidence_status]||'-')],
     ['규정 근거',String(r[ei.citation]||'-')],
     ['타행 참고',String(r[ei.reference_note]||'-')]]));
  c3.appendChild(el('div','note warn',
    '이 화면의 베타는 합성 관측으로 낸 추정치다. 관측 가능한 은행 주가 계열이 '+
    '원장에 없어 결정론 합성 표본으로 회귀했고, 근거 판정이 그 사실을 든다. '+
    '실측 베타로 읽지 않는다.'));
  root.appendChild(c3);

  /* 회수유형별 할인율. 값이 원장에 들어가는 경로는 승인 함수 하나뿐이므로
     값·승인자·승인일이 같은 행에 있다. 승인자 칸이 비면 값도 없어야 한다. */
  const d=almF('crm_lgd_discount_rate'),di=frameIdx(d);
  const AP=6;
  const c4=cardOf('회수유형별 할인율 (승인 기록 포함)',
    simpleTable(['세그먼트','회수유형','할인율','산출근거','근거 판정','값의 근거',
                 '승인자','승인일'],
      d.rows.map(x=>[x[di.segment],x[di.recovery_scope],
        pctv(x[di.discount_rate],4),x[di.basis],x[di.evidence_status],
        x[di.input_source],x[di.approved_by]||'(미승인)',
        x[di.approval_date]||'-']),
      {numeric:false,rowClass:x=>hasv(x[AP],'미승인')?'warn':null}));
  c4.appendChild(srcMeta(d));
  root.appendChild(c4);

  /* 타행 실측 대비. 참고치는 승인 판단의 자료이고 엔진이 읽는 값이 아니다. */
  const c5=cardOf('타행 참고치와의 대비',
    simpleTable(['세그먼트','회수유형','적용 할인율','참고치','차이'],
      d.rows.map(x=>[x[di.segment],x[di.recovery_scope],
        pctv(x[di.discount_rate],4),pctv(x[di.reference_value],4),
        (x[di.discount_rate]==null||x[di.reference_value]==null)?'-'
          :numOrDash((x[di.discount_rate]-x[di.reference_value])*100,4)])),
    '차이는 적용 할인율에서 참고치를 뺀 값이며 단위는 백분율 포인트다.');
  c5.appendChild(rawEl('div','meta',
    T('참고치 근거')+': '+
    String((d.rows.length?d.rows[0][di.reference_citation]:null)||'-')));
  root.appendChild(c5);

  /* 할인율이 실제로 LGD를 열었는지. 승인 상태만 보이고 산출 결과가 안 보이면
     화면이 통제 상태만 말하고 산출물은 말하지 않는 것이 된다. */
  const L=almF('crm_lgd_estimate');
  if(L){const li=frameIdx(L),ST=4;
    root.appendChild(cardOf('할인율 적용 결과 (LGD 산출 상태)',
      simpleTable(['세그먼트','적용 할인율','할인율 상태','원시 추정','산출 상태'],
        L.rows.map(x=>[x[li.segment],pctv(x[li.discount_rate],4),
          x[li.discount_rate_status],pctv(x[li.raw_estimate],2),x[li.status]]),
        {numeric:false,rowClass:x=>eqv(x[ST],'산출불가')?'bad':null}),
      '할인율이 비어 있으면 그 세그먼트 LGD 산출을 건너뛰고 산출불가로 남긴다. '+
      '엔진이 조용히 기본값을 쓰지 않는다.'))}

  root.appendChild(almEvidence(['crm_capm_observation','crm_capm_estimate',
    'crm_lgd_discount_rate']));
}

/* ---- 부도자산 LGD (BEEL 곡선·PLGD) ------------------------------------- */

/* 경과월별 BEEL 곡선, 분모 두 방식 대비, 신뢰수준 민감도, PLGD 대 ELBE,
   185.바의 개별충당금+부분상각 비교를 한 화면에 둔다. 신뢰수준 q 는 1차자료에
   없는 내부기준이라 승인 전에는 PLGD 값이 비고, 그 상태를 화면이 적는다. */

const BEEL_TABLES=['crm_beel_curve','crm_plgd','crm_plgd_sensitivity',
  'crm_defaulted_lgd','crm_lgd_discount_rate'];

function beelPlgdScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(BEEL_TABLES,
    '부도 후 경과월별 예상손실 최적추정치(BEEL) 곡선과 그 곡선의 극단값인 '+
    'PLGD 다. [별표 3] 185.바가 부도자산 예상손실에 예상외 손실 가능성을 추가 '+
    '반영하라고 정하고, 120.가(2) 주4)가 부도자산 예상손실을 그 최적추정치로 '+
    '정한다.'));
  if(!almHas(root,['crm_beel_curve','crm_plgd']))return;
  const c=almF('crm_beel_curve'),ci=frameIdx(c);
  const p=almF('crm_plgd'),pi=frameIdx(p);
  if(!c.rows.length){
    root.appendChild(el('div','note bad','곡선 원장에 행이 없다.'));return}

  /* 판정 카드. 세 판정 모두 원장 컬럼이며 화면이 다시 정하지 않는다. */
  const p0=p.rows.length?p.rows[0]:null;
  const applied=c.rows.filter(x=>x[ci.is_applied_denominator]);
  const g=el('div','grid');
  [['적용 분모',String(applied.length?applied[0][ci.beel_denominator]:'-'),
    T('경과월과 곡선의 순위상관 부호로 판정'),''],
   ['DSF 반영형태',String((p0&&p0[pi.dsf_form])||'미정'),
    T('분포 분위수 대 평균의 변동계수 비교'),''],
   ['신뢰수준 q',(p0?numOrDash(p0[pi.confidence_q],2):'-'),
    String((p0&&p0[pi.confidence_q_status])||'-'),
    (p0&&p0[pi.confidence_q]==null)?'warn':''],
   ['PLGD 산출 상태',String((p0&&p0[pi.status])||'-'),
    T('값이 비면 신뢰수준이 승인되지 않은 것'),
    (p0&&p0[pi.plgd]==null)?'bad':'']]
  .forEach(([k,v,s,t])=>{
    const x=el('div','card kpi');
    x.appendChild(rawEl('div','lab',T(k)));
    x.appendChild(el('div','val '+t,v));
    x.appendChild(rawEl('div','sub',s));
    g.appendChild(x)});
  root.appendChild(g);

  /* 곡선. 적용 분모 쪽만 그린다. 두 분모를 한 그림에 겹치면 어느 쪽이 원장의
     적용값인지 화면에서 사라진다. 대비는 아래 표가 맡는다. */
  const segs=[...new Set(c.rows.map(x=>x[ci.segment]))].sort();
  const bar=el('div','toolbar');
  const sel=almSelect(bar,'세그먼트',segs,segs[0]);
  const pane=el('div');
  function draw(){
    pane.innerHTML='';
    const sub=c.rows.filter(x=>x[ci.segment]===sel.value
                             &&x[ci.is_applied_denominator]
                             &&x[ci.beel_mean]!=null)
      .sort((a,b)=>a[ci.months_since_default]-b[ci.months_since_default]);
    if(!sub.length){
      pane.appendChild(el('div','note bad',
        '이 세그먼트의 적용 분모 곡선이 산출되지 않았다.'));return}
    pane.appendChild(areaLine(
      sub.map(x=>+(x[ci.beel_mean]*100).toFixed(2)),
      {label:T('BEEL 평균 (백분율)')}));
    const first=sub[0],last=sub[sub.length-1];
    pane.appendChild(simpleTable(
      ['경과월','부도건수','BEEL 평균','관측중단 제외 영향','단조성 판정',
       '순위상관'],
      [[first[ci.months_since_default],first[ci.n_defaults],
        pctv(first[ci.beel_mean],2),numOrDash(first[ci.censoring_impact],4),
        first[ci.monotonicity_verdict],
        numOrDash(first[ci.monotonicity_rho],4)],
       [last[ci.months_since_default],last[ci.n_defaults],
        pctv(last[ci.beel_mean],2),numOrDash(last[ci.censoring_impact],4),
        last[ci.monotonicity_verdict],
        numOrDash(last[ci.monotonicity_rho],4)]]));
}
  sel.onchange=draw;draw();
  const c1=cardOf('경과월별 BEEL 곡선 (적용 분모)',null);
  c1.appendChild(bar);c1.appendChild(pane);c1.appendChild(srcMeta(c));
  root.appendChild(c1);

  /* 분모 두 방식 대비. 원장이 두 분모를 모두 산출하고 적용 표시만 다르다. */
  const key=new Map();
  c.rows.forEach(x=>{
    const k=x[ci.segment]+'||'+x[ci.beel_denominator];
    const cur=key.get(k);
    if(!cur||x[ci.months_since_default]>cur[ci.months_since_default])
      key.set(k,x)});
  const AP=2,VD=3;
  const c2=cardOf('분모 두 방식 대비',
    simpleTable(['세그먼트','분모구분','적용','단조성 판정','순위상관',
                 '유의확률','마지막 경과월 BEEL'],
      [...key.entries()].sort().map(([k,x])=>[
        x[ci.segment],x[ci.beel_denominator],
        x[ci.is_applied_denominator]?'적용':'',
        x[ci.monotonicity_verdict],numOrDash(x[ci.monotonicity_rho],4),
        numOrDash(x[ci.monotonicity_pvalue],4),pctv(x[ci.beel_mean],2)]),
      {numeric:false,
       rowClass:x=>eqv(x[VD],'단조증가아님')?'warn':(eqv(x[AP],'적용')?'good':null)}),
    '분모를 부도시 익스포저로 두면 할인 되감기 항이 사라져 곡선이 경과월에 '+
    '따라 올라간다. 잔여익스포저로 두면 분모도 함께 줄어 곡선이 무너지는 '+
    '세그먼트가 생긴다. 판정은 순위상관 부호이며 원장 컬럼이다.');
  root.appendChild(c2);

  /* 신뢰수준 민감도. q 는 승인 대상이므로 화면이 고르지 않는다. */
  const S=almF('crm_plgd_sensitivity');
  if(S&&S.rows.length){
    const si=frameIdx(S);
    const c3=cardOf('신뢰수준 q 민감도',
      simpleTable(['세그먼트','신뢰수준 q','PLGD','소요자기자본 K',
                   '위험가중자산','최저 q 대비 증가','충당금 소요',
                   '꼬리 관측 최소'],
        S.rows.map(x=>[x[si.segment],numOrDash(x[si.confidence_q],2),
          pctv(x[si.plgd],2),numOrDash(x[si.capital_requirement_k],4),
          moneyOrDash(x[si.rwa]),moneyOrDash(x[si.rwa_delta_vs_lowest_q]),
          moneyOrDash(x[si.provision_requirement]),
          numOrDash(x[si.min_tail_observations])]),
        {numeric:false}));
    c3.appendChild(rawEl('div','meta',
      T('충당금 산출 근거')+': '+String(S.rows[0][si.provision_basis]||'-')));
    c3.appendChild(el('div','note warn',
      '표의 어느 줄도 승인된 값이 아니다. q 는 시뮬레이션이 정해 주는 값이 '+
      '아니고 승인기구 의결이 효력 요건이라, 원장의 신뢰수준 칸은 비어 있다. '+
      '꼬리 관측이 적은 줄은 분위수가 표본 밖 순서통계량에 기댄다.'));
    c3.appendChild(srcMeta(S));
    root.appendChild(c3)}

  /* PLGD 대 ELBE. 예상외 손실 가산은 둘의 차이이며 음수가 될 수 없다. */
  const SS=10;
  const c4=cardOf('PLGD 대 ELBE',
    simpleTable(['세그먼트','미종결 부도','부도상태 익스포저','ELBE','PLGD',
                 '예상외손실 가산','부도자산 LGD','침체가산 배수','반영형태',
                 '소요자기자본 K','산출 상태'],
      p.rows.map(x=>[x[pi.segment],numOrDash(x[pi.n_defaulted_open]),
        moneyOrDash(x[pi.ead_at_default_open]),pctv(x[pi.elbe],2),
        pctv(x[pi.plgd],2),numOrDash(x[pi.unexpected_loss_addon],4),
        pctv(x[pi.lgd_in_default],2),numOrDash(x[pi.dsf],4),
        x[pi.dsf_form]||'-',numOrDash(x[pi.capital_requirement_k],4),
        x[pi.status]]),
      {numeric:false,
       rowClass:x=>hasv(x[SS],'산출불가')?'warn':null}));
  c4.appendChild(rawEl('div','meta',
    T('부도자산 LGD 의 근거')+': '+
    String((p0&&p0[pi.lgd_in_default_basis])||'-')));
  const few=p.rows.filter(x=>x[pi.insufficient_sample]);
  if(few.length)c4.appendChild(el('div','note warn',
    '꼬리 표본이 모자란 세그먼트가 있다. 표본이 모자란 분위수는 순서통계량이 '+
    '표본 밖으로 나가 값이 관측에 기대지 않는다.'));
  c4.appendChild(srcMeta(p));
  root.appendChild(c4);

  /* 185.바 후단. 비대칭이므로 반대 방향은 입증 대상이 아니다. */
  const JR=6;
  const c5=cardOf('개별충당금 + 부분상각 비교',
    simpleTable(['세그먼트','ELBE 금액','다른 분모 기준 금액','개별충당금',
                 '부분상각','차액','입증 필요','증빙'],
      p.rows.map(x=>[x[pi.segment],moneyOrDash(x[pi.elbe_amount]),
        moneyOrDash(x[pi.elbe_amount_alt_denominator]),
        moneyOrDash(x[pi.specific_provision]),
        moneyOrDash(x[pi.partial_writeoff]),moneyOrDash(x[pi.shortfall]),
        x[pi.justification_required]==null?'미판정'
          :(x[pi.justification_required]?'필요':'불필요'),
        x[pi.justification_ref]||'(없음)']),
      {numeric:false,rowClass:x=>eqv(x[JR],'필요')?'bad':
        (eqv(x[JR],'미판정')?'warn':null)}),
    '최적추정치가 개별충당금과 부분상각 합계보다 작으면 그 정당성을 입증해야 '+
    '한다 ([별표 3] 185.바). 반대 방향은 입증 대상이 아니다. 충당금 자료가 '+
    '원장에 없으면 판정하지 않고 미판정으로 둔다.');
  root.appendChild(c5);

  root.appendChild(almEvidence(['crm_beel_curve','crm_plgd']));
}

function irbGovernanceScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(['crm_model_governance','crm_backtest_result',
    'crm_backtest_criteria','crm_representativeness','crm_lgd_backtest',
    'crm_ccf_backtest','crm_sample_representativeness'],
    '등급별 실적 부도율과 추정 PD 의 대조, LGD·CCF 실적 대비, 대표성 지표, '+
    '연 1회 점검 이행 이력과 승인 기록이다.'));
  const cr=almF('crm_backtest_criteria');
  if(cr){
    const ci=frameIdx(cr);
    const c=cardOf('합격 임계 (내부기준)',
      simpleTable(['기준셋','모수','대상','값','단위','비교','산식','근거',
                   '승인기구','승인자','승인일','근거 판정'],
        cr.rows.map(r=>[r[ci.criteria_set_id],r[ci.param],r[ci.target],
          numOrDash(r[ci.param_value],4),r[ci.param_unit],r[ci.comparator],
          r[ci.threshold_formula],r[ci.basis],r[ci.approval_body]||'-',
          r[ci.approved_by]||'-',r[ci.approved_on]||'-',r[ci.evidence_status]])));
    c.appendChild(el('div','note warn',
      '이 임계는 규정이 정한 값이 아니라 내부기준이다. 승인기구 의결이 효력 '+
      '요건이며, 임계가 비어 있는 항목은 판정하지 않고 미판정으로 둔다.'));
    c.appendChild(srcMeta(cr));
    root.appendChild(c)}
  const b=almF('crm_backtest_result');
  if(b){
    const i=frameIdx(b);
    const IN=9;
    const c=cardOf('사후검증 (적용값 · 실측값 · 허용범위)',
      simpleTable(['모수','세그먼트','등급','연도','표본외','관측수','부도수',
                   '적용 추정값','실측값','범위 안','허용 하한','허용 상한',
                   '검정','유의수준','판정'],
        b.rows.map(r=>[r[i.parameter],r[i.segment],r[i.grade]||'-',
          String(r[i.backtest_year]),r[i.out_of_sample]?'예':'아니오',
          r[i.n_observations],r[i.n_defaults],
          numOrDash(r[i.estimated_value],5),numOrDash(r[i.realised_value],5),
          r[i.inside_range]==null?(r[i.judgment_status]||'미판정'):
            (r[i.inside_range]?'안':'밖'),
          numOrDash(r[i.range_lower],5),numOrDash(r[i.range_upper],5),
          r[i.test_method],numOrDash(r[i.significance_level],3),
          judgeCell(r[i.test_pass],r[i.judgment_status])]),
        {numeric:false,rowClass:r=>eqv(r[IN],'밖')?'bad':(eqv(r[IN],'안')?null:'warn')}));
    c.appendChild(srcMeta(b));
    root.appendChild(c);
    const pd=b.rows.filter(r=>r[i.parameter]==='PD'&&r[i.grade]);
    if(pd.length)root.appendChild(hbars(pd.map(r=>({
      label:r[i.grade]+' · '+r[i.backtest_year],
      value:+((r[i.realised_value]||0)*100).toFixed(3),
      sub:'추정 '+pctv(r[i.estimated_value],3)+' · 상한 '+
        pctv(r[i.range_upper],3),
      tone:r[i.inside_range]===false?'bad':undefined})),
      {title:'등급별 실측 부도율 (%) · 추정과 허용 상한 대비',money:false,
       src:srcMeta(b)}))}
  const lb=almF('crm_lgd_backtest');
  if(lb){
    const i=frameIdx(lb);
    root.appendChild(cardOf('LGD 사후검증',
      simpleTable(['축','구간','부도수','관측중단','추정 평균','실현 평균',
                   '편의','MAE','RMSE','신뢰구간','판정'],
        lb.rows.map(r=>[r[i.segment_axis],r[i.segment_value],r[i.n_defaults],
          r[i.n_censored],pctv(r[i.lgd_estimated_mean],2),
          pctv(r[i.lgd_realized_mean],2),numOrDash(r[i.bias],4),
          numOrDash(r[i.mae],4),numOrDash(r[i.rmse],4),
          numOrDash(r[i.ci_low],4)+' ~ '+numOrDash(r[i.ci_high],4),
          judgeCell(r[i.pass_flag],r[i.judgment_status])]),
        {numeric:false,rowClass:r=>judgeTone(r[10])}),
      '관측중단 처리규칙은 원장 컬럼(censoring_rule)이다.'))}
  const rep=almF('crm_representativeness');
  if(rep){
    const i=frameIdx(rep);
    root.appendChild(cardOf('대표성 지표 (PSI)',
      simpleTable(['모수','세그먼트','축','PSI','추정표본 수','현재 수',
                   '경고 임계','불합격 임계','판정','증빙'],
        rep.rows.map(r=>[r[i.parameter],r[i.segment],r[i.axis],
          numOrDash(r[i.psi],4),r[i.n_estimation],r[i.n_current],
          numOrDash(r[i.warn_threshold],3),numOrDash(r[i.fail_threshold],3),
          r[i.psi]==null?(r[i.judgment_status]||'미판정'):r[i.judgment],
          r[i.evidence]||'-']),
        {numeric:false,
         rowClass:r=>eqv(r[8],'미판정')||eqv(r[8],'기준미승인')?'warn':null})))}
  const gv=almF('crm_model_governance');
  if(gv){
    const i=frameIdx(gv);
    const OV=8;
    root.appendChild(cardOf('연 1회 점검 이행과 승인',
      simpleTable(['모수','세그먼트','모형','승인일','승인자','승인기구',
                   '최근 검토','기한 초과','차기 기한','검토주기(월)',
                   '최근 사후검증','검토 횟수','상태'],
        gv.rows.map(r=>[r[i.parameter],r[i.segment],r[i.model_id],
          r[i.approval_date]||'-',r[i.approved_by]||'-',r[i.approval_body]||'-',
          r[i.last_review_date]||'-',r[i.review_overdue]?'초과':'',
          r[i.next_review_due]||'-',numOrDash(r[i.review_interval_months]),
          r[i.last_backtest_date]||'-',numOrDash(r[i.n_reviews]),r[i.status]]),
        {numeric:false,rowClass:r=>eqv(r[7],'초과')?'bad':null}),
      gv.rows[0][i.citation]||''))}
}

/* ══════════════ LGD·EAD 실측 검증 ═════════════════════════════════════ */

function lgdEadBacktestScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(['crm_lgd_backtest','crm_ccf_backtest',
    'crm_default_observation','crm_backtest_criteria'],
    '추정 LGD·CCF 와 실현값의 대조다. 등급·담보별 산점과 편의·MAE, 관측중단 '+
    '건수, CCF 유형별 실측 대 적용을 한 화면에서 본다.'));
  if(!almHas(root,['crm_lgd_backtest','crm_ccf_backtest']))return;
  const lb=almF('crm_lgd_backtest'),i=frameIdx(lb);
  const g=el('div','grid');
  const nfail=lb.rows.filter(r=>r[i.pass_flag]===false).length;
  const nund=lb.rows.filter(r=>r[i.pass_flag]==null).length;
  const cens=lb.rows.reduce((a,r)=>a+(r[i.n_censored]||0),0);
  [['LGD 검증 구간',String(lb.rows.length),''],
   ['미통과',String(nfail),nfail?'bad':'good'],
   ['미판정',String(nund),nund?'warn':'good'],
   ['관측중단 건수',cens.toLocaleString(),cens?'warn':'']]
  .forEach(([k,v,t])=>{const c=el('div','card kpi');
    c.appendChild(el('div','lab',k));c.appendChild(el('div','val '+t,v));
    g.appendChild(c)});
  root.appendChild(g);

  /* 추정 대 실현 산점. 45도선 위쪽이 과소추정이다. */
  const obs=almF('crm_default_observation');
  if(obs){
    const oi=frameIdx(obs);
    const pts=obs.rows.filter(r=>r[oi.lgd_realized]!=null&&r[oi.lgd_estimated]!=null);
    root.appendChild(cardOf('추정 LGD 대 실현 LGD (부도건별)',
      scatter45(pts.map(r=>({x:r[oi.lgd_estimated],y:r[oi.lgd_realized],
        label:r[oi.exposure_id]+' · '+(r[oi.collateral_type]||'무담보'),
        tone:r[oi.censoring_status]&&!eqv(r[oi.censoring_status],'종결')
          ?'warn':undefined}))),
      '가로가 추정, 세로가 실현이다. 대각선 위쪽 점이 과소추정 건이고, '+
      '주황 점은 워크아웃이 끝나지 않은 관측이다. 관측 '+pts.length+'건.'))}

  root.appendChild(hbars(lb.rows.map(r=>({
    label:r[i.segment_axis]+' · '+r[i.segment_value],
    value:+((r[i.bias]||0)*100).toFixed(2),
    sub:'MAE '+numOrDash(r[i.mae],4)+' · 부도 '+r[i.n_defaults]+'건',
    tone:r[i.pass_flag]==null?'warn':(r[i.pass_flag]?undefined:'bad')})),
    {title:'구간별 편의 (%p, 실현 − 추정)',money:false,src:srcMeta(lb)}));

  root.appendChild(cardOf('LGD 실측 검증',
    simpleTable(['축','구간','부도수','관측중단','추정 평균','실현 평균','편의',
                 'MAE','RMSE','t','p','판정','방법'],
      lb.rows.map(r=>[r[i.segment_axis],r[i.segment_value],r[i.n_defaults],
        r[i.n_censored],pctv(r[i.lgd_estimated_mean],2),
        pctv(r[i.lgd_realized_mean],2),numOrDash(r[i.bias],4),
        numOrDash(r[i.mae],4),numOrDash(r[i.rmse],4),
        numOrDash(r[i.t_stat],3),numOrDash(r[i.p_value],4),
        judgeCell(r[i.pass_flag],r[i.judgment_status]),
        r[i.method]]),
      {numeric:false,rowClass:r=>judgeTone(r[11])}),
    '판정 임계는 내부기준(crm_backtest_criteria)이며 규정값이 아니다.'));

  const cb=almF('crm_ccf_backtest');
  if(cb){
    const ci=frameIdx(cb);
    root.appendChild(hbars(cb.rows.map(r=>({
      label:r[ci.ccf_type]+' · '+r[ci.grade_band],
      value:+((r[ci.ccf_realized_mean]||0)*100).toFixed(2),
      sub:'적용 '+pctv(r[ci.ccf_applied],1)+' · 편의 '+numOrDash(r[ci.bias],4),
      tone:r[ci.pass_flag]===false?'bad':undefined})),
      {title:'CCF 유형·등급별 실측 (%)',money:false,src:srcMeta(cb)}));
    root.appendChild(cardOf('CCF 실측 검증',
      simpleTable(['CCF 유형','등급대','한도수','기준시 인출','기준시 미인출',
                   '부도시 인출','실측 CCF','적용 CCF','편의','신뢰구간','판정'],
        cb.rows.map(r=>[r[ci.ccf_type],r[ci.grade_band],r[ci.n_facilities],
          r[ci.drawn_at_ref],r[ci.undrawn_at_ref],r[ci.drawn_at_default],
          pctv(r[ci.ccf_realized_mean],2),pctv(r[ci.ccf_applied],2),
          numOrDash(r[ci.bias],4),
          numOrDash(r[ci.ci_low],3)+' ~ '+numOrDash(r[ci.ci_high],3),
          judgeCell(r[ci.pass_flag],r[ci.judgment_status])]),
        {numeric:false,rowClass:r=>judgeTone(r[10])})))}
}

/* 45도선 산점. 축은 0~1 비율이며 값은 원장 그대로다. */
function scatter45(points){
  /* 위쪽 28px 은 y축 이름 자리다. 눈금 칸에 겹쳐 그리지 않는다. */
  const W=520,H=380,pad=44,padT=28;
  const s=svgEl(W,H,'추정 대 실현 산점');
  const X=v=>pad+Math.max(0,Math.min(1,v))*(W-pad-14);
  const Y=v=>H-pad-Math.max(0,Math.min(1,v))*(H-pad-padT);
  [0,0.25,0.5,0.75,1].forEach(t=>{
    svgNode(s,'line',{x1:X(0),x2:X(1),y1:Y(t),y2:Y(t),stroke:'var(--line)',
      'stroke-width':0.5,'stroke-dasharray':'3 3'});
    svgNode(s,'text',{x:pad-6,y:Y(t)+3,'text-anchor':'end','font-size':9,
      fill:'var(--muted)'},(t*100).toFixed(0)+'%');
    svgNode(s,'text',{x:X(t),y:H-pad+14,'text-anchor':'middle','font-size':9,
      fill:'var(--muted)'},(t*100).toFixed(0)+'%')});
  svgNode(s,'line',{x1:X(0),y1:Y(0),x2:X(1),y2:Y(1),stroke:'var(--accent)',
    'stroke-width':1,'stroke-dasharray':'5 4'});
  points.forEach(p=>{
    const c=svgNode(s,'circle',{cx:X(p.x),cy:Y(p.y),r:2.6,
      fill:'var(--'+(p.tone||'lineage')+')','fill-opacity':0.62});
    c.appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
      p.label+' · 추정 '+(p.x*100).toFixed(1)+'% · 실현 '+(p.y*100).toFixed(1)+'%'});
  svgNode(s,'text',{x:W/2,y:H-8,'text-anchor':'middle','font-size':9,
    fill:'var(--muted)'},'추정');
  svgNode(s,'text',{x:4,y:11,'font-size':9,fill:'var(--muted)'},'실현');
  return chartBox(s,null,null);
}

/* ══════════════ 고객행동모형 추정 ═════════════════════════════════════ */

const BHV_TABLES=['alm_behaviour_model','alm_behaviour_backtest',
  'alm_prepay_observation','alm_early_redemption_observation',
  'alm_prepay_scurve_param','alm_behaviour_param','alm_behaviour_scenario_mult'];

function bhvModelScreen(root){
  reviewNotice(root,'ALM');
  root.appendChild(almSources(BHV_TABLES,
    '조기상환율·중도해지율 모형의 추정 결과다. 수렴하지 못한 포트폴리오는 '+
    '모수가 비어 있고, 그 사실이 화면에 남는다.'));
  if(!almHas(root,['alm_behaviour_model']))return;
  const f=almF('alm_behaviour_model'),i=frameIdx(f);
  const g=el('div','grid');
  const conv=f.rows.filter(r=>r[i.converged]===true).length;
  const fail=f.rows.filter(r=>r[i.converged]===false).length;
  [['추정 대상',String(f.rows.length),''],
   ['수렴',String(conv),''],
   ['수렴 실패',String(fail),fail?'bad':'good'],
   ['헤드라인 채택',String(f.rows.filter(r=>r[i.headline_estimate]).length),'']]
  .forEach(([k,v,t])=>{const c=el('div','card kpi');
    c.appendChild(el('div','lab',k));c.appendChild(el('div','val '+t,v));
    g.appendChild(c)});
  root.appendChild(g);
  const CV=6;
  const c1=cardOf('포트폴리오별 적합 모수',
    simpleTable(['모형','포트폴리오','통화','추정방법','함수형태','관측수',
                 '수렴','R²','적합 상태','헤드라인','모수','메시지','승인자','근거'],
      f.rows.map(r=>[r[i.model],r[i.portfolio_id],r[i.ccy],
        r[i.estimation_method],r[i.functional_form],r[i.n_obs],
        r[i.converged]===null?'미판정':(r[i.converged]?'수렴':'실패'),
        numOrDash(r[i.r_squared],4),r[i.fit_status],
        r[i.headline_estimate]?'채택':'',r[i.params_json]||'(비어 있음)',
        r[i.message]||'',r[i.approved_by]||'(미승인)',r[i.evidence_status]]),
      {numeric:false,rowClass:r=>eqv(r[CV],'실패')?'bad':(eqv(r[CV],'미판정')?'warn':null)}));
  c1.appendChild(srcMeta(f));
  root.appendChild(c1);

  const po=almF('alm_prepay_observation');
  if(po){
    const oi=frameIdx(po);
    const ports=[...new Set(po.rows.map(r=>r[oi.portfolio_id]))];
    const bar=el('div','toolbar');
    const sel=almSelect(bar,'포트폴리오',ports,ports[0]);
    const pane=el('div');
    function draw(){
      pane.innerHTML='';
      const sub=po.rows.filter(r=>r[oi.portfolio_id]===sel.value);
      pane.appendChild(cardOf(null,scatterXY(
        sub.map(r=>({x:r[oi.refi_incentive_bp],y:(r[oi.observed_cpr_annual]||0)*100,
          label:r[oi.obs_month]+' · 계좌 '+fmtNum(r[oi.n_accounts])})),
        {xlabel:'차환유인 (bp)',ylabel:'관측 CPR (%)'}),
        '가로가 계약금리와 시장 차환금리의 차이이고 세로가 관측 조기상환율이다. '+
        '차환유인이 커질수록 CPR 이 오르는 S 자 형태를 확인한다.'));
      pane.appendChild(cardOf(null,scatterXY(
        sub.map(r=>({x:r[oi.wa_seasoning_months],y:(r[oi.observed_cpr_annual]||0)*100,
          label:r[oi.obs_month]})),
        {xlabel:'가중평균 경과월',ylabel:'관측 CPR (%)'}),
        '경과효과 램프다. 대출이 오래될수록 조기상환이 늘어나는 구간을 본다.'));
    }
    sel.onchange=draw;draw();
    const c=cardOf('조기상환 관측',null);
    c.appendChild(bar);c.appendChild(pane);c.appendChild(srcMeta(po));
    root.appendChild(c)}

  const eo=almF('alm_early_redemption_observation');
  if(eo){
    const ei=frameIdx(eo);
    root.appendChild(cardOf('중도해지 관측',
      scatterXY(eo.rows.map(r=>({x:r[ei.rate_gap_bp],
        y:(r[ei.observed_tdrr_annual]||0)*100,
        label:r[ei.portfolio_id]+' · '+r[ei.obs_month]})),
        {xlabel:'금리 격차 (bp)',ylabel:'관측 중도해지율 (%)'}),
      '위약금률이 높은 상품은 같은 금리 격차에서도 해지가 적다. 위약금률은 '+
      '원장 컬럼(penalty_rate)이다.'))}

  const sp=almF('alm_prepay_scurve_param');
  if(sp){
    const si=frameIdx(sp);
    root.appendChild(cardOf('S-curve 모수 원장',
      simpleTable(['모수셋','상품군','함수형태','a','b','c','d','기준금리',
                   '수수료 차감','사용','입력출처','근거','비고'],
        sp.rows.map(r=>[r[si.param_set_id],r[si.product_group],
          r[si.functional_form],numOrDash(r[si.coef_a],4),
          numOrDash(r[si.coef_b],4),numOrDash(r[si.coef_c],4),
          numOrDash(r[si.coef_d],4),r[si.refi_rate_ref],
          r[si.deduct_prepay_fee]?'차감':'미차감',r[si.enabled]?'사용':'미사용',
          r[si.input_source],r[si.evidence_status],r[si.note]||'']))))}
  const mult=almF('alm_behaviour_scenario_mult');
  if(mult){
    const mi=frameIdx(mult);
    root.appendChild(cardOf('시나리오별 승수 (<표4>)',
      simpleTable(['모형','시나리오','승수','방향 규칙','근거','근거 판정'],
        mult.rows.map(r=>[r[mi.model],r[mi.scenario],numOrDash(r[mi.multiplier],2),
          r[mi.direction_rule],r[mi.citation],r[mi.evidence_status]])),
      '회전 시나리오에서는 조기상환 승수와 중도해지 승수가 같은 값이다. '+
      '방향 규칙 컬럼이 그 사실을 담고 있다.'))}
  root.appendChild(almEvidence(BHV_TABLES));
}

function nmdCoreScreen(root){
  reviewNotice(root,'ALM');
  root.appendChild(almSources(['alm_nmd_core_method_compare','alm_nmd_param',
    'alm_nmd_balance_history','kr_nmd_category','alm_nii_result'],
    '비만기성예금 코어비율을 세 추정방법으로 나란히 낸 결과다. <표3> 상한이 '+
    '어디에서 물었는지와 방법별 ΔEVE 영향을 함께 본다.'));
  if(!almHas(root,['alm_nmd_core_method_compare']))return;
  const f=almF('alm_nmd_core_method_compare'),i=frameIdx(f);
  const CAP=7,MCAP=11;
  const c1=cardOf('추정방법별 코어비율과 평균만기',
    simpleTable(['범주','통화','방법','방법 규칙','헤드라인','기준잔액',
                 '원시 코어비율','코어비율','상한','상한 적용','평균만기(년)',
                 '만기 상한','상한 적용','달성 평균만기','코어금액','관측수'],
      f.rows.map(r=>[r[i.nmd_category],r[i.ccy],r[i.method],r[i.method_rule],
        r[i.is_headline]?'채택':'',r[i.base_balance],
        pctv(r[i.core_ratio_raw],2),pctv(r[i.core_ratio],2),
        pctv(r[i.core_ratio_cap],2),r[i.core_cap_binding]?'적용':'',
        numOrDash(r[i.avg_maturity_years],2),
        numOrDash(r[i.avg_maturity_cap_years],2),
        r[i.maturity_cap_binding]?'적용':'',
        numOrDash(r[i.achieved_avg_maturity_years],2),
        r[i.core_amount],r[i.n_obs]]),
      {numeric:false,
       rowClass:r=>(eqv(r[9],'적용')||eqv(r[12],'적용'))?'warn':null}));
  c1.appendChild(srcMeta(f));
  root.appendChild(c1);

  const cats=[...new Set(f.rows.map(r=>r[i.nmd_category]))];
  const methods=[...new Set(f.rows.map(r=>r[i.method]))];
  root.appendChild(cardOf('방법별 코어비율 (%)',
    stackBars(methods.map(m=>({name:m,
      values:cats.map(c=>{const r=f.rows.find(x=>x[i.nmd_category]===c&&
        x[i.method]===m);return r?(r[i.core_ratio]||0)*100:0})})),cats,
      {title:null})));

  const eve=f.rows.filter(r=>r[i.delta_eve_proxy_krw]!=null);
  if(eve.length)root.appendChild(hbars(eve.map(r=>({
    label:r[i.nmd_category]+' · '+r[i.method],
    value:r[i.delta_eve_proxy_krw],
    sub:'충격 '+numOrDash(r[i.shock_bp])+'bp · 코어 '+pctv(r[i.core_ratio],1),
    tone:r[i.is_headline]?undefined:'warn'})),
    {title:'방법별 ΔEVE 영향 (동일 충격 기준)',src:srcMeta(f)}));

  const h=almF('alm_nmd_balance_history');
  if(h){
    const hi=frameIdx(h);
    const catsh=[...new Set(h.rows.map(r=>r[hi.nmd_category]))];
    const bar=el('div','toolbar');
    const sel=almSelect(bar,'범주',catsh,catsh[0]);
    const pane=el('div');
    function draw(){
      pane.innerHTML='';
      const sub=h.rows.filter(r=>r[hi.nmd_category]===sel.value)
        .sort((a,b)=>a[hi.obs_seq]-b[hi.obs_seq]);
      pane.appendChild(areaLine(sub.map(r=>r[hi.avg_balance]),
        {label:'월평잔'}));
      const pt=sub.filter(r=>r[hi.observed_pass_through]!=null);
      if(pt.length)pane.appendChild(areaLine(
        pt.map(r=>+((r[hi.observed_pass_through]||0)*100).toFixed(2)),
        {label:'관측 전가율 (%)',height:150}));
      pane.appendChild(el('div','meta','관측 '+sub.length+'개월'));
    }
    sel.onchange=draw;draw();
    const c=cardOf('잔액 관측과 전가율',null);
    c.appendChild(bar);c.appendChild(pane);c.appendChild(srcMeta(h));
    root.appendChild(c)}

  const p=almF('alm_nmd_param');
  if(p){
    const pi=frameIdx(p);
    root.appendChild(cardOf('전가율 모수',
      simpleTable(['범주','전가율','배분방법','비코어 배분','입력자','승인자',
                   '승인일','근거'],
        p.rows.map(r=>[r[pi.nmd_category],pctv(r[pi.pass_through_beta],2),
          r[pi.slotting_method],r[pi.non_core_bucket_label],
          r[pi.entered_by]||'-',r[pi.approved_by]||'(미승인)',
          r[pi.approved_on]||'-',r[pi.evidence_status]]))))}
  const nii=almF('alm_nii_result');
  if(nii){
    const ni=frameIdx(nii);
    const c=cardOf('ΔNII 산입 범위',
      simpleTable(['시나리오','목표기간(년)','재가격 계약수','제외 계약수',
                   '제외 명목','제외 비율','대차대조표 가정','마진 처리'],
        nii.rows.map(r=>[r[ni.scenario],numOrDash(r[ni.horizon_years],1),
          r[ni.n_repricing_contracts],r[ni.n_excluded_contracts],
          r[ni.excluded_notional],pctv(r[ni.excluded_notional_ratio],2),
          r[ni.balance_sheet_assumption],r[ni.margin_treatment]])));
    root.appendChild(c)}
}

function bhvBacktestScreen(root){
  reviewNotice(root,'ALM');
  root.appendChild(almSources(['alm_behaviour_backtest','alm_behaviour_model',
    'alm_behaviour_param'],
    '표본외 실적 대비 예측이다. 합격 임계는 내부기준이며 규정이 정한 값이 아니다.'));
  if(!almHas(root,['alm_behaviour_backtest']))return;
  const f=almF('alm_behaviour_backtest'),i=frameIdx(f);
  const g=el('div','grid');
  const oot=f.rows.filter(r=>r[i.is_out_of_time]).length;
  const bad=f.rows.filter(r=>eqv(r[i.judgement],'미통과')).length;
  [['검증 대상',String(f.rows.length),''],
   ['표본외 검증',String(oot),''],
   ['미통과',String(bad),bad?'bad':'good'],
   ['승인 완료',String(f.rows.filter(r=>r[i.approved_by]).length),'']]
  .forEach(([k,v,t])=>{const c=el('div','card kpi');
    c.appendChild(el('div','lab',k));c.appendChild(el('div','val '+t,v));
    g.appendChild(c)});
  root.appendChild(g);
  const J=10;
  const c1=cardOf('백테스트 결과',
    simpleTable(['모형','포트폴리오','검증구간','표본외','관측수','실적 평균',
                 '예측 평균','편의','MAE','RMSE','판정','표본내 MAE',
                 '임계 MAE','임계 근거','승인자','승인일','근거'],
      f.rows.map(r=>[r[i.model],r[i.portfolio_id],
        r[i.validation_window_start]+' ~ '+r[i.validation_window_end],
        r[i.is_out_of_time]?'예':'아니오',r[i.n_obs],
        numOrDash(r[i.mean_actual_pp],3),numOrDash(r[i.mean_predicted_pp],3),
        numOrDash(r[i.bias_pp],3),numOrDash(r[i.mae_pp],3),
        numOrDash(r[i.rmse_pp],3),r[i.judgement]||'미판정',
        numOrDash(r[i.in_sample_mae_pp],3),numOrDash(r[i.threshold_mae_pp],3),
        r[i.threshold_basis]||'-',r[i.approved_by]||'(미승인)',
        r[i.approved_on]||'-',r[i.evidence_status]]),
      {numeric:false,rowClass:r=>eqv(r[J],'미통과')?'bad':
        (eqv(r[J],'미판정')?'warn':null)}));
  c1.appendChild(el('div','note warn',
    '합격 임계(MAE)는 내부기준이다. 원장의 threshold_basis 컬럼이 그 근거를 '+
    '담으며, 임계가 비어 있으면 판정하지 않는다.'));
  c1.appendChild(srcMeta(f));
  root.appendChild(c1);
  root.appendChild(hbars(f.rows.map(r=>({
    label:r[i.model]+' · '+r[i.portfolio_id],
    value:+(r[i.mae_pp]||0).toFixed(4),
    sub:'표본내 '+numOrDash(r[i.in_sample_mae_pp],3)+' · 임계 '+
      numOrDash(r[i.threshold_mae_pp],3),
    tone:(r[i.threshold_mae_pp]!=null&&r[i.mae_pp]>r[i.threshold_mae_pp])
      ?'bad':undefined})),
    {title:'표본외 MAE (%p)',money:false,src:srcMeta(f)}));
  root.appendChild(hbars(f.rows.map(r=>({
    label:r[i.model]+' · '+r[i.portfolio_id],
    value:+(r[i.bias_pp]||0).toFixed(4),
    sub:'실적 '+numOrDash(r[i.mean_actual_pp],3)+' · 예측 '+
      numOrDash(r[i.mean_predicted_pp],3),
    tone:r[i.bias_pp]<0?'warn':undefined})),
    {title:'편의 (%p, 실적 − 예측)',money:false,src:srcMeta(f)}));
}

/* 일반 산점. 축 라벨은 호출자가 준다. */
/* `fit` 은 원장이 이미 낸 회귀계수(절편·기울기)를 그대로 받아 직선을 긋는다.
   화면이 점에서 다시 회귀하지 않는다. 다시 하면 추정 원장의 베타와 화면의
   선이 갈라져도 아무도 모른다. `tick` 은 눈금 표기 함수다. */
function scatterXY(points,{xlabel,ylabel,fit,tick}={}){
  /* padT 는 y축 이름이 앉을 자리까지 포함한다. 이름을 눈금 칸에 그리면
     맨 위 눈금 라벨과 겹친다. */
  const W=560,H=330,padL=52,padB=42,padT=28,padR=14;
  const xs=points.map(p=>p.x),ys=points.map(p=>p.y);
  const x0=Math.min(...xs,0),x1=Math.max(...xs,0)||1;
  const y0=Math.min(...ys,0),y1=Math.max(...ys,0)||1;
  const sx=v=>padL+(x1===x0?0.5:(v-x0)/(x1-x0))*(W-padL-padR);
  const sy=v=>H-padB-(y1===y0?0.5:(v-y0)/(y1-y0))*(H-padB-padT);
  const ty=tick||(v=>v.toFixed(1)),tx=tick||(v=>v.toFixed(0));
  const s=svgEl(W,H,(ylabel||'')+' 대 '+(xlabel||''));
  [0,0.25,0.5,0.75,1].forEach(t=>{
    const yv=y0+(y1-y0)*t;
    svgNode(s,'line',{x1:padL,x2:W-padR,y1:sy(yv),y2:sy(yv),
      stroke:'var(--line)','stroke-width':0.5,'stroke-dasharray':'3 3'});
    svgNode(s,'text',{x:padL-6,y:sy(yv)+3,'text-anchor':'end','font-size':9,
      fill:'var(--muted)'},ty(yv));
    const xv=x0+(x1-x0)*t;
    svgNode(s,'text',{x:sx(xv),y:H-padB+14,'text-anchor':'middle','font-size':9,
      fill:'var(--muted)'},tx(xv))});
  points.forEach(p=>{
    const c=svgNode(s,'circle',{cx:sx(p.x),cy:sy(p.y),r:3,
      fill:'var(--'+(p.tone||'accent')+')','fill-opacity':0.6});
    c.appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
      (p.label||'')+' · '+p.x+' → '+p.y.toFixed(2)});
  if(fit&&fit.slope!=null&&fit.intercept!=null){
    const ya=fit.intercept+fit.slope*x0,yb=fit.intercept+fit.slope*x1;
    svgNode(s,'line',{x1:sx(x0),y1:sy(ya),x2:sx(x1),y2:sy(yb),
      stroke:'var(--accent)','stroke-width':1.4,'stroke-dasharray':'5 4'})}
  if(xlabel)svgNode(s,'text',{x:W/2,y:H-6,'text-anchor':'middle','font-size':9,
    fill:'var(--muted)'},xlabel);
  if(ylabel)svgNode(s,'text',{x:4,y:11,'font-size':9,fill:'var(--muted)'},ylabel);
  return chartBox(s,null,null);
}

/* ══════════════ 거액익스포져 ══════════════════════════════════════════ */

const LEX_TABLES=['lex_setting','lex_position','lex_aggregate',
  'lex_connected_group','lex_exemption','lex_lookthrough','lex_substitution',
  'lex_exposure_measure'];

function lexSettingScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(['lex_setting','lex_aggregate'],
    '거액익스포져 산출의 설정 원장이다. 한도율·보고기준·연결차주 판정 임계·'+
    '면제정책이 체계별로 따로 있고, 각 항목에 근거와 근거 판정이 붙는다.'));
  if(!almHas(root,['lex_setting']))return;
  const f=almF('lex_setting'),i=frameIdx(f);
  const fws=[...new Set(f.rows.map(r=>r[i.framework]))];
  const bar=el('div','toolbar');
  const sel=almSelect(bar,'체계',fws,fws[0]);
  const pane=el('div');
  const props=[];
  function draw(){
    pane.innerHTML='';
    const sub=f.rows.filter(r=>r[i.framework]===sel.value);
    const EV=4;
    pane.appendChild(simpleTable(
      ['항목','값','단위','분모','근거 판정','재정의','근거','입력자','승인자',
       '승인일','비고'],
      sub.map(r=>[r[i.param_code],
        r[i.param_value]==null?'(비어 있음)':numOrDash(r[i.param_value],4),
        r[i.param_unit],r[i.denominator_basis],r[i.evidence_status],
        r[i.is_overridden]?'재정의':'',r[i.citation],r[i.input_by]||'-',
        r[i.approved_by]||'(미승인)',r[i.approved_at]||'-',r[i.note]||'']),
      {numeric:false,rowClass:r=>eqv(r[EV],'미확인')?'bad':
        (eqv(r[EV],'재량·미규정')?'warn':null)}));
    const blank=sub.filter(r=>r[i.param_value]==null);
    if(blank.length)pane.appendChild(el('div','note warn',
      '값이 비어 있는 항목 '+blank.length+'개 ('+
      blank.map(r=>r[i.param_code]).join(' · ')+'). 1차자료를 확인하지 못했거나 '+
      '규정이 값을 주지 않는 항목이며, 그 항목은 산출되지 않는다.'));
    const unapproved=sub.filter(r=>!r[i.approved_by]||
      hasv(r[i.approved_by],'미승인'));
    if(unapproved.length)pane.appendChild(el('div','note',
      '승인란이 채워지지 않은 항목 '+unapproved.length+'개. 승인 전에는 이 '+
      '설정으로 낸 산출을 결재에 올릴 수 없다.'));
  }
  sel.onchange=draw;draw();
  const c=cardOf('설정 원장 (체계별)',null);
  c.appendChild(bar);c.appendChild(pane);c.appendChild(srcMeta(f));
  root.appendChild(c);

  /* 값을 바꾸면 무엇이 다시 산출되는지. 화면은 제안만 만들고 값을 바꾸지 않는다. */
  const edit=el('div','card');
  edit.appendChild(el('h3',null,'설정 변경 제안'));
  const eb=el('div','toolbar');
  const codes=[...new Set(f.rows.map(r=>r[i.param_code]))];
  const csel=almSelect(eb,'항목',codes,codes[0]);
  const inp=el('input','input');inp.type='text';inp.style.maxWidth='160px';
  inp.placeholder='제안 값';
  const wl=el('label','meta','제안 값 ');wl.appendChild(inp);eb.appendChild(wl);
  const why=el('input','input');why.type='text';
  why.placeholder='사유 (필수, 원문 확인·감독 지적·정책 결정 등)';
  why.style.flex='1 1 260px';
  const wl2=el('label','meta','사유 ');wl2.appendChild(why);eb.appendChild(wl2);
  const btn=el('button','btn','제안서 만들기');eb.appendChild(btn);
  edit.appendChild(eb);
  const out=el('div');edit.appendChild(out);
  btn.onclick=()=>{
    out.innerHTML='';
    if(STATE.killed){out.appendChild(el('div','note bad',
      '비상정지 중. 제안을 만들지 않는다.'));return}
    if(!why.value.trim()||!inp.value.trim()){
      out.appendChild(el('div','note bad','제안 값과 사유가 모두 필요하다.'));
      return}
    const cur=f.rows.find(r=>r[i.param_code]===csel.value&&
      r[i.framework]===sel.value);
    props.push([sel.value,csel.value,
      cur&&cur[i.param_value]!=null?String(cur[i.param_value]):'(비어 있음)',
      inp.value.trim(),why.value.trim()]);
    out.appendChild(simpleTable(['체계','항목','현재값','제안값','사유'],props));
  };
  root.appendChild(edit);
  root.appendChild(almEvidence(['lex_setting']));
}

function lexAnalysisScreen(root){
  reviewNotice(root,'CRE');
  root.appendChild(almSources(LEX_TABLES,
    '체계별 한도 소진과 보고대상, 대체 전후, 연결그룹, 면제, look-through 귀속을 '+
    '본다. 포지션 원장은 만 행대라 화면에는 표본이 실리고, 순위·분포·합계는 '+
    '파이프라인이 전량을 집계한 값이다.'));
  const L=D.lex;
  if(!L||!L.frameworks||!L.frameworks.length){
    root.appendChild(el('div','note bad','거액익스포져 집계가 payload 에 없다.'));
    return}
  /* 체계 대비. 분모와 기준이 다르므로 한 표에서 나란히 보이되 섞지 않는다. */
  const cmp=cardOf('체계 대비 (분모와 기준이 다르다)',
    simpleTable(['체계','집계단위','분모','분모금액','한도율','한도액',
                 '포지션 수','보고대상','위반','산입액 합','면제액 합','근거'],
      L.frameworks.map(x=>[x.framework,x.aggregation_unit,x.denominator_basis,
        x.denominator_amount,x.limit_pct==null?'(비어 있음)':pctv(x.limit_pct,2),
        x.limit_amount,x.n_positions,x.n_reportable,x.n_breach,
        x.sum_included,x.sum_exempt,x.limit_citation]),
      {numeric:false,rowClass:r=>r[8]>0?'bad':null}));
  root.appendChild(cmp);

  const ag=almF('lex_aggregate');
  if(ag){
    const i=frameIdx(ag);
    const c=cardOf('총액한도',
      simpleTable(['체계','분모','분모금액','거액 기준','거액 건수','분자',
                   '분모 대비 배수','총액한도 배수','한도금액','소진율','위반','근거'],
        ag.rows.map(r=>[r[i.framework],r[i.denominator_basis],
          r[i.denominator_amount],pctv(r[i.large_credit_threshold_pct],1),
          r[i.n_large_credits],r[i.aggregate_numerator],
          numOrDash(r[i.aggregate_ratio],2),
          r[i.aggregate_limit_pct]==null?'(없음)':numOrDash(r[i.aggregate_limit_pct],1),
          moneyOrDash(r[i.aggregate_limit_amount]),
          r[i.aggregate_utilisation]==null?'-':pctv(r[i.aggregate_utilisation],1),
          r[i.breach]?'위반':'',r[i.citation]]),
        {numeric:false,rowClass:r=>eqv(r[10],'위반')?'bad':null}));
    c.appendChild(srcMeta(ag));
    root.appendChild(c)}

  const fws=L.frameworks.map(x=>x.framework);
  const bar=el('div','toolbar');
  const sel=almSelect(bar,'체계',fws,fws[0]);
  const pane=el('div');
  function draw(){
    pane.innerHTML='';
    const meta=L.frameworks.find(x=>x.framework===sel.value);
    const top=L.top[sel.value];
    if(top){
      const ti=frameIdx(top);
      pane.appendChild(hbars(top.rows.map(r=>({
        label:r[ti.group_id]+(r[ti.n_members]>1?' ('+r[ti.n_members]+'개사)':''),
        value:+((r[ti.utilisation]||0)*100).toFixed(1),
        sub:'산입 '+fmtMoney(r[ti.exposure_included])+' · 잔여 '+
          fmtMoney(r[ti.headroom]),
        tone:r[ti.breach]?'bad':(r[ti.reportable]?'warn':undefined)})),
        {title:'상위 익스포저 소진율 (%)',money:false,
         src:srcMeta(top,'모집단 '+meta.n_positions.toLocaleString()+'행 중 상위 15')}));
      const RP=8;
      pane.appendChild(simpleTable(
        ['그룹','구성원','분모금액','대체 전','측정액','면제','산입액','비율',
         '보고대상','한도액','소진율','잔여한도','위반','근거 판정'],
        top.rows.map(r=>[r[ti.group_id],r[ti.n_members],r[ti.denominator_amount],
          r[ti.exposure_pre_crm],r[ti.exposure_measured],r[ti.exposure_exempt],
          r[ti.exposure_included],pctv(r[ti.ratio],2),
          r[ti.reportable]?'대상':'',r[ti.limit_amount],
          pctv(r[ti.utilisation],1),r[ti.headroom],r[ti.breach]?'위반':'',
          r[ti.measure_evidence_status]]),
        {numeric:false,rowClass:r=>eqv(r[12],'위반')?'bad':(eqv(r[RP],'대상')?'warn':null)}));
    }
    pane.appendChild(bars(meta.histogram.map(h=>({
      label:(h.lower*100).toFixed(0)+'%'+(h.upper==null?' 이상':' ~ '+
        (h.upper*100).toFixed(0)+'%'),
      value:h.n,
      tone:h.lower>=1?'bad':(h.lower>=0.9?'warn':undefined)})),
      {title:'소진율 분포 (전량 '+meta.n_positions.toLocaleString()+'행)',
       fmt:v=>fmtNum(v)}));
  }
  sel.onchange=draw;draw();
  const c=cardOf('체계별 소진',null);
  c.appendChild(bar);c.appendChild(pane);
  root.appendChild(c);

  if(L.providers&&L.providers.length){
    const B=3;
    const cc=cardOf('신용위험경감 대체로 익스포저를 받은 보장제공자',
      simpleTable(['보장제공자','대체 유입액','연결 건수','자체 포지션 최대 소진율',
                   '한도 위반'],
        L.providers.map(x=>[x.provider,x.substituted_in,x.n_links,
          x.max_utilisation==null?'(포지션 없음)':pctv(x.max_utilisation,1),
          x.breach===null?'-':(x.breach?'위반':'')]),
        {numeric:false,rowClass:r=>eqv(r[4],'위반')?'bad':null}));
    root.appendChild(cc)}

  const sub=almF('lex_substitution');
  if(sub){
    const si=frameIdx(sub);
    const inel=sub.rows.filter(r=>r[si.substituted_amount]===0);
    const c2=cardOf('대체 전후',
      simpleTable(['원차주','보장제공자','보장유형','대체 전','보장액','대체액',
                   '대체 후','만기 적격','CDS 예외','적격 사유'],
        sub.rows.slice(0,20).map(r=>[r[si.original_counterparty_id],
          r[si.protection_provider_id],r[si.protection_type],
          r[si.exposure_before],r[si.covered_amount],r[si.substituted_amount],
          r[si.exposure_after],r[si.maturity_mismatch_eligible]?'적격':'부적격',
          r[si.cds_exception_applied]?'적용':'',r[si.eligibility_reason]]),
        {numeric:false,rowClass:r=>eqv(r[7],'부적격')?'warn':null}));
    c2.appendChild(el('div','meta','대체가 인정되지 않은 건 '+inel.length+
      ' / 전체 '+sub.rows.length+'. 사유는 적격 사유 컬럼에 있다.'));
    c2.appendChild(srcMeta(sub));
    root.appendChild(c2)}

  if(L.groups&&L.groups.basis){
    const gc=cardOf('연결그룹 구성',
      simpleTable(['연결 근거','거래상대방 수'],
        L.groups.basis.map(x=>[x.basis,x.n]),{numeric:true}));
    gc.appendChild(el('div','meta','그룹 '+L.groups.n_groups.toLocaleString()+
      '개 중 2개사 이상 '+L.groups.n_multi+'개 · 경제적 상호의존 평가 대상 '+
      L.groups.n_review.toLocaleString()+'건'));
    if(L.groups.top)gc.appendChild(table(L.groups.top));
    root.appendChild(gc)}

  const lt=almF('lex_lookthrough');
  if(lt){
    const li=frameIdx(lt);
    const m=new Map();
    lt.rows.forEach(r=>{const k=r[li.attribution_type];
      const cur=m.get(k)||{n:0,amt:0};
      cur.n+=1;cur.amt+=(r[li.attributed_amount]||0);m.set(k,cur)});
    const c3=cardOf('look-through 귀속',
      simpleTable(['귀속 유형','건수','귀속액'],
        [...m.entries()].map(([k,v])=>[k,v.n,v.amt]),{numeric:true}));
    const unknown=lt.rows.filter(r=>eqv(r[li.attribution_type],'무명고객'));
    if(unknown.length)c3.appendChild(el('div','note warn',
      '기초자산을 식별하지 못한 잔여는 무명고객 버킷으로 귀속된다. '+
      unknown.length+'건 · '+fmtMoney(unknown.reduce((a,r)=>
        a+(r[li.attributed_amount]||0),0))+'.'));
    c3.appendChild(el('div','meta','귀속 임계 '+
      moneyOrDash(lt.rows[0][li.threshold_amount])+' · '+
      lt.rows[0][li.citation]));
    c3.appendChild(srcMeta(lt));
    root.appendChild(c3)}

  const ex=almF('lex_exemption');
  if(ex){
    const ei=frameIdx(ex);
    const m=new Map();
    ex.rows.forEach(r=>{const k=r[ei.exemption_type];
      const cur=m.get(k)||{n:0,amt:0,basis:r[ei.basis]};
      cur.n+=1;cur.amt+=(r[ei.exempt_amount]||0);m.set(k,cur)});
    root.appendChild(cardOf('면제',
      simpleTable(['면제 유형','건수','면제액','근거'],
        [...m.entries()].map(([k,v])=>[k,v.n,v.amt,v.basis]),{numeric:true}),
      '면제액은 한도 산입에서 빠진 금액이다. 측정액과 산입액의 차이가 면제액이다.'))}

  if(L.measure&&L.measure.length){
    root.appendChild(hbars(L.measure.map(x=>({label:x.exposure_type,
      value:x.measured,sub:x.n.toLocaleString()+'건'})),
      {title:'익스포저 유형별 측정액'}));}
  root.appendChild(almEvidence(['lex_setting','lex_aggregate','lex_lookthrough']));
}

/* ══════════════ 시뮬레이션 (설명용 산술) ══════════════════════════════ */

/* 억원 단위 입력. 금액 칸과 비율 칸을 한 쌍으로 묶고, 어느 쪽으로 입력했는지
   태그로 남긴다. 반올림으로 두 값이 어긋나지 않도록 증감액을 원본으로 삼고
   비율은 거기서 다시 만든다. */
const EOK=1e8;
function linkedInput(label,base,onChange){
  const st={delta:0,source:'비율'};
  const wrap=el('div');
  wrap.style.cssText='display:flex;gap:6px;align-items:center;flex-wrap:wrap;'+
    'margin:5px 0;font-size:11px';
  const lab=el('span','meta',label);lab.style.minWidth='150px';
  wrap.appendChild(lab);
  const pi=el('input','input');pi.type='number';pi.step='0.5';pi.value='0';
  pi.style.maxWidth='88px';pi.title=label+' 변화율 (%)';
  const ai=el('input','input');ai.type='number';ai.step='100';ai.value='0';
  ai.style.maxWidth='120px';ai.title=label+' 변화액 (억원)';
  const tag=pill('비율 입력');
  function paint(){
    tag.textContent=st.source+' 입력';
    tag.className='pill'+(st.delta?' warn':'')}
  st.refresh=()=>{
    pi.value=base?(st.delta/base*100).toFixed(3):'0';
    ai.value=(st.delta/EOK).toFixed(0);paint()};
  pi.oninput=()=>{st.delta=base*(parseFloat(pi.value)||0)/100;st.source='비율';
    ai.value=(st.delta/EOK).toFixed(0);paint();onChange()};
  ai.oninput=()=>{st.delta=(parseFloat(ai.value)||0)*EOK;st.source='금액';
    pi.value=base?(st.delta/base*100).toFixed(3):'0';paint();onChange()};
  wrap.appendChild(pi);wrap.appendChild(el('span','meta','%'));
  wrap.appendChild(ai);wrap.appendChild(el('span','meta','억원'));
  wrap.appendChild(tag);
  const bs=rawEl('span','meta',TP('기준',fmtMoney(base)));wrap.appendChild(bs);
  st.wrap=wrap;st.base=base;
  return st;
}
/* 격자 표. 셀마다 색을 달리 줘야 요구비율 등고선을 그릴 수 있다. */
function gridTable(rowLabels,colLabels,cells,corner){
  const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
  tr.appendChild(el('th',null,corner||''));
  colLabels.forEach(c=>tr.appendChild(el('th','num',c)));
  th.appendChild(tr);t.appendChild(th);
  const tb=el('tbody');
  rowLabels.forEach((rl,i)=>{
    const x=el('tr');x.appendChild(el('th',null,rl));
    colLabels.forEach((_,j)=>{
      const cell=cells[i][j];
      const td=el('td','num'+(cell.tone?' '+cell.tone:''),cell.text);
      if(cell.title)td.title=cell.title;
      x.appendChild(td)});
    tb.appendChild(x)});
  t.appendChild(tb);w.appendChild(t);
  return w;
}
function simulation(root){
  const S=D.sim;
  if(!S||!S.components){
    root.appendChild(el('div','note bad',
      '시뮬레이션 기준값이 payload 에 없다. 화면을 그리지 않는다.'));return}
  const box=el('div','card');
  box.appendChild(el('h3',null,'입력'));
  const inputs={};
  const comps=S.components;
  let redraw=()=>{};
  /* 총액 입력은 구성요소에 비중대로 나눠 넣는다. 구성요소를 직접 고치면
     총액 칸이 그 합으로 다시 채워진다. 두 방향 모두 같은 값을 가리킨다. */
  const totalRwa=linkedInput('위험가중자산 합계',S.internal_total,()=>{
    comps.forEach(c=>{
      inputs[c.key].delta=S.internal_total?
        totalRwa.delta*c.value/S.internal_total:0;
      inputs[c.key].refresh()});
    redraw()});
  box.appendChild(totalRwa.wrap);
  const compBox=el('div');
  compBox.style.cssText='border-left:2px solid var(--line);padding-left:12px;'+
    'margin:6px 0';
  comps.forEach(c=>{
    inputs[c.key]=linkedInput(c.label,c.value,()=>{
      totalRwa.delta=comps.reduce((a,x)=>a+inputs[x.key].delta,0);
      totalRwa.refresh();redraw()});
    compBox.appendChild(inputs[c.key].wrap)});
  const stdIn=linkedInput('표준방법 산출 합 (하한 분모)',S.standardised_total,
    ()=>redraw());
  compBox.appendChild(stdIn.wrap);
  box.appendChild(compBox);
  const capIn={
    cet1:linkedInput('보통주자본 (CET1)',S.capital.cet1,()=>redraw()),
    at1:linkedInput('기타기본자본 (AT1)',S.capital.at1,()=>redraw()),
    t2:linkedInput('보완자본 (T2)',S.capital.t2,()=>redraw())};
  ['cet1','at1','t2'].forEach(k=>box.appendChild(capIn[k].wrap));
  const levIn=linkedInput('레버리지 익스포저 측정치',
    S.leverage.exposure_measure,()=>redraw());
  box.appendChild(levIn.wrap);
  const btnBar=el('div','toolbar');
  const saveBtn=el('button','btn','이 조정안 저장');
  const resetBtn=el('button','btn','입력 초기화');
  btnBar.appendChild(saveBtn);btnBar.appendChild(resetBtn);
  box.appendChild(btnBar);
  /* 입력은 오른쪽 패싯 패널에, 결과는 왼쪽 본문에 둔다. 패널이 DOM 에서 앞에
     오는 것은 입력 순서(첫 숫자 칸이 위험가중자산 합계)를 지키기 위해서다. */
  const lay=el('div','facets');
  const facet=el('div','facet');facet.appendChild(box);
  const main=el('div','fmain');
  lay.appendChild(facet);lay.appendChild(main);
  root.appendChild(lay);
  const pane=el('div');main.appendChild(pane);
  /* 기준값의 출처는 본문 맨 아래에 둔다. 조작하러 들어온 화면에서
     참조표가 입력보다 먼저 나오면 입력이 한 화면 아래로 밀린다. */
  main.appendChild(cardOf('기준값의 출처',
    simpleTable(['항목','값','출처'],
      [['위험가중자산 (내부산출 합)',fmtMoney(S.internal_total),'파이프라인 rwa'],
       ['표준방법 산출 합',fmtMoney(S.standardised_total),'파이프라인 rwa'],
       ['산출하한 비율',pctv(S.floor_pct,1),'파이프라인 rwa'],
       ['최종 위험가중자산',fmtMoney(S.final_total),'파이프라인 rwa'],
       ['보통주자본',fmtMoney(S.capital.cet1),'자본 스택'],
       ['기타기본자본',fmtMoney(S.capital.at1),'자본 스택'],
       ['보완자본',fmtMoney(S.capital.t2),'자본 스택'],
       ['레버리지 익스포저 측정치',fmtMoney(S.leverage.exposure_measure),
        '파이프라인 leverage']]),
    null));

  const saved=[];

  function state(){
    const parts=comps.map(c=>({key:c.key,label:c.label,
      base:c.value,now:c.value+inputs[c.key].delta}));
    const internal=parts.reduce((a,x)=>a+x.now,0);
    const std=S.standardised_total+stdIn.delta;
    const floorAmt=S.floor_pct*std;
    const addOn=Math.max(0,floorAmt-internal);
    const rwa=internal+addOn;
    const cet1=S.capital.cet1+capIn.cet1.delta;
    const at1=S.capital.at1+capIn.at1.delta;
    const t2=S.capital.t2+capIn.t2.delta;
    const tier1=cet1+at1,total=tier1+t2;
    const exp=S.leverage.exposure_measure+levIn.delta;
    return {parts:parts,internal:internal,std:std,floorAmt:floorAmt,
      addOn:addOn,binding:addOn>0,rwa:rwa,cet1:cet1,at1:at1,t2:t2,
      tier1:tier1,total:total,exposure:exp,
      ratios:{cet1:cet1/rwa,tier1:tier1/rwa,total:total/rwa},
      leverage:exp?tier1/exp:0};
  }
  const TIERS=[['cet1','보통주자본(CET1)'],['tier1','기본자본(Tier1)'],
               ['total','총자본']];
  function bufferRows(st){
    const bufTotal=Object.keys(S.buffers).reduce((a,k)=>a+S.buffers[k],0);
    return TIERS.map(([k,nm])=>{
      const min=S.minimums[k],req=S.required[k],cur=st.ratios[k];
      const zone=cur>=req?'요구 충족':(cur>=min?'완충자본 잠식':'최저비율 미달');
      return [nm,pctv(cur,2),pctv(min,2),pctv(bufTotal,2),pctv(req,2),
        ((cur-req)*100).toFixed(2)+'%p',zone]});
  }
  function draw(){
    pane.innerHTML='';
    const st=state();
    const g=el('div','grid');
    TIERS.forEach(([k,nm])=>{
      const req=S.required[k],min=S.minimums[k],cur=st.ratios[k];
      const before=(k==='cet1'?S.capital.cet1:k==='tier1'?
        S.capital.cet1+S.capital.at1:
        S.capital.cet1+S.capital.at1+S.capital.t2)/S.final_total;
      const c=el('div','card kpi');
      c.appendChild(el('div','lab',nm+' 비율'));
      c.appendChild(el('div','val '+(cur>=req?'good':(cur>=min?'warn':'bad')),
        pctv(cur,2)));
      c.appendChild(el('div','sub','현행 '+pctv(before,2)+' · 요구 '+pctv(req,2)+
        ' · 여유 '+((cur-req)*100).toFixed(2)+'%p'));
      c.appendChild(el('div','ln','원장 cap_stack · 파이프라인 rwa'));
      g.appendChild(c)});
    const lc=el('div','card kpi');
    lc.appendChild(el('div','lab','레버리지비율'));
    lc.appendChild(el('div','val '+(st.leverage>=S.leverage.required?'good':'bad'),
      pctv(st.leverage,2)));
    lc.appendChild(el('div','sub','현행 '+pctv(S.leverage.ratio,2)+' · 요구 '+
      pctv(S.leverage.required,2)));
    g.appendChild(lc);
    pane.appendChild(g);

    /* 2축 민감도 격자. 요구비율 미달 칸을 색으로 표시해 등고선을 대신한다. */
    const rSteps=[-0.10,-0.05,0,0.05,0.10];
    const cSteps=[-0.10,-0.05,0,0.05,0.10];
    const cells=rSteps.map(dr=>cSteps.map(dc=>{
      const internal2=st.internal*(1+dr);
      const rwa2=internal2+Math.max(0,st.floorAmt-internal2);
      const cet2=st.cet1*(1+dc);
      const v=cet2/rwa2;
      return {text:pctv(v,2),
        tone:v>=S.required.cet1?'good':(v>=S.minimums.cet1?'warn':'bad'),
        title:'위험가중자산 '+(dr*100).toFixed(0)+'% · 보통주자본 '+
          (dc*100).toFixed(0)+'% · 최종 RWA '+fmtMoney(rwa2)}}));
    /* 같은 산술을 더 잘게 잘라 표면으로도 그린다. 요구비율 평면 아래로
       가라앉는 구역이 격자보다 한눈에 들어온다. 격자는 정확한 값 때문에 남긴다. */
    const fSteps=[-0.10,-0.075,-0.05,-0.025,0,0.025,0.05,0.075,0.10];
    const dlab=(p,x)=>p+' '+(x>=0?'+':'')+(x*100).toFixed(1).replace(/\.0$/,'')+'%';
    const surf=fSteps.map(dr=>fSteps.map(dc=>{
      const internal2=st.internal*(1+dr);
      const rwa2=internal2+Math.max(0,st.floorAmt-internal2);
      return st.cet1*(1+dc)/rwa2}));
    const both=el('div');
    both.appendChild(surface3d(surf,fSteps.map(x=>dlab('RWA',x)),
      fSteps.map(x=>dlab('CET1',x)),
      {fmt:v=>pctv(v,2),plane:S.required.cet1,planeLabel:'요구비율',
       tone:v=>v>=S.required.cet1?'--good':(v>=S.minimums.cet1?'--warn':'--bad')}));
    both.appendChild(gridTable(rSteps.map(x=>'RWA '+(x>=0?'+':'')+(x*100).toFixed(0)+'%'),
        cSteps.map(x=>'CET1 '+(x>=0?'+':'')+(x*100).toFixed(0)+'%'),cells,
        'Δ'));
    const sc=cardOf('2축 민감도 (보통주자본비율)',both);
    pane.appendChild(sc);

    const Z=6;
    const bc=cardOf('요구비율 층과 도달 구간',
      simpleTable(['계층','조정 후 비율','최저비율','완충자본 합','요구비율',
                   '여유','구간'],bufferRows(st),
        {numeric:false,rowClass:r=>eqv(r[Z],'최저비율 미달')?'bad':
          (eqv(r[Z],'완충자본 잠식')?'warn':null)}));
    bc.appendChild(simpleTable(['완충자본','비율'],
      Object.keys(S.buffers).map(k=>[k,pctv(S.buffers[k],2)])));
    pane.appendChild(bc);

    const fc=cardOf('산출하한 (output floor)',
      simpleTable(['항목','값'],
        [['내부산출 합',fmtMoney(st.internal)],
         ['표준방법 산출 합',fmtMoney(st.std)],
         ['하한 비율',pctv(S.floor_pct,1)],
         ['하한 금액',fmtMoney(st.floorAmt)],
         ['가산액(add-on)',fmtMoney(st.addOn)],
         ['최종 위험가중자산',fmtMoney(st.rwa)],
         ['하한이 무는가',st.binding?'예':'아니오']]));
    if(st.binding)fc.appendChild(el('div','note warn',
      '표준방법 산출의 '+pctv(S.floor_pct,1)+'가 내부산출 합을 넘어 하한이 물었다. '+
      '이 구간에서는 내부산출을 더 줄여도 최종 위험가중자산이 줄지 않는다.'));
    pane.appendChild(fc);

    pane.appendChild(cardOf('구성요소별 조정',
      simpleTable(['구성요소','기준','조정 후','증감','비중(조정 후)','입력 방식'],
        st.parts.map(p=>[p.label,fmtMoney(p.base),fmtMoney(p.now),
          fmtMoney(p.now-p.base),
          pctv(st.internal?p.now/st.internal:0,1),inputs[p.key].source]))));

    /* 파급효과. 자본이 움직이면 기본자본 연동 한도와 금리리스크 분모가 함께
       움직인다. 위험가중자산은 내부자본 필요액을 다시 계산하지 않는다. */
    const rip=[];
    if(S.single_obligor&&S.single_obligor.threshold_value!=null){
      const th=S.single_obligor.threshold_value;
      rip.push(['동일차주 한도액 ('+S.single_obligor.threshold_formula+')',
        fmtMoney(th*(S.capital.cet1+S.capital.at1)),fmtMoney(th*st.tier1),
        fmtMoney(th*st.tier1-th*(S.capital.cet1+S.capital.at1)),
        S.single_obligor.evidence_status])}
    if(S.icaap){
      const av=S.icaap.available_capital+capIn.cet1.delta+capIn.at1.delta+
        capIn.t2.delta;
      rip.push(['ICAAP 가용자본',fmtMoney(S.icaap.available_capital),
        fmtMoney(av),fmtMoney(av-S.icaap.available_capital),'파이프라인 icaap']);
      rip.push(['ICAAP 여유 (가용자본 − 소요 내부자본)',
        fmtMoney(S.icaap.buffer),fmtMoney(av-S.icaap.ec),
        fmtMoney(av-S.icaap.ec-S.icaap.buffer),'파이프라인 icaap'])}
    if(S.irrbb&&S.irrbb.delta_eve!=null){
      const b4=Math.abs(S.irrbb.delta_eve)/(S.capital.cet1+S.capital.at1);
      const af=Math.abs(S.irrbb.delta_eve)/st.tier1;
      rip.push(['금리리스크 ΔEVE / 기본자본 ('+S.irrbb.basis+' · '+
        S.irrbb.scenario+')',pctv(b4,2),pctv(af,2),
        ((af-b4)*100).toFixed(2)+'%p','원장 alm_irrbb_result'])}
    const rc=cardOf('파급효과',
      simpleTable(['연동 항목','현행','조정 후','변화','출처'],rip));
    pane.appendChild(rc);

    /* 목표 역산. 항등식이라 닫힌 해가 있고, 하한이 무는 구간에서 꺾인다. */
    const gs=el('div','card');
    gs.appendChild(el('h3',null,'목표 역산'));
    const gb=el('div','toolbar');
    const tsel=almSelect(gb,'대상 비율',TIERS.map(x=>x[1]),TIERS[0][1]);
    const ti=el('input','input');ti.type='number';ti.step='0.1';
    ti.value=(S.required.cet1*100).toFixed(1);ti.style.maxWidth='100px';
    const wl=el('label','meta','목표 (%) ');wl.appendChild(ti);gb.appendChild(wl);
    gs.appendChild(gb);
    const gout=el('div');gs.appendChild(gout);
    function goal(){
      gout.innerHTML='';
      const key=TIERS[TIERS.map(x=>x[1]).indexOf(tsel.value)][0];
      const cap=key==='cet1'?st.cet1:key==='tier1'?st.tier1:st.total;
      const tgt=(parseFloat(ti.value)||0)/100;
      if(tgt<=0){gout.appendChild(el('div','note','목표 비율을 입력한다.'));return}
      const needRwa=cap/tgt;
      const needCap=tgt*st.rwa;
      const rows=[
        ['위험가중자산으로 맞추기',fmtMoney(needRwa),
         fmtMoney(needRwa-st.rwa),
         needRwa<st.floorAmt?'하한이 물어 도달 불가':'도달 가능'],
        ['자본으로 맞추기',fmtMoney(needCap),fmtMoney(needCap-cap),'도달 가능']];
      gout.appendChild(simpleTable(
        ['방법','필요 수준','현재 대비 증감','판정'],rows));
      if(needRwa<st.floorAmt)gout.appendChild(el('div','note warn',
        '목표 비율을 위험가중자산 축소만으로 맞추려면 '+fmtMoney(needRwa)+
        ' 까지 줄여야 하는데, 산출하한 금액이 '+fmtMoney(st.floorAmt)+
        ' 이라 그 아래로는 내려가지 않는다. 이 구간에서 해가 꺾인다.'));
    }
    tsel.onchange=goal;ti.oninput=goal;goal();
    pane.appendChild(gs);


    if(saved.length){
      const cols=['항목'].concat(saved.map((_,k)=>'조정안 '+(k+1)));
      const keys=[['CET1 비율',x=>pctv(x.ratios.cet1,2)],
        ['Tier1 비율',x=>pctv(x.ratios.tier1,2)],
        ['총자본 비율',x=>pctv(x.ratios.total,2)],
        ['레버리지비율',x=>pctv(x.leverage,2)],
        ['최종 위험가중자산',x=>fmtMoney(x.rwa)],
        ['하한 가산',x=>fmtMoney(x.addOn)],
        ['보통주자본',x=>fmtMoney(x.cet1)],
        ['기본자본',x=>fmtMoney(x.tier1)],
        ['총자본',x=>fmtMoney(x.total)]];
      pane.appendChild(cardOf('조정안 비교',
        simpleTable(cols,keys.map(([nm,fn])=>[nm].concat(saved.map(fn)))),
        '저장은 이 화면 안에서만 이뤄지고 원장에 쓰지 않는다. 승인·제출값이 '+
        '아니기 때문이다. 화면을 닫으면 사라진다.'))}
  }
  redraw=draw;
  saveBtn.onclick=()=>{saved.push(state());draw()};
  resetBtn.onclick=()=>{
    [totalRwa,stdIn,levIn,capIn.cet1,capIn.at1,capIn.t2]
      .concat(comps.map(c=>inputs[c.key]))
      .forEach(x=>{x.delta=0;x.source='비율';x.refresh()});
    draw()};
  draw();
}

/* ══════════════ 한도관리 ══════════════════════════════════════════════ */

/* 차원 코드를 한국어로 옮기는 사전은 한도 정의 원장이다. 화면에서 다시 적으면
   한도가 늘었을 때 화면만 옛 이름을 쓴다. */
function limitDimLabel(){
  const d=almF('lim_limit_definition');
  const m={};
  if(d){const i=frameIdx(d);
    d.rows.forEach(r=>{m[r[i.scope_key]]=r[i.limit_type]})}
  return m;
}
function limitObligorIndex(){
  const ob=almF('rdm_obligor');
  const m={};
  if(ob){const i=frameIdx(ob);
    ob.rows.forEach(r=>{m[r[i.obligor_id]]={sector:r[i.sector],
      country:r[i.country],asset_class:r[i.asset_class]}})}
  return m;
}
function limitsScreen(root){
  const f=D.limits_full||D.limits;
  const i=frameIdx(f);
  const dimLab=limitDimLabel();
  const lab=d=>dimLab[d]||d;

  const bySev={};f.rows.forEach(r=>{const k=r[i.severity];
    bySev[k]=(bySev[k]||0)+1});
  const headroom=r=>(r[i.threshold]||0)-(r[i.exposure]||0);
  const neg=f.rows.filter(r=>headroom(r)<0);
  const g=el('div','grid');
  [['위반 (BREACH 이상)',(bySev.BREACH||0)+(bySev.CRITICAL||0),'bad'],
   ['경보 (WARN)',bySev.WARN||0,'warn'],
   ['한도 내 (OK)',bySev.OK||0,'good'],
   ['잔여한도 음수',neg.length,neg.length?'bad':'good'],
   ['차원',new Set(f.rows.map(r=>r[i.dimension])).size,'']]
  .forEach(([l,v,t])=>{
    const c=el('div','card kpi');c.appendChild(el('div','lab',l));
    c.appendChild(el('div','val '+t,String(v)));g.appendChild(c)});
  root.appendChild(g);

  /* --- 콘솔. 왼쪽은 전량 격자(행마다 소진율 막대), 오른쪽은 선택 행의 상세.
     격자는 필터 칩과 정렬로 움직이고 행을 고르면 서랍이 바뀐다. --- */
  const d=almF('lim_limit_definition');
  const di=d?frameIdx(d):null;
  const defOf=id=>d?d.rows.find(r=>r[di.limit_id]===id):null;
  const obIdx=limitObligorIndex();
  const ex=almF('rdm_exposure');
  const dims=[...new Set(f.rows.map(r=>r[i.dimension]))];
  const con=el('div','console');
  const left=el('div');
  const cbar=el('div','cbar');
  const st={dim:'',sev:'',sort:'util',sel:null};
  const chipRow=(items,key)=>{
    const box=el('div','chips');box.style.margin='0';
    items.forEach(([v,t])=>{const c=rawEl('button','chip'+(st[key]===v?' on':''),t);
      c.type='button';c.onclick=()=>{st[key]=v;draw()};box.appendChild(c)});
    return box};
  left.appendChild(cbar);
  const gridBox=el('div','cgrid');left.appendChild(gridBox);
  const below=el('div');below.style.cssText='display:grid;gap:12px;grid-template-columns:minmax(0,1fr) minmax(0,1fr)';
  left.appendChild(below);
  con.appendChild(left);
  const drawer=el('div','drawer');con.appendChild(drawer);splitGrid(con);
  root.appendChild(con);

  function visible(){
    let rows=f.rows.filter(r=>(!st.dim||r[i.dimension]===st.dim)&&
      (!st.sev||(st.sev==='ALERT'?r[i.severity]!=='OK':r[i.severity]===st.sev)));
    if(st.sort==='util')rows=rows.slice().sort((a,b)=>b[i.utilisation]-a[i.utilisation]);
    else if(st.sort==='head')rows=rows.slice().sort((a,b)=>headroom(a)-headroom(b));
    else rows=rows.slice().sort((a,b)=>String(a[i.limit]).localeCompare(String(b[i.limit])));
    return rows;
  }
  function draw(){
    cbar.innerHTML='';
    cbar.appendChild(rawEl('span',null,T('차원')));
    cbar.appendChild(chipRow([['',T('전체')]].concat(dims.map(x=>[x,lab(x)])),'dim'));
    cbar.appendChild(rawEl('span',null,T('상태')));
    cbar.appendChild(chipRow([['',T('전체')],['ALERT','BREACH · WARN'],['BREACH','BREACH'],
      ['WARN','WARN'],['OK','OK']],'sev'));
    cbar.appendChild(rawEl('span',null,T('정렬')));
    cbar.appendChild(chipRow([['util',T('소진율')+' ↓'],['head',T('잔여')+' ↑'],['id',T('한도')]],'sort'));
    const keys=rawEl('span','keys');
    [['J','K',T('이동')],['Enter',null,T('상세')]].forEach(([a,b2,t])=>{
      const k1=rawEl('kbd',null,a);keys.appendChild(k1);
      if(b2){keys.appendChild(document.createTextNode('/'));keys.appendChild(rawEl('kbd',null,b2))}
      keys.appendChild(document.createTextNode(' '+t+' '))});
    cbar.appendChild(keys);
    const rows=visible();
    if(!st.sel||!rows.includes(st.sel))st.sel=rows[0]||null;
    gridBox.innerHTML='';
    const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
    const cols=[['한도',''],['차원',''],['버킷',''],['익스포저','num'],['한도액','num'],
      ['소진율','num'],['상태','']];
    cols.forEach(([c,cls])=>tr.appendChild(el('th',cls||null,c)));
    th.appendChild(tr);t.appendChild(th);
    const tb=el('tbody');
    rows.forEach(r=>{
      const tone=limitTone(r[i.severity]);
      const x=el('tr',(tone==='good'?'':tone)+(r===st.sel?' on':''));
      x.appendChild(el('td','mono',r[i.limit]));
      x.appendChild(el('td',null,lab(r[i.dimension])));
      x.appendChild(el('td',null,r[i.bucket]));
      x.appendChild(el('td','num',fmtMoney(r[i.exposure])));
      x.appendChild(el('td','num',fmtMoney(r[i.threshold])));
      const tu=el('td','num');
      const bar=el('span','ubar');
      const cap=1.2,u=r[i.utilisation]||0;
      const fill=el('i',tone==='good'?'':tone);
      fill.style.width=(Math.min(u,cap)/cap*100).toFixed(1)+'%';bar.appendChild(fill);
      const m1=el('em','soft');m1.style.left=(0.9/cap*100).toFixed(1)+'%';bar.appendChild(m1);
      const m2=el('em');m2.style.left=(1/cap*100).toFixed(1)+'%';bar.appendChild(m2);
      bar.title=T('경영 경계와 한도선');
      tu.appendChild(bar);tu.appendChild(rawEl('span','mono',' '+pctv(u,1)));
      x.appendChild(tu);
      const ts=el('td');ts.appendChild(pill(r[i.severity],tone==='good'?'good':tone));x.appendChild(ts);
      x.onclick=()=>{st.sel=r;draw()};
      tb.appendChild(x)});
    t.appendChild(tb);w.appendChild(t);gridBox.appendChild(w);
    gridBox.appendChild(rawEl('div','meta',
      `${T('표시')} ${rows.length} / ${f.total.toLocaleString()}${T('건')} · ${T('원장')} ${f.table||'limits'}`));
    drawDrawer();
  }
  function drawDrawer(){
    drawer.innerHTML='';
    const r=st.sel;if(!r)return;
    const tone=limitTone(r[i.severity]);
    const c1=el('div','card');
    c1.appendChild(rawEl('div','meta',r[i.limit]));
    c1.appendChild(rawEl('div',null,lab(r[i.dimension])+' · '+r[i.bucket])).style.fontWeight='700';
    const big=rawEl('div','big '+(tone==='good'?'':tone),pctv(r[i.utilisation],1));
    c1.appendChild(big);
    const kv=el('div','kv');
    [['익스포저',fmtMoney(r[i.exposure])],['한도액',fmtMoney(r[i.threshold])],
     ['잔여',fmtMoney(headroom(r))],['심각도',r[i.severity]]].forEach(([k,v])=>{
      kv.appendChild(rawEl('b',null,T(k)));kv.appendChild(rawEl('span',null,v))});
    c1.appendChild(kv);
    drawer.appendChild(c1);
    /* 정의. 근거·승인 기록은 정의 원장에서 그대로 읽는다. */
    const def=defOf(r[i.limit]);
    const c2=el('div','card');
    c2.appendChild(el('h3',null,'한도 정의'));
    if(def){const kv2=el('div','kv');
      [['유형',def[di.limit_type]],['근거 구분',def[di.basis]],
       ['임계값',(def[di.threshold_value]==null?'(비어 있음)':fmtNum(def[di.threshold_value]))+' '+def[di.threshold_unit]],
       ['산식',def[di.threshold_formula]],['승인기구',def[di.approval_body]||'-'],
       ['승인일',def[di.approved_on]||'(미승인)'],['근거 판정',def[di.evidence_status]]]
      .forEach(([k,v])=>{kv2.appendChild(rawEl('b',null,T(k)));
        kv2.appendChild(rawEl('span',(eqv(k,'근거 판정')&&!eqv(v,'원문확인'))?'warn':'',String(v)))});
      c2.appendChild(kv2);
      c2.appendChild(rawEl('div','meta',def[di.citation]));
    }else c2.appendChild(el('div','note','이 한도의 정의 행이 정의 원장에 없다.'));
    drawer.appendChild(c2);
    const act=el('div','toolbar');
    const b1=el('button','btn','예외 신청 (결재 필요)');b1.type='button';
    const b2=el('button','btn','한도 재산출 제안');b2.type='button';
    act.appendChild(b1);act.appendChild(b2);
    b1.onclick=b2.onclick=()=>{gotoScreen('예외·조치')};
    drawer.appendChild(act);
    below.innerHTML='';
    /* 버킷을 채우는 차주. 차원마다 축이 다르므로 원장을 골라 잇는다. */
    if(ex){const xi=frameIdx(ex);
      const dcode=r[i.dimension],bkt=r[i.bucket];
      const keyOf=x=>{
        if(dcode==='asset_class')return x[xi.asset_class];
        if(dcode==='rating')return x[xi.rating];
        const o=obIdx[x[xi.obligor_id]];
        return o?o[dcode]:null};
      const rows=ex.rows.filter(x=>keyOf(x)===bkt);
      const c3=el('div','card');
      c3.appendChild(el('h3',null,'상위 기여 차주'));
      if(!rows.length)c3.appendChild(el('div','note',
        '이 버킷을 채우는 익스포저를 원장에서 찾지 못했다. 축 컬럼이 익스포저·차주 원장에 없다.'));
      else{
        const m=new Map();
        rows.forEach(x=>{const k=x[xi.obligor_id];
          const cur=m.get(k)||{ead:0,n:0,rating:x[xi.rating]};
          cur.ead+=(x[xi.ead]||0);cur.n+=1;m.set(k,cur)});
        const top=[...m.entries()].sort((a,b2)=>b2[1].ead-a[1].ead).slice(0,8);
        const tot=rows.reduce((a,x)=>a+(x[xi.ead]||0),0);
        c3.appendChild(barList(top.map(([k,v])=>({label:k,value:v.ead,
          sub:v.rating+' · '+pctv(tot?v.ead/tot:0,1)}))));
        c3.appendChild(rawEl('div','meta',`${T('원장')} rdm_exposure · ${T('버킷 내 익스포저')} ${TC(rows.length,'건')} · EAD ${fmtMoney(tot)}`))}
      below.appendChild(c3)}
    /* 차원 × 상태 건수 */
    const c4=el('div','card');
    c4.appendChild(el('h3',null,'차원 × 상태'));
    const sevs=['BREACH','WARN','OK'];
    const hm=el('div','hm');hm.style.gridTemplateColumns='auto repeat(3,minmax(0,1fr))';
    hm.appendChild(rawEl('span','hh',''));
    sevs.forEach(sv=>hm.appendChild(rawEl('span','hh',sv)));
    dims.forEach(dm=>{hm.appendChild(rawEl('span','hr',lab(dm)));
      sevs.forEach(sv=>{const n=f.rows.filter(x=>x[i.dimension]===dm&&
        (sv==='BREACH'?limitBreached(x[i.severity]):x[i.severity]===sv)).length;
        const cell=rawEl('span','hc',String(n));
        if(n&&sv!=='OK')cell.style.background='color-mix(in srgb, var(--'+(sv==='BREACH'?'bad':'warn')+') 22%, transparent)';
        if(dm===r[i.dimension])cell.style.outline='1px solid var(--accent)';
        cell.onclick=()=>{st.dim=dm;st.sev=sv;draw()};cell.style.cursor='pointer';
        hm.appendChild(cell)})});
    c4.appendChild(hm);
    below.appendChild(c4);
  }
  /* 키보드. J/K 로 행을 오가고 Enter 는 상세(서랍)로 초점을 옮긴다. */
  gridBox.tabIndex=0;
  gridBox.onkeydown=e=>{
    const rows=visible();const k=rows.indexOf(st.sel);
    if(e.key==='j'||e.key==='J'||e.key==='ArrowDown'){st.sel=rows[Math.min(rows.length-1,k+1)];draw();e.preventDefault()}
    else if(e.key==='k'||e.key==='K'||e.key==='ArrowUp'){st.sel=rows[Math.max(0,k-1)];draw();e.preventDefault()}
    else if(e.key==='Enter'){drawer.scrollIntoView({behavior:'smooth',block:'start'})}};
  draw();

  /* --- 한도 정의 (전량 표) --- */
  if(d){
    const BS=3;
    const c=cardOf('한도 정의 (근거·승인)',
      simpleTable(['한도','유형','적용 축','근거 구분','임계값','단위','산식',
                   '승인기구','승인일','규정 근거','근거 판정'],
        d.rows.map(r=>[r[di.limit_id],r[di.limit_type],r[di.scope_key],
          r[di.basis],
          r[di.threshold_value]==null?'(비어 있음)':fmtNum(r[di.threshold_value]),
          r[di.threshold_unit],r[di.threshold_formula],
          r[di.approval_body]||'-',r[di.approved_on]||'(미승인)',
          r[di.citation],r[di.evidence_status]]),
        {numeric:false,rowClass:r=>eqv(r[BS],'규정')?null:'warn'}));
    const noap=d.rows.filter(r=>!r[di.approved_on]).length;
    if(noap)c.appendChild(rawEl('div','note warn',
      T('승인일 공란')+' '+TC(noap,'건')+' · '+T('내부한도 효력 요건은 승인기구 의결')+' · '+T('승인 기록 없는 위반 판정은 결재 불가')));
    c.appendChild(srcMeta(d));
    root.appendChild(c)}
  else root.appendChild(el('div','note bad',
    '한도 정의 원장(lim_limit_definition)이 payload 에 없다. 근거와 승인 기록을 '+
    '표시하지 않는다.'));

  /* --- 잔여한도 --- */
  const byDimH={};
  f.rows.forEach(r=>{const dd=r[i.dimension];
    const cur=byDimH[dd]||{head:0,exp:0,th:0,n:0,max:0};
    cur.head+=headroom(r);cur.exp+=(r[i.exposure]||0);
    cur.th+=(r[i.threshold]||0);cur.n+=1;
    if((r[i.utilisation]||0)>cur.max)cur.max=r[i.utilisation]||0;
    byDimH[dd]=cur});
  root.appendChild(cardOf('차원별 잔여한도',
    simpleTable(['차원','버킷 수','익스포저 합','한도 합','잔여 합','최대 소진율'],
      Object.keys(byDimH).map(k=>[lab(k),byDimH[k].n,byDimH[k].exp,
        byDimH[k].th,byDimH[k].head,pctv(byDimH[k].max,1)]),{numeric:true}),
    '잔여 = 한도액 - 익스포저 · 음수는 위반 · 차원 간 합산 없음'));

  /* --- 소진율 분포 --- */
  const edges=[0,0.25,0.5,0.75,0.9,1.0];
  const hist=edges.map((lo,k)=>{
    const hi=k+1<edges.length?edges[k+1]:null;
    return {lo:lo,hi:hi,n:f.rows.filter(r=>{
      const u=r[i.utilisation]||0;
      return u>=lo&&(hi==null||u<hi)}).length}});
  const distCard=cardOf('소진율 분포',
    bars(hist.map(h=>({label:(h.lo*100).toFixed(0)+(h.hi==null?'% 이상':
        '~'+(h.hi*100).toFixed(0)+'%'),value:h.n,
      tone:h.lo>=1?'bad':(h.lo>=0.9?'warn':undefined)})),
      {fmt:v=>fmtNum(v)}),null);
  distCard.appendChild(rawEl('div','meta',T('마지막 칸 = 한도 초과 버킷')+' · '+T('전량')+' '+TC(f.total,'행')));
  const two=el('div','agrid');two.appendChild(distCard);root.appendChild(two);

  /* --- 한도 시뮬레이션 --- */
  const sim=el('div','card');
  sim.appendChild(el('h3',null,'한도 시뮬레이션'));
  const sb=el('div','toolbar');
  const rows=f.rows.slice().sort((a,b)=>b[i.utilisation]-a[i.utilisation]);
  const ssel=almSelect(sb,'버킷',
    rows.map(r=>lab(r[i.dimension])+' · '+r[i.bucket]),
    lab(rows[0][i.dimension])+' · '+rows[0][i.bucket]);
  const amt=el('input','input');amt.type='number';amt.step='100';amt.value='0';
  amt.style.maxWidth='120px';
  const al=el('label','meta','익스포저 증감 (억원) ');al.appendChild(amt);
  sb.appendChild(al);
  sim.appendChild(sb);
  const sout=el('div');sim.appendChild(sout);
  function simDraw(){
    sout.innerHTML='';
    const k=rows.map(r=>lab(r[i.dimension])+' · '+r[i.bucket]).indexOf(ssel.value);
    const r=rows[k];if(!r)return;
    const add=(parseFloat(amt.value)||0)*EOK;
    const exp2=(r[i.exposure]||0)+add;
    const u2=r[i.threshold]?exp2/r[i.threshold]:0;
    sout.appendChild(simpleTable(['항목','현행','조정 후'],
      [['익스포저',fmtMoney(r[i.exposure]),fmtMoney(exp2)],
       ['한도',fmtMoney(r[i.threshold]),fmtMoney(r[i.threshold])],
       ['잔여',fmtMoney(headroom(r)),fmtMoney((r[i.threshold]||0)-exp2)],
       ['소진율',pctv(r[i.utilisation],1),pctv(u2,1)]]));
    const hits=f.rows.filter(x=>x[i.bucket]===r[i.bucket]&&
      x[i.dimension]!==r[i.dimension]);

    if(u2>=1)sout.appendChild(el('div','note bad','조정 후 한도 초과'));

  }
  ssel.onchange=simDraw;amt.oninput=simDraw;simDraw();
  two.appendChild(sim);splitGrid(two);

  /* --- 추이 --- */
  const asofs=Object.keys(RUNS).sort();
  const tc=el('div','card');
  tc.appendChild(el('h3',null,'소진율 추이'));
  if(asofs.length<2){
    tc.appendChild(rawEl('div','note',
      T('실린 기준일')+' '+asofs.join(' · ')+' · '+T('추이는 기준일 2건 이상에서 표시')));
  }else{
    const keys=[...new Set(f.rows.map(r=>r[i.limit]+' · '+r[i.bucket]))];
    const tsel=almSelect(tc,'한도 · 버킷',keys,keys[0]);
    const tp=el('div');tc.appendChild(tp);
    function trend(){
      tp.innerHTML='';
      const vals=asofs.map(a=>{
        const ff=RUNS[a].limits_full||RUNS[a].limits;
        const ii=frameIdx(ff);
        const row=ff.rows.find(r=>r[ii.limit]+' · '+r[ii.bucket]===tsel.value);
        return row?+((row[ii.utilisation]||0)*100).toFixed(2):0});
      tp.appendChild(areaLine(vals,{label:'소진율 (%)'}));
      tp.appendChild(el('div','meta','기준일 '+asofs.join(' → ')));
    }
    tsel.onchange=trend;trend();
  }
  root.appendChild(tc);

  /* --- 위반 조치 ---
     조문 번호를 화면에 적지 않는다. 관리체계 요구사항 원장이 조문·요구내용·
     근거를 이미 갖고 있으므로 거기서 읽는다. */
  const gv=almF('kr_irrbb_governance');
  let duty=null;
  if(gv){const gi=frameIdx(gv);
    const row=gv.rows.find(r=>hasv(r[gi.requirement],'한도 초과'));
    if(row)duty={clause:row[gi.clause],text:row[gi.requirement],
      body:row[gi.responsible_body],cite:row[gi.citation]}}
  const act=almF('lim_breach_action');
  const bc=el('div','card');
  bc.appendChild(el('h3',null,'위반 조치'));
  if(duty)bc.appendChild(el('div','meta',
    duty.clause+' '+duty.text+' (책임주체 '+duty.body+'). 근거 '+duty.cite));
  if(act){
    bc.appendChild(table(act));bc.appendChild(srcMeta(act));
  }else{
    bc.appendChild(el('div','note bad',
      '위반 조치 원장(lim_breach_action)이 없다. 위반 '+
      ((bySev.BREACH||0)+(bySev.CRITICAL||0))+'건에 대한 원인·대응책·담당·기한을 '+
      '담는 수기입력 원장이 필요하다. 원장이 만들어지기 전까지 이 화면은 '+
      '조치 상태를 표시하지 않는다.'));
  }
  root.appendChild(bc);

  const c=el('div','card');c.appendChild(el('h3',null,'한도 소진 원장'));
  c.appendChild(table(f,{rowClass:r=>{const t=limitTone(r[i.severity]);
    return t==='good'?null:t}}));
  c.appendChild(srcMeta(f));root.appendChild(c);
}


/* 신규 화면의 한 줄 요약. 요약도 산출물이므로 원장 컬럼에서만 나온다. */
Object.assign(SUMMARIES,{
  '국내 금리리스크':()=>{const f=almF('alm_irrbb_result');if(!f)return null;
    const i=frameIdx(f);
    const fail=f.rows.filter(r=>r[i.outlier_test_pass]===false).length;
    const w=f.rows.reduce((a,r)=>
      Math.abs(r[i.delta_eve])>Math.abs(a[i.delta_eve])?r:a,f.rows[0]);
    return {t:'적용 계정 '+w[i.framework_version]+' ('+w[i.framework_status]+
      ') · 최대 '+w[i.basis]+' 기준 '+w[i.scenario]+' 기본자본 대비 '+
      ((w[i.delta_eve_to_tier1]||0)*100).toFixed(2)+'% · 아웃라이어 미통과 '+
      fail+'/'+f.rows.length,tone:fail?'bad':'good'}},
  '거액 분석':()=>{const L=D.lex;if(!L||!L.frameworks)return null;
    const br=L.frameworks.reduce((a,x)=>a+x.n_breach,0);
    const rp=L.frameworks.reduce((a,x)=>a+x.n_reportable,0);
    return {t:'체계 '+L.frameworks.length+'종 · 포지션 '+
      L.n_positions.toLocaleString()+'행 · 보고대상 '+rp+' · 한도 초과 '+br,
      tone:br?'bad':'good'}},
  '거액 설정':()=>{const f=almF('lex_setting');if(!f)return null;
    const i=frameIdx(f);
    const blank=f.rows.filter(r=>r[i.param_value]==null).length;
    return {t:'설정 '+f.rows.length+'행 · 값 공란 '+blank+
      '행 · 승인 전에는 이 설정으로 낸 산출을 결재에 올릴 수 없다',
      tone:blank?'warn':'good'}},
  'LGD·EAD 실측검증':()=>{const f=almF('crm_lgd_backtest');if(!f)return null;
    const i=frameIdx(f);
    const nf=f.rows.filter(r=>r[i.pass_flag]===false).length;
    const nu=f.rows.filter(r=>r[i.pass_flag]==null).length;
    return {t:'LGD 검증 '+f.rows.length+'구간 · 미통과 '+nf+' · 미판정 '+nu+
      ' · 합격 임계는 내부기준이다',tone:nf?'bad':(nu?'warn':'good')}},
  'PD 추정':()=>{const f=almF('crm_pd_estimate');if(!f)return null;
    const i=frameIdx(f);
    const b=f.rows.filter(r=>r[i.floor_binding]).length;
    return {t:'등급 '+f.rows.length+'건 · 하한이 문 등급 '+b+
      ' · 원시추정에서 최종 적용까지 단계가 원장에 남는다',
      tone:b?'warn':'good'}},
  '행동모형 추정':()=>{const f=almF('alm_behaviour_model');if(!f)return null;
    const i=frameIdx(f);
    const bad=f.rows.filter(r=>r[i.converged]===false).length;
    return {t:'추정 대상 '+f.rows.length+'건 · 수렴 실패 '+bad+
      ' · 수렴하지 못한 포트폴리오에는 행동가정이 적용되지 않는다',
      tone:bad?'warn':'good'}},
  '회수 할인율':()=>{const f=almF('crm_lgd_discount_rate');if(!f)return null;
    const i=frameIdx(f);
    const blank=f.rows.filter(r=>r[i.discount_rate]==null).length;
    const prov=f.rows.filter(r=>r[i.discount_rate]!=null&&
      hasv(r[i.approved_by]||'','미승인')).length;
    const e=almF('crm_capm_estimate');
    const ke=(e&&e.rows.length)?String(e.rows[0][frameIdx(e).ke_status]):'-';
    return {t:'할인율 '+f.rows.length+'행 · 값 공란 '+blank+'행 · 잠정 준용 '+
      prov+'행 · 자기자본비용 '+ke,
      tone:(blank||prov)?'warn':'good'}},
  'BEEL·PLGD':()=>{const f=almF('crm_beel_curve');if(!f)return null;
    const i=frameIdx(f);
    const den=f.rows.filter(r=>r[i.is_applied_denominator]);
    const brk=[...new Set(f.rows.filter(r=>r[i.is_applied_denominator]&&
      eqv(r[i.monotonicity_verdict],'단조증가아님')).map(r=>r[i.segment]))].length;
    const p=almF('crm_plgd');
    const open=p?p.rows.filter(r=>r[frameIdx(p).plgd]==null).length:0;
    return {t:'곡선 '+f.rows.length+'행 (적용 분모 '+
      String(den.length?den[0][i.beel_denominator]:'-')+') · 우상향 깨진 '+
      '세그먼트 '+brk+' · PLGD 미산출 '+open+'행',
      tone:(brk||open)?'warn':'good'}},
});


/* ---- 시간축 레인. 분기 x축 하나를 여러 레인이 공유한다. 자본 경로·심도·
   거시 PD 승수·모형 검증 기한을 세로로 대조해 읽는다. 값은 전부 원장. ---- */
function timelineLanes(opts={}){
  const cp=D.data['st_capital_path'];
  if(!cp)return null;
  const i=frameIdx(cp);
  const quarters=[...new Set(cp.rows.map(r=>r[i.quarter]))];
  const scenarios=[...new Set(cp.rows.map(r=>r[i.scenario]))];
  const colors=['#44d19d','#f6bb56','#fb6472','#42a9ff'];
  const mac=D.data['ecl_macro_scenario'];
  const mi=mac?frameIdx(mac):null;
  const models=D.data['crm_model'];
  const modi=models?frameIdx(models):null;
  const rv=D.reverse_stress;
  const box=fluidChart((W,H)=>{
    const padL=150,padR=90,padT=26,padB=22;
    const s=svgEl(W,H,'시간축');s.style.maxWidth='none';
    const x=k=>padL+k*(W-padL-padR)/Math.max(quarters.length-1,1);
    /* 레인 높이 배분: 자본 경로 3 · 심도 2 · 승수 2 · 모형 기한 3 */
    const lanesDef=[['자본 경로 (CET1)',3],['심도 (severity)',2],['거시 PD 승수',2],['모형 검증 기한',models?3:0]]
      .filter(l=>l[1]>0);
    const units=lanesDef.reduce((a,l)=>a+l[1],0);
    const usable=H-padT-padB;let y0=padT;
    /* 분기 격자와 라벨 */
    quarters.forEach((q,k)=>{svgNode(s,'line',{x1:x(k),x2:x(k),y1:padT,y2:H-padB,stroke:'var(--line)'});
      svgNode(s,'text',{x:x(k),y:padT-10,'text-anchor':'middle','font-size':10,fill:'var(--muted)'},q)});
    svgNode(s,'line',{x1:x(0),x2:x(0),y1:padT-4,y2:H-padB,stroke:'var(--text)','stroke-width':1.5});
    svgNode(s,'text',{x:x(0)+4,y:H-padB+14,'font-size':9,fill:'var(--muted)'},T('기준일')+' '+D.meta.asof);
    const lane=(name,units2,draw)=>{
      const h=usable*units2/units;
      svgNode(s,'line',{x1:padL-140,x2:W-padR,y1:y0,y2:y0,stroke:'var(--line)'});
      svgNode(s,'text',{x:padL-140,y:y0+16,'font-size':11,'font-weight':700,fill:'var(--text)'},T(name));
      draw(y0+8,y0+h-8);y0+=h};
    /* 1 자본 경로 */
    lane('자본 경로 (CET1)',3,(ya,yb)=>{
      const vals=cp.rows.map(r=>r[i.cet1_ratio]);const req=0.08;
      const lo=Math.min(...vals,req),hi=Math.max(...vals,req),sp=(hi-lo)||1;
      const y=v=>yb-(v-lo)/sp*(yb-ya);
      /* 요구 미달 구간 음영 */
      svgNode(s,'rect',{x:x(0),y:y(req),width:x(quarters.length-1)-x(0),height:Math.max(0,yb-y(req)),
        fill:'var(--bad)','fill-opacity':0.08});
      svgNode(s,'line',{x1:x(0),x2:x(quarters.length-1),y1:y(req),y2:y(req),stroke:'var(--bad)','stroke-dasharray':'4 3'});
      svgNode(s,'text',{x:x(0)+6,y:y(req)+11,'font-size':9,fill:'var(--bad)'},T('요구')+' '+pctv(req,2));
      scenarios.forEach((sc,si)=>{
        const pts=quarters.map((q,k)=>{const r=cp.rows.find(z=>z[i.scenario]===sc&&z[i.quarter]===q);
          return r?[x(k),y(r[i.cet1_ratio]),r[i.cet1_ratio]]:null}).filter(Boolean);
        svgNode(s,'polyline',{points:pts.map(q=>q[0].toFixed(1)+','+q[1].toFixed(1)).join(' '),fill:'none',
          stroke:colors[si%colors.length],'stroke-width':2});
        let m=pts[0];pts.forEach(q=>{if(q[2]<m[2])m=q});
        if(m&&m[2]<pts[0][2]){svgNode(s,'circle',{cx:m[0],cy:m[1],r:3.5,fill:colors[si%colors.length]});
          svgNode(s,'text',{x:m[0],y:m[1]+13,'text-anchor':'middle','font-size':9,fill:colors[si%colors.length]},pctv(m[2],2))}
        const last=pts[pts.length-1];
        svgNode(s,'text',{x:last[0]+6,y:last[1]+3,'font-size':9,fill:colors[si%colors.length]},sc)});
      svgNode(s,'text',{x:padL-140,y:ya+22,'font-size':9,fill:'var(--muted)'},T('저점')+' '+pctv(Math.min(...vals),2));
    });
    /* 2 심도 */
    lane('심도 (severity)',2,(ya,yb)=>{
      const sev=cp.rows.map(r=>r[i.severity]||0);const mx=Math.max(...sev,1)||1;
      const y=v=>yb-v/mx*(yb-ya);
      const bw=Math.max(3,(x(1)-x(0))/(scenarios.length+1));
      scenarios.forEach((sc,si)=>quarters.forEach((q,k)=>{
        const r=cp.rows.find(z=>z[i.scenario]===sc&&z[i.quarter]===q);if(!r||!r[i.severity])return;
        svgNode(s,'rect',{x:x(k)-bw*scenarios.length/2+si*bw,y:y(r[i.severity]),width:bw-1,
          height:yb-y(r[i.severity]),fill:colors[si%colors.length],'fill-opacity':0.8})}));
      svgNode(s,'text',{x:padL-140,y:ya+22,'font-size':9,fill:'var(--muted)'},T('정점')+' '+mx.toFixed(2));
      if(rv){const yc=y(Math.min(rv.critical_severity,mx));
        svgNode(s,'line',{x1:x(0),x2:x(quarters.length-1),y1:yc,y2:yc,stroke:'var(--text)','stroke-dasharray':'2 3'});
        svgNode(s,'text',{x:padL-140,y:ya+34,'font-size':9,fill:'var(--text)'},T('임계')+' '+rv.critical_severity.toFixed(3))}
    });
    /* 3 거시 PD 승수 */
    lane('거시 PD 승수',2,(ya,yb)=>{
      if(!mac){svgNode(s,'text',{x:padL,y:(ya+yb)/2,'font-size':10,fill:'var(--muted)'},T('원장 ecl_macro_scenario 미탑재'));return}
      const scs=[...new Set(mac.rows.map(r=>r[mi.scenario]))];
      const vals=mac.rows.map(r=>r[mi.pd_multiplier]);
      const lo=Math.min(...vals),hi=Math.max(...vals),sp=(hi-lo)||1;
      const y=v=>yb-(v-lo)/sp*(yb-ya);
      scs.forEach((sc,si)=>{
        const pts=quarters.map((q,k)=>{const r=mac.rows.find(z=>z[mi.scenario]===sc&&z[mi.quarter]===q);
          return r?[x(k),y(r[mi.pd_multiplier]),r]:null}).filter(Boolean);
        if(!pts.length)return;
        svgNode(s,'polyline',{points:pts.map(q=>q[0].toFixed(1)+','+q[1].toFixed(1)).join(' '),fill:'none',
          stroke:colors[si%colors.length],'stroke-width':1.6});
        const w0=pts[0][2][mi.weight];
        svgNode(s,'text',{x:pts[pts.length-1][0]+6,y:pts[pts.length-1][1]+3,'font-size':9,
          fill:colors[si%colors.length]},sc+' (w '+w0+')')});
      svgNode(s,'text',{x:padL-140,y:ya+22,'font-size':9,fill:'var(--muted)'},lo.toFixed(2)+' ~ '+hi.toFixed(2));
    });
    /* 4 모형 검증 기한 (간트). 최근 검증일 → 차기 기한. 기간 밖은 잘라 그린다. */
    if(models)lane('모형 검증 기한',3,(ya,yb)=>{
      const t0=Date.parse(D.meta.asof+'T00:00:00Z');
      const qms=90*86400000;
      const xt=t=>x(0)+(t-t0)/qms*(x(1)-x(0));
      const rows=models.rows.slice().sort((a2,b2)=>String(a2[modi.next_due]).localeCompare(String(b2[modi.next_due])));
      const rh=Math.max(6,Math.min(14,(yb-ya)/rows.length));
      rows.forEach((r,k)=>{
        const a2=Date.parse((r[modi.last_validation]||D.meta.asof)+'T00:00:00Z'),b2=Date.parse(r[modi.next_due]+'T00:00:00Z');
        if(isNaN(b2))return;
        const xa=Math.max(x(0),xt(a2)),xb=Math.min(x(quarters.length-1),xt(b2));
        const yy=ya+k*rh;
        if(xb>xa)svgNode(s,'rect',{x:xa,y:yy,width:xb-xa,height:rh-2,fill:r[modi.is_overdue]?'var(--bad)':'var(--accent)','fill-opacity':0.45});
        if(xt(b2)<=x(quarters.length-1)+2)svgNode(s,'line',{x1:xt(b2),x2:xt(b2),y1:yy,y2:yy+rh-2,stroke:'var(--text)','stroke-width':1.5});
        svgNode(s,'text',{x:padL-140,y:yy+rh-3,'font-size':8,fill:'var(--muted)'},String(r[modi.model_id]).slice(0,16))});
    });
    return s;
  },{ratio:0.62,minH:420,maxH:640,seed:900,title:opts.title,note:opts.note});
  const c=el('div','card');c.appendChild(box);
  c.appendChild(rawEl('div','meta',T('원장')+' st_capital_path · ecl_macro_scenario · crm_model'));
  return c;
}

function scenarioScreen(root){
  const tl=timelineLanes({title:'시간축 · 자본 경로 · 심도 · 거시 승수 · 모형 검증 기한'});
  if(tl)root.appendChild(tl);
  scenarioSettings(root);
  /* 신규 시나리오 제안 */
  const c2=el('div','card set-newscen');
  c2.appendChild(el('h3',null,'신규 시나리오 제안'));
  const bar=el('div','toolbar');
  const nm=el('input','input');nm.type='text';nm.placeholder='시나리오 이름 (예: 부동산 급락)';
  const sv=el('input','input');sv.type='text';sv.placeholder='정점 심도 (예: 1.5)';
  sv.style.maxWidth='140px';
  bar.appendChild(nm);bar.appendChild(sv);c2.appendChild(bar);
  const gen=el('button','btn primary','시나리오 제안 생성');c2.appendChild(gen);
  const err=el('div','note bad');err.hidden=true;c2.appendChild(err);
  const out=el('pre','mono');out.style.whiteSpace='pre-wrap';c2.appendChild(out);
  gen.onclick=()=>{
    err.hidden=true;out.textContent='';
    if(STATE.killed&&eqv(STATE.killScope,'전사')){
      err.textContent='비상정지 중. 제안을 만들지 않는다.';err.hidden=false;return}
    if(!nm.value.trim()){err.textContent='시나리오 이름이 비어 있다.';err.hidden=false;return}
    if(!/^\d+(\.\d+)?$/.test(sv.value.trim())){
      err.textContent='정점 심도는 숫자다.';err.hidden=false;return}
    out.textContent=JSON.stringify({
      proposal:'신규 위기상황 시나리오',name:nm.value.trim(),
      peak_severity:parseFloat(sv.value),
      apply_path:'risk_lib/stress/scenario.py · axes.py',
      procedure:['시나리오 정의 코드 반영','파이프라인 재실행',
                 '자체검증(2선)','독립검증(3선) 재요청','게이트 통과 후 결재']},null,2);
  };
  root.appendChild(c2);
}

/* ---- 산출 방법론 설정. 어느 방법으로 산출할지의 정책 ----
   방법 선택은 산출값을 바꾼다. 그래서 화면은 **제안서만** 만들고, 적용은
   코드 반영 + 파이프라인 재실행 + 검증 두 층이다. 다만 각 방법의 결과가
   이미 원장에 다 들어 있으므로(LTA/MBA/fallback · SA/ERBA/IRBA), 방법을
   바꿨을 때 값이 얼마나 달라지는지는 **재계산 없이 즉시** 보여줄 수 있다. */
/* ---- 모형 거버넌스 화면군 ----
   모형은 신용에만 있지 않다. 원장이 crm_ 스키마에 산다는 것과 그 모형이
   신용 모형이라는 것은 다른 말이다(사용자 지적). 도메인 축으로 다시 세운다. */

function modelInventory(root){
  const f=D.data['crm_model'];
  if(!f){root.appendChild(el('div','note','모형 원장이 없다'));return}
  const i=frameIdx(f);
  const g=el('div','grid');
  const byDom={},byTier={};
  f.rows.forEach(r=>{byDom[r[i.domain]]=(byDom[r[i.domain]]||0)+1;
    byTier['Tier '+r[i.tier]]=(byTier['Tier '+r[i.tier]]||0)+1});
  const over=f.rows.filter(r=>r[i.is_overdue]).length;
  const uat=f.rows.filter(r=>r[i.status]!=='PROD').length;
  [['등록 모형',f.total,''],['도메인',Object.keys(byDom).length,''],
   ['검증 기한 초과',over,over?'bad':'good'],
   ['운영 전(UAT 등)',uat,uat?'warn':'good']].forEach(([k,v,t])=>{
    const c=el('div','card kpi');
    c.appendChild(el('div','lab',k));c.appendChild(el('div','val '+t,String(v)));
    g.appendChild(c)});
  root.appendChild(g);

  /* --- 수명주기 칸반. 열은 원장 status 와 차기 기한으로 정한다. 기한이
     기준일로부터 90일 안이면 재검증 예정 열로 옮긴다(원장 status 는 그대로). --- */
  const base=Date.parse(D.meta.asof+'T00:00:00Z');
  const rem=r=>r[i.is_overdue]?-(r[i.days_overdue]||0)
    :Math.round((Date.parse(r[i.next_due]+'T00:00:00Z')-base)/86400000);
  const colOf=r=>{
    if(r[i.is_overdue]||rem(r)<=90)return 'due';
    if(r[i.status]==='PROD')return 'prod';
    if(/UAT|검증|VAL/i.test(String(r[i.status])))return 'val';
    return 'dev'};
  const COLS=[['dev','개발'],['val','검증 중'],['prod','운영 (PROD)'],['due','재검증 예정 (90일 이내·초과)']];
  const perf=D.data['crm_performance'],pi=perf?frameIdx(perf):null;
  const cal=D.data['crm_pd_calibration'],ci=cal?frameIdx(cal):null;
  const bar=el('div','toolbar');
  const dsel=el('select','sel');
  ['전체 도메인'].concat(Object.keys(byDom).sort()).forEach(d=>{
    const o=el('option');o.value=eqv(d,'전체 도메인')?'':d;o.textContent=d;
    dsel.appendChild(o)});
  bar.appendChild(dsel);root.appendChild(bar);
  const wrap=el('div','kb2');
  const kb=el('div','kanban');
  const side=el('div');
  wrap.appendChild(kb);wrap.appendChild(side);
  root.appendChild(wrap);
  let selected=f.rows[0];
  function drawKanban(){
    kb.innerHTML='';
    const rows=f.rows.filter(r=>!dsel.value||r[i.domain]===dsel.value);
    COLS.forEach(([key,nm])=>{
      const mine=rows.filter(r=>colOf(r)===key);
      const col=el('div','kcol'+(mine.length>4?' wide':''));
      const kh=el('div','kh');kh.appendChild(rawEl('span',null,T(nm)));
      kh.appendChild(rawEl('span',null,String(mine.length)));col.appendChild(kh);
      if(!mine.length)col.appendChild(el('div','kempty','해당 모형 없음'));
      const host=mine.length>4?el('div','kgrid'):col;
      if(host!==col)col.appendChild(host);
      mine.forEach(r=>{
        const c=el('div','kcard'+(r===selected?' on':''));
        c.appendChild(rawEl('div','kid',r[i.model_id]+' · Tier '+r[i.tier]));
        c.appendChild(rawEl('div','kn',r[i.model_name]));
        c.appendChild(rawEl('div','km',r[i.domain]+' · '+(r[i.segment]||'-')));
        const d=rem(r);
        c.appendChild(rawEl('div','km '+(r[i.is_overdue]?'bad':d<=90?'warn':''),
          T('차기 기한')+' '+r[i.next_due]+(r[i.is_overdue]?' · '+T('초과')+' '+TC(r[i.days_overdue],'일')
            :' · '+TC(d,'일')+' '+T('남음'))));
        c.onclick=()=>{selected=r;drawKanban();drawSide()};
        host.appendChild(c)});
      kb.appendChild(col)});
  }
  function drawSide(){
    side.innerHTML='';
    const r=selected;if(!r)return;
    const c=el('div','card');
    c.appendChild(rawEl('div','kid',r[i.model_id]));
    c.appendChild(rawEl('h3',null,r[i.model_name]));
    const kv=el('div','kv');
    [['도메인',r[i.domain]],['세그먼트',r[i.segment]||'-'],['목적',r[i.purpose]],
     ['등급','Tier '+r[i.tier]],['상태',r[i.status]],['최근 검증',r[i.last_validation]||'-'],
     ['차기 기한',r[i.next_due]||'-'],['소유부서',r[i.owner]],
     ['의존',r[i.dependencies]||'-'],['알려진 한계',r[i.known_limitations]||'-']]
    .forEach(([k,v])=>{kv.appendChild(rawEl('b',null,T(k)));kv.appendChild(rawEl('span',null,String(v)))});
    c.appendChild(kv);
    side.appendChild(c);
    /* 성능. 성능 원장에 이 모형의 행이 있을 때만 그린다. */
    if(perf){
      const mine=perf.rows.filter(x=>x[pi.model_id]===r[i.model_id]);
      const pc=el('div','card');
      pc.appendChild(el('h3',null,'변별력·안정성'));
      if(!mine.length)pc.appendChild(el('div','meta','성능 원장에 이 모형의 행이 없다.'));
      else pc.appendChild(simpleTable(['세그먼트','Gini','KS','PSI'],
        mine.map(x=>[x[pi.segment],(x[pi.gini]==null?'-':x[pi.gini].toFixed(3)),
          (x[pi.ks]==null?'-':x[pi.ks].toFixed(3)),(x[pi.psi]==null?'-':x[pi.psi].toFixed(3))]),
        {numeric:false,rowClass:x=>(parseFloat(x[1])||0)<0.4?'warn':null}));
      pc.appendChild(srcMeta(perf));
      side.appendChild(pc);
      /* 보정 곡선. 예측 PD 대 실현 부도율, 45도 선. */
      if(cal&&mine.length){
        const seg=mine[0][pi.segment];
        const pts=cal.rows.filter(x=>x[ci.segment]===seg&&x[ci.pd_predicted]!=null&&x[ci.dr_observed]!=null);
        if(pts.length){
          const cc=el('div','card');
          cc.appendChild(el('h3',null,'보정 곡선 (예측 PD 대 실현 부도율)'));
          cc.appendChild(calibrationSvg(pts.map(x=>({x:x[ci.pd_predicted],y:x[ci.dr_observed],
            label:x[ci.grade],ok:x[ci.within_tolerance]}))));
          cc.appendChild(srcMeta(cal));
          side.appendChild(cc)}}}
  }
  dsel.onchange=()=>{const rows=f.rows.filter(r=>!dsel.value||r[i.domain]===dsel.value);
    if(!rows.includes(selected))selected=rows[0];drawKanban();drawSide();draw()};
  drawKanban();drawSide();

  const pane=el('div','card');root.appendChild(pane);
  function draw(){
    pane.innerHTML='';
    const rows=f.rows.filter(r=>!dsel.value||r[i.domain]===dsel.value);
    pane.appendChild(rawEl('h3',null,TP('모형',TC(rows.length,'건'))));
    pane.appendChild(table({table:'crm_model',
      columns:['model_id','model_name','domain','tier','status','owner','purpose'],
      labels:['모형','모형명','도메인','등급','상태','소유부서','목적'],
      rows:rows.map(r=>[r[i.model_id],r[i.model_name],r[i.domain],r[i.tier],
        r[i.status],r[i.owner],r[i.purpose]]),
      total:rows.length,shown:rows.length},{numeric:false}));
    pane.appendChild(srcMeta(f));
  }
  draw();
}
/* 보정 곡선. 두 축을 같은 척도로 두고 45도 기준선을 긋는다. 허용범위 밖 점은
   위반색이다. */
function calibrationSvg(pts){
  return fluidChart((W,H)=>{
    const padL=54,padR=14,padT=12,padB=30;
    const mx=Math.max(...pts.map(p=>Math.max(p.x,p.y)),0.0001)*1.1;
    const s=svgEl(W,H,'보정 곡선');s.style.maxWidth='none';
    const x=v=>padL+v/mx*(W-padL-padR),y=v=>H-padB-v/mx*(H-padT-padB);
    [0,0.25,0.5,0.75,1].forEach(t=>{const v=mx*t;
      svgNode(s,'line',{x1:padL,x2:W-padR,y1:y(v),y2:y(v),stroke:'var(--line)'});
      svgNode(s,'text',{x:padL-6,y:y(v)+3,'text-anchor':'end','font-size':9,fill:'var(--muted)'},pctv(v,1));
      svgNode(s,'text',{x:x(v),y:H-padB+14,'text-anchor':'middle','font-size':9,fill:'var(--muted)'},pctv(v,1))});
    svgNode(s,'line',{x1:x(0),y1:y(0),x2:x(mx),y2:y(mx),stroke:'var(--muted)','stroke-dasharray':'4 3'});
    pts.forEach(p=>{const g=svgNode(s,'g',{});
      g.appendChild(document.createElementNS(s.namespaceURI,'title')).textContent=
        `${p.label}: PD ${pctv(p.x,2)} · DR ${pctv(p.y,2)}`;
      svgNode(g,'circle',{cx:x(p.x),cy:y(p.y),r:4,fill:p.ok===false?'var(--bad)':'var(--accent)'});
      svgNode(g,'text',{x:x(p.x)+6,y:y(p.y)-4,'font-size':9,fill:'var(--muted)'},p.label)});
    svgNode(s,'text',{x:W-padR,y:H-4,'text-anchor':'end','font-size':9,fill:'var(--muted)'},T('예측 PD'));
    svgNode(s,'text',{x:padL,y:padT-2,'font-size':9,fill:'var(--muted)'},T('실현 부도율'));
    return s;
  },{ratio:0.7,minH:220,maxH:300,seed:420});
}

function modelValidationSchedule(root){
  const f=D.data['crm_model'];
  if(!f)return;
  const i=frameIdx(f);
  const rows=f.rows.slice().sort((a,b)=>
    String(a[i.next_due]).localeCompare(String(b[i.next_due])));

  /* 기한까지 남은 일수. 경과분은 원장의 days_overdue 를 그대로 쓴다.
     화면이 날짜를 다시 빼면 원장과 어긋날 수 있다. */
  const base=Date.parse(D.meta.asof+'T00:00:00Z');
  const rem=r=>r[i.is_overdue]?-(r[i.days_overdue]||0)
    :Math.round((Date.parse(r[i.next_due]+'T00:00:00Z')-base)/86400000);
  const two=el('div');two.style.cssText=
    'display:grid;gap:12px;grid-template-columns:1fr 1fr';
  two.appendChild(hbars(rows.map(r=>({label:r[i.model_id],
    value:Math.max(rem(r),0),
    sub:r[i.is_overdue]?`기한 초과 ${r[i.days_overdue]}일`
      :`${r[i.next_due]} · Tier ${r[i.tier]}`,
    tone:r[i.is_overdue]?'bad':rem(r)<=90?'warn':undefined})),
    {title:'차기 검증까지 남은 일수 (90일 이내는 착수 대상)',money:false,
     src:srcMeta(f)}));
  const byDom={};rows.forEach(r=>{const d=r[i.domain];
    if(byDom[d]==null||rem(r)<byDom[d])byDom[d]=rem(r)});
  two.appendChild(hbars(Object.entries(byDom)
    .sort((a,b)=>a[1]-b[1])
    .map(([k,v])=>({label:k,value:Math.max(v,0),
      sub:v<0?`경과 ${-v}일`:`${v}일 남음`,
      tone:v<0?'bad':v<=90?'warn':undefined})),
    {title:'도메인별 가장 임박한 기한',money:false}));
  root.appendChild(two);

  const c=el('div','card');
  c.appendChild(el('h3',null,'검증 일정 (차기 기한 순)'));
  const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
  ['모형','도메인','등급','최근 검증','차기 기한','상태','소유부서']
    .forEach(x=>tr.appendChild(el('th',null,x)));
  th.appendChild(tr);t.appendChild(th);
  const tb=el('tbody');
  rows.forEach(r=>{
    const x=el('tr');
    x.appendChild(el('td','mono',r[i.model_id]));
    x.appendChild(el('td',null,r[i.domain]));
    x.appendChild(el('td','num',String(r[i.tier])));
    x.appendChild(el('td',null,String(r[i.last_validation]||'-')));
    x.appendChild(el('td',null,String(r[i.next_due]||'-')));
    const td=el('td');
    td.appendChild(r[i.is_overdue]
      ? pill(`기한 초과 ${r[i.days_overdue]}일`,'bad')
      : pill('기한 내','good'));
    x.appendChild(td);
    x.appendChild(rawEl('td','meta',r[i.owner]));
    tb.appendChild(x)});
  t.appendChild(tb);w.appendChild(t);c.appendChild(w);
  c.appendChild(srcMeta(f));
  root.appendChild(c);

  const c2=el('div','card');
  c2.appendChild(el('h3',null,'의존 관계와 알려진 한계'));
  c2.appendChild(table({table:'crm_model',
    columns:['model_id','dependencies','known_limitations'],
    labels:['모형','의존 모형·데이터','알려진 한계'],
    rows:f.rows.map(r=>[r[i.model_id],r[i.dependencies],r[i.known_limitations]]),
    total:f.total,shown:f.rows.length},{numeric:false}));
  root.appendChild(c2);
}

function modelPerformance(root){
  const f=D.data['crm_performance'];
  if(!f){root.appendChild(el('div','note','성능 원장이 없다'));return}
  const i=frameIdx(f);
  root.appendChild(hbars(f.rows.map(r=>({
    label:`${r[i.model_id]} · ${r[i.segment]}`, value:(r[i.gini]||0)*100,
    sub:`KS ${((r[i.ks]||0)*100).toFixed(1)} · PSI ${(r[i.psi]||0).toFixed(3)}`,
    tone:(r[i.gini]||0)<0.4?'warn':undefined})),
    {title:'변별력 Gini (%) (양호 기준 40%)',money:false,src:srcMeta(f)}));
  const c=el('div','card');
  c.appendChild(el('h3',null,'성능 지표 원장'));
  c.appendChild(table(f));root.appendChild(c);
}

function modelCalibration(root){
  const f=D.data['crm_pd_calibration'];
  if(!f){root.appendChild(el('div','note','보정 원장이 없다'));return}
  const i=frameIdx(f);
  const bad=f.rows.filter(r=>!r[i.within_tolerance]).length;
  const hc=hbars(f.rows.slice(0,12).map(r=>({
    label:`${r[i.segment]} · ${r[i.grade]}`, value:r[i.oe_ratio]||0,
    sub:`예측 ${((r[i.pd_predicted]||0)*100).toFixed(2)}% · 실측 ${((r[i.dr_observed]||0)*100).toFixed(2)}%`,
    tone:r[i.within_tolerance]?undefined:'bad'})),
    {title:'등급별 O/E 비율 (1.0 이 완전 일치)',money:false,src:srcMeta(f)});
  const mt=meter('허용범위 내 등급',f.rows.length-bad,f.rows.length,bad?'warn':undefined);
  hc.insertBefore(mt,hc.children[1]);
  hc.insertBefore(rawEl('div','meta',T('허용범위 밖')+' '+TC(bad,'건')),hc.children[2]);
  root.appendChild(hc);
  const c=el('div','card');
  c.appendChild(el('h3',null,'보정 원장'));
  c.appendChild(table(f));root.appendChild(c);
}

function modelRiskGovernance(root){
  const f=D.data['crm_model'];
  if(!f)return;
  const i=frameIdx(f);
  const TIER_REQ={1:['연 1회 독립검증','상시 성능 모니터링','이사회 보고 대상',
                     '챌린저 모형 유지'],
                  2:['2년 주기 독립검증','반기 성능 모니터링','경영진 보고'],
                  3:['3년 주기 독립검증','연 1회 성능 점검']};
  const CYCLE={1:12,2:24,3:36};
  const two=el('div');two.style.cssText=
    'display:grid;gap:12px;grid-template-columns:1fr 1fr';
  two.appendChild(hbars([1,2,3].map(t=>({label:`Tier ${t}`,
    value:f.rows.filter(r=>r[i.tier]===t).length,
    sub:`검증 주기 ${CYCLE[t]}개월`,
    tone:t===1?'warn':undefined})),
    {title:'등급별 모형 수와 검증 주기',money:false,
     src:srcMeta(f)}));
  const own={};f.rows.forEach(r=>{own[r[i.owner]]=(own[r[i.owner]]||0)+1});
  two.appendChild(hbars(Object.entries(own)
    .sort((a,b)=>b[1]-a[1]).map(([k,v])=>({label:k,value:v})),
    {title:'소유부서별 모형 수',money:false}));
  root.appendChild(two);

  const c=el('div','card');
  c.appendChild(el('h3',null,'등급별 거버넌스 요구 (SR 11-7 계열)'));
  const rows=[];
  [1,2,3].forEach(t=>{
    const ms=f.rows.filter(r=>r[i.tier]===t);
    rows.push([`Tier ${t}`, ms.length,
      ms.map(r=>r[i.model_id]).join(' · ')||'-',
      TIER_REQ[t].join(' · ')]);
  });
  c.appendChild(table({columns:['등급','모형 수','해당 모형','거버넌스 요구'],
    rows, total:3, shown:3},{numeric:false}));
  root.appendChild(c);

  const c2=el('div','card');
  c2.appendChild(el('h3',null,'운영 상태 분포'));
  const st={};f.rows.forEach(r=>{st[r[i.status]]=(st[r[i.status]]||0)+1});
  c2.appendChild(dotlist(Object.entries(st).map(([k,v])=>({
    label:`${k} (${v}건)`, right:k==='PROD'?'운영 중':'운영 전',
    tone:k==='PROD'?'good':'warn'}))));
  c2.appendChild(el('div','note',
    '운영 전(UAT·개발) 모형의 산출은 공표·제출에 쓰지 않는다. 상태는 모형 '+
    '원장 값이다.'));
  root.appendChild(c2);
}

function methodology(root){

  /* --- 집합투자증권 --- */
  const fr=D.data['rwa_fund_result'];
  if(fr){
    const i=frameIdx(fr);
    const c=el('div','card set-method-fund');
    c.appendChild(el('h3',null,'집합투자증권 (LTA · MBA · Fallback, CRE60)'));
    const bar=el('div','toolbar');
    const sel=el('select','sel');
    [['as_is','원장 채택값 (정보 가용성 기준)'],
     ['look_through','전건 LTA 강제 (CRE60.5)'],
     ['mandate','전건 MBA 강제 (CRE60.7)'],
     ['fallback','전건 Fallback 1250% (CRE60.9)']].forEach(([v,t])=>{
      const o=el('option');o.value=v;o.textContent=t;sel.appendChild(o)});
    bar.appendChild(sel);c.appendChild(bar);
    const pane=el('div');c.appendChild(pane);
    const COL={look_through:'rwa_lta',mandate:'rwa_mba',fallback:'rwa_fallback'};
    function draw(){
      pane.innerHTML='';
      const base=fr.rows.reduce((a,r)=>a+(r[i.adopted_rwa]||0),0);
      const pick=sel.value;
      const alt=fr.rows.reduce((a,r)=>a+(pick==='as_is'
        ? (r[i.adopted_rwa]||0) : (r[i[COL[pick]]]||0)),0);
      const g=el('div','grid');
      [['원장 채택 RWA',base,''],
       ['선택 방법 RWA',alt,alt>base?'bad':alt<base?'good':''],
       ['차이',alt-base,Math.abs(alt-base)<1?'':'warn']].forEach(([k,v,t])=>{
        const cc=el('div','card kpi');
        cc.appendChild(el('div','lab',k));
        cc.appendChild(el('div','val '+t,fmtMoney(v)));
        cc.appendChild(el('div','sub',base?((v/base-1)*100).toFixed(1)+'% (채택 대비)':''));
        g.appendChild(cc)});
      pane.appendChild(g);
      pane.appendChild(table({table:'rwa_fund_result',
        columns:['fund_id','fund_name','adopted_method','rw_lta','rw_mba','rw_fallback','adopted_rwa'],
        labels:['펀드','펀드명','채택 방법','LTA RW','MBA RW','Fallback RW','채택 RWA'],
        rows:fr.rows.map(r=>[r[i.fund_id],r[i.fund_name],r[i.adopted_method],
          r[i.rw_lta],r[i.rw_mba],r[i.rw_fallback],r[i.adopted_rwa]]),
        total:fr.total,shown:fr.rows.length}));
    }
    sel.onchange=draw;draw();
    root.appendChild(c);
  }

  /* --- 유동화 --- */
  const sr=D.data['rwa_sec_result'];
  if(sr){
    const i=frameIdx(sr);
    const c=el('div','card set-method-sec');
    c.appendChild(el('h3',null,'유동화 (SEC-IRBA · ERBA · SA, CRE40.41 계층)'));
    const bar=el('div','toolbar');
    const sel=el('select','sel');
    [['as_is','원장 채택값 (CRE40.41 계층)'],
     ['irba','전건 SEC-IRBA (가능한 건만)'],
     ['erba','전건 SEC-ERBA (등급 있는 건만)'],
     ['sa','전건 SEC-SA']].forEach(([v,t])=>{
      const o=el('option');o.value=v;o.textContent=t;sel.appendChild(o)});
    bar.appendChild(sel);c.appendChild(bar);
    const pane=el('div');c.appendChild(pane);
    const COL={irba:'rwa_irba',erba:'rwa_erba',sa:'rwa_sa'};
    function draw2(){
      pane.innerHTML='';
      const base=sr.rows.reduce((a,r)=>a+(r[i.adopted_rwa]||0),0);
      let alt=0,skipped=0;
      sr.rows.forEach(r=>{
        if(sel.value==='as_is'){alt+=r[i.adopted_rwa]||0;return}
        const v=r[i[COL[sel.value]]];
        /* 산출 불가(등급 없음 등)를 0으로 채우지 않는다. 채우면 자본이
           사라지고 그 사실이 화면 어디에도 안 남는다. */
        if(v==null||Number.isNaN(v)){skipped++;alt+=r[i.adopted_rwa]||0}
        else alt+=v;
      });
      const g=el('div','grid');
      [['원장 채택 RWA',base,''],['선택 방법 RWA',alt,alt>base?'bad':alt<base?'good':''],
       ['차이',alt-base,Math.abs(alt-base)<1?'':'warn']].forEach(([k,v,t])=>{
        const cc=el('div','card kpi');
        cc.appendChild(el('div','lab',k));
        cc.appendChild(el('div','val '+t,fmtMoney(v)));
        g.appendChild(cc)});
      pane.appendChild(g);
      if(skipped)pane.appendChild(el('div','note',
        `산출 불가 ${skipped}건은 채택값을 유지했다.`));
      pane.appendChild(table({table:'rwa_sec_result',
        columns:['tranche_id','tranche_name','adopted_method','rw_sa','rw_erba','rw_irba','adopted_rw','floor_applied'],
        labels:['트렌치','트렌치명','채택','SA RW','ERBA RW','IRBA RW','채택 RW','하한 적용'],
        rows:sr.rows.map(r=>[r[i.tranche_id],r[i.tranche_name],r[i.adopted_method],
          r[i.rw_sa],r[i.rw_erba],r[i.rw_irba],r[i.adopted_rw],r[i.floor_applied]]),
        total:sr.total,shown:sr.rows.length}));
    }
    sel.onchange=draw2;draw2();
    root.appendChild(c);
  }

  /* --- 제안 --- */
  const c3=el('div','card set-method-proposal');
  c3.appendChild(el('h3',null,'방법론 변경 제안'));
  const bar=el('div','toolbar');
  const dom=el('select','sel');
  ['집합투자증권','유동화','파생(SA-CCR)'].forEach(x=>{
    const o=el('option');o.value=x;o.textContent=x;dom.appendChild(o)});
  const why=el('input','input');why.type='text';
  why.placeholder='변경 사유 (필수, 정보 가용성 변화·감독 지적·정책 결정 등)';
  bar.appendChild(dom);bar.appendChild(why);c3.appendChild(bar);
  const gen=el('button','btn primary','제안 생성');c3.appendChild(gen);
  const err=el('div','note bad');err.hidden=true;c3.appendChild(err);
  const out=el('pre','mono');out.style.whiteSpace='pre-wrap';c3.appendChild(out);
  gen.onclick=()=>{
    err.hidden=true;out.textContent='';
    if(STATE.killed&&eqv(STATE.killScope,'전사')){
      err.textContent='비상정지 중. 제안을 만들지 않는다.';err.hidden=false;return}
    if(!why.value.trim()){err.textContent='사유는 필수다.';err.hidden=false;return}
    const path={'집합투자증권':'risk_lib/datamodel/funds.py (approach 결정 규칙)',
      '유동화':'risk_lib/datamodel/securitisation.py (CRE40.41 계층)',
      '파생(SA-CCR)':'risk_lib/ccr.py (SF·α·담보 인식)'}[dom.value];
    out.textContent=JSON.stringify({
      proposal:'산출 방법론 변경',domain:dom.value,reason:why.value.trim(),
      asof:D.meta.asof,run_id:D.meta.run_id,apply_path:path,
      procedure:['방법론 코드 반영','파이프라인 재실행','자체검증(2선) FAIL 0',
                 '독립검증(3선) 재요청 (방법론 변경은 지문을 바꾼다)',
                 '게이트 통과 후 결재']},null,2);
  };
  root.appendChild(c3);
}

/* ---- 기관 설정 (기관 축 원장) --------------------------------------------
   화면이 기관 값을 짓지 않는다. 표시되는 것은 전부 inst_master·inst_profile·
   inst_portfolio_mix·inst_country_mix·intl_label_lexicon 원장의 행이고,
   컬럼 표시명도 그 스펙에서 온다. */
function instRowPairs(frameName,code){
  const f=instFrame(frameName);
  if(!f)return null;
  const i=frameIdx(f);
  const hit=f.rows.find(r=>r[i.institution_code]===code);
  if(!hit)return null;
  return f.columns.map((c,k)=>[
    (f.labels&&f.labels[k])||c, hit[k]===null?'-':hit[k]]);
}

function institutions(root){

  const code=D.meta.institution_code;

  /* 선택 기관 상세. 마스터 행과 프로파일 행을 원장 컬럼 순서 그대로 */
  const cur=el('div','card inst-current');
  cur.appendChild(el('h3',null,'선택 기관'));
  const bar=el('div','toolbar');
  bar.appendChild(rawEl('span','pill',code));
  const mr=(D.institution&&D.institution.master_row)||{};
  if(mr.data_origin)bar.appendChild(rawEl('span','pill'+
    (eqv(mr.data_origin,'합성')?' warn':''),mr.data_origin));
  if(mr.evidence_status)bar.appendChild(rawEl('span','pill',mr.evidence_status));
  cur.appendChild(bar);
  const m=instRowPairs('inst_master',code);
  if(m){cur.appendChild(el('h4',null,'기관 원장 (inst_master)'));
    cur.appendChild(simpleTable(['항목','값'],m));}
  const p=instRowPairs('inst_profile',code);
  if(p){cur.appendChild(el('h4',null,'기관 프로파일 (inst_profile)'));
    cur.appendChild(simpleTable(['항목','값'],p));}
  if(!m&&!p)cur.appendChild(el('div','note',
    '선택 기관의 원장 행이 payload 에 없다'));
  cur.appendChild(el('div','meta',
    '데이터 출처가 합성인 기관은 실존 기관의 수치가 아니라 업권 유형의 공개된 '+
    '성격을 모수로 옮긴 가상 기관이다. 국내 표본 기관의 실명과 규모 구분은 '+
    '근거가 없어 채우지 않았고 근거 상태를 미확인으로 두었다.'));
  root.appendChild(cur);

  /* 실은 산출. 어느 기관의 어느 기준일이 실렸는가 */
  const reg=el('div','card inst-runs');
  reg.appendChild(el('h3',null,'기관별 실린 산출'));
  reg.appendChild(simpleTable(
    ['기관코드','기관명','권역','유형','규제체계','보고통화','데이터 출처',
     '실린 기준일'],
    institutionRows().map(r=>[
      r.institution_code,instName(r),r.region||'-',r.institution_type||'-',
      r.regulatory_regime||'-',r.currency||'-',r.data_origin||'-',
      r.loaded?Object.keys(INSTS[r.institution_code]).sort().join(' · ')
              :T('산출 미적재')])));
  root.appendChild(reg);

  /* 원장 전량 */
  [['기관 원장','inst_master'],
   ['기관 프로파일 원장','inst_profile'],
   ['기관별 자산군 구성','inst_portfolio_mix'],
   ['기관별 국가 구성','inst_country_mix'],
   ['라벨 어휘집','intl_label_lexicon']].forEach(([title,name])=>{
    const f=instFrame(name);
    const c=el('div','card');
    c.appendChild(el('h3',null,title));
    if(f){c.appendChild(table(f));c.appendChild(srcMeta(f))}
    else c.appendChild(el('div','note','원장 '+name+' 이 payload에 없다'));
    root.appendChild(c)});
}

/* ---- 화면 메뉴 구조 설정 ----
   NAVGROUPS 는 코드의 기본 트리다. 사용자가 순서를 바꾸거나 숨긴 것은 이 브라우저의
   localStorage 에만 남고(키 rynta-nav), 실행·원장·다른 사용자에게는 아무 영향이 없다.
   모르는 라벨은 무시하고 저장 목록에 없는 항목은 원래 자리 뒤에 붙는다. */
const NAV_KEY='rynta-nav';
function navPrefs(){let p=null;try{p=JSON.parse(localStorage.getItem(NAV_KEY)||'null')}catch(e){}
  const r=(p&&typeof p==='object')?{order:p.order||{},hidden:Array.isArray(p.hidden)?p.hidden:[]}:{order:{},hidden:[]};
  /* 데모 빌드: 데모 목록 밖의 화면과 비어 버린 그룹을 메뉴에서 감춘다. 화면 자체는 만들어지므로
     화면 안 링크로는 여전히 열린다. */
  const demo=window.__DEMO__;
  if(Array.isArray(demo)&&demo.length){const keep=new Set(demo),hide=new Set(r.hidden);
    const walk=items=>{let any=false;items.forEach(it=>{
      if(typeof it==='string'){if(keep.has(it))any=true;else hide.add(it)}
      else{const sub=walk(it[1]);const self=keep.has(it[0]),leaf=TABS.some(t=>t[0]===it[0]);
        if(!self&&(leaf||!sub))hide.add(it[0]);if(self||sub)any=true}});return any};   /* 화면을 여는 부모 항목은 목록에 없으면 감춘다 */
    walk(NAVGROUPS);r.demoHidden=[...hide].filter(x=>r.hidden.indexOf(x)<0);r.hidden=[...hide]}
  return r}
function navSavePrefs(p){try{localStorage.setItem(NAV_KEY,JSON.stringify(p))}catch(e){}}
function navTree(){
  const p=navPrefs();
  const sortBy=(items,key)=>{const ord=p.order[key];if(!Array.isArray(ord))return items;
    const rank=x=>{const i=ord.indexOf(typeof x==='string'?x:x[0]);return i<0?ord.length:i};
    return items.map((it,k)=>[it,k]).sort((a,b)=>rank(a[0])-rank(b[0])||a[1]-b[1]).map(x=>x[0])};
  const walk=(items,key)=>sortBy(items,key).map(it=>typeof it==='string'?it:[it[0],walk(it[1],it[0])]);
  return sortBy(NAVGROUPS,'').map(([g,items])=>[g,walk(items,g)]);
}
function navSettings(root){
  root.appendChild(el('p','lead','화면 메뉴 트리의 그룹·화면 순서를 바꾸고 안 쓰는 항목을 숨긴다. 바꾸면 왼쪽 메뉴에 바로 반영된다. 설정은 이 브라우저(localStorage)에만 남고 실행·원장·다른 사용자에게는 영향이 없다.'));
  const p=navPrefs(),hidden=new Set(p.hidden);
  const c=el('div','card');c.appendChild(el('h3',null,'메뉴 트리 (위·아래로 옮기고 숨김을 켜고 끈다)'));
  const bar=el('div','toolbar');
  const reset=el('button','btn','기본 메뉴로 되돌리기');reset.type='button';
  reset.onclick=()=>{try{localStorage.removeItem(NAV_KEY)}catch(e){}p.order={};hidden.clear();rebuildNav();render()};
  bar.appendChild(reset);c.appendChild(bar);
  const box=rawEl('div','navedit');c.appendChild(box);
  root.appendChild(c);
  const n=el('div','card');n.appendChild(el('h3',null,'저장된 설정'));
  n.appendChild(el('div','meta','저장 키 rynta-nav · 숨긴 항목과 그룹별 순서. 역할 칩과 화면 검색은 이 설정 위에서 다시 거른다.'));
  const pre=rawEl('pre','mono');n.appendChild(pre);root.appendChild(n);
  const save=()=>{p.hidden=[...hidden];navSavePrefs(p);rebuildNav();render()};
  function move(key,items,k,dir){const labels=items.map(it=>typeof it==='string'?it:it[0]);const j=k+dir;
    if(j<0||j>=labels.length)return;[labels[k],labels[j]]=[labels[j],labels[k]];p.order[key]=labels;save()}
  function rows(items,key,depth){
    items.forEach((it,k)=>{const isGroup=typeof it!=='string',label=isGroup?it[0]:it;
      const r=rawEl('div','nrow');r.style.paddingLeft=(depth*18)+'px';
      r.appendChild(rawEl('span','nlab'+(isGroup?' grp':'')+(hidden.has(label)?' off':''),T(label)));
      const up=rawEl('button','btn');up.type='button';up.textContent='▲';up.title=T('위로');up.disabled=k===0;up.onclick=()=>move(key,items,k,-1);
      const dn=rawEl('button','btn');dn.type='button';dn.textContent='▼';dn.title=T('아래로');dn.disabled=k===items.length-1;dn.onclick=()=>move(key,items,k,1);
      const hb=el('button','btn',hidden.has(label)?'표시':'숨김');hb.type='button';
      hb.onclick=()=>{if(hidden.has(label))hidden.delete(label);else hidden.add(label);save()};
      r.appendChild(up);r.appendChild(dn);r.appendChild(hb);box.appendChild(r);
      if(isGroup)rows(it[1],label,depth+1)})}
  function render(){box.innerHTML='';rows(navTree(),'',0);pre.textContent=JSON.stringify(navPrefs(),null,1)}
  render();
}

function settings(root){
  runRegistry(root);
  labelSettings(root);
  formMapSettings(root);
  /* 시나리오 설정은 별도 화면(위기상황 > 시나리오 설정)으로 옮겼다 */
}

/* ---- 범위형 비상정지 (PLT-016) (부문 단위로 조회를 세운다) ---- */
function killedFor(domain){
  return STATE.killed&&(eqv(STATE.killScope,'전사')||domain===STATE.killScope);
}

/* ---- 도메인 세부화면 (원장 나열 + 부문 차트. 전 값이 payload 원장이다) ---- */
/* ---- 코드 마스터 정렬. rdm_code_master 가 정본이다 ----
   등급·건전성 분류는 선언 순서가 업무 순서다. 가나다순은 틀린 정렬이다. */
let _CODE_ORDER=null;
function codeRank(tableName,col){
  if(!_CODE_ORDER){
    _CODE_ORDER={};
    const f=D.data['rdm_code_master'];
    if(f){const i=frameIdx(f);
      f.rows.forEach(r=>{
        (_CODE_ORDER[r[i.code_set]]=_CODE_ORDER[r[i.code_set]]||{})
          [r[i.code]]=r[i.sort_order]})}
  }
  return _CODE_ORDER[tableName+'.'+col]||_CODE_ORDER[col]||null;
}
function sortByCode(values,tableName,col){
  const rank=codeRank(tableName,col);
  const out=[...values];
  if(rank)out.sort((a,b)=>(rank[a]??1e9)-(rank[b]??1e9));
  return out;
}

/* 전이행렬 피봇 (세그먼트 선택, 행·열은 코드 마스터 순서, 대각선 강조) */
function migrationPivot(root){
  const f=D.data['crm_rating_migration'];
  if(!f)return;
  const i=frameIdx(f);
  const c=el('div','card');
  c.appendChild(el('h3',null,'등급 전이행렬 (피봇)'));
  const bar=el('div','toolbar');
  const sel=el('select','sel');
  sortByCode([...new Set(f.rows.map(r=>r[i.segment]))],
             'crm_rating_migration','segment')
    .forEach(sg=>{const o=el('option');o.value=sg;
      o.textContent='세그먼트 · '+sg;sel.appendChild(o)});
  bar.appendChild(sel);c.appendChild(bar);
  const pane=el('div');c.appendChild(pane);
  function draw(){
    pane.innerHTML='';
    const rows=f.rows.filter(r=>r[i.segment]===sel.value);
    const grades=sortByCode(
      [...new Set(rows.flatMap(r=>[r[i.from_grade],r[i.to_grade]]))],
      'crm_rating_migration','from_grade');
    const cell={};let mx=0;
    rows.forEach(r=>{
      const k=r[i.from_grade]+'>'+r[i.to_grade];
      cell[k]=(cell[k]||0)+r[i.share];mx=Math.max(mx,cell[k])});
    /* 대각선이 능선으로 서고 등급 하락은 그 오른쪽 비탈로 흘러 보인다 */
    pane.appendChild(bars3d(grades.map(fr=>grades.map(to=>cell[fr+'>'+to])),
      grades,grades,{title:'전이 확률 (시작 등급 × 도착 등급)',
        fmt:v=>(v*100).toFixed(1)+'%'}));
    const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
    tr.appendChild(el('th',null,'시작 \\ 도착'));
    grades.forEach(g=>tr.appendChild(el('th','num',g)));
    th.appendChild(tr);t.appendChild(th);
    const tb=el('tbody');
    grades.forEach(fr=>{
      const x=el('tr');
      const h=el('td',null,fr);h.style.fontWeight='700';x.appendChild(h);
      grades.forEach(to=>{
        const v=cell[fr+'>'+to];
        const td=el('td','num',v==null?'-':(v*100).toFixed(1)+'%');
        if(v!=null){
          td.style.background=`rgba(66,169,255,${(0.06+0.5*v/mx).toFixed(3)})`;
          td.title=`${fr} → ${to} · ${(v*100).toFixed(2)}%`;
        }
        if(fr===to)td.style.boxShadow='inset 0 0 0 1px var(--lineage)';
        x.appendChild(td)});
      tb.appendChild(x)});
    t.appendChild(tb);w.appendChild(t);pane.appendChild(w);
    pane.appendChild(el('div','meta',
      `세그먼트 ${sel.value} · 전이 ${rows.length}건. 행·열은 코드 마스터 `+
      `순서(등급 사다리), 대각선 테두리는 등급 유지`));
    pane.appendChild(srcMeta(f));
  }
  sel.onchange=draw;draw();
  root.appendChild(c);
}

function autoCharts(root,specs){
  const cards=[];
  (specs||[]).forEach(([title,tab,labCols,valCol,opt])=>{
    const f=D.data[tab];
    /* 표본(shown<total)으로 분포를 그리면 원장을 잘못 말한다. autoChart 와 같은 규칙. */
    if(!f||f.shown<f.total)return;
    const i=frameIdx(f);
    const g=new Map();
    f.rows.forEach(r=>{
      const k=labCols.map(c=>r[i[c]]).join(' · ');
      g.set(k,(g.get(k)||0)+(valCol?(r[i[valCol]]||0):1))});
    const items=[...g.entries()].map(([k,v])=>({label:k,value:v}))
      .sort((a,b)=>b.value-a.value).slice(0,10);
    cards.push(hbars(items,{title,money:opt?.money!==false,share:opt?.share!==false,
      src:srcMeta(f)}))});
  /* 자동차트가 둘 이상이면 격자로 나눠 붙인다. 항목 적은 카드가 화면 폭을
     통째로 쓰면 빈 판이 된다. */
  if(cards.length>1){const g=el('div','agrid');cards.forEach(c=>g.appendChild(c));splitGrid(g);root.appendChild(g)}
  else cards.forEach(c=>root.appendChild(c));
}
function screenOf(defs){
  return root=>{
    if(defs.lead)root.appendChild(el('p','lead',defs.lead));
    if(defs.charts)defs.charts(root);
    autoCharts(root,defs.autochart);
    (defs.forms||[]).forEach(fid=>{
      const f=D.forms.find(x=>x.form_id===fid);
      if(f){const pane=el('div');renderForm(pane,f);root.appendChild(pane)}
    });
    defs.tables.forEach(([title,key])=>{
      const f=D.data[key];
      const c=el('div','card');c.appendChild(el('h3',null,title));
      if(f){c.appendChild(table(f));c.appendChild(srcMeta(f))}
      else c.appendChild(el('div','note','원장 '+key+' 이 payload에 없다'));
      root.appendChild(c)});
  };
}


/* ---- 원장 우선 화면. 왼쪽 원장 목록, 가운데 선택 원장의 격자(같은 단위
   그룹 안에서만 비례하는 셀 안 막대), 오른쪽 선택 행의 출처 패널. 모든 숫자가
   원장 행으로 되돌아간다는 것을 화면 구조로 보인다. ---- */
function ledgerFirst(tables,initial){
  return root=>{
    const lay=el('div','ledger');
    const tree=el('div','ltree');
    const sheet=el('div','sheet');
    const prov=el('div','prov');
    lay.appendChild(tree);lay.appendChild(sheet);lay.appendChild(prov);
    root.appendChild(lay);
    let cur=initial||tables[0][1],selRow=null;
    const buttons={};
    tables.forEach(([title,key])=>{
      const f=D.data[key];
      const b=rawEl('button');b.type='button';
      b.appendChild(rawEl('span',null,key));
      b.appendChild(rawEl('small',null,f?f.total.toLocaleString():T('미탑재')));
      b.title=T(title);
      b.onclick=()=>{cur=key;selRow=null;draw()};
      buttons[key]=b;tree.appendChild(b)});
    const cat=D.catalog||[];
    function draw(){
      Object.keys(buttons).forEach(k=>buttons[k].classList.toggle('on',k===cur));
      sheet.innerHTML='';prov.innerHTML='';
      const f=D.data[cur];
      const meta=cat.find(x=>x.name===cur);
      const head=el('div','card');
      head.appendChild(rawEl('h3',null,cur+(meta?' · '+meta.korean:'')));
      if(meta)head.appendChild(rawEl('div','meta',meta.product+' · '+meta.grain+' · PK '+meta.pk));
      sheet.appendChild(head);
      if(!f){sheet.appendChild(el('div','note','원장 '+cur+' 이 payload에 없다'));return}
      const i=frameIdx(f);
      const isNum=f.columns.map((_,k)=>f.rows.some(r=>typeof r[k]==='number'));
      /* 같은 단위 그룹 안에서만 비례. 비율(1 이하)과 금액을 한 척도에 두지 않는다. */
      const maxes=f.columns.map((_,k)=>{if(!isNum[k])return null;
        const vals=f.rows.map(r=>r[k]).filter(v=>typeof v==='number');
        const small=vals.filter(v=>Math.abs(v)<=1.5),big=vals.filter(v=>Math.abs(v)>1.5);
        return {small:Math.max(...small.map(Math.abs),0)||1,big:Math.max(...big.map(Math.abs),0)||1}});
      const w=el('div','tw'),t=el('table'),th=el('thead'),tr=el('tr');
      tr.appendChild(el('th','rn','#'));
      f.columns.forEach((c,k)=>{const lab=colLabel(f,k);const h=el('th',isNum[k]?'num':null,lab);
        if(lab!==c)h.title=c;tr.appendChild(h)});
      th.appendChild(tr);t.appendChild(th);
      const tb=el('tbody');
      if(!selRow)selRow=f.rows[0];
      f.rows.forEach((r,ri)=>{
        const x=el('tr',r===selRow?'on':null);
        x.appendChild(rawEl('td','rn',String(ri+1)));
        r.forEach((v,k)=>{const td=el('td',isNum[k]?'num':null);
          if(typeof v==='number'&&maxes[k]){
            const m=Math.abs(v)<=1.5?maxes[k].small:maxes[k].big;
            const bar=rawEl('span','ib');bar.style.width=Math.max(1,Math.abs(v)/m*48).toFixed(0)+'px';
            td.appendChild(bar)}
          td.appendChild(document.createTextNode(v===null?'-':fmtNum(v)));
          x.appendChild(td)});
        x.onclick=()=>{selRow=r;draw()};
        tb.appendChild(x)});
      t.appendChild(tb);w.appendChild(t);sheet.appendChild(w);
      sheet.appendChild(srcMeta(f));
      /* 출처 패널 */
      const r=selRow;
      const c1=el('div','card');
      c1.appendChild(el('h3',null,'선택 행의 출처'));
      const chain=el('div','chain');
      const node=(k,v,mono)=>{const n=rawEl('div','pnode');n.appendChild(rawEl('b',null,T(k)));
        n.appendChild(rawEl('div',mono?'mono':'',v));return n};
      const link=()=>rawEl('div','plink');
      if(cur==='val_audit_ledger'){
        const v=r[i.value];
        chain.appendChild(node('값',r[i.label]+' · '+(typeof v==='number'?(Math.abs(v)<=1.5?pctv(v,2):fmtMoney(v)):String(v))));
        chain.appendChild(link());
        chain.appendChild(node('코드',r[i.code_module]+' · '+r[i.code_function]+'()',true));
        chain.appendChild(link());
        chain.appendChild(node('규제 근거',r[i.citation]));
        chain.appendChild(link());
        chain.appendChild(node('실행',D.meta.run_id+' · '+T('지문')+' '+D.meta.digest.slice(0,12)+' · seed '+D.meta.seed,true));
      }else{
        f.columns.forEach((c,k)=>{if(r[k]==null||r[k]==='')return;
          chain.appendChild(node(colLabel(f,k),String(r[k]).length>90?String(r[k]).slice(0,90)+'…':String(r[k]),/hash|digest|id$/i.test(c)))});
      }
      c1.appendChild(chain);
      prov.appendChild(c1);
      const c2=el('div','card');
      c2.appendChild(el('h3',null,'재현 지문'));
      const kv=el('div','kv');
      [['실행',D.meta.run_id],['지문',D.meta.digest.slice(0,16)],['seed',String(D.meta.seed)],
       ['기준일',D.meta.asof],['테이블',D.meta.n_tables+T('장')]].forEach(([k,v])=>{
        kv.appendChild(rawEl('b',null,T(k)));kv.appendChild(rawEl('span','mono',v))});
      c2.appendChild(kv);

      prov.appendChild(c2);
      const gs=gateState();
      const c3=el('div','card');
      c3.appendChild(el('h3',null,'검증 상태'));
      c3.appendChild(dotlist([
        {label:`${T('자체검증 (2선)')} FAIL ${gs.n.FAIL} · WARN ${gs.n.WARN}`,tone:gs.n.FAIL?'bad':'warn'},
        {label:`${T('상시 독립검증 (3선)')} ${T(gs.iv.status)}`,tone:gs.ok?'good':'bad'}]));
      prov.appendChild(c3);
    }
    draw();
  };
}

function exceptionQueue(root){
  const f=D.data['gov_exception_action'];
  if(!f)return;
  const i=frameIdx(f);
  const g=groupSum(f,'status','due_days');
  root.appendChild(hbars(g.map(x=>({label:'상태 '+x.key,value:x.n,
    sub:null,tone:eqv(x.key,'접수')?'warn':eqv(x.key,'조치중')?'bad':undefined})),
    {title:'예외 상태 분포 (자동상계 금지, 종결은 사람 승인 후)',
     money:false,share:true,src:srcMeta(f)}));
}

function commercial(root){
  const C=D.commercial;
  root.appendChild(el('p','lead',
    '사업성 산출. 규제 산출물이 아니다. 제출 지문·독립검증 대상에 넣지 않으며 '+
    '모든 금액은 가정 원장에서 계산으로만 나온다. 전부 합성 가정이며 실제 '+
    '견적은 계약 가정으로 교체된다.'));
  const dc=C.double_counting;
  const note=el('div','note'+(dc.length?' bad':''));
  note.textContent=dc.length
    ? 'ROI 이중계상 '+dc.length+'건 ('+dc.join(' · ')+')'
    : 'ROI 이중계상 검증 통과. 편익 항목마다 출처 가정이 하나씩이다 (COM-007)';
  root.appendChild(note);
  [['패키지 견적 (COM-002·003·004·005)','quotes'],
   ['ROI 편익 (항목별 1회 계상, COM-007)','roi'],
   ['가정 원장 (COM-001·006)','assumptions'],
   ['GTM Funnel 단계 정의 (COM-008)','funnel']].forEach(([t,k])=>{
    const c=el('div','card');c.appendChild(el('h3',null,t));
    c.appendChild(table(C[k]));root.appendChild(c)});
}

const DETAIL_SCREENS=[
  ['원천·계약','A · 원천 인터페이스 (계약·스냅샷·표준 매핑)',screenOf({
    autochart:[['원천 시스템별 수신 행수','rdm_source_contract',
                ['source_system'],'actual_rows',{money:false}]],
    tables:[['원천 인터페이스 계약','rdm_source_contract'],
            ['수신 스냅샷 원장','rdm_snapshot'],
            ['표준코드 매핑','rdm_canonical_map']]})],
  ['DQ·대사','A · 데이터품질 (규칙·판정·대사)',screenOf({
    autochart:[['대사 축별 원천 합계','rdm_reconciliation',['axis','status'],'source_total',{share:false}]],
    tables:[['DQ 규칙 원장','rdm_dq_rule'],['DQ 판정 결과','rdm_dq_result'],
            ['집계·대사','rdm_reconciliation']]})],
  ['예외·조치','A · 예외·조치 워크플로 (접수→조치→종결)',screenOf({
    charts:exceptionQueue,
    tables:[['예외·조치 큐','gov_exception_action'],
            ['경보·조치 정책 바인딩','gov_alert_policy']]})],
  ['담보·보증','A · 담보·보증·재무 원장',screenOf({
    autochart:[['담보유형별 평가액','rdm_collateral',['collateral_type'],'market_value'],
               ['보증유형별 보증액','rdm_guarantee',['protection_type'],'guaranteed_amount']],
    tables:[['담보 원장','rdm_collateral'],['보증 원장','rdm_guarantee'],
            ['차주 재무','rdm_obligor_financial']]})],
  ['등급 전이','MDL · 등급 전이행렬 (세그먼트별 피봇)',screenOf({
    charts:migrationPivot,
    tables:[['PD 보정','crm_pd_calibration'],
            ['모형 성능','crm_performance'],['등급 이동행렬','crm_rating_migration'],
            ['LGD 구성요소','crm_lgd_component']]})],
  ['조기경보','B · 조기경보(EWS) (신호·단계·조치)',screenOf({
    charts:root=>{if(DOMAIN_CHARTS['PRD-CRM'])DOMAIN_CHARTS['PRD-CRM'](root)},
    tables:[['조기경보 신호','crm_ews_signal']]})],
  ['가격검증·IPV','C · 독립가격검증 (거래·위험요소·IPV)',screenOf({
    charts:root=>{if(DOMAIN_CHARTS['PRD-MKT'])
      {const ipv=D.data['mkt_ipv'];if(ipv){const i=frameIdx(ipv);
        const open=ipv.rows.filter(r=>r[i.is_break]);
        root.appendChild(hbars(open.sort((a,b)=>b[i.days_open]-a[i.days_open])
          .slice(0,8).map(r=>({label:`${r[i.trade_id]} · ${r[i.source]}`,
            value:r[i.days_open],sub:`차이 ${fmtMoney(r[i.diff])}`,
            tone:r[i.days_open]>=5?'bad':'warn'})),
          {title:'미해소 경과일 상위',money:false,
           src:srcMeta(ipv,TP('미해소',TC(open.length,'건')))}))}}},
    tables:[['거래 원장','mkt_trade'],['위험요소','mkt_risk_factor'],
            ['독립가격검증','mkt_ipv']]})],
  ['백테스팅','C · VaR 백테스팅 (예외 달력·손익 대 경계)',screenOf({
    charts:root=>{const bt=D.data['mkt_backtest_exception'];
      if(bt){root.appendChild(pnlChart(bt));root.appendChild(calheat(bt))}},
    tables:[['백테스팅 관측 원장','mkt_backtest_exception']]})],
  ['VaR·ES','C · VaR·기대손실(ES) 원장',screenOf({
    autochart:[['측정치별 금액','mkt_var_es',['measure','confidence'],'value']],
    tables:[['VaR·ES','mkt_var_es']]})],
  ['손실·회수','D · 운영손실 (사건·회수·자본)',screenOf({
    charts:root=>{if(DOMAIN_CHARTS['PRD-OPR'])DOMAIN_CHARTS['PRD-OPR'](root)},
    tables:[['손실사건 원장','opr_loss_event'],['회수 원장','opr_recovery'],
            ['운영리스크 자본','opr_capital']]})],
  ['KRI·통제','D · KRI·통제 (지표·통제·경보정책)',screenOf({
    autochart:[['통제 증빙 상태','opr_control',['evidence_status'],null,{money:false}]],
    tables:[['핵심리스크지표','opr_kri'],['통제 원장','opr_control'],
            ['경보·조치 정책','gov_alert_policy']]})],
  ['NCR·건전성','S · 증권 건전성 (NCR·재무·적기시정조치)',screenOf({
    autochart:[['NCR 구성요소별 금액','ncr_component',['category','component'],'amount']],
    tables:[['NCR 구성','ncr_component'],['재무상태','pru_balance_sheet'],
            ['유동성 비율','pru_liquidity_ratio'],['경영실태평가(CAMEL)','pru_camel'],
            ['적기시정조치','pru_prompt_action']]})],
  ['시장 RWA','C · 시장리스크 위험가중자산 (소요자기자본 서식·VaR/ES 원장)',screenOf({
    autochart:[['위험군별 위험가중자산','rwa_market_component',['risk_class'],'rwa'],
               ['위험군별 소요자기자본','rwa_market_component',['risk_class'],'capital']],
    forms:['BR-05'],
    tables:[['VaR·ES 원장','mkt_var_es']]})],
  ['시장 포트폴리오','C · 시장리스크 포트폴리오 상세 (포지션·자본·VaR 배분)',screenOf({
    autochart:[['포트폴리오별 위험가중자산','mkt_portfolio_capital',['portfolio_id','risk_class'],'rwa'],
               ['포트폴리오별 VaR·ES 배분','mkt_var_es_portfolio',['measure','portfolio_id'],'value']],
    tables:[['포지션 원장','mkt_position'],
            ['포트폴리오 × 위험군 자본','mkt_portfolio_capital'],
            ['VaR·ES 배분','mkt_var_es_portfolio']]})],
  ['포트폴리오 설정','⚙ · 트레이딩 포트폴리오 설정 (구분·배분 가중치·한도 비중)',screenOf({
    tables:[['포트폴리오 설정 원장','mkt_portfolio'],
            ['트레이딩북 배정 현황','mkt_trade']]})],
  ['운영 RWA','D · 운영리스크 위험가중자산 (소요자기자본 서식·산출방법)',screenOf({
    charts:root=>{const f=D.data['opr_capital'];
      if(!f)return;const i=frameIdx(f);
      root.appendChild(hbars(f.rows.map(r=>({
        label:'산출방법 '+r[i.method],value:r[i.rwa],
        sub:'소요자본 '+fmtMoney(r[i.capital])})),
        {title:'산출방법별 위험가중자산',src:srcMeta(f)}))},
    forms:['BR-06'],
    tables:[['운영리스크 자본 원장','opr_capital']]})],
  ['집합투자증권','CIU · 집합투자증권 (모펀드·편입자산·운용지침, CRE60)',screenOf({
    autochart:[['펀드별 채택 위험가중자산','rwa_fund_result',['fund_name'],'adopted_rwa'],
               ['자산군별 편입 시가','rdm_fund_holding',['asset_class'],'market_value']],
    tables:[['펀드 마스터','rdm_fund_master'],['편입자산 (LTA 입력)','rdm_fund_holding'],
            ['운용지침 한도 (MBA 입력)','rdm_fund_mandate'],
            ['위험가중자산 (세 방법·채택값)','rwa_fund_result']]})],
  ['파생상품','DRV · 파생 마스터·기초자산·넷팅집합 (CRE52 SA-CCR)',screenOf({
    autochart:[['거래상대방별 명목','rdm_derivative_master',['counterparty'],'notional'],
               ['자산군별 명목','rdm_derivative_underlying',['asset_class'],'notional']],
    tables:[['파생 마스터','rdm_derivative_master'],['기초자산 (다리)','rdm_derivative_underlying'],
            ['넷팅집합','rdm_netting_set'],['FRTB 위험군별 민감도','mkt_derivative_sensitivity']]})],
  ['유동화','SEC · 유동화 딜·트렌치·풀 (CRE40~45 SA·ERBA·IRBA)',screenOf({
    autochart:[['딜별 보유 위험가중자산','rwa_sec_result',['deal_name'],'adopted_rwa'],
               ['트렌치별 보유액','rdm_sec_tranche',['tranche_name'],'holding_amount']],
    tables:[['유동화 딜 마스터','rdm_sec_master'],['트렌치','rdm_sec_tranche'],
            ['기초자산 풀','rdm_sec_pool'],['위험가중자산 (세 방법·채택값)','rwa_sec_result']]})],
  ['집계 원장','AGG · 도메인별 익스포저 집계',screenOf({
    autochart:[['자산군별 익스포저(신용 축)','agg_credit_exposure',['asset_class'],'ead'],
               ['리프라이싱 구간별 익스포저(ALM 축)','agg_alm_exposure',['repricing_bucket'],'ead']],
    tables:[['신용 집계','agg_credit_exposure'],['시장 집계','agg_market_exposure'],
            ['운영손실 집계','agg_operational_loss'],['ALM 집계','agg_alm_exposure'],
            ['위기상황 집계','agg_stress_exposure']]})],
  ['상업성','$ · 사업성 (견적·ROI·Funnel, 규제 산출물 아님)',commercial],
  ['시뮬레이션','SIM · 자본비율 영향도 (설명용 산술, 승인·제출값 아님)',simulation],
  ['한도관리','LIM · 다차원 한도·소진율',limitsScreen],
  ['오버레이','OVR · 수동조정(오버레이) (사유·증빙·승인·만료)',overlay],
  ['거시지표 모니터링','E · 거시·금융지표 모니터링 (시나리오 심도의 근거)',macroMonitor],
  ['역스트레스','RST · 역방향 위기상황 (자본 임계를 뚫는 심도)',reverseStress],
  ['시나리오 설정','SET · 위기상황 시나리오 설정 (축·심도·신규 제안)',scenarioScreen],
  ['코드 마스터','SET · 코드 마스터 관리 (정렬 정본)',codeMasterAdmin],
  ['코드 매핑','SET · 계정·상품 코드 × 리스크 대상·특성 매핑',codeScope],
  ['모형 인벤토리','MDL · 모형 인벤토리 (전 도메인, 신용·시장·ALM·위기·기후·전사)',modelInventory],
  ['검증 일정','MDL · 모형 검증 일정 (주기·경과·의존·한계)',modelValidationSchedule],
  ['모형리스크','MDL · 모형리스크 관리 (등급별 거버넌스·운영 상태)',modelRiskGovernance],
  ['변별력·안정성','MDL · 신용모형 성능 (Gini·KS·PSI)',modelPerformance],
  ['등급 보정','MDL · 등급 보정 (예측 PD 대 실측 부도율, O/E)',modelCalibration],
  ['산출 방법론','SET · 산출 방법론 (LTA/MBA · SEC 계층 선택)',methodology],
  ['금리리스크','E · 은행계정 금리리스크(IRRBB) (충격 ΔEVE·ΔNII·버킷 현재가치)',
   almIrrbbScreen],
  ['현금흐름 원장','E · ALM 현금흐름 (계약 대 행동조정)',almCashflowScreen],
  ['유동성 사다리','E · 만기 사다리 (유입·유출·누적갭·반대매매가능자산)',
   almLadderScreen],
  ['유동성리스크','E · 유동성비율 상세 (LCR·NSFR 항목별 잔액×계수=가중액)',
   almLiquidityScreen],
  ['생존기간','E · 생존기간 (스트레스별 소진 경로)',almSurvivalScreen],
  ['ALM 계수 원장','E · ALM 계수·수기입력 모수 (승인·근거 상태)',almParamScreen],
  ['국내 금리리스크','E · [별표 9-1] 국내 금리리스크 (ΔEVE·ΔNII·아웃라이어·공시)',
   krIrrbbScreen],
  ['행동모형 추정','E · 고객행동모형 추정 (조기상환·중도해지)',bhvModelScreen],
  ['비만기성예금 코어','E · 비만기성예금 코어 (세 추정방법·<표3> 상한)',nmdCoreScreen],
  ['행동모형 백테스트','E · 고객행동모형 백테스트 (표본외 실적 대비)',
   bhvBacktestScreen],
  ['PD 추정','IRB · PD 추정 (장기평균 부도율·하한·MoC)',pdEstimateScreen],
  ['LGD 추정','IRB · LGD 추정 (회수곡선·경기침체·관측중단)',lgdEstimateScreen],
  ['CCF 추정','IRB · CCF 추정 (관측설계·상관·보수화)',ccfEstimateScreen],
  ['부도자산 LGD','IRB · 부도자산 LGD (ELBE·충당금 비교)',defaultedLgdScreen],
  ['회수 할인율','IRB · 회수 할인율 (CAPM 관측·추정·승인·적용)',
   capmDiscountScreen],
  ['BEEL·PLGD','IRB · 부도자산 LGD (BEEL 곡선·PLGD·신뢰수준 민감도)',
   beelPlgdScreen],
  ['모형 거버넌스','IRB · 모형 거버넌스·사후검증 (적용·실측·허용범위)',
   irbGovernanceScreen],
  ['LGD·EAD 실측검증','B · LGD·EAD 실측 검증 (추정 대 실현)',lgdEadBacktestScreen],
  ['거액 설정','LEX · 거액익스포져 설정 (한도율·보고기준·면제정책)',lexSettingScreen],
  ['거액 분석','LEX · 거액익스포져 분석 (순위·대체·연결그룹·총액한도)',
   lexAnalysisScreen],
  /* 아래 여덟은 산출은 되는데 전용 화면이 없어 범용 조회기로만 닿던 원장을
     묶은 것이다. 계보 추출기가 '미배선 31장'으로 세던 자리이며, 지울 것이
     아니라 화면을 붙일 자리였다. 전부 생산 함수가 있고 24장은 요건 등록부에
     묶여 있다. */
  ['변경통제','GOV · 변경통제 (정책·요청·영향·게이트·실행)',screenOf({
    tables:[['변경통제 정책','gov_change_policy'],
            ['변경요청 원장','gov_change_request'],
            ['변경 영향대상','gov_change_impact'],
            ['변경 배포 게이트','gov_change_gate'],
            ['변경통제 실행기록','gov_change_control']]})],
  ['모형 수명주기','GOV · 모형 단계 (정의·현재상태·전이)',screenOf({
    autochart:[['현재 단계별 모형 수','gov_model_state',['current_stage'],null,{money:false}],
               ['통제 상태별 모형 수','gov_model_state',['control_status'],null,{money:false}]],
    tables:[['모형 단계 정의','gov_model_stage'],
            ['모형 현재 단계','gov_model_state'],
            ['모형 단계 전이','gov_model_transition']]})],
  ['접근통제·직무분리','GOV · 접근통제 (역할·권한·직무분리·필드정책)',screenOf({
    autochart:[['접근 판정 결과','gov_access_decision',['decision'],null,{money:false}],
               ['직무분리 상충 심각도','gov_sod_conflict',['severity'],null,{money:false}]],
    tables:[['사용자 역할 배정','gov_user_role'],
            ['역할 권한 원장','gov_role_permission'],
            ['직무분리 상충 역할','gov_sod_conflict'],
            ['접근 판정 원장','gov_access_decision'],
            ['필드 권한·마스킹 정책','ui_field_policy']]})],
  ['AI 거버넌스','AIG · 에이전트 추적 (프롬프트·마스킹·수동조정)',screenOf({
    charts:aiGovCharts,
    tables:[['프롬프트·도구·출력 로그','aig_agent_trace'],
            ['전송 마스킹 규칙','aig_redaction_rule'],
            ['수동조정 원장','aig_adjustment']]})],
  ['실행·감사추적','GOV · 실행 식별과 감사기록 (해시체인·근거원장)',ledgerFirst([
    ['통합 실행 원장','gov_unified_run'],
    ['실행 통제 이슈','gov_run_issue'],
    ['감사기록 해시체인','gov_audit_chain'],
    ['산출 근거 원장','val_audit_ledger'],
    ['계산엔진 어댑터','int_engine_adapter'],
    ['엔진 입출력 선언','int_engine_io']],'val_audit_ledger')],
  ['ICAAP 인벤토리','ICP · 리스크 인벤토리와 중요성 (분류·판정·자본매핑)',screenOf({
    autochart:[['리스크별 내부자본 (EC)','icaap_capital_map',['capital_pillar','risk_id'],'ec_amount'],
               ['중요성 등급별 리스크 수','icaap_materiality',['grade'],null,{money:false}]],
    tables:[['리스크 인벤토리','icaap_risk_taxonomy'],
            ['리스크 중요성 평가','icaap_materiality'],
            ['중요성 판정 정책','icaap_materiality_policy'],
            ['리스크·내부자본 매핑','icaap_capital_map']]})],
  ['경영조치·제출','ST · 경영조치 발동과 제출 이력',screenOf({
    autochart:[['시나리오별 경영조치 발동 건수','st_management_action',['scenario','status'],null,{money:false}],
               ['제출 상태별 서식 수','reg_submission',['status'],null,{money:false}]],
    tables:[['경영조치 발동표','st_action_playbook'],
            ['경영조치 발동 기록','st_management_action'],
            ['업무보고서 제출 이력','reg_submission']]})],
  ['AI 사고 스트레스','ST · AI 사고 시나리오 스트레스 (사고유형별 심도 · 거시 결합 · 역스트레스)',screenOf({
    lead:'AI 사고 유형마다 기준·악화·심각 세 심도를, 거시 심각 시나리오와의 결합을 함께 다축 위기상황 엔진에 얹은 결과다. 모수 대부분은 재량 관리값이며 근거와 근거 상태는 모수 원장에 있다.',
    charts:aiStressCharts,
    tables:[['시나리오별 영향 요약','st_ai_impact'],
            ['역스트레스 임계값','st_ai_reverse'],
            ['시나리오 정의','st_ai_scenario'],
            ['시나리오 모수 (근거·근거 상태)','st_ai_param'],
            ['분기별 자본·유동성 경로','st_ai_path']]})],
  ['조회 거버넌스','UIX · 승인 View 와 조회계획 (레이아웃 제안 포함)',screenOf({
    tables:[['승인 View 마스터','ui_view'],
            ['자연어 조회계획','ui_query_plan'],
            ['비정형 레이아웃 제안','ui_layout_proposal']]})],
  /* 기타리스크 · 기후리스크. 상세설계(2026-09-06) 요건 대비 엔진 산출 수준까지. */
  ['기후 개요','CLR · 기후리스크 개요 (전환·물리 ECL 상승, NGFS 자본 경로, 시나리오, 요건 커버리지)',climateOverview],
  ['전환위험','CLR · 전환위험 (탄소가격 → 부문 PD 상승 → ECL 상승)',climateTransition],
  ['물리적 위험','CLR · 물리적 위험 (재해강도 → 부문 LGD 상승 → ECL 상승)',climatePhysical],
  ['기후 자본 경로','CLR · 기후 자본 경로 (NGFS 3시나리오 × 2030~2060 보통주자본비율)',climateCapital],
  /* 금융배출량과 기후 공시. 원장 clm_fe_* 10장, disc_climate_* 4장. 차주 단위 원장은 표로만 보인다. */
  ['금융배출량','CLR · 금융배출량 (기업대출 · 귀속계수 · 자료 유형과 데이터 품질 · 민감도 · 예외)',screenOf({
    lead:'기업대출 차주의 온실가스 배출 가운데 은행 몫을 귀속계수로 나눠 받은 시범 산출이다. 차주 재무와 배출 자료는 합성이고 업종 계수는 미국 공표 계수이며, 설정값은 기관 승인 전이다.',
    charts:financedCharts,
    tables:[['금융배출량 요약','clm_fe_summary'],
            ['금융배출량 구성','clm_fe_breakdown'],
            ['금융배출량 민감도','clm_fe_sensitivity'],
            ['금융배출량 예외','clm_fe_exception'],
            ['금융배출량 차주별 결과','clm_fe_borrower_result'],
            ['금융배출량 차주 재무 입력','clm_fe_borrower_input'],
            ['금융배출량 차주 배출 자료 입력','clm_fe_emission_input'],
            ['세부 업종과 업종 계수 부문의 대응','clm_fe_sector_map'],
            ['금융배출량 업종 계수','clm_fe_sector_factor'],
            ['금융배출량 설정 수치','clm_fe_param']]})],
  ['기후 공시','CLR · 기후 공시 (적용 판정 · 제도 일정 · 공시 요구 항목과 근거 · 관할권 비교)',screenOf({
    lead:'국내 지속가능성 공시의 적용 단계와 이 기관의 판정, 제도 일정, 공시 요구 항목별 값과 원천 원장, 관할권 비교다. 일정은 확인일 현재의 상태이며 법 개정이 전제인 항목은 따로 표시한다.',
    charts:disclosureCharts,
    tables:[['기후 공시 적용 판정','disc_climate_applicability'],
            ['기후 공시 사실값과 근거','disc_climate_fact'],
            ['기후 공시 제도 일정','disc_climate_calendar'],
            ['기후 공시 관할권 비교','disc_climate_jurisdiction']]})],
  /* AI리스크. 해설서(2026-09-08) UI-01~12 가운데 원장이 실재하는 화면만 만든다. */
  ['AI 관제 데스크','AIR · AI 관제 데스크 (활동 로그 · 커버리지 경로 · 도메인 능선 · 인계 현 · 5차원 격자 · 관계 그래프)',aiDesk],
  ['AI 리스크 개요','AIR · AI 리스크 개요 (인벤토리·게이트·비상정지·마스킹·요건 커버리지·화면 대응)',aiOverview],
  ['AI 인벤토리·위험분류','AIR · AI 인벤토리와 위험분류 (에이전트·모드·위험등급·도구·권한)',screenOf({
    lead:'등록 필드는 이름·모드·위험등급·산정 근거·도구·범위·쓰기권한·오너·도메인이고, 위험등급은 영향 × 노출 기준의 저·중·고다.',
    charts:aiInventoryCharts,
    autochart:[['위험등급 × 모드별 에이전트 수','agent_registry',['risk_tier','mode'],null,{money:false}],
               ['도메인별 에이전트 수','agent_registry',['domain'],null,{money:false}]],
    tables:[['에이전트 레지스트리','agent_registry']]})],
  ['실행승인·게이트','AIR · 실행승인과 게이트 (4-Eyes·접근 판정·직무분리·비상정지)',screenOf({
    lead:'승인은 검토자와 승인자를 나누고 직무분리 여부를 기록하며, 접근은 역할 권한 행이 있어야 허용된다.',
    charts:aiApprovalCharts,
    autochart:[['승인 결정 × 직무분리 충족','gov_approval',['decision','segregation_ok'],null,{money:false}],
               ['접근 판정 결과','gov_access_decision',['decision'],null,{money:false}]],
    tables:[['4-Eyes 승인 기록','gov_approval'],['접근 판정','gov_access_decision'],
            ['직무분리 충돌표','gov_sod_conflict'],['범위형 비상정지 이력','agent_killswitch']]})],
  ['정보흐름·마스킹','AIR · 정보흐름과 마스킹 (전송 규칙·적중·필드정책·승인 View)',screenOf({
    lead:'외부 전송 전 마스킹·차단 규칙과 추적 구간별 적중, 조회 필드의 마스킹·집계최소단위 정책, 읽기전용 승인 View 다.',
    charts:aiFlowCharts,
    autochart:[['마스킹 규칙 × 조치','aig_redaction_rule',['action','applies_to'],null,{money:false}],
               ['추적 구간별 마스킹 적중','aig_agent_trace',['phase'],'redaction_hits',{money:false}]],
    tables:[['전송 마스킹 규칙','aig_redaction_rule'],['에이전트 추적 사슬','aig_agent_trace'],
            ['필드 정책 (마스킹·집계최소단위)','ui_field_policy'],['승인 View','ui_view']]})],
  ['사고·경보·중단','AIR · 사고·경보·중단 (실행 통제 이슈·경보 정책·예외 조치·비상정지)',screenOf({
    lead:'실행 통제 이슈, 경보 정책과 제출 차단, 예외·조치 큐, 범위형 비상정지 이력이다.',
    charts:aiIncidentCharts,
    autochart:[['실행 통제 이슈 (단계 × 종류)','gov_run_issue',['stage','kind'],null,{money:false}],
               ['경보 정책 × 제출 차단','gov_alert_policy',['alert_type','blocks_submission'],null,{money:false}]],
    tables:[['실행 통제 이슈','gov_run_issue'],['경보 정책','gov_alert_policy'],
            ['예외·조치 큐','gov_exception_action'],['범위형 비상정지 이력','agent_killswitch']]})],
  /* Agent 위험도 등급과 등급별 위험 관리 (요건정의서 v0.94 4.9·4.11~4.13). 원장 aig_* 18장. */
  ['Agent 위험도 등급','AIR · Agent 위험도 등급 (영향 × 노출 · 고정·불허·보류 · 등급 봉투)',screenOf({
    lead:'영향 4항목과 노출 4항목으로 저·중·고 등급을 정한다. 수치는 예시 설정값이며 기관 승인 전이다.',
    charts:agentTierCharts,
    tables:[['Agent 위험도 등급 산정 결과','aig_tier_assessment'],
            ['Agent 등급 항목 수준 입력','aig_tier_input'],
            ['Agent 산정 단위 등록부','aig_agent_unit'],
            ['등급 봉투와 항목별 대사','aig_tier_envelope'],
            ['Agent 등급 이행','aig_tier_migration'],
            ['Agent 위험도 등급 항목과 수준 기준','aig_tier_criteria'],
            ['Agent 위험도 등급 판정 규칙','aig_tier_rule'],
            ['등급별 관리 기준 (결정 권한·필수 통제)','aig_tier_policy']]})],
  ['Agent 위험 관리','AIR · Agent 위험 관리 (감내수준 지표 · 한도 · 전이 · 내부 가산 · 사후 검증)',screenOf({
    lead:'등급별 한도와 감내수준 지표, 사고 전이, 내부 관리 가산이다. 규제 자본비율은 바꾸지 않는다.',
    charts:agentRiskCharts,
    tables:[['Agent 위험 감내수준 지표','aig_risk_appetite'],
            ['Agent 한도 계층 점검','aig_limit_layer'],
            ['Agent별 한도와 사용','aig_agent_limit'],
            ['Agent 위험가중 사용량','aig_weighted_usage'],
            ['Agent 사고의 타 리스크 전이 평가','aig_contagion'],
            ['Agent 내부 관리 가산','aig_internal_addon'],
            ['Agent 등급 체계 사후 검증','aig_tier_backcheck'],
            ['Agent 관측 기록 요약','aig_agent_observation'],
            ['Agent 위험 기관 설정 수치','aig_tier_param']]})],
  ['실행 통제 연계','AIR · 실행 통제 연계 (RYNTA Bifrost 통제 기록 · RYNTA Heimdall 지표 · 차단장치 조건)',screenOf({
    lead:'RYNTA Bifrost 의 실행 통제 기록이 RYNTA Heimdall 지표가 되고, 지표 초과는 차단장치 조건으로 돌아간다.',
    charts:agentLinkCharts,
    tables:[['실행 통제와 위험 관리의 연결','aig_control_link'],
            ['Agent별 한도와 사용','aig_agent_limit']]})],
];

/* 메뉴 트리. 그룹은 시각적 계층이고, 리프 순서가 화면 목록의 순서를 정한다.
   앞 4개 리프(콕핏·정형·비정형·A RDM) 순서는 바꾸지 않는다. */
/* 항목은 리프 라벨(문자열) 또는 [하위그룹, [...]]. 트리는 재귀로 그린다. */
/* 부문 마커(A/B/C…·Δ)는 메뉴에서 뺀다. 트리 들여쓰기가 이미 부문을
   말한다. 부문 개요는 2레벨 리프-부모, 마커 없던 세부화면은 3레벨이다. */
const NAVGROUPS=[
  /* 보고서가 통제센터 위다. 경영진이 먼저 보는 것이 위에 있어야 한다.
     콕핏은 실무 운영 화면이고 이쪽은 결재선·이사회·감독당국으로 나가는 산출물이다. */
  ['보고서',['종합보고서','감독보고','NCR·건전성']],
  ['통제센터',['콕핏','시뮬레이션','한도관리','예외·조치']],
  ['조회·컴포저',['정형 조회','비정형 UI']],
  /* 모형은 신용에만 있지 않다. 도메인 축으로 따로 세운다(사용자 지적).
     원장이 crm_ 스키마에 산다는 것과 신용 모형이라는 것은 다른 말이다. */
  ['모형',[
    ['모형 인벤토리',['검증 일정','모형리스크']],
    ['신용모형',['변별력·안정성','등급 보정','등급 전이']],
    /* 내부등급법 추정은 신용모형 성능과 다른 것을 본다. 성능은 변별력이고
       추정은 값 자체와 하한·MoC·관측기간이다. 그래서 하위그룹을 따로 둔다. */
    ['내부등급법 추정',['PD 추정','LGD 추정','CCF 추정','회수 할인율',
                        '부도자산 LGD','BEEL·PLGD',
                        '모형 거버넌스','LGD·EAD 실측검증']],
    ['고객행동모형',['행동모형 추정','비만기성예금 코어','행동모형 백테스트']],
  ]],
  ['리스크데이터',[
    ['RDM',['원천·계약','DQ·대사','담보·보증','집계 원장']],
    ['선행 원장',['집합투자증권','파생상품','유동화']],
  ]],
  ['위험가중자산(RWA)',[
    ['신용',['조기경보','신용 RWA','ECL']],
    ['거액익스포져',['거액 설정','거액 분석']],
    ['시장',['가격검증·IPV','백테스팅','VaR·ES','시장 RWA','시장 포트폴리오']],
    ['운영',['손실·회수','KRI·통제','운영 RWA']],
  ]],
  ['ALM·위기상황',[
    /* 국내 감독기준 화면과 BCBS 계정 화면은 나란히 두되 섞지 않는다.
       적용 계정이 다르므로 두 화면의 수치를 한 문장에서 비교하지 않는다. */
    ['ALM',['금리리스크','국내 금리리스크','현금흐름 원장','유동성 사다리',
            '유동성리스크','생존기간','ALM 계수 원장']],
    ['위기상황',['거시지표 모니터링','시나리오 설정','역스트레스','AI 사고 스트레스',
              'ICAAP 인벤토리','경영조치·제출']],
  ]],
  /* 기후리스크. 화면은 엔진 산출 수준(부문 계수·NGFS 경로)까지이고 개요에 지구본 히트맵이 있다. */
  ['기후리스크',['기후 개요','전환위험','물리적 위험','기후 자본 경로','금융배출량','기후 공시']],
  /* AI리스크. 해설서(2026-09-08) UI-01~12 를 따르되 원장이 실재하는 화면만 둔다.
     에이전트 운영과 추적 화면은 검증·거버넌스에서 이리로 옮겼다. */
  ['AI리스크',[
    'AI 관제 데스크','AI 리스크 개요','AI 인벤토리·위험분류',
    'Agent 위험도 등급','Agent 위험 관리','실행 통제 연계',
    '실행승인·게이트','정보흐름·마스킹','사고·경보·중단',
    ['운영·추적',['에이전트','AI 거버넌스']],
  ]],
  ['검증·거버넌스',[
    ['검증',['요건 추적']],
    '변경','오버레이',
    ['통제',['변경통제','모형 수명주기','접근통제·직무분리',
             '실행·감사추적','조회 거버넌스']],
  ]],
  ['데이터·설정',[
    '데이터모델',
    ['⚙ 설정',['기관 설정','포트폴리오 설정','코드 마스터','코드 매핑','산출 방법론','메뉴 구조']],
    /* 사업성은 규제 산출물이 아니다. 제출 지문·독립검증 대상이 아니므로
       메뉴 맨 끝에 둔다. */
    '상업성',
  ]],
];
/* 역할별 메뉴. 역할 칩을 고르면 그 역할이 쓰는 화면만 남고 나머지는 접힌다.
   기본은 전체다. 화면을 지우는 것이 아니라 보이는 범위를 좁힐 뿐이다. */
function navLeaves(name){
  const out=[];
  const walk=items=>items.forEach(it=>{
    if(typeof it==='string')out.push(it);
    else{out.push(it[0]);walk(it[1])}});
  NAVGROUPS.forEach(([g,items])=>{if(!name||g===name)walk(items)});
  return out;
}
const NAV_ROLES=[
  ['','전체',()=>null],
  ['exec','경영진',()=>['종합보고서','감독보고','NCR·건전성','콕핏','한도관리','예외·조치',
     '역스트레스','거시지표 모니터링','경영조치·제출','검증','KRI·통제','기후 개요','AI 리스크 개요',
     'Agent 위험 관리']],
  ['ops','실무',()=>navLeaves('통제센터').concat(navLeaves('조회·컴포저'),navLeaves('리스크데이터'),
     navLeaves('위험가중자산(RWA)'),navLeaves('ALM·위기상황'),navLeaves('기후리스크'),navLeaves('AI리스크'),
     ['감독보고','NCR·건전성','데이터모델','코드 마스터','코드 매핑'])],
  ['model','모형검증',()=>navLeaves('모형').concat(['검증','오버레이','변경','모형 수명주기',
     '산출 방법론','행동모형 백테스트'])],
  ['audit','감사',()=>navLeaves('검증·거버넌스').concat(navLeaves('AI리스크'),['데이터모델','기관 설정','감독보고',
     '종합보고서'])],
];

const TABS=[
  ['종합보고서','종합보고서 (자본·유동성·KRI·CRO 액션)',executiveReport],
  ['콕핏','00 전사 리스크 콕핏',cockpit],
  ['정형 조회','정형 조회 스튜디오 · Governed Query',structured],
  ['비정형 UI','비정형 Adaptive UI Composer',adaptive],
  /* 위험데이터마트 화면은 합성데이터 고지와 소관 부서를 맨 위에 둔다.
     이 화면의 수치가 원장 그대로라서, 실적 수치로 오인될 여지가 가장 크다. */
  ['RDM','A · 리스크데이터 (유연집계·가공·정합성·계보)',
   r=>{reviewNotice(r,'RDM');
       domain(r,'PRD-RDM',null,null)}],
  ['신용','B · 신용리스크 (모형·파라미터·회수·경보)',
   r=>domain(r,'PRD-CRM',null,null)],
  ['신용 RWA','B · 신용리스크 위험가중자산',
   r=>domain(r,'PRD-RWA',null,null)],
  ['ECL','B · 기대신용손실',
   r=>domain(r,'PRD-ECL',null,null)],
  ['시장','C · 시장리스크 (가격평가·위험요소·ES·백테스팅)',
   r=>domain(r,'PRD-MKT',null,null)],
  ['운영','D · 운영리스크 (손실데이터·PSMOR)',
   r=>domain(r,'PRD-OPR',null,null)],
  ['ALM','E · ALM (IRRBB·LCR·NSFR)',
   r=>domain(r,'PRD-ALM',null,null)],
  ['위기상황','E · 통합위기상황분석 (심각도별 전 단계 산출과정)',stressDeepDive],
  ['감독보고','R · 금감원 업무보고서',regulatory],
  ['검증','F · 검증 두 층, 자체검증(2선)과 상시 독립검증(3선)',validation],
  ['에이전트','G · 에이전트 운영 · 권한 · Kill Switch',agents],
  ['변경','Δ · 리스크 변경 팩토리',changes],
  ['데이터모델','정규 데이터모델 카탈로그',catalogView],
  ['요건 추적','REQ · 업무요건 추적 (v9.6.0 131건 · 기후리스크 72건 · AI리스크 76건 대비 구현 재고조사)',reqTrace],
  ...DETAIL_SCREENS.map(([lab,title,fn])=>[lab,title,fn]),
  ['⚙ 설정','⚙ · 설정 (기준일 · 표시명 · 코드 매핑 · 시나리오)',settings],
  ['기관 설정','⚙ · 기관 설정 (권역 · 유형 · 규제체계 · 데이터 출처)',
   institutions],
  ['메뉴 구조','⚙ · 화면 메뉴 구조 설정 (그룹·순서·숨김 · 이 브라우저에만 저장)',navSettings],
];

let repaintAll=()=>{};                   /* boot에서 실체가 채워진다 */
let paintNavTools=()=>{};                /* 메뉴 도구(검색·역할 칩)의 표시 문자열 */
let rebuildNav=()=>{};                   /* 메뉴 구조 설정이 바뀌면 메뉴를 다시 짠다 */

/* 승인·이력은 **실행에 속한다**. proposal_id는 (view, 프롬프트)의 해시라
   실행이 바뀌어도 같으므로, 그대로 두면 이전 실행 데이터로 받은 승인이 새
   실행 화면에 "승인 적용"으로 뜬다. 다른 산출물에 승인 도장이 옮겨 찍히는
   것이다. 실행별로 보관하고 전환 시 맞바꾼다. 실행의 신원은 기준일만이
   아니라 (기관, 기준일)이다. 기관을 빼면 A은행 화면에서 받은 승인이 같은
   기준일의 B은행 화면에 그대로 찍힌다. */
function runKey(d){return (d.meta.institution_code||'-')+'|'+d.meta.asof}
function stashRun(){
  STATE.byRun=STATE.byRun||{};
  STATE.byRun[runKey(D)]={approved:STATE.approved,history:STATE.history};
}
function applyRun(next){
  const kept=(STATE.byRun&&STATE.byRun[runKey(next)])||{approved:{},history:{}};
  STATE.approved=kept.approved;STATE.history=kept.history;

  D=next;
  paintChips();
  paintFoot();
  const fa=$('#foot-asof');if(fa)fa.textContent=D.meta.asof;
  const fs=$('#foot-seed');if(fs)fs.textContent=String(D.meta.seed);
  repaintAll();
}
function setRun(a){
  if(!RUNS[a])return;
  stashRun();applyRun(RUNS[a]);
}

/* 기관 전환. 기준일 전환과 같은 성질이다. 미리 산출해 실은 실행 사이를
   오갈 뿐 화면이 다른 기관의 산출을 만들지 않는다. 기준일 축은 기관마다
   다를 수 있으므로 선택기를 다시 채우고, 지금 보던 기준일이 그 기관에도
   있으면 유지한다. 없으면 그 기관의 마지막 기준일로 간다. */
function setInst(code){
  const runs=INSTS[code];
  if(!runs)return;
  stashRun();
  RUNS=runs;
  const asofs=Object.keys(RUNS).sort();
  const want=asofs.indexOf(D.meta.asof)>=0?D.meta.asof:asofs[asofs.length-1];
  const asel=$('#asofsel');
  if(asel){
    asel.innerHTML='';
    asofs.forEach(a=>{const o=el('option');o.value=a;o.textContent=a;
      asel.appendChild(o)});
    asel.value=want;
  }
  applyRun(RUNS[want]);
}

/* 기관 표시명은 원장(inst_master.name_ko·name_en)에서 온다. 화면 언어에 따라
   **어느 컬럼을 보일지**만 고르고 번역하지는 않는다. 한쪽이 비어 있으면
   다른 쪽을, 둘 다 비었으면 기관코드를 쓴다. */
function instName(row){
  if(!row)return '';
  const a=LANG==='ko'?row.name_ko:row.name_en;
  return a||row.name_en||row.name_ko||row.institution_code||'';
}
/* 프레임 한 줄을 컬럼명 객체로. 열 순서에 기대는 코드를 늘리지 않는다. */
function frameObjects(f){
  if(!f)return [];
  return f.rows.map(r=>{const o={};f.columns.forEach((c,k)=>{o[c]=r[k]});
    return o});
}
function instFrame(name){
  return (D.institution&&D.institution.tables&&
          D.institution.tables[name])||null;
}
/* 기관 원장 전량. 원장에 있어도 산출이 실리지 않은 기관이 있을 수 있으므로
   `loaded` 를 함께 준다. 선택기에는 실린 기관만 올린다. 산출이 없는 기관을
   고를 수 있게 하면 화면이 빈 채로 남고 그 이유가 화면에 없다. */
function institutionRows(){
  const rows=frameObjects(instFrame('inst_master'));
  const out=rows.length?rows:Object.keys(INSTS).map(
    c=>({institution_code:c}));
  out.forEach(r=>{r.loaded=Object.prototype.hasOwnProperty.call(
    INSTS,r.institution_code)});
  return out;
}

/* 머리말 칩은 라벨(카탈로그)과 원장 값(실행 메타)이 붙어 있다. 라벨만
   옮기고 값은 그대로 둔다. 기준일 전환과 언어 전환 두 곳에서 같은 함수를
   쓴다. 두 벌로 적으면 한쪽만 고쳐져 화면이 어긋난다. */
function paintChips(){
  const set=(sel,txt)=>{const e=$(sel);if(e)e.textContent=txt};
  set('#chip-run',D.meta.run_id);
  set('#chip-digest',TP('지문',D.meta.digest.slice(0,12)));
  set('#chip-seed',TP('시드',String(D.meta.seed)));
  set('#chip-rows',LANG==='ko'
    ? `테이블 ${D.meta.n_tables}장 · ${D.meta.n_rows.toLocaleString()}행`
    : `${D.meta.n_tables} tables · ${D.meta.n_rows.toLocaleString()} rows`);
  /* 기관 선택기 옵션 표기는 언어에 따라 어느 이름 컬럼을 보일지가 달라진다 */
  const isel=$('#instsel');
  if(isel){[...isel.options].forEach(o=>{
    const nm=instName({name_ko:o.dataset.nameKo||'',
                       name_en:o.dataset.nameEn||'',
                       institution_code:o.value});
    o.textContent=(nm&&nm!==o.value)?(nm+' · '+o.value):o.value})}
  paintGates();
  document.title='RYNTA '+T('에이전틱 UI 스튜디오')+(window.__DEMO__?' (Demo)':'')+' · '+D.meta.asof;
}
/* 결재 게이트 두 층을 머리말에 상시 둔다. 2선은 val_check 의 상태 건수, 3선은
   독립검증 요청의 게이트 상태다. 둘을 한 칩에 합치지 않는다. 3선이 적합이
   아니면 결재는 열리지 않는다(fail-closed). 화면 어디에 있어도 보여야 하므로
   메뉴가 아니라 머리말에 있다. */
function gateState(){
  const v=D.validation,vi=frameIdx(v);
  const n={PASS:0,WARN:0,FAIL:0};
  v.rows.forEach(r=>{const k=r[vi.status];n[k]=(n[k]||0)+1});
  const iv=D.independent||{status:'-'};
  const ok=n.FAIL===0&&eqv(iv.status,'적합');
  const cond=n.FAIL===0&&eqv(iv.status,'조건부');
  return {n,iv,ok,cond};
}
function paintGates(){
  const g=gateState();
  const set=(sel,txt,cls)=>{const e=$(sel);if(!e)return;e.textContent=txt;
    e.className='gate '+cls};
  set('#gate-2',`${T('2선')} FAIL ${g.n.FAIL} · WARN ${g.n.WARN}`,
    g.n.FAIL?'bad':g.n.WARN?'warn':'good');
  const e2=$('#gate-2');if(e2)e2.title=`${T('자체검증')} PASS ${g.n.PASS} · WARN ${g.n.WARN} · FAIL ${g.n.FAIL}`;
  set('#gate-3',T('3선')+' '+T(g.iv.status),
    eqv(g.iv.status,'적합')?'good':eqv(g.iv.status,'조건부')?'warn':eqv(g.iv.status,'응답대기')?'warn':'bad');
  set('#gate-ok',T(g.ok?'결재 가능':g.cond?'결재 조건부':'결재 불가'),
    g.ok?'good':g.cond?'warn':'hard');
  const e=$('#gate-ok');if(e)e.title=T('게이트는 fail-closed 다. 3선 판정이 적합이 아니면 결재 상신이 막힌다.');
}

/* 화면 언어. 초기값은 영어이고, 사용자가 고르면 그 선택이 이긴다. 선택은
   localStorage 에 남아 다음 열람에도 유지된다. 전환은 새로고침 없이 즉시
   다시 그린다(원장은 그대로이고 표시 문자열만 바뀐다). */
const LANG_KEY=I18N.storage_key||'rynta-lang';
function storedLang(){
  try{const v=localStorage.getItem(LANG_KEY);
    return (I18N.langs||['en','ko']).indexOf(v)>=0?v:null}catch(e){return null}
}
/* 마크업에 직접 적힌 문자열(머리말·꼬리말·비상정지 막대)은 el() 을 거치지
   않는다. 원문을 dataset 에 한 번 담아 두고 그 원문으로 다시 옮긴다.
   화면에 이미 그려진 영문을 다시 찾으면 두 번째 전환에서 원문을 잃는다. */
function paintStatic(){
  document.documentElement.lang=LANG;
  [...document.querySelectorAll('[data-i18n]')].forEach(e=>{
    if(e.dataset.ko===undefined)e.dataset.ko=e.textContent.trim();
    e.textContent=T(e.dataset.ko)});
  const rin=$('#killreason');
  if(rin){if(rin.dataset.ko===undefined)rin.dataset.ko=rin.value;
    if(!rin.dataset.touched)rin.value=T(rin.dataset.ko)}
  const nv=$('nav');if(nv)nv.setAttribute('aria-label',T('메뉴'));
  paintNavTools();
  const tb=$('#themebtn');if(tb)paintThemeButton(tb);
  const lb=$('#langbtn');
  if(lb){lb.textContent=(LANG==='en'?T('한국어'):'English');
    lb.title=T('화면 언어를 전환한다. 원장에서 오는 값(차주명·등급·서식 항목명·컬럼명)은 원문 그대로 둔다.');
    lb.setAttribute('aria-label',lb.title)}
  paintChips();
}
/* 메뉴 버튼은 boot() 에서 한 번 만들어지고 화면 다시 그리기의 대상이 아니다.
   원문을 dataset 에 담아 두고 언어 전환 때 이름만 갈아 끼운다. */
function relabelNav(){
  const nav=$('nav');if(!nav)return;
  [...nav.children].forEach(e=>{
    if(e.dataset.ko!==undefined)e.textContent=T(e.dataset.ko)});
}
function setLang(next){
  LANG=next;
  try{localStorage.setItem(LANG_KEY,next)}catch(e){}
  paintStatic();relabelNav();repaintAll();
}
function wireLang(){
  const stored=storedLang();
  if(stored)LANG=stored;
  const b=$('#langbtn');
  if(b)b.onclick=()=>setLang(LANG==='en'?'ko':'en');
}
/* 번역 누락을 사람이 눈으로 세면 빠뜨린다. 브라우저 검사가 화면을 전부
   돌면서 이 목록으로 화면별 번역률을 잰다(tests/test_i18n.py). */
window.__I18N__={miss:I18N_MISS,hit:I18N_HIT,T:s=>T(s),lang:()=>LANG,
                 set:l=>setLang(l)};

/* 화면 밝기. 초기값은 시스템 설정(prefers-color-scheme)을 따르고, 한 번
   고르면 그 선택이 이긴다. 선택은 localStorage 에 남아 다음 열람에도 유지된다.
   외부 리소스를 부르지 않으므로 폐쇄망·아티팩트에서도 그대로 동작한다. */
const THEME_KEY='rynta-theme';
function systemTheme(){
  return (window.matchMedia&&
    window.matchMedia('(prefers-color-scheme: light)').matches)?'light':'dark'}
function currentTheme(){
  return document.documentElement.getAttribute('data-theme')||systemTheme()}
function paintThemeButton(btn){
  const t=currentTheme();
  btn.textContent=T(t==='dark'?'밝은 화면으로':'어두운 화면으로');
  btn.setAttribute('aria-pressed',t==='dark'?'true':'false');
  let stored=null;
  try{stored=localStorage.getItem(THEME_KEY)}catch(e){}
  btn.title=T(stored?'선택한 화면 밝기':'시스템 설정을 따르는 중')+
    ' ('+t+'). '+T('누르면 전환한다.');
}
function wireTheme(){
  const btn=$('#themebtn');
  if(!btn)return;
  btn.onclick=()=>{
    const next=currentTheme()==='dark'?'light':'dark';
    document.documentElement.setAttribute('data-theme',next);
    try{localStorage.setItem(THEME_KEY,next)}catch(e){}
    paintThemeButton(btn)};
  /* 사용자가 아직 고르지 않았으면 시스템 설정 변경을 따라간다. */
  if(window.matchMedia){
    const mq=window.matchMedia('(prefers-color-scheme: light)');
    const onChange=()=>{
      let stored=null;
      try{stored=localStorage.getItem(THEME_KEY)}catch(e){}
      if(!stored)paintThemeButton(btn)};
    if(mq.addEventListener)mq.addEventListener('change',onChange);
    else if(mq.addListener)mq.addListener(onChange);
  }
  paintThemeButton(btn);
}

/* ---- 금융투자업자(NCR 체계) 기관 화면 ---------------------------------------
   외부공시 익스포져 원장으로 산출한 기관(D.meta.regime==='NCR')은 은행 파이프라인 원장이
   없다. 메뉴의 화면을 NCR 화면 묶음으로 그리고, 은행 원장이 필요한 화면은 '해당 없음'과
   볼 화면을 적는다. 값은 payload(ncr_exposure 산출) 그대로이며 화면은 다시 계산하지 않는다.
   표의 컬럼명은 화면이 지은 이름이라 옮기고, 셀 값(원장 문구)은 원문 그대로 둔다. */
function isNcrRun(){return !!(D&&D.meta&&D.meta.regime==='NCR')}
function ncrX(){return D.ncr||{}}
function ncrF(name){return (ncrX().frames||{})[name]||{columns:[],rows:[],total:0,shown:0}}
function ncrWon(v){return (v===null||v===undefined)?'-':Math.round(v).toLocaleString('ko-KR')}
function ncrSub(f,pred){const rows=f.rows.filter(pred);
  return {table:null,labels:null,columns:f.columns,rows:rows,total:rows.length,shown:rows.length}}
function ncrCol(f,name){return f.columns.indexOf(name)}
/* 위험액 화면은 판단에 쓰는 열만 보인다. 전 열은 집계 원장 화면에 있다. */
function ncrPick(f,cols){const ks=cols.map(c=>f.columns.indexOf(c)).filter(k=>k>=0);
  return {table:null,labels:null,columns:ks.map(k=>f.columns[k]),rows:f.rows.map(r=>ks.map(k=>r[k])),
          total:f.total,shown:f.shown}}
const NCR_RISK_COLS=['행 ID','내역','처리','서식 항목','거래상대방','통화','금액','산식','위험값 규칙','위험값','위험액','근거'];
function ncrTile(g,lab,val,sub,tone){const t=rawEl('div','stat');
  t.appendChild(rawEl('div','sl',T(lab)));
  t.appendChild(rawEl('div','sv'+(tone?' '+tone:''),val));
  if(sub)t.appendChild(rawEl('div','ss',sub));g.appendChild(t)}
function ncrCard(title,child,note){const c=el('div','card');
  c.appendChild(el('h3',null,title));if(child)c.appendChild(child);
  if(note)c.appendChild(rawEl('div','meta',note));return c}
function ncrLead(root,txt){root.appendChild(el('p','lead',txt))}
function ncrName(){return LANG==='ko'?D.meta.label:D.meta.label_en}
function ncrInstLine(root){const m=D.meta;
  root.appendChild(rawEl('div','meta',[ncrName(),T('기준일')+' '+m.asof,T(m.data_origin),
    T('개별 기준'),m.run_id].join(' · ')))}
function ncrLinks(root,labels){const bar=el('div','toolbar');
  labels.forEach(l=>{const b=el('button','btn',l);b.type='button';b.onclick=()=>gotoScreen(l);
    bar.appendChild(b)});
  root.appendChild(bar)}
function ncrDiff(f,col){const k=ncrCol(f,col);return r=>(k>=0&&typeof r[k]==='number'&&Math.abs(r[k])>0.5)?'warn':null}
function ncrVerdict(f){const k=ncrCol(f,'판정');return r=>(k>=0&&r[k]==='차이')?'warn':null}
function ncrSign(v){return (v>=0?'+':'')+v.toFixed(2)+'%p'}
function ncrNotes(root){const x=ncrX();
  if((x.sources||[]).length)root.appendChild(rawEl('div','meta',T('원천')+': '+x.sources.join(' · ')));
  root.appendChild(el('div','note','외부 공시로 만든 익스포져 원장입니다. 기관 내부 포지션 원장이 아니며, 공시가 말하지 않는 속성은 가정으로 두거나 공시 세부 합계에 맞춰 역산했습니다. 역산 행은 검증 화면의 역산 등록부에 기준값 민감도와 함께 있습니다.'))}
function ncrHeadTiles(root){const h=ncrX().headline||{};
  const g=rawEl('div','stats kstats');
  ncrTile(g,'순자본비율',pctv(h.ncr,2),T('적기시정조치')+': '+T(h.action),h.action==='해당없음'?'good':'bad');
  ncrTile(g,'공시 순자본비율',pctv(h.ncr_disclosed,2),T('차이')+' '+ncrSign(h.ncr_gap_pp),
    Math.abs(h.ncr_gap_pp)<=1?'warn':'bad');
  ncrTile(g,'영업용순자본',fmtMoney(h.noc),T('순재산액 - 차감 + 가산'));
  ncrTile(g,'총위험액',fmtMoney(h.total_risk),T('시장 + 신용 + 운영'));
  ncrTile(g,'필요유지자기자본',fmtMoney(h.required_capital),T('법정자본금의 70%'));
  if(h.leverage!=null)ncrTile(g,'레버리지비율',pctv(h.leverage,2));
  root.appendChild(g)}
function ncrRiskBars(root){const h=ncrX().headline||{};
  root.appendChild(hbars([{label:T('시장위험액'),value:h.market},{label:T('신용위험액'),value:h.credit},
    {label:T('운영위험액'),value:h.operational}],{title:'총위험액 구성',share:true}))}
function ncrGateLines(root){const iv=D.independent||{};
  const c=el('div','card');c.appendChild(el('h3',null,'검증 두 층'));
  c.appendChild(rawEl('div','mono',T('자체검증 (2선)')+'      '+(iv.self_validation||'-')));
  c.appendChild(rawEl('div','mono',T('상시 독립검증 (3선)')+'  '+T(iv.status||'-')+' ('+(iv.request_id||'-')+')'));
  c.appendChild(el('div','meta','게이트 fail-closed · 응답 없음 = 응답대기 · 결재 상신 차단'));
  root.appendChild(c)}

function ncrOverview(root){
  const x=ncrX(),h=x.headline||{};
  ncrLead(root,'익스포져 원장 행마다 시행세칙 별표 5 위험값을 적용해 시장·신용위험액을 내고, 운영위험액·영업용순자본과 합쳐 순자본비율을 산출했습니다. 공시 서식 금액과 항목별로 대사합니다.');
  ncrInstLine(root);
  ncrHeadTiles(root);
  const f=el('div','card');f.appendChild(el('h3',null,'순자본비율 산식'));
  f.appendChild(rawEl('div','mono','('+ncrWon(h.noc)+' - '+ncrWon(h.total_risk)+') / '+
    ncrWon(h.required_capital)+' = '+pctv(h.ncr,4)));
  f.appendChild(el('div','meta','(영업용순자본 - 총위험액) / 필요유지자기자본 · 금융투자업규정 제3-6조 · 제3-11조'));
  root.appendChild(f);
  ncrRiskBars(root);
  ncrLinks(root,['시장','신용','운영','집계 원장','파생상품','검증']);
  const noc=ncrF('noc');
  root.appendChild(ncrCard('영업용순자본 (순재산액 - 차감 + 가산)',table(noc,{rowClass:ncrVerdict(noc)})));
  const rc=ncrF('recon');
  root.appendChild(ncrCard('공시 대사 (서식 항목별 산출 대 공시)',table(rc,{rowClass:ncrVerdict(rc)}),
    h.matched+' / '+h.n_recon+' '+T('항목 일치')+'. '+
    T('차이가 난 항목은 원인을 원장에 적었습니다. 금액은 0.5원, 비율은 공시 자릿수 반올림 폭 안이면 일치로 봅니다.')));
  const dr=x.disclosure_recalc;
  if(dr)root.appendChild(ncrCard('공시 서식 재계산 (교차확인)',
    simpleTable(['항목','공시','Heimdall','차이','판정'],
      dr.recon.map(r=>[T(r[0]),r[1],r[2],r[3],T(r[4])]),{numeric:true}),
    T('공시 서식 금액을 그대로 넣은 재계산')+': '+pctv(dr.ncr,2)+' ('+dr.matched+'/'+dr.recon.length+' '+
    T('일치')+'). '+T('익스포져 원장 산출과의 차이는 원장에서 공시 세부를 다시 만들 때 생긴 것이며 원인은 위 공시 대사 표에 있습니다.')));
  root.appendChild(ncrCard('자산은 어디로 갔나 (처리 구분별)',table(ncrF('treatment')),
    T('재무상태표 자산총계를 원장 행으로 나눠 차감·위험액·비대상으로 배정했습니다.')+' '+
    T('미배정')+' '+fmtMoney(h.unassigned)));
  ncrNotes(root);
}
function ncrSummary(root){
  ncrLead(root,'금융투자업자 순자본비율 요약입니다. 수치는 익스포져 원장 산출이며 공시와의 차이와 원인은 NCR·건전성 화면에 있습니다.');
  ncrInstLine(root);ncrHeadTiles(root);ncrRiskBars(root);ncrGateLines(root);
  ncrLinks(root,['NCR·건전성','시장','신용','운영','집계 원장','검증']);
}
function ncrMarket(root){
  const h=ncrX().headline||{};
  ncrLead(root,'시장위험액은 주식·금리·외환·집합투자증권등 위험액의 합입니다. 주식과 집합투자증권은 원장 행 금액 × 위험값, 외환은 통화별 순포지션 합계 중 큰 쪽 × 8%입니다.');
  ncrInstLine(root);
  const mi=ncrF('market_items');
  root.appendChild(hbars(mi.rows.map(r=>({label:T(r[0]),value:r[1],sub:T('공시')+' '+fmtMoney(r[2])})),
    {title:'시장위험액 구성'}));
  root.appendChild(ncrCard('시장위험액 항목별 산출 대 공시',table(mi,{rowClass:ncrDiff(mi,'차이')}),
    T('시장위험액')+' '+ncrWon(h.market)+T('원')));
  const ex=ncrF('exposure'),k=ncrCol(ex,'처리');
  const mk=['주식위험액','금리위험액','집합투자증권등위험액'];
  root.appendChild(ncrCard('시장위험액 원장 행',table(ncrPick(ncrSub(ex,r=>mk.indexOf(r[k])>=0),NCR_RISK_COLS)),
    T('행 전 열(계정과목·가정·출처)은 집계 원장 화면에 있습니다.')));
  root.appendChild(ncrCard('외환 순포지션 (통화별)',table(ncrF('fx_net'))));
  root.appendChild(ncrCard('외환 포지션 원장 행 (자산 +, 부채 -)',table(ncrF('fx'))));
  ncrDerivNote(root);
}
function ncrCredit(root){
  const h=ncrX().headline||{};
  ncrLead(root,'신용위험액은 익스포져 × 거래상대방 위험값(별표 5 표 13)입니다. 신용공여는 담보평가액의 50%를 뺀 금액에, 환매조건부매도는 담보증권 평가액에서 시장위험값과 매도액을 뺀 초과분에 위험값을 곱합니다. 적격금융기관 예금은 위험액을 산정하지 않습니다.');
  ncrInstLine(root);
  const ci=ncrF('credit_items');
  root.appendChild(hbars(ci.rows.map(r=>({label:T(r[0]),value:r[1],sub:T('공시')+' '+fmtMoney(r[2])})),
    {title:'신용위험액 구성'}));
  root.appendChild(ncrCard('신용위험액 항목별 산출 대 공시',table(ci,{rowClass:ncrDiff(ci,'차이')}),
    T('신용위험액')+' '+ncrWon(h.credit)+T('원')));
  const ex=ncrF('exposure'),k=ncrCol(ex,'처리');
  root.appendChild(ncrCard('신용위험액 원장 행',table(ncrPick(ncrSub(ex,r=>r[k]==='신용'),NCR_RISK_COLS)),
    T('행 전 열(계정과목·가정·출처)은 집계 원장 화면에 있습니다.')));
  ncrNotes(root);
}
function ncrOperational(root){
  const h=ncrX().headline||{},op=ncrF('operational');
  ncrLead(root,'운영위험액은 법정자본금의 10%와 영업별 영업이익 기준 금액 중 큰 금액에 조정분을 더합니다 (금융투자업규정 제3-23조). 영업별 3개 사업연도 영업이익이 공시되지 않아 영업이익 기준 금액은 공시값을 씁니다.');
  ncrInstLine(root);
  const g=rawEl('div','stats kstats');
  ncrTile(g,'운영위험액',fmtMoney(h.operational),T('공시와 일치'),'good');
  op.rows.slice(1,3).forEach(r=>ncrTile(g,r[0],fmtMoney(r[1])));
  root.appendChild(g);
  root.appendChild(ncrCard('운영위험액 산식',table(op)));
  ncrNotes(root);
}
function ncrLedger(root){
  const h=ncrX().headline||{},ex=ncrF('exposure');
  ncrLead(root,'재무상태표 계정을 공시 표(투자매매 잔액, 타법인 출자현황, 투자자예탁금 예치현황)로 나눈 익스포져 원장 전량입니다. 행마다 처리 구분, 위험값 규칙, 근거(공시·가정·역산)가 있습니다.');
  ncrInstLine(root);
  root.appendChild(ncrCard('재무상태표 대사 (원장 자산 행 합 대 공시)',table(ncrF('bs_tie')),
    T('차이가 0이어야 원장이 자산 전부를 담은 것입니다.')));
  root.appendChild(ncrCard('처리 구분별 합계',table(ncrF('treatment'))));
  const c=el('div','card');c.appendChild(el('h3',null,'익스포져 원장 전량'));
  const bar=el('div','toolbar');
  const mk=(lab,col)=>{const s=rawEl('select','sel');const k=ncrCol(ex,col);
    const o0=rawEl('option',null,T(lab+': 전체'));o0.value='';s.appendChild(o0);
    [...new Set(ex.rows.map(r=>r[k]))].filter(v=>v!=null).sort().forEach(v=>{
      const o=rawEl('option',null,String(v));o.value=String(v);s.appendChild(o)});
    bar.appendChild(s);return [s,k]};
  const [s1,k1]=mk('처리','처리'),[s2,k2]=mk('근거','근거');
  c.appendChild(bar);
  const box=el('div');c.appendChild(box);
  const meta=rawEl('div','meta');c.appendChild(meta);
  const draw=()=>{box.innerHTML='';
    const f=ncrSub(ex,r=>(!s1.value||String(r[k1])===s1.value)&&(!s2.value||String(r[k2])===s2.value));
    box.appendChild(table(f));
    meta.textContent=f.rows.length+' / '+h.n_rows+' '+T('행')};
  s1.onchange=draw;s2.onchange=draw;draw();
  root.appendChild(c);
  ncrNotes(root);
}
function ncrReconcile(root){
  const rc=ncrF('recon');
  ncrLead(root,'서식 항목별 산출 대 공시 대사와 재무상태표 대사입니다. 차이가 난 항목은 원인을 원장에 적고, 원인이 비면 자체검증이 실패로 막습니다.');
  ncrInstLine(root);
  root.appendChild(ncrCard('공시 대사 (서식 항목별 산출 대 공시)',table(rc,{rowClass:ncrVerdict(rc)})));
  root.appendChild(ncrCard('재무상태표 대사 (원장 자산 행 합 대 공시)',table(ncrF('bs_tie'))));
  root.appendChild(ncrCard('역산 등록부 (공시에 속성이 없어 공시 세부 합계에 맞춘 행)',table(ncrF('calibration'))));
  ncrNotes(root);
}
function ncrForm(root){
  const rc=ncrF('recon');
  ncrLead(root,'업무보고서 순자본비율 서식 항목 순서로 익스포져 원장 산출과 공시를 나란히 둡니다. 제출 서식이 아니라 대사용 화면입니다.');
  ncrInstLine(root);
  root.appendChild(ncrCard('순자본비율 서식 (산출 대 공시)',table(rc,{rowClass:ncrVerdict(rc)})));
  ncrGateLines(root);
}
function ncrDerivNote(root){
  const dv=ncrX().derivatives;if(!dv)return;
  root.appendChild(ncrCard('파생상품',null,T('장내파생 명목')+' '+ncrWon(dv.exchange_traded_notional)+' · '+
    T('장외파생 명목')+' '+ncrWon(dv.otc_notional)+' · '+T('파생결합증권')+' '+ncrWon(dv.derivative_linked_securities)+
    ' · '+T('근거')+' '+T(dv.basis)))}
function ncrDerivatives(root){
  const dv=ncrX().derivatives||{};
  ncrLead(root,'파생상품 마스터·기초자산·넷팅집합 화면입니다. 이 기관은 공시 기준일에 파생상품 포지션이 없어 기초자산 내역도 없습니다.');
  ncrInstLine(root);
  const g=rawEl('div','stats kstats');
  ncrTile(g,'장내파생 명목',ncrWon(dv.exchange_traded_notional),T('공시'),'good');
  ncrTile(g,'장외파생 명목',ncrWon(dv.otc_notional),T('공시'),'good');
  ncrTile(g,'파생결합증권',ncrWon(dv.derivative_linked_securities),T('공시'),'good');
  ncrTile(g,'기초자산 내역',String((dv.underlyings||[]).length),T('해당 없음'));
  root.appendChild(g);
  if(dv.note)root.appendChild(ncrCard('공시 근거',rawEl('div',null,dv.note)));
  ncrNotes(root);
}
function ncrValidation(root){
  const iv=D.independent||{},ck=ncrF('checks');
  ncrLead(root,'자체검증(2선)은 같은 코드·같은 가정으로 정합성과 규정 격자를 봅니다. 상시 독립검증(3선)은 적합성검증 팀이 시장·신용·운영위험액과 순자본비율을 독립 재계산합니다. 3선 응답 전에는 결재할 수 없습니다.');
  ncrInstLine(root);
  ncrGateLines(root);
  const kp=ncrCol(ck,'판정');
  root.appendChild(ncrCard('자체검증 (2선) 체크',table(ck,{rowClass:r=>r[kp]==='FAIL'?'bad':r[kp]==='WARN'?'warn':null})));
  root.appendChild(ncrCard('상시 독립검증 (3선) 재계산 대상',table(ncrF('targets')),
    T('요청')+' '+(iv.request_id||'-')+' · '+T(iv.requested_to||'')+' · '+T(iv.status||'-')));
  root.appendChild(ncrCard('역산 등록부 (공시에 속성이 없어 공시 세부 합계에 맞춘 행)',table(ncrF('calibration')),
    T('총위험액 중 역산 행에 기대는 위험액')+' '+pctv((ncrX().headline||{}).calibration_share,1)));
  if((iv.assumptions||[]).length){const c=el('div','card');c.appendChild(el('h3',null,'3선이 도전할 가정'));
    const ul=rawEl('ul');iv.assumptions.forEach(a=>ul.appendChild(rawEl('li',null,a)));c.appendChild(ul);root.appendChild(c)}
}
function ncrNotApplicable(root,label){
  const c=el('div','card');
  c.appendChild(el('h3',null,'해당 없음 (금융투자업자, 순자본비율 체계)'));
  c.appendChild(rawEl('p',null,ncrName()+': '+T('이 화면은 은행 파이프라인 원장(BIS·RWA·ECL·ALM 등)이 필요합니다. 이 기관은 외부 공시로 만든 익스포져 원장으로 순자본비율만 산출합니다.')));
  c.appendChild(el('div','meta','볼 화면'));
  ncrLinks(c,['NCR·건전성','시장','신용','운영','집계 원장','파생상품','검증']);
  root.appendChild(c);
}
/* 화면 라벨 → [NCR 화면 제목, 그리는 함수]. 여기 없는 화면은 '해당 없음'이고,
   NCR_PASS 의 화면(기관 설정·메뉴 구조)은 은행과 같은 함수를 그대로 쓴다. */
const NCR_VIEWS={
  'NCR·건전성':['S · 순자본비율 (익스포져 원장 산출 · 공시 대사)',ncrOverview],
  '종합보고서':['종합보고서 (순자본비율 · 위험액 · 검증 두 층)',ncrSummary],
  '콕핏':['00 순자본비율 콕핏',ncrSummary],
  '감독보고':['R · 순자본비율 서식 대사 (산출 대 공시)',ncrForm],
  '시장':['C · 시장위험액 (주식 · 금리 · 외환 · 집합투자증권등)',ncrMarket],
  '시장 RWA':['C · 시장위험액 (주식 · 금리 · 외환 · 집합투자증권등)',ncrMarket],
  '신용':['B · 신용위험액 (익스포져 × 거래상대방 위험값)',ncrCredit],
  '신용 RWA':['B · 신용위험액 (익스포져 × 거래상대방 위험값)',ncrCredit],
  '운영':['D · 운영위험액 (제3-23조 산식)',ncrOperational],
  '운영 RWA':['D · 운영위험액 (제3-23조 산식)',ncrOperational],
  '집계 원장':['AGG · 익스포져 원장 전량 (재무상태표 대사 · 처리 구분)',ncrLedger],
  '원천·계약':['A · 익스포져 원장 전량 (재무상태표 대사 · 처리 구분)',ncrLedger],
  'DQ·대사':['A · 공시 대사 · 재무상태표 대사 · 역산 등록부',ncrReconcile],
  '파생상품':['DRV · 파생상품 (보유 잔액과 기초자산)',ncrDerivatives],
  '검증':['F · 검증 두 층, 자체검증(2선)과 상시 독립검증(3선)',ncrValidation],
};
const NCR_PASS=new Set(['기관 설정','메뉴 구조']);
function ncrScreen(label,root,h){
  const v=NCR_VIEWS[label];
  if(v){h.textContent=T(v[0]);v[1](root)}
  else ncrNotApplicable(root,label);
}
/* 꼬리말 고지. 은행 실행은 합성 포트폴리오 산출이고 NCR 기관은 외부 공시 원장 산출이다. */
function paintFoot(){const a=$('#foot-syn'),b=$('#foot-ncr');
  if(a)a.hidden=isNcrRun();if(b)b.hidden=!isNcrRun()}

function boot(){
  const nav=$('nav'),main=$('main');
  wireLang();
  wireTheme();
  const byLabel={};TABS.forEach(t=>{byLabel[t[0]]=t});
  let first=null,idx=0;
  let navHidden=new Set(navPrefs().hidden),demoHidden=new Set(navPrefs().demoHidden||[]);
  const leafBtn={};                      /* 라벨 → 버튼. 메뉴를 다시 짤 때 버튼과 화면은 그대로 쓴다 */
  function addLeaf(label,depth,collect,hid){
    const t=byLabel[label];
    if(!t)return;
    const hidden=!!hid||navHidden.has(label);
    let b=leafBtn[label];
    if(b){const on=b.classList.contains('on');b.className='lvl'+depth;
      if(hidden)b.classList.add('uhide');if(on)b.classList.add('on');
      collect.push(b);nav.appendChild(b);return}
    const [,title,fn]=t;
    b=el('button','lvl'+depth,label);leafBtn[label]=b;
    if(hidden)b.classList.add('uhide');
    b.dataset.ko=label;                  /* 언어 전환 때 원문으로 되돌아간다 */
    const s=el('section');s.id='tab'+(idx++);
    b.onclick=()=>{
      [...nav.querySelectorAll('button')].forEach(x=>x.classList.remove('on'));
      [...main.children].forEach(x=>x.classList.remove('on'));
      b.classList.add('on');s.classList.add('on');
      if(!s.dataset.done){const h=el('h2',null,title);s.appendChild(h);
        /* NCR 체계 기관은 NCR 화면 묶음으로 그린다 (은행 원장이 없다) */
        if(!isNcrRun()){fn(s);insertSummary(label,s)}
        else if(NCR_PASS.has(label))fn(s);
        else ncrScreen(label,s,h);
        helpTips(s);
        translateDom(s);
        s.dataset.done='1'}
      window.scrollTo({top:0});
    };
    collect.push(b);nav.appendChild(b);main.appendChild(s);
    if(!first&&!hidden)first=b;
  }
  function addGroup(gname,items,depth,hid){
    const gh=el('div','navgroup'+(depth?' sub lvl'+depth:''),gname);
    const hidden=!!hid||navHidden.has(gname);
    if(hidden)gh.classList.add('uhide');
    gh.dataset.ko=gname;
    const under=[];                      /* 이 그룹 아래 전부 (접기 대상) */
    gh._under=under;                     /* 역할·검색 필터가 그룹 표시를 정할 때 쓴다 */
    gh.onclick=()=>{gh.classList.toggle('closed');
      const closed=gh.classList.contains('closed');
      under.forEach(x=>{x.hidden=closed;
        if(x.classList&&x.classList.contains('navgroup'))
          x.classList.toggle('closed',closed)})};
    nav.appendChild(gh);
    items.forEach(item=>{
      if(typeof item==='string'){addLeaf(item,depth+1,under,hidden)}
      else{const [sub,subItems]=item;
        if(byLabel[sub]){
          /* 리프-부모 (화면을 여는 항목이면서 자식(3레벨)을 거느린다) */
          const subHidden=hidden||(navHidden.has(sub)&&!demoHidden.has(sub));   /* 데모가 감춘 부모는 자식에 번지지 않는다 */
          addLeaf(sub,depth+1,under,hidden);
          subItems.forEach(ch=>addLeaf(ch,depth+2,under,subHidden));
        } else {
          const before=nav.children.length;
          addGroup(sub,subItems,depth+1,hidden);
          for(let k=before;k<nav.children.length;k++)under.push(nav.children[k]);
        }}
    });
  }
  let tools=null;
  /* 메뉴를 (다시) 짠다. 메뉴 구조 설정이 바뀌면 새로고침 없이 이것만 다시 돈다. */
  function buildNav(){
    const np=navPrefs();navHidden=new Set(np.hidden);demoHidden=new Set(np.demoHidden||[]);
    [...nav.children].forEach(x=>{if(x!==tools)x.remove()});
    navTree().forEach(([gname,items])=>addGroup(gname,items,0,false));
  }
  buildNav();
  /* 좁은 화면의 메뉴 토글. 화면을 고르면 접는다. */
  const nb=$('#navbtn');
  if(nb)nb.onclick=()=>document.body.classList.toggle('navopen');
  nav.addEventListener('click',e=>{const b=e.target.closest('button');
    if(b&&nav.contains(b)&&!b.classList.contains('navgroup'))document.body.classList.remove('navopen')});
  /* 메뉴 도구. 검색과 역할 칩은 버튼이 아니다(nav button 은 화면 목록이다). */
  tools=el('div','navtools');
  const q=rawEl('input','navq');q.type='search';q.id='navq';
  const roles=el('div','roles');
  NAV_ROLES.forEach(([key,label])=>{const c=rawEl('span','rchip'+(key===''?' on':''));
    c.dataset.role=key;c.dataset.ko=label;c.tabIndex=0;c.textContent=T(label);
    const pick=()=>{[...roles.children].forEach(x=>x.classList.remove('on'));c.classList.add('on');
      STATE.navRole=key;applyNavFilter()};
    c.onclick=pick;c.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();pick()}};
    roles.appendChild(c)});
  tools.appendChild(q);tools.appendChild(roles);
  nav.insertBefore(tools,nav.firstChild);
  q.oninput=()=>{STATE.navQuery=q.value.trim().toLowerCase();applyNavFilter()};
  function applyNavFilter(){
    const role=NAV_ROLES.find(r=>r[0]===(STATE.navRole||''));
    const allow=role?role[2]():null;
    const allowSet=allow?new Set(allow):null;
    const kw=STATE.navQuery||'';
    [...nav.querySelectorAll('button')].forEach(b=>{
      const ko=b.dataset.ko||'';
      const ok=(!allowSet||allowSet.has(ko))&&
        (!kw||ko.toLowerCase().includes(kw)||T(ko).toLowerCase().includes(kw));
      b.classList.toggle('fhide',!ok)});
    [...nav.querySelectorAll('.navgroup')].forEach(g=>{
      const vis=(g._under||[]).some(x=>x.tagName==='BUTTON'&&!x.classList.contains('fhide'));
      g.classList.toggle('fhide',!vis)});
  }
  rebuildNav=()=>{buildNav();applyNavFilter()};
  paintNavTools=()=>{
    q.placeholder=T('화면 검색');
    [...roles.children].forEach(c=>{c.textContent=T(c.dataset.ko)});
  };
  paintNavTools();
  if(DV_ON){
    new MutationObserver(ms=>ms.forEach(m=>{if(!dvActive())return;
      if(m.type==='attributes'){dvAttrs(m.target);return}
      m.addedNodes.forEach(nd=>{
      if(nd.nodeType===1)translateDom(nd);
      else if(nd.nodeType===3&&HANGUL.test(nd.data)){const t=dvText(nd.data.trim());if(t!==null)nd.data=t}})}))
      .observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:DV_ATTRS});
    translateDom(document.body)}
  if(first)first.onclick();
  /* 사유 입력은 **화면 안**에서 받는다. prompt()는 샌드박스 iframe(임베드·
     아티팩트)에서 차단되어 null을 돌려주고, 그러면 통제가 아무 반응 없이
     죽는다. 통제가 있는 것처럼 보이면서 실제로는 작동하지 않는 상태가 된다. */
  const kb=$('.kill'), bar=$('.killbar'), rin=$('#killreason');
  const ksc=$('#killscope');
  /* 범위 값은 실행 원장의 도메인 코드다. 값은 그대로 두고 표시만 옮긴다.
     값을 옮기면 정지 사유 기록에 화면 언어가 섞여 들어간다. */
  ['전사'].concat([...new Set(Object.values(D.view_meta).map(v=>v.domain))].sort())
    .forEach(d=>{const o=el('option');o.value=d;o.dataset.ko=d;
      o.textContent=T(d);ksc.appendChild(o)});
  const repaint=()=>{
    [...main.children].forEach(x=>{x.dataset.done='';x.innerHTML=''});
    [...nav.querySelectorAll('button')].forEach(b=>{
      if(b.classList.contains('on'))b.onclick()});
  };
  repaintAll=repaint;

  /* 기관 전환. 기준일 선택기 왼쪽에 둔다. 옵션은 기관 원장 순서이고 산출이
     실린 기관만 올린다. 이름은 원장 컬럼이며 화면이 짓지 않는다. */
  const isel=$('#instsel');
  institutionRows().filter(r=>r.loaded).forEach(r=>{
    const o=el('option');o.value=r.institution_code;
    if(r.name_ko!=null)o.dataset.nameKo=r.name_ko;
    if(r.name_en!=null)o.dataset.nameEn=r.name_en;
    o.textContent=r.institution_code;
    isel.appendChild(o)});
  isel.value=D.meta.institution_code;
  isel.onchange=()=>setInst(isel.value);

  /* 기준일 전환. 실은 실행 사이의 전환이다. 옵션은 실행 목록에서 나온다. */
  const asel=$('#asofsel');
  Object.keys(RUNS).sort().forEach(a=>{
    const o=el('option');o.value=a;o.textContent=a;asel.appendChild(o)});
  asel.value=D.meta.asof;
  asel.onchange=()=>setRun(asel.value);

  const engage=()=>{
    const reason=(rin.value||'').trim();
    if(!reason){rin.focus();return;}        /* 사유 없는 정지는 없다 */
    STATE.killed=true;STATE.killReason=reason;
    STATE.killScope=ksc.value||'전사';       /* 범위형 정지 (PLT-016) */
    kb.textContent=T('Kill Switch 해제')+(eqv(STATE.killScope,'전사')?''
      :' · '+T(STATE.killScope));
    kb.classList.add('on');
    bar.hidden=true;repaint();
  };
  kb.onclick=()=>{
    if(STATE.killed){
      STATE.killed=false;kb.textContent='Kill Switch';
      kb.classList.remove('on');
      bar.hidden=true;repaint();return;
    }
    bar.hidden=!bar.hidden;
    if(!bar.hidden){rin.focus();rin.select();}
  };
  $('.killgo').onclick=engage;
  $('.killno').onclick=()=>{bar.hidden=true;kb.focus();};
  rin.onkeydown=e=>{
    if(e.key==='Enter')engage();
    if(e.key==='Escape'){bar.hidden=true;kb.focus();}
  };
  /* 사용자가 사유를 직접 적었으면 언어를 바꿔도 그 문장을 덮지 않는다.
     사람이 쓴 정지 사유를 화면이 갈아 치우면 기록이 사라진다. */
  rin.oninput=()=>{rin.dataset.touched='1'};
  paintStatic();
  paintFoot();
}
boot();
"""


_BLOB_MIN = 240          # 이보다 짧은 값은 풀에 넣지 않는다 (참조 표기가 더 길다)

# base85. base64 보다 6% 작다 (4바이트 → 5글자). 알파벳에서 < > & " ' / \\ 을 뺐으므로
# script 원문 안에 그대로 두어도 HTML 이 끊기거나 이스케이프되지 않는다.
_B85 = ("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
        "!#$%()*+,-.:;=?@[]^_{|}")
assert len(_B85) == 85 and not set(_B85) & set("<>&\"'/\\")


def _b85_encode(data: bytes) -> str:
    import numpy as np
    n = len(data)
    pad = (-n) % 4
    a = np.frombuffer(data + b"\0" * pad, dtype=">u4").astype(np.uint64)
    digits = np.empty((a.size, 5), dtype=np.uint8)
    for i in range(4, -1, -1):
        digits[:, i] = a % 85
        a //= 85
    tbl = np.frombuffer(_B85.encode("ascii"), dtype=np.uint8)
    s = tbl[digits.ravel()].tobytes().decode("ascii")
    return s[: len(s) - pad]


def _b85_decode(text: str) -> bytes:
    import numpy as np
    pad = (-len(text)) % 5
    text = text + _B85[-1] * pad
    lut = np.full(128, -1, dtype=np.int64)
    lut[np.frombuffer(_B85.encode("ascii"), dtype=np.uint8)] = np.arange(85)
    d = lut[np.frombuffer(text.encode("ascii"), dtype=np.uint8)].reshape(-1, 5)
    if (d < 0).any():
        raise ValueError("base85 밖의 글자가 있다")
    v = ((((d[:, 0] * 85 + d[:, 1]) * 85 + d[:, 2]) * 85 + d[:, 3]) * 85 + d[:, 4])
    raw = v.astype(">u4").tobytes()
    return raw[: len(raw) - pad]


def _ser(v) -> str:
    return json.dumps(v, ensure_ascii=False, default=str, separators=(",", ":"))


def _pack_blob(insts: dict[str, dict[str, dict]], primary_inst: str,
               primary: str, values: dict[str, str] | None = None,
               families: dict[str, str] | None = None,
               ui_keys: list[str] | None = None,
               demo: list[str] | None = None) -> str:
    """실행 payload 들을 한 덩어리로 묶어 gzip 하고 base64 로 돌려준다.

    한 파일에 기관 아홉 곳을 실으려면 실행마다 10 MB 가 넘는 JSON 을 그대로
    박을 수 없다. 두 단계로 줄인다.

    1. 중복 제거. 기관이 달라도 같은 값(코드 마스터·요건 등록부·서식 정의·
       화면 메타)은 한 번만 싣고 `{"$ref": 해시}` 로 가리킨다. 원장 미리보기가
       전량 원장의 앞머리와 같으면 `{"$head": 원장명, "shown": n}` 으로 적고,
       업무보고서 서식은 라인 정의(`$form`)와 값(`v`)을 가른다.
    2. gzip (mtime 0, 결정론) + base64. 브라우저는 내장 DecompressionStream
       으로 푼다. 외부 라이브러리가 없어 폐쇄망과 아티팩트 CSP 에 맞는다.

    복원은 부트스트랩(`_BOOT_JS`)과 `decode_payload` 가 같은 규칙으로 한다.
    """
    counts: dict[str, int] = {}
    store: dict[str, object] = {}

    def hid(v) -> str | None:
        t = _ser(v)
        if len(t) < _BLOB_MIN:
            return None
        return hashlib.sha1(t.encode("utf-8")).hexdigest()[:16]

    def key(v) -> str | None:
        h = hid(v)
        if h is not None:
            store.setdefault(h, v)
            counts[h] = counts.get(h, 0) + 1
        return h

    def form_parts(f: dict) -> tuple[dict, dict, list]:
        lines = f.get("lines") or []
        static = {"lines": [{k: v for k, v in ln.items() if k != "value"}
                            for ln in lines]}
        meta = {k: v for k, v in f.items() if k != "lines"}
        return static, meta, [ln.get("value") for ln in lines]

    def head_of(pv: dict, d: dict | None) -> bool:
        return (isinstance(d, dict) and pv.get("table") == d.get("table")
                and pv.get("columns") == d.get("columns")
                and pv.get("labels") == d.get("labels")
                and pv.get("total") == d.get("total")
                and pv.get("rows") == (d.get("rows") or [])[:pv.get("shown", 0)])

    SKIP = {"meta", "data", "previews", "forms", "institution"}
    runs = [r for rr in insts.values() for r in rr.values()]
    # 1차: 후보마다 몇 번 나오는지 센다
    for r in runs:
        for k, v in r.items():
            if k not in SKIP:
                key(v)
        for fr in (r.get("data") or {}).values():
            key(fr)
        for name, pv in (r.get("previews") or {}).items():
            if not head_of(pv, (r.get("data") or {}).get(name)):
                key(pv)
        for fr in ((r.get("institution") or {}).get("tables") or {}).values():
            key(fr)
        for f in r.get("forms") or []:
            key(form_parts(f)[0])

    def ref(v):
        h = hid(v)
        if h is not None and counts.get(h, 0) >= 2:
            return {"$ref": h}
        return v

    # 2차: 두 번 이상 나온 값만 풀로 보내고 나머지는 그대로 둔다
    packed: dict[str, dict[str, dict]] = {}
    used: set[str] = set()

    def ref2(v):
        out = ref(v)
        if isinstance(out, dict) and "$ref" in out:
            used.add(out["$ref"])
        return out

    for code, rr in insts.items():
        packed[code] = {}
        for asof, r in rr.items():
            q: dict = {}
            for k, v in r.items():
                if k in SKIP:
                    q[k] = v
                else:
                    q[k] = ref2(v)
            data = r.get("data") or {}
            q["data"] = {n: ref2(fr) for n, fr in data.items()}
            q["previews"] = {
                n: ({"$head": n, "shown": pv.get("shown", 0)}
                    if head_of(pv, data.get(n)) else ref2(pv))
                for n, pv in (r.get("previews") or {}).items()}
            inst = dict(r.get("institution") or {})
            if inst.get("tables"):
                inst["tables"] = {n: ref2(fr) for n, fr in inst["tables"].items()}
            q["institution"] = inst
            q["forms"] = []
            for f in r.get("forms") or []:
                static, meta, vals = form_parts(f)
                q["forms"].append({"$form": ref2(static), "m": meta, "v": vals})
            packed[code][asof] = q
    pool = {h: store[h] for h in sorted(used)}
    blob = {"v": 1, "primary": primary, "primary_inst": primary_inst,
            "values": values or {},
            "families": families or {},
            "ui_keys": ui_keys or [],
            "demo": list(demo) if demo else None,
            "pool": pool, "insts": packed, "i18n": _i18n.payload()}
    raw = _ser(blob).encode("utf-8")
    return _b85_encode(gzip.compress(raw, compresslevel=9, mtime=0))


def _hydrate(blob: dict) -> dict:
    """`_pack_blob` 의 역. 부트스트랩 JS 와 같은 규칙으로 실행 payload 를 되살린다."""
    pool = blob.get("pool") or {}

    def R(v):
        if isinstance(v, dict) and "$ref" in v:
            return pool[v["$ref"]]
        return v

    insts: dict[str, dict[str, dict]] = {}
    for code, rr in blob["insts"].items():
        insts[code] = {}
        for asof, q in rr.items():
            r = {k: R(v) for k, v in q.items()}
            r["data"] = {n: R(fr) for n, fr in (q.get("data") or {}).items()}
            pv_out = {}
            for n, pv in (q.get("previews") or {}).items():
                pv = R(pv)
                if isinstance(pv, dict) and "$head" in pv:
                    d = r["data"][pv["$head"]]
                    pv = {"table": d["table"], "columns": d["columns"],
                          "labels": d["labels"], "rows": d["rows"][:pv["shown"]],
                          "total": d["total"], "shown": pv["shown"]}
                pv_out[n] = pv
            r["previews"] = pv_out
            inst = dict(q.get("institution") or {})
            if inst.get("tables"):
                inst["tables"] = {n: R(fr) for n, fr in inst["tables"].items()}
            r["institution"] = inst
            forms = []
            for f in q.get("forms") or []:
                if isinstance(f, dict) and "$form" in f:
                    st = R(f["$form"])
                    o = dict(f["m"])
                    o["lines"] = [dict(ln, value=f["v"][i])
                                  for i, ln in enumerate(st["lines"])]
                    forms.append(o)
                else:
                    forms.append(f)
            r["forms"] = forms
            insts[code][asof] = r
    runs = insts[blob["primary_inst"]]
    return {"insts": insts, "runs": runs, "primary": blob["primary"],
            "primary_inst": blob["primary_inst"], "i18n": blob.get("i18n")}


# 알파벳에 따옴표가 없으므로 JS 문자열 리터럴로 싣는다. 한 줄짜리 거대 문자열은
# 아티팩트 배포기가 다른 종류의 페이지(검토 페이지의 데이터 블록)로 오인해 거부하므로
# 1,000자 조각의 배열로 적고 부트스트랩이 이어 붙인다. 조각 길이는 배포기 검사에서
# 실측한 값이다 (64 KB 조각은 거부, 1,000자·250자 조각은 통과).
_BLOB_PIECE = 1000
_BLOB_RE = re.compile(r"window\.__RYNTA_BLOB__=\[\n((?:'[^']*',?\n?)+)\]\.join\(''\);")


def _blob_literal(text: str) -> str:
    pieces = [text[i:i + _BLOB_PIECE] for i in range(0, len(text), _BLOB_PIECE)] or [""]
    return "window.__RYNTA_BLOB__=[\n'" + "',\n'".join(pieces) + "'].join('');"


def _blob_text(page: str) -> str:
    """렌더된 HTML 에서 base85 본문을 꺼낸다 (조각을 이어 붙인 것)."""
    m = _BLOB_RE.search(page)
    if not m:
        raise ValueError("압축 payload(__RYNTA_BLOB__)를 찾지 못했다")
    return "".join(re.findall(r"'([^']*)'", m.group(1)))


def decode_payload(page: str) -> dict:
    """렌더된 HTML 에서 실행 payload 를 꺼낸다 (검사·도구용).

    돌려주는 것: ``insts`` (기관 → 기준일 → payload), ``runs`` (기본 기관의
    기준일 축), ``primary`` (기본 기준일), ``primary_inst``, ``i18n``.
    브라우저가 부트스트랩에서 만드는 ``window.__RYNTA_INSTS__`` 등과 같다.
    """
    raw = gzip.decompress(_b85_decode(_blob_text(page)))
    return _hydrate(json.loads(raw.decode("utf-8")))


_BOOT_JS = r"""/* 압축 payload 복원. base85 → gzip → JSON, 그다음 풀 참조를 되살린다.
   화면 JS 는 이 약속(__RYNTA_READY__)이 끝난 뒤에 돈다. 외부 요청은 없다. */
window.__RYNTA_READY__=(async function(){
  var A='0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz!#$%()*+,-.:;=?@[]^_{|}';
  var L=new Int16Array(128);for(var i=0;i<128;i++)L[i]=-1;for(i=0;i<85;i++)L[A.charCodeAt(i)]=i;
  var s=window.__RYNTA_BLOB__,pad=(5-s.length%5)%5;
  try{delete window.__RYNTA_BLOB__}catch(e){}
  if(pad)s+=A[84].repeat(pad);
  var u8=new Uint8Array(s.length/5*4);
  for(i=0;i<s.length;i+=5){
    var v=0;for(var j=0;j<5;j++)v=v*85+L[s.charCodeAt(i+j)];
    var o=i/5*4;u8[o]=Math.floor(v/16777216)%256;u8[o+1]=Math.floor(v/65536)%256;
    u8[o+2]=Math.floor(v/256)%256;u8[o+3]=v%256}
  u8=u8.subarray(0,u8.length-pad);
  if(typeof DecompressionStream!=='function'){
    var m=document.querySelector('main');
    if(m)m.textContent='이 브라우저는 압축 해제(DecompressionStream)를 지원하지 않는다. 최신 Chrome·Edge·Firefox·Safari 로 연다.';
    throw new Error('DecompressionStream unavailable')}
  var txt=await new Response(new Blob([u8]).stream().pipeThrough(new DecompressionStream('gzip'))).text();
  var P=JSON.parse(txt),pool=P.pool||{};
  var R=function(x){return (x&&typeof x==='object'&&'$ref' in x)?pool[x.$ref]:x};
  for(var code in P.insts){for(var asof in P.insts[code]){
    var run=P.insts[code][asof],k;
    for(k in run)run[k]=R(run[k]);
    var data=run.data||{};for(k in data)data[k]=R(data[k]);
    if(run.institution&&run.institution.tables){var tb=run.institution.tables;for(k in tb)tb[k]=R(tb[k])}
    var pv=run.previews||{};
    for(k in pv){var p=R(pv[k]);
      if(p&&typeof p==='object'&&'$head' in p){var d=data[p.$head];
        p={table:d.table,columns:d.columns,labels:d.labels,rows:d.rows.slice(0,p.shown),total:d.total,shown:p.shown}}
      pv[k]=p}
    run.forms=(run.forms||[]).map(function(f){
      if(!(f&&typeof f==='object'&&'$form' in f))return f;
      var st=R(f.$form),o=Object.assign({},f.m);
      o.lines=st.lines.map(function(ln,i){return Object.assign({},ln,{value:f.v[i]})});
      return o});
  }}
  window.__RYNTA_INSTS__=P.insts;
  window.__DV__=P.values||{};
  window.__DVF__=P.families||{};
  window.__DVU__=P.ui_keys||[];
  window.__DEMO__=P.demo||null;
  window.__RYNTA_RUNS__=P.insts[P.primary_inst];
  window.__RYNTA__=window.__RYNTA_RUNS__[P.primary];
  window.__RYNTA_I18N__=P.i18n;
})();
"""


# 데모 빌드가 메뉴에 남기는 주요 화면. 그룹마다 대표 화면 한둘씩이다. 나머지 화면은 만들어지되
# 메뉴에서 감춰지고, 화면 안 링크(종합보고서의 참조 링크 등)로는 열린다.
DEMO_SCREENS = [
    "종합보고서", "감독보고",
    "콕핏", "시뮬레이션", "한도관리",
    "정형 조회",
    "모형 인벤토리",
    "DQ·대사",
    "신용 RWA", "ECL", "시장 RWA",
    "금리리스크", "유동성리스크", "시나리오 설정", "역스트레스",
    "기후 개요", "기후 자본 경로",
    "AI 관제 데스크", "AI 리스크 개요", "에이전트",
    "요건 추적", "실행·감사추적",
    "데이터모델",
]


def render(studios: Studio | list[Studio], *, lang: str | None = None,
           primary_inst: str | None = None, public: bool = False,
           demo: list[str] | None = None, ncr_cases=()) -> str:
    """한 개 이상의 실행 스냅샷을 한 화면으로 그린다.

    lang="en" 이면 공개 배포용 영문 빌드다 (export_en): 국내(KR_*) 기관의 원장 값은
    한국어 그대로 싣고, 그 밖의 기관은 영어로 옮겨 싣는다. 화면 언어 전환은 그대로 둔다.
    primary_inst 는 첫 화면의 기관, public 은 SHA-256 지문 제거다.

    기준일 전환은 **미리 산출해 실은 실행 사이의 전환**이다. 화면은 계산기가
    아니므로 새 기준일을 즉석에서 만들 수 없다. 만들 수 있는 것처럼 보이면
    검증 안 된 수치가 화면에 생긴다. 실행마다 자기 run_id·지문·검증 상태를
    갖고, 전환하면 그 실행의 것으로 전부 바뀐다.

    기관 전환도 같은 성질이다. 실행을 (기관, 기준일)로 갈라 싣고 화면은 그
    사이를 오간다. 기관의 순서는 기관 원장 순서이며 기본 화면은 첫 기관의
    마지막 기준일이다.

    ncr_cases 는 외부공시 익스포져 원장으로 산출한 금융투자업자 사례
    (`ncr_exposure.case_runs()`)다. 은행 실행 뒤에 같은 선택기로 싣고, 기관 원장
    표에는 그 원장 머리에서 만든 행을 덧붙인다 (은행 파이프라인 원장은 그대로다).
    """
    ss = [studios] if isinstance(studios, Studio) else list(studios)
    _order = {c: i for i, c in enumerate(_intl.institution_codes())}
    ss = sorted(ss, key=lambda x: (_order.get(x.institution_code, len(_order)),
                                   x.asof))
    ncr_cases = list(ncr_cases or ())
    master = None
    if ncr_cases:
        base = next((s.inst_tables.get(_intl.INST_MASTER_INTL.name) for s in ss
                     if isinstance((s.inst_tables or {}).get(_intl.INST_MASTER_INTL.name),
                                   pd.DataFrame)), None)
        if base is None:
            base = _intl.build_inst_master_intl()
        master = _frame(pd.concat([base, ncr_master_frame(ncr_cases)], ignore_index=True),
                        200, table=_intl.INST_MASTER_INTL.name)
    insts: dict[str, dict[str, dict]] = {}
    tr = None
    if lang == "en":
        from risk_lib.ui_studio import export_en as _ex
        tr = _ex.Translator()
    for s in ss:
        pl = _payload(s)
        if master is not None:
            pl["institution"]["tables"][_intl.INST_MASTER_INTL.name] = master
        if public:
            pl = _ex_scrub(pl)
        if tr is not None and not s.institution_code.startswith("KR"):
            pl = tr.walk(pl)
        insts.setdefault(s.institution_code, {})[s.asof] = pl
    for c in ncr_cases:
        led = c.run.ledger
        pl = _payload_ncr(c, master)
        if public:
            pl = _ex_scrub(pl)
        if tr is not None and not led["institution_code"].startswith("KR"):
            pl = tr.walk(pl)
        insts.setdefault(led["institution_code"], {})[led["asof"]] = pl
    if primary_inst is None:
        primary_inst = ss[0].institution_code    # 원장 순서의 첫 기관이 기본 화면
    if primary_inst not in insts:
        raise ValueError(f"기본 기관 {primary_inst} 의 실행이 없다: {sorted(insts)}")
    runs = insts[primary_inst]
    primary = sorted(runs)[-1]               # 최신 기준일이 기본 화면
    m = runs[primary]["meta"]
    # 기본 기관의 실행은 두 번 싣지 않는다. 같은 payload 를 복제하면 파일이
    # 그만큼 커지고, 두 벌 중 한쪽만 고쳐질 여지가 생긴다.
    b64 = _blob_literal(_pack_blob(insts, primary_inst, primary,
                                   values=tr.m if tr is not None else None,
                                   families=tr.fam if tr is not None else None,
                                   ui_keys=_ex.ui_keys(_JS) if tr is not None else None,
                                   demo=demo))
    title = "RYNTA Agentic UI Studio" if lang == "en" else "RYNTA 에이전틱 UI 스튜디오"
    if demo:
        missing = [x for x in demo if f"'{x}'" not in _JS]
        if missing:
            raise ValueError(f"데모 화면 목록에 없는 화면: {missing}")
        title += " (Demo)" if lang == "en" else " (데모)"
    lang_btn = '<button class="theme" id="langbtn" type="button">English</button>'
    digest_chip = ("" if public else
                   f'<span class="hchip" id="chip-digest">지문 {html.escape(m["digest"][:12])}</span>')
    return f"""<!doctype html>
<html lang="{_i18n.DEFAULT_LANG}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · {html.escape(primary)}</title>
<style>{_CSS}</style></head><body>
<script>/* 저장된 선택을 그리기 전에 적용한다. 뒤에서 적용하면 첫 페인트가
  시스템 설정으로 나갔다가 바뀌어 화면이 한 번 번쩍인다. 외부 리소스를 부르지
  않고 인라인으로만 둔다(폐쇄망·아티팩트 CSP). */
(function(){{try{{var t=localStorage.getItem('rynta-theme');
if(t==='light'||t==='dark')document.documentElement.setAttribute('data-theme',t);
}}catch(e){{}}}})();</script>
<div class="topbar">
<header>
  <button class="theme navbtn" id="navbtn" type="button" data-i18n>메뉴</button>
  <div class="brand">RYNTA <span>·</span> <b data-i18n>에이전틱 UI 스튜디오</b></div>
  <label class="hchip" for="instsel"><span data-i18n>기관</span>
    <select id="instsel" class="sel instsel"></select></label>
  <label class="hchip" for="asofsel"><span data-i18n>기준일</span>
    <select id="asofsel" class="sel asofsel"></select></label>
  <span class="gate" id="gate-2"></span>
  <span class="gate" id="gate-3"></span>
  <span class="gate" id="gate-ok"></span>
  {lang_btn}
  <button class="theme" id="themebtn" type="button" aria-pressed="false"
          title="밝은 화면과 어두운 화면을 전환한다">화면 밝기</button>
  <button class="kill" data-i18n>Kill Switch</button>
</header>
<div class="killbar" hidden>
  <label for="killscope" data-i18n>범위</label>
  <select id="killscope" class="sel"></select>
  <label for="killreason" data-i18n>비상정지 사유 (필수)</label>
  <input id="killreason" type="text"
         value="시장데이터 지연 확인 중 신규 재계산 보류">
  <button class="killgo" data-i18n>정지</button>
  <button class="killno" data-i18n>취소</button>
  <span class="killnote" data-i18n>중요 범위는 운영에서 독립된 2차 확인이 추가로 필요하다.</span>
</div>
</div>
<div class="layout">
<nav aria-label="메뉴"></nav>
<main></main>
</div>
<footer>
  <div class="footchips">
    <span class="hchip" id="chip-run">{html.escape(m['run_id'])}</span>
    {digest_chip}
    <span class="hchip" id="chip-seed">시드 {m['seed']}</span>
    <span class="hchip" id="chip-rows">테이블 {m['n_tables']}장 · {m['n_rows']:,}행</span>
    <span class="hchip">Read-only · PII Mask</span>
  </div>
  <span data-i18n>엔진 산출은 결정론적이며, 에이전트는 제안만 하고 승인은 사람이 한다.</span>
  <span id="foot-syn"><span data-i18n>화면의 모든 값은 합성 포트폴리오에서</span> <code>run_pipeline(seed=<span
  id="foot-seed">{m['seed']}</span>,
  asof='<span id="foot-asof">{html.escape(primary)}</span>')</code><span
  data-i18n>로 산출한 것이며 실제 기관 수치가 아니다.</span></span>
  <span id="foot-ncr" hidden data-i18n>이 기관의 값은 외부 공시(업무보고서·검토보고서)로 만든 익스포져 원장에서 산출했으며, 공시와의 차이와 원인은 NCR·건전성 화면의 대사 표에 있다.</span>
  <span data-i18n>에이전트는 신용등급·여신승인, PD·LGD·EAD 등 핵심 위험파라미터, ECL·충당금, RWA·BIS 비율, 감독제출·공시, 경영조치를 자동확정하지 않는다.</span>
  <br><span data-i18n>약어</span>: <span data-i18n>RDM(리스크데이터관리) · RWA(위험가중자산) · ECL(기대신용손실) · ALM(자산부채관리) · IRRBB(은행계정 금리리스크) · LCR(유동성커버리지비율) · NSFR(순안정자금조달비율) · IPV(독립가격검증) · SICR(신용위험 유의적 증가) · DQ(데이터품질) · AST(구문트리) · PSMOR(운영리스크 건전관리 원칙).</span>
</footer>
<script>{b64}</script>
<script>{_BOOT_JS}</script>
<script>{_ENGINE_JS}</script>
<script>window.__RYNTA_READY__.then(function(){{
{_JS}
}});</script>
</body></html>"""


def _ex_scrub(pl: dict) -> dict:
    from risk_lib.ui_studio import export_en as _ex
    return _ex.scrub_hashes(pl)


def write_app(s: Studio | list[Studio], path: str | Path, **opts) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(render(s, **opts), encoding="utf-8")
    n = p.stat().st_size
    if n > DEPLOY_SIZE_LIMIT:
        # 자르지 않는다. 화면이 조용히 줄어들면 "전량"이라 적힌 표가 실제로는
        # 일부만 실은 상태가 되고, 그 사실이 화면 어디에도 남지 않는다.
        # 배포가 안 되는 것은 눈에 띄지만 조용히 잘린 원장은 눈에 띄지 않는다.
        n_runs = 1 if isinstance(s, Studio) else len(list(s))
        warnings.warn(
            f"UI 스튜디오 HTML 이 {n/1024/1024:.1f}MB 로 배포 상한 "
            f"{DEPLOY_SIZE_LIMIT/1024/1024:.0f}MB 를 넘었다. 실은 실행 "
            f"{n_runs}건. 싣는 실행 수를 줄이거나 행 예산"
            f"(INTERACTIVE_ROWS·INTERACTIVE_ROWS_DEMO)을 낮춰야 하며, "
            f"어느 쪽을 줄일지는 사람이 정한다.",
            stacklevel=2)
    return p
