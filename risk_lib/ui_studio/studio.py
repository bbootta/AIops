"""에이전틱 UI 스튜디오 — 전 모듈 통제 상태를 하나의 실행 스냅샷으로.

`build_studio(result, portfolio)`가 정규 테이블 71장 · 업무보고서 14서식 ·
UIX 통제 원장을 모두 채우고, 그 위에서 실제로 실행된 조회계획과 레이아웃
제안을 만든다. `app.render(studio)`가 그 스냅샷을 자체 완결 HTML로 그린다.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import pandas as pd

from risk_lib import institutions as _inst
from risk_lib.datamodel.materialize import materialize_all
from risk_lib.datamodel.materialize_detail import materialize_detail
from risk_lib.regulatory.forms import build_forms, form_frames, submission_digest
from risk_lib.ui_studio import governance as gov
from risk_lib.ui_studio import layout as lay
from risk_lib.ui_studio.nl_query import QueryPlan, compile_query, execute

# 기관코드의 출처 표기. 실행이 자기 기관을 말했는지, 말하지 않아 기본 기관으로
# 채웠는지를 가른다.
INSTITUTION_FROM_RUN = "실행 지정"
INSTITUTION_FROM_DEFAULT = "미지정 · 기본 기관 대체"

# 데모 조회 — 실제 데이터에 대해 **실행되는** 문장이다. 화면에만 있는 예시가
# 아니라 결과 행 수가 실제 산출에서 나온다.
DEMO_QUERIES: tuple[tuple[str, str, str], ...] = (
    ("V_RDM_ASSET_QUALITY",
     "연체일수 30 이상 그리고 잔액 100억 이상",
     "자산건전성 예외 조회"),
    ("V_RWA_SA_BUCKET",
     "위험가중치 1.0 이상 그리고 EAD 1000억 이상",
     "표준방법 고위험가중 구간 조회"),
    ("V_ECL_RESULT",
     "Stage 2 그리고 커버리지 0.05 초과",
     "SICR 전이 후 커버리지 점검"),
    ("V_MKT_IPV",
     "미해소 일수 5 이상",
     "IPV 미해소 예외 조회"),
    ("V_CRM_EWS_SIGNAL",
     "신호 강도 0.8 이상",
     "조기경보 상위 신호 조회"),
    # 미승인 필드를 짚는 문장 — 차단이 실제로 걸리는지 화면에서 보여준다.
    ("V_RDM_EXPOSURE",
     "차주 식별자 OBL_CORP_00001 그리고 EAD 100억 이상",
     "차주 단위 직접 조회 (차단 예상)"),
)

DEMO_PROMPTS: tuple[tuple[str, str], ...] = (
    ("V_RWA_SA_BUCKET",
     "자산군별 위험가중자산 기여도를 막대차트로 보여주고 아래에 "
     "EAD·위험가중치·소요자기자본 검토 표를 배치해줘. 상위 10건."),
    ("V_ALM_LCR_ITEM",
     "항목별 가중 후 금액을 표로 보여주고 적용률 추이를 함께 배치해줘."),
    # 마스킹 필드를 열로 요구하는 프롬프트 — 집계 최소단위 위반으로 거부된다.
    ("V_CRM_EWS_SIGNAL",
     "차주 식별자와 신호 강도를 행 단위 표로 보여줘."),
)


@dataclass
class Studio:
    asof: str
    run_id: str
    digest: str
    tables: dict[str, pd.DataFrame]
    built_forms: list = field(default_factory=list)
    plans: list[QueryPlan] = field(default_factory=list)
    plan_results: dict[str, pd.DataFrame] = field(default_factory=dict)
    proposals: list[lay.LayoutProposal] = field(default_factory=list)
    result: object = None
    iv_request: object = None      # 독립검증 요청 (3선 위임)
    iv_gate: object = None         # 게이트 상태 — 결재 가능 여부
    # 이 스냅샷이 어느 기관의 산출인가. 화면의 기관 선택기는 이 값으로
    # 실행을 가른다. 산출에 쓰이는 값이 아니라 실행의 소속 표시다.
    institution_code: str = _inst.PRIMARY_INSTITUTION
    # 그 기관코드를 어디서 얻었는가. 실행이 말했으면 '실행 지정' 이고, 말하지
    # 않아 기본 기관으로 채웠으면 '미지정 · 기본 기관 대체' 다. 둘을 구분하지
    # 않으면 실행이 한 적 없는 귀속이 화면 칩·payload·master_row 에 그대로
    # 적힌다. 값이 아니라 값의 출처를 적는 칸이다.
    institution_source: str = INSTITUTION_FROM_RUN
    # 기관 축 원장. `tables` 에 넣지 않는 이유는 이것이 이 실행의 산출물이
    # 아니기 때문이다. 전 기관을 담은 축 마스터를 실행 원장에 섞으면 기관
    # 귀속·DQ·마감 판정이 이 원장까지 세게 되고, 실제로 기관코드 도장을
    # 찍는 검사가 전 기관이 든 프로파일 원장에서 걸렸다.
    inst_tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    # 실행 시드. 페이로드 meta 가 result 없이도 적을 수 있게 따로 든다.
    seed: int = 42
    # 화면 부문 JSON (app.SECTION_KEYS). 메모리 조립에서는 None 이고 페이로드
    # 조립 때 result 에서 계산한다. DB 에서 되읽은 스튜디오는 result 가 없으므로
    # 적재 시점에 계산해 둔 것을 여기 싣고, 페이로드는 그것을 그대로 쓴다.
    sections: dict | None = None

    def view_fields(self, view_id: str) -> pd.DataFrame:
        p = self.tables["ui_field_policy"]
        return p[p["view_id"] == view_id]

    def view_row(self, view_id: str) -> pd.Series | None:
        v = self.tables["ui_view"]
        hit = v[v["view_id"] == view_id]
        return hit.iloc[0] if len(hit) else None


def resolve_institution(meta) -> tuple[str, str]:
    """실행의 기관코드와 그 코드의 출처.

    실행이 기관을 말하지 않으면 기본 기관으로 채우되 조용히 채우지 않는다.
    조용히 채우면 화면 칩·payload 의 institution.code·master_row 가 전부 국내
    표본이라고 적히는데, 그 귀속은 실행이 말한 적이 없는 것이다. 대체했다는
    사실은 경고와 `Studio.institution_source` 두 곳에 남는다.
    """
    from risk_lib import data_gen_intl as _intl
    declared = (meta or {}).get("institution_code")
    if not declared:
        warnings.warn(
            "실행이 기관코드를 말하지 않아 기본 기관 "
            f"{_intl.BASE_INSTITUTION} 으로 라벨한다. 이 스냅샷의 기관 귀속은 "
            "실행이 아니라 이 대체값에서 왔다 "
            "(run_pipeline(institution_code=...) 로 지정한다)",
            stacklevel=3)
        return _intl.BASE_INSTITUTION, INSTITUTION_FROM_DEFAULT
    return str(declared), INSTITUTION_FROM_RUN


def run_identifier(asof: str, institution_code: str) -> str:
    """실행 식별자. 기준일과 기관을 함께 담는다.

    기준일만으로는 같은 날의 두 기관이 같은 run_id 를 갖고, 결재·감사체인·마감
    판정처럼 기관코드 컬럼이 없는 실행 통제 원장이 어느 기관 것인지 말할 수
    없게 된다. `gov_unified_run` 은 run_id 단독 기본키라 두 기관을 같은
    기준일로 조립하면 행이 겹친다.

    시드는 담지 않는다. 담으면 실행 식별자를 바꿀 때마다 산출 수치가 따라
    움직여 기존 (asof, seed) 재현이 끊긴다. 조립부에서 부르지 않고 이 자리에
    둔 것은, 두 기관의 식별자가 갈린다는 사실을 실행 없이 확인하기 위해서다.
    """
    return f"RUN-{asof.replace('-', '')}-{institution_code}"


def build_studio(result, portfolio, *, institution: str = "(기관명)") -> Studio:
    asof = result.meta.get("asof", "1970-01-01")
    inst_code, inst_source = resolve_institution(result.meta)
    run_id = run_identifier(asof, inst_code)

    from risk_lib.datamodel.code_master import build_code_master
    from risk_lib.datamodel.decompose import dq_result_frame, validate_all
    tables = materialize_all(result, portfolio)
    # 코드 마스터 — 정렬·표시의 정본. 카탈로그 스펙에서 생성한다.
    tables["rdm_code_master"] = build_code_master()
    tables.update(materialize_detail(result, portfolio, tables))
    # 외부 데이터(국경·CO2·에너지·합성 기후장)는 RDM 인터페이스를 거친다. 계약·
    # 스냅샷 행을 덧붙이므로 detail(원천 계약 생성) 뒤여야 한다.
    from risk_lib import climate_geo as _geo
    tables.update(_geo.materialize_external(asof, tables))
    # 계정·상품 코드 스코프 — 반드시 detail **이후**다. LCR 적용률·거래
    # 건수를 산출 원장에서 실측 조인하는데, 그 원장들(alm_lcr_item·mkt_trade)
    # 이 detail 단계에서 생긴다. 앞에 두면 조인이 조용히 NaN이 된다 —
    # 실제로 그랬고 엔진-일치 검사가 잡았다.
    from risk_lib.datamodel import code_scope as _cs
    tables["rdm_account_master"] = _cs.account_master()
    tables["rdm_product_master"] = _cs.product_master()
    tables["crm_code_scope"] = _cs.credit_scope(tables)
    tables["mkt_code_scope"] = _cs.market_scope(tables)
    tables["alm_code_scope"] = _cs.alm_scope(tables)
    tables["opr_code_scope"] = _cs.op_scope(tables)
    # 선행 원장 — 집합투자증권(CRE60)·파생(CRE52)·유동화(CRE40~45).
    # 신용 익스포저 한 줄로 뭉뚱그리면 LTA/MBA·SA-CCR·SEC 계층을 산출할 수
    # 없다. 각 프레임워크의 입력이 원장 수준에서 다르기 때문이다.
    from risk_lib.datamodel.derivatives import build_derivatives
    _seed = int(result.meta.get("seed", 42))
    # 집합투자증권·유동화는 **파이프라인이 이미 세운 원장**을 그대로 받는다.
    # 이 원장의 RWA 가 자본비율 분모에 들어가 있으므로, 화면이 같은 인자로
    # 다시 만들면 두 번째 실행이 되고, 분모와 화면이 각각 다른 산출을 설명할
    # 여지가 생긴다. 같은 값이 나올 것이라는 기대는 통제가 아니다.
    _structured = getattr(result, "structured", None)
    if _structured is None:                       # 구형 result 로 부를 때만
        from risk_lib.datamodel.funds import build_funds
        from risk_lib.datamodel.securitisation import build_securitisation
        tables.update(build_funds(asof=asof, seed=_seed))
        tables.update(build_securitisation(asof=asof, seed=_seed))
    else:
        tables.update(_structured.tables)
    tables.update(build_derivatives(asof=asof, seed=_seed))

    # 도메인별 집계 원장 — 반드시 선행 원장·detail 이후다(mkt_trade·
    # opr_loss_event·st_capital_path 를 읽는다).
    from risk_lib.datamodel.exposure_agg import build_exposure_aggregates
    tables.update(build_exposure_aggregates(tables, asof=asof))

    # DQ 결과는 분해 단계의 산물이다 — 없으면 "그때는 통과했다"를 증명 못 한다.
    # 수행한 점검을 같이 받아 통과 이력까지 남긴다. 위반만 적으면 깨끗한
    # 실행에서 이 원장이 비고, 마감 절차가 그것을 '점검 미수행'으로 읽는다.
    _dq_checks: list[tuple[str, str, str]] = []
    tables["rdm_dq_result"] = dq_result_frame(
        validate_all(tables, record=_dq_checks), asof=asof,
        checks=_dq_checks)

    # ---- 업무보고서 (PRD-REG)
    built = build_forms(result, portfolio, tables)
    digest = submission_digest(built)
    tables.update(form_frames(built, asof))

    # ---- UIX 통제 원장
    views, policies = gov.build_views()
    tables["ui_view"], tables["ui_field_policy"] = views, policies
    registry = gov.build_agent_registry()
    tables["agent_registry"] = registry
    tables["agent_activity"] = gov.build_agent_activity(tables, run_id, registry)
    tables["agent_killswitch"] = gov.build_killswitch(run_id)
    tables.update(gov.build_change_factory(tables))
    tables.update(gov.build_evidence_graph(tables, run_id, digest=digest))
    # 예외·조치 워크플로(RDM-007)와 경보·조치 정책(PLT-015) — 예외는 세
    # 원장에서 파생되고, 정책은 정적 바인딩이다.
    tables["gov_alert_policy"] = gov.build_alert_policy()
    tables["gov_exception_action"] = gov.build_exception_actions(tables)

    # ---- 실행 통제 원장 (마감·감사체인·보존·통합 실행·AI 추적)
    # "이 실행이 무엇을 실었는가"를 입력으로 쓰므로 조립이 끝난 뒤에 만든다.
    # 앞에 두면 아직 서지 않은 원장이 빠진 채로 마감·통합 판정이 나간다.

    # ---- 문서 생성 구간 대조 (자체검증 2선) — 서식이 여기서야 만들어지므로
    # 파이프라인이 아니라 조립 시점에 붙인다. 문서에 손으로 적은 수치가 코드
    # 사실과 어긋나는 결함이 네 번 반복됐고(F-103·F-201·F-401·F-501), 그때마다
    # "다음엔 대조하겠다"로 끝났다. 대조를 사람이 기억해야 하는 한 다섯 번째가
    # 온다 — 6차 조건부 결재 후속조건 2 (이행기한 2026-08-10).
    #
    # `result.validation`에 **덧붙이지 않는다**. 덧붙이면 파이프라인 자체검증
    # 집계가 "스튜디오를 조립했는가"에 따라 달라져 순서 의존이 생긴다 — 같은
    # 파이프라인 결과가 호출 순서에 따라 다른 요약을 내면 그 요약은 근거가
    # 못 된다. 별도로 들고 있다가 요청서에 명시적으로 넘긴다.
    # 서식 간 대사 — 한 서식 안에서만 보는 FormCheck 로는 같은 수치가 서식마다
    # 다른 상태를 잡을 수 없다. 실제로 그 상태로 "검증 1,735건 실패 0"이
    # 나왔다 (지적 F-701).
    from risk_lib.regulatory.cross_form import cross_form_checks
    from risk_lib.validation.doc_figures import check_doc_figures, docs_for_run
    # 문서 파일명의 run_id는 독립검증 규약(RUN-<asof>-<seed>)을 따른다 —
    # 스튜디오의 run_id(seed 없음)와 다르므로 여기서 따로 만든다.
    _iv_run = f"RUN-{asof.replace('-', '')}-{int(result.meta.get('seed', 42))}"
    doc_checks = [c for doc in docs_for_run(_iv_run)
                  for c in check_doc_figures(doc, built, asof)]
    doc_checks += cross_form_checks(built)
    # 파이프라인 단계에는 서식이 없어 _check_doc_figures 가 '검사하지 않았다'
    # WARN 을 남긴다. 여기서 실제 대조를 했으므로 val_check 원장에서 그
    # 자리표시를 빼고 대조 결과를 싣는다. 요청서에만 싣고 원장에 안 실으면
    # 3선이 보는 집합과 화면이 보는 집합이 갈라진다 (검수 F-9).
    # result.validation 은 건드리지 않는다. 파이프라인 결과는 여러 조립이
    # 공유하는 객체라, 여기서 더하면 조립할 때마다 같은 검사가 쌓여 val_check
    # 기본키가 깨지고 파이프라인 골든이 조립 순서에 따라 움직인다.
    _doc_names = {c.name for c in doc_checks} | {"doc_figures_not_run"}
    _vc = tables["val_check"]
    _vc = _vc[~_vc["check_name"].isin(_doc_names)]
    if doc_checks:
        _vc = pd.concat([_vc, pd.DataFrame([{
            "asof": asof, "check_name": c.name, "status": c.status,
            "detail": c.detail, "domain": c.name.split("_")[0],
            "is_identity": bool(getattr(c, "is_identity", False)),
            "blocks_approval": bool(getattr(c, "blocks_approval", False)),
        } for c in doc_checks], columns=list(_vc.columns))], ignore_index=True)
    tables["val_check"] = _vc

    # ---- 상시 독립검증(3선) 위임 — 매 조립마다 요청을 만들고 게이트를 본다.
    # 요청을 "필요할 때만" 만들면 결국 만들지 않게 된다.
    from risk_lib.validation.independent import (
        build_request, check_gate, request_frames,
    )
    iv_request = build_request(result, portfolio, tables,
                               extra_checks=doc_checks, built_forms=built)
    iv_gate = check_gate(iv_request)
    tables.update(request_frames(iv_request, iv_gate))

    # ---- 결재. 3선 게이트와 2선 차단 사유를 읽어야 하므로 게이트 **뒤**다.
    # 게이트가 승인이 아니면 서식 승인은 '대기' 로 남고 제출 상태는 'reviewed'
    # 에 머문다. 이것이 결재 경로의 fail-closed 다. 그 전에는 게이트와 무관하게
    # '승인'·'approved' 가 찍혔다 (검수 상-1).
    tables["gov_approval"] = gov.build_approvals(tables, run_id, gate=iv_gate)
    _hold = gov.approval_hold_reasons(tables, iv_gate)
    if _hold and "reg_submission" in tables:
        _sub = tables["reg_submission"].copy()
        _sub.loc[_sub["status"] == "approved", "status"] = "reviewed"
        tables["reg_submission"] = _sub

    # ---- 기관 축 원장. 기관 선택기와 기관 설정 화면의 연결 원장이다.
    # `tables` 와 섞지 않는다. 이 원장은 이 실행의 산출물이 아니라 전 기관을
    # 담은 축 마스터라, 실행 원장에 섞으면 DQ·마감·기관귀속 판정이 그것까지
    # 세게 된다.
    from risk_lib import data_gen_intl as _intl
    inst_tables = _intl.build_all()

    # ---- 순자본비율 산정·보고 일정. 증빙이 산출·자체검증·3선 요청 원장이므로
    # 그 뒤다. 대상 여부는 기관 원장의 업권·국가로 정한다 (은행은 해당없음).
    from risk_lib import ncr_schedule as _ns
    _m = inst_tables[_intl.INST_MASTER_INTL.name]
    _row = _m[_m["institution_code"] == inst_code]
    tables["ncr_calc_schedule"] = _ns.schedule_for(
        tables, asof=asof,
        institution_type=_row["institution_type"].iloc[0] if len(_row) else None,
        country=_row["country"].iloc[0] if len(_row) else None)

    # ---- 실행 통제 원장 (마감·감사체인·보존·통합실행·AI 추적). 3선 요청·게이트
    # **뒤**여야 한다. 마감 CL-09·CL-10 의 증빙이 val_independent_request 이고
    # CL-10 은 그 status 열(게이트 상태)로 판정하므로, 앞에 두면 요청 원장이
    # 없는 채로 판정이 나가 '미완료' 가 되고 그 뒤 단계가 전부 차단된다.
    from risk_lib.datamodel.materialize_ledgers import materialize_run_control
    tables.update(materialize_run_control(result, tables, run_id=run_id))

    studio = Studio(asof=asof, run_id=run_id, digest=digest, tables=tables,
                    built_forms=built, result=result,
                    iv_request=iv_request, iv_gate=iv_gate,
                    institution_code=inst_code,
                    institution_source=inst_source,
                    inst_tables=inst_tables, seed=_seed)

    # ---- 조회계획 컴파일 + 실행
    plans, plan_results = [], {}
    for view_id, utterance, intent in DEMO_QUERIES:
        vrow = studio.view_row(view_id)
        if vrow is None:
            continue
        fields = studio.view_fields(view_id)
        plan = compile_query(utterance, view_id=view_id, asof=asof,
                             fields=fields, intent=intent,
                             population=str(vrow["view_name"]))
        src = tables.get(str(vrow["table_ref"]), pd.DataFrame())
        rows, plan = execute(plan, src, row_limit=int(vrow["row_limit"]))
        plans.append(plan)
        plan_results[plan.plan_id] = rows
    studio.plans, studio.plan_results = plans, plan_results
    tables["ui_query_plan"] = pd.DataFrame([{
        "plan_id": p.plan_id, "view_id": p.view_id, "asof": p.asof,
        "utterance": p.utterance, "intent": p.intent,
        "population": p.population, "condition_ast": p.condition_ast,
        "policy": p.policy, "query_hash": p.query_hash, "n_rows": p.n_rows,
        "status": p.status, "block_reason": p.block_reason,
    } for p in plans], columns=[
        "plan_id", "view_id", "asof", "utterance", "intent", "population",
        "condition_ast", "policy", "query_hash", "n_rows", "status",
        "block_reason"])

    # ---- 레이아웃 제안 + 정책검증 (+ 통과분은 사람 승인)
    proposals = []
    for view_id, prompt in DEMO_PROMPTS:
        vrow = studio.view_row(view_id)
        if vrow is None:
            continue
        p = lay.compose(prompt, view_id=view_id,
                        fields=studio.view_fields(view_id),
                        row_limit=int(vrow["row_limit"]))
        if p.all_pass:
            p = lay.approve(p, approver="리스크관리부장")
        proposals.append(p)
    studio.proposals = proposals
    tables["ui_layout_proposal"] = lay.proposal_frame(proposals)
    return studio


def build_studio_ncr(case) -> Studio:
    """익스포져 원장 기관(`ncr_exposure.ExposureCase`) 한 곳의 스냅샷.

    은행 파이프라인 산출(result)이 없으므로 이 기관이 가진 표준 원장만 싣는다.
    순자본비율 구성(ncr_component)과 전용 원장(ncr_ledgers 의 산출 원장, ncr_schedule 의
    프로그램·산정 일정), 자체검증(val_check), 독립검증 요청·대상, 그리고
    기관과 무관한 화면·필드 권한·에이전트·경보 정책·코드 마스터다. 화면은 은행과
    같은 함수로 그리며, 실리지 않은 원장은 모든 기관에 같은 미탑재 표기가 된다.
    """
    from risk_lib import data_gen_intl as _intl
    from risk_lib import ncr_exposure as _x
    from risk_lib.datamodel import catalog as cat
    from risk_lib.datamodel.code_master import build_code_master
    from risk_lib.datamodel.materialize import ncr_component_frame
    from risk_lib.validation.independent import check_gate, request_frames

    from risk_lib import ncr_ledgers as _nl, ncr_schedule as _ns

    run, led = case.run, case.run.ledger
    asof, code = led["asof"], led["institution_code"]
    run_id = _x.run_identifier(led)
    tables: dict[str, pd.DataFrame] = {
        "ncr_component": ncr_component_frame(run.result, asof),
        **_nl.ledger_frames(run.result, asof, input_basis="익스포져 원장",
                            exposure_run=run),
        "ncr_program": _ns.program_frame(),
        "val_check": pd.DataFrame([{
            "asof": asof, "check_name": c.name, "status": c.status,
            "detail": str(c.detail), "domain": "PRD-NCR",
            "is_identity": bool(getattr(c, "is_identity", False)),
            "blocks_approval": bool(getattr(c, "blocks_approval", False)),
        } for c in case.report.checks], columns=list(cat.VALIDATION_RESULT.column_names)),
    }
    # 게이트는 은행 조립과 같은 방식(저장소 상대 경로의 응답 파일)으로 다시 본다.
    # 사유 문구가 기관마다 다른 형식이 되지 않게 하기 위해서다.
    gate = check_gate(case.request)
    tables.update(request_frames(case.request, gate))
    # 일정의 대상 여부는 아래 기관 원장 행과 같은 업권·국가로 정한다.
    tables["ncr_calc_schedule"] = _ns.schedule_for(
        tables, asof=asof, institution_type=led.get("institution_type", "증권"),
        country="KR")
    views, policies = gov.build_views()
    tables["ui_view"], tables["ui_field_policy"] = views, policies
    tables["agent_registry"] = gov.build_agent_registry()
    tables["agent_killswitch"] = gov.build_killswitch(run_id)
    tables["gov_alert_policy"] = gov.build_alert_policy()
    tables["rdm_code_master"] = build_code_master()

    # 기관 축 원장은 은행 조립과 같은 것에 이 기관의 행을 더한다. 값은 원장 머리
    # (기관코드·이름·업권)에서 온다.
    inst = _intl.build_all()
    m = inst[_intl.INST_MASTER_INTL.name]
    if code not in set(m["institution_code"]):
        row = {
            "institution_code": code, "name_ko": led["institution_label"],
            "name_en": led.get("institution_label_en"),
            "institution_type": led.get("institution_type", "증권"),
            "region": "국내", "country": "KR", "currency": "KRW", "is_domestic": True,
            "regulatory_regime": "금융투자업규정 (순자본비율)", "size_tier": None,
            "seed_offset": 0, "data_origin": led.get("data_origin", "외부공시"),
            "evidence_status": "원문확인",
            "note": "익스포져 원장 산출이 귀속되는 기관이다. 실명은 미기재이다.",
        }
        inst[_intl.INST_MASTER_INTL.name] = pd.concat(
            [m, pd.DataFrame([row], columns=list(m.columns))], ignore_index=True)
    return Studio(asof=asof, run_id=run_id, digest=run.fingerprint, tables=tables,
                  iv_request=case.request, iv_gate=gate,
                  institution_code=code, institution_source=INSTITUTION_FROM_RUN,
                  inst_tables=inst, seed="-")
