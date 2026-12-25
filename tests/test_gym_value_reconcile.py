"""헬스장·요가·필라테스(공용 그래프) 사용자 값과 증빙의 관계. 학원 reconcile 과 같은 원칙을 업종 특성에 맞게 적용한다. 모델 호출 없음.

검증 동작: 사용자 값이 검증된 증빙을 말없이 덮어쓰지 않고, 같은 입력의 재분석이 같은 질문을 되풀이하지 않으며,
증빙·진술이 바뀌면 그 항목의 해소 기록만 무효가 된다.
"""
from decimal import Decimal
from pathlib import Path

from refundkeeper.extract.pipeline import VerifiedDocument, VerifiedItem, build_verified_case, DocInput
from refundkeeper.schemas.field import Evidence, FieldStatus

DOCS = [DocInput(doc_id="r1", kind="receipt", pages=[Path("x.png")]), DocInput(doc_id="r2", kind="receipt", pages=[Path("x.png")])]


def item(doc, amount):
    return VerifiedItem(field="paid_amount", value=Decimal(amount), evidence=Evidence(doc_id=doc, page=1, quote=f"{int(amount):,}원"))


def build(evidence, stated=None, resolutions=None, explicit=None):
    checked = [VerifiedDocument(items=[item(d, a)]) for d, a in evidence]
    report = {}
    case, rejected = build_verified_case("c", DOCS, checked, {"paid_amount": stated} if stated else None, resolutions, report, explicit)
    return case, rejected, report


def test_reviewer_four_cases():
    case, _, _ = build([("r1", "300000")])
    assert case.paid_amount.status is FieldStatus.CONFIRMED and len(case.paid_amount.evidence) == 1

    case, rejected, report = build([("r1", "300000")], "400000")             # 증빙 + 다른 진술: 덮어쓰지 않는다
    assert case.paid_amount.status is FieldStatus.CONFLICT and case.paid_amount.value is None and len(case.paid_amount.evidence) == 1
    assert report["conflicts"] == [{"field": "paid_amount", "evidence": ["300000"], "user": "400000"}]
    assert ("paid_amount", "user_value_conflicts_evidence") in rejected

    case, _, _ = build([("r1", "300000"), ("r2", "350000")])
    assert case.paid_amount.status is FieldStatus.CONFLICT and len(case.paid_amount.evidence) == 2

    case, _, report = build([("r1", "300000"), ("r2", "350000")], "400000")   # 어느 후보도 아닌 진술: 해소 안 됨, 후보·근거 보존
    assert case.paid_amount.status is FieldStatus.CONFLICT and case.paid_amount.value is None and len(case.paid_amount.evidence) == 2
    assert report["conflicts"][0]["evidence"] == ["300000", "350000"]


def test_same_value_keeps_evidence_and_candidate_pick_keeps_only_that_evidence():
    case, _, report = build([("r1", "300000")], "300,000")
    assert report == {} and case.paid_amount.value == Decimal("300000")                # 같은 값: 충돌 없음, 증빙 근거는 그대로 남는다
    assert [e.doc_id for e in case.paid_amount.evidence] == ["r1"]
    case, _, report = build([("r1", "300000"), ("r2", "350000")], "350000")
    f = case.paid_amount
    assert f.status is FieldStatus.USER_STATED and [e.doc_id for e in f.evidence] == ["r2"]   # 고른 후보의 근거만 남음(진술 표시 유지)
    assert report["log"][0]["discarded"] == ["300000"]


def test_missing_evidence_is_filled_by_statement_and_marked():
    case, _, _ = build([], "400000")
    assert case.paid_amount.status is FieldStatus.USER_STATED and not case.paid_amount.evidence


def test_resolution_is_reused_and_invalidated_only_when_inputs_change():
    record = {"choice": "user", "evidence": ["300000"], "user": "400000"}
    case, _, report = build([("r1", "300000")], "400000", {"paid_amount": record})
    assert case.paid_amount.status is FieldStatus.USER_STATED and case.paid_amount.value == Decimal("400000")
    assert report["resolutions"] == {"paid_amount": record} and "conflicts" not in report         # 같은 입력 재분석: 기록 재사용, 질문 없음
    again, _, report2 = build([("r1", "300000")], "400000", {"paid_amount": record})
    assert again.paid_amount == case.paid_amount and report2 == report
    case, _, report = build([("r1", "310000")], "400000", {"paid_amount": record})                  # 증빙이 바뀜: 무효
    assert case.paid_amount.status is FieldStatus.CONFLICT and "resolutions" not in report
    case, _, report = build([("r1", "300000")], "410000", {"paid_amount": record})                  # 진술이 바뀜: 무효
    assert case.paid_amount.status is FieldStatus.CONFLICT and "resolutions" not in report
    chosen = {"choice": "evidence", "evidence": ["300000"], "user": "400000"}
    case, _, _ = build([("r1", "300000")], "400000", {"paid_amount": chosen})
    assert case.paid_amount.status is FieldStatus.CONFIRMED and case.paid_amount.value == Decimal("300000")   # 증빙을 고른 기록


def test_explicit_input_differing_from_evidence_keeps_evidence_and_records_both_values():
    case, rejected, report = build([("r1", "300000")], "400000", explicit={"paid_amount"})
    f = case.paid_amount
    assert f.status is FieldStatus.USER_STATED and f.value == Decimal("400000") and not f.evidence
    record = report["resolutions"]["paid_amount"]
    assert {k: record[k] for k in ("choice", "evidence", "user")} == {"choice": "user", "evidence": ["300000"], "user": "400000"} and "conflicts" not in report
    assert [s["doc_id"] for s in record["sources"]] == ["r1"]          # 증빙의 위치는 기록에 남는다
    again, _, report2 = build([("r1", "300000")], "400000", report["resolutions"], explicit={"paid_amount"})
    assert again.paid_amount == f and report2["resolutions"] == report["resolutions"]            # 재분석: 같은 결과
    stale, _, report3 = build([("r1", "310000")], "400000", report["resolutions"], explicit={"paid_amount"})
    assert stale.paid_amount.status is FieldStatus.CONFLICT and "resolutions" not in report3     # 증빙이 바뀌면 다시 묻는다
    assert report3["conflicts"][0]["evidence"] == ["310000"]


def test_explicit_input_differing_from_two_evidence_values_keeps_all_candidates():
    case, _, report = build([("r1", "300000"), ("r2", "350000")], "400000", explicit={"paid_amount"})
    f = case.paid_amount
    assert f.status is FieldStatus.USER_STATED and not f.evidence
    assert report["resolutions"]["paid_amount"]["evidence"] == ["300000", "350000"]
    assert sorted(s["doc_id"] for s in report["resolutions"]["paid_amount"]["sources"]) == ["r1", "r2"]


# ------------------------------------------------------------------ 실제 그래프 노드: 직접 입력은 일회성(무효화된 진술이 되살아나지 않는다)
def _node_state(amount):
    from refundkeeper.extract.vlm import RawItem
    from tests.helpers import make_page
    doc = DocInput(doc_id="r1", kind="receipt", pages=[Path("x.png")])
    return {"case_id": "c", "docs": [doc], "raw_items": [RawItem(field="paid_amount", value=amount, doc_id="r1", page=1, quote=f"{int(amount):,}원")],
            "raw_pages": [make_page([f"결제금액 {int(amount):,}원"], "r1", 1)]}


def _verify(state):
    from types import SimpleNamespace
    from refundkeeper.graph.nodes import make_verify_quotes
    out = make_verify_quotes(SimpleNamespace(keep_raw_ocr=True, ocr=None))(state)
    return {**state, **{k: v for k, v in out.items() if k in ("value_resolutions", "explicit_fields", "case")}}


def test_graph_explicit_input_is_one_shot_and_invalidated_statement_is_not_reapplied():
    state = {**_node_state("300000"), "user_values": {"paid_amount": "400000"}, "value_resolutions": {}, "explicit_fields": ["paid_amount"]}
    state = _verify(state)
    assert state["case"].paid_amount.status is FieldStatus.USER_STATED and state["case"].paid_amount.value == Decimal("400000")
    assert state["explicit_fields"] == [] and "paid_amount" in state["value_resolutions"]       # 소비됨, 해소 기록만 남는다
    for _ in range(5):                                                                            # 같은 입력 5회 재분석: 같은 결과
        again = _verify(state)
        assert again["case"].paid_amount == state["case"].paid_amount and again["value_resolutions"] == state["value_resolutions"]
    changed = {**state, **{k: _node_state("310000")[k] for k in ("raw_items", "raw_pages")}}      # 증빙이 바뀜(영수증 추가 경로가 아닌 재추출)
    stale = _verify(changed)
    assert stale["case"].paid_amount.status is FieldStatus.CONFLICT and stale["value_resolutions"] == {}
    for _ in range(5):                                                                            # 사용자가 다시 고르기 전에는 몇 번을 재분석해도 되살아나지 않는다
        stale = _verify(stale)
        assert stale["case"].paid_amount.status is FieldStatus.CONFLICT and stale["value_resolutions"] == {}
    stale["explicit_fields"] = ["paid_amount"]                                                    # 사용자가 다시 확인(직접 입력)하면 그때 반영
    renewed = _verify(stale)
    assert renewed["case"].paid_amount.status is FieldStatus.USER_STATED and renewed["case"].paid_amount.value == Decimal("400000")
