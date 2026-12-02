"""순자본비율(NCR) 독립 재계산: 적합성검증 팀에이전트(3선).

리스크관리 팀에이전트(2선)가 낸 NCR 산출 두 갈래를 검증한다.

* 익스포져 원장 경로 (RUN-20260930-NCRX-KR_SEC_KK): 공시 재무상태표와 업무보고서 표로 만든
  원장 행에 위험값을 적용해 시장위험액·신용위험액을 낸다.
* 공시 서식 경로 (RUN-20260930-NCR-KK): 공시 서식 항목 금액을 다시 더한다.

독립성
------
2선 계산 코드(risk_lib 패키지)를 import 하지 않고 읽지도 않는다.
tests/test_ncr_recalc.py 가 AST 의 import 문과 실행 뒤 sys.modules 두 가지로 강제한다.
규정 값은 「금융투자업자의 NCR 산정기준 해설」(2018.1) 에 실린 금융투자업규정
제3-6조·제3-10조~제3-23조, 같은 규정 시행세칙 별표 4·별표 5, 자본시장법 시행령 별표 1 을
3선이 직접 옮겨 적었다 (상수마다 조·표 번호를 주석으로 단다). 2선 원장 JSON 은 데이터로만
읽고, 원장의 위험값(rv)과 역산 파라미터는 재수행 층(A)에서만 쓴다.

규정 판의 한계: 2018.1 판이다. 그 뒤의 개정(시행령 별표 1 인가업무 단위 최저자기자본,
신탁계정대여금, 별표 5 의 일부 위험값과 면제 조항)은 반영하지 못한다. 판 차이로 보이는
불일치는 VINTAGE 로 표시하고 오류로 단정하지 않는다.

세 층
-----
A 재수행: 2선 원장의 rv·params 를 그대로 받아 3선 코드로 집계한다. 같은 입력과 같은
  가정을 쓰므로 독립 산정에 해당하지 않으며, 2선 산술의 구현 오류만 잡는다.
B 독립: 원장의 사실(금액·계정·상대방·통화·지분율)만 받고 위험값은 3선 규정표가 정한다.
  행이 인용한 규칙을 규정표에서 다시 찾고, 3선이 분류에 동의하지 않는 행은 THIRD_LINE 에
  사유와 근거를 적어 바꾼다. 역산 파라미터는 독립 입력으로 쓰지 않는다: 규정 기본값이
  있으면 그 값, 없으면 원장 사실만으로 정해지는 값(미공시 포지션 0), 그것도 없으면 문서화된
  보수 대용치를 쓰고 PROXY 로 표시한다. 공시값을 그대로 받을 수밖에 없는 항목(운영위험액의
  영업이익 기준 금액, 금리위험액, 가산항목, 법정자본금)은 PASS_THROUGH 로 표시한다.
C 공시 서식: 공시 서식 항목 금액으로 영업용순자본·총위험액·NCR·레버리지를 다시 내고
  서식 안의 합계 산술을 점검한다.

일치 판정의 허용오차
-------------------
금액은 절대 1원(원 단위 반올림), 비율은 상대 1e-9. 그보다 큰 차이는 원인 설명이 필요한
불일치다. tools.ivr_response 는 불일치마다 그 대상을 겨냥한 중부적합 지적을 요구하고,
이 모듈의 check-response 는 응답의 recalc_matches 가 이 모듈의 재계산 판정과 같은지 대조한다.

사용:
    python -m tools.ncr_recalc self-test
    python -m tools.ncr_recalc exposure --ledger L.json --disclosure D.json --request R.json
        [--out report.json] [--matches-out matches.json]
    python -m tools.ncr_recalc form --disclosure D.json --request R.json [--prior P.json]
        [--ledger L.json] [--out report.json] [--matches-out matches.json]
    python -m tools.ncr_recalc check-response --request R.json --response S.json
        --disclosure D.json [--ledger L.json]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

F = Fraction
REGULATION_SOURCE = "「금융투자업자의 NCR 산정기준 해설」(2018.1)"

#: 일치 판정 허용오차. 금액은 원 단위 반올림 1원, 비율은 부동소수 표현 오차만 허용한다.
AMOUNT_TOL_WON = F(1)
RATIO_REL_TOL = F(1, 10**9)
RATIO_KEYS = ("ncr", "ncr_leverage_ratio")

#: 요청의 재계산 대상 키 → 이 모듈의 값 이름
TARGET_FIELDS = {
    "ncr": "ncr",
    "ncr_net_operating_capital": "noc",
    "ncr_total_risk": "total_risk",
    "ncr_required_capital": "required_capital",
    "ncr_leverage_ratio": "leverage",
    "ncr_market_risk": "market_risk",
    "ncr_credit_risk": "credit_risk",
    "ncr_operational_risk": "operational_risk",
}


class NcrRecalcError(ValueError):
    """입력 계약 위반, 또는 3선 규정표에 없는 규칙. 조용히 0 으로 두지 않는다."""


def _f(x: Any, label: str = "값") -> Fraction:
    """수치를 유리수로. float 는 10진 표기 그대로 옮겨 2선의 원장 값을 정확히 보존한다."""
    if isinstance(x, Fraction):
        return x
    if isinstance(x, bool) or x is None:
        raise NcrRecalcError(f"{label} 가 수치가 아니다 ({x!r})")
    if isinstance(x, float) and not math.isfinite(x):
        raise NcrRecalcError(f"{label} 가 유한하지 않다")
    try:
        return Fraction(str(x))
    except (ValueError, ZeroDivisionError) as exc:
        raise NcrRecalcError(f"{label} = {x!r}") from exc


def round_half_up(v: Fraction, digits: int = 0) -> Fraction:
    """공시 표기(소수 자릿수)와 비교할 때만 쓴다. 중간값은 반올림하지 않는다."""
    scale = F(10) ** digits
    x = v * scale
    r = math.floor(x + F(1, 2)) if x >= 0 else -math.floor(-x + F(1, 2))
    return F(r) / scale


# ============================================================ 3선 규정표 (2018.1 해설서 수록본)
# 별표5 제1장 제1절 <표1> 시장성 있는 주식 등의 개별위험값: {유동성·분산도 충족 여부: 값}
EQUITY_SPECIFIC = {
    "유가·해외적격": {True: F("0.04"), False: F("0.08")},
    "코스닥": {True: F("0.06"), False: F("0.12")},
    "지수·ETF": {True: F("0.01"), False: F("0.04")},
}
EQUITY_OTHER_MARKETABLE = F("0.12")   # <표1> 기타 시장성 있는 주식 (프리보드, 비상장 공모주식 등)
EQUITY_GENERAL = F("0.08")            # <표1> 일반위험값, 별표5 3 (시장별 순포지션 × 8%)
# <표1> 시장성 없는 주식 등 (일반위험값 칸이 비어 있다)
NON_MARKETABLE = {
    "투자목적": F("0.20"),
    "투자목적:차감제외자회사": F("0.12"),   # *** 제3-14조 제5호 단서의 자회사 출자지분
    "투자목적:조합": F("0.16"),             # *** 창업투자회사·창업투자조합·한국벤처투자조합·신기술사업투자조합 출자
    "매각제한": F("0.20"),
    "관계기관출자:공공기관": F("0.08"),     # * 한국거래소·한국예탁결제원·한국증권금융·증권전산·한국자금중개
    "관계기관출자:기타": F("0.12"),
}
# 별표5 6 <표3> 주식 집중위험액: (구간 하한 %, 구간 상한 %, 초과분 개별위험액 가산율), 누적 적용
CONCENTRATION_BANDS = ((F(5), F(15), F(1, 2)), (F(15), F(25), F(1)), (F(25), F(100), F(2)))
# 별표5 6.다 비상장주식 소액 면제 min(영업용순자본 0.5%, 10억원). 보유총액이 영업용순자본 5% 를
# 넘으면 모든 비상장주식에 집중위험액을 산정한다.
UNLISTED_EXEMPT_NOC_SHARE = F("0.005")
UNLISTED_EXEMPT_CAP = F(1_000_000_000)
UNLISTED_TOTAL_TRIGGER = F("0.05")
FX_RV = F("0.08")                     # 별표5 13.다 (통화별 순포지션, 순매입·순매도 합계 중 큰 금액)
FUND_TRUST_DEPOSIT_RV = F("0.005")    # 별표5 14.바 신탁방식 투자자예탁금 별도예치금
FUND_UNDECOMPOSABLE_RV = F("0.24")    # 별표5 14.마 편입한도 파악 곤란·환매 3개월 이후
FUND_SOLD_RV = {"시가평가": F("0.002"), "비시가평가": F("0.004")}   # 별표5 15 <표10>
# 별표5 20 <표13> 거래상대방별 위험값
GRADES = ("AAA~AA-", "A+~A-", "BBB+~BBB-", "BB+~B-", "B-미만", "무등급")


def _grade_row(*values: str) -> dict[str, Fraction]:
    return {g: F(v) for g, v in zip(GRADES, values)}


COUNTERPARTY_RV: dict[str, dict[str, Fraction]] = {
    "정부": {"-": F(0)},
    "외국정부": _grade_row("0", "0.01", "0.01", "0.04", "0.08", "0.08"),
    "적격금융기관": _grade_row("0.008", "0.012", "0.02", "0.06", "0.12", "0.06"),
    # * 한국거래소·한국예탁결제원·한국증권금융은 등급이 없으면 2.0%
    "증권관계기관": _grade_row("0.008", "0.012", "0.02", "0.06", "0.12", "0.02"),
    "일반법인": _grade_row("0.016", "0.04", "0.08", "0.12", "0.24", "0.12"),
    "해외현지법인·역외금융회사": _grade_row("0.024", "0.04", "0.08", "0.16", "0.32", "0.16"),
    "개인": {"-": F("0.08")},
}
DEFAULTED_RV = F("0.32")              # <표13> 공통 원리금정지
OTHER_ASSET_RV = F("0.32")            # 별표5 28 그 밖의 자산 (차감하지 않고 다른 위험액 대상도 아닌 자산)
# 별표5 35 결제기일 경과채권 가산: (경과일 상한, 가산 위험값). 60일 초과는 자기자본 차감.
OVERDUE_ADDON = ((15, F("0.16")), (30, F("0.32")), (60, F("0.48")))
CREDIT_EXTENSION_HAIRCUT = F("0.5")   # 별표5 22.마 [신용공여 금액 - 담보평가금액 × 50%] × 위험값
# 시행세칙 별표4 적격금융기관 (분류 판단의 근거로 보고서에 싣는다)
QUALIFIED_FI = (
    "국내은행", "투자매매업자·투자중개업자 (겸영 제외)", "보험회사",
    "종합금융회사 (적기시정조치 건전성 기준 충족)", "농협·수협·우체국",
    "한국거래소·한국예탁결제원·한국증권금융", "한국은행·예금보험공사·자산관리공사",
    "외국의 은행·금융투자업자·보험회사로서 신용등급 A- 이상 (해외 등급 기준, Q&A 17)",
)
REQUIRED_CAPITAL_FACTOR = F("0.7")    # 제3-6조 2호, 해설서 제4편: 인가업무 단위 최저자기자본 합 × 70%
OP_FLOOR_FACTOR = F("0.1")            # 제3-23조①2: 법정최소자기자본 × 10%
# 시행령 별표 1 (해설서 <참고 6> 수록본, 원). 이후 개정은 반영하지 못한다 (VINTAGE).
MIN_CAPITAL_2018 = {"1-1-1": F(50_000_000_000), "2-1-1": F(3_000_000_000)}

MARKET_ITEMS = ("주식위험액", "금리위험액", "외환위험액", "집합투자증권등위험액")
CREDIT_ITEMS = ("예금, 예치금, 콜론", "환매조건부채권 매도 및 매수", "대고객 신용공여",
                "대여금, 미수금, 미수수익, 기타의 금전채권 등", "기타")
RISK_TREATMENTS = ("주식위험액", "집합투자증권등위험액", "신용", "금리위험액")


def regulation_rv(label: str | None) -> Fraction:
    """원장이 인용한 규칙 라벨을 3선 규정표에서 다시 찾는다.

    라벨 형식은 2선 원장의 rule 필드다 (예: "표13:개인", "주식:코스닥:미충족").
    규정표에 없으면 예외를 낸다: 3선이 분류하지 않은 위험액 행이 조용히 통과하지 않게 한다.
    시장성 있는 주식은 개별위험값에 일반위험값 8% 를 더한 값이다 (보유 포지션만 있는 경우).
    """
    if not label:
        raise NcrRecalcError("규칙 라벨이 없다: 3선 분류(THIRD_LINE)가 필요하다")
    if label == "비대상":
        return F(0)
    if label == "기타자산":
        return OTHER_ASSET_RV
    parts = label.split(":")
    head = parts[0]
    if head == "표13" and len(parts) >= 2:
        grade = parts[2] if len(parts) > 2 else "-"
        try:
            return COUNTERPARTY_RV[parts[1]][grade]
        except KeyError:
            raise NcrRecalcError(f"<표13> 에 없는 상대방·등급: {label}") from None
    if head == "주식" and len(parts) >= 2:
        kind = parts[1]
        if kind in EQUITY_SPECIFIC:
            liquid = {"충족": True, "미충족": False}.get(parts[2] if len(parts) > 2 else "")
            if liquid is None:
                raise NcrRecalcError(f"유동성·분산도 충족 여부가 없다: {label}")
            return EQUITY_SPECIFIC[kind][liquid] + EQUITY_GENERAL
        if kind == "기타시장성":
            return EQUITY_OTHER_MARKETABLE + EQUITY_GENERAL
        if kind == "투자목적":
            sub = parts[2] if len(parts) > 2 else ""
            if not sub:
                return NON_MARKETABLE["투자목적"]
            if sub.startswith("조합"):
                return NON_MARKETABLE["투자목적:조합"]
            if sub.startswith("차감제외자회사"):
                return NON_MARKETABLE["투자목적:차감제외자회사"]
        if kind == "매각제한":
            return NON_MARKETABLE["매각제한"]
    if head == "집합" and len(parts) >= 2:
        if parts[1] == "신탁방식 별도예치금":
            return FUND_TRUST_DEPOSIT_RV
        if parts[1] == "분해곤란·환매제한":
            return FUND_UNDECOMPOSABLE_RV
        if parts[1] == "판매" and len(parts) > 2 and parts[2] in FUND_SOLD_RV:
            return FUND_SOLD_RV[parts[2]]
    raise NcrRecalcError(f"3선 규정표에 없는 규칙: {label}")


def label_vintage_note(label: str | None) -> str | None:
    """2018.1 판에 없는 구분을 인용하면 판 차이 추적 대상으로 표시한다."""
    if label and "창업벤처PEF" in label:
        return "VINTAGE: 창업·벤처전문 사모집합투자기구 출자는 2018.1 판 <표1> *** 목록에 없다"
    return None


# ============================================================ 산식
def equity_concentration_addon(amount: Any, stake_pct: Any, specific_rv: Any) -> Fraction:
    """별표5 6 <표3>: 5% 초과 보유분에 구간별 가산율 × 개별위험값 (누적).

    amount 는 보유분 전체 평가액이다. 1%p 당 금액 = amount / 지분율.
    """
    a, s, rv = _f(amount, "amount"), _f(stake_pct, "stake_pct"), _f(specific_rv, "specific_rv")
    if a < 0 or not F(0) <= s <= F(100) or rv < 0:
        raise NcrRecalcError(f"집중위험 입력 범위 오류: amount={a} stake={s} rv={rv}")
    if s <= 5 or a == 0:
        return F(0)
    per_pct = a / s
    add = F(0)
    for lo, hi, mult in CONCENTRATION_BANDS:
        if s > lo:
            add += per_pct * (min(s, hi) - lo) * rv * mult
    return add


def fx_risk(positions: Iterable[tuple[str, Any]]) -> tuple[Fraction, dict[str, Any]]:
    """별표5 13: 통화별로 상계한 순포지션을 모아 순매입 합계와 순매도 합계 중 큰 금액 × 8%."""
    net: dict[str, Fraction] = {}
    for ccy, signed in positions:
        net[ccy] = net.get(ccy, F(0)) + _f(signed, f"fx {ccy}")
    long_ = sum((v for v in net.values() if v > 0), F(0))
    short = -sum((v for v in net.values() if v < 0), F(0))
    return max(long_, short) * FX_RV, {"net_by_currency": net, "net_long": long_, "net_short": short}


def credit_extension_risk(amount: Any, collateral_value: Any, rv: Any) -> Fraction:
    """별표5 22.마: max(0, 신용공여 금액 - 담보평가금액 × 50%) × 거래상대방 위험값.

    신용환산액이 음수면 위험액을 산정하지 않는다 (해설서 제3편 제3장 2.가).
    """
    exposure = _f(amount) - _f(collateral_value) * CREDIT_EXTENSION_HAIRCUT
    return max(exposure, F(0)) * _f(rv)


def rp_sale_risk(collateral_net: Any, sale_amount: Any, rv: Any) -> Fraction:
    """별표5 22.라: max(0, 매도증권 평가액 × (1 - 시장위험값) - 매도액) × 위험값."""
    return max(_f(collateral_net) - _f(sale_amount), F(0)) * _f(rv)


def dvp_receivable_risk(amount: Any, market_rv: Any, rv: Any) -> Fraction:
    """해설서 예시 38 ③: 동시결제 채권 미수금의 신용환산액 = 금액 × (개별 + 일반 위험값)."""
    return _f(amount) * _f(market_rv) * _f(rv)


def overdue_addon(days: int) -> Fraction:
    """별표5 35: 경과일 0~15일 16%, 16~30일 32%, 31~60일 48%. 60일 초과는 차감 대상."""
    if days < 0:
        raise NcrRecalcError(f"경과일이 음수다: {days}")
    for limit, add in OVERDUE_ADDON:
        if days <= limit:
            return add
    raise NcrRecalcError("경과일 60일 초과: 위험값 가산 대상이 아니고 영업용순자본 차감 대상이다 (별표5 35)")


def overdue_customer_receivable_risk(amount: Any, stock_rv: Any, counterparty_rv: Any,
                                     days: int) -> Fraction:
    """해설서 예시 38 ①: 결제기일이 지난 위탁매매 주식 미수금.

    신용환산액 = 금액 - 금액 × (1 - 주식 위험값), 위험액 = 신용환산액 × (상대방 위험값 + 경과 가산).
    """
    a = _f(amount)
    exposure = a - a * (1 - _f(stock_rv))
    return exposure * (_f(counterparty_rv) + overdue_addon(days))


def operational_risk(business_line: Any, legal_min_capital: Any, grade_adjustment: Any = 0,
                     collective_investment_risk: Any = 0) -> Fraction:
    """제3-23조①: max(영업별 영업이익 기준 금액, 법정최소자기자본 × 10%).

    ⑤ 위험관리등급 조정값(<표18>, 비율)을 곱하고, 2선 산식의 집합투자재산위험액을 더한다
    (집합투자재산위험액은 2018.1 판 제3-23조에 없는 항이라 0 이 아니면 VINTAGE 확인 대상).
    """
    base = max(_f(business_line), _f(legal_min_capital) * OP_FLOOR_FACTOR)
    return base * (1 + _f(grade_adjustment)) + _f(collective_investment_risk)


def required_capital(legal_min_capital: Any) -> Fraction:
    """제3-6조 2호: 인가업무 또는 등록업무 단위별 최저자기자본 합계 × 70%."""
    return _f(legal_min_capital) * REQUIRED_CAPITAL_FACTOR


def net_operating_capital(net_worth: Any, deductions: Iterable[Any], additions: Iterable[Any]) -> Fraction:
    """제3-11조①: 순재산액 - 차감항목 합계 + 가산항목 합계."""
    return _f(net_worth) - sum((_f(x) for x in deductions), F(0)) + sum((_f(x) for x in additions), F(0))


def ncr_ratio(noc: Any, total_risk: Any, required: Any) -> Fraction:
    """제3-6조 1호·3호: (영업용순자본 - 총위험액) / 필요유지자기자본."""
    req = _f(required)
    if req <= 0:
        raise NcrRecalcError("필요유지자기자본이 0 이하다")
    return (_f(noc) - _f(total_risk)) / req


def leverage_ratio(total_assets: Any, asset_deductions: Iterable[Any], equity: Any,
                   equity_deductions: Iterable[Any]) -> Fraction:
    """제3-6조 4호: 자기자본 대비 총자산. 차감 항목은 공시 서식(감독원장이 정하는 방식)을 따른다."""
    num = _f(total_assets) - sum((_f(x) for x in asset_deductions), F(0))
    den = _f(equity) - sum((_f(x) for x in equity_deductions), F(0))
    if den <= 0:
        raise NcrRecalcError("레버리지 분모(자기자본)가 0 이하다")
    return num / den


# ============================================================ 3선 분류표 (B 층)
#: 행 id → 3선 판단. 키: treatment·item·method·rule·rv·params·fx 를 바꾸고, why·cite·flags 로
#: 근거를 남긴다. 역산(basis=역산) 행은 반드시 여기에 있어야 한다 (spec_independent 가 강제).
THIRD_LINE: dict[str, dict[str, Any]] = {
    "S90": {
        "rule": "주식:투자목적", "flags": ["CALIBRATION_REPLACED"],
        "why": ("역산 실효 위험값 8.65% 를 쓰지 않는다. 증권 잔여 8,843,166,950원의 89.5%"
                "(7,917,350,150원)가 관계회사투자지분이며, 그 지분에 맞는 <표1> 시장성 없는 주식 "
                "격자는 12~20% 다 (8% 는 한국거래소 등 5개 기관 출자 중 공공기관 한정). 구성이 "
                "공시되지 않아 투자목적 주식 20% 를 적용한다."),
        "cite": "별표5 <표1> 시장성 없는 주식 등",
    },
    "L01": {
        "params": {"collateral_ratio": "1.4"}, "flags": ["CALIBRATION_REPLACED", "PROXY"],
        "why": ("역산 담보비율 169.66% 를 쓰지 않는다. 담보평가액이 원장에 없어 2선이 기재한 "
                "기준값(담보유지비율 하한 140%)으로 별표5 22.마 산식을 적용한다. 140% 는 3선 규정 "
                "원문(2018.1 해설서)에서 확인하지 못한 값이라 보수 대용치로 표시한다."),
        "cite": "별표5 22.마",
    },
    "O06": {
        "rv": "0.024", "flags": ["CALIBRATION_REPLACED", "PROXY"],
        "why": ("역산 실효 위험값 1.9958% 를 쓰지 않는다. 상대방 구성이 공시되지 않아 2선이 "
                "기재한 타당 범위(국내 적격금융기관 0.8% ~ 해외 금융회사 2.4%)의 상단을 쓴다 "
                "(별표5 34.마 집합은 가장 낮은 등급, 34.사 둘 이상이면 높은 위험값: 보수 원칙의 취지)."),
        "cite": "별표5 <표13>, 34.마·34.사 (취지)",
    },
    "F03": {
        "fx": False, "flags": ["CALIBRATION_REPLACED"],
        "why": ("공시 외환위험액에 맞춘 미공시 외화 순매도 포지션 7,846,490,496원은 원장에 근거 "
                "계정이 없다. 원장 사실만으로 정해지는 값(0)을 쓴다."),
        "cite": "별표5 13",
    },
    "F04": {
        "params": {"collateral_net": "4800000000"}, "flags": ["CALIBRATION_REPLACED"],
        "why": ("담보증권 평가액이 원장에 없어 초과담보 0(신용환산액 0)으로 둔다. 담보가 "
                "한국예탁결제원에 예탁됐다면 별표5 22.라 단서에 따라 어차피 산정하지 않는다."),
        "cite": "별표5 22.라",
    },
    "F06": {
        "flags": ["PASS_THROUGH"],
        "why": ("금리 포지션이 원장에 없어 3선도 재계산할 수 없다. 공시 금리위험액 71,250,000원을 "
                "공시 투입으로 둔다."),
        "cite": "제3-15조, 별표5 제1장 제2절",
    },
    "O03": {
        "method": "결제일경과", "params": {"stock_rv": "0.16", "days_overdue": 15},
        "flags": ["RULE_CHANGED"],
        "why": ("결제일이 지난 위탁매매 미수금이다. 해설서 예시 38 ① 은 매수 주식을 담보로 보아 "
                "신용환산액을 금액 × 주식 위험값(개별 8% + 일반 8%)으로 잡고, 개인 위험값 8% 에 "
                "결제기일 경과 가산(0~15일 16%)을 더한다. 2선은 담보를 빼지 않고 가산도 하지 "
                "않았다(금액 × 8%). 종목·경과일이 공시되지 않아 예시의 16% 와 0~15일 구간을 쓴다."),
        "cite": "별표5 27·35, 해설서 예시 38 ①",
    },
    "O08": {
        "rule": "표13:일반법인:무등급", "flags": ["RULE_CHANGED"],
        "why": ("집합투자업자는 시행세칙 별표4 적격금융기관 목록에 없다. 수수료를 실제로 부담하는 "
                "상대방을 집합투자기구로 보더라도 별표5 34.차는 일반법인 등급을 적용한다. 무등급 "
                "일반법인 12% 를 쓴다 (2선 6%)."),
        "cite": "시행세칙 별표4, 별표5 <표13>·34.마·34.차",
    },
    "O24": {
        "treatment": "차감", "item": "기타 차감항목", "flags": ["RULE_CHANGED"],
        "why": ("계정이 '무형자산 > 기타' 이고 시장성 근거가 없다. 제3-14조(해설서 차감항목 ⑭)는 "
                "시장성이 인정되지 않는 무형자산을 차감한다. 차감하지 않는 자산이라면 별표5 28 에 "
                "따라 32% 위험값이 붙는다. 2선의 미배정(차감도 위험액도 없음)은 규정이 허용하지 "
                "않는 상태다."),
        "cite": "제3-14조 (해설서 차감항목 ⑭ 무형자산), 별표5 28",
    },
}
for _lid in ("L02", "L03"):
    THIRD_LINE[_lid] = dict(THIRD_LINE["L01"])

#: 레버리지 공시 서식 항목 ↔ 원장 행 (3선이 계정명으로 대응시킨 표, 계보 점검용)
LEVERAGE_LINEAGE = {
    "투자자예치금(예금, 신탁)": ("C05", "C06", "C07", "C08", "C09"),
    "장내 위탁매매 일시계상 미수금": ("O04",),
    "장외 채권 및 외국환 거래 일시계상 미수금": ("O02", "O06"),
}


# ============================================================ 원장 평가 (A·B 층)
def _merge_overrides(base: Mapping[str, Mapping[str, Any]],
                     extra: Mapping[str, Mapping[str, Any]] | None) -> dict[str, dict[str, Any]]:
    out = {k: dict(v) for k, v in base.items()}
    for rid, ov in (extra or {}).items():
        cur = out.get(rid, {})
        merged = {**cur, **ov}
        if "params" in cur and "params" in ov:
            merged["params"] = {**cur["params"], **ov["params"]}
        out[rid] = merged
    return out


def spec_reperform(row: Mapping[str, Any]) -> dict[str, Any]:
    """A 층: 2선 원장의 처리·rv·params 를 그대로 쓴다."""
    spec: dict[str, Any] = {
        "treatment": row["treatment"], "item": row.get("item"), "method": row.get("method"),
        "params": dict(row.get("params") or {}), "rule": row.get("rule"),
        "fx": row.get("ccy") not in (None, "KRW"), "flags": [],
    }
    if spec["treatment"] in RISK_TREATMENTS and spec["method"] != "고정":
        spec["rv"] = _f(row.get("rv"), f"{row['id']}.rv")
    return spec


def spec_independent(row: Mapping[str, Any], overrides: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """B 층: 원장의 사실과 3선 규정표. 역산 파라미터는 쓰지 않는다."""
    spec: dict[str, Any] = {
        "treatment": row["treatment"], "item": row.get("item"), "method": row.get("method"),
        "params": dict(row.get("params") or {}), "rule": row.get("rule"),
        "fx": row.get("ccy") not in (None, "KRW"), "flags": [],
    }
    ov = overrides.get(row["id"])
    if ov:
        for k in ("treatment", "item", "method", "rule", "fx"):
            if k in ov:
                spec[k] = ov[k]
        if "params" in ov:
            spec["params"] = {**spec["params"], **ov["params"]}
        spec["flags"] = list(ov.get("flags", ()))
        spec["why"] = ov.get("why")
        spec["cite"] = ov.get("cite")
    elif row.get("basis") == "역산":
        raise NcrRecalcError(f"{row['id']}: 역산 행인데 3선 분류(THIRD_LINE)가 없다")
    if spec["treatment"] in RISK_TREATMENTS and spec["method"] != "고정":
        spec["rv"] = _f(ov["rv"], f"{row['id']}.rv") if ov and "rv" in ov else regulation_rv(spec["rule"])
    return spec


def _row_risk(row: Mapping[str, Any], spec: Mapping[str, Any]) -> Fraction:
    method = spec.get("method") or "rv"
    p = spec.get("params") or {}
    if method == "고정":
        return _f(p["risk"], f"{row['id']}.risk")
    amount = _f(row["amount"], f"{row['id']}.amount")
    rv = spec["rv"]
    if method == "rv":
        return amount * rv
    if method == "집중":
        return equity_concentration_addon(amount, p["stake_pct"], p.get("specific_rv", rv))
    if method == "신용공여":
        return credit_extension_risk(amount, amount * _f(p["collateral_ratio"]), rv)
    if method == "동시결제":
        return dvp_receivable_risk(amount, p["market_rv"], rv)
    if method == "RP매도":
        return rp_sale_risk(p["collateral_net"], amount, rv)
    if method == "결제일경과":
        return overdue_customer_receivable_risk(amount, p["stock_rv"], rv, int(p["days_overdue"]))
    raise NcrRecalcError(f"{row['id']}: 알 수 없는 산식 {method!r}")


def evaluate(ledger: Mapping[str, Any], *, layer: str, legal_min_capital: Any,
             leverage_form: Mapping[str, Any] | None = None,
             overrides: Mapping[str, Mapping[str, Any]] | None = None,
             extra_rows: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """원장 전체를 한 층(A 또는 B)으로 평가해 서식 항목과 headline 값을 낸다."""
    if layer not in ("A", "B"):
        raise NcrRecalcError(f"알 수 없는 층: {layer}")
    ov = THIRD_LINE if overrides is None else overrides
    rows_out: list[dict[str, Any]] = []
    deductions: dict[str, Fraction] = {}
    additions: dict[str, Fraction] = {}
    market = {k: F(0) for k in MARKET_ITEMS}
    credit = {k: F(0) for k in CREDIT_ITEMS}
    fx_positions: list[tuple[str, Fraction]] = []
    unassigned: list[str] = []
    for row in list(ledger["rows"]) + list(extra_rows):
        spec = spec_reperform(row) if layer == "A" else spec_independent(row, ov)
        amount = _f(row["amount"], f"{row['id']}.amount") if row.get("amount") is not None else F(0)
        t = spec["treatment"]
        risk = F(0)
        component = None
        if spec.get("fx") and row.get("side") in ("자산", "부채"):
            fx_positions.append((row["ccy"], amount if row["side"] == "자산" else -amount))
        if t == "차감":
            component = f"차감:{spec['item']}"
            deductions[spec["item"]] = deductions.get(spec["item"], F(0)) + amount
        elif t == "가산":
            component = f"가산:{spec['item']}"
            additions[spec["item"]] = additions.get(spec["item"], F(0)) + amount
        elif t == "미배정":
            unassigned.append(row["id"])
        elif t in ("주식위험액", "집합투자증권등위험액", "금리위험액"):
            risk = _row_risk(row, spec)
            component = f"시장:{t}"
            market[t] += risk
        elif t == "신용":
            risk = _row_risk(row, spec)
            item = spec["item"]
            if item not in credit:
                raise NcrRecalcError(f"{row['id']}: 신용위험 서식 항목이 아니다: {item!r}")
            component = f"신용:{item}"
            credit[item] += risk
        elif t not in ("비대상", "외환포지션"):
            raise NcrRecalcError(f"{row['id']}: 알 수 없는 처리 {t!r}")
        rows_out.append({
            "id": row["id"], "treatment": t, "component": component, "amount": amount,
            "rule": spec.get("rule"), "method": spec.get("method"), "rv": spec.get("rv"),
            "risk": risk, "basis": row.get("basis"), "flags": spec.get("flags", []),
            "why": spec.get("why"), "cite": spec.get("cite"),
        })
    fx, fx_detail = fx_risk(fx_positions)
    market["외환위험액"] = fx
    bs = ledger["balance_sheet"]
    net_worth = _f(bs["total_assets"]) - _f(bs["total_liabilities"])
    if net_worth != _f(bs["total_equity"]):
        raise NcrRecalcError("재무상태표 자산총계 - 부채총계 가 자본총계와 다르다")
    noc = net_operating_capital(net_worth, deductions.values(), additions.values())
    op = ledger["operational_risk"]
    operational = operational_risk(op["business_line_amount"], legal_min_capital,
                                   op.get("grade_adjustment", 0), op.get("collective_investment_risk", 0))
    market_total = sum(market.values(), F(0))
    credit_total = sum(credit.values(), F(0))
    total = market_total + credit_total + operational
    req = required_capital(legal_min_capital)
    values = {
        "net_worth": net_worth, "noc": noc, "market_risk": market_total, "credit_risk": credit_total,
        "operational_risk": operational, "total_risk": total, "surplus": noc - total,
        "required_capital": req, "ncr": ncr_ratio(noc, total, req),
        "total_deduction": sum(deductions.values(), F(0)),
        "total_addition": sum(additions.values(), F(0)),
    }
    if leverage_form is not None:
        values["leverage"] = leverage_ratio(
            leverage_form["bs_total_assets"], leverage_form["asset_deductions"].values(),
            leverage_form["bs_equity"], leverage_form["equity_deductions"].values())
    return {"layer": layer, "values": values, "deductions": deductions, "additions": additions,
            "market_items": market, "credit_items": credit, "fx": fx_detail,
            "unassigned": unassigned, "rows": rows_out}


def rule_label_check(ledger: Mapping[str, Any]) -> list[dict[str, Any]]:
    """원장 행이 인용한 규칙의 규정 위험값과 원장 rv 를 대조한다 (A 층 rv 의 출처 점검)."""
    out = []
    for row in ledger["rows"]:
        label = row.get("rule")
        if row.get("treatment") not in RISK_TREATMENTS or not label or label == "비대상":
            continue
        reg = regulation_rv(label)
        used = row.get("rv")
        if row.get("method") == "집중":
            used = (row.get("params") or {}).get("specific_rv")
        used_f = _f(used, f"{row['id']}.rv") if used is not None else None
        status = "일치" if used_f == reg else "불일치"
        note = label_vintage_note(label)
        if status == "불일치" and row.get("rule", "").startswith("주식:코스닥"):
            note = ("VINTAGE: 2018.1 판 <표1> 코스닥 미충족 개별위험값은 12% (일반 8% 포함 20%). "
                    "2선 가정은 개별 10% 다")
        out.append({"id": row["id"], "rule": label, "ledger_rv": used_f, "regulation_rv": reg,
                    "status": status, "note": note})
    return out


# ============================================================ 계보·대사
def _form_items(disclosure: Mapping[str, Any]) -> dict[str, Fraction]:
    d = disclosure
    items: dict[str, Fraction] = {}
    for k, v in d["deductions"].items():
        items[f"차감:{k}"] = _f(v)
    for k, v in d["additions"].items():
        items[f"가산:{k}"] = _f(v)
    for k, v in d.get("market_risk_items", {}).items():
        items[f"시장:{k}"] = _f(v)
    for k, v in d.get("credit_risk_items", {}).items():
        items[f"신용:{k}"] = _f(v)
    return items


def reconcile_items(result: Mapping[str, Any], disclosure: Mapping[str, Any]) -> list[dict[str, Any]]:
    """평가 결과의 서식 항목을 공시 서식 항목과 대조한다."""
    mine: dict[str, Fraction] = {}
    for k, v in result["deductions"].items():
        mine[f"차감:{k}"] = v
    for k, v in result["additions"].items():
        mine[f"가산:{k}"] = v
    for k, v in result["market_items"].items():
        mine[f"시장:{k}"] = v
    for k, v in result["credit_items"].items():
        mine[f"신용:{k}"] = v
    form = _form_items(disclosure)
    disc = disclosure["disclosed"]
    vals = result["values"]
    pairs = [
        ("합계:차감항목계", vals["total_deduction"], disc["total_deduction"]),
        ("합계:가산항목계", vals["total_addition"], disc["total_addition"]),
        ("합계:영업용순자본", vals["noc"], disc["net_operating_capital"]),
        ("합계:시장위험액", vals["market_risk"], disc["market_risk"]),
        ("합계:신용위험액", vals["credit_risk"], disc["credit_risk"]),
        ("합계:운영위험액", vals["operational_risk"], disc["operational_risk"]),
        ("합계:총위험액", vals["total_risk"], disc["total_risk"]),
        ("합계:잉여자본", vals["surplus"], disc["surplus"]),
    ]
    out = []
    for key in sorted(set(mine) | set(form)):
        a, b = mine.get(key, F(0)), form.get(key, F(0))
        out.append({"item": key, "ledger": a, "disclosed": b, "diff": a - b,
                    "match": abs(a - b) <= AMOUNT_TOL_WON})
    for key, a, b in pairs:
        a, b = _f(a), _f(b)
        out.append({"item": key, "ledger": a, "disclosed": b, "diff": a - b,
                    "match": abs(a - b) <= AMOUNT_TOL_WON})
    return out


def lineage_checks(ledger: Mapping[str, Any], disclosure: Mapping[str, Any],
                   result_a: Mapping[str, Any]) -> dict[str, Any]:
    """원장 행 ↔ 재무상태표, 원장 행 ↔ 레버리지 서식, 2선이 적은 공시 차이 원인의 수치 점검."""
    rows = {r["id"]: r for r in ledger["rows"]}
    bs = ledger["balance_sheet"]
    by_section: dict[str, Fraction] = {}
    for r in ledger["rows"]:
        if r.get("side") == "자산":
            by_section[r["bs_section"]] = by_section.get(r["bs_section"], F(0)) + _f(r["amount"])
    bs_tie = [{"section": s, "ledger": by_section.get(s, F(0)), "balance_sheet": _f(v),
               "diff": by_section.get(s, F(0)) - _f(v)} for s, v in bs["asset_sections"].items()]
    total_assets_rows = sum(by_section.values(), F(0))
    treatments: dict[str, dict[str, Any]] = {}
    for r in ledger["rows"]:
        t = treatments.setdefault(r["treatment"], {"rows": 0, "amount": F(0)})
        t["rows"] += 1
        t["amount"] += _f(r["amount"]) if r.get("amount") is not None else F(0)
    lev = disclosure["leverage"]["asset_deductions"]
    lev_lineage = []
    for item, ids in LEVERAGE_LINEAGE.items():
        s = sum((_f(rows[i]["amount"]) for i in ids), F(0))
        lev_lineage.append({"item": item, "rows": list(ids), "ledger": s,
                            "disclosed": _f(lev[item]), "diff": s - _f(lev[item])})
    lf = disclosure["leverage"]
    ded_ledger = [x["ledger"] for x in lev_lineage] + [_f(lev["대손준비금"])]
    leverage_from_rows = leverage_ratio(lf["bs_total_assets"], ded_ledger, lf["bs_equity"],
                                        lf["equity_deductions"].values())
    # 2선이 적은 공시 차이 원인의 수치 점검
    form = _form_items(disclosure)
    risk_a = {r["id"]: r["risk"] for r in result_a["rows"]}
    fund_form = form["시장:집합투자증권등위험액"]
    implied_sales = (fund_form - risk_a["C09"] - risk_a["INV-11"]) / FUND_SOLD_RV["시가평가"]
    implied_c06 = form["신용:예금, 예치금, 콜론"] / _f(rows["C06"]["rv"])
    # 비상장주식 보유총액 (6.다 단서 판정): 투자목적 지분 행 + 증권 잔여의 관계회사투자지분
    inv_assets = sum((_f(r["amount"]) for r in ledger["rows"]
                      if r["id"].startswith("INV-") and r.get("side") == "자산"
                      and r["treatment"] == "주식위험액"), F(0))
    affiliate_stake = affiliate_stake_amount(ledger)
    noc_a = result_a["values"]["noc"]
    return {
        "bs_tie": bs_tie,
        "total_assets_rows": total_assets_rows,
        "total_assets_bs": _f(bs["total_assets"]),
        "total_assets_diff": total_assets_rows - _f(bs["total_assets"]),
        "treatments": treatments,
        "unassigned": [r["id"] for r in ledger["rows"] if r["treatment"] == "미배정"],
        "leverage_lineage": lev_lineage,
        "leverage_from_rows": leverage_from_rows,
        "documented_causes": {
            "fund_sales_proxy": _f(rows["F05"]["amount"]),
            "fund_sales_implied_by_disclosure": implied_sales,
            "c06_ledger": _f(rows["C06"]["amount"]),
            "c06_implied_by_disclosure_at_ledger_rv": implied_c06,
        },
        "unlisted_trigger": {
            "investment_rows": inv_assets,
            "affiliate_stake_in_s90": affiliate_stake,
            "five_pct_of_noc": noc_a * UNLISTED_TOTAL_TRIGGER,
            "exceeds_without_s90": inv_assets > noc_a * UNLISTED_TOTAL_TRIGGER,
            "exceeds_with_s90": inv_assets + affiliate_stake > noc_a * UNLISTED_TOTAL_TRIGGER,
        },
    }


def bridge(result_a: Mapping[str, Any], result_b: Mapping[str, Any]) -> list[dict[str, Any]]:
    """행별 A → B 차이와 NCR 효과. ΔNCR = (Δ영업용순자본 - Δ위험액) / 필요유지자기자본."""
    req = result_b["values"]["required_capital"]
    a_rows = {r["id"]: r for r in result_a["rows"]}
    out = []
    for rb in result_b["rows"]:
        ra = a_rows.get(rb["id"])
        if ra is None:
            continue
        d_risk = rb["risk"] - ra["risk"]
        d_ded = ((rb["amount"] if rb["treatment"] == "차감" else F(0))
                 - (ra["amount"] if ra["treatment"] == "차감" else F(0)))
        if d_risk == 0 and d_ded == 0:
            continue
        out.append({"id": rb["id"], "risk_a": ra["risk"], "risk_b": rb["risk"], "delta_risk": d_risk,
                    "delta_noc": -d_ded, "ncr_effect": (-d_ded - d_risk) / req,
                    "flags": rb["flags"], "why": rb.get("why")})
    fx_a, fx_b = result_a["market_items"]["외환위험액"], result_b["market_items"]["외환위험액"]
    if fx_a != fx_b:
        out.append({"id": "외환위험액(통화 순포지션)", "risk_a": fx_a, "risk_b": fx_b,
                    "delta_risk": fx_b - fx_a, "delta_noc": F(0), "ncr_effect": (fx_a - fx_b) / req,
                    "flags": ["CALIBRATION_REPLACED"], "why": THIRD_LINE["F03"]["why"]})
    return out


def _fx_positions(ledger: Mapping[str, Any], *, skip_fitted: bool) -> list[tuple[str, Fraction]]:
    out = []
    for r in ledger["rows"]:
        if r.get("ccy") in (None, "KRW") or r.get("side") not in ("자산", "부채"):
            continue
        if skip_fitted and r.get("basis") == "역산":
            continue
        a = _f(r["amount"])
        out.append((r["ccy"], a if r["side"] == "자산" else -a))
    return out


def composition(result_a: Mapping[str, Any], ledger: Mapping[str, Any]) -> dict[str, Any]:
    """총위험액 가운데 역산 행과 공시 투입이 차지하는 몫 (ncrx_calibration_share 의 재현과 확장).

    역산 외화 포지션(F03)은 행 위험액이 없고 외환위험액을 움직이므로, 그 효과는 역산 포지션을
    뺀 외환위험액과의 차이로 잰다.
    """
    vals = result_a["values"]
    fitted = [r for r in result_a["rows"] if r["basis"] == "역산"]
    effects = {r["id"]: r["risk"] for r in fitted if r["risk"] != 0}
    fx_with = fx_risk(_fx_positions(ledger, skip_fitted=False))[0]
    fx_without = fx_risk(_fx_positions(ledger, skip_fitted=True))[0]
    for r in fitted:
        if r["treatment"] == "외환포지션":
            effects[r["id"]] = fx_with - fx_without
    fitted_abs = sum((abs(v) for v in effects.values()), F(0))
    total = vals["total_risk"]
    return {
        "fitted_rows": [r["id"] for r in fitted],
        "fitted_effects": effects,
        "fitted_abs_risk": fitted_abs,
        "fitted_share": fitted_abs / total,
        "operational_pass_through": vals["operational_risk"],
        "operational_share": vals["operational_risk"] / total,
        "fitted_or_pass_through_share": (fitted_abs + vals["operational_risk"]) / total,
        "additions_pass_through": vals["total_addition"],
        "additions_share_of_noc": vals["total_addition"] / vals["noc"],
    }


def affiliate_stake_amount(ledger: Mapping[str, Any]) -> Fraction:
    """증권 잔여(S90) 근거 문구에 적힌 관계회사투자지분 금액. 문구가 없으면 예외."""
    import re

    for r in ledger["rows"]:
        m = re.search(r"관계회사투자지분 ([\d,]+)", r.get("evidence") or "")
        if r["id"] == "S90" and m:
            return F(int(m.group(1).replace(",", "")))
    raise NcrRecalcError("S90 근거 문구에서 관계회사투자지분 금액을 찾지 못했다")


def _variant_restore_fitted(ledger: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """역산 행을 2선 원장 값으로 되돌린다 (규칙 시정 효과만 떼어 보기 위한 변형)."""
    out: dict[str, dict[str, Any]] = {}
    for r in ledger["rows"]:
        if r.get("basis") != "역산":
            continue
        if r["treatment"] == "외환포지션":
            out[r["id"]] = {"fx": True}
        elif r.get("method") in ("신용공여", "RP매도", "고정"):
            out[r["id"]] = {"params": dict(r["params"])}
        else:
            out[r["id"]] = {"rv": r["rv"]}
    return out


def sensitivities(ledger: Mapping[str, Any], disclosure: Mapping[str, Any],
                  base_b: Mapping[str, Any], claimed_ncr: Fraction | None = None) -> list[dict[str, Any]]:
    """B 층 위에 가정 하나씩을 바꾼 NCR. 판정에는 쓰지 않고, 가정 도전의 크기를 보이는 표다."""
    lmc = _f(disclosure["disclosed"]["legal_minimum_capital"])
    lev = disclosure["leverage"]
    lic_2018 = sum((MIN_CAPITAL_2018[x] for x in ledger.get("licenses", [])), F(0))
    s90_affiliate = {"id": "S90c", "treatment": "주식위험액", "method": "집중", "rule": "주식:투자목적",
                     "amount": affiliate_stake_amount(ledger), "side": "부외", "ccy": "KRW",
                     "basis": "가정"}
    cases: list[tuple[str, dict, tuple, Any]] = [
        ("규칙 시정만 반영 (역산값은 2선 그대로)", _variant_restore_fitted(ledger), (), lmc),
        ("S90 관계회사 지분 집중위험 가산 (지분율 20% 가정)", {},
         ({**s90_affiliate, "params": {"stake_pct": 20}},), lmc),
        ("S90 관계회사 지분 집중위험 가산 (지분율 50% 가정)", {},
         ({**s90_affiliate, "params": {"stake_pct": 50}},), lmc),
        ("O24 차감 대신 그 밖의 자산 32% (별표5 28)",
         {"O24": {"treatment": "신용", "item": "기타", "rule": "기타자산"}}, (), lmc),
        ("C06 적격금융기관 해당 (별표4 5호, 위험액 없음)",
         {"C06": {"treatment": "비대상", "rule": "비대상"}}, (), lmc),
        ("C06 일반법인 무등급 12%", {"C06": {"rule": "표13:일반법인:무등급"}}, (), lmc),
        ("C06 해외현지법인·역외금융회사 무등급 16%",
         {"C06": {"rule": "표13:해외현지법인·역외금융회사:무등급"}}, (), lmc),
        ("O06 2선 범위 하단 0.8%", {"O06": {"rv": "0.008"}}, (), lmc),
        ("L01~L03 2선 역산 담보비율 복원",
         {k: v for k, v in _variant_restore_fitted(ledger).items() if k.startswith("L0")}, (), lmc),
        ("F03 2선 역산 외화 매도 포지션 복원", {"F03": {"fx": True}}, (), lmc),
        ("O03 담보 미반영 (금액 × (8% + 16%))", {"O03": {"method": "rv", "rv": "0.24"}}, (), lmc),
        ("O23 회원권 차감 제외 후 32% (해설서 ⑭ 차감제외: 시장성 있는 회원권)",
         {"O23": {"treatment": "신용", "item": "기타", "rule": "기타자산"}}, (), lmc),
        ("C12 예치금 기타 증권관계기관 무등급 2%",
         {"C12": {"treatment": "신용", "item": "예금, 예치금, 콜론", "rule": "표13:증권관계기관:무등급"}},
         (), lmc),
        ("C12 예치금 기타 일반법인 무등급 12%",
         {"C12": {"treatment": "신용", "item": "예금, 예치금, 콜론", "rule": "표13:일반법인:무등급"}},
         (), lmc),
        ("INV-07 SAFE 그 밖의 자산 32%",
         {"INV-07": {"treatment": "신용", "item": "기타", "rule": "기타자산"}}, (), lmc),
        ("INV-13 분해 곤란 집합투자증권 24% (별표5 14.마)",
         {"INV-13": {"treatment": "집합투자증권등위험액", "rule": "집합:분해곤란·환매제한"}}, (), lmc),
        ("F06 금리위험액 제외", {"F06": {"treatment": "비대상"}}, (), lmc),
        ("필요유지자기자본 2018.1 판 시행령 별표1 (500억 + 30억)", {}, (), lic_2018),
    ]
    base_ncr = base_b["values"]["ncr"]
    out = []
    for name, variant, extra, lmc_used in cases:
        ov = _merge_overrides(THIRD_LINE, variant)
        res = evaluate(ledger, layer="B", legal_min_capital=lmc_used, leverage_form=lev,
                       overrides=ov, extra_rows=extra)
        v = res["values"]
        row = {"case": name, "ncr": v["ncr"], "delta_vs_3rd_line_base_pp": (v["ncr"] - base_ncr) * 100,
               "noc": v["noc"], "total_risk": v["total_risk"]}
        if claimed_ncr is not None:
            row["delta_vs_claim_pp"] = (v["ncr"] - claimed_ncr) * 100
        out.append(row)
    return out


# ============================================================ 공시 서식 (C 층)
def recompute_form(d: Mapping[str, Any]) -> dict[str, Any]:
    """공시 서식 항목 금액에서 headline 을 다시 내고, 서식 안의 합계 산술을 점검한다."""
    bs = d["balance_sheet"]
    net_worth = _f(bs["total_assets"]) - _f(bs["total_liabilities"])
    ded = {k: _f(v) for k, v in d["deductions"].items()}
    add = {k: _f(v) for k, v in d["additions"].items()}
    noc = net_operating_capital(net_worth, ded.values(), add.values())
    m_items = {k: _f(v) for k, v in d.get("market_risk_items", {}).items()}
    market = sum(m_items.values(), F(0))
    if "credit_risk_items" in d:
        c_items = {k: _f(v) for k, v in d["credit_risk_items"].items()}
        credit = sum(c_items.values(), F(0))
    else:
        c_items = {}
        credit = _f(d["credit_risk"])
    disc = d["disclosed"]
    lmc = _f(disc["legal_minimum_capital"])
    op = d["operational_risk"]
    operational = operational_risk(op["business_line_amount"], lmc, op.get("grade_adjustment", 0),
                                   op.get("collective_investment_risk", 0))
    total = market + credit + operational
    req = required_capital(lmc)
    ratio = ncr_ratio(noc, total, req)
    lf = d["leverage"]
    lev = leverage_ratio(lf["bs_total_assets"], lf["asset_deductions"].values(), lf["bs_equity"],
                         lf["equity_deductions"].values())
    values = {"net_worth": net_worth, "noc": noc, "market_risk": market, "credit_risk": credit,
              "operational_risk": operational, "total_risk": total, "surplus": noc - total,
              "required_capital": req, "ncr": ratio, "leverage": lev,
              "total_deduction": sum(ded.values(), F(0)), "total_addition": sum(add.values(), F(0)),
              "legal_minimum_capital": lmc}
    checks = []

    def _amt(name: str, mine: Fraction, key: str) -> None:
        if key in disc:
            theirs = _f(disc[key])
            checks.append({"check": name, "recomputed": mine, "disclosed": theirs, "diff": mine - theirs,
                           "match": abs(mine - theirs) <= AMOUNT_TOL_WON})

    _amt("순재산액", net_worth, "net_worth")
    _amt("차감항목계", values["total_deduction"], "total_deduction")
    _amt("가산항목계", values["total_addition"], "total_addition")
    _amt("영업용순자본", noc, "net_operating_capital")
    _amt("시장위험액", market, "market_risk")
    _amt("신용위험액", credit, "credit_risk")
    _amt("운영위험액 영업이익 기준", _f(op["business_line_amount"]), "operational_business_line")
    _amt("운영위험액 법정자본금 10%", lmc * OP_FLOOR_FACTOR, "operational_floor")
    _amt("운영위험액", operational, "operational_risk")
    _amt("총위험액", total, "total_risk")
    _amt("잉여자본", noc - total, "surplus")
    _amt("필요유지자기자본", req, "required_capital")
    for name, mine, key in (("순자본비율(%)", ratio * 100, "ncr_pct"), ("레버리지비율(%)", lev * 100, "leverage_pct")):
        spec = disc.get(key)
        if spec:
            shown = round_half_up(mine, int(spec["decimals"]))
            theirs = _f(spec["value"])
            checks.append({"check": name, "recomputed": mine, "recomputed_rounded": shown,
                           "disclosed": theirs, "diff": shown - theirs, "match": shown == theirs})
    lic = d.get("licenses")
    vintage = None
    if isinstance(lic, list):
        known = [x for x in lic if x in MIN_CAPITAL_2018]
        s2018 = sum((MIN_CAPITAL_2018[x] for x in known), F(0))
        vintage = {"licenses": lic, "sum_2018_table": s2018, "disclosed": lmc, "diff": lmc - s2018,
                   "note": ("VINTAGE: 2018.1 판 시행령 별표1 은 2-1-1 을 30억원으로 싣는다. 공시 "
                            "법정자본금과의 차이는 개정분이거나 다른 단위일 수 있어 원문 확인 대상")}
    return {"values": values, "market_items": m_items, "credit_items": c_items, "checks": checks,
            "all_checks_match": all(c["match"] for c in checks), "required_capital_vintage": vintage}


# ============================================================ 요청 대조
def compare_with_request(values: Mapping[str, Fraction],
                         request: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, bool]]:
    """요청의 재계산 대상마다 허용오차 안 일치 여부를 판정한다."""
    rows = []
    matches: dict[str, bool] = {}
    for t in request["recalc_targets"]:
        key = t["key"]
        if key not in TARGET_FIELDS:
            raise NcrRecalcError(f"알 수 없는 재계산 대상: {key}")
        field = TARGET_FIELDS[key]
        if field not in values:
            raise NcrRecalcError(f"{key}: 이 층에서 계산하지 않은 값이다 ({field})")
        claimed = _f(t["value"], key)
        mine = _f(values[field])
        diff = mine - claimed
        if key in RATIO_KEYS:
            ok = abs(diff) <= RATIO_REL_TOL * abs(claimed)
        else:
            ok = abs(diff) <= AMOUNT_TOL_WON
        rows.append({"key": key, "claimed": claimed, "recomputed": mine, "diff": diff,
                     "rel_diff": (diff / claimed) if claimed else None, "match": ok})
        matches[key] = ok
    return rows, matches


def run_exposure(ledger: Mapping[str, Any], disclosure: Mapping[str, Any],
                 request: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """익스포져 원장 경로 전체: A 재수행, B 독립, 계보, 다리, 민감도."""
    lmc = _f(disclosure["disclosed"]["legal_minimum_capital"])
    lev = disclosure["leverage"]
    a = evaluate(ledger, layer="A", legal_min_capital=lmc, leverage_form=lev)
    b = evaluate(ledger, layer="B", legal_min_capital=lmc, leverage_form=lev)
    claimed_ncr = None
    report: dict[str, Any] = {
        "regulation_source": REGULATION_SOURCE,
        "tolerance": {"amount_won": AMOUNT_TOL_WON, "ratio_relative": RATIO_REL_TOL},
        "reperform": a, "independent": b,
        "rule_label_check": rule_label_check(ledger),
        "reconcile_reperform_vs_form": reconcile_items(a, disclosure),
        "reconcile_independent_vs_form": reconcile_items(b, disclosure),
        "lineage": lineage_checks(ledger, disclosure, a),
        "bridge": bridge(a, b),
        "composition": composition(a, ledger),
        "form": recompute_form(disclosure),
    }
    if request is not None:
        rep_rows, rep_matches = compare_with_request(a["values"], request)
        ind_rows, ind_matches = compare_with_request(b["values"], request)
        report["reperform_vs_claim"] = rep_rows
        report["reperform_all_match"] = all(rep_matches.values())
        report["independent_vs_claim"] = ind_rows
        report["matches"] = ind_matches
        claimed_ncr = next(_f(t["value"]) for t in request["recalc_targets"] if t["key"] == "ncr")
    report["sensitivities"] = sensitivities(ledger, disclosure, b, claimed_ncr)
    return report


def run_form(disclosure: Mapping[str, Any], request: Mapping[str, Any] | None = None,
             prior: Mapping[str, Any] | None = None,
             ledger: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """공시 서식 경로: C 층 재계산, 직전 기 서식 산술, (원장이 있으면) 익스포져 경로와의 비교."""
    c = recompute_form(disclosure)
    report: dict[str, Any] = {"regulation_source": REGULATION_SOURCE,
                              "tolerance": {"amount_won": AMOUNT_TOL_WON, "ratio_relative": RATIO_REL_TOL},
                              "form": c}
    if prior is not None:
        p = recompute_form(prior)
        report["prior_form"] = p
        report["period_change"] = {
            "legal_minimum_capital": (p["values"]["legal_minimum_capital"], c["values"]["legal_minimum_capital"]),
            "ncr": (p["values"]["ncr"], c["values"]["ncr"]),
            "ncr_at_current_required_capital": ncr_ratio(p["values"]["noc"], p["values"]["total_risk"],
                                                         c["values"]["required_capital"]),
        }
    if ledger is not None:
        exp = run_exposure(ledger, disclosure)
        report["exposure_comparison"] = {
            "reperform": exp["reperform"]["values"], "independent": exp["independent"]["values"],
            "bridge": exp["bridge"], "reconcile_reperform_vs_form": exp["reconcile_reperform_vs_form"],
            "intangibles_unassigned": exp["lineage"]["unassigned"],
        }
    if request is not None:
        rows, matches = compare_with_request(c["values"], request)
        report["form_vs_claim"] = rows
        report["matches"] = matches
    return report


def check_response(request: Mapping[str, Any], response: Mapping[str, Any],
                   recomputed_matches: Mapping[str, bool]) -> list[str]:
    """응답이 이 모듈의 재계산 판정과 같고, ivr_response 규칙(불일치마다 중부적합)을 지키는지."""
    from tools.ivr_response import violations   # 3선 도구 (2선 코드가 아니다)

    problems = list(violations(response, request))
    rm = response.get("recalc_matches", {})
    for k, v in recomputed_matches.items():
        if rm.get(k) is not v:
            problems.append(f"{k}: 응답 recalc_matches={rm.get(k)!r} 이 3선 재계산 판정 {v} 와 다르다")
    return problems


# ============================================================ 자체 시험 (손으로 만든 예)
def self_test_cases() -> list[tuple[str, Fraction, Fraction]]:
    """해설서 예시와 손계산 예. (이름, 계산값, 기대값)."""
    return [
        ("집중위험 지분 10% (5~15% 구간 50%)",
         equity_concentration_addon(336_250_000, 10, "0.2"), F(16_812_500)),
        ("집중위험 지분 30% (세 구간 누적)", equity_concentration_addon(300, 30, "0.2"), F(50)),
        ("집중위험 지분 5% 이하는 0", equity_concentration_addon(1000, 5, "0.2"), F(0)),
        ("외환 순매입·순매도 중 큰 금액 × 8%",
         fx_risk([("USD", 100), ("USD", -30), ("JPY", -50)])[0], F("5.6")),
        ("신용공여 담보 140%", credit_extension_risk(100, 140, "0.08"), F("2.4")),
        ("신용공여 신용환산액 음수면 0", credit_extension_risk(100, 250, "0.08"), F(0)),
        # 해설서는 0.64억 × 1.2% 를 0.008억으로 반올림해 적는다. 원 단위는 6,425만 × 1.2% = 771,000.
        ("RP 매도 해설서 예시 35 ③ (105억, 4.15%, 1.2%)",
         rp_sale_risk(F(10_500_000_000) * (1 - F("0.0415")), 10_000_000_000, "0.012"), F(771_000)),
        ("결제기일 경과 해설서 예시 38 ① (100억, 16%, 8%, 2일)",
         overdue_customer_receivable_risk(10_000_000_000, "0.16", "0.08", 2), F(384_000_000)),
        ("동시결제 해설서 예시 38 ③ 산술 (100억, 2.75%, 1.6%)",
         dvp_receivable_risk(10_000_000_000, "0.0275", "0.016"), F(4_400_000)),
        ("운영위험액 해설서 예시 max(282억, 1,935억 × 10%)",
         operational_risk(28_200_000_000, 193_500_000_000), F(28_200_000_000)),
        ("필요유지자기자본 해설서 예시 43 (1,935억 × 70%)",
         required_capital(193_500_000_000), F(135_450_000_000)),
        ("NCR 항등식", ncr_ratio(300, 100, 50), F(4)),
        ("레버리지", leverage_ratio(1000, [400, 100], 260, [10]), F(2)),
        ("<표1> 코스닥 미충족 (12% + 일반 8%)", regulation_rv("주식:코스닥:미충족"), F("0.20")),
        ("<표13> 해외현지법인 AAA~AA-", regulation_rv("표13:해외현지법인·역외금융회사:AAA~AA-"),
         F("0.024")),
    ]


def run_self_test() -> list[dict[str, Any]]:
    return [{"case": n, "computed": c, "expected": e, "ok": c == e} for n, c, e in self_test_cases()]


# ============================================================ 출력
def to_jsonable(x: Any) -> Any:
    if isinstance(x, Fraction):
        return float(x)
    if isinstance(x, Mapping):
        return {str(k): to_jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [to_jsonable(v) for v in x]
    return x


def _load(path: str | None) -> Any:
    if not path:
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _won(x: Fraction) -> str:
    return f"{float(x):,.0f}"


def _summary_lines(title: str, rows: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = [title]
    for r in rows:
        mark = "일치" if r["match"] else "불일치"
        if r["key"] in RATIO_KEYS:
            lines.append(f"  {r['key']:28s} 주장 {float(r['claimed']):.9f}  재계산 {float(r['recomputed']):.9f}"
                         f"  {mark}")
        else:
            lines.append(f"  {r['key']:28s} 주장 {_won(r['claimed']):>20s}  재계산 {_won(r['recomputed']):>20s}"
                         f"  차이 {_won(r['diff']):>16s}  {mark}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="순자본비율(NCR) 독립 재계산 (3선): 재수행 A · 독립 B · 공시 서식 C")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("self-test", help="해설서 예시·손계산 예와 대조 (불일치 시 exit 1)")
    p_exp = sub.add_parser("exposure", help="익스포져 원장 경로 재계산")
    p_exp.add_argument("--ledger", required=True)
    p_exp.add_argument("--disclosure", required=True)
    p_exp.add_argument("--request", default=None)
    p_exp.add_argument("--out", default=None)
    p_exp.add_argument("--matches-out", default=None)
    p_form = sub.add_parser("form", help="공시 서식 경로 재계산")
    p_form.add_argument("--disclosure", required=True)
    p_form.add_argument("--request", default=None)
    p_form.add_argument("--prior", default=None)
    p_form.add_argument("--ledger", default=None)
    p_form.add_argument("--out", default=None)
    p_form.add_argument("--matches-out", default=None)
    p_chk = sub.add_parser("check-response", help="응답의 recalc_matches 를 재계산 판정과 대조")
    p_chk.add_argument("--request", required=True)
    p_chk.add_argument("--response", required=True)
    p_chk.add_argument("--disclosure", required=True)
    p_chk.add_argument("--ledger", default=None, help="있으면 익스포져 경로, 없으면 공시 서식 경로")
    args = parser.parse_args(argv)

    if args.cmd == "self-test":
        rows = run_self_test()
        for r in rows:
            sys.stdout.write(f"  {'OK ' if r['ok'] else 'NG '} {r['case']}: {float(r['computed']):,.6f}"
                             f" (기대 {float(r['expected']):,.6f})\n")
        bad = [r for r in rows if not r["ok"]]
        sys.stdout.write(f"자체 시험 {len(rows) - len(bad)}/{len(rows)} 통과\n")
        return 1 if bad else 0

    if args.cmd == "check-response":
        request, response = _load(args.request), _load(args.response)
        disclosure = _load(args.disclosure)
        if args.ledger:
            matches = run_exposure(_load(args.ledger), disclosure, request)["matches"]
        else:
            matches = run_form(disclosure, request)["matches"]
        problems = check_response(request, response, matches)
        for p in problems:
            sys.stdout.write(f"위반: {p}\n")
        if not problems:
            sys.stdout.write(f"응답 정합: {request.get('request_id')} · 재계산 판정 {len(matches)}건 일치\n")
        return 1 if problems else 0

    if args.cmd == "exposure":
        report = run_exposure(_load(args.ledger), _load(args.disclosure), _load(args.request))
        if "independent_vs_claim" in report:
            lines = _summary_lines("A 재수행 (2선 rv·params, 3선 코드)", report["reperform_vs_claim"])
            lines += _summary_lines("B 독립 (원장 사실 + 3선 규정표)", report["independent_vs_claim"])
            sys.stdout.write("\n".join(lines) + "\n")
    else:
        report = run_form(_load(args.disclosure), _load(args.request), _load(args.prior), _load(args.ledger))
        if "form_vs_claim" in report:
            sys.stdout.write("\n".join(_summary_lines("C 공시 서식 재계산", report["form_vs_claim"])) + "\n")
        bad = [c for c in report["form"]["checks"] if not c["match"]]
        sys.stdout.write(f"서식 산술 점검 {len(report['form']['checks']) - len(bad)}/"
                         f"{len(report['form']['checks'])} 일치\n")
    if args.out:
        Path(args.out).write_text(json.dumps(to_jsonable(report), ensure_ascii=False, indent=1) + "\n",
                                  encoding="utf-8")
        sys.stdout.write(f"보고서: {args.out}\n")
    if args.matches_out and "matches" in report:
        Path(args.matches_out).write_text(json.dumps(report["matches"], ensure_ascii=False) + "\n",
                                          encoding="utf-8")
        sys.stdout.write(f"일치 판정: {args.matches_out}\n")
    return 0


__all__ = [
    "THIRD_LINE", "regulation_rv", "equity_concentration_addon", "fx_risk", "credit_extension_risk",
    "rp_sale_risk", "dvp_receivable_risk", "overdue_addon", "overdue_customer_receivable_risk",
    "operational_risk", "required_capital", "net_operating_capital", "ncr_ratio", "leverage_ratio",
    "evaluate", "run_exposure", "run_form", "recompute_form", "compare_with_request", "check_response",
    "rule_label_check", "self_test_cases", "NcrRecalcError",
]


if __name__ == "__main__":
    raise SystemExit(main())
