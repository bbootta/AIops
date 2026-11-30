"""기후 공시: 제도 일정, 적용 판정, 공시 사실값 추적 (요건 CLR-13-01, CLR-13-03).

금융배출량 산정 결과(`risk_lib.climate_financed`)를 공시 요구와 잇는 원장 4장을 낸다.

1. 제도 일정(`disc_climate_calendar`): 공시 제도, 공시 기준, 산정 방법론, 산정 인프라의
   일정. 발표 기관의 원문으로 확인한 값이며 확인일과 그날의 상태를 함께 싣는다.
2. 관할권 비교(`disc_climate_jurisdiction`): 주요 관할권의 의무 공시 시작 시기와
   Scope 3 처리. 원문을 열람하지 못한 행은 '미확인'으로 적는다.
3. 적용 판정(`disc_climate_applicability`): 금융위원회 최종안의 단계별 기준에 기관을
   대어 본 결과와 최초 공시 연도, Scope 3 (금융배출량 포함) 최초 공시 연도.
4. 공시 사실값(`disc_climate_fact`): 공시 요구 항목마다 값이 어느 원장의 어느 행에서
   오는지를 적는다. 값을 여기서 다시 계산하지 않고 금융배출량 요약 원장에서 읽는다.

판정의 한계

- 국내 일정은 자본시장법 개정이 전제다. 개정 전에는 확정된 의무가 아니므로 모든
  단계에 법적 상태를 적는다. 일정과 기준은 `risk_lib.references` 한 곳에 있다.
- 적용 기준은 코스피 상장사의 연결자산총액이다. 이 저장소에는 상장 여부와
  연결자산총액이 없다. 기관이 넣지 않으면 상장 여부는 '미설정', 규모는 대출잔액 합계
  대용값으로 적고 판정을 보류한다. 대상 여부의 확정은 사람이 한다.
- 공시 사실값은 합성 차주 자료로 낸 시범 산출값이다. 공시 수치의 확정과 방법론
  서술, 산업분류체계의 선택은 기관이 한다.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from risk_lib.alm.params import EVIDENCE_STATUS
from risk_lib.climate_financed import (
    DIM_ASSET, DIM_INDUSTRY, FinancedEmissionsResult, _conform)
from risk_lib.datamodel.spec import ColumnSpec as C, TableSpec
from risk_lib.references import (
    CLIMATE_DISCLOSURE_PHASES, CLIMATE_FACTS_CHECKED_ON, CLIMATE_SCOPE3_RELIEF_YEARS)

__all__ = [
    "DisclosureParams", "DEFAULT_PARAMS", "ClimateDisclosureResult",
    "calendar_frame", "jurisdiction_frame", "applicability_frame", "fact_frame",
    "run_climate_disclosure", "SPECS",
]

_EV_SOURCE, _EV_UNSEEN = "원문확인", "미확인"
assert {_EV_SOURCE, _EV_UNSEEN} <= set(EVIDENCE_STATUS)

# ---------------------------------------------------------------- 제도 일정
ST_DONE, ST_FIXED, ST_PLANNED, ST_LAW = "완료", "확정", "예정", "법 개정 전제"
CALENDAR_STATUS = (ST_DONE, ST_FIXED, ST_PLANNED, ST_LAW)

TP_RULE, TP_STANDARD, TP_METHOD, TP_INFRA = "공시 제도", "공시 기준", "산정 방법론", "산정 인프라"
TP_PRUDENTIAL, TP_SCENARIO, TP_TRANSITION = "건전성 공시", "기후 시나리오", "전환금융"
TOPICS = (TP_RULE, TP_STANDARD, TP_METHOD, TP_INFRA, TP_PRUDENTIAL, TP_SCENARIO,
          TP_TRANSITION)

_FSC, _ISSB, _GHG = "금융위원회", "국제지속가능성기준위원회 (ISSB)", "GHG Protocol"
_KCIS = "신용정보원"

# (시점, 연도, 구분, 내용, 기관, 확인일 현재 상태, 비고)
_CALENDAR: tuple[tuple[str, int, str, str, str, str, str | None], ...] = (
    ("2025-06-13", 2025, TP_PRUDENTIAL, "기후 관련 금융리스크 자율 공시 프레임워크 발표",
     "바젤은행감독위원회 (BCBS)", ST_DONE, "도입 여부는 각 관할권이 정한다"),
    ("2025-12-11", 2025, TP_STANDARD, "IFRS S2 개정 공표", _ISSB, ST_DONE,
     "카테고리 15 의 측정과 공시를 금융배출량으로 한정할 수 있게 했다"),
    ("2025년 12월", 2025, TP_METHOD, "금융배출량 기준 Part A 제3판 발간",
     "탄소회계금융협의체 (PCAF)", ST_DONE, "물가 보정과 전년 대비 변동 요인 분석을 권고한다"),
    ("2026-02-26", 2026, TP_STANDARD, "한국 지속가능성 공시기준 제1호와 제2호 의결",
     "한국회계기준원", ST_DONE, None),
    ("2026년 2월", 2026, TP_INFRA, "금융배출량 플랫폼 개통 (대출 기준)", _KCIS, ST_DONE, None),
    ("2026-07-08", 2026, TP_RULE, "지속가능성 공시 제도화 방안 최종안 발표", _FSC, ST_DONE,
     None),
    ("2026-07-29", 2026, TP_METHOD, "표준 개발 계획 2.0판 공표", _GHG, ST_DONE, None),
    ("2026-11-25", 2026, TP_TRANSITION, "전환금융 모범규준 최종안 발표", _FSC, ST_DONE, None),
    ("2026년 말", 2026, TP_SCENARIO, "차기 장기 시나리오 공표", "녹색금융협의체 (NGFS)",
     ST_PLANNED, "확인일 현재 공표 공지를 확인하지 못했다"),
    ("2027-01-01", 2027, TP_STANDARD, "IFRS S2 개정 시행", _ISSB, ST_FIXED,
     "이날 이후 시작하는 보고기간부터 적용한다"),
    ("2027년 중", 2027, TP_INFRA, "금융배출량 플랫폼 정식서비스 개시", _KCIS, ST_PLANNED, None),
    ("2027년 2분기", 2027, TP_METHOD, "Corporate Standard 3.0 공개 초안", _GHG, ST_PLANNED,
     None),
    ("2028년", 2028, TP_RULE, "국내 기후 공시 시작 (연결자산 10조원 이상, 2027 회계연도분)",
     _FSC, ST_LAW, None),
    ("2028년 4분기", 2028, TP_METHOD, "Corporate Standard 3.0 최종본", _GHG, ST_PLANNED, None),
    ("2029년", 2029, TP_RULE, "공시 대상 확대 (연결자산 5조원 이상)", _FSC, ST_LAW, None),
    ("2030년", 2030, TP_RULE, "제3자 인증 의무화, 연결자산 2조원 이상으로의 확대 검토", _FSC,
     ST_LAW, None),
    ("2031년", 2031, TP_RULE, "Scope 3 공시 시작 (연결자산 10조원 이상, 금융배출량 포함)",
     _FSC, ST_LAW, None),
)


def calendar_frame() -> pd.DataFrame:
    return _conform([
        {"seq": i, "event_when": when, "event_year": str(year), "topic": topic, "event": event,
         "body": body, "status": status, "note": note, "evidence_status": _EV_SOURCE,
         "checked_on": CLIMATE_FACTS_CHECKED_ON}
        for i, (when, year, topic, event, body, status, note) in enumerate(_CALENDAR, 1)],
        CALENDAR)


# ---------------------------------------------------------------- 관할권 비교
_NOT_FOUND = "이번 조사에서 확인하지 못했다"
_SUMMARY_ONLY = "검색 요약으로만 확인했고 원문을 열람하지 못했다"

# (관할권, 의무 공시의 시작, Scope 3, 근거 상태, 비고)
_JURISDICTIONS: tuple[tuple[str, str, str | None, str, str | None], ...] = (
    ("한국", "2028년 (2027 회계연도), 연결자산 10조원 이상 코스피 상장사",
     "3년 유예, 2031년부터", _EV_SOURCE,
     "자본시장법 개정이 전제이며 개정안은 국회 정무위원회에 계류 중이다"),
    ("일본", "2027년 3월 결산기, 시가총액 3조 엔 이상 프라임 시장 상장사", _NOT_FOUND,
     _EV_SOURCE, "1조~3조 엔은 2028년 3월, 5천억~1조 엔은 2029년 3월 결산기부터 적용한다"),
    ("싱가포르", "2025 회계연도, 전 상장사의 Scope 1 과 2",
     "STI 구성 종목은 2026 회계연도부터, 그 밖의 상장사는 자율", _EV_SOURCE, None),
    ("유럽연합", "옴니버스 I 로 대상 축소, 개정 대상은 2027 회계연도부터 적용", _NOT_FOUND,
     _EV_UNSEEN, _SUMMARY_ONLY),
    ("미국 (연방)", "증권거래위원회가 2026-05-29 기후 공시 규칙의 전부 폐지를 제안", None,
     _EV_SOURCE, "최종 폐지 여부는 확인일 현재 확인되지 않는다"),
    ("미국 (캘리포니아)", "Scope 1 과 2 의 최초 보고 기한 2026-11-10",
     "2027년 주기부터 제한적으로 도입하는 방안", _EV_UNSEEN, _SUMMARY_ONLY),
)


def jurisdiction_frame() -> pd.DataFrame:
    return _conform([
        {"jurisdiction": j, "mandatory_start": start, "scope3": s3, "evidence_status": ev,
         "note": note, "checked_on": CLIMATE_FACTS_CHECKED_ON}
        for j, start, s3, ev, note in _JURISDICTIONS], JURISDICTION)


# ---------------------------------------------------------------- 적용 판정
STANDARD = "한국 지속가능성 공시기준 제2호 (2026-02-26 의결)"
LEGAL_PENDING = "법 개정 전제"
LEGAL_REVIEW = "법 개정 전제 (확대 여부 검토 중)"
LEGAL_STATUS = (LEGAL_PENDING, LEGAL_REVIEW)

LISTING_UNSET = "미설정"
LISTING_KOSPI = "코스피 상장"
LISTING_OTHER = "코스피 상장사 아님"
LISTINGS = (LISTING_UNSET, LISTING_KOSPI, LISTING_OTHER)

SIZE_PROXY = "대출잔액 합계 (대용값)"
SIZE_INPUT = "연결자산총액 (기관 입력)"
SIZE_BASES = (SIZE_PROXY, SIZE_INPUT)

DET_FOREIGN = "공시 대상 아님 (국외 기관)"
DET_BELOW = "규모 기준 미달"
DET_EARLIER = "앞 단계에서 판정"
DET_HOLD = "판정 보류 (상장 여부 미설정)"
DET_IN = "공시 대상"
DET_IN_REVIEW = "공시 대상 (확대 여부 검토 중)"
DET_OUT = "공시 대상 아님 (코스피 상장사 아님)"
DETERMINATIONS = (DET_FOREIGN, DET_BELOW, DET_EARLIER, DET_HOLD, DET_IN, DET_IN_REVIEW,
                  DET_OUT)


@dataclass(frozen=True)
class DisclosureParams:
    """기관이 넣는 값. 비어 있으면 미설정으로 적고 판정을 보류한다."""
    listing: str | None = None                  # LISTING_KOSPI 또는 LISTING_OTHER
    consolidated_assets: float | None = None    # 연결자산총액 (KRW)

    def __post_init__(self):
        if self.listing is not None and self.listing not in (LISTING_KOSPI, LISTING_OTHER):
            raise ValueError(f"알 수 없는 상장 구분: {self.listing}")


DEFAULT_PARAMS = DisclosureParams()


def is_domestic(institution_code: str | None) -> bool:
    """기관코드의 앞 두 글자가 관할권이다. 비어 있으면 국내 표본으로 본다."""
    return (institution_code or "KR")[:2].upper() == "KR"


def applicability_frame(*, size: float, size_basis: str, domestic: bool,
                        listing: str | None = None) -> pd.DataFrame:
    """단계별 기준에 기관의 규모를 대어 본다.

    기관이 속하는 단계는 규모 기준을 넘는 첫 단계다. 그 단계 한 행에만 판정이
    붙고, 앞 단계는 '규모 기준 미달', 뒤 단계는 '앞 단계에서 판정'이다.
    """
    met = [float(size) >= thr for _p, thr, _y, _c in CLIMATE_DISCLOSURE_PHASES]
    cohort = next((i for i, m in enumerate(met) if m), None)
    rows = []
    for i, (phase, thr, year, confirmed) in enumerate(CLIMATE_DISCLOSURE_PHASES):
        if not domestic:
            det = DET_FOREIGN
        elif cohort is None or i < cohort:
            det = DET_BELOW
        elif i > cohort:
            det = DET_EARLIER
        elif listing is None:
            det = DET_HOLD
        elif listing == LISTING_KOSPI:
            det = DET_IN if confirmed else DET_IN_REVIEW
        else:
            det = DET_OUT
        rows.append({
            "phase": int(phase), "asset_threshold": float(thr),
            "first_disclosure_year": str(year), "first_fiscal_year": str(year - 1),
            "scope3_disclosure_year": str(year + CLIMATE_SCOPE3_RELIEF_YEARS),
            "scope3_fiscal_year": str(year + CLIMATE_SCOPE3_RELIEF_YEARS - 1),
            "legal_status": LEGAL_PENDING if confirmed else LEGAL_REVIEW,
            "standard_version": STANDARD,
            "size_amount": float(size), "size_basis": size_basis, "size_met": bool(met[i]),
            "is_cohort": bool(domestic and cohort == i),
            "listing_status": listing or LISTING_UNSET, "determination": det})
    return _conform(rows, APPLICABILITY)


# ---------------------------------------------------------------- 공시 사실값
FACT_PILOT, FACT_PARTIAL, FACT_UNMEASURED = "시범 산출", "부분 산출", "미산출"
FACT_NARRATIVE, FACT_DECISION = "서술 필요", "기관 결정 필요"
FACT_STATUS = (FACT_PILOT, FACT_PARTIAL, FACT_UNMEASURED, FACT_NARRATIVE, FACT_DECISION)

_KSSB = "한국 지속가능성 공시기준 제2호"
_BCBS = "BCBS 자율 공시 프레임워크"
_B62 = "문단 B62"
SRC_SUMMARY, SRC_BREAKDOWN, SRC_PARAM = "clm_fe_summary", "clm_fe_breakdown", "clm_fe_param"

# (ID, 기준, 조항, 요구 항목, 원천 원장, 원천 키, 상태, 비고)
_FACTS: tuple[tuple[str, str, str, str, str | None, str | None, str, str | None], ...] = (
    ("B62-FE-S1", _KSSB, _B62, "절대 총 금융배출량 Scope 1", SRC_SUMMARY, "FE_S1",
     FACT_PILOT, None),
    ("B62-FE-S2", _KSSB, _B62, "절대 총 금융배출량 Scope 2", SRC_SUMMARY, "FE_S2",
     FACT_PILOT, None),
    ("B62-FE-S3", _KSSB, _B62, "절대 총 금융배출량 Scope 3", SRC_SUMMARY, "FE_S3",
     FACT_PILOT, None),
    ("B62-EXPOSURE", _KSSB, _B62, "총익스포저", SRC_SUMMARY, "EXP_TOTAL", FACT_PILOT,
     "대출잔액 합계다. 미사용 약정은 들어 있지 않다"),
    ("B62-COVERAGE", _KSSB, _B62, "금융배출량 계산에 포함된 익스포저의 비율", SRC_SUMMARY,
     "COV_TOTAL", FACT_PILOT, None),
    ("B62-BY-INDUSTRY", _KSSB, _B62, "산업별 금융배출량과 익스포저", SRC_BREAKDOWN,
     DIM_INDUSTRY, FACT_PILOT, "이 저장소의 세부 업종 기준이다. 기관이 고른 분류체계로 바꾼다"),
    ("B62-BY-ASSET", _KSSB, _B62, "자산군별 금융배출량과 익스포저", SRC_BREAKDOWN, DIM_ASSET,
     FACT_PARTIAL, "기업대출만 산출한다. 그 밖의 자산군은 미산출이다"),
    ("B62-METHOD", _KSSB, _B62, "금융배출량 산정 방법론", SRC_PARAM, None, FACT_NARRATIVE,
     "서술은 사람이 쓴다. 기준의 판, 품질 점수, 통제 가정은 설정 수치 원장에 있다"),
    ("B62A-CLASS", _KSSB, "문단 B62A, B63A", "산업분류체계의 선택과 선택 근거", None, None,
     FACT_DECISION, "기관이 정할 사항이다"),
    ("CRFR1-SECTOR", _BCBS, "서식 CRFR1",
     "18개 TCFD 부문별 익스포저와 금융배출량 (Scope 1+2+3 합계와 Scope 3 별도)", None, None,
     FACT_UNMEASURED, "부문 대응표가 없다. 국내 도입 여부는 확인하지 못했다"),
)


def fact_frame(summary: pd.DataFrame, asof: str = "") -> pd.DataFrame:
    """공시 요구 항목과 원천 원장의 대응. 수치는 금융배출량 요약 원장에서 읽는다."""
    by_id = summary.set_index("metric_id")
    rows = []
    for fid, std, para, req, table, key, status, note in _FACTS:
        value = unit = None
        if table == SRC_SUMMARY:
            value, unit = by_id.at[key, "value"], by_id.at[key, "unit"]
        rows.append({"fact_id": fid, "standard": std, "paragraph": para, "requirement": req,
                     "value": value, "unit": unit, "source_table": table, "source_key": key,
                     "status": status, "note": note, "asof": asof or None})
    return _conform(rows, FACT)


# ---------------------------------------------------------------- 실행
@dataclass
class ClimateDisclosureResult:
    frames: dict[str, pd.DataFrame]
    params: DisclosureParams
    asof: str = ""

    def tables(self) -> dict[str, pd.DataFrame]:
        return dict(self.frames)


def run_climate_disclosure(financed: FinancedEmissionsResult, *, asof: str = "",
                           institution_code: str | None = None,
                           params: DisclosureParams = DEFAULT_PARAMS
                           ) -> ClimateDisclosureResult:
    """기후 공시 원장 4장을 낸다. 금융배출량 결과를 읽기만 하고 바꾸지 않는다."""
    if params.consolidated_assets is not None:
        size, basis = float(params.consolidated_assets), SIZE_INPUT
    else:
        size, basis = float(financed.summary["EXP_TOTAL"]), SIZE_PROXY
    frames = {
        "disc_climate_calendar": calendar_frame(),
        "disc_climate_jurisdiction": jurisdiction_frame(),
        "disc_climate_applicability": applicability_frame(
            size=size, size_basis=basis, domestic=is_domestic(institution_code),
            listing=params.listing),
        "disc_climate_fact": fact_frame(financed.frames[SRC_SUMMARY], asof=str(asof)),
    }
    return ClimateDisclosureResult(frames=frames, params=params, asof=str(asof))


# ---------------------------------------------------------------- 원장 스펙
_P = "PRD-CLR"

CALENDAR = TableSpec(
    name="disc_climate_calendar", korean="기후 공시 제도 일정", product=_P,
    grain="일정 1건당 1행",
    columns=(
        C("seq", "int", "순번", nullable=False, min_value=1),
        C("event_when", "string", "시점", nullable=False,
          note="발표 기관이 밝힌 단위 그대로다. 날짜, 월, 분기, 연도가 섞여 있다"),
        C("event_year", "string", "연도", nullable=False,
          note="연도는 계산에 쓰지 않는 이름표라 문자열로 둔다"),
        C("topic", "string", "구분", nullable=False, allowed=TOPICS),
        C("event", "text", "내용", nullable=False),
        C("body", "string", "발표 기관", nullable=False),
        C("status", "string", "확인일 현재 상태", nullable=False, allowed=CALENDAR_STATUS,
          note="법 개정 전제는 자본시장법 개정안이 통과해야 확정되는 일정이다"),
        C("note", "text", "비고", nullable=True),
        C("evidence_status", "string", "근거 상태", nullable=False, allowed=EVIDENCE_STATUS),
        C("checked_on", "date", "확인일", nullable=False),
    ),
    primary_key=("seq",),
    note="발표 기관의 원문으로 확인한 일정이다. 확인일 이후의 변동은 반영돼 있지 않으므로 "
         "대외에 쓰기 전에 다시 확인한다.",
)

JURISDICTION = TableSpec(
    name="disc_climate_jurisdiction", korean="기후 공시 관할권 비교", product=_P,
    grain="관할권 1개당 1행",
    columns=(
        C("jurisdiction", "string", "관할권", nullable=False),
        C("mandatory_start", "text", "의무 공시의 시작", nullable=False),
        C("scope3", "text", "Scope 3", nullable=True),
        C("evidence_status", "string", "근거 상태", nullable=False, allowed=EVIDENCE_STATUS,
          note="미확인은 원문을 열람하지 못한 행이다"),
        C("note", "text", "비고", nullable=True),
        C("checked_on", "date", "확인일", nullable=False),
    ),
    primary_key=("jurisdiction",),
    note="원문을 열람한 행과 열람하지 못한 행을 근거 상태로 나눈다.",
)

APPLICABILITY = TableSpec(
    name="disc_climate_applicability", korean="기후 공시 적용 판정", product=_P,
    grain="적용 단계 1개당 1행",
    columns=(
        C("phase", "int", "적용 단계", nullable=False, min_value=1),
        C("asset_threshold", "float", "연결자산총액 기준", nullable=False, min_value=0,
          unit="KRW"),
        C("first_disclosure_year", "string", "최초 공시 연도", nullable=False),
        C("first_fiscal_year", "string", "최초 공시 대상 회계연도", nullable=False),
        C("scope3_disclosure_year", "string", "Scope 3 최초 공시 연도", nullable=False,
          note="금융배출량이 여기 든다. 공시 대상별 유예 기간을 더한 연도다"),
        C("scope3_fiscal_year", "string", "Scope 3 최초 공시 대상 회계연도", nullable=False),
        C("legal_status", "string", "법적 상태", nullable=False, allowed=LEGAL_STATUS),
        C("standard_version", "string", "적용 공시기준", nullable=False),
        C("size_amount", "float", "기관 규모", nullable=False, min_value=0, unit="KRW"),
        C("size_basis", "string", "규모 근거", nullable=False, allowed=SIZE_BASES,
          note="대용값은 연결자산총액이 아니다. 기관이 연결자산총액을 넣으면 그 값을 쓴다"),
        C("size_met", "bool", "규모 기준 충족", nullable=False),
        C("is_cohort", "bool", "해당 단계", nullable=False,
          note="규모 기준을 넘는 첫 단계가 기관이 속하는 단계다"),
        C("listing_status", "string", "상장 구분", nullable=False, allowed=LISTINGS),
        C("determination", "string", "판정", nullable=False, allowed=DETERMINATIONS),
    ),
    primary_key=("phase",),
    note="금융위원회 최종안(2026-07-08)의 단계별 기준이다. 자본시장법 개정 전에는 확정된 "
         "의무가 아니다. 대상 여부의 확정은 사람이 한다.",
)

FACT = TableSpec(
    name="disc_climate_fact", korean="기후 공시 사실값과 근거", product=_P,
    grain="공시 요구 항목 1개당 1행",
    columns=(
        C("fact_id", "string", "항목 ID", nullable=False),
        C("standard", "string", "공시 기준", nullable=False),
        C("paragraph", "string", "조항", nullable=False),
        C("requirement", "text", "요구 항목", nullable=False),
        C("value", "float", "값", nullable=True, unit="가변",
          note="단위는 같은 행의 unit 열에 있다. 수치가 없는 항목은 비어 있다"),
        C("unit", "string", "단위", nullable=True),
        C("source_table", "string", "원천 원장", nullable=True),
        C("source_key", "string", "원천 키", nullable=True,
          note="요약 원장은 지표 ID, 구성 원장은 구분 축이다"),
        C("status", "string", "상태", nullable=False, allowed=FACT_STATUS),
        C("note", "text", "비고", nullable=True),
        C("asof", "date", "기준일", nullable=True),
    ),
    primary_key=("fact_id",),
    note="값은 합성 차주 자료로 낸 시범 산출값이며 금융배출량 요약 원장에서 읽는다. "
         "한국 공시기준 제2호는 최초 적용 후 3년간 금융배출량 추가 정보의 미공시를 허용한다 "
         "(문단 C4).",
)

SPECS: tuple[TableSpec, ...] = (CALENDAR, JURISDICTION, APPLICABILITY, FACT)
