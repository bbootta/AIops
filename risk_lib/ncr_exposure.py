"""익스포져 원장에서 금융투자업자 순자본비율을 산출한다 (RYNTA PRD-NCR).

공시 서식의 위험액 합계를 받는 `ncr_disclosure` 와 달리, 이 모듈은 재무상태표
계정과 영업보고서 표에서 만든 **익스포져 원장 행**을 받아 행마다 시행세칙 별표 5
위험값을 적용하고, 그 합으로 시장·신용위험액과 영업용순자본 차감·가산을 낸 뒤
`risk_lib.ncr.compute_ncr` 로 순자본비율을 계산한다.

    load_ledger(path)        입력 형식 검증 (스키마 heimdall.ncr_exposure/1)
    compute(ledger)          행별 위험액 → 서식 항목 → 순자본비율 (결정론)
    reconcile(run)           서식 항목별 산출 대 공시, 차이와 원인
    bs_tie(ledger)           원장 자산 행 합 대 재무상태표 대분류·자산총계
    calibration_register(..) 역산 행 목록, 역산 의존 위험액, 기준값 민감도
    self_validation(run)     자체검증(2선)
    case_runs()              저장소에 둔 원장 사례의 산출 (스튜디오가 쓴다)

원장 행의 근거는 셋 중 하나다.
  공시  금액·속성이 공시 표에 있고 규정 위험값이 하나로 정해진다.
  가정  금액은 공시이나 위험값을 정하는 속성(거래상대방 유형·등급, 유동성 등)을
        공시가 말하지 않아 가정을 적었다.
  역산  공시에 속성이 전혀 없어, 공시 세부 합계와 맞도록 금액·모수를 풀었다.
        역산 행은 화면과 2선·3선 요청에 따로 드러나고, 기준값을 넣었을 때의
        순자본비율 민감도를 함께 낸다. 역산으로 맞춘 항목은 '설명'이 아니라 '보정'이다.

실기관 실명과 원천 문서 위치는 저장소 밖에 둔다. 저장소 사례는 익명 기관코드
(KR_SEC_KK)와 공시 금액만 담는다.
"""

from __future__ import annotations

import functools
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from risk_lib.ncr import (
    NCRResult, compute_leverage, compute_ncr, compute_operational_risk,
    required_capital,
)
from risk_lib.references import (
    NCR_ADDITION_ITEMS, NCR_CREDIT_RISK_ITEMS, NCR_DEDUCTION_ITEMS,
    NCR_MARKET_RISK_ITEMS,
)

SCHEMA = "heimdall.ncr_exposure/1"
CASE_DIR = Path(__file__).parent / "data" / "ncr_exposure"
_DISCLOSURE_DIR = Path(__file__).parent / "data" / "ncr_disclosure"
_REPO_ROOT = Path(__file__).resolve().parents[1]
AMOUNT_TOL = 0.5
BASES = ("공시", "가정", "역산")
SIDES = ("자산", "부채", "부외")
# 처리 구분. 시장위험액 항목은 이름 그대로 쓰고, 신용·차감·가산은 item 에 서식 항목명을 적는다.
TREATMENTS = ("주식위험액", "금리위험액", "집합투자증권등위험액", "신용", "차감", "가산",
              "비대상", "외환포지션", "미배정")
METHODS = (None, "rv", "신용공여", "RP매도", "동시결제", "집중", "고정")

# ---------------------------------------------------------------- 위험값 (시행세칙 별표 5)
# 키 → (위험값, 근거). 공시·가정 행의 rv 는 반드시 여기 값과 같아야 한다 (2선이 본다).
# 역산 행만 이 격자 밖의 실효 위험값을 가질 수 있다.
RULES: dict[str, tuple[float, str]] = {
    # 제1장 제1절 주식위험액 <표 1>: 개별 + 일반(시장성 있는 주식만 8%)
    "주식:유가·해외적격:충족": (0.04 + 0.08, "별표5 표1 개별 4% + 일반 8%"),
    "주식:유가·해외적격:미충족": (0.08 + 0.08, "별표5 표1 개별 8% + 일반 8%"),
    "주식:코스닥:충족": (0.05 + 0.08, "별표5 표1 개별 5% + 일반 8%"),
    "주식:코스닥:미충족": (0.10 + 0.08, "별표5 표1 개별 10% + 일반 8%"),
    "주식:투자목적": (0.20, "별표5 표1 시장성 없는 주식, 투자목적 20%"),
    "주식:투자목적:조합·창업벤처PEF": (0.16, "별표5 표1 주*** 신기술사업투자조합 등 출자지분 16%"),
    "주식:투자목적:차감제외 자회사": (0.12, "별표5 표1 주*** 차감제외 자회사 출자지분 12%"),
    "주식:관계기관:공공": (0.08, "별표5 표1 증권관계기관 출자, 공공기관 8%"),
    "주식:관계기관:기타": (0.12, "별표5 표1 증권관계기관 출자, 기타 12%"),
    # 제1장 제3절 외환위험액
    "외환": (0.08, "별표5 13.다 순매입·순매도 합계 중 큰 금액 × 8%"),
    # 제1장 제4절 집합투자증권등 위험액
    "집합:신탁방식 별도예치금": (0.005, "별표5 14.바 신탁방식 투자자예탁금 별도예치금 0.5%"),
    "집합:판매:시가평가": (0.002, "별표5 15 <표 10> 시가평가 집합투자증권 판매분 0.2%"),
    "집합:판매:비시가": (0.004, "별표5 15 <표 10> 비시가평가 집합투자증권 판매분 0.4%"),
    "집합:분해곤란·환매제한": (0.24, "별표5 14.마 편입한도 파악 곤란·환매 제한 24%"),
    # 제2장 신용위험액 <표 13> 거래상대방별 위험값
    "표13:정부": (0.0, "별표5 표13 정부·중앙은행·지방자치단체"),
    "표13:적격금융기관:AAA~AA-": (0.008, "별표5 표13 적격금융기관 AAA~AA- 0.8%"),
    "표13:적격금융기관:A+~A-": (0.012, "별표5 표13 적격금융기관 A+~A- 1.2%"),
    "표13:적격금융기관:무등급": (0.06, "별표5 표13 적격금융기관 무등급 6%"),
    "표13:증권관계기관:무등급": (0.02, "별표5 표13 주* 증권관계기관 무등급 2%"),
    "표13:일반법인:AAA~AA-": (0.016, "별표5 표13 일반법인 AAA~AA- 1.6%"),
    "표13:일반법인:A+~A-": (0.04, "별표5 표13 일반법인 A+~A- 4%"),
    "표13:일반법인:BBB+~BBB-": (0.08, "별표5 표13 일반법인 BBB+~BBB- 8%"),
    "표13:일반법인:무등급": (0.12, "별표5 표13 일반법인 무등급 12%"),
    "표13:해외현지법인·역외금융회사:AAA~AA-": (0.024, "별표5 표13 해외현지법인·역외금융회사 AAA~AA- 2.4%"),
    "표13:해외현지법인·역외금융회사:무등급": (0.16, "별표5 표13 해외현지법인·역외금융회사 무등급 16%"),
    "표13:개인": (0.08, "별표5 표13 개인 8%"),
    "표13:원리금정지": (0.32, "별표5 표13 원리금정지 32%"),
    "기타자산": (0.32, "NCR 산정기준 해설 신용위험액 기타자산 (손해배상공동기금 등) 32%"),
    # 위험액을 산정하지 않는 행
    "비대상": (0.0, "위험액 산정 대상 아님"),
}
# 별표5 6 <표 3> 주식 집중위험액: 보유비율 구간 (하한%, 상한%, 개별위험액 가산률)
CONCENTRATION_BANDS = ((5.0, 15.0, 0.5), (15.0, 25.0, 1.0), (25.0, 100.0, 2.0))
CREDIT_LINE_COLLATERAL_FACTOR = 0.5   # 별표5 22.마 담보평가금액 × 50%


def concentration_add_on(amount: float, stake_pct: float, specific_rv: float) -> float:
    """주식 집중위험액 (별표5 6, <표 3>): 5% 초과 보유분을 구간별로 가산한다.

    보유 금액을 지분율에 비례해 구간에 나누고, 구간 금액 × 개별위험값 × 가산률을 더한다
    (NCR 산정기준 해설의 예시: 120억원·18% → 5~15% 66.7억원 × 20% × 50% + 15~18% 20억원
    × 20% × 100%).
    """
    if stake_pct <= 5.0 or amount <= 0:
        return 0.0
    per_pct = amount / stake_pct
    out = 0.0
    for lo, hi, k in CONCENTRATION_BANDS:
        if stake_pct > lo:
            out += (min(stake_pct, hi) - lo) * per_pct * specific_rv * k
    return out


# ---------------------------------------------------------------- 입력

def load_ledger(path: str | Path) -> dict:
    led = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_ledger(led)
    return led


def validate_ledger(led: dict) -> None:
    """형식이 틀리면 무엇이 틀렸는지 말하고 멈춘다. 숫자 판단(대사·격자)은 2선이 한다."""
    if led.get("schema") != SCHEMA:
        raise ValueError(f"스키마가 {SCHEMA} 가 아니다: {led.get('schema')!r}")
    for k in ("institution_code", "institution_label", "asof", "balance_sheet",
              "rows", "licenses", "operational_risk", "disclosure_input"):
        if k not in led:
            raise ValueError(f"입력 누락: {k}")
    ids = [r.get("id") for r in led["rows"]]
    if len(set(ids)) != len(ids) or None in ids:
        raise ValueError("원장 행 id 가 비었거나 중복이다")
    for r in led["rows"]:
        rid = r["id"]
        if r.get("side") not in SIDES:
            raise ValueError(f"{rid}: side 는 {SIDES} 중 하나다")
        if r.get("treatment") not in TREATMENTS:
            raise ValueError(f"{rid}: 처리 구분 {r.get('treatment')!r} 은 정의 밖이다")
        if r.get("basis") not in BASES:
            raise ValueError(f"{rid}: 근거 {r.get('basis')!r} 는 {BASES} 중 하나다")
        if r.get("method") not in METHODS:
            raise ValueError(f"{rid}: 산식 {r.get('method')!r} 은 정의 밖이다")
        t, item = r["treatment"], r.get("item")
        if t == "차감" and item not in NCR_DEDUCTION_ITEMS:
            raise ValueError(f"{rid}: 차감 항목 {item!r} 은 서식 밖이다")
        if t == "가산" and item not in NCR_ADDITION_ITEMS:
            raise ValueError(f"{rid}: 가산 항목 {item!r} 은 서식 밖이다")
        if t == "신용" and item not in NCR_CREDIT_RISK_ITEMS:
            raise ValueError(f"{rid}: 신용위험액 항목 {item!r} 은 서식 밖이다")
        if t in ("주식위험액", "금리위험액", "집합투자증권등위험액", "신용"):
            if r.get("method") is None:
                raise ValueError(f"{rid}: 위험액 행에 산식이 없다")
            if r.get("method") != "고정" and r.get("rv") is None:
                raise ValueError(f"{rid}: 위험값이 없다")
        rule = r.get("rule")
        if rule is not None and rule not in RULES:
            raise ValueError(f"{rid}: 위험값 규칙 {rule!r} 은 정의 밖이다")
        if r["basis"] == "역산" and not r.get("calibration"):
            raise ValueError(f"{rid}: 역산 행에는 calibration(대상·기준값)이 있어야 한다")
        if r.get("amount") is None and r.get("method") != "고정":
            raise ValueError(f"{rid}: 금액이 없다")


def _disclosure(led: dict) -> dict:
    from risk_lib.ncr_disclosure import load_input
    return load_input(_DISCLOSURE_DIR / led["disclosure_input"])


# ---------------------------------------------------------------- 산출

def row_risk(r: dict) -> float:
    """한 행의 위험액. 외환은 행 단위가 아니라 통화 순포지션으로 따로 센다."""
    m, amt, rv = r.get("method"), float(r.get("amount") or 0.0), r.get("rv")
    p = r.get("params") or {}
    if r["treatment"] in ("차감", "가산", "비대상", "외환포지션", "미배정") or m is None:
        return 0.0
    if m == "rv":
        return amt * float(rv)
    if m == "신용공여":       # 별표5 22.마 [신용공여 금액 - 담보평가금액 × 50%] × 위험값
        coll = amt * float(p["collateral_ratio"])
        return max(0.0, amt - coll * CREDIT_LINE_COLLATERAL_FACTOR) * float(rv)
    if m == "RP매도":        # 별표5 22.라 [{증권 평가액 × (1 - 시장위험값)} - 매도액] × 위험값
        return max(0.0, float(p["collateral_net"]) - amt) * float(rv)
    if m == "동시결제":      # 채권 동시결제 미수: 금액 × 시장위험값 × 거래상대방 위험값
        return amt * float(p["market_rv"]) * float(rv)
    if m == "집중":          # 별표5 6 <표 3>
        return concentration_add_on(amt, float(p["stake_pct"]), float(p["specific_rv"]))
    if m == "고정":          # 역산: 포지션이 미공시라 공시 위험액을 그대로 싣는다
        return float(p["risk"])
    raise ValueError(f"{r['id']}: 산식 {m} 미구현")


def fx_positions(rows: list[dict]) -> pd.DataFrame:
    """통화별 순포지션 (자산 +, 부채 -). 원화 행과 fx=false 행은 빠진다."""
    recs = []
    for r in rows:
        ccy = r.get("ccy", "KRW")
        if ccy == "KRW" or r.get("fx") is False or r.get("amount") is None:
            continue
        sign = -1.0 if r["side"] == "부채" else 1.0
        recs.append({"ccy": ccy, "id": r["id"], "label": r["label"],
                     "signed_amount": sign * float(r["amount"]), "basis": r["basis"]})
    return pd.DataFrame(recs, columns=["ccy", "id", "label", "signed_amount", "basis"])


def fx_risk(rows: list[dict]) -> tuple[float, pd.DataFrame]:
    """외환위험액 = max(순매입포지션 합, 순매도포지션 합) × 8% (별표5 13)."""
    pos = fx_positions(rows)
    net = pos.groupby("ccy")["signed_amount"].sum() if len(pos) else pd.Series(dtype=float)
    long_ = float(net[net > 0].sum()) if len(net) else 0.0
    short = float(-net[net < 0].sum()) if len(net) else 0.0
    return max(long_, short) * RULES["외환"][0], pos


@dataclass
class ExposureRun:
    ledger: dict
    rows: pd.DataFrame                  # 원장 행 + 위험액
    market_items: dict[str, float]
    credit_items: dict[str, float]
    deductions: dict[str, float]
    additions: dict[str, float]
    fx_positions: pd.DataFrame
    result: NCRResult
    disclosure: dict = field(default_factory=dict)
    fingerprint: str = ""


def _frame(led: dict) -> pd.DataFrame:
    cols = ["id", "bs_section", "account", "label", "side", "amount", "ccy",
            "treatment", "item", "method", "rule", "rv", "counterparty", "basis",
            "evidence", "note", "assumption"]
    recs = []
    for r in led["rows"]:
        rec = {c: r.get(c) for c in cols}
        rec["risk"] = row_risk(r)
        recs.append(rec)
    return pd.DataFrame(recs, columns=cols + ["risk"])


def compute(led: dict, *, overrides: dict[str, dict] | None = None) -> ExposureRun:
    """원장 한 벌로 순자본비율을 산출한다. 같은 원장은 같은 결과를 낸다.

    `overrides` 는 {행 id: {바꿀 필드: 값}} 이며 민감도 계산에만 쓴다.
    """
    rows = [dict(r) for r in led["rows"]]
    if overrides:
        by_id = {r["id"]: r for r in rows}
        for rid, ch in overrides.items():
            if rid not in by_id:
                raise ValueError(f"민감도 대상 행 {rid} 이 없다")
            for k, v in ch.items():
                if k == "params":
                    by_id[rid]["params"] = {**(by_id[rid].get("params") or {}), **v}
                else:
                    by_id[rid][k] = v
    df = _frame({**led, "rows": rows})
    market = {k: 0.0 for k in NCR_MARKET_RISK_ITEMS}
    credit: dict[str, float] = {}
    ded: dict[str, float] = {}
    add: dict[str, float] = {}
    for r, risk in zip(rows, df["risk"]):
        t = r["treatment"]
        if t in market:
            market[t] += risk
        elif t == "신용":
            credit[r["item"]] = credit.get(r["item"], 0.0) + risk
        elif t == "차감":
            ded[r["item"]] = ded.get(r["item"], 0.0) + float(r["amount"])
        elif t == "가산":
            add[r["item"]] = add.get(r["item"], 0.0) + float(r["amount"])
    fx, pos = fx_risk(rows)
    market["외환위험액"] = fx
    market = {k: v for k, v in market.items() if v or k in ("주식위험액", "금리위험액",
                                                          "외환위험액", "집합투자증권등위험액")}
    bs = led["balance_sheet"]
    _, lic = required_capital(led["licenses"])
    opin = led["operational_risk"]
    op = compute_operational_risk(
        legal_minimum_capital=float(lic["minimum_capital"].sum()),
        business_line_amount=opin.get("business_line_amount"),
        grade_adjustment=opin.get("grade_adjustment", 0.0),
        collective_investment_risk=float(opin.get("collective_investment_risk", 0.0)))
    disc = _disclosure(led)
    lev = disc.get("leverage")
    res = compute_ncr(
        float(bs["total_assets"]), float(bs["total_liabilities"]),
        market_risk=sum(market.values()), credit_risk=sum(credit.values()),
        operational_risk=op, licenses=led["licenses"],
        deductions=ded, additions=add,
        risk_methods={"시장위험액": "표준방법 (익스포져 원장 × 별표 5 위험값)",
                      "신용위험액": "표준방법 (익스포져 원장 × 별표 5 위험값)",
                      "운영위험액": "제3-23조 산식 (영업이익 기준 금액은 공시값)"},
        risk_detail={"시장위험액": market, "신용위험액": credit},
        leverage=compute_leverage(**lev) if lev else None,
        consecutive_net_loss=bool(disc.get("consecutive_net_loss", False)))
    fp = hashlib.sha256(json.dumps(led, ensure_ascii=False, sort_keys=True)
                        .encode("utf-8")).hexdigest()
    return ExposureRun(ledger=led, rows=df, market_items=market, credit_items=credit,
                       deductions=ded, additions=add, fx_positions=pos, result=res,
                       disclosure=disc, fingerprint=fp)


# ---------------------------------------------------------------- 대사

def reconcile(run: ExposureRun) -> pd.DataFrame:
    """서식 항목별 산출 대 공시. 차이가 있으면 원장의 원인 기록을 붙인다.

    금액은 0.5원 안이면 일치다. 순자본비율은 공시 자릿수(소수 둘째 자리)의 반올림 폭을 쓴다.
    """
    d = run.disclosure
    causes = run.ledger.get("residual_causes", {})
    n = run.result
    rows: list[tuple[str, str, float | None, float]] = []

    def add(group, name, mine, disclosed):
        rows.append((group, name, mine, disclosed))

    for k in NCR_DEDUCTION_ITEMS:
        if k in d["deductions"] or k in run.deductions:
            add("차감", k, run.deductions.get(k, 0.0), float(d["deductions"].get(k, 0.0)))
    add("차감", "차감항목계", n.noc.total_deduction, float(d["disclosed"]["total_deduction"]))
    for k in NCR_ADDITION_ITEMS:
        if k in d["additions"] or k in run.additions:
            add("가산", k, run.additions.get(k, 0.0), float(d["additions"].get(k, 0.0)))
    add("가산", "가산항목계", n.noc.total_addition, float(d["disclosed"]["total_addition"]))
    add("영업용순자본", "영업용순자본", n.noc.net_operating_capital,
        float(d["disclosed"]["net_operating_capital"]))
    for k, v in d["market_risk_items"].items():
        add("시장위험액", k, run.market_items.get(k, 0.0), float(v))
    add("시장위험액", "시장위험액", n.risk.market_risk, float(d["disclosed"]["market_risk"]))
    for k, v in d["credit_risk_items"].items():
        add("신용위험액", k, run.credit_items.get(k, 0.0), float(v))
    add("신용위험액", "신용위험액", n.risk.credit_risk, float(d["disclosed"]["credit_risk"]))
    add("운영위험액", "운영위험액", n.risk.operational_risk,
        float(d["disclosed"]["operational_risk"]))
    add("총위험액", "총위험액", n.risk.total, float(d["disclosed"]["total_risk"]))
    add("잉여자본", "잉여자본", n.surplus, float(d["disclosed"]["surplus"]))
    add("필요유지자기자본", "필요유지자기자본", n.required_capital,
        float(d["disclosed"]["required_capital"]))
    out = []
    for group, name, mine, disc in rows:
        diff = mine - disc
        ok = abs(diff) <= AMOUNT_TOL
        out.append({"구분": group, "항목": name, "단위": "원", "산출": mine, "공시": disc,
                    "차이": diff, "판정": "일치" if ok else "차이",
                    "원인": "" if ok else causes.get(name, "")})
    ncr_d = d["disclosed"]["ncr_pct"]
    val, dec = (float(ncr_d["value"]), int(ncr_d.get("decimals", 2))) \
        if isinstance(ncr_d, dict) else (float(ncr_d), 2)
    diff = n.ncr * 100 - val
    ok = abs(diff) <= 0.5 * 10 ** -dec + 1e-9
    out.append({"구분": "순자본비율", "항목": "순자본비율", "단위": "%",
                "산출": n.ncr * 100, "공시": val, "차이": diff,
                "판정": "일치" if ok else "차이",
                "원인": "" if ok else causes.get("순자본비율", "")})
    return pd.DataFrame(out)


def bs_tie(led: dict) -> pd.DataFrame:
    """원장 자산 행 합 대 재무상태표 대분류 금액과 자산총계."""
    sec = led["balance_sheet"].get("asset_sections", {})
    got: dict[str, float] = {}
    for r in led["rows"]:
        if r["side"] == "자산":
            got[r["bs_section"]] = got.get(r["bs_section"], 0.0) + float(r["amount"])
    rows = []
    for name, disc in sec.items():
        mine = got.get(name, 0.0)
        rows.append({"대분류": name, "원장 합": mine, "재무상태표": float(disc),
                     "차이": mine - float(disc)})
    extra = sorted(set(got) - set(sec))
    for name in extra:
        rows.append({"대분류": name, "원장 합": got[name], "재무상태표": 0.0,
                     "차이": got[name]})
    total = sum(got.values())
    disc_total = float(led["balance_sheet"]["total_assets"])
    rows.append({"대분류": "자산총계", "원장 합": total, "재무상태표": disc_total,
                 "차이": total - disc_total})
    return pd.DataFrame(rows)


def treatment_summary(run: ExposureRun) -> pd.DataFrame:
    """자산 행을 순자본비율 처리 구분별로 모은다 (화면의 '자산은 어디로 갔나' 표)."""
    df = run.rows[run.rows["side"] == "자산"].copy()
    df["구분"] = df.apply(lambda r: (r["treatment"] if r["treatment"] != "신용"
                                    else "신용위험액"), axis=1)
    g = df.groupby("구분").agg(금액=("amount", "sum"), 위험액=("risk", "sum"),
                              행수=("id", "count")).reset_index()
    return g.sort_values("금액", ascending=False, ignore_index=True)


# ---------------------------------------------------------------- 역산 등록부

def calibration_register(run: ExposureRun) -> pd.DataFrame:
    """역산 행마다 무엇을 맞췄는지, 실효값, 기준값을 넣었을 때의 순자본비율 차이.

    민감도는 그 행만 기준값으로 바꿔 다시 계산한 결과다 (다른 역산 행은 그대로).
    역산 의존 위험액은 그 행의 위험액이며, 외환 순포지션 보정 행은 그 행이 있을 때와
    없을 때 외환위험액의 차이다.
    """
    base_ncr = run.result.ncr
    led = run.ledger
    out = []
    for r in led["rows"]:
        if r["basis"] != "역산":
            continue
        cal = r["calibration"]
        ref_over = cal.get("reference_override")
        sens = None
        if ref_over:
            alt = compute(led, overrides={r["id"]: ref_over})
            sens = (alt.result.ncr - base_ncr) * 100
        if r["treatment"] == "외환포지션":
            without = compute(led, overrides={r["id"]: {"fx": False}})
            dep = run.market_items["외환위험액"] - without.market_items["외환위험액"]
        else:
            dep = float(run.rows.loc[run.rows["id"] == r["id"], "risk"].iloc[0])
        out.append({"id": r["id"], "label": r["label"], "맞춘 공시 항목": cal["target"],
                    "역산 모수": cal["parameter"], "역산값": cal["value"],
                    "기준값": cal.get("reference", ""),
                    "역산 의존 위험액": dep,
                    "기준값 적용 시 순자본비율 차이(%p)": sens,
                    "타당성": cal.get("plausibility", "")})
    return pd.DataFrame(out)


def calibration_share(run: ExposureRun, reg: pd.DataFrame | None = None) -> float:
    """총위험액 중 역산 행에 기대는 위험액의 비중."""
    reg = calibration_register(run) if reg is None else reg
    dep = float(reg["역산 의존 위험액"].abs().sum()) if len(reg) else 0.0
    return dep / run.result.risk.total if run.result.risk.total else 0.0


# ---------------------------------------------------------------- 자체검증 (2선)

def self_validation(run: ExposureRun, recon: pd.DataFrame | None = None,
                    reg: pd.DataFrame | None = None):
    """익스포져 기반 산출의 자체검증(2선). 같은 코드·같은 가정을 쓰는 점검이며 독립검증이 아니다."""
    from risk_lib.validation import consistency as C

    led = run.ledger
    recon = reconcile(run) if recon is None else recon
    reg = calibration_register(run) if reg is None else reg
    rep = C.ValidationReport()
    C._check_ncr(run.result, {"institution_type": "증권"}, rep)

    tie = bs_tie(led)
    worst = float(tie["차이"].abs().max())
    rep.add(C.ConsistencyCheck(
        "ncrx_bs_tie", "PASS" if worst <= AMOUNT_TOL else "FAIL",
        f"원장 자산 행 합 {float(tie.iloc[-1]['원장 합']):,.0f}원, 재무상태표 대분류·자산총계와 "
        f"최대 차이 {worst:,.0f}원", metric=worst))

    off = [r["id"] for r in led["rows"] if r["basis"] != "역산" and r.get("rule")
           and r.get("rv") is not None
           and abs(float(r["rv"]) - RULES[r["rule"]][0]) > 1e-12]
    rep.add(C.ConsistencyCheck(
        "ncrx_rv_grid", "FAIL" if off else "PASS",
        (f"공시·가정 행의 위험값이 별표 5 격자와 다른 행: {', '.join(off)}" if off else
         "공시·가정 행의 위험값이 모두 별표 5 격자 값이다 (실효 위험값은 역산 행에만 있다)")))

    una = [r for r in led["rows"] if r["side"] == "자산" and r["treatment"] == "미배정"]
    amt = sum(float(r["amount"]) for r in una)
    rep.add(C.ConsistencyCheck(
        "ncrx_unassigned", "WARN" if una else "PASS",
        (f"차감·위험액 어디에도 배정하지 못한 자산 {len(una)}행 {amt:,.0f}원 "
         f"({', '.join(r['id'] for r in una)}): 공시로 처리를 확인할 수 없는 금액" if una else
         "모든 자산 행이 차감·위험액·비대상 중 하나로 배정됐다"), metric=amt))

    gaps = recon[recon["판정"] == "차이"]
    no_cause = gaps[gaps["원인"].astype(str).str.len() == 0]
    rep.add(C.ConsistencyCheck(
        "ncrx_reconcile_items",
        "FAIL" if len(no_cause) else ("WARN" if len(gaps) else "PASS"),
        f"서식 항목 {len(recon)}건 중 공시와 차이 {len(gaps)}건"
        + (f" ({' · '.join(gaps['항목'])})" if len(gaps) else "")
        + (f", 원인 미기재 {len(no_cause)}건" if len(no_cause) else ", 차이는 모두 원인 기재"),
        metric=float(len(gaps))))

    ncr_row = recon[recon["항목"] == "순자본비율"].iloc[0]
    gap = abs(float(ncr_row["차이"]))
    rep.add(C.ConsistencyCheck(
        "ncrx_ncr_vs_disclosure",
        "PASS" if ncr_row["판정"] == "일치" else ("WARN" if gap <= 1.0 else "FAIL"),
        f"익스포져 기반 순자본비율 {ncr_row['산출']:.2f}% 대 공시 {ncr_row['공시']:.2f}% "
        f"(차이 {ncr_row['차이']:+.2f}%p, 1%p를 넘으면 FAIL)", metric=float(ncr_row["차이"])))

    share = calibration_share(run, reg)
    rep.add(C.ConsistencyCheck(
        "ncrx_calibration_share", "WARN" if share > 0 else "PASS",
        f"총위험액 중 역산 행에 기대는 위험액 {share:.1%} ({len(reg)}행). 역산은 공시 세부에 "
        "맞춘 보정이며 기관 원장을 받으면 교체할 대상이다", metric=share))
    return rep


# ---------------------------------------------------------------- 3선 요청·사례

@dataclass
class ExposureCase:
    run: ExposureRun
    recon: pd.DataFrame
    tie: pd.DataFrame
    register: pd.DataFrame
    report: object
    request: object
    gate: object
    path: Path


def run_identifier(led: dict) -> str:
    return f"RUN-{led['asof'].replace('-', '')}-NCRX-{led['institution_code']}"


def assumptions(run: ExposureRun, reg: pd.DataFrame) -> list[str]:
    led = run.ledger
    out = [
        "위험액은 공시 재무상태표·영업보고서 표로 만든 익스포져 원장 행에 시행세칙 별표 5 "
        "위험값을 적용해 산정했다. 기관 내부 포지션 원장이 아니다",
        "운영위험액의 영업별 영업이익 기준 금액은 공시값이다 (영업별 3개 사업연도 영업이익 미공시)",
    ]
    for r in led["rows"]:
        if r["basis"] == "가정" and r.get("assumption"):
            out.append(f"{r['id']} {r['label']}: {r['assumption']}")
    for _, x in reg.iterrows():
        out.append(f"역산 {x['id']} {x['label']}: {x['맞춘 공시 항목']}에 맞춰 "
                   f"{x['역산 모수']} = {x['역산값']} (기준값 {x['기준값']})")
    return out


def run_case(path: str | Path, *, directory: str | Path | None = None) -> ExposureCase:
    from risk_lib.validation import independent as iv

    path = Path(path)
    led = load_ledger(path)
    run = compute(led)
    recon = reconcile(run)
    reg = calibration_register(run)
    report = self_validation(run, recon, reg)
    rel = path.resolve()
    try:
        rel = rel.relative_to(_REPO_ROOT)
    except ValueError:
        pass
    req = iv.build_ncr_request(
        run.result, report, run_id=run_identifier(led), asof=led["asof"],
        input_fingerprint=run.fingerprint,
        reproduce=[f"python -m risk_lib.ncr_exposure --input {rel}"],
        assumptions=assumptions(run, reg), scope=iv.NCRX_RECALC_SCOPE,
        extra_values={"ncr_market_risk": run.result.risk.market_risk,
                      "ncr_credit_risk": run.result.risk.credit_risk,
                      "ncr_operational_risk": run.result.risk.operational_risk})
    gate = iv.check_gate(req, directory or _REPO_ROOT / iv.DEFAULT_DIR)
    return ExposureCase(run=run, recon=recon, tie=bs_tie(led), register=reg,
                        report=report, request=req, gate=gate, path=path)


@functools.lru_cache(maxsize=None)
def case_runs() -> tuple[ExposureCase, ...]:
    """저장소에 둔 원장 사례 전부 (기관·기준일마다 한 벌)."""
    return tuple(run_case(p) for p in sorted(CASE_DIR.glob("*.json")))


def institution_codes() -> tuple[str, ...]:
    return tuple(dict.fromkeys(c.run.ledger["institution_code"] for c in case_runs()))


def validation_lines(case: ExposureCase) -> tuple[str, str]:
    s = case.report.controls_summary()
    first = (f"자체검증 (2선)      PASS {s.get('PASS', 0)} · WARN {s.get('WARN', 0)}"
             f" · FAIL {s.get('FAIL', 0)}")
    return first, f"상시 독립검증 (3선)  {case.gate.status} ({case.request.request_id})"


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="익스포져 원장 기반 순자본비율 산출")
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", default=None, help="CSV 를 쓸 폴더 (없으면 화면 출력만)")
    a = ap.parse_args(argv)
    case = run_case(a.input)
    n = case.run.result
    print(f"순자본비율 {n.ncr * 100:.4f}% · 영업용순자본 {n.noc.net_operating_capital:,.0f} "
          f"· 총위험액 {n.risk.total:,.0f} · 필요유지자기자본 {n.required_capital:,.0f}")
    for line in validation_lines(case):
        print(line)
    if a.out:
        d = Path(a.out)
        d.mkdir(parents=True, exist_ok=True)
        stem = f"{case.run.ledger['institution_code']}_{case.run.ledger['asof']}"
        case.run.rows.to_csv(d / f"{stem}_exposure_rows.csv", index=False, encoding="utf-8-sig")
        case.recon.to_csv(d / f"{stem}_exposure_recon.csv", index=False, encoding="utf-8-sig")
        case.register.to_csv(d / f"{stem}_calibration.csv", index=False, encoding="utf-8-sig")
        case.tie.to_csv(d / f"{stem}_bs_tie.csv", index=False, encoding="utf-8-sig")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
