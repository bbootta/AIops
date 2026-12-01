"""공시 수치로 금융투자업자의 순자본비율을 산출하고 공시값과 대사한다 (RYNTA PRD-NCR).

입력은 JSON 한 파일이다(스키마 `heimdall.ncr_disclosure/1`, 형식은 `load_input`).
실기관의 실명과 출처 문서는 저장소 밖에 둔다. 저장소에는 익명 표기한 공시 사례
(`risk_lib/data/ncr_disclosure/`, 기관명 예: KK증권사)만 두고, 단위 테스트는 합성
수치를 쓴다.

    load_input(path)              입력 형식 검증
    compute(inp)                  엔진 산출 (risk_lib.ncr, 결정론)
    reconcile_to_disclosure(...)  공시 합계·비율과 원 단위 대사
    cross_check(inp)              재무상태표 계정으로 서식 항목을 다시 세는 교차검증
    self_validation(...)          자체검증(2선)
    independent.build_ncr_request 상시 독립검증(3선) 요청
    render_page(...)              64번 화면과 같은 본문의 단독 HTML
    case_runs()                   저장소에 둔 공시 사례의 산출 (64번 화면·스튜디오가 쓴다)

    python -m risk_lib.ncr_disclosure --input A.json [--prior B.json] --out DIR

엔진은 공시 서식의 항목 금액을 받아 합산하고 비율과 적기시정조치를 다시 낸다.
위험액 세부를 포지션 단위로 다시 산정하지 않는다. 그 사실은 2선 WARN 과 3선
요청의 가정 목록에 남는다.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from risk_lib.ncr import (
    NCRResult, compute_leverage, compute_ncr, compute_operational_risk,
    reconcile_prior_period, required_capital, sum_risk_items,
)

SCHEMA = "heimdall.ncr_disclosure/1"
CASE_DIR = Path(__file__).parent / "data" / "ncr_disclosure"   # 저장소에 둔 공시 사례
_REPO_ROOT = Path(__file__).resolve().parents[1]
AMOUNT_TOL = 0.5                      # 공시 금액은 원 단위 정수다
DEFAULT_METHODS = {"시장위험액": "표준방법 (공시 서식 금액)",
                   "신용위험액": "표준방법 (공시 서식 금액)",
                   "운영위험액": "제3-23조 산식"}

# 공시 대사 항목: 키, 이름, 단위('원' 또는 '%'). 값은 `_engine_values` 가 낸다.
DISCLOSED_FIELDS = (
    ("net_worth", "B/S상 순재산액", "원"),
    ("total_deduction", "차감항목계", "원"),
    ("total_addition", "가산항목계", "원"),
    ("net_operating_capital", "영업용순자본", "원"),
    ("market_risk", "시장위험액", "원"),
    ("credit_risk", "신용위험액", "원"),
    ("operational_business_line", "운영위험액 나. 영업별 영업이익 합계", "원"),
    ("operational_floor", "운영위험액 가. 법정자본금의 10%", "원"),
    ("operational_risk", "운영위험액", "원"),
    ("total_risk", "총위험액", "원"),
    ("surplus", "잉여자본 (영업용순자본 - 총위험액)", "원"),
    ("legal_minimum_capital", "법정자본금 (인가업무 최저자기자본 합계)", "원"),
    ("required_capital", "필요유지자기자본", "원"),
    ("ncr_pct", "순자본비율", "%"),
    ("leverage_pct", "레버리지비율", "%"),
)
_TARGET_KIND = {"차감": "deductions", "가산": "additions",
                "시장": "market_risk_items", "신용": "credit_risk_items"}
# 단독 보고서 서식: Pretendard 계열 글꼴을 먼저 쓰고(없으면 시스템 글꼴), 원 단위
# 금액과 표 머리글은 줄을 바꾸지 않으며, 한글 낱말은 중간에서 끊지 않는다.
_PAGE_CSS = ("body{font-family:'Pretendard','Pretendard Variable','Apple SD Gothic Neo',"
             "'Malgun Gothic','Segoe UI',sans-serif}"
             "table.t th,table.t td.r{white-space:nowrap}"
             "table.t td{word-break:keep-all}")


def load_input(path: str | Path) -> dict:
    """입력 파일을 읽고 형식을 확인한다. 틀리면 무엇이 틀렸는지 말하고 멈춘다."""
    inp = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_input(inp)
    return inp


def validate_input(inp: dict) -> None:
    if inp.get("schema") != SCHEMA:
        raise ValueError(f"스키마가 {SCHEMA} 가 아니다: {inp.get('schema')!r}")
    missing = [k for k in ("institution_label", "institution_code", "asof",
                           "balance_sheet", "deductions", "additions",
                           "operational_risk", "licenses") if k not in inp]
    for comp, items in (("market_risk", "market_risk_items"),
                        ("credit_risk", "credit_risk_items")):
        if (comp in inp) == (items in inp):
            missing.append(f"{comp} 또는 {items} 중 하나")
    if missing:
        raise ValueError(f"입력 누락: {missing}")
    bs = inp["balance_sheet"]
    if "total_equity" in bs:
        gap = bs["total_assets"] - bs["total_liabilities"] - bs["total_equity"]
        if abs(gap) > AMOUNT_TOL:
            raise ValueError(f"재무상태표 자산 - 부채 != 자본 (차이 {gap:,.0f}원)")


def _legal_minimum(inp: dict) -> float:
    _, lic = required_capital(inp["licenses"])
    return float(lic["minimum_capital"].sum())


def compute(inp: dict) -> NCRResult:
    """입력 한 벌로 순자본비율을 산출한다. 같은 입력은 같은 결과를 낸다."""
    detail, totals = {}, {}
    for comp, key, items in (("시장위험액", "market_risk", "market_risk_items"),
                             ("신용위험액", "credit_risk", "credit_risk_items")):
        if items in inp:
            detail[comp] = inp[items]
            totals[key] = sum_risk_items(comp, inp[items])
        else:
            totals[key] = float(inp[key])
    opin = inp["operational_risk"]
    if isinstance(opin, dict):
        op = compute_operational_risk(
            legal_minimum_capital=float(opin.get("legal_minimum_capital",
                                                 _legal_minimum(inp))),
            business_line_amount=opin.get("business_line_amount"),
            business_line_income=opin.get("business_line_income"),
            risk_grade=opin.get("risk_grade"),
            grade_adjustment=opin.get("grade_adjustment"),
            collective_investment_risk=float(opin.get("collective_investment_risk", 0.0)))
    else:
        op = float(opin)
    lev = inp.get("leverage")
    bs = inp["balance_sheet"]
    return compute_ncr(
        float(bs["total_assets"]), float(bs["total_liabilities"]),
        market_risk=totals["market_risk"], credit_risk=totals["credit_risk"],
        operational_risk=op, licenses=inp["licenses"],
        deductions=inp["deductions"], additions=inp["additions"],
        risk_methods=inp.get("risk_methods", DEFAULT_METHODS),
        risk_detail=detail or None,
        leverage=compute_leverage(**lev) if lev else None,
        consecutive_net_loss=bool(inp.get("consecutive_net_loss", False)))


def _engine_values(n: NCRResult) -> dict[str, float | None]:
    op = n.operational
    return {
        "net_worth": n.noc.net_worth,
        "total_deduction": n.noc.total_deduction,
        "total_addition": n.noc.total_addition,
        "net_operating_capital": n.noc.net_operating_capital,
        "market_risk": n.risk.market_risk,
        "credit_risk": n.risk.credit_risk,
        "operational_business_line": op.business_line_amount if op else None,
        "operational_floor": op.floor if op else None,
        "operational_risk": n.risk.operational_risk,
        "total_risk": n.risk.total,
        "surplus": n.surplus,
        "legal_minimum_capital": float(n.licenses["minimum_capital"].sum()),
        "required_capital": n.required_capital,
        "ncr_pct": n.ncr * 100,
        "leverage_pct": n.leverage.ratio * 100 if n.leverage else None,
    }


def reconcile_to_disclosure(n: NCRResult, disclosed: dict,
                            notes: dict | None = None) -> pd.DataFrame:
    """공시값과 엔진값을 같은 항목끼리 대사한다.

    금액은 0.5원, 비율은 공시 자릿수의 반올림 폭(소수 둘째 자리면 0.005%p)까지를
    일치로 본다. 공시에 없는 항목은 '공시 없음' 으로 남기고 일치로 세지 않는다.
    비율은 숫자 또는 {"value": .., "decimals": ..} 로 준다(숫자면 소수 둘째 자리).
    """
    eng = _engine_values(n)
    notes = notes or {}
    rows = []
    for key, name, unit in DISCLOSED_FIELDS:
        if key not in disclosed:
            continue
        raw = disclosed[key]
        dec = None
        if isinstance(raw, dict):
            value, dec = float(raw["value"]), int(raw.get("decimals", 2))
        else:
            value = float(raw)
        tol = AMOUNT_TOL if unit == "원" else 0.5 * 10 ** -(2 if dec is None else dec)
        mine = eng.get(key)
        diff = None if mine is None else mine - value
        status = ("엔진값 없음" if mine is None else
                  "일치" if abs(diff) <= tol + 1e-9 else "불일치")
        rows.append({"key": key, "항목": name, "단위": unit, "공시": value,
                     "Heimdall": mine, "차이": diff, "허용오차": tol,
                     "판정": status, "비고": notes.get(key, "")})
    return pd.DataFrame(rows, columns=["key", "항목", "단위", "공시", "Heimdall",
                                       "차이", "허용오차", "판정", "비고"])


def cross_check(inp: dict) -> pd.DataFrame:
    """재무상태표 계정 금액으로 서식 항목을 다시 센다 (상향식 독립 재계산).

    규칙은 입력의 `bs_cross_checks` 에 있다. 대상은 '차감:항목', '가산:항목',
    '시장:항목', '신용:항목' 이고, 항은 계정 금액 × 계수의 합이다. 매핑은 '확정',
    '추정'(계정 대응이 공시되지 않아 합이 맞는 조합으로 본 것), '부분'(일부만 설명)
    중 하나다. 추정과 부분은 2선 WARN 으로 남는다.
    """
    rows = []
    for rule in inp.get("bs_cross_checks", []):
        kind, _, item = str(rule["target"]).partition(":")
        if kind not in _TARGET_KIND:
            raise ValueError(f"교차검증 대상 구분이 틀렸다: {rule['target']}")
        pool = inp.get(_TARGET_KIND[kind], {})
        if item not in pool:
            raise ValueError(f"교차검증 대상이 입력에 없다: {rule['target']}")
        target = float(pool[item])
        recomputed = sum(float(t["amount"]) * float(t.get("factor", 1.0))
                         for t in rule["terms"])
        diff = recomputed - target
        mapping = rule.get("mapping", "확정")
        if mapping not in ("확정", "추정", "부분"):
            raise ValueError(f"매핑 구분은 확정·추정·부분 중 하나다: {mapping}")
        rows.append({
            "대상": rule["target"], "서식 금액": target, "재무상태표 재계산": recomputed,
            "차이": diff, "근거": rule.get("basis", ""), "매핑": mapping,
            "판정": "일치" if abs(diff) <= 1.0 else "잔차",
            "계산": " + ".join(
                f"{t['account']} {float(t['amount']):,.0f}"
                + ("" if float(t.get("factor", 1.0)) == 1.0
                   else f" × {float(t['factor']):g}") for t in rule["terms"]),
            "비고": rule.get("note", ""),
        })
    return pd.DataFrame(rows, columns=["대상", "서식 금액", "재무상태표 재계산", "차이",
                                       "근거", "매핑", "판정", "계산", "비고"])


def self_validation(n: NCRResult, inp: dict, recon: pd.DataFrame,
                    xcheck: pd.DataFrame):
    """자체검증(2선). 엔진과 같은 코드·가정을 쓰는 점검이며 독립검증이 아니다."""
    from risk_lib.validation import consistency as C
    rep = C.ValidationReport()
    C._check_ncr(n, {"institution_type": inp.get("institution_type", "증권")}, rep)

    bad = recon[recon["판정"] == "불일치"]
    matched = int((recon["판정"] == "일치").sum())
    rep.add(C.ConsistencyCheck(
        "ncr_disclosure_reconciles",
        "FAIL" if len(bad) else ("PASS" if matched else "WARN"),
        "; ".join(f"{r['항목']} 공시 {r['공시']:,.2f} != 산출 {r['Heimdall']:,.2f}"
                  for _, r in bad.iterrows()) if len(bad) else
        (f"공시 {matched}개 항목이 허용오차 안에서 일치" if matched else
         "대사할 공시값이 없다"),
        blocks_approval=bool(len(bad))))

    op = n.operational
    if op is None:
        rep.add(C.ConsistencyCheck(
            "ncr_operational_formula", "WARN",
            "운영위험액을 금액으로만 받아 제3-23조 산식(max(영업이익 기준, 법정최소"
            "자기자본 10%))을 확인하지 못했다"))
    else:
        expected = (max(op.business_line_amount, op.floor) + op.grade_adjustment
                    + op.collective_investment_risk)
        ok = abs(expected - n.risk.operational_risk) <= AMOUNT_TOL
        rep.add(C.ConsistencyCheck(
            "ncr_operational_formula", "PASS" if ok else "FAIL",
            f"운영위험액 {n.risk.operational_risk:,.0f} = max(영업이익 기준 "
            f"{op.business_line_amount:,.0f}, 최저자기자본 10% {op.floor:,.0f}) "
            f"+ 가감 {op.grade_adjustment:,.0f} + 집합투자재산 "
            f"{op.collective_investment_risk:,.0f}"
            + ("" if ok else f" 이어야 하나 재계산 {expected:,.0f}")))

    if not len(xcheck):
        rep.add(C.ConsistencyCheck("ncr_bs_crosscheck", "WARN",
                                   "재무상태표 교차검증 규칙이 없다"))
    else:
        weak = xcheck[(xcheck["판정"] != "일치") | (xcheck["매핑"] != "확정")]
        rep.add(C.ConsistencyCheck(
            "ncr_bs_crosscheck", "WARN" if len(weak) else "PASS",
            f"{len(xcheck)}개 항목 중 확정 매핑 일치 {len(xcheck) - len(weak)}개"
            + ("" if not len(weak) else "; 확인 필요: " + "; ".join(
                f"{r['대상']} {r['매핑']} 매핑, 차이 {r['차이']:,.0f}원"
                for _, r in weak.iterrows()))))

    if n.leverage is None:
        rep.add(C.ConsistencyCheck(
            "ncr_leverage_axis", "WARN",
            "레버리지 입력이 없어 적기시정조치를 순자본비율 축만으로 판정했다 "
            "(별표 10의2 레버리지 축 미평가)"))
    else:
        rep.add(C.ConsistencyCheck(
            "ncr_leverage_axis", "PASS",
            f"레버리지비율 {n.leverage.ratio:.2%} 로 두 축 판정, 조치 {n.action}",
            metric=float(n.leverage.ratio)))

    if inp.get("data_origin", "외부공시") == "외부공시":
        rep.add(C.ConsistencyCheck(
            "ncr_risk_items_from_disclosure", "WARN",
            "위험액 세부는 공시 서식 금액이다. 포지션 단위의 위험값 적용(시행세칙 "
            "별표 5)은 다시 산정하지 않았으므로, 이 산출은 공시 합계의 재현이지 위험액 "
            "자체의 독립 산정이 아니다"))
    return rep


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def won(x: float | None) -> str:
    """원 단위 표기. 공시 대사에서는 끝자리 원까지 보여야 한다."""
    return "-" if x is None or pd.isna(x) else f"{x:,.0f}원"


@dataclass
class DisclosureRun:
    inp: dict
    result: NCRResult
    recon: pd.DataFrame
    xcheck: pd.DataFrame
    report: object
    prior: NCRResult | None = None
    prior_recon: pd.DataFrame | None = None
    request: object = None
    gate: object = None


def _shown_path(path: str | Path) -> str:
    """재현 명령에 적는 경로. 저장소 안 파일은 저장소 기준 경로, 밖이면 파일명만."""
    p = Path(path).resolve()
    try:
        return p.relative_to(_REPO_ROOT).as_posix()
    except ValueError:
        return p.name


def run(input_path: str | Path, *, prior_path: str | Path | None = None,
        out_dir: str | Path | None = None) -> DisclosureRun:
    """입력 파일에서 산출·대사·2선과 3선 요청까지 만든다. out_dir 을 주면 요청과
    산출물을 거기 쓰고 게이트도 거기서 본다. 주지 않으면 아무것도 쓰지 않고 게이트는
    저장소의 요청 폴더(`independent.DEFAULT_DIR`)에서 본다."""
    from risk_lib.validation import independent as iv
    inp = load_input(input_path)
    n = compute(inp)
    recon = reconcile_to_disclosure(n, inp.get("disclosed", {}),
                                    inp.get("disclosed_notes"))
    xcheck = cross_check(inp)
    report = self_validation(n, inp, recon, xcheck)
    prior = prior_recon = None
    if prior_path is not None:
        pinp = load_input(prior_path)
        prior = compute(pinp)
        prior_recon = reconcile_to_disclosure(prior, pinp.get("disclosed", {}),
                                              pinp.get("disclosed_notes"))
    out = DisclosureRun(inp, n, recon, xcheck, report, prior, prior_recon)

    stem = f"{inp['institution_code']}_{inp['asof']}"
    run_id = f"RUN-{inp['asof'].replace('-', '')}-NCR-{inp['institution_code']}"
    reproduce = [f"python -m risk_lib.ncr_disclosure --input {_shown_path(input_path)}"
                 + (f" --prior {_shown_path(prior_path)}" if prior_path else "")
                 + " --out <출력 폴더>"]
    assumptions = list(inp.get("assumptions", [])) + [
        "위험액 세부(시장 6종·신용 12종)는 공시 서식 금액이며 포지션 단위 위험값 "
        "적용은 다시 산정하지 않았다. 3선은 공시 합계의 재현과 함께 이 한계를 판단한다."]
    out.request = iv.build_ncr_request(
        n, report, run_id=run_id, asof=inp["asof"],
        input_fingerprint=file_sha256(input_path), reproduce=reproduce,
        assumptions=assumptions,
        artefacts=[f"{stem}_ncr.html", f"{stem}_reconciliation.csv",
                   f"{stem}_bs_crosscheck.csv", f"{stem}_val_check.csv",
                   f"{stem}_ncr_component.csv"])
    if out_dir is None:
        out.gate = iv.check_gate(out.request, _REPO_ROOT / iv.DEFAULT_DIR)
        return out

    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    out.request.write(d)
    out.gate = iv.check_gate(out.request, d)

    from risk_lib.datamodel.materialize import ncr_component_frame
    recon.to_csv(d / f"{stem}_reconciliation.csv", index=False, encoding="utf-8-sig")
    xcheck.to_csv(d / f"{stem}_bs_crosscheck.csv", index=False, encoding="utf-8-sig")
    report.to_frame().to_csv(d / f"{stem}_val_check.csv", index=False,
                             encoding="utf-8-sig")
    ncr_component_frame(n, inp["asof"]).to_csv(
        d / f"{stem}_ncr_component.csv", index=False, encoding="utf-8-sig")
    if prior_recon is not None:
        prior_recon.to_csv(d / f"{inp['institution_code']}_{pinp['asof']}"
                           "_reconciliation.csv", index=False, encoding="utf-8-sig")
    (d / f"{stem}_ncr.html").write_text(render_page(out), encoding="utf-8")
    (d / f"{stem}_summary.json").write_text(json.dumps({
        "institution_label": inp["institution_label"], "asof": inp["asof"],
        "ncr_pct": round(n.ncr * 100, 4), "action": n.action,
        "self_validation": validation_lines(out)[0],
        "independent_validation": validation_lines(out)[1],
        "request_id": out.request.request_id, "gate": out.gate.status,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def bundled_cases() -> list[tuple[Path, Path | None]]:
    """저장소에 둔 공시 사례: 기관마다 (최근 기준일 입력, 직전 기준일 입력)."""
    by_code: dict[str, list[tuple[str, Path]]] = {}
    for p in sorted(CASE_DIR.glob("*.json")):
        inp = load_input(p)
        by_code.setdefault(inp["institution_code"], []).append((inp["asof"], p))
    cases = []
    for _, files in sorted(by_code.items()):
        files.sort()
        cases.append((files[-1][1], files[-2][1] if len(files) > 1 else None))
    return cases


@functools.lru_cache(maxsize=None)
def case_runs() -> tuple[DisclosureRun, ...]:
    """저장소 사례의 산출·대사·2선·3선 요청. 파일을 쓰지 않으며, 게이트는 저장소의
    요청 폴더에서 본다 (발신 기록이 거기 있다)."""
    return tuple(run(cur, prior_path=prev) for cur, prev in bundled_cases())


def _num(v) -> float | None:
    return None if v is None or pd.isna(v) else float(v)


def _recon_cells(row) -> list:
    """대사 한 행 (항목, 공시, Heimdall, 차이, 판정). 금액은 숫자로 두어 화면이 자릿수를
    찍고, 비율은 문자열로 적는다. 공시 비율은 공시 자릿수(허용오차에서 되짚는다)로,
    엔진 비율과 차이는 소수 넷째 자리로 적는다."""
    if row["단위"] == "원":
        vals = [_num(row["공시"]), _num(row["Heimdall"]), _num(row["차이"])]
    else:
        dec = round(math.log10(0.5 / row["허용오차"]))
        mine, diff = _num(row["Heimdall"]), _num(row["차이"])
        vals = [f"{row['공시']:,.{dec}f}%",
                None if mine is None else f"{mine:,.4f}%",
                None if diff is None else f"{diff:+.4f}%p"]
    return [row["항목"], *vals, row["판정"]]


def case_summaries() -> list[dict]:
    """화면에 싣는 사례 요약. 값은 산출·대사 결과 그대로이며 화면은 다시 계산하지 않는다."""
    out = []
    for r in case_runs():
        n, inp = r.result, r.inp
        s = r.report.controls_summary()
        out.append({
            "label": inp["institution_label"],
            "label_en": inp.get("institution_label_en") or inp["institution_label"],
            "code": inp["institution_code"],
            "asof": inp["asof"], "origin": inp.get("data_origin", "외부공시"),
            "basis": "연결 기준" if str(inp.get("basis", "")).startswith("연결")
                     else "개별 기준",
            "ncr": float(n.ncr), "action": n.action,
            "leverage": float(n.leverage.ratio) if n.leverage else None,
            "surplus": float(n.surplus),
            "recon": [_recon_cells(row) for _, row in r.recon.iterrows()],
            "matched": int((r.recon["판정"] == "일치").sum()),
            "self_validation": {k: int(s.get(k, 0)) for k in ("PASS", "WARN", "FAIL")},
            "gate": r.gate.status, "request_id": r.request.request_id,
        })
    return out


def validation_lines(run_: DisclosureRun) -> tuple[str, str]:
    """보고에 함께 적는 두 줄 (2선 집계, 3선 상태). 2선은 항등식을 빼고 센다."""
    s = run_.report.controls_summary()
    first = (f"자체검증 (2선)      PASS {s.get('PASS', 0)} · WARN {s.get('WARN', 0)}"
             f" · FAIL {s.get('FAIL', 0)}")
    if run_.request is None:
        return first, "상시 독립검증 (3선)  요청 미작성"
    return first, (f"상시 독립검증 (3선)  {run_.gate.status} "
                   f"({run_.request.request_id})")


def render_page(run_: DisclosureRun) -> str:
    """64번 화면 본문에 공시 대사·교차검증·검증 상태를 붙인 단독 HTML."""
    from risk_lib.ops_pages.market_trading import ncr_page_body
    from risk_lib.report_chrome import CSS, _esc, _table
    inp, n = run_.inp, run_.result
    label = inp["institution_label"]

    def amt(v, unit):
        if v is None or pd.isna(v):
            return "-"
        return won(v) if unit == "원" else f"{v:,.4f}%"

    rrows = [[r["항목"], amt(r["공시"], r["단위"]), amt(r["Heimdall"], r["단위"]),
              amt(r["차이"], r["단위"]), r["판정"], r["비고"]]
             for _, r in run_.recon.iterrows()]
    xrows = [[r["대상"], won(r["서식 금액"]), won(r["재무상태표 재계산"]), won(r["차이"]),
              r["매핑"], r["판정"], r["계산"], r["근거"]]
             for _, r in run_.xcheck.iterrows()]
    vrows = [[c.name, c.status, c.detail] for c in run_.report.checks]
    line2, line3 = validation_lines(run_)
    assumptions = "".join(f"<li>{_esc(a)}</li>" for a in inp.get("assumptions", []))
    extra = f"""
<div class="card"><h2>64-7. 공시 대사 (원 단위)</h2>
{_table(["항목", "공시", "Heimdall", "차이", "판정", "비고"], rrows, right_cols=[1, 2, 3])}
<p class="section-lead">금액은 0.5원, 비율은 공시 자릿수의 반올림 폭까지를 일치로
봅니다. 엔진은 공시 서식의 항목 금액을 입력으로 받아 합계·비율·조치를 다시 냅니다.</p>
</div>
<div class="card"><h2>64-8. 재무상태표 교차검증 (상향식 재계산)</h2>
{_table(["대상", "서식 금액", "재무상태표 재계산", "차이", "매핑", "판정", "계산", "근거"],
        xrows, right_cols=[1, 2, 3]) if xrows else "<p>교차검증 규칙이 없습니다.</p>"}
<p class="section-lead">매핑 '추정' 은 계정 대응이 공시되지 않아 합이 맞는 조합으로 본
것이고, '부분' 은 일부만 설명되는 항목입니다. 둘 다 자체검증 WARN 으로 남습니다.</p>
</div>
<div class="card"><h2>64-9. 검증 상태</h2>
<pre>{_esc(line2)}
{_esc(line3)}</pre>
{_table(["점검", "판정", "내용"], vrows)}
<p class="section-lead">자체검증은 엔진과 같은 코드·가정을 쓰는 2선 점검입니다. 상시
독립검증(3선) 응답 전에는 결재할 수 없습니다 (게이트 fail-closed).</p>
</div>
<div class="card"><h2>64-10. 입력 가정과 미공시 항목</h2>
<ul>{assumptions or "<li>없음</li>"}</ul>
</div>
"""
    callout = (f'<div class="callout"><b>외부공시 산출</b>: {_esc(label)} '
               f'{_esc(inp["asof"])} 공시 서식 금액을 입력으로 Heimdall 엔진이 다시 '
               '계산했습니다. 위험액 세부는 공시 금액이며 포지션 단위 재산정이 '
               '아닙니다. 규제 제출용이 아닙니다.</div>')
    body = ncr_page_body(
        n, heading=f"64. 순자본비율 (NCR): {label}", callout=callout,
        prior=run_.prior,
        recon=(reconcile_prior_period(n, run_.prior) if run_.prior is not None
               else None),
        prior_label="전분기", fmt=won, extra=extra)
    title = f"순자본비율 (NCR) · {label} · {inp['asof']}"
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{_esc(title)}</title>
<style>{CSS}{_PAGE_CSS}</style></head>
<body>
<header class="top"><div class="wrap">
<h1>Heimdall · {_esc(title)}</h1>
<div class="meta">기관 {_esc(label)} · 기준일 {_esc(inp['asof'])} · 자료 {_esc(inp.get('data_origin', '외부공시'))}</div>
</div></header>
<div class="container">{body}</div>
<footer>Heimdall (RYNTA RiskOps) · risk_lib.ncr_disclosure</footer>
</body></html>"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="공시 수치로 순자본비율 산출·대사")
    ap.add_argument("--input", required=True)
    ap.add_argument("--prior")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    r = run(a.input, prior_path=a.prior, out_dir=a.out)
    print(f"{r.inp['institution_label']} {r.inp['asof']} 순자본비율 "
          f"{r.result.ncr * 100:,.2f}% · 적기시정조치 {r.result.action}")
    for line in validation_lines(r):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
