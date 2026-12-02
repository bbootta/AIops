"""에이전틱 UI 스튜디오 — 자연어 컴파일러·레이아웃 정책·통제 원장·렌더링.

핵심 명제:
  1) 자연어는 **승인된 필드만** 조건으로 만들 수 있고, 인식 실패는 조용히
     통과하지 않고 차단 사유로 남는다.
  2) 레이아웃 제안은 세 검증을 모두 통과해야만 사람이 승인할 수 있다.
  3) 어떤 에이전트도 운영 반영 권한을 갖지 않는다 (NO AUTONOMOUS WRITE).
  4) 화면에 나오는 수치는 원장에서 온다 — 별도 계산 경로가 없다.
"""

from __future__ import annotations

import json
import re

import pandas as pd
import pytest

from risk_lib.datamodel import catalog as cat
from risk_lib.ui_studio import governance as gov
from risk_lib.ui_studio import layout as lay
from risk_lib.ui_studio.app import _BLOB_RE
from risk_lib.ui_studio.app import decode_payload
from risk_lib.ui_studio.app import render
from risk_lib.ui_studio.nl_query import compile_query, execute
from risk_lib.ui_studio.studio import build_studio


@pytest.fixture(scope="module")
def studio(result, portfolio):
    return build_studio(result, portfolio)


def _fields(rows):
    return pd.DataFrame(rows, columns=["view_id", "field_name", "korean",
                                       "permitted", "masking", "min_aggregation"])


_DEMO_FIELDS = _fields([
    ("V_T", "ltv", "담보인정비율", True, "none", 1),
    ("V_T", "ead", "익스포저(EAD)", True, "none", 1),
    ("V_T", "classification", "건전성 분류", True, "none", 1),
    ("V_T", "obligor_id", "차주 식별자", True, "mask", 5),
    ("V_T", "secret", "미승인 항목", False, "deny", 1),
])


# ----- 자연어 컴파일러 --------------------------------------------------------

def test_percent_and_scale_literals():
    p = compile_query("담보인정비율 70% 초과 그리고 익스포저(EAD) 100억 이상",
                      view_id="V_T", asof="2026-06-11", fields=_DEMO_FIELDS)
    assert p.status == "validated"
    assert [(c.field, c.op, c.value) for c in p.conditions] == [
        ("ltv", ">", 0.70), ("ead", ">=", 1e10)]


def test_categorical_equality_without_operator():
    p = compile_query("건전성 분류 고정", view_id="V_T", asof="2026-06-11",
                      fields=_DEMO_FIELDS)
    assert [(c.field, c.op, c.value) for c in p.conditions] == [
        ("classification", "==", "고정")]


def test_unapproved_field_is_blocked_not_ignored():
    p = compile_query("미승인 항목 5 초과", view_id="V_T", asof="2026-06-11",
                      fields=_DEMO_FIELDS)
    assert p.status == "blocked"
    assert "미승인" in p.block_reason


def test_masked_field_cannot_be_used_as_a_condition():
    """마스킹 필드를 조건으로 쓰면 특정 개체를 지목해 행을 되받을 수 있다."""
    p = compile_query("차주 식별자 OBL_0001", view_id="V_T", asof="2026-06-11",
                      fields=_DEMO_FIELDS)
    assert p.status == "blocked"
    assert "집계 최소단위" in p.block_reason


def test_unparseable_sentence_does_not_become_a_full_scan():
    p = compile_query("전부 다 보여줘", view_id="V_T", asof="2026-06-11",
                      fields=_DEMO_FIELDS)
    assert p.status == "blocked"
    assert p.condition_ast == "TRUE"


def test_query_hash_depends_on_policy_and_asof():
    a = compile_query("담보인정비율 70% 초과", view_id="V_T", asof="2026-06-11",
                      fields=_DEMO_FIELDS)
    b = compile_query("담보인정비율 70% 초과", view_id="V_T", asof="2026-09-30",
                      fields=_DEMO_FIELDS)
    c = compile_query("담보인정비율 70% 초과", view_id="V_T", asof="2026-06-11",
                      fields=_DEMO_FIELDS, policy="Read-only")
    assert a.query_hash != b.query_hash != c.query_hash
    assert a.query_hash != c.query_hash


def test_execution_applies_every_condition():
    df = pd.DataFrame({"ltv": [0.6, 0.8, 0.9], "ead": [1e9, 2e10, 5e9]})
    p = compile_query("담보인정비율 70% 초과 그리고 익스포저(EAD) 100억 이상",
                      view_id="V_T", asof="2026-06-11", fields=_DEMO_FIELDS)
    out, p2 = execute(p, df, row_limit=100)
    assert len(out) == 1 and p2.n_rows == 1


def test_blocked_plan_returns_no_rows():
    df = pd.DataFrame({"ltv": [0.9]})
    p = compile_query("미승인 항목 1 초과", view_id="V_T", asof="2026-06-11",
                      fields=_DEMO_FIELDS)
    out, _ = execute(p, df, row_limit=100)
    assert out.empty


def test_row_limit_truncates_but_population_count_survives():
    df = pd.DataFrame({"ltv": [0.9] * 50})
    p = compile_query("담보인정비율 70% 초과", view_id="V_T", asof="2026-06-11",
                      fields=_DEMO_FIELDS)
    out, p2 = execute(p, df, row_limit=10)
    assert len(out) == 10 and p2.n_rows == 50


def test_missing_column_blocks_instead_of_raising():
    p = compile_query("담보인정비율 70% 초과", view_id="V_T", asof="2026-06-11",
                      fields=_DEMO_FIELDS)
    out, p2 = execute(p, pd.DataFrame({"other": [1]}), row_limit=10)
    assert out.empty and p2.status == "blocked" and "없는 필드" in p2.block_reason


# ----- 레이아웃 정책 ----------------------------------------------------------

def test_layout_picks_allowed_visualisations():
    p = lay.compose("담보인정비율 기여도를 막대차트로 보고 아래 검토 표",
                    view_id="V_T", fields=_DEMO_FIELDS)
    assert [v for v, _ in p.blocks] == ["bar", "table"]
    assert set(v for v, _ in p.blocks) <= set(lay.ALLOWED_VIZ)


def test_layout_rejects_denied_columns_and_says_which():
    p = lay.compose("미승인 항목과 담보인정비율을 표로", view_id="V_T",
                    fields=_DEMO_FIELDS)
    assert not p.field_policy_pass and p.rejected_fields == ("secret",)
    assert p.status == "rejected"


def test_layout_rejects_row_level_masked_columns():
    p = lay.compose("차주 식별자와 익스포저(EAD)를 표로", view_id="V_T",
                    fields=_DEMO_FIELDS)
    assert not p.aggregation_pass and p.status == "rejected"


def test_layout_top_n_is_capped_by_the_view_row_limit():
    p = lay.compose("담보인정비율 상위 900건을 표로", view_id="V_T",
                    fields=_DEMO_FIELDS, row_limit=500)
    assert p.row_limit == 500


def test_failed_proposal_cannot_be_approved():
    p = lay.compose("미승인 항목 표", view_id="V_T", fields=_DEMO_FIELDS)
    with pytest.raises(ValueError):
        lay.approve(p, approver="리스크관리부장")


def test_approval_requires_an_approver():
    p = lay.compose("담보인정비율 표", view_id="V_T", fields=_DEMO_FIELDS)
    with pytest.raises(ValueError):
        lay.approve(p, approver="")
    assert lay.approve(p, approver="리스크관리부장").status == "approved"


# ----- 통제 원장 --------------------------------------------------------------

def test_every_canonical_table_has_a_governed_view():
    views, policies = gov.build_views()
    refs = set(views["table_ref"].dropna())
    assert {s.name for s in cat.ALL_TABLES} <= refs
    # 필드 정책은 컬럼 하나도 빠뜨리지 않는다 — 빠지면 조회가 조용히 막힌다.
    for spec in cat.ALL_TABLES:
        got = policies[policies["view_id"] == f"V_{spec.name.upper()}"]
        assert set(got["field_name"]) == {c.name for c in spec.columns}


def test_no_agent_has_operational_write_permission():
    reg = gov.build_agent_registry()
    assert len(reg) >= 10
    assert not reg["write_allowed"].any(), "NO AUTONOMOUS WRITE 위반"
    assert set(reg["mode"]) <= {"조회전용", "제안전용", "승인우선"}


def test_agent_registry_comes_from_the_real_agent_definitions():
    reg = gov.build_agent_registry()
    names = set(reg["agent_name"])
    assert {"risk-orchestrator", "risk-validator", "market-risk-analyst"} <= names


def test_activity_ledger_ends_with_a_human_gate(studio):
    act = studio.tables["agent_activity"].sort_values("seq")
    assert act.iloc[-1]["gate"] == "대기"
    assert "CRO" in act.iloc[-1]["actor"]


def test_evidence_graph_is_connected_seven_stages(studio):
    nodes = studio.tables["gov_evidence_node"]
    edges = studio.tables["gov_evidence_edge"]
    assert list(nodes["stage"]) == list(cat.EVIDENCE_STAGES)
    ids = set(nodes["node_id"])
    assert set(edges["from_node"]) <= ids and set(edges["to_node"]) <= ids
    # 첫 노드를 뺀 모든 노드는 들어오는 간선이 하나 이상 있어야 계보가 된다.
    incoming = set(edges["to_node"])
    assert ids - incoming == {nodes.iloc[0]["node_id"]}


def test_approvals_enforce_segregation_of_duties(studio):
    ap = studio.tables["gov_approval"]
    assert len(ap) > 0
    for _, r in ap.iterrows():
        assert bool(r["segregation_ok"]) == (r["reviewer"] != r["approver"])
        if not r["segregation_ok"]:
            assert r["decision"] != "승인"


def test_change_requests_never_allow_deploy(studio):
    chg = studio.tables["chg_change_request"]
    assert not chg["deploy_allowed"].any()


def test_change_requests_trace_back_to_unmapped_codes(studio):
    cmap = studio.tables["rdm_canonical_map"]
    unmapped = set(cmap[cmap["status"] == "unmapped"]["source_code"])
    ids = {c.replace("CHG-", "") for c in studio.tables["chg_change_request"]["change_id"]}
    assert ids == unmapped


# ----- 스튜디오 조립 ----------------------------------------------------------

def test_studio_materialises_the_entire_catalog(studio):
    assert set(studio.tables) >= {s.name for s in cat.ALL_TABLES}


def test_studio_plans_execute_against_real_tables(studio):
    assert studio.plans
    validated = [p for p in studio.plans if p.status == "validated"]
    assert validated, "실행된 조회계획이 하나도 없다"
    for p in validated:
        assert p.plan_id in studio.plan_results
        assert p.n_rows >= len(studio.plan_results[p.plan_id])


def test_studio_includes_a_deliberately_blocked_plan(studio):
    """차단 경로가 실제로 걸리는 걸 화면에서 보여줘야 통제가 증명된다."""
    assert any(p.status == "blocked" for p in studio.plans)


def test_studio_includes_a_rejected_layout_proposal(studio):
    assert any(p.status == "rejected" for p in studio.proposals)
    assert any(p.status == "approved" for p in studio.proposals)


def test_digest_matches_the_regulatory_submission(studio):
    subs = studio.tables["reg_submission"]
    assert set(subs["digest"]) == {studio.digest}


# ----- 렌더링 -----------------------------------------------------------------

def test_render_is_self_contained(studio):
    h = render(studio)
    assert h.startswith("<!doctype html>")
    # 폐쇄망 전제 — 외부 리소스를 **가져오는** 순간 화면이 열리지 않는다.
    # (SVG 네임스페이스 URI는 요청이 아니라 상수이므로 예외다.)
    assert not re.search(r"(?:src|href)\s*=\s*[\"']https?://", h)
    assert not re.search(r"@import\s+url\(", h)
    assert not re.search(r"\bfetch\s*\(|XMLHttpRequest|new WebSocket", h)
    for url in re.findall(r"https?://[^\s\"'`)]+", h):
        assert url.startswith("http://www.w3.org/"), url
    # payload 는 gzip+base64 로 실린다. 실행 JSON 이 원문으로 박히면 기관 한
    # 곳에 10 MB 가 넘어 아티팩트 상한(16 MB)에 걸린다.
    assert "<script>window.__RYNTA_BLOB__=[" in h
    assert "window.__RYNTA_RUNS__={" not in h


def _runs(h: str) -> dict:
    return decode_payload(h)["runs"]


def _primary(h: str) -> str:
    return decode_payload(h)["primary"]


def test_render_embeds_a_parseable_payload(studio):
    h = render(studio)
    d = _runs(h)[_primary(h)]
    assert d["meta"]["n_tables"] == len(cat.ALL_TABLES)
    assert len(d["forms"]) == len(studio.built_forms)
    assert len(d["catalog"]) == len(cat.ALL_TABLES)
    assert all(r["materialised"] for r in d["catalog"])


@pytest.fixture(scope="module")
def ncr_page(studio):
    from risk_lib import ncr_exposure as X
    from risk_lib.ui_studio.studio import build_studio_ncr
    cases = X.case_runs()
    return cases, render([studio, *[build_studio_ncr(c) for c in cases]])


def test_ncr_institution_is_selectable_beside_the_bank(studio, ncr_page):
    """외부공시 익스포져 원장 기관(KK증권사)은 기관 선택기로 고르는 별도 기관이며,
    선택기가 읽는 기관 원장 표에 행이 있다. 어느 기관을 보고 있어도 같은 기관 원장이다."""
    cases, h = ncr_page
    d = decode_payload(h)
    led = cases[0].run.ledger
    assert set(d["insts"]) == {studio.institution_code, led["institution_code"]}
    assert d["primary_inst"] == studio.institution_code       # 기본 화면은 은행 그대로
    for code in d["insts"]:
        for pl in d["insts"][code].values():
            m = pl["institution"]["tables"]["inst_master"]
            codes = [r[m["columns"].index("institution_code")] for r in m["rows"]]
            assert led["institution_code"] in codes and studio.institution_code in codes
    # 사례를 싣지 않으면 기관은 은행 하나다
    assert set(decode_payload(render(studio))["insts"]) == {studio.institution_code}


def test_screens_do_not_change_by_institution(studio, ncr_page):
    """표준 패키지다. 기관을 바꿔도 화면 함수·제목·안내문은 같고 데이터만 바뀐다.
    기관 전용 화면 묶음, '해당 없음' 카드, 기관에 따라 바뀌는 하단 안내문을 두지 않는다."""
    cases, h = ncr_page
    for marker in ("isNcrRun", "NCR_VIEWS", "ncrScreen", "foot-ncr", "paintFoot",
                   "해당 없음 (금융투자업자"):
        assert marker not in h, marker
    d = decode_payload(h)
    led = cases[0].run.ledger
    bank = d["insts"][studio.institution_code][studio.asof]
    kk = d["insts"][led["institution_code"]][led["asof"]]
    assert set(kk) == set(bank)                   # payload 모양이 같다
    assert "regime" not in kk["meta"] and "ncr" not in kk


def test_ncr_institution_data_is_the_engine_output(studio, ncr_page):
    """KK 의 값은 표준 원장(ncr_component·val_check·독립검증 요청)에 실린 ncr_exposure
    산출 그대로다. 화면은 다시 계산하지 않는다."""
    from risk_lib import ncr_exposure as X
    cases, h = ncr_page
    c = cases[0]
    led, n = c.run.ledger, c.run.result
    d = decode_payload(h)
    kk = d["insts"][led["institution_code"]][led["asof"]]
    assert kk["meta"]["run_id"] == X.run_identifier(led)
    f = kk["data"]["ncr_component"]
    ci = {k: f["columns"].index(k) for k in ("component", "category", "amount")}
    amt = {r[ci["component"]]: r[ci["amount"]] for r in f["rows"]}
    by_cat: dict[str, float] = {}
    for r in f["rows"]:
        by_cat[r[ci["category"]]] = by_cat.get(r[ci["category"]], 0.0) + r[ci["amount"]]
    for key, want in [("시장위험액", n.risk.market_risk), ("신용위험액", n.risk.credit_risk),
                      ("운영위험액", n.risk.operational_risk),
                      ("필요유지자기자본", n.required_capital)]:
        assert amt[key] == pytest.approx(float(want)), key
    assert by_cat["총위험액"] == pytest.approx(float(n.risk.total))
    assert by_cat["영업용순자본"] == pytest.approx(float(n.noc.net_operating_capital))
    assert kk["validation"]["total"] == len(c.report.checks)
    assert kk["independent"]["request_id"] == c.request.request_id
    assert kk["independent"]["status"] == c.gate.status
    # 실리지 않은 원장은 비어 있고, 실린 원장 목록에 없다 (미탑재로 그린다)
    assert "rdm_exposure" not in kk["data"]
    assert not next(r for r in kk["catalog"] if r["name"] == "rdm_exposure")["materialised"]
    # 응답 대기 사유는 은행과 같은 형식이며 실행 환경의 절대 경로가 없다
    bank = d["insts"][studio.institution_code][studio.asof]
    assert (kk["independent"]["reason"].split("(")[0]
            == bank["independent"]["reason"].split("(")[0])
    assert "/home/" not in json.dumps(kk, ensure_ascii=False)


def test_rendered_kpis_match_the_engine(studio):
    h = render(studio)
    d = _runs(h)[_primary(h)]
    cet1 = next(k for k in d["kpis"] if "CET1" in k["label"])
    assert cet1["value"] == f"{studio.result.bis.cet1_ratio:.2%}"


def test_capital_kpi_follows_the_binding_tier_not_just_cet1(studio):
    """어느 계층이든 완충자본을 밑돌면 자본 KPI는 초록일 수 없다.

    CET1만 보고 판정하면 CET1이 요구를 넘는 동안 기본자본·총자본이 완충자본을
    밑돌아도 콕핏이 "양호"로 남는다 — 배당·성과급이 제한되는 상태를 안전하다고
    읽게 된다. 구조화 위험가중자산을 분모에 넣기 전에는 전 계층이 여유를 가져
    CET1만 봐도 결론이 같았고, 그래서 이 결함이 드러나지 않았다.
    """
    d = _runs(render(studio))[_primary(render(studio))]
    cap = d["kpis"][0]
    short = {k: v for k, v in studio.result.bis.surplus_shortfall.items()
             if v < 0}
    assert "CET1" in cap["label"], "자본 KPI가 첫 자리에 있어야 콕핏 요약이 읽는다"
    if short:
        assert cap["tone"] == "bad", cap
        # 어느 계층이 제약인지 화면에 남는다 — 부족분을 숨기고 색만 바꾸면
        # 보는 사람이 무엇을 봐야 할지 모른다.
        worst = min(studio.result.bis.surplus_shortfall,
                    key=studio.result.bis.surplus_shortfall.get)
        assert f"{studio.result.bis.surplus_shortfall[worst]*100:+.2f}%p" in cap["sub"]
        assert "배당" in cap["sub"]
    else:
        assert cap["tone"] == "good" and "전 계층 요구 충족" in cap["sub"]


def test_every_payload_column_has_a_catalog_label(studio):
    """화면에 뜨는 모든 표의 모든 컬럼이 카탈로그 표시명을 갖는다.

    표시명의 정본은 카탈로그(ColumnSpec.korean)다 — 화면이 물리명을 그대로
    내보내면 그 컬럼은 검토된 업무 명칭 없이 노출된 것이다. 새 테이블·새
    컬럼이 표시명 없이 들어오면 여기서 실패한다 — 개별 화면이 아니라 payload
    전체를 훑으므로 새 화면을 추가해도 검사를 빠져나갈 수 없다.
    """
    h = render(studio)
    d = _runs(h)[_primary(h)]
    missing: list[str] = []
    checked = [0]

    def walk(o, path):
        if isinstance(o, dict):
            if isinstance(o.get("columns"), list) and isinstance(o.get("rows"), list):
                checked[0] += 1
                labs = o.get("labels") or [None] * len(o["columns"])
                missing.extend(
                    f"{o.get('table') or path}/{c}"
                    for c, l in zip(o["columns"], labs) if l is None)
            else:
                for k, v in o.items():
                    walk(v, f"{path}.{k}")
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, f"{path}[{i}]")

    walk(d, "$")
    assert not missing, (
        f"카탈로그 표시명 없는 컬럼 {len(missing)}건 — ColumnSpec.korean 을 "
        f"채워라:\n  " + "\n  ".join(missing[:20]))
    # 공허 통과 방어 — 프레임 탐지가 깨져 0건을 검사하고 통과하면 이 검사는
    # 있는 것처럼 보이는 죽은 통제가 된다 (검토 지적). 검사한 프레임 수를 센다.
    assert checked[0] >= 80, f"검사한 프레임이 {checked[0]}개뿐 — 탐지가 깨졌다"


def test_labels_resolve_per_table_not_globally(studio):
    """같은 물리명이 payload 안에서 **서로 다른** 라벨로 풀린 실례를 단언한다.

    물리명 50종이 테이블마다 다른 한글명을 갖는다(ead → EAD/익스포저 등).
    처음에는 obligor_id 하나만 봤는데, 그 컬럼은 어느 테이블에서나 같은
    라벨이라 전역 사전으로 회귀해도 통과했다 — 이름만 '테이블별'인 검사였다
    (검토 지적). 충돌 컬럼이 실제로 다르게 풀린 두 자리를 찾아 고정한다.
    """
    h = render(studio)
    d = _runs(h)[_primary(h)]
    by_col: dict[str, set[str]] = {}
    for f in d["previews"].values():
        for c, l in zip(f["columns"], f["labels"]):
            by_col.setdefault(c, set()).add(l)
    diverging = {c: ls for c, ls in by_col.items() if len(ls) > 1}
    # 카탈로그에 충돌 컬럼이 50종 있으므로 미리보기에도 여럿 나와야 정상이다.
    assert len(diverging) >= 5, (
        f"충돌 컬럼이 {len(diverging)}종뿐 — 전역 사전으로 회귀했는지 확인하라: "
        f"{sorted(diverging)[:5]}")


def test_multi_run_render_carries_every_run(studio):
    """실행 여러 개를 실으면 전부 payload에 있고, 최신 기준일이 기본이다.

    기준일 전환은 미리 산출한 실행 사이의 전환이다 — 화면은 계산기가 아니다.
    """
    import dataclasses
    older = dataclasses.replace(studio, asof="2026-03-31",
                                run_id="RUN-20260331")
    h = render([studio, older])
    runs = _runs(h)
    assert set(runs) == {studio.asof, "2026-03-31"}
    assert _primary(h) == studio.asof          # 최신 기준일이 기본 화면
    assert 'id="asofsel"' in h                 # 헤더에서 전환할 수 있다
    for a, d in runs.items():
        assert d["meta"]["asof"] == a


def test_render_carries_the_no_autonomous_write_statement(studio):
    h = render(studio)
    assert "자동확정하지 않는다" in h
    assert "실제 기관 수치가 아니다" in h      # 실제 기관 수치가 아님을 화면에 남긴다


def test_agent_registry_has_risk_tiers(studio):
    """AIG-001: 에이전트마다 위험등급(영향 × 노출 기준 저·중·고)과 산정 근거가 있고,
    규제 산출 에이전트는 고다."""
    reg = studio.tables["agent_registry"]
    assert set(reg["risk_tier"]) <= {"저", "중", "고"}
    assert (reg["risk_tier"] == "고").any()          # 규제 산출 에이전트 존재
    rwa = reg[reg["agent_name"].str.contains("rwa")]
    assert (rwa["risk_tier"] == "고").all()
    assert reg["tier_basis"].str.startswith("영향 ").all()


def test_exception_queue_derives_only_from_the_three_ledgers(studio):
    """RDM-007 — 예외는 대사·DQ·IPV 세 원장에서만 온다. 손으로 넣는 예외가
    생기는 순간 큐와 원장이 갈라진다."""
    q = studio.tables["gov_exception_action"]
    assert set(q["source_ledger"]) <= {
        "rdm_reconciliation", "rdm_dq_result", "mkt_ipv"}
    # IPV 미해소 건수와 큐의 IPV 예외 건수가 일치한다
    ipv = studio.tables["mkt_ipv"]
    assert (q["source_ledger"] == "mkt_ipv").sum() == int(ipv["is_break"].sum())


def test_alert_policy_binds_action_to_every_alert_type(studio):
    """PLT-015 — 경보 유형마다 표준 조치·SLA·담당·차단 여부가 붙어 있다."""
    pol = studio.tables["gov_alert_policy"]
    assert len(pol) >= 5
    assert pol["bound_action"].str.len().gt(0).all()
    assert (pol["sla_days"] >= 1).all()
    # 자체검증 실패는 제출을 차단한다 — fail-closed 의 정책판
    val = pol[pol["alert_type"] == "자체검증 실패"]
    assert bool(val["blocks_submission"].iloc[0])


def test_code_master_preserves_declared_business_order(studio):
    """코드 마스터 — 카탈로그 선언 순서가 그대로 정렬 순서다.

    등급을 가나다순으로 정렬하면 AAA 다음에 B가 온다 — 등급 사다리가
    아니다. 선언 순서(AAA → AA+ → … → D)가 정본이고, 충돌하는 컬럼명
    (status 등)은 table.column 으로 한정돼 섞이지 않는다.
    """
    m = studio.tables["rdm_code_master"]
    fg = m[m["code_set"] == "from_grade"].sort_values("sort_order")
    assert list(fg["code"])[:4] == ["AAA", "AA+", "AA", "AA-"]
    assert list(fg["code"])[-1] == "D"
    # 충돌 컬럼은 한정된 셋으로 존재한다
    assert (m["code_set"].str.contains(r"\.").any())
    assert not m.duplicated(["code_set", "code"]).any()


def test_code_scope_reads_engine_constants_not_copies(studio):
    """코드 매핑의 CCF율·LCR 적용률이 엔진·원장과 **같은 객체에서** 온다.

    별사본을 두면 엔진이 바뀔 때 매핑만 낡는다 — CRE20.94 요율이 코드에
    두 번 적히는 순간부터 그중 하나는 틀릴 준비가 된 것이다.
    """
    from risk_lib.capital.crm import CCF_BUCKETS
    cr = studio.tables["crm_code_scope"]
    for _, r in cr[cr["ccf_type"] != "—"].iterrows():
        assert r["ccf_rate"] == CCF_BUCKETS[r["ccf_type"]]
    al = studio.tables["alm_code_scope"]
    li = studio.tables["alm_lcr_item"]
    fac = dict(zip(li["category"], li["factor"]))
    mapped = al[al["lcr_category"] != "—"]
    assert len(mapped) >= 8
    for _, r in mapped.iterrows():
        if r["lcr_factor"] is not None:
            assert r["lcr_factor"] == fac[r["lcr_category"]]


def test_code_scope_population_matches_exposure_ledger(studio):
    """계정 매핑의 모집단 실측(EAD 합)이 익스포저 원장 집계와 일치한다.

    조인 키는 **계정코드**다. 이전엔 자산군으로 조인했고 이 검사도 자산군을
    기대했다 — 검사가 틀린 계약을 고정하고 있었으므로 2.28배 중복을 잡지
    못했다. 검사가 코드와 같은 오해를 공유하면 통제가 아니다.
    """
    cr = studio.tables["crm_code_scope"]
    exp = studio.tables["rdm_exposure"]
    by_acct = exp.groupby("account_code")["ead"].sum()
    for _, r in cr[cr["n_exposures"] > 0].iterrows():
        assert abs(r["ead_total"] - float(by_acct.get(r["account_code"], 0.0))) < 1.0
    # 시장·운영 실측도 원장 합과 맞는다
    mk = studio.tables["mkt_code_scope"]
    tr = studio.tables["mkt_trade"].groupby("kind")["trade_id"].count()
    for _, r in mk[mk["trade_kind"] != "—"].iterrows():
        assert r["n_trades"] == int(tr.get(r["trade_kind"], 0))


def test_account_population_sums_to_total_ead_no_duplication(studio):
    """계정별 모집단 합 = 총 EAD. 자산군으로 조인하면 깨진다.

    코드 스코프의 "모집단 실측"을 자산군으로 조인하던 시기에는 corporate에
    매핑된 계정 3개(1220·1240·1310)가 같은 익스포저를 각각 전부 세어
    합계가 실제의 2.28배였다 — 화면에 "실측"이라 적혀 있으므로 읽는 사람은
    계정별 잔액으로 읽는다. 조인 키가 틀린 채 "실측"이라 표기한 F-701 유형.
    """
    exp = studio.tables["rdm_exposure"]
    assert {"account_code", "product_code"} <= set(exp.columns)
    assert exp["account_code"].notna().all()

    cr = studio.tables["crm_code_scope"]
    assert abs(cr["ead_total"].sum() - float(exp["ead"].sum())) < 1.0
    assert cr["n_exposures"].sum() == len(exp)

    # 상품 쪽도 같은 항등식
    mk = studio.tables["mkt_code_scope"]
    assert abs(mk["ead_total"].sum() - float(exp["ead"].sum())) < 1.0


def test_exposure_codes_reference_the_masters(studio):
    """익스포저의 코드는 마스터에 실재하는 코드다 — 유령 코드 금지."""
    exp = studio.tables["rdm_exposure"]
    am = set(studio.tables["rdm_account_master"]["account_code"])
    pm = set(studio.tables["rdm_product_master"]["product_code"])
    assert set(exp["account_code"]) <= am
    assert set(exp["product_code"]) <= pm


# ----- 선행 원장 (CIU · 파생 · 유동화) -----------------------------------------

def test_fund_result_carries_all_three_methods(studio):
    """CRE60 — LTA·MBA·fallback 이 모두 산출되고 채택 사유가 남는다.

    세 방법이 다 있어야 "왜 이 방법인가"에 답할 수 있다. 하나만 계산하고
    나머지를 비워 두면 채택은 선택이 아니라 유일한 값이 된다.
    """
    r = studio.tables["rwa_fund_result"]
    assert {"rwa_lta", "rwa_mba", "rwa_fallback", "adopted_method",
            "adopted_rwa", "adopted_reason"} <= set(r.columns)
    assert r["adopted_method"].nunique() >= 2, "한 방법만 쓰이면 계층이 죽은 것"
    # fallback 은 1250% (CRE60.9)
    assert r["rw_fallback"].round(4).eq(12.5).all()
    assert r["adopted_reason"].str.len().gt(0).all()


def test_derivative_underlying_speaks_the_saccr_vocabulary(studio):
    """파생 기초자산의 자산군이 SA-CCR 엔진의 감독계수 키와 같은 어휘다.

    어휘가 갈리면 add-on 이 KeyError 로 터지거나 — 더 나쁘게 — 조용히 빠진다.
    """
    from risk_lib.ccr import SF
    u = studio.tables["rdm_derivative_underlying"]
    assert set(u["asset_class"]) <= set(SF), (
        f"ccr.SF 에 없는 자산군: {set(u['asset_class']) - set(SF)}")


def test_derivatives_feed_the_existing_saccr_engine(studio):
    """원장 → 기존 엔진 경로가 실제로 돈다 — EAD 는 양수, 상대방별 1행."""
    from risk_lib.ccr import saccr_ead
    from risk_lib.datamodel.derivatives import saccr_input
    si = saccr_input(studio.tables["rdm_derivative_master"],
                     studio.tables["rdm_derivative_underlying"])
    ead = saccr_ead(si)
    assert len(ead) == si["counterparty"].nunique()
    assert (ead["ead"] >= 0).all() and ead["ead"].sum() > 0


def test_securitisation_covers_three_approaches_with_floor(studio):
    """CRE40.41 계층과 위험가중 하한(15% · STC 선순위 10%)이 실제로 작동한다."""
    r = studio.tables["rwa_sec_result"]
    m = studio.tables["rdm_sec_master"].set_index("deal_id")
    assert set(r["adopted_method"]) <= {"SEC-IRBA", "SEC-ERBA", "SEC-SA"}
    assert r["adopted_method"].nunique() == 3, "세 방법이 다 쓰여야 계층이 산다"
    # 하한이 걸린 건은 STC 선순위 10%, 그 외 15%
    for _, row in r[r["floor_applied"]].iterrows():
        stc = bool(m.loc[row["deal_id"], "simple_transparent_comparable"])
        want = 0.10 if (stc and row["senior"]) else 0.15
        assert abs(row["adopted_rw"] - want) < 1e-9, (
            f"{row['tranche_id']}: 하한 {row['adopted_rw']:.2%} (기대 {want:.0%})")
    # 등급 없는 트렌치의 ERBA 를 0으로 채우지 않는다 — 채우면 자본이 사라진다
    no_rating = r[~r["erba_available"]]
    assert no_rating["rw_erba"].isna().all()


def test_domain_aggregates_reconcile_to_the_exposure_ledger(studio):
    """도메인 집계의 EAD 합 = 익스포저 원장 합. 축을 잘못 잡으면 깨진다."""
    total = float(studio.tables["rdm_exposure"]["ead"].sum())
    for name in ("agg_credit_exposure", "agg_alm_exposure"):
        agg = studio.tables[name]
        assert abs(float(agg["ead"].sum()) - total) < 1.0, name
    # 원장이 없는 도메인은 빈 프레임이 아니라 사유 행을 남긴다
    mkt = studio.tables["agg_market_exposure"]
    assert len(mkt) >= 1


def test_report_group_sits_above_the_control_centre(studio):
    """보고서 그룹이 메뉴에서 통제센터보다 위에 있다.

    경영진이 먼저 보는 산출물이 실무 운영 화면 아래에 있으면 메뉴가 조직의
    보고선을 거꾸로 말한다. 순서를 눈으로 확인하는 대신 고정한다.
    """
    src = render(studio)
    nav = src[src.index("const NAVGROUPS=["):]
    i_rep, i_ctl = nav.index("'보고서'"), nav.index("'통제센터'")
    assert i_rep < i_ctl, "보고서 그룹이 통제센터 아래에 있다"
    assert "'종합보고서'" in nav[i_rep:i_ctl], (
        "보고서 그룹에 종합보고서 항목이 없다")


def test_executive_screen_is_registered_and_has_a_builder(studio):
    """메뉴에 뜨는데 그리는 함수가 없으면 클릭했을 때 빈 화면이 된다."""
    src = render(studio)
    tabs = src[src.index("const TABS=["):]
    assert "['종합보고서'," in tabs
    assert "function executiveReport(root)" in src


def test_executive_screen_uses_the_same_engine_as_the_html_report(studio):
    """화면과 02_reports/executive.html 이 같은 수치를 말한다.

    같은 원장을 두 화면이 각자 그리면 어느 쪽이 최신인지 물어야 한다 — 이
    저장소가 이미 데인 유형이다. 화면 데이터는 `html_exec`의 생성기를 그대로
    호출하므로 갈라질 자리가 없어야 하고, 그 사실을 여기서 고정한다.
    """
    from risk_lib.html_exec import briefing_facts
    from risk_lib.ui_studio.app import _executive_dict

    payload = _executive_dict(studio)
    assert payload["facts"] == briefing_facts(studio.result), (
        "화면이 리포트와 다른 값을 그린다 — 두 산출물이 갈라졌다")
    assert payload["kris"] and payload["briefing"]

    # 화면에 실제로 실렸는가 — payload를 만들어도 렌더에 안 들어가면 소용없다.
    src = render(studio)
    assert "executive" in decode_payload(src)["runs"][studio.asof]


def test_chart_primitives_cover_what_the_ops_reports_draw(studio):
    """화면이 보고서와 같은 종류의 시각화를 갖는다.

    실무진 보고서(ops/*.html)에는 bar 81 · hbar 27 · line 25 · stacked 13 ·
    heatmap 8 · donut 7 · waterfall 6 · gauge 3 이 있는데, 화면에는
    hbars·meter·sparkline·multiLine 넷뿐이었다 — 같은 사실을 보고서는 그림으로,
    화면은 표로만 말하고 있었다.

    전부 인라인 SVG여야 한다. 외부 차트 라이브러리를 쓰면 아티팩트 CSP에서
    차단돼 배포본에서만 조용히 사라진다.
    """
    src = render(studio)
    for fn in ("function bars(", "function stackBars(", "function donut(",
               "function heat(", "function waterfall(", "function gauge(",
               "function kriCards(", "function hbars(", "function multiLine("):
        assert fn in src, f"차트 원시함수 없음: {fn}"
    # payload 는 base85 글자열로 실린다. 'cdn.' 같은 조각이 우연히 생길 수 있으므로 그 덩어리는 빼고 본다
    code = _BLOB_RE.sub("", src)
    assert "cdn." not in code and "<script src=" not in code, (
        "외부 스크립트 참조 — 아티팩트 CSP에서 차단된다")


def test_ledger_screens_draw_the_ledger_not_just_tabulate_it(studio):
    """원장 화면이 표만 내놓지 않는다 — 다수 원장이 자동 시각화를 갖는다.

    화면 73개에 손으로 차트를 붙이는 대신 `autoChart`가 스펙에서 축을 고른다.
    새 원장이 늘어도 자동으로 그려지므로, 이 검사는 그 경로가 살아 있는지를 본다.

    **미리보기(12행)로는 그리지 않는다.** 2,980행 익스포저 원장의 12행짜리
    막대는 표본이지 분포가 아니다 — 전량이 실린 프레임만 쓴다. "축이 없어서"
    안 그리는 것과 "표본이라 못 그리는" 것은 다르고, 후자를 그럴듯하게 그리는
    쪽이 더 나쁘다.
    """
    src = render(studio)
    assert "function autoChart(" in src
    assert "원장 전량" in src, "차트가 어느 모집단을 그렸는지 밝히지 않는다"
    # 수치축은 우선순위로 고른다 — 컬럼 순서로 첫 매치를 잡으면 RWA 원장이
    # `n_exposures`를 그린다(실제로 그랬다).
    assert "const PREF=[" in src
