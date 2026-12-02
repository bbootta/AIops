"""순자본비율(NCR) 전용 산출 원장 (RYNTA PRD-NCR).

패키지의 기준 체계는 은행 BIS 다. 금융투자업자 순자본비율에만 해당하는 산출은
BIS 원장과 섞지 않고 이 모듈의 원장으로 따로 둔다. 화면도 이 원장을 그대로 그린다.

  ncr_exposure          익스포져 원장 행과 행별 위험액 (원장 입력이 있는 실행만 행이 있다)
  ncr_market_risk       시장위험액 서식 항목 (금융투자업규정 제3-15조~제3-21조)
  ncr_credit_risk       신용위험액 서식 항목 (제3-22조, 시행세칙 별표 5)
  ncr_op_risk           운영위험액 산식 구성 (제3-23조)
  ncr_capital_item      영업용순자본 구성 (제3-11조①, 제3-12조, 제3-14조)
  ncr_required_capital  인가업무 단위별 필요유지자기자본 (시행령 제19조①1, 별표 1)
  ncr_ratio             순자본비율·레버리지비율·적기시정조치 판정 (제3-26조~제3-28조)

산출 원장 일곱 장은 모두 한 `NCRResult` 에서 나온다. 원장마다 합계가 결과의 값과
0.5원 안에서 같아야 하며, 어긋나면 원장을 만들지 않고 거부한다. 같은 수치를 두
경로가 따로 만들면 화면마다 다른 값을 말하게 되기 때문이다.

산출 프로그램 목록(ncr_program)과 산정·보고 일정(ncr_calc_schedule)은 `ncr_schedule`
에 있다.
"""

from __future__ import annotations

import pandas as pd

from risk_lib.datamodel.spec import ColumnSpec as C, TableSpec
from risk_lib.ncr import ACTION_ORDER, MAINTENANCE_FACTOR
from risk_lib.ncr_exposure import BASES, METHODS, SIDES, TREATMENTS
from risk_lib.references import (
    NCR_ADDITION_BASIS, NCR_CREDIT_RISK_ITEMS, NCR_DEDUCTION_BASIS,
    NCR_MARKET_RISK_ITEMS,
)

TOL = 0.5                                    # 원. 합계 대사 허용폭

# 시장위험액 세부의 산정 조항 (제3-15조 각 호, 산정은 제3-16조~제3-21조).
MARKET_CITATION = {
    "주식위험액": "제3-16조",
    "금리위험액": "제3-17조",
    "외환위험액": "제3-18조",
    "집합투자증권등위험액": "제3-19조",
    "일반상품위험액": "제3-20조",
    "옵션위험액": "제3-21조",
}
CREDIT_CITATION = "제3-22조, 시행세칙 별표 5 제2장"

# 운영위험액 산식 (제3-23조): max(가, 나) ± 다 + 라.
OP_ITEMS = ("영업별 영업이익 기준", "법정최소자기자본의 10%", "기준금액",
            "위험관리등급 조정", "집합투자재산위험액", "운영위험액")
OP_CITATION = {
    "영업별 영업이익 기준": "제3-23조①1, 별표 9",
    "법정최소자기자본의 10%": "제3-23조①2",
    "기준금액": "제3-23조① (두 금액 중 큰 금액)",
    "위험관리등급 조정": "제3-23조⑤⑥",
    "집합투자재산위험액": "운영위험액 서식 가산 항목",
    "운영위험액": "제3-11조②3, 제3-23조",
}
CAPITAL_SECTIONS = ("순재산액", "차감항목", "가산항목")


# ---------------------------------------------------------------- 원장 정의

NCR_EXPOSURE = TableSpec(
    name="ncr_exposure", korean="순자본비율 익스포져 원장", product="PRD-NCR",
    grain="기준일 × 원장 행 1행",
    columns=(
        C("asof", "date", "기준일", nullable=False),
        C("row_id", "string", "원장 행 식별자", nullable=False),
        C("bs_section", "string", "재무상태표 구분", nullable=True),
        C("account", "text", "계정", nullable=True),
        C("label", "text", "항목", nullable=False),
        C("side", "string", "자산·부채·부외", nullable=False, allowed=SIDES),
        C("amount", "float", "금액", nullable=True, unit="KRW",
          note="금액이 정해지지 않은 행(미배정)은 비어 있다"),
        C("ccy", "string", "통화", nullable=False),
        C("treatment", "string", "처리 구분", nullable=False, allowed=TREATMENTS),
        C("item", "string", "서식 항목", nullable=True,
          note="신용·차감·가산 행의 서식 항목명. 시장위험액 행은 treatment 가 항목이다"),
        C("method", "string", "산식", nullable=True,
          allowed=tuple(m for m in METHODS if m)),
        C("rule", "string", "위험값 근거 키", nullable=True),
        C("rv", "float", "위험값", nullable=True, unit="ratio",
          citation="금융투자업규정시행세칙 별표 5"),
        C("risk", "float", "위험액", nullable=False, unit="KRW", min_value=0.0,
          note="외환위험액은 통화 순포지션으로 산정한다. 그래서 외화 행의 위험액은 0이다"),
        C("counterparty", "text", "거래상대방", nullable=True),
        C("basis", "string", "근거", nullable=False, allowed=BASES,
          note="공시: 금액·속성이 공시에 있다. 가정: 속성을 가정했다. 역산: 공시 합계에 맞춰 풀었다"),
        C("evidence", "text", "증빙", nullable=True),
        C("assumption", "text", "가정", nullable=True),
    ),
    primary_key=("asof", "row_id"),
    note="익스포져 원장을 입력으로 받은 실행만 행이 있다. 서식 금액만 받은 실행은 0행이다.",
)

NCR_MARKET_RISK = TableSpec(
    name="ncr_market_risk", korean="순자본비율 시장위험액", product="PRD-NCR",
    grain="기준일 × 서식 항목 1행",
    columns=(
        C("asof", "date", "기준일", nullable=False),
        C("item", "string", "서식 항목", nullable=False,
          allowed=NCR_MARKET_RISK_ITEMS),
        C("amount", "float", "위험액", nullable=False, unit="KRW", min_value=0.0),
        C("exposure_rows", "int", "익스포져 행 수", nullable=True, unit="count",
          min_value=0, note="익스포져 원장이 없는 실행은 비어 있다"),
        C("citation", "text", "근거 조항", nullable=False,
          citation="금융투자업규정 제3-15조~제3-21조"),
    ),
    primary_key=("asof", "item"),
    note="합계가 ncr_component 의 시장위험액과 같다. 세부 없이 합계만 받은 실행은 0행이다.",
)

NCR_CREDIT_RISK = TableSpec(
    name="ncr_credit_risk", korean="순자본비율 신용위험액", product="PRD-NCR",
    grain="기준일 × 서식 항목 1행",
    columns=(
        C("asof", "date", "기준일", nullable=False),
        C("item", "string", "서식 항목", nullable=False,
          allowed=NCR_CREDIT_RISK_ITEMS),
        C("amount", "float", "금액", nullable=False, unit="KRW", min_value=0.0,
          note="경감 항목도 양수로 적는다"),
        C("signed_amount", "float", "합산 금액", nullable=False, unit="KRW",
          note="신용위험액 경감은 음수다"),
        C("exposure_rows", "int", "익스포져 행 수", nullable=True, unit="count",
          min_value=0),
        C("citation", "text", "근거 조항", nullable=False,
          citation="금융투자업규정 제3-22조, 시행세칙 별표 5"),
    ),
    primary_key=("asof", "item"),
    note="signed_amount 합계가 ncr_component 의 신용위험액과 같다.",
)

NCR_OP_RISK = TableSpec(
    name="ncr_op_risk", korean="순자본비율 운영위험액", product="PRD-NCR",
    grain="기준일 × 산식 항목 1행",
    columns=(
        C("asof", "date", "기준일", nullable=False),
        C("item", "string", "산식 항목", nullable=False, allowed=OP_ITEMS),
        C("amount", "float", "금액", nullable=False, unit="KRW"),
        C("citation", "text", "근거 조항", nullable=False,
          citation="금융투자업규정 제3-23조"),
        C("note", "text", "비고", nullable=True),
    ),
    primary_key=("asof", "item"),
    note="운영위험액 = max(영업별 영업이익 기준, 법정최소자기자본의 10%) ± 등급 조정 + "
         "집합투자재산위험액. 산식 구성 없이 합계만 받은 실행은 '운영위험액' 1행이다.",
)

NCR_CAPITAL_ITEM = TableSpec(
    name="ncr_capital_item", korean="영업용순자본 구성", product="PRD-NCR",
    grain="기준일 × 구분 × 항목 1행",
    columns=(
        C("asof", "date", "기준일", nullable=False),
        C("section", "string", "구분", nullable=False, allowed=CAPITAL_SECTIONS),
        C("item", "string", "항목", nullable=False),
        C("amount", "float", "금액", nullable=False, unit="KRW", min_value=0.0),
        C("signed_amount", "float", "합산 금액", nullable=False, unit="KRW",
          note="부채총액과 차감항목은 음수다"),
        C("citation", "text", "근거 조항", nullable=False,
          citation="금융투자업규정 제3-11조①, 제3-12조, 제3-14조"),
    ),
    primary_key=("asof", "section", "item"),
    note="서식의 차감·가산 항목은 0원이어도 행을 남긴다. 누락과 0원을 구분하기 위해서다.",
)

NCR_REQUIRED_CAPITAL = TableSpec(
    name="ncr_required_capital", korean="필요유지자기자본", product="PRD-NCR",
    grain="기준일 × 인가업무 단위 1행",
    columns=(
        C("asof", "date", "기준일", nullable=False),
        C("license", "string", "인가업무 단위", nullable=False),
        C("description", "text", "단위 설명", nullable=False),
        C("minimum_capital", "float", "최저자기자본", nullable=False, unit="KRW",
          min_value=0.0, citation="자본시장법 시행령 별표 1"),
        C("maintenance_factor", "float", "유지 비율", nullable=False, unit="ratio",
          min_value=0.0, max_value=1.0, citation="시행령 제19조①1 (100분의 70)"),
        C("requirement", "float", "필요유지자기자본", nullable=False, unit="KRW",
          min_value=0.0),
        C("source", "string", "출처", nullable=False),
    ),
    primary_key=("asof", "license"),
)

NCR_RATIO = TableSpec(
    name="ncr_ratio", korean="순자본비율 판정", product="PRD-NCR",
    grain="기준일 1행",
    columns=(
        C("asof", "date", "기준일", nullable=False),
        C("net_operating_capital", "float", "영업용순자본", nullable=False, unit="KRW"),
        C("total_risk", "float", "총위험액", nullable=False, unit="KRW", min_value=0.0),
        C("surplus", "float", "영업용순자본 - 총위험액", nullable=False, unit="KRW"),
        C("required_capital", "float", "필요유지자기자본", nullable=False, unit="KRW",
          min_value=0.0),
        C("ncr", "float", "순자본비율", nullable=False, unit="ratio",
          citation="금융투자업규정 제3-6조 (1.00 = 100%)"),
        C("legacy_ncr", "float", "舊 영업용순자본비율", nullable=True, unit="ratio",
          note="영업용순자본 / 총위험액. 분모가 다르므로 순자본비율과 비교하지 않는다"),
        C("leverage_ratio", "float", "레버리지비율", nullable=True, unit="ratio",
          citation="제3-6조4, 별표 10의2"),
        C("action", "string", "적기시정조치", nullable=False, allowed=ACTION_ORDER,
          citation="제3-26조~제3-28조"),
        C("triggers", "text", "발동 사유", nullable=True),
        C("early_warning", "bool", "내부 조기경보 (150% 미만)", nullable=False),
        C("input_basis", "text", "입력 근거", nullable=False),
    ),
    primary_key=("asof",),
    note="순자본비율 = (영업용순자본 - 총위험액) / 필요유지자기자본.",
)

SPECS: tuple[TableSpec, ...] = (
    NCR_EXPOSURE, NCR_MARKET_RISK, NCR_CREDIT_RISK, NCR_OP_RISK,
    NCR_CAPITAL_ITEM, NCR_REQUIRED_CAPITAL, NCR_RATIO)


def _typed(df: pd.DataFrame, spec: TableSpec) -> pd.DataFrame:
    """스펙 순서·형으로 맞춘다. 빈 원장도 형을 갖게 한다 (검증이 형을 본다)."""
    out = pd.DataFrame({c: df[c] if c in df.columns else pd.Series(dtype=object)
                        for c in spec.column_names})
    for col in spec.columns:
        s = out[col.name]
        if col.dtype == "float":
            out[col.name] = pd.to_numeric(s, errors="raise").astype("float64")
        elif col.dtype == "int":
            out[col.name] = (s.astype("Int64") if col.nullable
                             else s.astype("int64"))
        elif col.dtype == "bool":
            out[col.name] = s.astype(bool)
        else:
            out[col.name] = s.astype(object).where(s.notna(), None)
    return out.reset_index(drop=True)


def _tie(name: str, got: float, want: float) -> None:
    if abs(float(got) - float(want)) > TOL:
        raise ValueError(f"{name} 합계 {got:,.2f} 가 산출 결과 {want:,.2f} 와 다르다")


# ---------------------------------------------------------------- 산출 원장 일곱 장

def exposure_frame(run, asof: str) -> pd.DataFrame:
    """`ncr_exposure.ExposureRun` 의 행. 원장 입력이 없으면 0행."""
    if run is None or run.rows.empty:
        return _typed(pd.DataFrame(), NCR_EXPOSURE)
    r = run.rows
    df = pd.DataFrame({
        "asof": asof, "row_id": r["id"], "bs_section": r["bs_section"],
        "account": r["account"], "label": r["label"], "side": r["side"],
        "amount": r["amount"], "ccy": r["ccy"].fillna("KRW"),
        "treatment": r["treatment"], "item": r["item"], "method": r["method"],
        "rule": r["rule"], "rv": r["rv"], "risk": r["risk"],
        "counterparty": r["counterparty"], "basis": r["basis"],
        "evidence": r["evidence"], "assumption": r["assumption"],
    })
    return _typed(df, NCR_EXPOSURE)


def _risk_detail(n, component: str) -> pd.DataFrame:
    d = n.risk.detail
    return d[d["component"] == component] if len(d) else d


def market_frame(n, asof: str, run=None) -> pd.DataFrame:
    d = _risk_detail(n, "시장위험액")
    if not len(d):
        return _typed(pd.DataFrame(), NCR_MARKET_RISK)
    rows = []
    for _, x in d.iterrows():
        cnt = None
        if run is not None:
            cnt = (len(run.fx_positions) if x["item"] == "외환위험액"
                   else int((run.rows["treatment"] == x["item"]).sum()))
        rows.append({"asof": asof, "item": x["item"], "amount": float(x["amount"]),
                     "exposure_rows": cnt, "citation": MARKET_CITATION[x["item"]]})
    df = _typed(pd.DataFrame(rows), NCR_MARKET_RISK)
    _tie("ncr_market_risk", df["amount"].sum(), n.risk.market_risk)
    if run is not None:
        for _, x in df.iterrows():
            if x["item"] == "외환위험액":
                continue
            got = run.rows.loc[run.rows["treatment"] == x["item"], "risk"].sum()
            _tie(f"ncr_exposure {x['item']}", got, x["amount"])
    return df


def credit_frame(n, asof: str, run=None) -> pd.DataFrame:
    d = _risk_detail(n, "신용위험액")
    if not len(d):
        return _typed(pd.DataFrame(), NCR_CREDIT_RISK)
    credit_rows = (run.rows[run.rows["treatment"] == "신용"]
                   if run is not None else None)
    rows = []                  # + 0.0 은 -0.0 을 0.0 으로 바꾼다 (화면에 -0 이 찍히지 않게)
    for _, x in d.iterrows():
        cnt = (int((credit_rows["item"] == x["item"]).sum())
               if credit_rows is not None else None)
        rows.append({"asof": asof, "item": x["item"], "amount": float(x["amount"]),
                     "signed_amount": float(x["signed_amount"]) + 0.0,
                     "exposure_rows": cnt, "citation": CREDIT_CITATION})
    df = _typed(pd.DataFrame(rows), NCR_CREDIT_RISK)
    _tie("ncr_credit_risk", df["signed_amount"].sum(), n.risk.credit_risk)
    if credit_rows is not None:
        for _, x in df.iterrows():
            got = credit_rows.loc[credit_rows["item"] == x["item"], "risk"].sum()
            _tie(f"ncr_exposure {x['item']}", got, x["amount"])
    return df


def op_frame(n, asof: str) -> pd.DataFrame:
    op = n.operational
    total = float(n.risk.operational_risk)
    if op is None:
        rows = [{"asof": asof, "item": "운영위험액", "amount": total,
                 "citation": OP_CITATION["운영위험액"],
                 "note": "산식 구성 없이 합계만 받은 실행이다"}]
        return _typed(pd.DataFrame(rows), NCR_OP_RISK)
    vals = {"영업별 영업이익 기준": op.business_line_amount,
            "법정최소자기자본의 10%": op.floor, "기준금액": op.base,
            "위험관리등급 조정": op.grade_adjustment,
            "집합투자재산위험액": op.collective_investment_risk,
            "운영위험액": op.total}
    notes = {"위험관리등급 조정": (f"평가등급 {op.grade}" if op.grade is not None
                              else "가감 금액을 입력으로 받았다"),
             "집합투자재산위험액": "해설서(2018.1) 수록본과 현행(2026.9.9 시행) 제3-23조 "
                              "본문에 모두 없는 항목이다. 서식의 가산 항목으로 받는다"}
    df = _typed(pd.DataFrame([{
        "asof": asof, "item": k, "amount": float(v), "citation": OP_CITATION[k],
        "note": notes.get(k)} for k, v in vals.items()]), NCR_OP_RISK)
    _tie("ncr_op_risk 기준금액", op.base, max(op.business_line_amount, op.floor))
    _tie("ncr_op_risk", op.base + op.grade_adjustment + op.collective_investment_risk,
         total)
    _tie("ncr_op_risk 운영위험액", op.total, total)
    return df


def capital_frame(n, asof: str, run=None) -> pd.DataFrame:
    noc = n.noc
    rows = [("순재산액", "자산총액", noc.total_assets, 1.0, "제3-11조①"),
            ("순재산액", "부채총액", noc.total_liabilities, -1.0, "제3-11조①")]
    rows += [("차감항목", r.item, r.amount, -1.0, NCR_DEDUCTION_BASIS[r.item])
             for r in noc.deductions.itertuples()]
    rows += [("가산항목", r.item, r.amount, 1.0, NCR_ADDITION_BASIS[r.item])
             for r in noc.additions.itertuples()]
    df = _typed(pd.DataFrame([{        # + 0.0: 금액 0 인 차감 행의 -0.0 을 0.0 으로
        "asof": asof, "section": s, "item": i, "amount": float(a),
        "signed_amount": sign * float(a) + 0.0, "citation": c}
        for s, i, a, sign, c in rows]), NCR_CAPITAL_ITEM)
    _tie("ncr_capital_item", df["signed_amount"].sum(), noc.net_operating_capital)
    if run is not None:
        for sec, treat in (("차감항목", "차감"), ("가산항목", "가산")):
            led = run.rows[run.rows["treatment"] == treat]
            for _, x in df[df["section"] == sec].iterrows():
                got = led.loc[led["item"] == x["item"], "amount"].sum()
                _tie(f"ncr_exposure {x['item']}", got, x["amount"])
    return df


def required_frame(n, asof: str) -> pd.DataFrame:
    lic = n.licenses
    df = _typed(pd.DataFrame({
        "asof": asof, "license": lic["license"], "description": lic["description"],
        "minimum_capital": lic["minimum_capital"],
        "maintenance_factor": MAINTENANCE_FACTOR,
        "requirement": lic["requirement"], "source": lic["source"]}),
        NCR_REQUIRED_CAPITAL)
    _tie("ncr_required_capital", df["requirement"].sum(), n.required_capital)
    return df


def ratio_frame(n, asof: str, *, input_basis: str) -> pd.DataFrame:
    noc = n.noc.net_operating_capital
    _tie("ncr_ratio surplus", noc - n.risk.total, n.surplus)
    if abs(n.surplus / n.required_capital - n.ncr) > 1e-12:
        raise ValueError("ncr_ratio 순자본비율이 (영업용순자본 - 총위험액) / "
                         "필요유지자기자본 과 다르다")
    legacy = n.legacy_ncr if n.legacy_ncr != float("inf") else None
    return _typed(pd.DataFrame([{
        "asof": asof, "net_operating_capital": noc, "total_risk": n.risk.total,
        "surplus": n.surplus, "required_capital": n.required_capital,
        "ncr": n.ncr, "legacy_ncr": legacy,
        "leverage_ratio": n.leverage.ratio if n.leverage is not None else None,
        "action": n.action,
        "triggers": "; ".join(n.action_triggers) or None,
        "early_warning": bool(n.early_warning), "input_basis": input_basis}]),
        NCR_RATIO)


def ledger_frames(n, asof: str, *, input_basis: str, exposure_run=None
                  ) -> dict[str, pd.DataFrame]:
    """한 `NCRResult` 에서 산출 원장 일곱 장. 합계가 어긋나면 거부한다.

    `exposure_run` 은 익스포져 원장으로 산출한 실행(`ncr_exposure.ExposureRun`)이다.
    주면 익스포져 행과 서식 항목의 합을 서로 대사하고, 그 실행의 결과가 `n` 이어야
    한다.
    """
    if exposure_run is not None and exposure_run.result is not n:
        raise ValueError("익스포져 실행의 결과와 다른 NCRResult 로 원장을 만들 수 없다")
    return {
        "ncr_exposure": exposure_frame(exposure_run, asof),
        "ncr_market_risk": market_frame(n, asof, exposure_run),
        "ncr_credit_risk": credit_frame(n, asof, exposure_run),
        "ncr_op_risk": op_frame(n, asof),
        "ncr_capital_item": capital_frame(n, asof, exposure_run),
        "ncr_required_capital": required_frame(n, asof),
        "ncr_ratio": ratio_frame(n, asof, input_basis=input_basis),
    }
