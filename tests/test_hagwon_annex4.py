"""학원법 시행령 별표 4 계산: 손계산 정수, 독립 오라클, 경계·음수·입력 검증."""
import ast
from decimal import Decimal as D
from fractions import Fraction
from pathlib import Path

import pytest
from pydantic import ValidationError

from eval.hagwon_eval import TOLERANCE, load_cases, run_case, to_inputs
from eval.oracle.hagwon import expected_hagwon_amount
from refundkeeper.rules.hagwon_annex4 import RULE_ID, HagwonInputs, Provider, Reason, calculate_annex4
from refundkeeper.schemas.result import ResultKind

ROOT = Path(__file__).resolve().parents[1]
KW = dict(rounding="ROUND_HALF_UP", rounding_mode_name="ROUND_HALF_UP", rule_version="2026-10-01",
          kind=ResultKind.OFFICIAL_APPLICABLE)


@pytest.fixture(scope="module")
def cases():
    return {c["case_id"]: c for c in load_cases()}


def test_oracle_has_no_dependency_on_rule_code():
    module = ast.parse((ROOT / "eval/oracle/hagwon.py").read_text(encoding="utf-8"))
    for node in ast.walk(module):
        if isinstance(node, ast.Import):
            assert all(not name.name.startswith("refundkeeper") for name in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("refundkeeper")


# 손으로 계산한 값(구현·오라클과 무관)
HAND = {
    "hg-a-isolation-after": 200000,            # 300000 − 300000/30×10
    "hg-a-isolation-day-zero": 300000,
    "hg-b-provider-unable-half": 225000,       # 450000 − 450000/90×45
    "hg-c1-before-start": 240000,
    "hg-c1-under-third": 160000,               # 240000 × 2/3
    "hg-c1-just-under-third": 160000,          # 9.9/30 = 0.33 < 1/3
    "hg-c1-between-third-and-half": 120000,    # 240000 × 1/2
    "hg-c1-over-half": 0,
    "hg-c2-study-room-before-use": 120000,
    "hg-c2-study-room-after-use": 80000,       # 120000 − 4000×10
    "hg-cn-over-month-before-start": 600000,
    "hg-cn-over-month-over-half": 400000,      # 해당 월 0 + 나머지 월 400000
    "hg-cn-over-month-study-room": 410000,     # (150000 − 40000) + 300000
    "hg-remote-deduction": 150000,             # (300000 − 100000) − 50000
}


@pytest.mark.parametrize("case_id, expected", HAND.items())
def test_amounts_match_hand_calculation_and_oracle(cases, case_id, expected):
    case = cases[case_id]
    assert expected_hagwon_amount(case["inputs"]) == (Fraction(expected), False)
    result = run_case(case)
    assert result.amount_exact == D(expected) and result.status == "OK"
    assert result.rule_id == RULE_ID and result.kind is ResultKind.OFFICIAL_APPLICABLE


def test_non_integer_amounts_keep_full_precision(cases):
    fraction = run_case(cases["hg-b-provider-unable-fraction"])                  # 100000 − 100000/30×7
    assert abs(Fraction(fraction.amount_exact) - (Fraction(100000) - Fraction(100000, 30) * 7)) <= TOLERANCE
    assert fraction.amount_rounded == D(76667)
    over = run_case(cases["hg-cn-over-month-under-third"])                       # 200000×2/3 + 400000
    assert abs(Fraction(over.amount_exact) - (Fraction(400000, 3) + 400000)) <= TOLERANCE


@pytest.mark.parametrize("case_id, variants", [
    ("hg-c1-edge-third", {"1/3 경과 전 구간": D(160000), "1/3 경과 후 구간": D(120000)}),
    ("hg-c1-edge-half", {"1/2 경과 전 구간": D(120000), "1/2 경과 후 구간": D(0)}),
    ("hg-cn-over-month-edge-half", {"1/2 경과 전 구간": D(500000), "1/2 경과 후 구간": D(400000)}),
])
def test_exact_boundaries_withhold_the_amount_and_show_both_candidates(cases, case_id, variants):
    result = run_case(cases[case_id])
    assert result.amount_exact is None and result.amount_rounded is None          # 구간을 정하지 않는다
    assert result.status == "NEEDS_CONFIRMATION" and "구간 경계" in result.missing_facts[0]
    assert result.policy_variants == variants
    assert expected_hagwon_amount(cases[case_id]["inputs"]) == (None, True)


def test_negative_result_is_kept_but_flagged(cases):
    result = run_case(cases["hg-c2-study-room-negative"])                        # 120000 − 4000×40
    assert result.amount_exact == D(-40000) and result.status == "NEEDS_CONFIRMATION"
    assert expected_hagwon_amount(cases["hg-c2-study-room-negative"]["inputs"]) == (Fraction(-40000), True)


def test_runner_agrees_with_oracle_on_every_case(cases):
    for case in cases.values():
        expected, needs = expected_hagwon_amount(case["inputs"])
        result = run_case(case)
        assert (result.status == "NEEDS_CONFIRMATION") == needs, case["case_id"]
        if expected is None:
            assert result.amount_exact is None, case["case_id"]
        else:
            assert abs(Fraction(result.amount_exact) - expected) <= TOLERANCE, case["case_id"]


def test_open_questions_are_stated_on_the_result(cases):
    assert any("확인이 필요" in n for n in run_case(cases["hg-a-isolation-after"]).notes)         # 일할계산 해석
    assert any("나머지 월" in n for n in run_case(cases["hg-cn-over-month-under-third"]).notes)   # 나머지 월


def test_remote_lesson_amount_is_subtracted_in_every_branch():
    base = dict(paid=D(240000), reason=Reason.LEARNER_WITHDRAWAL, provider=Provider.ACADEMY, started=True,
                total_lesson_hours=D(30), elapsed_lesson_hours=D(6))
    plain = calculate_annex4(HagwonInputs(**base), **KW).amount_exact
    remote = calculate_annex4(HagwonInputs(**base, remote_lesson_amount=D(10000)), **KW).amount_exact
    assert plain - remote == D(10000)


@pytest.mark.parametrize("bad", [
    dict(reason=Reason.ISOLATION, paid=D(1)),                                              # 일수 없음
    dict(reason=Reason.PROVIDER_UNABLE, paid=D(1), period_days=10, elapsed_days=11),       # 경과가 기간 초과
    dict(reason=Reason.LEARNER_WITHDRAWAL, paid=D(1), total_lesson_hours=D(10)),           # 경과 시간 없음
    dict(reason=Reason.LEARNER_WITHDRAWAL, paid=D(1), total_lesson_hours=D(10), elapsed_lesson_hours=D(11)),
    dict(reason=Reason.LEARNER_WITHDRAWAL, paid=D(1), provider=Provider.STUDY_ROOM, daily_fee=D(1)),   # 사용 일수 없음
    dict(reason=Reason.LEARNER_WITHDRAWAL, paid=D(1), over_one_month=True, total_lesson_hours=D(10),
         elapsed_lesson_hours=D(1)),                                                       # 월 교습비등 없음
    dict(reason=Reason.LEARNER_WITHDRAWAL, paid=D(-1), started=False),                     # 음수 납부액
])
def test_inconsistent_or_missing_inputs_are_rejected_not_guessed(bad):
    with pytest.raises(ValidationError):
        HagwonInputs(**bad)


def test_not_started_withdrawal_needs_no_other_inputs():
    result = calculate_annex4(HagwonInputs(reason=Reason.LEARNER_WITHDRAWAL, paid=D(50000), started=False), **KW)
    assert result.amount_exact == D(50000)
    assert to_inputs({"reason": "C", "paid": "1", "started": False}).provider is Provider.ACADEMY
