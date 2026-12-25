"""학원 엔진을 동결한 hagwon_v1 27건(명세·사용자 진술·정답)으로 검증한다. 모델 호출 없음.

증빙 값(specs 의 fields)을 확인된 추출값으로 보고 사용자 진술(plans 의 initial_facts)과 합쳐 엔진에 넣는다.
사건별 하드코딩은 없다. 이 테스트는 추출 정확도가 아니라 계산·범위 판정·보류 규칙만 본다.
"""
import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from refundkeeper.config import Settings
from refundkeeper.extract.hagwon_facts import build_hagwon_facts
from refundkeeper.rules.hagwon_engine import evaluate_hagwon_refund

DIR = Path(__file__).resolve().parents[1] / "eval" / "cases" / "synthetic"
load = lambda n: json.loads((DIR / f"hagwon_v1_{n}.json").read_text(encoding="utf-8"))  # noqa: E731
SPECS = {c["case_id"]: c for c in load("specs")}
KEYS = {c["case_id"]: c for c in load("key")}
PLANS = {c["case_id"]: c for c in load("plans")}
SETTINGS = Settings(_env_file=None)


def facts_for(case_id: str, resumed: bool = False):
    spec = SPECS[case_id]
    values = {k: v["value"] for k, v in spec["fields"].items()}
    if resumed:
        values.update({k: v["value"] for k, v in (spec.get("resume_fields") or {}).items()})
    else:
        # 처음 제출 단계에서는 보완 문서의 필드가 없다(명세의 fields 에서 resume 필드를 뺀다).
        for k in (spec.get("resume_fields") or {}):
            values.pop(k, None)
    alt = next((e["value"] for e in spec["extra_items"] if e["field"] == "elapsed_lesson_hours"), None)
    return build_hagwon_facts(PLANS[case_id]["initial_facts"], values, alt)


def _same_amount(actual, expected: str) -> bool:
    return abs(Fraction(actual) - Fraction(expected)) < Fraction(1, 10 ** 12)


@pytest.mark.parametrize("case_id", sorted(KEYS))
def test_first_stage_matches_frozen_key(case_id):
    key = KEYS[case_id]
    out = evaluate_hagwon_refund(facts_for(case_id), SETTINGS)
    assert out.decision == key["stage1_decision"], out
    assert set(out.hold_reasons) == set(key["hold_reasons"]), out
    assert set(out.missing) == set(key["stage1_missing"]), out
    if key["stage1_decision"] != "COMPLETE":
        assert out.result is None or out.result.amount_exact is None, "보류·안내인데 금액을 확정했다"
    else:
        assert out.result.status != "NEEDS_CONFIRMATION"
        assert _same_amount(out.result.amount_exact, key["final_amount_exact"])


@pytest.mark.parametrize("case_id", sorted(c for c in KEYS if KEYS[c]["reference_amounts"]))
def test_reference_amounts_for_uncertain_elapsed_basis(case_id):
    key = KEYS[case_id]
    out = evaluate_hagwon_refund(facts_for(case_id), SETTINGS)
    if key["stage1_decision"] == "HOLD":
        refs = {k: str(v) for k, v in out.reference_amounts.items()}
        assert set(refs) == set(key["reference_amounts"])
        assert all(_same_amount(Decimal(refs[k]), key["reference_amounts"][k]) for k in refs)
    else:  # 두 기준이 같은 구간이면 확정하되 기준 병기
        assert out.decision == "COMPLETE" and any("같은 금액" in n for n in out.result.notes)


@pytest.mark.parametrize("case_id", sorted(c for c in KEYS if KEYS[c]["resume_resolution"]))
def test_resume_after_supplement_completes_with_key_amount(case_id):
    key = KEYS[case_id]
    out = evaluate_hagwon_refund(facts_for(case_id, resumed=True), SETTINGS)
    assert out.decision == key["final_decision"] == "COMPLETE", out
    assert _same_amount(out.result.amount_exact, key["final_amount_exact"])


def test_no_amount_is_ever_confirmed_outside_the_complete_decision():
    for case_id in KEYS:
        out = evaluate_hagwon_refund(facts_for(case_id), SETTINGS)
        if out.decision != "COMPLETE":
            assert out.result is None or out.result.amount_exact is None


def test_requested_on_start_day_without_elapsed_hours_is_held_not_guessed():
    facts = facts_for("A01").model_copy(update={"termination_requested_at": None})
    started_day = facts_for("A01").course_start
    from datetime import datetime
    facts = facts.model_copy(update={"termination_requested_at": datetime.combine(started_day, datetime.min.time()),
                                     "elapsed_hours_attendance": None, "total_lesson_hours": None})
    out = evaluate_hagwon_refund(facts, SETTINGS)
    assert out.decision == "HOLD"


def test_elapsed_hours_over_total_is_held_with_readable_message():
    facts = facts_for("B02").model_copy(update={"elapsed_hours_attendance": Decimal(99)})
    out = evaluate_hagwon_refund(facts, SETTINGS)
    assert out.decision == "HOLD" and out.hold_reasons == ["INCONSISTENT_INPUT"]
    assert "ValidationError" not in " ".join(out.messages)


def test_declared_one_month_but_long_contract_is_held():
    facts = facts_for("B02").model_copy(update={"course_end": facts_for("B02").course_start.replace(year=2027)})
    out = evaluate_hagwon_refund(facts, SETTINGS)
    assert out.decision == "HOLD" and "PERIOD_LENGTH_CONFLICT" in out.hold_reasons


def test_results_carry_expert_review_disclaimer():
    out = evaluate_hagwon_refund(facts_for("B02"), SETTINGS)
    assert any("법률 전문가 검토를 거치지 않았" in n for n in out.result.notes)
