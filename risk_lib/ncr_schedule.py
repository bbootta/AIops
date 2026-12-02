"""순자본비율(NCR) 산출 프로그램 목록과 산정·보고 일정 (RYNTA PRD-NCR).

  ncr_program           순자본비율 산출 프로그램 목록 (기관과 무관한 참조)
  ncr_calc_schedule     산정·검증·보고 일정과 이행 상태

산출 원장 일곱 장은 `ncr_ledgers` 에 있다. 두 표를 그 모듈과 나누고 표의 행을 함수
안에 두는 것은 계보 추출기(`datamodel.lineage`) 때문이다. 추출기는 원장 빌더의
입력을 같은 모듈의 상수에서도 찾는다. 한 모듈의 상수로 두면 프로그램 목록·일정과
일정의 증빙 원장(val_check 등)이 산출 원장의 입력으로 잡혀 없는 계보가 생긴다.

일정의 상태는 선언하지 않는다. 마감 워크플로(`close_workflow`)와 같이 증빙 원장의
실재와 선행 단계로 판정한다. 보고와 제출은 사람이 하므로 보고 단계는 '제출 자료
준비'까지만 판정한다.

산정·보고 시기는 금융감독원 「금융투자업자의 NCR 산정기준 해설」(2018.1) 제1편 제3장 5
에서 출발해, 2026-12-02 에 국가법령정보센터의 현행 조문과 대조했다. 대조한 판은
자본시장법 [법률 제21647호, 시행 2026. 11. 13.], 같은 법 시행령 [대통령령 제36823호,
시행 2026. 11. 13.], 금융투자업규정 [금융위원회고시 제2026-38호, 시행 2026. 9. 9.]이다.
현행 조문으로 확인한 단계는 basis_status 가 '현행 조문'이다. 일별 산정(NCR-S01)은
금융투자업규정·시행세칙 본문에서 조문을 찾지 못해 '해설서'로 둔다.

기한의 역법 날짜가 토요일·공휴일이면 민법 제161조(행정기본법 제6조① 준용)에 따라
토요일·공휴일이 아닌 다음 날로 넘긴다. 공휴일은 `_KR_HOLIDAYS` 에 있는 해만 반영한다.
"""

from __future__ import annotations

import calendar
import datetime as _dt

import pandas as pd

from risk_lib.datamodel.spec import ColumnSpec as C, ForeignKey as FK, TableSpec
from risk_lib.ncr_ledgers import _typed
from risk_lib.references import NCR_MIN

FREQUENCIES = ("일별", "월별", "분기별", "수시")
SCHEDULE_STATUSES = ("완료", "미완료", "해당없음")
BASIS_STATUSES = ("현행 조문", "해설서", "내부 기준")

# 「관공서의 공휴일에 관한 규정」[대통령령 제36290호, 시행 2026. 5. 11.] 제2조·제3조의
# 공휴일 가운데 일요일이 아닌 날과 대체공휴일. 음력 공휴일과 대체공휴일은 우주항공청
# 「2026년 월력요항」·「2027년 월력요항」(2026.6.29 발표)으로 맞췄다. 2026-06-03 은
# 임기만료 선거일(지방선거)이다. 임시공휴일은 지정되면 더한다.
_KR_HOLIDAYS: dict[int, frozenset[str]] = {
    2026: frozenset((
        "2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-03-01",
        "2026-03-02", "2026-05-01", "2026-05-05", "2026-05-24", "2026-05-25",
        "2026-06-03", "2026-06-06", "2026-07-17", "2026-08-15", "2026-08-17",
        "2026-09-24", "2026-09-25", "2026-09-26", "2026-10-03", "2026-10-05",
        "2026-10-09", "2026-12-25")),
    2027: frozenset((
        "2027-01-01", "2027-02-06", "2027-02-07", "2027-02-08", "2027-02-09",
        "2027-03-01", "2027-05-01", "2027-05-03", "2027-05-05", "2027-05-13",
        "2027-06-06", "2027-07-17", "2027-07-19", "2027-08-15", "2027-08-16",
        "2027-09-14", "2027-09-15", "2027-09-16", "2027-10-03", "2027-10-04",
        "2027-10-09", "2027-10-11", "2027-12-25", "2027-12-27")),
}
_WEEKDAYS = "월화수목금토일"


# ---------------------------------------------------------------- 원장 정의

NCR_PROGRAM = TableSpec(
    name="ncr_program", korean="순자본비율 산출 프로그램", product="PRD-NCR",
    grain="프로그램 1개당 1행",
    columns=(
        C("program_id", "string", "프로그램 식별자", nullable=False),
        C("sequence", "int", "수행 순서", nullable=False, unit="count", min_value=1),
        C("program_name", "text", "프로그램명", nullable=False),
        C("module", "string", "모듈", nullable=False),
        C("function", "string", "함수", nullable=False),
        C("inputs", "text", "입력", nullable=False),
        C("outputs", "text", "출력", nullable=False),
        C("citation", "text", "근거", nullable=False),
    ),
    primary_key=("program_id",),
    note="모듈과 함수가 실재하는지는 tests/test_ncr_ledgers.py 가 확인한다.",
)

NCR_CALC_SCHEDULE = TableSpec(
    name="ncr_calc_schedule", korean="순자본비율 산정·보고 일정", product="PRD-NCR",
    grain="기준일 × 일정 단계 1행",
    columns=(
        C("asof", "date", "기준일", nullable=False),
        C("schedule_id", "string", "단계 식별자", nullable=False),
        C("sequence", "int", "수행 순서", nullable=False, unit="count", min_value=1),
        C("task", "text", "단계", nullable=False),
        C("frequency", "string", "주기", nullable=False, allowed=FREQUENCIES),
        C("basis_date", "date", "산정 기준일", nullable=True),
        C("due_date", "date", "기한", nullable=True,
          note="기한 규칙의 역법 날짜가 토요일·공휴일이면 토요일·공휴일이 아닌 다음 날로 "
               "넘긴다 (민법 제161조, 행정기본법 제6조①). 공휴일은 「관공서의 공휴일에 관한 "
               "규정」의 2026·2027년분이다. 당일 단계는 넘기지 않는다"),
        C("due_rule", "text", "기한 규칙", nullable=False),
        C("predecessors", "text", "선행 단계", nullable=False,
          note="쉼표로 구분한다. 선행이 없으면 빈 문자열이다"),
        C("program_id", "string", "프로그램", nullable=True),
        C("evidence_table", "text", "증빙 원장", nullable=False),
        C("evidence_rows", "int", "증빙 원장 행 수", nullable=False, unit="count",
          min_value=0),
        C("status", "string", "이행 상태", nullable=False, allowed=SCHEDULE_STATUSES),
        C("blocked_by", "text", "미완료 선행", nullable=False),
        C("citation", "text", "근거", nullable=False),
        C("basis_status", "string", "근거 상태", nullable=False,
          allowed=BASIS_STATUSES),
        C("note", "text", "비고", nullable=True),
    ),
    primary_key=("asof", "schedule_id"),
    foreign_keys=(FK(("program_id",), "ncr_program", ("program_id",)),),
    note="상태는 증빙 원장의 실재와 선행 단계로 판정한다. 은행(BIS) 기관과 국외 기관은 "
         "전 단계가 '해당없음'이다.",
)

SPECS: tuple[TableSpec, ...] = (NCR_PROGRAM, NCR_CALC_SCHEDULE)


# ---------------------------------------------------------------- 프로그램 목록

def program_frame() -> pd.DataFrame:
    """산출 프로그램 목록. 행은 (식별자, 순서, 프로그램명, 모듈, 함수, 입력, 출력,
    근거)이며 이 표가 유일한 적재 지점이다."""
    rows = (
        ("NCR-P01", 1, "익스포져 원장 적재·형식 검증", "risk_lib.ncr_exposure", "load_ledger",
         "익스포져 원장 파일 (heimdall.ncr_exposure/1)", "ncr_exposure",
         "제3-11조 (영업용순자본·총위험액 산정 대상)"),
        ("NCR-P02", 2, "행별 위험액 산정", "risk_lib.ncr_exposure", "row_risk",
         "ncr_exposure 행 (처리 구분·위험값·산식 모수)", "ncr_exposure.risk",
         "시행세칙 별표 5"),
        ("NCR-P03", 3, "외환 순포지션 위험액", "risk_lib.ncr_exposure", "fx_risk",
         "외화 행의 통화별 순포지션", "ncr_market_risk (외환위험액)", "제3-18조, 별표 5 13"),
        ("NCR-P04", 4, "시장·신용위험액 서식 집계", "risk_lib.ncr", "compute_total_risk",
         "서식 항목별 위험액", "ncr_market_risk, ncr_credit_risk",
         "제3-11조②, 제3-15조, 제3-22조"),
        ("NCR-P05", 5, "운영위험액", "risk_lib.ncr", "compute_operational_risk",
         "영업별 영업이익 기준 금액, 법정최소자기자본, 등급 조정", "ncr_op_risk", "제3-23조"),
        ("NCR-P06", 6, "영업용순자본", "risk_lib.ncr", "compute_net_operating_capital",
         "자산·부채 총액, 차감·가산 항목", "ncr_capital_item",
         "제3-11조①, 제3-12조, 제3-14조"),
        ("NCR-P07", 7, "필요유지자기자본", "risk_lib.ncr", "required_capital",
         "인가업무 단위", "ncr_required_capital", "시행령 제19조①1, 별표 1"),
        ("NCR-P08", 8, "순자본비율·적기시정조치 판정", "risk_lib.ncr", "compute_ncr",
         "NCR-P04~P07 결과, 레버리지비율", "ncr_ratio, ncr_component",
         "제3-6조, 제3-26조~제3-28조, 별표 10의2"),
        ("NCR-P09", 9, "원장 생성·합계 대사", "risk_lib.ncr_ledgers", "ledger_frames",
         "NCRResult, 익스포져 실행", "ncr_* 산출 원장 7장",
         "원장 합계 = 산출 결과 (허용폭 0.5원)"),
        ("NCR-P10", 10, "자체검증 (2선)", "risk_lib.ncr_exposure", "self_validation",
         "산출 결과, 공시 대사, 재무상태표 대사", "val_check", "RYNTA 검증 두 층 (2선)"),
        ("NCR-P11", 11, "독립검증 (3선) 요청", "risk_lib.validation.independent",
         "build_ncr_request", "헤드라인 수치, 자체검증 결과, 가정",
         "val_independent_request, val_independent_target", "RYNTA 검증 두 층 (3선)"),
        ("NCR-P12", 12, "독립검증 게이트 확인", "risk_lib.validation.independent",
         "check_gate", "독립검증 응답", "val_independent_request.status",
         "응답이 없으면 결재 불가 (fail-closed)"),
        ("NCR-P13", 13, "산정·보고 일정 판정", "risk_lib.ncr_schedule", "build_schedule",
         "산출·검증 원장", "ncr_calc_schedule",
         "자본시장법 제30조③·제33조④, 금융투자업규정 제3-26조④·제3-66조⑦, 민법 제161조"),
    )
    return _typed(pd.DataFrame(rows, columns=[
        "program_id", "sequence", "program_name", "module", "function",
        "inputs", "outputs", "citation"]), NCR_PROGRAM)


# ---------------------------------------------------------------- 산정·보고 일정

_GUIDE = "NCR 산정기준 해설(2018.1) 제1편 제3장 5"


def _steps() -> tuple[tuple, ...]:
    """일정 단계. (식별자, 순서, 단계, 주기, 선행, 프로그램, 증빙 원장, 기한 종류,
    기한 규칙, 근거, 근거 상태, 비고). 기한 종류: 당일 · 익월말 · 45일 · 없음."""
    return (
        ("NCR-S01", 1, "순자본비율 산정", "일별", (), "NCR-P08", "ncr_ratio", "당일",
         "기준일 당일. 최소한 일별로 산정한다", _GUIDE, "해설서",
         "금융투자업규정·시행세칙 본문에서는 일별 산정 조문을 찾지 못했다 (2026-12-02 대조)"),
        ("NCR-S02", 2, "자체검증 (2선)", "일별", ("NCR-S01",), "NCR-P10", "val_check", "없음",
         "결재 상신 전 (내부 절차)", "RYNTA 검증 두 층 (자체검증 2선)", "내부 기준", None),
        ("NCR-S03", 3, "독립검증 (3선) 게이트", "일별", ("NCR-S02",), "NCR-P12",
         "val_independent_request", "없음",
         "결재 상신 직전. 판정이 적합일 때만 진행한다 (fail-closed). 조건부는 결재 책임자의 "
         "조건부 승인 기록이 있어야 통과하는데 그 기록은 원장에 없어 통과로 보지 않는다",
         "RYNTA 검증 두 층 (상시 독립검증 3선)", "내부 기준", None),
        ("NCR-S04", 4, "월말 산출내역 업무보고서 제출 자료", "월별", ("NCR-S03",), "NCR-P09",
         "ncr_capital_item", "익월말", "월별 업무보고서를 다음 달 말일까지",
         "자본시장법 제33조④, 금융투자업규정 제3-66조③④", "현행 조문",
         "제출은 사람이 한다. 이 단계는 산출내역 자료가 준비됐는지만 판정한다. 월별 "
         "업무보고서 서식은 금융감독원장이 정한다"),
        ("NCR-S05", 5, "분기 서면보고 자료 (영업용순자본 - 총위험액)", "분기별", ("NCR-S03",),
         "NCR-P08", "ncr_ratio", "45일", "분기 말일부터 45일 이내",
         "자본시장법 제30조③, 시행령 제34조②", "현행 조문",
         "보고기간 종료일부터 3개월간 본점·지점·영업소 비치와 인터넷 홈페이지 공시 (같은 항)"),
        ("NCR-S06", 6, "분기 업무보고서 외부감사인 검토 요청 자료", "분기별", ("NCR-S04",),
         "NCR-P01", "ncr_exposure", "없음",
         "업무보고서에 순자본비율 검토보고서를 첨부한다. 반기별이 원칙이고 시행령 제35조②2 "
         "해당 회사는 분기별이다. 12개월간 업무보고서분은 사업연도 종료 후 90일 이내",
         "금융투자업규정 제3-66조⑦⑧, 자본시장법 시행령 제35조②2", "현행 조문",
         "검토보고서는 외부감사인이 작성한다. 이 단계는 검토 요청 자료 준비만 판정한다. "
         "제35조②2(자산총액 1천억원 이상이고 장외파생상품 또는 인수업 투자매매업) 해당 "
         "여부는 판정하지 않아 분기마다 둔다"),
        ("NCR-S07", 7, "순자본비율 100% 미만 보고 자료", "수시", ("NCR-S01",), "NCR-P08",
         "ncr_ratio", "당일", "100%에 미달한 때 지체 없이", "금융투자업규정 제3-26조④1",
         "현행 조문",
         "검증 게이트를 기다리지 않는다. 미달 보고는 지체할 수 없다. 100% 이상이 될 때까지 "
         "매달 다음 달 20일까지 비율을 보고한다 (같은 조 ⑤)"),
    )


def _month_end(d: _dt.date) -> _dt.date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _next_month_end(d: _dt.date) -> _dt.date:
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    return _dt.date(y, m, calendar.monthrange(y, m)[1])


def _roll(d: _dt.date) -> tuple[_dt.date, str]:
    """민법 제161조: 기간의 말일이 토요일·공휴일이면 그 익일로 만료한다. 익일도
    토요일·공휴일이면 다시 넘긴다. 공휴일 표가 없는 해는 토요일·일요일만 본다.
    (만료일, 비고)를 돌려준다. 넘기지 않았고 표도 있으면 비고는 빈 문자열이다."""
    raw, missing = d, set()
    while True:
        holidays = _KR_HOLIDAYS.get(d.year)
        if holidays is None:
            missing.add(d.year)
        if d.weekday() < 5 and d.isoformat() not in (holidays or ()):
            break
        d += _dt.timedelta(days=1)
    notes = []
    if d != raw:
        notes.append(f"역법상 기한은 {raw.isoformat()}({_WEEKDAYS[raw.weekday()]})이다. "
                     "토요일·공휴일이어서 민법 제161조로 넘겼다")
    if missing:
        years = "·".join(str(y) for y in sorted(missing))
        notes.append(f"{years}년 공휴일 표가 없어 토요일·일요일만 봤다")
    return d, ". ".join(notes)


def _evidence(table: str, tables: dict[str, pd.DataFrame]) -> tuple[int, bool]:
    df = tables.get(table)
    n = int(len(df)) if isinstance(df, pd.DataFrame) else 0
    if table == "val_independent_request":
        # 3선 게이트: 행이 있고 전부 '적합'. 조건부는 사람이 require() 에 넘기는 조건부
        # 승인 기록이 있어야 통과하는데 원장에는 그 기록이 없다
        # (ui_studio.governance.approval_hold_reasons 와 같은 판단).
        ok = (n > 0 and "status" in df.columns
              and bool((df["status"].astype(str) == "적합").all()))
        return n, ok
    return n, n > 0


def ncr_applies(institution_type: str | None, country: str | None) -> bool:
    """순자본비율 산정·보고 대상인가. 국내 금융투자업자(업권 '증권')만 해당한다."""
    from risk_lib.institutions import PRUDENTIAL_REGIME
    return PRUDENTIAL_REGIME.get(institution_type or "") == "NCR" and country == "KR"


def not_applicable_reason(institution_type: str | None, country: str | None) -> str:
    """대상이 아닌 이유. 일정 원장의 비고에 그대로 적는다."""
    from risk_lib.institutions import PRUDENTIAL_REGIME
    regime = PRUDENTIAL_REGIME.get(institution_type or "")
    if regime is None:
        return "기관 원장에 업권이 없어 순자본비율 대상 여부를 판정하지 못했다"
    if regime != "NCR":
        return (f"건전성 규제 체계가 {regime} 인 기관(업권 {institution_type})이다. "
                "순자본비율 산정·보고 대상이 아니다")
    if country != "KR":
        return "국내 금융투자업자가 아니다. 순자본비율 산정·보고 대상이 아니다"
    return ""


def schedule_for(tables: dict[str, pd.DataFrame], *, asof: str,
                 institution_type: str | None, country: str | None) -> pd.DataFrame:
    """기관 원장의 업권·국가로 대상 여부를 정해 일정을 만든다."""
    return build_schedule(
        tables, asof=asof, applies=ncr_applies(institution_type, country),
        not_applicable_reason=not_applicable_reason(institution_type, country))


def build_schedule(tables: dict[str, pd.DataFrame], *, asof: str, applies: bool,
                   not_applicable_reason: str = "") -> pd.DataFrame:
    """산정·보고 일정. 대상이 아닌 기관은 전 단계 '해당없음'이다.

    월별 단계는 기준일이 월말일 때, 분기별 단계는 분기 말일 때만 해당한다. 수시
    단계(100% 미만 보고)는 순자본비율이 100% 미만일 때만 해당한다. 해당없음인
    선행 단계는 막지 않는다.
    """
    d = _dt.date.fromisoformat(asof)
    month_end = d == _month_end(d)
    quarter_end = month_end and d.month in (3, 6, 9, 12)
    ratio = tables.get("ncr_ratio")
    below = (isinstance(ratio, pd.DataFrame) and len(ratio) > 0
             and bool((ratio["ncr"] < NCR_MIN).any()))
    status: dict[str, str] = {}
    rows = []
    for (sid, seq, task, freq, preds, prog, ev, due_kind, due_rule, cite, bstat,
         note) in _steps():
        n_ev, ev_done = _evidence(ev, tables)
        basis, due, blocked = None, None, []
        if not applies:
            st, note = "해당없음", not_applicable_reason or note
        elif freq == "월별" and not month_end:
            st, note = "해당없음", "기준일이 월말이 아니다"
        elif freq == "분기별" and not quarter_end:
            st, note = "해당없음", "기준일이 분기 말일이 아니다"
        elif freq == "수시" and not below:
            st = "해당없음"
            note = ("순자본비율 원장이 없다" if not isinstance(ratio, pd.DataFrame)
                    or ratio.empty else "순자본비율 100% 이상이다. 보고 사유가 없다")
        else:
            basis = asof
            due = asof if due_kind == "당일" else None
            raw = {"익월말": _next_month_end(d),
                   "45일": d + _dt.timedelta(days=45)}.get(due_kind)
            if raw is not None:
                rolled, why = _roll(raw)
                due = rolled.isoformat()
                note = ". ".join(x for x in (note, why) if x) or None
            blocked = [p for p in preds if status.get(p) == "미완료"]
            st = "완료" if ev_done and not blocked else "미완료"
        status[sid] = st
        rows.append({
            "asof": asof, "schedule_id": sid, "sequence": seq, "task": task,
            "frequency": freq, "basis_date": basis, "due_date": due,
            "due_rule": due_rule, "predecessors": ", ".join(preds),
            "program_id": prog, "evidence_table": ev, "evidence_rows": n_ev,
            "status": st, "blocked_by": ", ".join(blocked), "citation": cite,
            "basis_status": bstat, "note": note})
    return _typed(pd.DataFrame(rows), NCR_CALC_SCHEDULE)
