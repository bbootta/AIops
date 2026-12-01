"""순자본비율(NCR): 금융투자업자 건전성자본 산출 (RYNTA PRD-NCR).

    순자본비율 = (영업용순자본 - 총위험액) / 필요유지자기자본 × 100%

2016년 개편된 신 NCR 체계다. 舊 NCR(영업용순자본/총위험액)과 분모·의미가
다르므로 시계열 비교 시 체계를 반드시 명시해야 한다.

구성 (금융투자업규정 제3장 제3절~제4절):
  영업용순자본 = 순재산액(자산총액 - 부채총액) - 차감항목 + 가산항목  (제3-11조①)
    - 차감: 업무보고서 서식 12개 항목, 제3-14조①
    - 가산: 서식 5개 항목, 제3-12조
  총위험액 = 시장위험액 + 신용위험액 + 운영위험액 (제3-11조②, 분산효과 미인정)
    - 시장: 주식·금리·외환·집합투자증권등·일반상품·옵션 (제3-15조)
    - 신용: 서식 가~타 (제3-22조, 시행세칙 별표 5)
    - 운영: max(영업별 영업이익 연평균 × 별표 9 위험값, 법정최소자기자본 10%)
            ± 위험관리등급 조정 + 집합투자재산위험액 (제3-23조)
  필요유지자기자본 = Σ 인가업무 단위별 최저자기자본(시행령 별표 1) × 70%

적기시정조치 (제3-26조~제3-28조, 별표 10의2, 1종 금융투자업자): 순자본비율
100%·50%·0% 미만, 또는 레버리지비율 1,100%·1,300% 초과(2회계연도 연속 순손실이면
900%·1,100%). 경영실태평가 등급 기준은 이 모듈이 판정하지 않는다.

**주의**: 위험액 세부의 산정(포지션별 위험값 적용)은 이 모듈이 하지 않는다. 서식
항목 금액을 입력으로 받아 합산·검증하고 비율과 조치를 낸다. 포지션 단위 산정은
기관 승인 사양과 독립검증으로 교체가 전제다 (RYNTA 통제원칙).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

import numpy as np
import pandas as pd

from risk_lib.references import (
    NCR_MIN, NCR_PROMPT_ACTION, NCR_EARLY_WARNING,
    NCR_DEDUCTION_ITEMS, NCR_ADDITION_ITEMS,
    NCR_MARKET_RISK_ITEMS, NCR_CREDIT_RISK_ITEMS, NCR_CREDIT_RISK_DEDUCTING,
    NCR_OP_RISK_FLOOR_RATE, NCR_OP_RISK_WEIGHTS, NCR_OP_RISK_GRADE_ADJUSTMENT,
    NCR_LEVERAGE_PROMPT_ACTION, NCR_LEVERAGE_PROMPT_ACTION_LOSS,
)


# 인가업무 단위별 **법정 최저자기자본** (진입요건, 원 단위).
# 필요유지자기자본은 이 값의 100분의 70이다. 두 개념을 혼동하면 분모가
# 43% 과대되어 순자본비율이 그만큼 낮게 나온다.
MAINTENANCE_FACTOR = 0.70          # 시행령 제19조①1 (금융투자업규정 제3-6조2)

_E = 100_000_000.0                 # 1억원
_ALL = "일반·전문"                  # 일반투자자 및 전문투자자
_PRO = "전문"                       # 전문투자자
_EX = "투자매매업(인수업 제외)"

# 자본시장법 시행령 별표 1 인가업무 단위 및 최저자기자본 (2026.3.10 개정본).
# 단위코드: (금융투자업 종류, 금융투자상품 범위, 투자자 유형, 최저자기자본).
# 이전 표는 이름 6개로 뭉쳐 있었고 투자중개업(2-1-1)을 30억원, 집합투자업(3-1-1)을
# 80억원으로 들고 있었다. 현행은 40억원·120억원이다. 여기 없는 단위(2-31-2~2-321-2,
# 4-121-1 이후, 등록업무 단위)는 원문 표에서 옮겨 넣기 전까지 산출을 거부한다.
LICENSE_UNITS: dict[str, tuple[str, str, str, float]] = {
    "1-1-1": ("투자매매업", "증권", _ALL, 500 * _E),
    "1-1-2": ("투자매매업", "증권", _PRO, 250 * _E),
    "1-11-1": ("투자매매업", "채무증권", _ALL, 200 * _E),
    "1-11-2": ("투자매매업", "채무증권", _PRO, 100 * _E),
    "1-111-1": ("투자매매업", "국채증권·지방채증권·특수채증권", _ALL, 75 * _E),
    "1-111-2": ("투자매매업", "국채증권·지방채증권·특수채증권", _PRO, 37.5 * _E),
    "1-12-1": ("투자매매업", "지분증권(집합투자증권 제외)", _ALL, 250 * _E),
    "1-12-2": ("투자매매업", "지분증권(집합투자증권 제외)", _PRO, 125 * _E),
    "1-13-1": ("투자매매업", "집합투자증권", _ALL, 50 * _E),
    "1-13-2": ("투자매매업", "집합투자증권", _PRO, 25 * _E),
    "11-1-1": (_EX, "증권", _ALL, 200 * _E),
    "11-1-2": (_EX, "증권", _PRO, 100 * _E),
    "11-11-1": (_EX, "채무증권", _ALL, 80 * _E),
    "11-11-2": (_EX, "채무증권", _PRO, 40 * _E),
    "11-111-1": (_EX, "국채증권·지방채증권·특수채증권", _ALL, 30 * _E),
    "11-111-2": (_EX, "국채증권·지방채증권·특수채증권", _PRO, 15 * _E),
    "11-112-1": (_EX, "사채권", _ALL, 40 * _E),
    "11-112-2": (_EX, "사채권", _PRO, 20 * _E),
    "11-12-1": (_EX, "지분증권(집합투자증권 제외)", _ALL, 100 * _E),
    "11-12-2": (_EX, "지분증권(집합투자증권 제외)", _PRO, 50 * _E),
    "11-13-1": (_EX, "집합투자증권", _ALL, 20 * _E),
    "11-13-2": (_EX, "집합투자증권", _PRO, 10 * _E),
    "11r-1r-1": (_EX, "법 제181조제1항제1호에 따른 증권", _ALL, 60 * _E),
    "12-112-1": ("투자매매업(인수업만)", "사채권", _ALL, 60 * _E),
    "12-112-2": ("투자매매업(인수업만)", "사채권", _PRO, 30 * _E),
    "1-2-1": ("투자매매업", "장내파생상품", _ALL, 100 * _E),
    "1-2-2": ("투자매매업", "장내파생상품", _PRO, 50 * _E),
    "1-21-1": ("투자매매업", "장내파생상품(주권 기초자산)", _ALL, 50 * _E),
    "1-21-2": ("투자매매업", "장내파생상품(주권 기초자산)", _PRO, 25 * _E),
    "1-3-1": ("투자매매업", "장외파생상품", _ALL, 900 * _E),
    "1-3-2": ("투자매매업", "장외파생상품", _PRO, 450 * _E),
    "1-31-1": ("투자매매업", "장외파생상품(주권 기초자산)", _ALL, 450 * _E),
    "1-31-2": ("투자매매업", "장외파생상품(주권 기초자산)", _PRO, 225 * _E),
    "1-32-1": ("투자매매업", "장외파생상품(주권 외 기초자산)", _ALL, 450 * _E),
    "1-32-2": ("투자매매업", "장외파생상품(주권 외 기초자산)", _PRO, 225 * _E),
    "1-321-1": ("투자매매업", "장외파생상품(통화·이자율 기초자산)", _ALL, 180 * _E),
    "1-321-2": ("투자매매업", "장외파생상품(통화·이자율 기초자산)", _PRO, 90 * _E),
    "1a-1-2": ("투자매매업", "상장주권 및 영 제7조의3①1·4호 매매체결대상상품",
               _PRO, 300 * _E),
    "1a-4-2": ("투자매매업", "영 제7조의3①2·3호 매매체결대상상품", _PRO, 150 * _E),
    "2-1-1": ("투자중개업", "증권", _ALL, 40 * _E),
    "2-1-2": ("투자중개업", "증권", _PRO, 20 * _E),
    "2r-1-2": ("투자중개업", "증권", _PRO, 5 * _E),
    "2l-1-1": ("투자중개업", "증권", _ALL, 10 * _E),
    "2l-1-2": ("투자중개업", "증권", _PRO, 5 * _E),
    "2-11-1": ("투자중개업", "채무증권", _ALL, 10 * _E),
    "2-11-2": ("투자중개업", "채무증권", _PRO, 5 * _E),
    "2-12-1": ("투자중개업", "지분증권(집합투자증권 제외)", _ALL, 10 * _E),
    "2-12-2": ("투자중개업", "지분증권(집합투자증권 제외)", _PRO, 5 * _E),
    "2-13-1": ("투자중개업", "집합투자증권", _ALL, 10 * _E),
    "2-13-2": ("투자중개업", "집합투자증권", _PRO, 5 * _E),
    "2-14-1": ("투자중개업", "수익증권(집합투자증권 제외)", _ALL, 10 * _E),
    "2-14-2": ("투자중개업", "수익증권(집합투자증권 제외)", _PRO, 5 * _E),
    "2-2-1": ("투자중개업", "장내파생상품", _ALL, 20 * _E),
    "2-2-2": ("투자중개업", "장내파생상품", _PRO, 10 * _E),
    "2-21-1": ("투자중개업", "장내파생상품(주권 기초자산)", _ALL, 10 * _E),
    "2-21-2": ("투자중개업", "장내파생상품(주권 기초자산)", _PRO, 5 * _E),
    "2-3-1": ("투자중개업", "장외파생상품", _ALL, 100 * _E),
    "2-3-2": ("투자중개업", "장외파생상품", _PRO, 50 * _E),
    "2-31-1": ("투자중개업", "장외파생상품(주권 기초자산)", _ALL, 50 * _E),
    "2i-11-2i": ("투자중개업", "채무증권", _PRO, 30 * _E),
    "3-1-1": ("집합투자업", "법 제229조제1호~제6호 집합투자기구", _ALL, 120 * _E),
    "3-11-1": ("집합투자업", "법 제229조제1호·제5호 집합투자기구", _ALL, 40 * _E),
    "3-12-1": ("집합투자업", "법 제229조제2호 집합투자기구", _ALL, 20 * _E),
    "3-13-1": ("집합투자업", "법 제229조제3호 집합투자기구", _ALL, 20 * _E),
    "3-15-1": ("집합투자업", "법 제229조제6호 집합투자기구", _ALL, 40 * _E),
    "4-1-1": ("신탁업", "법 제103조①1~7호 신탁재산", _ALL, 250 * _E),
    "4-1-2": ("신탁업", "법 제103조①1~7호 신탁재산", _PRO, 125 * _E),
    "4-11-1": ("신탁업", "법 제103조①1호 신탁재산", _ALL, 130 * _E),
    "4-11-2": ("신탁업", "법 제103조①1호 신탁재산", _PRO, 65 * _E),
    "4-12-1": ("신탁업", "법 제103조①2~7호 신탁재산", _ALL, 120 * _E),
    "4-12-2": ("신탁업", "법 제103조①2~7호 신탁재산", _PRO, 60 * _E),
}
LICENSE_MINIMUM_CAPITAL: dict[str, float] = {
    code: unit[3] for code, unit in LICENSE_UNITS.items()}

# 적기시정조치 등급의 세기 순서. 두 축(순자본비율·레버리지) 중 강한 쪽을 고른다.
ACTION_ORDER = ("해당없음", "경영개선권고", "경영개선요구", "경영개선명령")


@dataclass
class NetOperatingCapital:
    """영업용순자본: 순재산액 - 차감 + 가산."""
    total_assets: float
    total_liabilities: float
    deductions: pd.DataFrame        # item, amount
    additions: pd.DataFrame         # item, amount
    net_worth: float                # 자산 - 부채 (순재산액)
    total_deduction: float
    total_addition: float
    net_operating_capital: float


def _empty_detail() -> pd.DataFrame:
    return pd.DataFrame(columns=["component", "item", "amount", "signed_amount"])


@dataclass
class TotalRisk:
    """총위험액: 시장 + 신용 + 운영."""
    by_component: pd.DataFrame      # component, amount, method
    market_risk: float
    credit_risk: float
    operational_risk: float
    total: float
    # 서식 세부 (component, item, amount, signed_amount). 세부 없이 합계만 받았으면 빈 표다.
    detail: pd.DataFrame = field(default_factory=_empty_detail)


@dataclass
class OperationalRisk:
    """운영위험액 (제3-23조) = max(가, 나) ± 다 + 라.

    가. 영업별 영업이익 연평균 × 별표 9 위험값의 합 (제3-23조①1)
    나. 법정최소자기자본의 10% (제3-23조①2)
    다. 위험관리수준 평가등급에 따른 가감 (제3-23조⑤)
    라. 집합투자재산위험액
    """
    business_line_amount: float
    floor: float
    base: float
    grade: int | None
    grade_adjustment: float
    collective_investment_risk: float
    total: float


@dataclass
class Leverage:
    """레버리지비율 = 총자산 / 자기자본 (금융투자업규정 제3-6조4).

    총자산 = 재무상태표 자산총계 - 차감항목 + 가산항목, 자기자본 = 재무상태표
    자기자본 - 차감(대손준비금 등). 항목의 범위는 금융감독원장이 정한 서식을 따른다.
    """
    bs_total_assets: float
    asset_deductions: pd.DataFrame  # item, amount
    asset_additions: pd.DataFrame
    total_assets: float
    bs_equity: float
    equity_deductions: pd.DataFrame
    equity: float
    ratio: float                    # 배수 (5.00 = 500%)


@dataclass
class NCRResult:
    noc: NetOperatingCapital
    risk: TotalRisk
    required_capital: float             # 필요유지자기자본
    licenses: pd.DataFrame              # license, description, minimum_capital, requirement, source
    surplus: float                      # 영업용순자본 - 총위험액
    ncr: float                          # 순자본비율 (배수: 1.00 = 100%)
    action: str                         # 적기시정조치 등급 또는 "해당없음" (두 축 중 강한 쪽)
    early_warning: bool
    legacy_ncr: float = field(default=0.0)   # 舊 NCR (영업용순자본/총위험액)
    leverage: Leverage | None = None
    action_triggers: list[str] = field(default_factory=list)
    operational: OperationalRisk | None = None
    consecutive_net_loss: bool = False

    def passes(self) -> bool:
        return self.ncr >= NCR_MIN


# ---------------------------------------------------------------- 구성요소

def _items_frame(values: dict[str, float], names: Sequence[str]) -> pd.DataFrame:
    return pd.DataFrame({"item": list(names),
                         "amount": [float(values.get(i, 0.0)) for i in names]})


def compute_net_operating_capital(
    total_assets: float,
    total_liabilities: float,
    *,
    deductions: dict[str, float] | None = None,
    additions: dict[str, float] | None = None,
) -> NetOperatingCapital:
    """영업용순자본 = (자산 - 부채) - 차감항목 + 가산항목 (제3-11조①).

    항목 이름은 업무보고서 서식 그대로다(`references.NCR_DEDUCTION_ITEMS`,
    `NCR_ADDITION_ITEMS`). 미기재 항목은 0으로 두되, 표에는 전 항목을 남겨 무엇이
    반영되지 않았는지 보이게 한다 (누락과 0원을 구분할 수 있어야 한다).
    """
    if total_assets < 0 or total_liabilities < 0:
        raise ValueError("자산·부채는 음수일 수 없다")
    deductions = deductions or {}
    additions = additions or {}
    unknown = (set(deductions) - set(NCR_DEDUCTION_ITEMS)) | \
              (set(additions) - set(NCR_ADDITION_ITEMS))
    if unknown:
        raise ValueError(f"규정 외 차감·가산 항목: {sorted(unknown)}")

    ded = _items_frame(deductions, NCR_DEDUCTION_ITEMS)
    add = _items_frame(additions, NCR_ADDITION_ITEMS)
    if (ded["amount"] < 0).any() or (add["amount"] < 0).any():
        raise ValueError("차감·가산 항목은 음수일 수 없다 (부호 규약 위반)")

    net_worth = total_assets - total_liabilities
    d, a = float(ded["amount"].sum()), float(add["amount"].sum())
    return NetOperatingCapital(
        total_assets=total_assets, total_liabilities=total_liabilities,
        deductions=ded, additions=add, net_worth=net_worth,
        total_deduction=d, total_addition=a,
        net_operating_capital=net_worth - d + a,
    )


_RISK_ITEMS = {"시장위험액": NCR_MARKET_RISK_ITEMS, "신용위험액": NCR_CREDIT_RISK_ITEMS}


def risk_item_frame(component: str, items: dict[str, float]) -> pd.DataFrame:
    """시장·신용위험액 서식 세부 표. 빼는 항목(신용위험액 경감)은 signed_amount 가 음수다."""
    if component not in _RISK_ITEMS:
        raise ValueError(f"세부를 받는 위험액은 시장·신용뿐이다: {component}")
    names = _RISK_ITEMS[component]
    unknown = set(items) - set(names)
    if unknown:
        raise ValueError(f"규정 외 {component} 세부 항목: {sorted(unknown)}")
    df = _items_frame(items, names)
    if (df["amount"] < 0).any():
        raise ValueError(f"{component} 세부 금액은 음수일 수 없다 (경감은 양수로 적는다)")
    sign = np.where(df["item"].isin(NCR_CREDIT_RISK_DEDUCTING), -1.0, 1.0)
    df.insert(0, "component", component)
    df["signed_amount"] = df["amount"] * sign
    return df


def sum_risk_items(component: str, items: dict[str, float]) -> float:
    """서식 세부 금액의 합 (신용위험액 경감은 뺀다)."""
    return float(risk_item_frame(component, items)["signed_amount"].sum())


def compute_total_risk(market_risk: float, credit_risk: float,
                       operational_risk: float,
                       *, methods: dict[str, str] | None = None,
                       detail: dict[str, dict[str, float]] | None = None) -> TotalRisk:
    """총위험액 = 시장 + 신용 + 운영 위험액 (단순합, 분산효과 미인정).

    `detail` 을 주면 시장·신용위험액의 서식 세부를 싣고, 세부 합이 합계와 0.5원
    넘게 어긋나면 거부한다. 어긋난 채로 실으면 표와 합계가 서로 다른 값을 말한다.
    """
    vals = {"시장위험액": market_risk, "신용위험액": credit_risk,
            "운영위험액": operational_risk}
    if any(v < 0 for v in vals.values()):
        raise ValueError("위험액은 음수일 수 없다")
    methods = methods or {}
    df = pd.DataFrame({
        "component": list(vals),
        "amount": [float(v) for v in vals.values()],
        "method": [methods.get(k, "-") for k in vals],
    })
    frames = []
    for comp, items in (detail or {}).items():
        f = risk_item_frame(comp, items)
        gap = float(f["signed_amount"].sum()) - float(vals[comp])
        if abs(gap) > 0.5:
            raise ValueError(f"{comp} 합계 {vals[comp]:,.0f} 와 세부 합 "
                             f"{f['signed_amount'].sum():,.0f} 가 다르다")
        frames.append(f)
    return TotalRisk(by_component=df, market_risk=float(market_risk),
                     credit_risk=float(credit_risk),
                     operational_risk=float(operational_risk),
                     total=float(sum(vals.values())),
                     detail=(pd.concat(frames, ignore_index=True) if frames
                             else _empty_detail()))


def business_line_operational_risk(
        income_by_line: dict[str, Sequence[float]]) -> float:
    """제3-23조①1: 영업별 최근 3년 영업이익의 연평균 × 별표 9 위험값의 합.

    영업이익은 1종 금융투자업자의 경우 판매비와 관리비를 차감하지 않은 값이다.
    값은 오래된 해부터 연도별로 준다. 3년이 안 되면 있는 해의 연평균을 쓴다(①3의
    3년 환산과 같다). 월 단위 기간이면 기간 영업이익 ÷ 개월 수 × 12 로 연환산해
    준다. 3년 연평균이 음수인 영업은 0으로 보며 연도별 값에 먼저 0을 씌우지 않는다
    (금감원 「금융투자업자의 NCR 산정기준 해설」 2018.1, 예시 42: 영업 간 상계 방지).
    """
    total = 0.0
    for line, years in income_by_line.items():
        if line not in NCR_OP_RISK_WEIGHTS:
            raise ValueError(f"별표 9 에 없는 영업: {line}")
        ys = [float(y) for y in years]
        if not 1 <= len(ys) <= 3:
            raise ValueError(f"{line}: 최근 1~3년 연도별 영업이익을 준다 ({len(ys)}개)")
        total += max(sum(ys) / len(ys), 0.0) * NCR_OP_RISK_WEIGHTS[line]
    return total


def compute_operational_risk(
    *,
    legal_minimum_capital: float,
    business_line_amount: float | None = None,
    business_line_income: dict[str, Sequence[float]] | None = None,
    risk_grade: int | None = None,
    grade_adjustment: float | None = None,
    collective_investment_risk: float = 0.0,
) -> OperationalRisk:
    """운영위험액 = max(영업이익 기준, 법정최소자기자본 10%) ± 등급 조정 + 집합투자재산위험액.

    영업이익 기준은 위험값을 곱해 합한 금액(`business_line_amount`)이나 영업별 연도
    영업이익(`business_line_income`) 중 하나로 준다. 등급 조정은 평가등급(`risk_grade`,
    1~10)을 주면 조정값을 max(가, 나)에 곱하고, 공시처럼 금액(`grade_adjustment`)만
    있으면 그 금액을 쓴다. 둘 다 주면 어느 쪽이 맞는지 모르므로 거부한다.
    법정최소자기자본은 최근 1년간 실제 영위한 업무단위로 정하고, 종합금융투자사업자의
    단기금융업 금액을 더한다 (NCR 산정기준 해설 2018.1, 운영위험액 산정방법 ②).
    """
    if (business_line_amount is None) == (business_line_income is None):
        raise ValueError("영업이익 기준은 금액과 영업별 영업이익 중 하나만 준다")
    if risk_grade is not None and grade_adjustment is not None:
        raise ValueError("위험관리등급과 가감액을 함께 줄 수 없다")
    if not legal_minimum_capital > 0:
        raise ValueError("법정최소자기자본은 양수여야 한다")
    if collective_investment_risk < 0:
        raise ValueError("집합투자재산위험액은 음수일 수 없다")
    amount = (float(business_line_amount) if business_line_amount is not None
              else business_line_operational_risk(business_line_income))
    if amount < 0:
        raise ValueError("영업별 영업이익 기준 금액은 음수일 수 없다")
    floor = NCR_OP_RISK_FLOOR_RATE * float(legal_minimum_capital)
    base = max(amount, floor)
    if risk_grade is not None:
        if risk_grade not in NCR_OP_RISK_GRADE_ADJUSTMENT:
            raise ValueError(f"위험관리수준 평가등급은 1~10 이다: {risk_grade}")
        adj = base * NCR_OP_RISK_GRADE_ADJUSTMENT[risk_grade]
    else:
        adj = float(grade_adjustment or 0.0)
    total = base + adj + float(collective_investment_risk)
    if total < 0:
        raise ValueError("운영위험액이 음수가 된다: 가감액을 확인한다")
    return OperationalRisk(
        business_line_amount=amount, floor=floor, base=base, grade=risk_grade,
        grade_adjustment=adj,
        collective_investment_risk=float(collective_investment_risk),
        total=total)


def required_capital(licenses: list[str] | dict[str, float]
                     ) -> tuple[float, pd.DataFrame]:
    """필요유지자기자본 = Σ (인가업무 단위별 최저자기자본 × 70%).

    목록을 주면 시행령 별표 1 단위코드로 찾는다(`LICENSE_UNITS`). dict를 주면 그
    값을 **최저자기자본**으로 보고 동일하게 70%를 적용하며 출처를 '수기입력'으로
    남긴다(등록업무 단위나 단위 구성이 공시되지 않은 합계). 분모가 0이나 음수가
    되면 비율의 부호가 뒤집혀 자본부족 회사가 통과로 표시되므로, 모든 값을 양수로
    강제한다.
    """
    if isinstance(licenses, dict):
        table = {k: float(v) for k, v in licenses.items()}
        desc = {k: "수기입력 (단위 표 밖)" for k in table}
        source = "수기입력"
    else:
        unknown = set(licenses) - set(LICENSE_UNITS)
        if unknown:
            raise ValueError(f"미등록 인가업무 단위: {sorted(unknown)}")
        if len(set(licenses)) != len(licenses):
            raise ValueError("같은 인가업무 단위를 두 번 셀 수 없다")
        table = {lic: LICENSE_MINIMUM_CAPITAL[lic] for lic in licenses}
        desc = {lic: " · ".join(LICENSE_UNITS[lic][:3]) for lic in licenses}
        source = "시행령 별표 1"
    if not table:
        raise ValueError("인가업무 단위가 없다: 필요유지자기자본 분모가 0")
    bad = {k: v for k, v in table.items() if not (float(v) > 0)}
    if bad:
        raise ValueError(
            f"최저자기자본은 양수여야 한다 (분모 부호 역전 방지): {sorted(bad)}")

    df = pd.DataFrame({
        "license": list(table),
        "description": [desc[k] for k in table],
        "minimum_capital": [float(v) for v in table.values()],
    })
    df["requirement"] = df["minimum_capital"] * MAINTENANCE_FACTOR
    df["source"] = source
    total = float(df["requirement"].sum())
    if total <= 0:
        raise ValueError("필요유지자기자본 합계가 비양수: 산출 불가")
    return total, df


def compute_leverage(bs_total_assets: float, bs_equity: float, *,
                     asset_deductions: dict[str, float] | None = None,
                     asset_additions: dict[str, float] | None = None,
                     equity_deductions: dict[str, float] | None = None) -> Leverage:
    """레버리지비율 = (자산총계 - 차감 + 가산) / (자기자본 - 차감).

    항목 이름은 서식을 따르며 금액은 양수로 적는다. 자기자본이 0 이하이면 비율이
    의미를 잃으므로 거부한다.
    """
    frames = {}
    for name, items in (("asset_deductions", asset_deductions),
                        ("asset_additions", asset_additions),
                        ("equity_deductions", equity_deductions)):
        items = items or {}
        if any(float(v) < 0 for v in items.values()):
            raise ValueError("레버리지 차감·가산 항목은 음수일 수 없다")
        frames[name] = pd.DataFrame({"item": list(items),
                                     "amount": [float(v) for v in items.values()]})
    total_assets = (float(bs_total_assets)
                    - float(frames["asset_deductions"]["amount"].sum())
                    + float(frames["asset_additions"]["amount"].sum()))
    equity = float(bs_equity) - float(frames["equity_deductions"]["amount"].sum())
    if equity <= 0:
        raise ValueError("레버리지비율 분모(자기자본)가 0 이하다")
    if total_assets < 0:
        raise ValueError("레버리지 총자산이 음수다: 차감항목을 확인한다")
    return Leverage(bs_total_assets=float(bs_total_assets),
                    asset_deductions=frames["asset_deductions"],
                    asset_additions=frames["asset_additions"],
                    total_assets=total_assets, bs_equity=float(bs_equity),
                    equity_deductions=frames["equity_deductions"],
                    equity=equity, ratio=total_assets / equity)


def prompt_action_grade(ncr: float) -> str:
    """순자본비율 축의 적기시정조치 등급. 낮은 임계부터 확인해 가장 강한 조치를 반환."""
    for grade in ("경영개선명령", "경영개선요구", "경영개선권고"):
        if ncr < NCR_PROMPT_ACTION[grade]:
            return grade
    return "해당없음"


def leverage_action_grade(leverage: float, *,
                          consecutive_net_loss: bool = False) -> str:
    """레버리지비율 축 (별표 10의2): 기준을 **초과**하면 해당 조치다."""
    th = (NCR_LEVERAGE_PROMPT_ACTION_LOSS if consecutive_net_loss
          else NCR_LEVERAGE_PROMPT_ACTION)
    for grade in ("경영개선요구", "경영개선권고"):
        if leverage > th[grade]:
            return grade
    return "해당없음"


def prompt_action(ncr: float, leverage: float | None = None, *,
                  consecutive_net_loss: bool = False) -> tuple[str, list[str]]:
    """두 축 중 강한 조치와 그 발동 사유. 레버리지가 없으면 순자본비율 축만 본다."""
    grade = prompt_action_grade(ncr)
    triggers = [] if grade == "해당없음" else [f"순자본비율 {ncr:.2%}: {grade}"]
    if leverage is not None:
        lev = leverage_action_grade(leverage,
                                    consecutive_net_loss=consecutive_net_loss)
        if lev != "해당없음":
            triggers.append(f"레버리지비율 {leverage:.0%}: {lev}")
            if ACTION_ORDER.index(lev) > ACTION_ORDER.index(grade):
                grade = lev
    return grade, triggers


def compute_ncr(
    total_assets: float,
    total_liabilities: float,
    *,
    market_risk: float,
    credit_risk: float,
    operational_risk: float | OperationalRisk,
    licenses: list[str] | dict[str, float],
    deductions: dict[str, float] | None = None,
    additions: dict[str, float] | None = None,
    risk_methods: dict[str, str] | None = None,
    risk_detail: dict[str, dict[str, float]] | None = None,
    leverage: Leverage | None = None,
    consecutive_net_loss: bool = False,
) -> NCRResult:
    """순자본비율 = (영업용순자본 - 총위험액) / 필요유지자기자본.

    운영위험액은 금액이나 `compute_operational_risk` 결과로 준다. 결과로 주면 산식
    구성(가~라)이 함께 실린다. 레버리지를 주면 적기시정조치를 두 축으로 판정한다.
    """
    noc = compute_net_operating_capital(
        total_assets, total_liabilities,
        deductions=deductions, additions=additions)
    op = operational_risk if isinstance(operational_risk, OperationalRisk) else None
    risk = compute_total_risk(market_risk, credit_risk,
                              op.total if op else operational_risk,
                              methods=risk_methods, detail=risk_detail)
    req, lic_df = required_capital(licenses)

    surplus = noc.net_operating_capital - risk.total
    ncr = surplus / req
    legacy = (noc.net_operating_capital / risk.total) if risk.total > 0 else float("inf")
    action, triggers = prompt_action(
        ncr, leverage.ratio if leverage is not None else None,
        consecutive_net_loss=consecutive_net_loss)
    return NCRResult(
        noc=noc, risk=risk, required_capital=req, licenses=lic_df,
        surplus=surplus, ncr=ncr,
        action=action,
        early_warning=ncr < NCR_EARLY_WARNING,
        legacy_ncr=legacy,
        leverage=leverage, action_triggers=triggers, operational=op,
        consecutive_net_loss=consecutive_net_loss,
    )


# ---------------------------------------------------------------- 데모 합성

def synthesise_securities_firm(result, *, seed: int = 42) -> dict:
    """은행 포트폴리오 기반 합성 증권사 재무구조: **예시용**.

    하니스의 기본 포트폴리오는 은행 북이므로, NCR 산출 구조를 보이기 위해
    자산 규모를 축소 스케일링해 증권사 형태로 변환한다. 실제 증권사 재무제표가
    아니며 규제 제출용으로 쓸 수 없다.
    """
    cap = result.meta["capital"]
    return synthesise_securities_firm_from_parts(
        float(cap.total), float(result.portfolio_summary["ead"].sum()),
        float(result.ecl["total"]), seed=seed)


def synthesise_securities_firm_from_parts(total_capital: float, total_ead: float,
                                          ecl_total: float, *,
                                          seed: int = 42) -> dict:
    """`synthesise_securities_firm` 의 부품 버전. 파이프라인이 결과 객체를 다
    조립하기 전에 같은 입력으로 부른다. 두 함수가 다른 수를 내면 화면과 2선이
    갈라지므로, 위 함수는 이쪽으로 위임만 한다.
    """
    rng = np.random.default_rng(seed)
    ead = float(total_ead)

    # 증권사 규모로 축소 (은행 북 대비 약 12%): 예시 스케일.
    scale = 0.12
    total_assets = ead * scale
    equity = float(total_capital) * scale
    total_liabilities = total_assets - equity

    # 차감항목: 자기자본 대비 관행적 비중 범위에서 결정론적으로 배분 (서식 항목명).
    ded_share = {"유형자산": 0.08, "특수관계인 채권등": 0.02,
                 "임차보증금 및 전세권 금액": 0.03,
                 "선급금, 선급법인세, 이연법인세자산 및 선급비용": 0.03,
                 "기타 차감항목": 0.02}
    deductions = {k: equity * v for k, v in ded_share.items()}
    additions = {"후순위차입금": equity * 0.10,
                 "유동자산 대손충당금": float(ecl_total) * scale,
                 "자산평가이익": equity * 0.01}

    # 위험액: 시장은 트레이딩 자산 기준, 신용은 EAD 기준, 운영은 영업규모 기준.
    market_risk = total_assets * 0.030
    credit_risk = total_assets * 0.018
    operational_risk = total_assets * 0.006

    return {
        "total_assets": total_assets,
        "total_liabilities": total_liabilities,
        "deductions": deductions,
        "additions": additions,
        "market_risk": market_risk,
        "credit_risk": credit_risk,
        "operational_risk": operational_risk,
        # 인수업 포함 투자매매(1-1-1)·투자중개(2-1-1)·신탁(4-1-1). 1-1-1 은 인수업
        # 제외 단위(11-1-1)를 포함하므로 둘을 함께 세지 않는다.
        "licenses": ["1-1-1", "2-1-1", "4-1-1"],
        "risk_methods": {"시장위험액": "표준방법 (예시)",
                         "신용위험액": "표준방법 (예시)",
                         "운영위험액": "기초지표법 (예시)"},
    }


def compute_ncr_from_result(result, *, seed: int = 42) -> NCRResult:
    """PipelineResult에서 합성 증권사 NCR 산출 (예시, 규제 제출용 아님).

    파이프라인이 이미 산출해 `result.ncr` 에 실었으면 그것을 돌려준다. 다시
    계산하면 2선이 본 값과 화면이 본 값이 두 벌이 된다.
    """
    cached = getattr(result, "ncr", None)
    if cached is not None:
        return cached
    inputs = synthesise_securities_firm(result, seed=seed)
    return _compute_from_inputs(inputs)


def compute_ncr_from_parts(total_capital: float, total_ead: float,
                           ecl_total: float, *, seed: int = 42) -> NCRResult:
    """파이프라인용. 결과 객체 없이 같은 합성 입력으로 NCR 을 산출한다."""
    return _compute_from_inputs(synthesise_securities_firm_from_parts(
        total_capital, total_ead, ecl_total, seed=seed))


def _compute_from_inputs(inputs: dict) -> NCRResult:
    return compute_ncr(
        inputs["total_assets"], inputs["total_liabilities"],
        market_risk=inputs["market_risk"],
        credit_risk=inputs["credit_risk"],
        operational_risk=inputs["operational_risk"],
        licenses=inputs["licenses"],
        deductions=inputs["deductions"],
        additions=inputs["additions"],
        risk_methods=inputs["risk_methods"],
    )


def reconcile_prior_period(current: NCRResult, prior: NCRResult) -> pd.DataFrame:
    """전기 대비 대사 (SEC-NCR-004): 구성요소별 증감과 비율 기여도."""
    rows = [
        ("영업용순자본", prior.noc.net_operating_capital,
         current.noc.net_operating_capital),
        ("  자산총액", prior.noc.total_assets, current.noc.total_assets),
        ("  부채총액", prior.noc.total_liabilities, current.noc.total_liabilities),
        ("  차감항목", prior.noc.total_deduction, current.noc.total_deduction),
        ("  가산항목", prior.noc.total_addition, current.noc.total_addition),
        ("총위험액", prior.risk.total, current.risk.total),
        ("  시장위험액", prior.risk.market_risk, current.risk.market_risk),
        ("  신용위험액", prior.risk.credit_risk, current.risk.credit_risk),
        ("  운영위험액", prior.risk.operational_risk, current.risk.operational_risk),
        ("필요유지자기자본", prior.required_capital, current.required_capital),
    ]
    df = pd.DataFrame(rows, columns=["항목", "전월", "당월"])
    df["증감"] = df["당월"] - df["전월"]
    # 비율 기여도: 필요유지자기자본이 바뀌면 단순 배분이 성립하지 않으므로
    # 분모 불변 가정 하의 근사임을 열 이름에 남긴다.
    df["NCR 기여(%p, 분모불변 가정)"] = np.where(
        df["항목"].isin(["영업용순자본", "총위험액"]),
        np.where(df["항목"] == "영업용순자본", 1.0, -1.0)
        * df["증감"] / current.required_capital * 100,
        np.nan)
    return df
