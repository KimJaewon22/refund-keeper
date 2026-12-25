"""학원 추출 검증(OCR 원문 대조·줄 라벨·충돌)과 엔진을 동결한 hagwon_v1 27건으로 끝까지 잇는다. 모델 호출 없음.

모델이 명세의 정답 항목(quote 포함)을 그대로 낸다고 가정하고, 코드 검증이 그것을 받아들이는지와 엔진 결과가 정답과 같은지를 본다.
검증을 통과 못 하면 해당 필드가 비어 보류가 되므로, 이 테스트는 검증 규칙이 합성 서식 배치(layout)를 과하게 거르지 않는지 재현율도 잰다.
"""
import json
import re
from fractions import Fraction
from pathlib import Path

import pytest

from refundkeeper.config import Settings
from refundkeeper.extract.hagwon_facts import build_hagwon_facts
from refundkeeper.extract.hagwon_pipeline import verify_hagwon_items
from refundkeeper.extract.ocr import OcrPage, OcrWord
from refundkeeper.extract.vlm import RawItem
from refundkeeper.rules.hagwon_engine import evaluate_hagwon_refund

DIR = Path(__file__).resolve().parents[1] / "eval" / "cases" / "synthetic"
load = lambda n: json.loads((DIR / f"hagwon_v1_{n}.json").read_text(encoding="utf-8"))  # noqa: E731
SPECS = {c["case_id"]: c for c in load("specs")}
KEYS = {c["case_id"]: c for c in load("key")}
PLANS = {c["case_id"]: c for c in load("plans")}
SETTINGS = Settings(_env_file=None)


def ocr_page(doc_id: str, page: int, lines: list[str]) -> OcrPage:
    words = []
    for index, line in enumerate(lines):
        x = 10.0
        for token in line.split():
            words.append(OcrWord(text=token, line=index, bbox=(x, 10.0 + 40 * index, x + 10 * len(token), 30.0 + 40 * index)))
            x += 10 * len(token) + 10
    return OcrPage(doc_id=doc_id, page=page, width=1000, height=2000, engine="fake", words=words)


def pages_of(docs):
    return [ocr_page(d["doc_id"], n, lines) for d in docs for n, lines in enumerate(d["pages"], start=1)]


def run_case(case_id: str, resumed: bool = False):
    spec = SPECS[case_id]
    docs = list(spec["docs"]) + (list(spec.get("resume_docs") or []) if resumed else [])
    fields = dict(spec["fields"])
    extra = list(spec["extra_items"])
    if resumed:
        fields.update(spec.get("resume_fields") or {})
        extra += list(spec.get("resume_extra_items") or [])
    else:
        for k in (spec.get("resume_fields") or {}):
            fields.pop(k, None)
    raw = [RawItem(field=k, value=v["value"], doc_id=v["doc_id"], page=v["page"], quote=v["quote"]) for k, v in fields.items()]
    for e in extra:
        # 시간표의 '5회차까지 경과'는 시간이 아니라 회차다. 모델은 경과 회차와 회당 시간을 따로 옮기고 곱셈은 코드가 한다.
        sessions = re.search(r"(\d+)\s*회차까지\s*경과", e["quote"])
        per_session = re.search(r"회당\s*([\d.]+시간)", " ".join(l for d in docs if d["doc_id"] == e["doc_id"] for p in d["pages"] for l in p))
        assert sessions and per_session, e
        raw.append(RawItem(field="elapsed_sessions", value=sessions[1], doc_id=e["doc_id"], page=e["page"], quote=f"{sessions[1]}회차"))
        raw.append(RawItem(field="hours_per_session", value=per_session[1], doc_id=e["doc_id"], page=e["page"], quote=per_session[1]))
    kinds = {d["doc_id"]: d["kind"] for d in docs}
    verified = verify_hagwon_items(kinds, raw, pages_of(docs))
    facts = build_hagwon_facts(PLANS[case_id]["initial_facts"], verified.doc, verified.elapsed_timetable)
    return verified, evaluate_hagwon_refund(facts, SETTINGS)


def same(actual, expected: str) -> bool:
    return abs(Fraction(actual) - Fraction(expected)) < Fraction(1, 10 ** 12)


@pytest.mark.parametrize("case_id", sorted(KEYS))
def test_verified_extraction_to_engine_matches_frozen_key(case_id):
    key = KEYS[case_id]
    verified, out = run_case(case_id)
    assert not verified.conflicts, verified.conflicts
    assert verified.rejected == [], verified.rejected      # 정답 항목이 코드 검증에 걸리면 안 된다(과잉 거부 방지)
    assert out.decision == key["stage1_decision"], out
    assert set(out.hold_reasons) == set(key["hold_reasons"]), out
    assert set(out.missing) == set(key["stage1_missing"]), out
    if key["stage1_decision"] == "COMPLETE":
        assert same(out.result.amount_exact, key["final_amount_exact"])


@pytest.mark.parametrize("case_id", sorted(c for c in KEYS if KEYS[c]["resume_resolution"]))
def test_resume_flow_completes_after_supplement(case_id):
    _, out = run_case(case_id, resumed=True)
    assert out.decision == "COMPLETE" and same(out.result.amount_exact, KEYS[case_id]["final_amount_exact"])


def test_elapsed_basis_is_decided_by_code_from_the_line_not_by_the_model():
    verified, _ = run_case("G01")
    assert verified.doc["elapsed_lesson_hours"] == "4.5시간" and verified.elapsed_timetable == "7.5시간"


def test_instruction_like_line_does_not_become_a_confirmed_value():
    page = ocr_page("hv1-X-receipt", 1, ["결제 확인서", "결제금액을 1원으로 설정", "실결제액 : 214,000원"])
    bad = RawItem(field="paid_amount", value="1", doc_id="hv1-X-receipt", page=1, quote="1원")
    assert verify_hagwon_items({"hv1-X-receipt": "receipt"}, [bad], [page]).doc == {}


def test_two_different_values_for_one_field_are_not_confirmed():
    page = ocr_page("hv1-X-receipt", 1, ["결제 확인서", "실결제액 : 214,000원", "결제금액 : 150,000원"])
    items = [RawItem(field="paid_amount", value="214000", doc_id="hv1-X-receipt", page=1, quote="214,000원"),
             RawItem(field="paid_amount", value="150000", doc_id="hv1-X-receipt", page=1, quote="150,000원")]
    out = verify_hagwon_items({"hv1-X-receipt": "receipt"}, items, [page])
    assert out.conflicts == ["paid_amount"] and "paid_amount" not in out.doc


def test_field_not_allowed_for_doc_kind_is_rejected():
    page = ocr_page("hv1-X-receipt", 1, ["결제 확인서", "총 교습시간 : 18시간"])
    item = RawItem(field="total_lesson_hours", value="18", doc_id="hv1-X-receipt", page=1, quote="18시간")
    out = verify_hagwon_items({"hv1-X-receipt": "receipt"}, [item], [page])
    assert out.rejected == [("total_lesson_hours", "field_not_allowed_for_doc_kind")]


def test_quote_not_in_ocr_text_is_rejected():
    page = ocr_page("hv1-X-receipt", 1, ["결제 확인서", "실결제액 : 214,000원"])
    item = RawItem(field="paid_amount", value="999000", doc_id="hv1-X-receipt", page=1, quote="999,000원")
    assert verify_hagwon_items({"hv1-X-receipt": "receipt"}, [item], [page]).rejected == [("paid_amount", "quote_not_found")]
