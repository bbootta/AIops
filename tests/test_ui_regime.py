"""메뉴 구조 화면의 규제 구분 (SCREEN_REGIME · REGIME_REASON).

패키지의 기준은 BIS 다. 두 체계의 산출이 상충하는 화면은 BIS·NCR 로 나눠 적고
상대 체계의 대응 화면을 적는다. 상충하지 않는 화면은 공통이다. 구분은 화면의
고정 속성이며 기관에 따라 바뀌지 않으므로 소스에서 고정한다.
"""

from __future__ import annotations

import re
from pathlib import Path

from risk_lib.datamodel import catalog as cat
from risk_lib.ui_studio import app as uiapp
from risk_lib.ui_studio import i18n

SRC = Path(uiapp.__file__).read_text(encoding="utf-8")
_JS = re.search(r'^_JS = r"""(.*?)^"""', SRC, re.S | re.M).group(1)
_DETAIL = _JS[_JS.index("const DETAIL_SCREENS=["):_JS.index("const NAVGROUPS=[")]
_NAV = _JS[_JS.index("const NAVGROUPS=["):_JS.index("function navLeaves(")]
_TABS = _JS[_JS.index("const TABS=["):_JS.index("const REGIME_REASON=")]
_REGIME = _JS[_JS.index("const SCREEN_REGIME={"):_JS.index("let repaintAll=")]
_REASON = _JS[_JS.index("const REGIME_REASON={"):_JS.index("const SCREEN_REGIME={")]

LABELS = re.findall(r"^  \['([^']+)','", _TABS + _DETAIL, re.M)
ENTRIES = re.findall(
    r"^  '([^']+)':\['(공통|BIS|NCR)','([a-z_]+)',(null|'[^']+')\]", _REGIME, re.M)
REGIME = {lab: (sc, key, None if cp == "null" else cp.strip("'"))
          for lab, sc, key, cp in ENTRIES}
REASON = dict(re.findall(r"^  ([a-z_]+):'([^']*)'", _REASON, re.M))
TABLES = {s.name: s for s in cat.ALL_TABLES}
NCR_SCREENS = {"NCR·건전성", "NCR 익스포져", "NCR 시장위험액", "NCR 신용위험액",
               "NCR 운영위험액", "NCR 영업용순자본", "NCR 산출 일정"}


def _entry(label: str) -> str:
    """DETAIL_SCREENS 의 한 화면 정의 (다음 화면 또는 주석 앞까지)."""
    start = _DETAIL.index(f"  ['{label}','")
    nxt = re.compile(r"^  (\[|/\*)", re.M).search(_DETAIL, start + 3)
    return _DETAIL[start:nxt.start() if nxt else len(_DETAIL)]


def _ledgers(label: str) -> set[str]:
    return {t for t in re.findall(r"'([a-z][a-z0-9_]+)'", _entry(label)) if t in TABLES}


def test_every_screen_is_marked_exactly_once():
    assert len(LABELS) == len(set(LABELS)) >= 100
    assert len(ENTRIES) == len(REGIME), "같은 화면이 두 번 적혔다"
    assert set(REGIME) == set(LABELS), (
        sorted(set(LABELS) - set(REGIME)), sorted(set(REGIME) - set(LABELS)))


def test_marks_use_known_reasons():
    for lab, (sc, key, _) in REGIME.items():
        assert key in REASON, (lab, key)
        assert (sc == "공통") == key.startswith("common_"), lab
    assert {k for _, k, _ in REGIME.values()} == set(REASON), "쓰지 않는 근거가 있다"


def test_conflicting_screens_name_a_counterpart_in_the_other_framework():
    other = {"BIS": "NCR", "NCR": "BIS"}
    for lab, (sc, _, cp) in REGIME.items():
        if sc == "공통":
            assert cp is None, lab
        elif cp is not None:
            assert cp in REGIME, (lab, cp)
            assert REGIME[cp][0] == other[sc], (lab, cp)
    # 체계별 요약 화면은 서로를 가리킨다
    assert REGIME["BIS·건전성"][2] == "NCR·건전성"
    assert REGIME["NCR·건전성"][2] == "BIS·건전성"


def test_ncr_marks_are_exactly_the_ncr_screens_and_they_draw_ncr_ledgers_only():
    assert {lab for lab, (sc, _, _) in REGIME.items() if sc == "NCR"} == NCR_SCREENS
    seen: set[str] = set()
    for lab in NCR_SCREENS:
        refs = _ledgers(lab)
        assert refs, lab
        assert {TABLES[t].product for t in refs} == {"PRD-NCR"}, (lab, refs)
        seen |= refs
    # 전용 원장 아홉 장과 구성 원장이 모두 어느 NCR 화면에 그려진다
    from risk_lib import ncr_ledgers as L, ncr_schedule as S
    assert {s.name for s in L.SPECS + S.SPECS} | {"ncr_component"} <= seen


def test_bis_prudential_screen_draws_bank_prudential_ledgers_only():
    refs = _ledgers("BIS·건전성")
    assert refs and {TABLES[t].product for t in refs} == {"PRD-PRU"}, refs
    # 운영 자본(BIS 위험가중자산)은 공통 화면인 손실·회수에 두지 않는다
    assert "opr_capital" not in _ledgers("손실·회수")
    assert "opr_capital" in _ledgers("운영 RWA")


def test_menu_has_a_separate_ncr_group():
    group = re.search(r"\['순자본비율\(NCR\)',\[([^\]]*)\]\]", _NAV, re.S).group(1)
    assert set(re.findall(r"'([^']+)'", group)) == NCR_SCREENS - {"NCR·건전성"}
    reports = re.search(r"\['보고서',\[([^\]]*)\]\]", _NAV).group(1)
    assert "'BIS·건전성'" in reports and "'NCR·건전성'" in reports


def test_reasons_and_marking_strings_have_english():
    en = i18n.ko_to_en()
    for key, ko in REASON.items():
        assert ko in en, key
        assert "—" not in ko and "–" not in ko and "아니라" not in ko, key
    for ko in ("공통", "전체 화면", "규제 구분 근거", "화면명", "메뉴 위치", "규제 구분",
               "대응 화면", "순자본비율(NCR)", *NCR_SCREENS, "BIS·건전성"):
        assert ko in en, ko
