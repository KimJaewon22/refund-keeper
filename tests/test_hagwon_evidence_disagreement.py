"""증빙끼리 값이 다를 때(복수 증빙 충돌)와 사용자 진술의 관계. 특정 사건·필드에 한정하지 않는 일반 규칙. 모델 호출 없음.

검증 대상 동작: 증빙 누락과 증빙 충돌은 다른 상태이고, 사용자 진술은 증빙 후보 중 하나와 같을 때만 그 후보를 고르는 것으로 기록된다.
어느 후보와도 다른 진술은 충돌을 해소하지 못하고, 해소 전에는 금액·사업자 요청문을 만들지 않는다.
"""
import pytest

from refundkeeper.config import Settings
from refundkeeper.extract.vlm import RawItem
from refundkeeper.hagwon.service import analyze_hagwon_case

from tests.test_hagwon_pipeline import PLANS, pages_of
from tests.test_hagwon_service import raw_for

ON = Settings(_env_file=None, hagwon_enabled=True)

# 필드 → (두 번째 문서에 넣을 줄 형식, 후보 A, 후보 B, 원 문서의 값)
SECOND = {
    "elapsed_lesson_hours": ("출석 교습시간 합계 : {v}", "6시간", "9시간", "출석부"),
    "paid_amount": ("실결제액 : {v}", "372,000원", "300,000원", "영수증"),
    "total_lesson_hours": ("총 교습시간 : {v}", "20시간", "30시간", "계약서"),
    "course_start": ("교습 시작일 : {v}", "2026-01-18", "2026-01-25", "계약서"),
}


def build(field):
    """B02(완결 가상 사건)에 같은 종류의 두 번째 문서를 더해 해당 필드의 값이 서로 다르게 읽히게 한다."""
    kinds, items, pages = raw_for("B02")
    line, first, second, _ = SECOND[field]
    kind = {"paid_amount": "receipt", "total_lesson_hours": "contract", "course_start": "contract"}.get(field, "other")   # 필드를 읽는 문서 종류
    docs = [{"doc_id": "extra-doc", "kind": kind, "pages": [["보조 문서", line.format(v=second)]]}]
    items = [i for i in items if i.field != field]
    original = {"elapsed_lesson_hours": ("hv1-B02-attendance", first), "paid_amount": ("hv1-B02-receipt", first),
                "total_lesson_hours": ("hv1-B02-enrollment", first), "course_start": ("hv1-B02-enrollment", first)}[field]
    items.append(RawItem(field=field, value=original[1], doc_id=original[0], page=1, quote=original[1]))
    items.append(RawItem(field=field, value=second, doc_id="extra-doc", page=1, quote=second))
    kinds = {**kinds, "extra-doc": kind}
    return kinds, items, pages + pages_of(docs)


def run(field, stated=None):
    kinds, items, pages = build(field)
    values = {field: stated} if stated is not None else None
    return analyze_hagwon_case(ON, PLANS["B02"]["initial_facts"], kinds, items, pages, user_values=values)


@pytest.mark.parametrize("field", list(SECOND))
def test_disagreeing_evidence_holds_without_statement(field):
    report = run(field)
    assert report.decision == "HOLD" and report.result is None and report.draft is None
    assert field in report.conflicts


@pytest.mark.parametrize("field", ["elapsed_lesson_hours", "paid_amount", "total_lesson_hours"])
def test_statement_matching_neither_candidate_does_not_resolve(field):
    nonsense = {"elapsed_lesson_hours": "12", "paid_amount": "100000", "total_lesson_hours": "50"}[field]
    report = run(field, nonsense)
    assert report.decision == "HOLD" and report.result is None and report.draft is None   # 금액·요청문 보류
    assert report.hold_reasons == ["EVIDENCE_DISAGREEMENT"]
    item = next(d for d in report.evidence_disagreements if d["field"] == field)
    assert len(item["candidates"]) == 2 and all(c["source"] for c in item["candidates"])   # 모든 후보와 출처 보존
    assert item["user_value"] == nonsense
    assert "쓰지 않았어요" in report.questions[0]["question"]
    assert field not in report.user_stated


@pytest.mark.parametrize("field,stated", [("elapsed_lesson_hours", "6"), ("elapsed_lesson_hours", "9시간"), ("paid_amount", "300000"),
                                          ("total_lesson_hours", "30")])
def test_statement_matching_a_candidate_picks_it_and_records_the_choice(field, stated):
    report = run(field, stated)
    assert report.decision == "COMPLETE" and report.draft
    assert report.evidence_disagreements == []
    assert any("선택했습니다" in line and "선택하지 않은 값" in line for line in report.reconcile_log)   # 선택과 버린 값 모두 기록
    source = next(r["source"] for r in report.sources if r["label"] == {"elapsed_lesson_hours": "이미 수강한 교습시간", "paid_amount": "납부한 교습비",
                                                                         "total_lesson_hours": "총 교습시간"}[field])
    assert "증빙끼리 값이 달라" in source and "쪽" in source


def test_reviewer_scenario_totals():
    """납부 372,000원 · 총 20시간, 출석부 6시간/9시간. 진술: 없음 → 보류, 6 → 248,000원, 9 → 186,000원, 12 → 보류."""
    assert run("elapsed_lesson_hours").decision == "HOLD"
    assert run("elapsed_lesson_hours", "6").result.amount_rounded == 248000
    assert run("elapsed_lesson_hours", "9").result.amount_rounded == 186000
    twelve = run("elapsed_lesson_hours", "12")
    assert twelve.decision == "HOLD" and twelve.result is None and twelve.draft is None


def test_missing_and_disagreeing_are_different_states():
    kinds, items, pages = raw_for("B02")
    items = [i for i in items if i.field != "elapsed_lesson_hours"]               # 누락
    missing = analyze_hagwon_case(ON, PLANS["B02"]["initial_facts"], kinds, items, pages, user_values={"elapsed_lesson_hours": "12"})
    assert missing.decision == "COMPLETE" and "elapsed_lesson_hours" in missing.user_stated   # 누락은 진술로 보완 가능(출처 표시)
    conflict = run("elapsed_lesson_hours", "12")
    assert conflict.decision == "HOLD"                                              # 충돌은 진술로 덮어쓸 수 없다
