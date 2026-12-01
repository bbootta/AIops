"""Single source of truth for regulatory constants and citations.

Every Basel III / IFRS 9 / 금감원 threshold the harness uses is defined here
with its source paragraph attached, so a) thresholds drift in one place when a
standard changes, b) every quantitative validation check can cite its source
in the결재 report, c) auditors can trace each number back to a paragraph.

Sections cited:
  Basel III Consolidated Framework (BCBS, https://www.bis.org/basel_framework/)
    CRE10  – Calculation of RWA, overview
    CRE20  – Standardised approach for credit RWA (ECRA variant)
    CRE22  – Credit risk mitigation (CRM) — supervisory haircuts
    CRE31  – IRB risk weight functions (Vasicek/Gordy ASRF)
    CRE32  – PD / LGD / EAD parameters and floors
    LEV10  – Leverage ratio (3% Tier1 / EM)
    MAR20  – Market risk — simplified standardised approach
    OPE25  – Operational risk — Standardised Measurement Approach (SMA)
    RBC20  – Capital buffers (CCB 2.5%, CCyB, D-SIB)
    RBC30  – Output floor (72.5% fully phased in)

  IFRS 9 Financial Instruments (IASB)
    5.5.3   – 12-month ECL (Stage 1)
    5.5.5   – Lifetime ECL (Stage 2)
    5.5.7   – Significant Increase in Credit Risk (SICR)
    5.5.17  – Probability-weighted, forward-looking
    B5.5.42 – Multiple economic scenarios

  금융감독원 (FSS / KR)
    은행업감독업무시행세칙 (감독세칙)
      § 자본적정성 — CET1/T1/Total 최저비율 + 자본보전버퍼 2.5%
      § 신용공여한도 — 동일차주 25%, 동일인 20% of Tier1 (은행법 §35)
      § 대손충당금 적립기준 — IFRS9 정합
      § 스트레스테스트 가이드라인 — baseline/adverse/severe
      § 신용평가모형 — 변별력(Gini) 및 안정성(PSI) 기준

  Academic
    Vasicek O. (2002) "The Distribution of Loan Portfolio Value"
    Gordy M. (2003) "A Risk-Factor Model Foundation for Ratings-Based Capital"
    Hosmer D., Lemeshow S. (1980) — GOF test used here for PD calibration
    BCBS WP14 (2005) — Studies on the Validation of IRB Systems
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Citation:
    """A (regulatory) source paragraph attached to a constant or check."""
    standard: str   # e.g. "Basel III"
    section: str    # e.g. "CRE31.5"
    note: str = ""

    def __str__(self) -> str:
        base = f"{self.standard} {self.section}"
        return f"{base} — {self.note}" if self.note else base


# ============================================================================
# Capital adequacy — Pillar 1 minima and buffers
# ============================================================================

BIS_MIN_CET1 = 0.045        # Basel III CRE10.4 / 감독세칙 자본적정성
BIS_MIN_TIER1 = 0.060
BIS_MIN_TOTAL = 0.080

CAPITAL_CONSERVATION_BUFFER = 0.025      # RBC20.1
COUNTERCYCLICAL_BUFFER_RANGE = (0.0, 0.025)  # RBC20 (national)
DSIB_BUFFER_RANGE = (0.0, 0.02)          # RBC40 / 금감원 시스템적중요은행 가산

LEVERAGE_MIN_RATIO = 0.03                # LEV10.6
GSIB_LEVERAGE_ADDON = 0.005              # LEV40 (50% of buffer)

OUTPUT_FLOOR_FULLY_LOADED = 0.725        # RBC30.1 (2028 phased-in)
OUTPUT_FLOOR_PHASE_IN = {                # RBC30.5 transition schedule
    2023: 0.500, 2024: 0.550, 2025: 0.600,
    2026: 0.650, 2027: 0.700, 2028: 0.725,
}

CITE_BIS_MIN = Citation("Basel III", "CRE10.4 / 감독세칙",
                        "CET1 4.5% + Tier1 6.0% + Total 8.0%")
CITE_CCB = Citation("Basel III", "RBC20.1", "자본보전버퍼 2.5% (상시)")
CITE_LEVERAGE = Citation("Basel III", "LEV10.6", "Leverage ratio ≥ 3.0%")
CITE_OUTPUT_FLOOR = Citation("Basel III", "RBC30.1",
                              "Output floor 72.5% (2028 fully phased in)")


# ============================================================================
# Credit RWA — IRB / SA
# ============================================================================

PD_FLOOR_BPS = 5                         # BCBS d424 (2017) Basel III finalisation:
                                         # PD 하한 5bp (AIRB corporate/bank 및 대부분 retail).
                                         # 직전 CRE32.5 3bp 기준을 대체.
LGD_FLOOR_UNSECURED_CORP = 0.25          # CRE32 FIRB unsecured senior
LGD_FLOOR_MORTGAGE = 0.05                # CRE32 residential mortgage
MATURITY_FLOOR_YEARS = 1.0               # CRE31.6
MATURITY_CAP_YEARS = 5.0                 # CRE31.6
CONFIDENCE_LEVEL = 0.999                 # CRE31.4 (G(0.999))

DEFAULT_DPD_THRESHOLD = 90               # CRE36.69 + IFRS 9 5.5.5 + 감독세칙
SICR_DPD_THRESHOLD = 30                  # IFRS 9 5.5.11 rebuttable presumption

CITE_PD_FLOOR = Citation("Basel III", "CRE32.5 / BCBS d424",
                          "PD 하한 5bp (2017년 최종안에서 3bp→5bp 상향)")
CITE_MATURITY = Citation("Basel III", "CRE31.6", "M floored at 1y, capped at 5y")
CITE_DEFAULT_90DPD = Citation("Basel III / IFRS 9", "CRE36.69 / 5.5.5",
                              "90일 이상 연체 시 부도/Stage 3")
CITE_SICR = Citation("IFRS 9", "5.5.11",
                     "SICR rebuttable presumption: 30 DPD")
CITE_IRB_FORMULA = Citation("Basel III", "CRE31.5",
                            "Vasicek ASRF risk-weight function")


# ============================================================================
# IFRS 9 — ECL
# ============================================================================

IFRS9_SICR_PD_MULTIPLE = 2.0             # 5.5.7 (entity-specific; 2x is common KR practice)
IFRS9_FORECAST_HORIZON_YEARS = 3         # 5.5.17 reasonable-and-supportable
IFRS9_REVERSION_DECAY = 0.5              # post-horizon revert to TTC

CITE_IFRS9_STAGE1 = Citation("IFRS 9", "5.5.3", "Stage 1 → 12-month ECL")
CITE_IFRS9_STAGE2 = Citation("IFRS 9", "5.5.5", "Stage 2 (SICR) → lifetime ECL")
CITE_IFRS9_FORWARD = Citation("IFRS 9", "B5.5.42",
                               "Probability-weighted multiple scenarios")
CITE_VASICEK = Citation("Vasicek (2002)", "—",
                        "One-factor Gaussian model for PIT PD transform")


# ============================================================================
# 금감원 — 신용공여한도 (large exposure)
# ============================================================================

SINGLE_OBLIGOR_LIMIT_PCT_TIER1 = 0.25    # 은행법 §35 / 감독세칙
SINGLE_PERSON_LIMIT_PCT_TIER1 = 0.20

CITE_OBLIGOR_LIMIT = Citation("은행법", "§35",
                              "동일차주 신용공여 한도 Tier1의 25%")


# ============================================================================
# PD model validation — 변별력 / 안정성 / 캘리브레이션
# ============================================================================

# Discrimination thresholds.  Supervisory practice (BCBS WP14, ECB SREP, 금감원
# 신용평가모형 검증 가이드) treats Gini in tiers rather than a single cliff:
#   < 0.20  : poor — model has essentially no usable signal → FAIL
#   0.20–0.40: acceptable but weak; requires monitoring & improvement → WARN
#   ≥ 0.40  : good → PASS
GINI_MIN_ACCEPTABLE = 0.20
GINI_MIN_GOOD = 0.40

# Population Stability Index thresholds (industry standard).
PSI_STABLE = 0.10                        # < 0.10 stable
PSI_MINOR_SHIFT = 0.25                   # 0.10–0.25 minor, > 0.25 major shift

# Hosmer-Lemeshow calibration acceptance (95% confidence).
HL_P_VALUE_MIN = 0.05

CITE_GINI = Citation("BCBS WP14 / 감독세칙", "—",
                     "PD 모형 변별력 Gini ≥ 0.40 양호")
CITE_PSI = Citation("Industry standard", "—",
                    "PSI < 0.10 안정, 0.10–0.25 경미, > 0.25 중대 이동")
CITE_HL = Citation("Hosmer-Lemeshow (1980)", "—",
                   "PD 캘리브레이션 χ² 검정, p ≥ 0.05 양호")


# ============================================================================
# Concentration risk
# ============================================================================

HHI_HIGH = 0.18                          # DOJ/FTC analog; supervisory practice
HHI_VERY_HIGH = 0.25

CITE_HHI = Citation("US DOJ/FTC Horizontal Merger Guidelines", "—",
                    "HHI > 0.18 highly concentrated; supervisory practice "
                    "for portfolio diversification reviews")


# ============================================================================
# RAPM
# ============================================================================

RAPM_HURDLE_RATE = 0.10                  # cost of equity benchmark


# ============================================================================
# ALM — IRRBB (interest rate risk in the banking book)
# ============================================================================

# 금리충격 폭(bp)은 **이 파일에 없다.** 통화별 값은 은행업감독업무시행세칙
# [별표 9-1] <표5>(개정 2026.1.29)의 규제표이고, 그 표를 적재하는 곳은 원장
# 빌더 `alm.curves.build_rate_shock_param` 한 군데다. 여기 상수를 두면 원장을
# 채워도 감응도·화면이 옛 상수로 계속 나눠 두 벌이 어긋난다. 아래 이름은 그
# 원장을 읽어 주는 계승 접근자다.
#
# 정정 이력 두 건.
#   1. 초기 판은 200/300/150을 "USD reference calibration을 보수적 기본값으로
#      쓴다"고 적었다. 사실과 반대이며 USD 대용은 과소산출이었다.
#   2. 직전 판은 계정을 d368_2016으로 두었다. 그 계정의 KRW 300/400/200은
#      d578(2024.7)이 대체한 폐지값이다. 현행 계정은 별표9의1_2026이며 KRW는
#      평행 225 · 단기 350 · 장기 225다.
IRRBB_SHOCK_LEDGER_CCY = "KRW"           # 계승 이름이 가리키는 통화


def _headline_framework() -> str:
    """헤드라인 계정명을 원장 모듈에서 읽는다. 이름을 여기 다시 적으면 계정이
    바뀔 때 감응도 화면만 옛 계정을 계속 가리킨다."""
    from risk_lib.alm.curves import HEADLINE_FRAMEWORK_VERSION
    return HEADLINE_FRAMEWORK_VERSION


_IRRBB_SHOCK_ATTRS = {
    "IRRBB_SHOCK_PARALLEL_BP": "parallel",
    "IRRBB_SHOCK_SHORT_BP": "short",
    "IRRBB_SHOCK_LONG_BP": "long",
}


def irrbb_shock_bp(shock_type: str, *,
                   ccy: str = IRRBB_SHOCK_LEDGER_CCY,
                   framework_version: str | None = None) -> int:
    """`alm_rate_shock_param` 원장의 충격폭(bp).

    원장에 값이 없으면 예외를 낸다. 기본값으로 대신 채우면 근거 없는 절대수준이
    조용히 산출에 들어간다.
    """
    from risk_lib.alm.curves import build_rate_shock_param
    import pandas as pd

    framework_version = framework_version or _headline_framework()
    sp = build_rate_shock_param()
    hit = sp[(sp["framework_version"] == framework_version)
             & (sp["ccy"] == ccy) & (sp["shock_type"] == shock_type)]
    if hit.empty or pd.isna(hit.iloc[0]["shock_bp"]):
        raise LookupError(
            f"alm_rate_shock_param에 {framework_version}/{ccy}/{shock_type}의 "
            "충격폭이 없다 — 원장을 채우기 전까지 이 수치는 산출에 쓸 수 없다")
    return int(hit.iloc[0]["shock_bp"])


def irrbb_decay_x(framework_version: str | None = None) -> float:
    """S_short(t) = e^{−t/x}의 x. `alm_scenario_def.decay_x`에서 읽는다.

    시나리오 구성식은 계정마다 다르지 않다 — d578이 재조정한 것은 <표5>의
    통화별 충격폭뿐이다. 인자는 호출부 서명 호환을 위해 남기고 쓰지 않는다.
    """
    from risk_lib.alm.curves import build_scenario_def

    xs = {float(v) for v in build_scenario_def()["decay_x"]}
    if len(xs) != 1:
        raise ValueError(f"alm_scenario_def의 decay_x가 여럿이다 {sorted(xs)}")
    return xs.pop()


def __getattr__(name: str):
    """계승 이름(IRRBB_SHOCK_*_BP · IRRBB_SHOCK_DECAY_X)을 원장으로 잇는다.

    `sensitivity.py`가 ΔEVE를 임의 충격폭으로 환산할 때 이 이름으로 나눈다.
    상수로 남겨 두면 원장의 충격폭이 바뀌어도 환산 분모가 따라가지 않아 감응도
    화면이 산출과 어긋난다. 지연 import라 references를 부르는 쪽이 ALM 모듈
    적재 비용을 항상 물지는 않는다.
    """
    if name in _IRRBB_SHOCK_ATTRS:
        return irrbb_shock_bp(_IRRBB_SHOCK_ATTRS[name])
    if name == "IRRBB_SHOCK_DECAY_X":
        return irrbb_decay_x()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# 아웃라이어 기준 — ΔEVE로 산출한 총 금리리스크 대 **기본자본(Tier 1)의 15%**.
# 「은행업감독업무시행세칙」 [별표 9-1] 제21항 나 원문확인. 분모는 기본자본이고
# 총자기자본이 아니다. 초과 시 제21항 다에 따라 초과 원인과 대책을 감독원장에게
# 보고해야 한다.
#
# 정정 이력: 직전 판은 국내기준을 "[별표 9의1] 제27항 자기자본의 20% · 금리
# VaR"이라고 적었다. 그것은 2014년 개정본이며 2019.11.29. 개정으로 폐지됐다.
# 현행은 ΔEVE 체계이고 국내기준과 BCBS 기준이 같은 15%·기본자본이다.
IRRBB_OUTLIER_EVE_PCT_TIER1 = 0.15
IRRBB_EARLY_WARNING_PCT_TIER1 = 0.12     # internal early-warning level

# 초과 시의 조치 의무. 판정만 원장에 남기고 의무를 남기지 않으면 결재선이
# 무엇을 해야 하는지가 산출물 밖에 있게 된다.
IRRBB_OUTLIER_DUTY = (
    "기본자본의 15%를 초과하면 금리리스크가 과도한 것으로 간주한다. 헤지거래 "
    "또는 포지션 조정으로 리스크를 축소하거나 추가적인 자기자본을 보유해야 "
    "하고([별표 9-1] 제21항 나), 초과 원인과 대책을 감독원장에게 보고해야 "
    "한다(제21항 다).")

CITE_IRRBB = Citation(
    "은행업감독업무시행세칙", "[별표 9-1] (개정 2026.1.29)",
    "6개 표준 금리충격 시나리오, ΔEVE/ΔNII. 통화별 충격폭은 <표5> "
    "(KRW 평행 225 · 단기 350 · 장기 225)이며 BCBS d578 [SRP31.90] Table 2와 "
    "21개 통화 전건 같다")
CITE_IRRBB_OUTLIER = Citation(
    "은행업감독업무시행세칙", "[별표 9-1] 제21항 나·다",
    "ΔEVE로 산출한 총 금리리스크가 기본자본(Tier 1)의 15%를 초과하면 과도한 "
    "것으로 간주하고 초과 원인·대책을 감독원장에게 보고")


# ============================================================================
# ALM — LCR (Liquidity Coverage Ratio)
# ============================================================================

LCR_MIN = 1.00                           # LCR20.1 — 100% 상시
LCR_L2_CAP = 0.40                        # LCR30 — Level 2 ≤ 40% of HQLA
LCR_L2B_CAP = 0.15                       # LCR30 — Level 2B ≤ 15% of HQLA
LCR_HAIRCUT_L2A = 0.15                   # LCR30
LCR_HAIRCUT_L2B = 0.50                   # LCR30 (보수적 단일 적용)
LCR_INFLOW_CAP = 0.75                    # LCR40 — inflows ≤ 75% of outflows

# Run-off rates (LCR40).
LCR_RUNOFF = {
    "retail_stable": 0.05,
    "retail_less_stable": 0.10,
    "corporate_operational": 0.25,
    "corporate_non_operational": 0.40,
    "wholesale_fi_unsecured": 1.00,
    "secured_funding_l1": 0.00,
    "secured_funding_other": 0.25,
    "committed_facilities": 0.10,
}
LCR_INFLOW_RATES = {
    "retail_inflows": 0.50,
    "wholesale_inflows": 0.50,
    "fi_inflows": 1.00,
}

CITE_LCR = Citation("Basel III", "LCR20.1 / LCR30 / LCR40",
                    "LCR = HQLA / 30일 순현금유출 ≥ 100%")


# ============================================================================
# ALM — NSFR (Net Stable Funding Ratio)
# ============================================================================

NSFR_MIN = 1.00                          # NSF20.1 — 100% 상시

NSFR_ASF_FACTORS = {                     # NSF30 — available stable funding
    "capital": 1.00,
    "retail_stable": 0.95,
    "retail_less_stable": 0.90,
    "corporate_lt1y": 0.50,
    "wholesale_fi_lt6m": 0.00,
    "wholesale_fi_6to12m": 0.50,
    "funding_gt1y": 1.00,
}
NSFR_RSF_FACTORS = {                     # NSF30 — required stable funding
    "cash": 0.00,
    "hqla_l1": 0.05,
    "hqla_l2a": 0.15,
    "hqla_l2b": 0.50,
    "loans_fi_lt6m": 0.15,
    "loans_lt1y": 0.50,
    "mortgages_ge1y": 0.65,
    "other_loans_ge1y": 0.85,
    "npl": 1.00,
    "other_assets": 1.00,
}

CITE_NSFR = Citation("Basel III", "NSF20.1 / NSF30",
                     "NSFR = 가용안정자금조달 / 필요안정자금조달 ≥ 100%")


# ============================================================================
# ICAAP — 내부자본 적정성 (Pillar 2)
# ============================================================================

ICAAP_CONFIDENCE = 0.999                 # 경제자본 신뢰수준 (IRB와 정합)
ICAAP_GREEN_UTILISATION = 0.80           # 내부자본 사용률 80% 이하 양호
ICAAP_AMBER_UTILISATION = 1.00           # 80~100% 주의, 초과 시 부적정

# Inter-risk correlation matrix (credit, market, operational, irrbb).
# Conservative supervisory-style assumptions (industry ICAAP practice).
ICAAP_RISK_TYPES = ["credit", "market", "operational", "irrbb"]
ICAAP_CORRELATION = [
    [1.00, 0.50, 0.30, 0.40],
    [0.50, 1.00, 0.20, 0.50],
    [0.30, 0.20, 1.00, 0.20],
    [0.40, 0.50, 0.20, 1.00],
]

CITE_ICAAP = Citation("Basel III / 감독세칙", "SRP20 (Pillar 2) / ICAAP",
                      "내부자본 ≥ 위험유형별 경제자본 통합액")
CITE_EC_AGG = Citation("Industry ICAAP practice", "—",
                       "분산-공분산 방식 위험 통합 (inter-risk correlation)")
CITE_CONC_ADDON = Citation("Gordy (2003) / SRP20", "—",
                           "집중리스크 Pillar 2 add-on (granularity adjustment 단순화)")


# ============================================================================
# 순자본비율 (NCR) — 금융투자업자 건전성 (한국)
# ============================================================================
# 2016년 개편된 신 NCR 체계:
#   순자본비율 = (영업용순자본 − 총위험액) / 필요유지자기자본 × 100%
# 舊 NCR(영업용순자본/총위험액)과 분모·의미가 다르므로 혼용 금지.

NCR_MIN = 1.00                           # 100% — 적기시정조치 발동 기준선
NCR_PROMPT_ACTION = {                    # 제3-26조(권고)·제3-27조(요구)·제3-28조(명령)
    "경영개선권고": 1.00,                #   100% 미만
    "경영개선요구": 0.50,                #    50% 미만
    "경영개선명령": 0.00,                #     0% 미만
}
NCR_EARLY_WARNING = 1.50                 # 내부 조기경보 (감독 기준 아님, 관리목적)

# 영업용순자본 차감항목: 업무보고서 순자본비율 서식의 차감항목 순서 그대로이며(삭제된
# '다' 제외), 값은 금융투자업규정 제3-14조제1항의 대응 호다. 서식 항목을 다 갖지
# 않으면 공시 수치를 그대로 실을 수 없다. 이전 목록(고정자산·무형자산 등 6종)은
# 서식에 없는 이름이라 잔존만기 3개월 초과 대출채권·금융리스부채가 들어갈 자리가
# 없었고, 공시 입력이 '규정 외 항목' 으로 거부됐다.
NCR_DEDUCTION_BASIS = {
    "유형자산": "제3-14조①1",
    "선급금, 선급법인세, 이연법인세자산 및 선급비용": "제3-14조①2",
    "잔존만기 3개월 초과 대출채권": "제3-14조①4·4의2",
    "특수관계인 채권등": "제3-14조①5",
    "자회사의 결손액": "제3-14조①6",
    "채무보증금액": "제3-14조①7",
    "사모투자전문회사의 결손액": "제3-14조①8",
    "신탁계정대여금": "제3-14조①9 (부동산신탁업자, 건전성 분류별 10~100%)",
    "상환우선주 자본금 및 자본잉여금": "제3-14조①10",
    "임차보증금 및 전세권 금액": "제3-14조①11",
    "자산평가손실": "서식 타 항목, NCR 산정기준 해설(2018.1) 차감항목 ⑰ "
                    "(재무제표에 반영되지 않은 평가손실, 제3-14조 각 호에는 대응 호 없음)",
    "기타 차감항목": "제3-14조①10의2·12~17 (무형자산·대손준비금 등)",
}
NCR_DEDUCTION_ITEMS = tuple(NCR_DEDUCTION_BASIS)
# 가산항목: 서식 가~마, 금융투자업규정 제3-12조 각 호.
NCR_ADDITION_BASIS = {
    "유동자산 대손충당금": "제3-12조1 (정상·요주의 분류 자산의 대손충당금 등)",
    "후순위차입금": "제3-12조2 · 제3-13조",
    "금융리스부채": "제3-12조3",
    "자산평가이익": "제3-12조4",
    "기타 가산항목": "제3-12조5 (부채로 분류되는 상환우선주 등)",
}
NCR_ADDITION_ITEMS = tuple(NCR_ADDITION_BASIS)

# 총위험액 구성 (제3-11조제2항): 시장·신용·운영위험액.
NCR_RISK_COMPONENTS = ("시장위험액", "신용위험액", "운영위험액")
# 시장위험액 세부 (제3-15조 각 호, 산정은 제3-16조~제3-21조).
NCR_MARKET_RISK_ITEMS = ("주식위험액", "금리위험액", "외환위험액",
                         "집합투자증권등위험액", "일반상품위험액", "옵션위험액")
# 신용위험액 세부: 순자본비율 서식 신용위험액 가~타. 대상은 제3-22조제1항,
# 위험값은 시행세칙 별표 5. '신용위험액 경감' 만 빼는 항목이다.
NCR_CREDIT_RISK_ITEMS = (
    "예금, 예치금, 콜론", "증권의 대여 및 차입", "환매조건부채권 매도 및 매수",
    "대고객 신용공여", "채무보증", "대여금, 미수금, 미수수익, 기타의 금전채권 등",
    "유동화된 임차보증금·전세권", "선물, 선도, 스왑 등 파생상품", "기타",
    "신용위험액 경감", "신용집중위험액 가산", "결제기일 경과채권 위험 가산",
)
NCR_CREDIT_RISK_DEDUCTING = ("신용위험액 경감",)

# 운영위험액 (제3-23조): max(최근 3년 영업별 영업이익 연평균 × 별표 9 위험값의 합,
# 법정최소자기자본의 10%) 에 위험관리등급 조정을 더하고 집합투자재산위험액을 더한다.
NCR_OP_RISK_FLOOR_RATE = 0.10            # 제3-23조①2
NCR_OP_RISK_WEIGHTS = {                  # 금융투자업규정 별표 9 (2018.9.3 개정)
    "위탁매매": 0.12,
    "자기매매(주식)": 0.18, "자기매매(채권)": 0.18, "자기매매(그 밖의 증권)": 0.18,
    "장내파생상품": 0.18, "장외파생상품": 0.18,
    "투자은행(인수)": 0.18, "투자은행(ABS)": 0.18, "투자은행(PI)": 0.18,
    "자산관리(일임)": 0.12, "자산관리(CMA)": 0.12,
    "종합금융": 0.15, "단기금융": 0.18, "종합투자계좌": 0.24, "그 밖의 경우": 0.15,
}
# 위험관리수준 평가등급별 조정값 (제3-23조⑤, 금융투자업규정시행세칙 별표 5).
# 등급은 전전월부터 최근 1년간 평균의 소수점 미만 절사다 (제3-23조⑥).
NCR_OP_RISK_GRADE_ADJUSTMENT = {1: -0.12, 2: -0.08, 3: -0.04, 4: 0.0, 5: 0.0,
                                6: 0.02, 7: 0.04, 8: 0.06, 9: 0.08, 10: 0.10}

# 적기시정조치의 레버리지 축 (1종 금융투자업자, 별표 10의2). 비율이 아래 값을
# **초과**하면 해당 조치다. 2회계연도 연속 당기순손실이면 낮은 기준을 쓴다
# (두 해 손실 합계가 직전 3년말 자기자본의 5% 미만이면 제외, 판단은 입력 측).
NCR_LEVERAGE_PROMPT_ACTION = {"경영개선권고": 11.00, "경영개선요구": 13.00}
NCR_LEVERAGE_PROMPT_ACTION_LOSS = {"경영개선권고": 9.00, "경영개선요구": 11.00}

CITE_NCR = Citation(
    "금융투자업규정", "제3-6조 · 제3-11조",
    "순자본비율 = (영업용순자본 - 총위험액) / 필요유지자기자본 (제3-6조3); "
    "영업용순자본 = 순재산액 - 차감항목 + 가산항목 (제3-11조①)")
CITE_NCR_REQUIRED = Citation(
    "자본시장법 시행령", "제19조①1 · 별표 1",
    "필요유지자기자본 = 인가업무 단위별 최저자기자본(별표 1)의 100분의 70 합계 "
    "(금융투자업규정 제3-6조2)")
CITE_NCR_PROMPT_ACTION = Citation(
    "금융투자업규정", "제3-26조 · 제3-27조 · 제3-28조 · 별표 10의2",
    "적기시정조치: 순자본비율 100% 미만 또는 레버리지비율 1,100% 초과 경영개선권고, "
    "50% 미만 또는 1,300% 초과 경영개선요구, 0% 미만 경영개선명령")
CITE_NCR_DEDUCTION = Citation(
    "금융투자업규정", "제3-14조",
    "영업용순자본 차감항목: 유형자산, 선급금 등, 대출채권 중 담보 초과분, "
    "특수관계인 채권등, 임차보증금, 무형자산 등")
CITE_NCR_ADDITION = Citation(
    "금융투자업규정", "제3-12조 · 제3-13조",
    "영업용순자본 가산항목: 정상·요주의 대손충당금, 후순위차입금, 금융리스부채, "
    "자산평가이익, 부채로 분류되는 상환우선주")
CITE_NCR_RISK = Citation(
    "금융투자업규정", "제3-11조② · 제3-15조 · 제3-22조 · 제3-23조",
    "총위험액 = 시장위험액 + 신용위험액 + 운영위험액 (분산효과 미인정)")


# ============================================================================
# 금융배출량 (Scope 3 카테고리 15)
# ============================================================================
#
# 탄소회계금융협의체(PCAF) 금융배출량 기준 Part A 제3판(2025-12) 5.2절 기업대출 및
# 비상장주식의 자료 유형별 데이터 품질 점수다. 1점이 가장 좋고 5점이 가장 낮다.
# 1a 검증받은 보고 배출량, 1b 미검증 보고 배출량, 2a 에너지 사용량, 2b 생산량,
# 3a 매출과 업종 계수, 3c 잔액과 업종 자산회전율과 업종 계수. 3b(잔액과 자산 기준
# 업종 계수)는 이 하네스가 구현하지 않아 싣지 않는다.
PCAF_DQ_SCORE = {"1a": 1, "1b": 2, "2a": 2, "2b": 3, "3a": 4, "3c": 5}

CITE_PCAF_DQ = Citation(
    "PCAF Part A 제3판 (2025-12)", "5.2절 표 5.2-1",
    "기업대출 및 비상장주식의 자료 유형별 데이터 품질 점수")

# 국내 기후 공시의 단계별 적용 기준. 금융위원회 「지속가능성(ESG) 공시 제도화 방안」
# 최종안(2026-07-08)의 값이다. 자본시장법 개정이 전제이고 개정안은 2026-11-30 현재
# 국회 정무위원회에 계류 중이다. 법이 바뀌기 전에는 확정된 의무가 아니므로, 이 값을
# 읽는 원장은 법적 상태를 함께 싣는다.
# (단계, 연결자산총액 기준 KRW, 최초 공시 연도, 확대 확정 여부)
CLIMATE_DISCLOSURE_PHASES = (
    (1, 10e12, 2028, True),
    (2, 5e12, 2029, True),
    (3, 2e12, 2030, False),     # 2028~2029년 공시 상황을 평가한 뒤 확대 여부를 검토한다
)
CLIMATE_SCOPE3_RELIEF_YEARS = 3          # 공시 대상별 Scope 3 유예. 금융배출량이 여기 든다
CLIMATE_FACTS_CHECKED_ON = "2026-11-30"  # 기후 공시 관련 사실을 원문으로 확인한 날

CITE_CLIMATE_DISCLOSURE_PLAN = Citation(
    "금융위원회 지속가능성(ESG) 공시 제도화 방안 최종안", "2026-07-08",
    "연결자산 10조원 이상 코스피 상장사부터 2028년 공시, Scope 3 은 3년 유예 (법 개정 전제)")
CITE_KSSB_S2 = Citation(
    "한국 지속가능성 공시기준 제2호 (2026-02-26 의결)", "문단 B62, B62A, B63A, C4",
    "상업은행의 산업별, 자산군별 금융배출량과 총익스포저, 포함 비율, 방법론 공시")


# ============================================================================
# Convenience: a flat listing of all citations for the report's "출처" section.
# ============================================================================

ALL_CITATIONS: list[tuple[str, Citation]] = [
    ("§4 BIS 자본적정성",       CITE_BIS_MIN),
    ("§4 BIS 자본적정성",       CITE_CCB),
    ("§5 레버리지비율",         CITE_LEVERAGE),
    ("§3 RWA · output floor",   CITE_OUTPUT_FLOOR),
    ("§3 RWA · IRB",            CITE_IRB_FORMULA),
    ("§3 RWA · IRB",            CITE_PD_FLOOR),
    ("§3 RWA · IRB",            CITE_MATURITY),
    ("§6/§7 ECL · 부도정의",    CITE_DEFAULT_90DPD),
    ("§6 ECL · SICR",           CITE_SICR),
    ("§6 ECL · Stage 1",        CITE_IFRS9_STAGE1),
    ("§6 ECL · Stage 2",        CITE_IFRS9_STAGE2),
    ("§6-1 PIT 거시연계",       CITE_IFRS9_FORWARD),
    ("§6-1 PIT 거시연계",       CITE_VASICEK),
    ("§8 한도관리",             CITE_OBLIGOR_LIMIT),
    ("§9 집중리스크",           CITE_HHI),
    ("§2/§12 PD 모형 검증",     CITE_GINI),
    ("§2/§12 PD 모형 검증",     CITE_PSI),
    ("§12 PD 캘리브레이션",     CITE_HL),
    ("§13 내부자본 (ICAAP)",    CITE_ICAAP),
    ("§13 내부자본 (ICAAP)",    CITE_EC_AGG),
    ("§13 내부자본 (ICAAP)",    CITE_CONC_ADDON),
    ("§14 ALM · IRRBB",         CITE_IRRBB),
    ("§14 ALM · IRRBB",         CITE_IRRBB_OUTLIER),
    ("§14 ALM · LCR",           CITE_LCR),
    ("§14 ALM · NSFR",          CITE_NSFR),
    ("§16 순자본비율 (NCR)",     CITE_NCR),
    ("§16 순자본비율 (NCR)",     CITE_NCR_REQUIRED),
    ("§16 순자본비율 (NCR)",     CITE_NCR_PROMPT_ACTION),
    ("§16 순자본비율 (NCR)",     CITE_NCR_DEDUCTION),
    ("§16 순자본비율 (NCR)",     CITE_NCR_ADDITION),
    ("§16 순자본비율 (NCR)",     CITE_NCR_RISK),
    ("§11-5 금융배출량",         CITE_PCAF_DQ),
    ("§11-5 기후 공시",          CITE_KSSB_S2),
    ("§11-5 기후 공시",          CITE_CLIMATE_DISCLOSURE_PLAN),
]

# ============================================================================
# 내부 가정: 규정값이 아니다
# ============================================================================
#
# 아래 상수는 바젤 조항에 값이 없거나, 조항이 요구하는 산출(스트레스 시나리오,
# 60일 평균, 등급별 표)을 이 하네스가 아직 하지 않아 대신 놓은 값이다. 조항을
# 붙이지 않는다. 검토자가 규정값으로 읽으면 안 되기 때문이다. 실기관 적용 시
# 파라미터 원장으로 교체된다. 사용처가 이 이름을 그대로 쓰므로, 값을 바꾸면
# 어디가 움직이는지 grep 한 번으로 보인다.

INTERNAL_ASSUMPTION = "내부가정"

# FRTB IMA. MAR33 SES 는 NMRF 팩터별 스트레스 시나리오 손실이다. 이 하네스는
# 그 산출이 없어 팩터 1개당 고정 금액을 더한다. 통화 단위(KRW)가 박힌 값이다.
NMRF_ADDON_PER_FACTOR_KRW = 1.0e9
# IMA 탈락 데스크의 SA 복귀 할증. MAR33.44 의 가산은 k×(SA_G,A − SA_G) 차액형이지
# SA 자본에 곱하는 배수가 아니다. 그 산출이 없어 배수로 대신한다.
IMA_FALLBACK_SA_SURCHARGE = 1.30
# RFET. MAR31.12 는 (i) 연 24건 + 90일 구간마다 4건 이상, 또는 (ii) 직전 12개월
# 100건 중 하나다. 이 하네스는 24건 + 최대 공백 30일만 보고 (ii) 가 없다.
# 30일은 (i) 보다 엄격해 NMRF 가 과다 판정되는 방향이다.
RFET_MIN_OBS_PER_YEAR = 24
RFET_MAX_GAP_DAYS = 30

# 시장리스크 관리지표(규제 headline 아님). 파라메트릭 VaR 의 변동성 사전값과
# SVaR 배수. MAR20 에 SVaR 배수 규정은 없다. SVaR 은 스트레스 관측기간으로
# 재산출하는 값이고 이 배수는 그 대용이다.
MR_VOL_PRIOR = {
    "interest_rate": 0.012, "equity": 0.20, "fx": 0.10,
    "commodity": 0.25, "credit_spread": 0.08,
}
MR_STRESS_MULTIPLIER = 2.5
# 민감도기반 표준방법(SbM) 대용 위험가중치. MAR21 의 버킷·상관·3개 상관 시나리오
# 구조가 아니라 위험군 1개당 하나의 계수이며 곡률은 델타 계수의 절반으로 대용한다.
# 비교표에 병렬 제시될 때 "MAR40 SA" 와 같은 성격의 값으로 읽히면 안 된다.
SBM_LITE_RW_DELTA = {"interest_rate": 0.015, "equity": 0.25, "fx": 0.075,
                     "commodity": 0.20, "credit_spread": 0.05}
SBM_LITE_RW_VEGA = {"interest_rate": 0.55, "equity": 0.40, "fx": 0.0,
                    "commodity": 0.45, "credit_spread": 0.20}
SBM_LITE_RW_CURV = {"interest_rate": 0.022, "equity": 0.35, "fx": 0.0,
                    "commodity": 0.30, "credit_spread": 0.08}
SBM_LITE_CURV_SCALE = 0.5

# SA-CCR·CVA. CRE20.18 은행 위험가중치는 등급별(20/30/50/100/150%)인데 이 하네스는
# 상대방 등급을 쓰지 않고 BBB 구간 50% 하나를 놓는다. BA-CVA κ 는 감독위험가중치를
# 접어 넣은 단일 계수이며 MAR50 의 상대방 등급별 RW 표가 아니다.
CCR_BANK_RW_FLAT = 0.50
BA_CVA_KAPPA = 0.05
# 신용 감독계수. CRE52.72 는 단일명 IG 0.38~0.54%, 지수 IG 0.38% 다. 0.50% 는 그
# 구간 안의 대표값이며 규정표 어느 칸도 아니다.
SACCR_SF_CREDIT_IG_PROXY = 0.005
