"""금융배출량 산정: Scope 3 카테고리 15, PCAF 기업대출 방법 (요건 CLR-13-02).

금융배출량(financed emissions)은 은행이 대출한 차주의 온실가스 배출량 가운데 자금
제공 비중만큼을 은행 몫으로 잡은 값이다. 방법은 탄소회계금융협의체(PCAF) 금융배출량
기준 Part A 제3판(2025-12) 5.2절 기업대출 및 비상장주식을 따른다. 계산은 전부
결정론이고, 입력과 계수와 예외가 원장으로 남아 원장만으로 결과를 다시 계산할 수 있다.

설계 원칙

1. 귀속계수의 분자는 대출잔액이다. 부도시 익스포저(EAD)를 쓰지 않는다. 분모는
   비상장사는 자기자본과 부채의 합, 상장사는 EVIC(시가총액에 총부채와 비지배지분을
   더한 기업가치)다. 음수 자기자본은 0 으로 보고, 분모를 모르면 총자산으로 대신한다.
2. Scope 1, 2, 3 을 따로 산출하고 Scope 3 은 Scope 1+2 와 더하지 않는다.
3. Scope 별로 품질이 높은 자료부터 쓴다. 검증받은 보고 배출량(1a), 미검증 보고
   배출량(1b), 에너지 사용량(2a), 생산량(2b), 매출과 업종 계수(3a), 잔액과 업종
   자산회전율과 업종 계수(3c) 순이다. 3c 는 귀속계수를 쓰지 않고 잔액에서 바로 낸다.
4. 업종 계수는 가격 기준(생산자가격), 가격 연도, 통화가 재무자료와 맞아야 한다.
   차주 매출에는 생산자가격 계수를 쓰고, 2017년 달러 계수는 가격 연도 보정 비율로
   계수 기준연도 달러로 옮긴 뒤, 원화 금액을 같은 연도 달러로 환산해 곱한다. 기준이
   어긋나면 추정분이 두 자릿수 퍼센트로 움직이므로 민감도 원장이 그 크기를 싣는다.
5. 도소매업은 산업연관표의 산출액이 유통마진이므로 매출 대신 유통마진에 계수를
   곱한다.
6. 예외(음수 자기자본, 분모 대체, 귀속계수 1 초과, 매핑 없음, 재무자료 없음)는
   건별로 원장에 남기고, 산출에서 뺀 잔액은 포함 비율에 드러낸다.
7. 귀속계수 상한 1 은 PCAF 규정이 아니다. 1 을 넘는 건을 드러내기 위한 통제
   가정이며 상한 전 값도 함께 싣는다.
8. 대상 자산군은 기업대출 하나다. 그 밖의 자산군은 '미산출'로 적고 0 으로 적지 않는다.

**차주의 기후 입력은 합성 참조 자료다.** 이 저장소의 포트폴리오에는 차주 재무제표,
세부 업종, 상장 여부, 배출량 자료가 없다. 그래서 세부 업종 배정, 재무 수치, 보고
배출량, 활동자료를 차주 식별자의 지문(SHA-256)으로 만든다. 난수를 쓰지 않아 실행마다
같다. 잔액과 부채비율만 포트폴리오에서 온다. 결과 수치는 방법과 통제를 보이는 용도이며
실제 기관의 금융배출량 추정치로 쓸 수 없다. 실제 차주 자료가 붙으면
`synthetic_inputs` 만 바꾸면 된다.

**업종 계수는 미국 산업연관 모형의 값이다.** USEEIO v2.6.0 (CC BY 4.0) 에서 20개
부문을 뽑았다 (`risk_lib/data/financed_emission_factors.json`). 국내 생산 구조와의
차이는 재지 않았다. 세부 업종과 부문의 대응은 이 저장소의 판단이며 통계 분류
연계표와 대조하지 않았다.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from pathlib import Path

import pandas as pd

from risk_lib.alm.params import EVIDENCE_STATUS
from risk_lib.datamodel.spec import ColumnSpec as C, ForeignKey as FK, TableSpec
from risk_lib.references import PCAF_DQ_SCORE

__all__ = [
    "FeParams", "DEFAULT_PARAMS", "ActivityFactor", "Industry", "INDUSTRIES",
    "SCOPES", "SCOPE_LABEL", "OPTIONS", "ASSET_CLASS", "SCENARIOS",
    "load_factor_file", "factor_file_sha256", "factor_frame", "scope_factors",
    "sector_map_frame", "to_usd", "attribution", "synthetic_inputs", "calculate",
    "summarize", "params_from_ledger", "FinancedEmissionsResult", "run_financed_emissions",
    "SPECS",
]

FACTOR_PATH = Path(__file__).parent / "data" / "financed_emission_factors.json"
FACTOR_SET = "USEEIO v2.6.0"
METHOD = "PCAF Part A 제3판 5.2절 기업대출"

ASSET_CLASS = "corporate"            # 산정 대상 자산군 (기업대출)
SCOPES = ("s1", "s2", "s3")
SCOPE_LABEL = {"s1": "Scope 1", "s2": "Scope 2", "s3": "Scope 3"}
OPTIONS = tuple(PCAF_DQ_SCORE)       # 1a, 1b, 2a, 2b, 3a, 3c
PRICE_MODES = ("base", "alt", "unadjusted")

AF_EQ_DEBT = "자기자본+부채"
AF_EVIC = "EVIC"
AF_ASSETS = "총자산 (대체)"
AF_NONE = "재무자료 없음"
AF_BASES = (AF_EQ_DEBT, AF_EVIC, AF_ASSETS, AF_NONE)

BASIS_REVENUE = "매출"
BASIS_MARGIN = "유통마진"

ITEM_REPORTED = "보고 배출량"
ORIGIN_SYNTHETIC = "합성"
DATA_ORIGINS = (ORIGIN_SYNTHETIC, "수기등록", "외부공시")

SET_PUBLISHED = "공식 공표값"
SET_STANDARD = "기준 규정값"
SET_DEFAULT = "국제 기본값"
SET_EXAMPLE = "예시 설정값 (기관 승인 전)"
SET_CONTROL = "통제 가정 (기관 승인 전)"
SETTING_STATUS = (SET_PUBLISHED, SET_STANDARD, SET_DEFAULT, SET_EXAMPLE, SET_CONTROL)
_EV_SOURCE, _EV_SECOND, _EV_CARRIED, _EV_NONE = (
    "원문확인", "2차자료", "원문미확인·현행계승", "재량·미규정")
assert {_EV_SOURCE, _EV_SECOND, _EV_CARRIED, _EV_NONE} <= set(EVIDENCE_STATUS)

MAP_JUDGEMENT = "이 저장소의 판단 (연계표 미대조)"
MAP_NONE = "매핑 없음"
STATUS_MEASURED = "산출"
STATUS_UNMEASURED = "미산출 (방법 미구현)"

# 예외 코드: (이름, 처리, 산출 포함 여부)
EX_EQ_NEG, EX_DENOM, EX_CAP = "EQ_NEG", "DENOM_ASSETS", "AF_CAP"
EX_NO_FIN, EX_NO_MAP, EX_NO_BASIS = "NO_FIN", "NO_MAP", "NO_BASIS"
EXCEPTIONS: dict[str, tuple[str, str, bool]] = {
    EX_EQ_NEG: ("음수 자기자본", "자기자본을 0 으로 처리", True),
    EX_DENOM: ("자기자본과 부채 결측", "분모를 총자산으로 대체", True),
    EX_CAP: ("귀속계수 상한 초과", "상한으로 제한", True),
    EX_NO_FIN: ("재무자료 없음", "잔액 기반 추정 적용", True),
    EX_NO_MAP: ("업종 매핑 없음", "산출에서 제외", False),
    EX_NO_BASIS: ("잔액 기반 추정의 회전율 없음", "산출에서 제외", False),
}


# ---------------------------------------------------------------- 설정 수치
@dataclass(frozen=True)
class ActivityFactor:
    """활동자료 한 종류의 물리 배출계수."""
    param_id: str
    item: str
    unit: str
    scope: str
    option: str
    kg_per_unit: float
    basis: str
    evidence: str
    setting: str


_ACTIVITY = (
    ActivityFactor("ACT-ELEC", "전력 사용량", "MWh", "s2", "2a", 417.3,
                   "2023년 국가 전력배출계수 0.4173 tCO2eq/MWh (2025-12-18 공표, 보도로 확인)",
                   _EV_SECOND, SET_PUBLISHED),
    ActivityFactor("ACT-LNG", "액화천연가스 사용량", "GJ", "s1", "2a", 56.1,
                   "IPCC 2006 지침의 천연가스 기본 배출계수 56,100 kgCO2/TJ (이산화탄소만 반영)",
                   _EV_CARRIED, SET_DEFAULT),
    ActivityFactor("ACT-DIESEL", "경유 사용량", "kL", "s1", "2a", 2600.0,
                   "IPCC 기본 배출계수에 순발열량 근사값을 곱한 예시값 (국가 고유 계수로 교체 대상)",
                   _EV_NONE, SET_EXAMPLE),
    ActivityFactor("ACT-CLINKER", "클링커 생산량", "t", "s1", "2b", 850.0,
                   "공정배출 기본값 520 에 소성로 연료 연소분 330 을 더한 예시값",
                   _EV_NONE, SET_EXAMPLE),
)


@dataclass(frozen=True)
class FeParams:
    """금융배출량 산정의 설정 수치.

    환율, 물가지수, 전력배출계수는 공표값이고 데이터 품질 점수는 PCAF 기준의 값이다.
    귀속계수 상한, 자산회전율, 유통마진율, 경유와 클링커 계수는 기관 승인 전의
    예시이며 설정 수치 원장(`clm_fe_param`)이 값마다 그 구분을 적는다.
    """
    factor_year: int = 2024          # 업종 계수의 가격 기준연도
    fin_year: int = 2025             # 재무자료와 금액 환산의 기준연도
    krw_per_usd: dict = field(default_factory=lambda: {2024: 1363.98, 2025: 1422.22})
    kr_ppi: dict = field(default_factory=lambda: {2024: 119.08, 2025: 120.45})
    us_ppi: dict = field(default_factory=lambda: {2024: 254.559, 2025: 260.275})
    dq_score: dict = field(default_factory=lambda: dict(PCAF_DQ_SCORE))
    af_cap: float | None = 1.0       # 귀속계수 상한. None 이면 제한하지 않는다
    asset_turnover: float | None = 0.9
    activity: tuple[ActivityFactor, ...] = _ACTIVITY

    def activity_by_item(self) -> dict[str, ActivityFactor]:
        return {a.item: a for a in self.activity}


DEFAULT_PARAMS = FeParams()


# ---------------------------------------------------------------- 세부 업종
@dataclass(frozen=True)
class Industry:
    """세부 업종 하나와 업종 계수 부문의 대응.

    `weight` 와 `profile` 은 합성 배정에만 쓴다. 실제 차주 자료가 붙으면 필요 없다.
    """
    code: str
    name: str
    sector: str                       # 포트폴리오 부문
    weight: float                     # 부문 안 배정 비중
    useeio_code: str | None
    basis: str                        # 대응 근거
    confidence: str | None = "M"
    alt_useeio_code: str | None = None
    basis_kind: str = BASIS_REVENUE
    margin_rate: float | None = None
    profile: str = "일반"


_DIRECT = "직접 대응"
INDUSTRIES: tuple[Industry, ...] = (
    Industry("E1", "화력 발전", "energy", 0.50, "221100",
             "발전과 송배전이 한 부문으로 묶인다", profile="다배출"),
    Industry("E2", "석유 정제", "energy", 0.50, "324110", _DIRECT, "H", profile="다배출"),
    Industry("M1", "제철", "manufacturing", 0.10, "331110", _DIRECT, "H", profile="다배출"),
    Industry("M2", "석유화학 기초 화학물질", "manufacturing", 0.10, "325110", _DIRECT, "H",
             profile="다배출"),
    Industry("M3", "시멘트", "manufacturing", 0.07, "327310", _DIRECT, "H", profile="시멘트"),
    Industry("M4", "반도체", "manufacturing", 0.15, "334413", _DIRECT, "H"),
    Industry("M5", "자동차 부품", "manufacturing", 0.17, "336390",
             "가공 위주 업체는 기계가공 부문이 대안이다", alt_useeio_code="332710"),
    Industry("M6", "플라스틱 제품", "manufacturing", 0.13, "326190",
             "기타 플라스틱 제품 부문"),
    Industry("M7", "절삭 가공", "manufacturing", 0.13, "332710", _DIRECT, "H"),
    Industry("M8", "육가공 식품", "manufacturing", 0.11, "31161A",
             "가금류를 뺀 육류 포장 부문"),
    Industry("M9", "분류 미상 제조", "manufacturing", 0.04, None,
             "대응 부문을 정하지 못했다", None),
    Industry("S1", "외항 화물 운송", "shipping", 1.00, "483000",
             "여객과 내항이 포함된 수상운송 부문"),
    Industry("C1", "공동주택 건설", "construction", 1.00, "233412", "신축 공동주택 부문"),
    Industry("T1", "소프트웨어 개발과 공급", "tech", 0.60, "511200",
             "수탁 개발 비중이 크면 컴퓨터 시스템 설계가 대안이다",
             alt_useeio_code="541512"),
    Industry("T2", "컴퓨터 시스템 설계", "tech", 0.40, "541512", _DIRECT, "H"),
    Industry("R1", "부동산 임대와 관리", "real_estate", 1.00, "531ORE", "기타 부동산 부문"),
    Industry("W1", "식료품 소매", "retail_trade", 0.50, "445000",
             "식음료 소매 부문. 산출액이 유통마진이다",
             basis_kind=BASIS_MARGIN, margin_rate=0.25),
    Industry("W2", "내구재 도매", "retail_trade", 0.50, "423A00",
             "기타 내구재 도매 부문. 산출액이 유통마진이다",
             basis_kind=BASIS_MARGIN, margin_rate=0.20),
    # 위 부문에 없는 포트폴리오 부문의 차주가 가는 자리
    Industry("X9", "분류 미상", "", 0.0, None, "대응 부문을 정하지 못했다", None),
)
_UNMAPPED = INDUSTRIES[-1]


# ---------------------------------------------------------------- 업종 계수
def load_factor_file() -> dict:
    return json.loads(FACTOR_PATH.read_text(encoding="utf-8"))


def factor_file_sha256() -> str:
    """계수 파일의 지문. 계수표가 바뀌면 결과가 바뀌므로 업종 계수 원장의 행마다 남긴다."""
    return hashlib.sha256(FACTOR_PATH.read_bytes()).hexdigest()


def factor_frame(params: FeParams = DEFAULT_PARAMS, raw: dict | None = None) -> pd.DataFrame:
    """업종 계수 원장. 원자료 값에 Scope 분해와 공표 계수 대사를 붙인다.

    Scope 1 은 직접 배출 D, Scope 2 는 전력 투입계수에 전력 부문의 D 를 곱한 근사,
    Scope 3 상류는 총계 N 에서 두 값을 뺀 나머지다. 셋 모두 가격 연도 보정 비율을
    곱해 계수 기준연도 달러, 생산자가격 기준으로 둔다.
    """
    file_sha = factor_file_sha256() if raw is None else None      # 파일에서 읽은 계수표만 지문이 있다
    raw = load_factor_file() if raw is None else raw
    if int(raw["factor_price_year"]) != int(params.factor_year):
        raise ValueError(
            f"계수 파일의 가격 연도 {raw['factor_price_year']} 와 설정의 계수 기준연도 "
            f"{params.factor_year} 가 다르다")
    values = raw["values"]
    elec_code = str(raw["electricity_sector"])
    elec = next(float(v["d_direct"]) for v in values if v["useeio_code"] == elec_code)
    rows = []
    for v in values:
        n, d, a, rho, phi = (float(v[k]) for k in ("n_total", "d_direct", "a_elec", "rho", "phi"))
        pub = v.get("published_purchaser")
        recalc = n * rho * phi
        rows.append({
            "useeio_code": str(v["useeio_code"]), "sector_name": str(v["name"]),
            "naics_2017": str(v["naics_2017"]),
            "is_electricity": str(v["useeio_code"]) == elec_code,
            "n_total": n, "d_direct": d, "a_elec": a, "rho": rho, "phi": phi,
            "ef_s1": d * rho, "ef_s2": a * elec * rho, "ef_s3": (n - d - a * elec) * rho,
            "ef_total": n * rho,
            "ef_purchaser_recalc": recalc,
            "ef_purchaser_published": None if pub is None else float(pub),
            "recon_diff": None if pub is None else recalc - float(pub),
            "price_basis": "생산자가격", "price_year": str(int(raw["factor_price_year"])),
            "factor_set": FACTOR_SET, "licence": "CC BY 4.0", "file_sha256": file_sha,
        })
    return _conform(rows, FE_SECTOR_FACTOR)


def scope_factors(factors: pd.DataFrame, *, price: str = "base", ef_scale: float = 1.0,
                  purchaser_price: bool = False) -> dict[str, dict[str, float]]:
    """부문별 Scope 계수 (kgCO2e / 달러). 계수 원장의 원자료 칸에서 다시 만든다.

    `price='unadjusted'` 는 가격 연도 보정을 뺀 값, `purchaser_price` 는 생산자가격
    비율을 곱해 공표 계수와 같은 구매자가격 기준으로 옮긴 값이다. 둘 다 민감도용이다.
    """
    if price not in PRICE_MODES:
        raise ValueError(f"알 수 없는 가격 처리: {price}")
    elec_rows = factors.loc[factors["is_electricity"].astype(bool)]
    if len(elec_rows) != 1:
        raise ValueError("계수 원장의 전력 부문이 한 행이 아니어서 Scope 2 계수를 만들 수 없다")
    elec = float(elec_rows["d_direct"].iloc[0])
    out: dict[str, dict[str, float]] = {}
    for r in factors.itertuples(index=False):
        rho = 1.0 if price == "unadjusted" else float(r.rho)
        k = rho * float(ef_scale) * (float(r.phi) if purchaser_price else 1.0)
        s2 = float(r.a_elec) * elec
        out[str(r.useeio_code)] = {
            "s1": float(r.d_direct) * k, "s2": s2 * k,
            "s3": (float(r.n_total) - float(r.d_direct) - s2) * k}
    return out


def sector_map_frame(params: FeParams = DEFAULT_PARAMS,
                     industries: tuple[Industry, ...] = INDUSTRIES) -> pd.DataFrame:
    rows = []
    for i in industries:
        mapped = i.useeio_code is not None
        rows.append({
            "industry_code": i.code, "industry_name": i.name,
            "portfolio_sector": i.sector or None,
            "useeio_code": i.useeio_code, "alt_useeio_code": i.alt_useeio_code,
            "confidence": i.confidence if mapped else None,
            "basis_kind": i.basis_kind,
            "asset_turnover": params.asset_turnover if mapped else None,
            "margin_rate": i.margin_rate,
            "assignment_weight": float(i.weight),
            "mapping_basis": i.basis,
            "mapping_status": MAP_JUDGEMENT if mapped else MAP_NONE,
        })
    return _conform(rows, FE_SECTOR_MAP)


# ---------------------------------------------------------------- 환산과 귀속
def to_usd(krw: float, params: FeParams = DEFAULT_PARAMS, price: str = "base") -> float:
    """원화 (재무자료 기준연도 명목) 를 달러 (계수 가격 기준연도) 로 옮긴다."""
    fy, cy = params.fin_year, params.factor_year
    if price == "base":          # 국내 생산자물가로 계수 기준연도 가격으로 낮춘 뒤 그 연도 평균 환율
        return krw / (params.kr_ppi[fy] / params.kr_ppi[cy]) / params.krw_per_usd[cy]
    if price == "alt":           # 재무자료 연도 평균 환율로 환산한 뒤 미국 생산자물가로 낮춘다
        return krw / params.krw_per_usd[fy] / (params.us_ppi[fy] / params.us_ppi[cy])
    if price == "unadjusted":    # 물가 보정 없음
        return krw / params.krw_per_usd[fy]
    raise ValueError(f"알 수 없는 가격 처리: {price}")


def _num(x) -> float | None:
    """결측(None, NaN)이면 None, 아니면 float."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


def _txt(x) -> str | None:
    if x is None or (isinstance(x, float) and x != x) or x is pd.NA:
        return None
    return str(x)


def attribution(balance: float, *, listed: bool, equity, debt, total_assets, evic,
                cap: float | None = 1.0) -> dict:
    """귀속계수. 분모, 분모 기준, 상한 전 값, 적용 값, 예외 코드를 돌려준다.

    상장사는 EVIC, 비상장사는 max(자기자본, 0) + 부채. 그 값을 모르거나 0 이하면
    총자산으로 대신하고, 총자산도 없으면 귀속계수를 내지 않는다.
    """
    eq, de, ta, ev = _num(equity), _num(debt), _num(total_assets), _num(evic)
    codes: list[str] = []
    denom, basis = None, AF_NONE
    if listed:
        if ev is not None and ev > 0:
            denom, basis = ev, AF_EVIC
    elif eq is not None and de is not None:
        d = max(eq, 0.0) + de
        if d > 0:
            denom, basis = d, AF_EQ_DEBT
            if eq < 0:
                codes.append(EX_EQ_NEG)
    if denom is None and ta is not None and ta > 0:
        denom, basis = ta, AF_ASSETS
        codes.append(EX_DENOM)
    if denom is None:
        return {"denominator": None, "basis": AF_NONE, "raw": None, "applied": None,
                "codes": [EX_NO_FIN]}
    raw = float(balance) / denom
    applied = raw
    if cap is not None and raw > cap:
        applied = float(cap)
        codes.append(EX_CAP)
    return {"denominator": denom, "basis": basis, "raw": raw, "applied": applied,
            "codes": codes}


# ---------------------------------------------------------------- 합성 입력
def _u(key: object, salt: str) -> float:
    """식별자 지문에서 뽑은 0 이상 1 미만의 값. 내장 hash() 는 실행마다 달라 쓰지 않는다."""
    h = hashlib.sha256(f"{salt}|{key}".encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big") / 2.0 ** 64


def _pick_industry(sector: str, u: float,
                   industries: tuple[Industry, ...] = INDUSTRIES) -> Industry:
    pool = [i for i in industries if i.sector == sector and i.weight > 0]
    if not pool:
        return _UNMAPPED
    total = sum(i.weight for i in pool)
    acc = 0.0
    for i in pool:
        acc += i.weight / total
        if u < acc:
            return i
    return pool[-1]


def _mn(x: float | None) -> float | None:
    """백만원 단위로 맞춘다. 원장의 값이 곧 계산 입력이어야 원장만으로 재현된다."""
    return None if x is None else float(round(x, -6))


# 합성 배정의 고정 비율. 실제 분포의 추정치가 아니며 처리 경로를 고루 밟게 하려는 값이다.
_BAND_EQ_NEG, _BAND_NO_EQ, _BAND_NO_FIN, _BAND_OVER = 0.015, 0.035, 0.050, 0.058
_LISTED_SHARE = 0.08
_SRC_VERIFIED = "배출권거래제 명세서 (검증)"
_SRC_REPORT = "지속가능경영보고서 (미검증)"
_SRC_ENERGY = "에너지 사용량 자료"
_SRC_PRODUCTION = "생산 실적 자료"


def synthetic_inputs(portfolio: pd.DataFrame, factors: pd.DataFrame,
                     params: FeParams = DEFAULT_PARAMS,
                     industries: tuple[Industry, ...] = INDUSTRIES
                     ) -> tuple[pd.DataFrame, pd.DataFrame]:
    """차주 재무 입력과 배출 자료 입력을 만든다 (합성 참조 자료).

    잔액과 부채비율은 포트폴리오에서 오고, 세부 업종, 은행 차입 비중, 상장 여부,
    총자산, 매출, 보고 배출량, 활동자료는 차주 식별자의 지문으로 정한다. 보고값과
    활동자료는 업종 계수 추정치에 0.5~3.0 의 지문 배수를 곱한 값이라, 추정치와
    실측치의 비교는 절차를 보이는 예시일 뿐 편향의 추정치가 아니다.
    """
    corp = portfolio[portfolio["asset_class"] == ASSET_CLASS]
    ef = scope_factors(factors)
    act = params.activity_by_item()
    brows: list[dict] = []
    erows: list[dict] = []

    def emit(oid, scope, item, qty, unit, verified, source):
        erows.append({"obligor_id": oid, "scope": SCOPE_LABEL[scope], "item": item,
                      "quantity": float(qty), "unit": unit, "verified": verified,
                      "source": source, "data_origin": ORIGIN_SYNTHETIC})

    for oid, g in corp.groupby("obligor_id", sort=True):
        oid = str(oid)
        bal = float(g["balance"].sum())
        sector = str(g["sector"].iloc[0])
        lev = _num(g["leverage"].iloc[0]) if "leverage" in g.columns else None
        lev = 2.0 if lev is None or lev <= 0 else lev        # 부채비율 (자기자본 대비 부채 배수)
        ind = _pick_industry(sector, _u(oid, "industry"), industries)
        band = _u(oid, "exception")
        share = 0.02 + 0.28 * _u(oid, "share") ** 2          # 자금조달 총액 중 이 은행 차입 비중
        if _BAND_NO_FIN <= band < _BAND_OVER:
            share = 1.2                                      # 잔액이 자금조달 총액을 넘는 건
        funding = bal / share
        debt = funding * lev / (1.0 + lev)
        equity = funding - debt
        assets = funding * (1.15 + 0.35 * _u(oid, "assets"))
        listed = _u(oid, "listed") < _LISTED_SHARE
        evic = equity * (0.6 + 1.2 * _u(oid, "pbr")) + debt if listed else None
        turnover = params.asset_turnover or 0.9
        amount = assets * turnover * (0.6 + 0.8 * _u(oid, "turnover"))
        if ind.basis_kind == BASIS_MARGIN:
            amount *= float(ind.margin_rate or 0.0)
        if band < _BAND_EQ_NEG:                              # 음수 자기자본
            equity, listed, evic = -0.05 * debt, False, None
        elif band < _BAND_NO_EQ:                             # 자기자본과 부채 결측
            equity, debt, listed, evic = None, None, False, None
        elif band < _BAND_NO_FIN:                            # 재무자료 없음
            equity = debt = assets = evic = amount = None
            listed = False
        row = {
            "obligor_id": oid, "n_exposures": int(len(g)), "portfolio_sector": sector,
            "industry_code": ind.code, "listed": bool(listed),
            "balance": bal, "equity": _mn(equity), "debt": _mn(debt),
            "total_assets": _mn(assets), "evic": _mn(evic), "basis_amount": _mn(amount),
            "basis_kind": ind.basis_kind, "fin_year": str(int(params.fin_year)),
            "data_origin": ORIGIN_SYNTHETIC}
        brows.append(row)

        base = row["basis_amount"]
        if base is None or ind.useeio_code not in ef:
            continue
        usd = to_usd(base, params)
        est = {s: usd * ef[ind.useeio_code][s] / 1e3 for s in SCOPES}

        def reported(scope, verified, source):
            mult = 0.5 * 6.0 ** _u(oid, "mult-" + scope)
            emit(oid, scope, ITEM_REPORTED, max(1.0, round(est[scope] * mult)), "tCO2e",
                 verified, source)

        def activity(scope, item, source):
            a = act[item]
            mult = 0.5 * 6.0 ** _u(oid, "mult-" + scope)
            emit(oid, scope, item, max(1.0, round(est[scope] * mult * 1e3 / a.kg_per_unit)),
                 a.unit, None, source)

        d = _u(oid, "data")
        if ind.profile in ("다배출", "시멘트"):
            verified_cut = 0.70 if ind.profile == "다배출" else 0.50
            if d < verified_cut:
                reported("s1", True, _SRC_VERIFIED)
                reported("s2", True, _SRC_VERIFIED)
                if _u(oid, "s3") < 0.40:
                    reported("s3", False, _SRC_REPORT)
            elif ind.profile == "다배출" and d < 0.85:
                reported("s1", False, _SRC_REPORT)
                reported("s2", False, _SRC_REPORT)
            elif ind.profile == "시멘트" and d < 0.90:
                activity("s1", "클링커 생산량", _SRC_PRODUCTION)
                activity("s2", "전력 사용량", _SRC_ENERGY)
        elif listed and d < 0.60:
            reported("s1", False, _SRC_REPORT)
            reported("s2", False, _SRC_REPORT)
        elif d < 0.10:
            activity("s1", "액화천연가스 사용량", _SRC_ENERGY)
            activity("s2", "전력 사용량", _SRC_ENERGY)
    return _conform(brows, FE_BORROWER_INPUT), _conform(erows, FE_EMISSION_INPUT)


# ---------------------------------------------------------------- 산출
def _index_emissions(emissions: pd.DataFrame, params: FeParams
                     ) -> tuple[dict, dict]:
    """배출 자료 입력을 (차주, Scope) 로 찾게 묶는다."""
    key = {v: k for k, v in SCOPE_LABEL.items()}
    act = params.activity_by_item()
    reported: dict[tuple[str, str], tuple[float, bool]] = {}
    activity: dict[tuple[str, str], list[tuple[ActivityFactor, float]]] = {}
    for r in emissions.itertuples(index=False):
        k = (str(r.obligor_id), key[str(r.scope)])
        if r.item == ITEM_REPORTED:
            reported[k] = (float(r.quantity), r.verified is True or bool(_num(r.verified)))
        else:
            if r.item not in act:
                raise ValueError(f"물리 배출계수가 없는 활동자료 항목: {r.item}")
            a = act[r.item]
            if a.scope != k[1]:
                raise ValueError(f"{r.item} 의 적용 Scope 는 {SCOPE_LABEL[a.scope]} 다")
            activity.setdefault(k, []).append((a, float(r.quantity)))
    return reported, activity


def calculate(borrowers: pd.DataFrame, emissions: pd.DataFrame, factors: pd.DataFrame,
              mapping: pd.DataFrame, params: FeParams = DEFAULT_PARAMS, *,
              price: str = "base", ef_scale: float = 1.0, alt_map: bool = False,
              purchaser_price: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
    """차주 × Scope 별로 품질이 가장 높은 자료부터 적용해 금융배출량 (tCO2e) 을 낸다.

    입력은 전부 원장 프레임이다. 그래서 자체검증이 원장만 가지고 같은 함수로 결과를
    다시 만들 수 있다. 키워드 인자는 민감도 분석이 가정 하나씩 바꿀 때 쓴다.
    돌려주는 것은 (차주별 결과, 예외) 다.
    """
    ef = scope_factors(factors, price=price, ef_scale=ef_scale,
                       purchaser_price=purchaser_price)
    ind = {str(m.industry_code): m for m in mapping.itertuples(index=False)}
    reported, activity = _index_emissions(emissions, params)
    rows: list[dict] = []
    exc: list[dict] = []

    def note(oid, code, bal, before=None, after=None):
        name, handling, included = EXCEPTIONS[code]
        exc.append({"obligor_id": oid, "exception_code": code, "exception_name": name,
                    "handling": handling, "balance": bal, "value_before": before,
                    "value_after": after, "included": included})

    for b in borrowers.itertuples(index=False):
        oid, bal = str(b.obligor_id), float(b.balance)
        m = ind.get(str(b.industry_code))
        code = None
        if m is not None:
            code = _txt(m.useeio_code)
            if alt_map and _txt(m.alt_useeio_code):
                code = _txt(m.alt_useeio_code)
        af = attribution(bal, listed=bool(b.listed), equity=b.equity, debt=b.debt,
                         total_assets=b.total_assets, evic=b.evic, cap=params.af_cap)
        row = {"obligor_id": oid, "industry_code": str(b.industry_code),
               "useeio_code": code, "balance": bal, "af_basis": af["basis"],
               "af_denominator": af["denominator"], "af_raw": af["raw"],
               "af_applied": af["applied"], "included": False, "exclusion_reason": None}
        for s in SCOPES:
            row.update({f"option_{s}": None, f"borrower_{s}": None, f"financed_{s}": None})
        row.update({"financed_s12": None, "dq_s12": None, "dq_s3": None,
                    "eeio_s12": None, "challenger_ratio": None})
        if code is None or code not in ef:
            row["exclusion_reason"] = EXCEPTIONS[EX_NO_MAP][0]
            note(oid, EX_NO_MAP, bal)
            rows.append(row)
            continue

        basis = _num(b.basis_amount)
        turnover = _num(m.asset_turnover)
        margin = _num(m.margin_rate) if str(m.basis_kind) == BASIS_MARGIN else 1.0
        out: dict[str, tuple[str, float | None, float]] = {}
        for s in SCOPES:
            rep, acts = reported.get((oid, s)), activity.get((oid, s))
            emis = None
            if af["applied"] is None:                       # 귀속계수가 없으면 잔액 기반만 가능하다
                opt = "3c"
            elif rep is not None:                           # 보고 배출량
                opt, emis = ("1a" if rep[1] else "1b"), rep[0]
            elif acts:                                      # 활동자료 x 물리 배출계수
                opt = max(a.option for a, _q in acts)
                emis = sum(q * a.kg_per_unit for a, q in acts) / 1e3
            elif basis is not None:                         # 매출(또는 유통마진) x 업종 계수
                opt, emis = "3a", to_usd(basis, params, price) * ef[code][s] / 1e3
            else:
                opt = "3c"
            if opt == "3c":                                 # 잔액 x 자산회전율 x 업종 계수
                if turnover is None or margin is None:
                    out = {}
                    break
                fin = to_usd(bal, params, price) * turnover * margin * ef[code][s] / 1e3
            else:
                fin = af["applied"] * emis
            out[s] = (opt, emis, fin)
        if not out:
            row["exclusion_reason"] = EXCEPTIONS[EX_NO_BASIS][0]
            note(oid, EX_NO_BASIS, bal)
            rows.append(row)
            continue

        for c in af["codes"]:
            if c == EX_EQ_NEG:
                note(oid, c, bal, _num(b.equity), 0.0)
            elif c == EX_CAP:
                note(oid, c, bal, af["raw"], af["applied"])
            else:
                note(oid, c, bal)
        for s, (opt, emis, fin) in out.items():
            row[f"option_{s}"], row[f"borrower_{s}"], row[f"financed_{s}"] = opt, emis, fin
        dq = {s: float(params.dq_score[out[s][0]]) for s in SCOPES}
        row["financed_s12"] = out["s1"][2] + out["s2"][2]
        row["dq_s12"], row["dq_s3"] = max(dq["s1"], dq["s2"]), dq["s3"]   # 두 Scope 중 낮은 품질
        row["included"] = True
        # 챌린저: 보고값이나 활동자료로 낸 Scope 1+2 를 업종 계수 추정치와 견준다
        if basis is not None and out["s1"][0] < "3" and out["s2"][0] < "3":
            eeio = to_usd(basis, params, price) * (ef[code]["s1"] + ef[code]["s2"]) / 1e3
            actual = out["s1"][1] + out["s2"][1]
            row["eeio_s12"] = eeio
            row["challenger_ratio"] = eeio / actual if actual > 0 else None
        rows.append(row)

    res = _conform(rows, FE_BORROWER_RESULT)
    res = res.sort_values(["financed_s12", "obligor_id"], ascending=[False, True],
                          na_position="last", kind="mergesort").reset_index(drop=True)
    return res, _conform(exc, FE_EXCEPTION)


def _estimated(res: pd.DataFrame, scopes: tuple[str, ...] = SCOPES) -> float:
    """업종 계수 추정분: 자료 유형 3a 와 3c 로 낸 금융배출량의 합."""
    total = 0.0
    for s in scopes:
        m = res[f"option_{s}"].isin(("3a", "3c"))
        total += float(res.loc[m, f"financed_{s}"].sum())
    return total


def summarize(res: pd.DataFrame, *, exposure_total: float,
              exposure_in_scope: float) -> dict[str, float | None]:
    """포트폴리오 합계, 잔액 가중 데이터 품질 점수 (Scope 3 별도), 포함 비율."""
    inc = res[res["included"]]
    bal = float(inc["balance"].sum())
    s1, s2, s3 = (float(inc[f"financed_{s}"].sum()) for s in SCOPES)

    def wavg(col: str) -> float | None:
        return float((inc[col] * inc["balance"]).sum() / bal) if bal > 0 else None

    top = inc.sort_values("financed_s12", ascending=False, kind="mergesort").head(10)
    ch = inc[inc["challenger_ratio"].notna()]
    actual = (ch["af_applied"] * (ch["borrower_s1"] + ch["borrower_s2"])).sum()
    return {
        "FE_S1": s1, "FE_S2": s2, "FE_S12": s1 + s2, "FE_S3": s3,
        "DQ_S12": wavg("dq_s12"), "DQ_S3": wavg("dq_s3"),
        "EXP_TOTAL": float(exposure_total), "EXP_IN_SCOPE": float(exposure_in_scope),
        "EXP_COVERED": bal,
        "EXP_EXCLUDED": float(res.loc[~res["included"], "balance"].sum()),
        "EXP_UNMEASURED": float(exposure_total) - float(exposure_in_scope),
        "COV_IN_SCOPE": bal / exposure_in_scope if exposure_in_scope > 0 else None,
        "COV_TOTAL": bal / exposure_total if exposure_total > 0 else None,
        "INTENSITY_S12": (s1 + s2) / (bal / 1e9) if bal > 0 else None,
        "N_BORROWERS": float(len(res)), "N_INCLUDED": float(len(inc)),
        "N_EXCLUDED": float(len(res) - len(inc)),
        "EST_S12": _estimated(inc, ("s1", "s2")), "EST_S3": _estimated(inc, ("s3",)),
        "TOP10_SHARE_S12": float(top["financed_s12"].sum()) / (s1 + s2) if s1 + s2 > 0 else None,
        "TOP10_SHARE_BALANCE": float(top["balance"].sum()) / bal if bal > 0 else None,
        "CHALLENGER_N": float(len(ch)),
        "CHALLENGER_RATIO": (float((ch["af_applied"] * ch["eeio_s12"]).sum() / actual)
                             if len(ch) and actual > 0 else None),
    }


# 요약 지표: (이름, 단위, 설명)
_METRICS: dict[str, tuple[str, str, str]] = {
    "FE_S1": ("금융배출량 Scope 1", "tCO2e", "차주의 직접 배출 중 은행 귀속분"),
    "FE_S2": ("금융배출량 Scope 2", "tCO2e", "차주가 구매한 전력의 배출 중 은행 귀속분"),
    "FE_S12": ("금융배출량 Scope 1+2", "tCO2e", "위 두 항목의 합계"),
    "FE_S3": ("금융배출량 Scope 3", "tCO2e", "차주의 가치사슬 배출 중 은행 귀속분. 따로 표시한다"),
    "DQ_S12": ("가중 데이터 품질 점수 Scope 1+2", "점", "잔액 가중 평균. 1점이 가장 좋고 5점이 가장 낮다"),
    "DQ_S3": ("가중 데이터 품질 점수 Scope 3", "점", "Scope 3 만 따로 낸다"),
    "EXP_TOTAL": ("총익스포저", "KRW", "전 자산군의 대출잔액 합계"),
    "EXP_IN_SCOPE": ("산정 대상 익스포저", "KRW", "기업대출 잔액"),
    "EXP_COVERED": ("산출 포함 익스포저", "KRW", "금융배출량을 낸 차주의 잔액"),
    "EXP_EXCLUDED": ("산출 제외 익스포저", "KRW", "기업대출 중 예외로 산출에서 뺀 잔액"),
    "EXP_UNMEASURED": ("미산출 자산군 익스포저", "KRW", "산정 방법을 구현하지 않은 자산군의 잔액"),
    "COV_IN_SCOPE": ("산출 포함 비율 (기업대출 대비)", "ratio", "산출 포함 익스포저를 기업대출 잔액으로 나눈 값"),
    "COV_TOTAL": ("산출 포함 비율 (총익스포저 대비)", "ratio", "산출 포함 익스포저를 총익스포저로 나눈 값"),
    "INTENSITY_S12": ("배출 집약도 Scope 1+2", "tCO2e/십억원", "금융배출량을 산출 포함 익스포저로 나눈 값"),
    "N_BORROWERS": ("기업대출 차주 수", "개", "산정 대상 차주"),
    "N_INCLUDED": ("산출 포함 차주 수", "개", "금융배출량을 낸 차주"),
    "N_EXCLUDED": ("산출 제외 차주 수", "개", "예외로 산출에서 뺀 차주"),
    "EST_S12": ("업종 계수 추정분 Scope 1+2", "tCO2e", "자료 유형 3a 와 3c 로 낸 금융배출량"),
    "EST_S3": ("업종 계수 추정분 Scope 3", "tCO2e", "자료 유형 3a 와 3c 로 낸 금융배출량"),
    "TOP10_SHARE_S12": ("상위 10개 차주의 Scope 1+2 비중", "ratio", "금융배출량 상위 10개 차주의 합계 비중"),
    "TOP10_SHARE_BALANCE": ("상위 10개 차주의 잔액 비중", "ratio", "같은 10개 차주의 잔액 비중"),
    "CHALLENGER_N": ("추정치와 실측치를 견준 차주 수", "개", "Scope 1 과 2 가 모두 보고값이나 활동자료인 차주"),
    "CHALLENGER_RATIO": ("업종 계수 추정치 대 실측치", "배수", "귀속 후 합계 기준. 차주 자료가 합성이라 절차의 예시다"),
}


def _summary_frame(summary: dict[str, float | None]) -> pd.DataFrame:
    return _conform([{"metric_id": k, "metric_name": _METRICS[k][0], "value": summary[k],
                      "unit": _METRICS[k][1], "note": _METRICS[k][2]} for k in _METRICS],
                    FE_SUMMARY)


_OPTION_FAMILY = {"1": "보고 배출량 (Option 1)", "2": "활동자료 (Option 2)",
                  "3": "업종 계수 추정 (Option 3)"}
DIM_ASSET, DIM_SECTOR, DIM_INDUSTRY = "자산군", "포트폴리오 부문", "세부 업종"
DIM_DATA_S12, DIM_DATA_S3 = "자료 유형 (Scope 1+2)", "자료 유형 (Scope 3)"


def _breakdown_frame(res: pd.DataFrame, borrowers: pd.DataFrame, mapping: pd.DataFrame,
                     portfolio: pd.DataFrame) -> pd.DataFrame:
    """자산군, 부문, 세부 업종, 자료 유형별 구성. 화면은 이 원장을 읽고 다시 집계하지 않는다."""
    inc = res[res["included"]].merge(
        borrowers[["obligor_id", "portfolio_sector"]], on="obligor_id", how="left")
    bal_all = float(inc["balance"].sum())
    s12_all = float(inc["financed_s12"].sum())
    names = dict(zip(mapping["industry_code"], mapping["industry_name"]))
    rows: list[dict] = []

    def add(dim, cat, name, g):
        b = float(g["balance"].sum())
        rows.append({
            "dimension": dim, "category": str(cat), "category_name": str(name),
            "n_borrowers": int(len(g)), "balance": b,
            "balance_share": b / bal_all if bal_all > 0 else None,
            "financed_s12": float(g["financed_s12"].sum()),
            "financed_s3": float(g["financed_s3"].sum()),
            "s12_share": float(g["financed_s12"].sum()) / s12_all if s12_all > 0 else None,
            "dq_s12": float((g["dq_s12"] * g["balance"]).sum() / b) if b > 0 else None,
            "dq_s3": float((g["dq_s3"] * g["balance"]).sum() / b) if b > 0 else None,
            "status": STATUS_MEASURED})

    total = float(portfolio["balance"].sum())
    for ac, g in portfolio.groupby("asset_class", sort=True):
        b = float(g["balance"].sum())
        if ac == ASSET_CLASS:
            add(DIM_ASSET, ac, ac, inc)
            rows[-1].update({"n_borrowers": int(g["obligor_id"].nunique()), "balance": b,
                             "balance_share": b / total if total > 0 else None})
        else:
            rows.append({"dimension": DIM_ASSET, "category": str(ac), "category_name": str(ac),
                         "n_borrowers": int(g["obligor_id"].nunique()), "balance": b,
                         "balance_share": b / total if total > 0 else None,
                         "financed_s12": None, "financed_s3": None, "s12_share": None,
                         "dq_s12": None, "dq_s3": None, "status": STATUS_UNMEASURED})
    for sec, g in inc.groupby("portfolio_sector", sort=True):
        add(DIM_SECTOR, sec, sec, g)
    for code, g in inc.groupby("industry_code", sort=True):
        add(DIM_INDUSTRY, code, names.get(code, code), g)
    fam12 = inc[["option_s1", "option_s2"]].max(axis=1).str[0]
    for k, label in _OPTION_FAMILY.items():
        g = inc[fam12 == k]
        if len(g):
            add(DIM_DATA_S12, "Option " + k, label, g)
    fam3 = inc["option_s3"].str[0]
    for k, label in _OPTION_FAMILY.items():
        g = inc[fam3 == k]
        if len(g):
            add(DIM_DATA_S3, "Option " + k, label, g)
    return _conform(rows, FE_BREAKDOWN)


# 민감도 시나리오: (ID, 이름, 바꾼 가정, calculate 인자)
SCENARIOS: tuple[tuple[str, str, str, dict], ...] = (
    ("BASE", "기준", "국내 생산자물가로 계수 기준연도 가격으로 낮춘 뒤 그 연도 평균 환율로 환산", {}),
    ("ALT_FX", "보정 순서 대안", "재무자료 연도 평균 환율로 환산한 뒤 미국 생산자물가로 낮춘다",
     {"price": "alt"}),
    ("NO_DEFLATE", "물가 미보정", "가격 연도 보정 비율을 빼고 물가 보정 없이 환산한다",
     {"price": "unadjusted"}),
    ("EF_UP", "업종 계수 상향", "업종 계수를 20% 올린다", {"ef_scale": 1.2}),
    ("EF_DOWN", "업종 계수 하향", "업종 계수를 20% 내린다", {"ef_scale": 0.8}),
    ("ALT_MAP", "대안 업종 매핑", "대안 부문이 있는 세부 업종을 대안 부문으로 바꾼다",
     {"alt_map": True}),
    ("PURCHASER", "구매자가격 계수 적용", "공표 계수와 같은 구매자가격 기준 계수를 매출에 그대로 곱한다",
     {"purchaser_price": True}),
)


def _sensitivity_frame(borrowers, emissions, factors, mapping, params) -> pd.DataFrame:
    """가정 하나만 바꿔 포트폴리오 합계를 다시 낸다."""
    rows = []
    base: dict[str, float] = {}
    for sid, name, changed, kw in SCENARIOS:
        res, _ = calculate(borrowers, emissions, factors, mapping, params, **kw)
        inc = res[res["included"]]
        v = {"financed_s12": float(inc["financed_s12"].sum()),
             "financed_s3": float(inc["financed_s3"].sum()),
             "estimated_part": _estimated(inc)}
        if sid == "BASE":
            base = dict(v)
        chg = {f"chg_{k.replace('financed_', '').replace('_part', '')}":
               (v[k] / base[k] - 1.0 if base.get(k) else None) for k in v}
        rows.append({"scenario_id": sid, "scenario_name": name,
                     "changed_assumption": changed, **v, **chg})
    return _conform(rows, FE_SENSITIVITY)


def _param_frame(params: FeParams) -> pd.DataFrame:
    rows: list[dict] = []

    def add(pid, group, name, value, unit, basis, evidence, setting):
        rows.append({"param_id": pid, "param_group": group, "param_name": name,
                     "value": None if value is None else float(value), "unit": unit,
                     "basis": basis, "evidence_status": evidence, "setting_status": setting})

    ecos = "한국은행 경제통계시스템"
    add("YEAR-FACTOR", "기준연도", "업종 계수의 가격 기준연도", params.factor_year, "년",
        "계수 파일의 가격 연도", _EV_SOURCE, SET_PUBLISHED)
    add("YEAR-FIN", "기준연도", "재무자료와 금액 환산의 기준연도", params.fin_year, "년",
        "차주 재무자료의 회계연도. 이 저장소의 재무자료는 합성이다", _EV_NONE, SET_EXAMPLE)
    for y in sorted(params.krw_per_usd):
        add(f"FX-{y}", "환율과 물가", f"원/달러 연평균 환율 {y}", params.krw_per_usd[y], "KRW/USD",
            f"{ecos} 매매기준율 연평균", _EV_SOURCE, SET_PUBLISHED)
    for y in sorted(params.kr_ppi):
        add(f"PPI-KR-{y}", "환율과 물가", f"국내 생산자물가지수 {y}", params.kr_ppi[y], "지수",
            f"{ecos} 생산자물가지수 총지수 (2020=100)", _EV_SOURCE, SET_PUBLISHED)
    for y in sorted(params.us_ppi):
        add(f"PPI-US-{y}", "환율과 물가", f"미국 생산자물가지수 {y}", params.us_ppi[y], "지수",
            "미국 노동통계국 생산자물가지수 전 상품. 보정 순서 대안에만 쓴다", _EV_SOURCE,
            SET_PUBLISHED)
    for opt in OPTIONS:
        add(f"DQ-{opt.upper()}", "데이터 품질 점수", f"자료 유형 {opt} 의 품질 점수",
            params.dq_score.get(opt), "점", "PCAF Part A 제3판 표 5.2-1", _EV_SOURCE,
            SET_STANDARD)
    add("AF-CAP", "귀속계수", "귀속계수 상한", params.af_cap, "ratio",
        "PCAF 기준에서 기업대출의 상한 규정을 확인하지 못했다. 1 을 넘는 건을 드러내기 위한 가정이다",
        _EV_NONE, SET_CONTROL)
    for a in params.activity:
        add(a.param_id, "물리 배출계수", f"{a.item} 배출계수", a.kg_per_unit,
            f"kgCO2e/{a.unit}", a.basis, a.evidence, a.setting)
    add("TURNOVER", "잔액 기반 추정", "업종 평균 총자산회전율 (전 업종 공통)",
        params.asset_turnover, "회",
        "예시값. 실무는 한국은행 기업경영분석의 업종별 총자산회전율로 바꾼다", _EV_NONE,
        SET_EXAMPLE)
    for i in INDUSTRIES:
        if i.margin_rate is not None:
            add(f"MARGIN-{i.code}", "잔액 기반 추정", f"유통마진율 {i.name}", i.margin_rate,
                "ratio", "예시값. 차주의 매출총이익률로 바꾼다", _EV_NONE, SET_EXAMPLE)
    raw = load_factor_file()
    add("FACTOR-SET", "계수표", "업종 계수 부문 수", len(raw["values"]), "개",
        f"{FACTOR_SET} (CC BY 4.0) 에서 추출", _EV_SOURCE, SET_PUBLISHED)
    return _conform(rows, FE_PARAM)


def params_from_ledger(prm: pd.DataFrame) -> FeParams:
    """설정 수치 원장에서 산정 설정을 되읽는다. 자체검증이 원장만으로 다시 계산할 때 쓴다."""
    v = prm.set_index("param_id")["value"]

    def by_year(prefix: str) -> dict[int, float]:
        return {int(k[len(prefix):]): float(v[k]) for k in v.index if k.startswith(prefix)}

    return FeParams(
        factor_year=int(v["YEAR-FACTOR"]), fin_year=int(v["YEAR-FIN"]),
        krw_per_usd=by_year("FX-"), kr_ppi=by_year("PPI-KR-"), us_ppi=by_year("PPI-US-"),
        dq_score={o: float(v[f"DQ-{o.upper()}"]) for o in OPTIONS},
        af_cap=_num(v["AF-CAP"]), asset_turnover=_num(v["TURNOVER"]),
        activity=tuple(replace(a, kg_per_unit=float(v[a.param_id])) for a in _ACTIVITY))


@dataclass
class FinancedEmissionsResult:
    frames: dict[str, pd.DataFrame]
    headline: dict[str, float | None]
    summary: dict[str, float | None]
    params: FeParams
    asof: str = ""

    def tables(self) -> dict[str, pd.DataFrame]:
        return dict(self.frames)


def run_financed_emissions(portfolio: pd.DataFrame, *, asof: str = "",
                           params: FeParams = DEFAULT_PARAMS) -> FinancedEmissionsResult:
    """금융배출량 원장 10장을 낸다.

    `portfolio` 는 익스포저 원장이다. 자산군(asset_class), 차주(obligor_id), 부문
    (sector), 대출잔액(balance), 부채비율(leverage) 을 읽는다. 위험가중자산, 자본,
    충당금 산출에는 들어가지 않고 읽기만 한다.
    """
    factors = factor_frame(params)
    mapping = sector_map_frame(params)
    borrowers, emissions = synthetic_inputs(portfolio, factors, params)
    res, exc = calculate(borrowers, emissions, factors, mapping, params)
    in_scope = float(portfolio.loc[portfolio["asset_class"] == ASSET_CLASS, "balance"].sum())
    summary = summarize(res, exposure_total=float(portfolio["balance"].sum()),
                        exposure_in_scope=in_scope)
    frames = {
        "clm_fe_param": _param_frame(params),
        "clm_fe_sector_factor": factors,
        "clm_fe_sector_map": mapping,
        "clm_fe_borrower_input": borrowers,
        "clm_fe_emission_input": emissions,
        "clm_fe_borrower_result": res,
        "clm_fe_exception": exc,
        "clm_fe_summary": _summary_frame(summary),
        "clm_fe_breakdown": _breakdown_frame(res, borrowers, mapping, portfolio),
        "clm_fe_sensitivity": _sensitivity_frame(borrowers, emissions, factors, mapping, params),
    }
    headline = {"financed_emissions_s12": summary["FE_S12"],
                "financed_emissions_s3": summary["FE_S3"],
                "financed_dq_s12": summary["DQ_S12"],
                "financed_coverage": summary["COV_TOTAL"]}
    return FinancedEmissionsResult(frames=frames, headline=headline, summary=summary,
                                   params=params, asof=str(asof))


# ---------------------------------------------------------------- 원장 스펙
def _conform(rows: list[dict], spec: TableSpec) -> pd.DataFrame:
    """행 목록을 스펙의 컬럼 순서와 자료형으로 맞춘다. 행이 없어도 컬럼은 있다."""
    df = pd.DataFrame(rows, columns=list(spec.column_names))
    for c in spec.columns:
        if c.dtype == "float":
            df[c.name] = pd.to_numeric(df[c.name], errors="coerce").astype("float64")
        elif c.dtype == "int":
            df[c.name] = df[c.name].astype("int64" if not c.nullable else "Int64")
        elif c.dtype in ("string", "text"):
            df[c.name] = df[c.name].astype("object").where(df[c.name].notna(), None)
    return df


_P = "PRD-CLR"
_KRW = dict(unit="KRW")
_RATIO = dict(unit="ratio")
_T = dict(unit="tCO2e")
_EF17 = dict(unit="kgCO2e/USD")
_EF = dict(unit="kgCO2e/USD")
_DQ = dict(unit="점", min_value=1, max_value=5)

FE_PARAM = TableSpec(
    name="clm_fe_param", korean="금융배출량 설정 수치", product=_P,
    grain="설정 수치 1건당 1행",
    columns=(
        C("param_id", "string", "수치 ID", nullable=False),
        C("param_group", "string", "구분", nullable=False,
          allowed=("기준연도", "환율과 물가", "데이터 품질 점수", "귀속계수",
                   "물리 배출계수", "잔액 기반 추정", "계수표")),
        C("param_name", "text", "수치명", nullable=False),
        C("value", "float", "값", nullable=True, unit="가변",
          note="단위는 같은 행의 unit 열에 있다. 비어 있으면 미설정이다"),
        C("unit", "string", "단위", nullable=False),
        C("basis", "text", "근거", nullable=False),
        C("evidence_status", "string", "근거 상태", nullable=False,
          allowed=EVIDENCE_STATUS),
        C("setting_status", "string", "설정 상태", nullable=False, allowed=SETTING_STATUS,
          note="예시 설정값과 통제 가정은 기관이 승인해 등록하기 전의 값이다"),
    ),
    primary_key=("param_id",),
    note="환율, 물가지수, 품질 점수, 귀속계수 상한, 물리 배출계수, 자산회전율. 값을 바꾸면 "
         "금융배출량이 바뀌므로 변경은 승인 대상이다.",
)

FE_SECTOR_FACTOR = TableSpec(
    name="clm_fe_sector_factor", korean="금융배출량 업종 계수", product=_P,
    grain="업종 계수 부문 1개당 1행",
    columns=(
        C("useeio_code", "string", "부문 코드", nullable=False),
        C("sector_name", "string", "부문명", nullable=False),
        C("naics_2017", "string", "미국 산업분류 코드", nullable=False),
        C("is_electricity", "bool", "전력 부문 여부", nullable=False,
          note="Scope 2 계수는 전력 투입계수에 이 행의 직접 배출계수를 곱한 값이다"),
        C("n_total", "float", "총 배출계수 N", nullable=False, min_value=0, **_EF17,
          note="2017년 달러, 생산자가격. 직접 배출과 공급망 상류 배출의 합"),
        C("d_direct", "float", "직접 배출계수 D", nullable=False, min_value=0, **_EF17,
          note="2017년 달러, 생산자가격"),
        C("a_elec", "float", "전력 투입계수", nullable=False, min_value=0, unit="USD/USD",
          note="산출 1달러당 전력 부문 투입액"),
        C("rho", "float", "가격 연도 보정 비율", nullable=False, min_value=0, **_RATIO,
          note="2017년 달러 계수를 계수 기준연도 달러로 옮기는 비율"),
        C("phi", "float", "생산자가격 비율", nullable=False, min_value=0, max_value=1,
          **_RATIO, note="구매자가격 중 생산자가격의 비중"),
        C("ef_s1", "float", "Scope 1 계수", nullable=False, min_value=0, **_EF),
        C("ef_s2", "float", "Scope 2 계수", nullable=False, min_value=0, **_EF,
          note="전력 직접 구매분만 반영한 근사다. 증기와 열은 Scope 3 상류에 있다"),
        C("ef_s3", "float", "Scope 3 상류 계수", nullable=False, **_EF,
          note="공급망 상류만 포함한다. 판매한 제품의 사용 같은 하류 배출은 없다"),
        C("ef_total", "float", "생산자가격 계수 합계", nullable=False, min_value=0, **_EF,
          note="N x 가격 연도 보정 비율. 차주 매출에 곱하는 기준"),
        C("ef_purchaser_recalc", "float", "구매자가격 환산 계수", nullable=False,
          min_value=0, **_EF, note="N x 가격 연도 보정 비율 x 생산자가격 비율"),
        C("ef_purchaser_published", "float", "공표 계수 (구매자가격)", nullable=True,
          min_value=0, **_EF, note="공표 목록에 없는 부문은 비어 있다"),
        C("recon_diff", "float", "공표 계수와의 차이", nullable=True, **_EF,
          note="환산 계수에서 공표 계수를 뺀 값. 공표 계수가 소수 셋째 자리로 반올림돼 있다"),
        C("price_basis", "string", "가격 기준", nullable=False, allowed=("생산자가격",)),
        C("price_year", "string", "가격 연도", nullable=False),
        C("factor_set", "string", "계수 판", nullable=False),
        C("licence", "string", "계수 이용 조건", nullable=False),
        C("file_sha256", "string", "계수 파일 지문", nullable=True,
          note="계수 파일의 SHA-256. 파일이 바뀌면 값이 바뀐다. 파일에서 읽지 않은 계수표면 비어 있다"),
    ),
    primary_key=("useeio_code",),
    note="미국 산업연관 모형의 부문별 배출계수와 Scope 분해. 공표 계수는 구매 금액에 곱하는 "
         "구매자가격 기준이라 차주 매출에는 생산자가격 계수를 쓴다.",
)

FE_SECTOR_MAP = TableSpec(
    name="clm_fe_sector_map", korean="세부 업종과 업종 계수 부문의 대응", product=_P,
    grain="세부 업종 1개당 1행",
    columns=(
        C("industry_code", "string", "세부 업종 코드", nullable=False),
        C("industry_name", "string", "세부 업종", nullable=False),
        C("portfolio_sector", "string", "포트폴리오 부문", nullable=True),
        C("useeio_code", "string", "대응 부문", nullable=True),
        C("alt_useeio_code", "string", "대안 부문", nullable=True),
        C("confidence", "string", "대응 신뢰도", nullable=True, allowed=("H", "M", "L")),
        C("basis_kind", "string", "계수 적용 기준", nullable=False,
          allowed=(BASIS_REVENUE, BASIS_MARGIN),
          note="도소매업은 산업연관표의 산출액이 유통마진이라 유통마진에 계수를 곱한다"),
        C("asset_turnover", "float", "업종 평균 총자산회전율", nullable=True, min_value=0,
          unit="회", note="잔액 기반 추정(3c)에만 쓴다. 예시값이다"),
        C("margin_rate", "float", "유통마진율", nullable=True, min_value=0, max_value=1,
          **_RATIO, note="유통마진 기준 업종의 잔액 기반 추정에만 쓴다. 예시값이다"),
        C("assignment_weight", "float", "합성 배정 비중", nullable=False, min_value=0,
          max_value=1, **_RATIO, note="차주 자료가 합성인 동안 부문 안에서 업종을 나누는 비중"),
        C("mapping_basis", "text", "대응 근거", nullable=False),
        C("mapping_status", "string", "대응 상태", nullable=False,
          allowed=(MAP_JUDGEMENT, MAP_NONE)),
    ),
    primary_key=("industry_code",),
    foreign_keys=(FK(("useeio_code",), "clm_fe_sector_factor", ("useeio_code",)),
                  FK(("alt_useeio_code",), "clm_fe_sector_factor", ("useeio_code",))),
    note="대응은 이 저장소의 판단이다. 대응 부문이 비어 있는 업종의 차주는 산출에서 빠지고 "
         "예외 원장에 남는다.",
)

FE_BORROWER_INPUT = TableSpec(
    name="clm_fe_borrower_input", korean="금융배출량 차주 재무 입력", product=_P,
    grain="기업대출 차주 1명당 1행",
    columns=(
        C("obligor_id", "string", "차주 ID", nullable=False),
        C("n_exposures", "int", "익스포저 수", nullable=False, min_value=1),
        C("portfolio_sector", "string", "포트폴리오 부문", nullable=False),
        C("industry_code", "string", "세부 업종 코드", nullable=False),
        C("listed", "bool", "상장 여부", nullable=False),
        C("balance", "float", "대출잔액", nullable=False, min_value=0, **_KRW,
          note="귀속계수의 분자. 부도시 익스포저가 아니다"),
        C("equity", "float", "자기자본 (장부금액)", nullable=True, **_KRW),
        C("debt", "float", "부채 (장부금액)", nullable=True, min_value=0, **_KRW),
        C("total_assets", "float", "총자산", nullable=True, min_value=0, **_KRW),
        C("evic", "float", "EVIC", nullable=True, min_value=0, **_KRW,
          note="상장사의 시가총액에 총부채와 비지배지분을 더한 기업가치"),
        C("basis_amount", "float", "계수 적용 기준액", nullable=True, min_value=0, **_KRW,
          note="매출. 유통마진 기준 업종은 유통마진"),
        C("basis_kind", "string", "계수 적용 기준", nullable=False,
          allowed=(BASIS_REVENUE, BASIS_MARGIN)),
        C("fin_year", "string", "재무자료 기준연도", nullable=False),
        C("data_origin", "string", "자료 출처 구분", nullable=False, allowed=DATA_ORIGINS,
          note="합성은 차주 식별자의 지문으로 만든 참조 자료다. 잔액만 포트폴리오에서 온다"),
    ),
    primary_key=("obligor_id",),
    foreign_keys=(FK(("industry_code",), "clm_fe_sector_map", ("industry_code",)),),
    note="귀속계수의 분모와 매출 기반 추정의 입력. 비어 있는 칸은 결측이며 0 이 아니다.",
)

FE_EMISSION_INPUT = TableSpec(
    name="clm_fe_emission_input", korean="금융배출량 차주 배출 자료 입력", product=_P,
    grain="차주 × Scope × 자료 항목 1행",
    columns=(
        C("obligor_id", "string", "차주 ID", nullable=False),
        C("scope", "string", "Scope", nullable=False, allowed=tuple(SCOPE_LABEL.values())),
        C("item", "string", "자료 항목", nullable=False,
          allowed=(ITEM_REPORTED,) + tuple(a.item for a in _ACTIVITY)),
        C("quantity", "float", "수량", nullable=False, min_value=0, unit="가변",
          note="단위는 같은 행의 unit 열에 있다"),
        C("unit", "string", "단위", nullable=False,
          allowed=("tCO2e",) + tuple(a.unit for a in _ACTIVITY)),
        C("verified", "bool", "제3자 검증 여부", nullable=True,
          note="보고 배출량에만 있다. 검증받았으면 자료 유형 1a, 아니면 1b 다"),
        C("source", "text", "자료 출처", nullable=False),
        C("data_origin", "string", "자료 출처 구분", nullable=False, allowed=DATA_ORIGINS),
    ),
    primary_key=("obligor_id", "scope", "item"),
    foreign_keys=(FK(("obligor_id",), "clm_fe_borrower_input", ("obligor_id",)),),
    note="차주가 보고한 배출량과 에너지 사용량, 생산량. 없는 차주는 매출이나 잔액으로 추정한다.",
)

FE_BORROWER_RESULT = TableSpec(
    name="clm_fe_borrower_result", korean="금융배출량 차주별 결과", product=_P,
    grain="기업대출 차주 1명당 1행",
    columns=(
        C("obligor_id", "string", "차주 ID", nullable=False),
        C("industry_code", "string", "세부 업종 코드", nullable=False),
        C("useeio_code", "string", "대응 부문", nullable=True),
        C("balance", "float", "대출잔액", nullable=False, min_value=0, **_KRW),
        C("af_basis", "string", "귀속계수 분모 기준", nullable=False, allowed=AF_BASES),
        C("af_denominator", "float", "귀속계수 분모", nullable=True, min_value=0, **_KRW),
        C("af_raw", "float", "귀속계수 (상한 전)", nullable=True, min_value=0, **_RATIO),
        C("af_applied", "float", "귀속계수 (적용)", nullable=True, min_value=0, **_RATIO),
        C("included", "bool", "산출 포함", nullable=False),
        C("exclusion_reason", "string", "제외 사유", nullable=True),
        C("option_s1", "string", "자료 유형 Scope 1", nullable=True, allowed=OPTIONS),
        C("borrower_s1", "float", "차주 배출량 Scope 1", nullable=True, min_value=0, **_T,
          note="잔액 기반 추정(3c)은 차주 배출량을 거치지 않아 비어 있다"),
        C("financed_s1", "float", "금융배출량 Scope 1", nullable=True, min_value=0, **_T),
        C("option_s2", "string", "자료 유형 Scope 2", nullable=True, allowed=OPTIONS),
        C("borrower_s2", "float", "차주 배출량 Scope 2", nullable=True, min_value=0, **_T),
        C("financed_s2", "float", "금융배출량 Scope 2", nullable=True, min_value=0, **_T),
        C("option_s3", "string", "자료 유형 Scope 3", nullable=True, allowed=OPTIONS),
        C("borrower_s3", "float", "차주 배출량 Scope 3", nullable=True, min_value=0, **_T),
        C("financed_s3", "float", "금융배출량 Scope 3", nullable=True, min_value=0, **_T),
        C("financed_s12", "float", "금융배출량 Scope 1+2", nullable=True, min_value=0, **_T),
        C("dq_s12", "float", "품질 점수 Scope 1+2", nullable=True, **_DQ,
          note="두 Scope 중 품질이 낮은 쪽의 점수"),
        C("dq_s3", "float", "품질 점수 Scope 3", nullable=True, **_DQ),
        C("eeio_s12", "float", "업종 계수 추정 Scope 1+2", nullable=True, min_value=0, **_T,
          note="보고값이나 활동자료가 있는 차주를 업종 계수로 다시 추정한 값 (챌린저)"),
        C("challenger_ratio", "float", "추정치 대 실측치", nullable=True, min_value=0,
          unit="배수"),
    ),
    primary_key=("obligor_id",),
    foreign_keys=(FK(("obligor_id",), "clm_fe_borrower_input", ("obligor_id",)),),
    note="금융배출량 Scope 1+2 가 큰 차주부터 실린다. 산출에서 빠진 차주도 사유와 함께 남는다.",
)

FE_EXCEPTION = TableSpec(
    name="clm_fe_exception", korean="금융배출량 예외", product=_P,
    grain="차주 × 예외 종류 1행",
    columns=(
        C("obligor_id", "string", "차주 ID", nullable=False),
        C("exception_code", "string", "예외 코드", nullable=False, allowed=tuple(EXCEPTIONS)),
        C("exception_name", "string", "예외", nullable=False),
        C("handling", "string", "처리", nullable=False),
        C("balance", "float", "대출잔액", nullable=False, min_value=0, **_KRW),
        C("value_before", "float", "처리 전 값", nullable=True, unit="가변",
          note="음수 자기자본은 자기자본(KRW), 상한 초과는 상한 전 귀속계수"),
        C("value_after", "float", "처리 후 값", nullable=True, unit="가변"),
        C("included", "bool", "산출 포함", nullable=False),
    ),
    primary_key=("obligor_id", "exception_code"),
    foreign_keys=(FK(("obligor_id",), "clm_fe_borrower_input", ("obligor_id",)),),
    note="처리 규칙은 코드에 고정돼 있고 건마다 여기 남는다. 예외의 승인은 사람이 한다.",
)

FE_SUMMARY = TableSpec(
    name="clm_fe_summary", korean="금융배출량 요약", product=_P,
    grain="요약 지표 1개당 1행",
    columns=(
        C("metric_id", "string", "지표 ID", nullable=False, allowed=tuple(_METRICS)),
        C("metric_name", "string", "지표", nullable=False),
        C("value", "float", "값", nullable=True, unit="가변",
          note="단위는 같은 행의 unit 열에 있다"),
        C("unit", "string", "단위", nullable=False),
        C("note", "text", "설명", nullable=False),
    ),
    primary_key=("metric_id",),
    note="Scope 3 은 Scope 1+2 와 더하지 않는다. 포함 비율은 기업대출 대비와 총익스포저 대비 "
         "두 가지로 싣는다.",
)

FE_BREAKDOWN = TableSpec(
    name="clm_fe_breakdown", korean="금융배출량 구성", product=_P,
    grain="구분 축 × 범주 1행",
    columns=(
        C("dimension", "string", "구분 축", nullable=False,
          allowed=(DIM_ASSET, DIM_SECTOR, DIM_INDUSTRY, DIM_DATA_S12, DIM_DATA_S3)),
        C("category", "string", "범주", nullable=False),
        C("category_name", "string", "범주명", nullable=False),
        C("n_borrowers", "int", "차주 수", nullable=False, min_value=0),
        C("balance", "float", "대출잔액", nullable=False, min_value=0, **_KRW),
        C("balance_share", "float", "잔액 비중", nullable=True, min_value=0, max_value=1,
          **_RATIO, note="자산군 축은 총익스포저 대비, 그 밖의 축은 산출 포함 익스포저 대비"),
        C("financed_s12", "float", "금융배출량 Scope 1+2", nullable=True, min_value=0, **_T),
        C("financed_s3", "float", "금융배출량 Scope 3", nullable=True, min_value=0, **_T),
        C("s12_share", "float", "Scope 1+2 비중", nullable=True, min_value=0, max_value=1,
          **_RATIO),
        C("dq_s12", "float", "품질 점수 Scope 1+2", nullable=True, **_DQ),
        C("dq_s3", "float", "품질 점수 Scope 3", nullable=True, **_DQ),
        C("status", "string", "산출 상태", nullable=False,
          allowed=(STATUS_MEASURED, STATUS_UNMEASURED)),
    ),
    primary_key=("dimension", "category"),
    note="산정 방법을 구현하지 않은 자산군은 금융배출량을 비워 두고 '미산출'로 적는다.",
)

FE_SENSITIVITY = TableSpec(
    name="clm_fe_sensitivity", korean="금융배출량 민감도", product=_P,
    grain="민감도 시나리오 1개당 1행",
    columns=(
        C("scenario_id", "string", "시나리오 ID", nullable=False,
          allowed=tuple(s[0] for s in SCENARIOS)),
        C("scenario_name", "string", "시나리오", nullable=False),
        C("changed_assumption", "text", "바꾼 가정", nullable=False),
        C("financed_s12", "float", "금융배출량 Scope 1+2", nullable=False, min_value=0, **_T),
        C("financed_s3", "float", "금융배출량 Scope 3", nullable=False, min_value=0, **_T),
        C("estimated_part", "float", "업종 계수 추정분", nullable=False, min_value=0, **_T,
          note="자료 유형 3a 와 3c 로 낸 금융배출량의 합 (세 Scope)"),
        C("chg_s12", "float", "Scope 1+2 변화율", nullable=True, **_RATIO),
        C("chg_s3", "float", "Scope 3 변화율", nullable=True, **_RATIO),
        C("chg_estimated", "float", "추정분 변화율", nullable=True, **_RATIO),
    ),
    primary_key=("scenario_id",),
    note="가정 하나만 바꿔 다시 낸 합계. 가격 기준과 가격 연도가 어긋났을 때의 크기를 보인다.",
)

# 카탈로그 등재 순서. 참조 대상이 참조하는 쪽보다 앞에 온다.
SPECS: tuple[TableSpec, ...] = (
    FE_PARAM, FE_SECTOR_FACTOR, FE_SECTOR_MAP, FE_BORROWER_INPUT, FE_EMISSION_INPUT,
    FE_BORROWER_RESULT, FE_EXCEPTION, FE_SUMMARY, FE_BREAKDOWN, FE_SENSITIVITY)
