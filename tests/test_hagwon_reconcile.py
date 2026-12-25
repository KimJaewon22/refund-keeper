"""사용자 진술이 검증된 증빙을 말없이 덮어쓰지 못하게 하는 규칙(특정 사건에 한정하지 않는 일반 규칙).

모델 호출 없음. 가상 사건은 화면과 같은 API 경로로 돌린다.
"""
import re

import pytest
from fastapi.testclient import TestClient

from refundkeeper.api.main import create_app
from refundkeeper.config import Settings
from refundkeeper.hagwon.reconcile import CHOICE_EVIDENCE, CHOICE_USER, make_resolution, normalize, reconcile

INTERNAL_NAME = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")   # elapsed_lesson_hours 같은 내부 필드명


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, hagwon_enabled=True, database_url=f"sqlite:///{tmp_path.as_posix()}/app.db")
    with TestClient(create_app(tmp_path, settings)) as c:
        yield c


def start(client, key):
    response = client.post("/api/hagwon/cases/demo", json={"scenario": key})
    if response.status_code == 409 and "폰트" in response.text:
        pytest.skip("한글 폰트 없음")
    assert response.status_code == 200, response.text
    return response.json()


def approve(client, case):
    prints = {d["doc_id"]: d["fingerprint"] for d in case["masking"]}
    return client.post(f"/api/hagwon/cases/{case['case_id']}/approve", json={"fingerprints": prints, "mode": "demo"})


def answer(client, case_id, **body):
    return client.post(f"/api/hagwon/cases/{case_id}/answer", json=body)


def complete_case(client):
    return approve(client, start(client, "complete")).json()


# ---------------------------------------------------------------- 단위: 정규화·병합
@pytest.mark.parametrize("field,a,b", [
    ("elapsed_lesson_hours", "6시간", "6"), ("elapsed_lesson_hours", "6.0시간", "6 시간"),
    ("paid_amount", "372,000원", "372000"), ("total_lesson_hours", "20시간", "20"),
    ("course_start", "2026-01-18", "2026.01.18"),
])
def test_same_meaning_values_are_equal_after_normalization(field, a, b):
    assert normalize(field, a) == normalize(field, b) is not None
    merged = reconcile({field: a}, {field: b})
    assert merged.conflicts == [] and merged.user_stated == []   # 같은 값이면 사용자 진술로 취급하지 않는다


@pytest.mark.parametrize("field,evidence,stated", [
    ("elapsed_lesson_hours", "6시간", "9"), ("paid_amount", "372,000원", "300000"),
    ("total_lesson_hours", "20시간", "30"), ("course_start", "2026-01-18", "2026-01-25"),
])
def test_different_values_are_conflicts_for_every_field(field, evidence, stated):
    merged = reconcile({field: evidence}, {field: stated})
    assert [c.field for c in merged.conflicts] == [field]
    assert merged.doc[field] == evidence                   # 해소 전에는 증빙 값을 덮어쓰지 않는다


def test_user_value_fills_only_missing_evidence():
    merged = reconcile({}, {"elapsed_lesson_hours": "6"})
    assert merged.conflicts == [] and merged.user_stated == ["elapsed_lesson_hours"] and merged.doc["elapsed_lesson_hours"] == "6"


def test_resolution_is_invalidated_when_evidence_changes():
    pick = make_resolution("elapsed_lesson_hours", CHOICE_USER, "6시간", "9")
    assert reconcile({"elapsed_lesson_hours": "6시간"}, {"elapsed_lesson_hours": "9"}, {"elapsed_lesson_hours": pick}).conflicts == []
    again = reconcile({"elapsed_lesson_hours": "7시간"}, {"elapsed_lesson_hours": "9"}, {"elapsed_lesson_hours": pick})
    assert [c.field for c in again.conflicts] == ["elapsed_lesson_hours"]   # 증빙이 바뀌었으니 다시 묻는다


# ---------------------------------------------------------------- 웹/API 경로
@pytest.mark.parametrize("hours", ["9", "12"])
def test_conflicting_statement_holds_the_amount_and_asks(client, hours):
    case = complete_case(client)
    assert case["report"]["amount"] == "248000"
    held = answer(client, case["case_id"], values={"elapsed_lesson_hours": hours}).json()["report"]
    assert held["decision"] == "HOLD" and held["amount"] is None and held["draft"] is None
    assert [c["field"] for c in held["value_conflicts"]] == ["elapsed_lesson_hours"]
    question = held["questions"][0]
    assert question["field"] == "resolve:elapsed_lesson_hours" and set(question["choices"]) == {CHOICE_EVIDENCE, CHOICE_USER}
    assert "6시간" in question["question"] and f"{hours}시간" in question["question"]
    assert held["comparison"] is None


def test_same_value_statement_does_not_change_the_result(client):
    case = complete_case(client)
    report = answer(client, case["case_id"], values={"elapsed_lesson_hours": "6"}).json()["report"]
    assert report["decision"] == "COMPLETE" and report["amount"] == "248000" and report["user_stated"] == []


def test_resolution_choosing_evidence_keeps_the_verified_amount_and_records_it(client):
    case = complete_case(client)
    answer(client, case["case_id"], values={"elapsed_lesson_hours": "9"})
    done = answer(client, case["case_id"], values={}, resolutions={"resolve:elapsed_lesson_hours": CHOICE_EVIDENCE}).json()
    assert done["report"]["decision"] == "COMPLETE" and done["report"]["amount"] == "248000" and done["report"]["user_stated"] == []
    assert any("증빙 값을 선택" in note for note in done["report"]["reconcile_log"])
    assert "충돌 해소" in done["versions"][-1]["trigger"] and "6시간" in done["versions"][-1]["trigger"]


def test_resolution_choosing_the_statement_is_marked_user_stated_everywhere(client):
    case = complete_case(client)
    answer(client, case["case_id"], values={"elapsed_lesson_hours": "9"})
    done = answer(client, case["case_id"], values={}, resolutions={"elapsed_lesson_hours": CHOICE_USER}).json()["report"]
    assert done["decision"] == "COMPLETE" and done["amount"] == "186000"
    assert done["user_stated"] == ["elapsed_lesson_hours"]
    assert any(row["label"] == "이미 수강한 교습시간" and "직접 선택" in row["source"] for row in done["sources"])
    assert "이미 수강한 교습시간: 9시간" in done["draft"] and "직접 알려 드린 내용" in done["draft"]
    assert "증빙 6시간" in done["counseling_summary"] and "사용자 진술 9시간" in done["counseling_summary"]


def test_resolution_without_open_conflict_is_rejected(client):
    case = complete_case(client)
    response = answer(client, case["case_id"], values={}, resolutions={"elapsed_lesson_hours": CHOICE_USER})
    assert response.status_code == 409
    assert answer(client, case["case_id"], values={}, resolutions={"elapsed_lesson_hours": "아무거나"}).status_code == 422


def test_new_evidence_reverifies_an_earlier_statement(client):
    case = approve(client, start(client, "missing_attendance")).json()
    stated = answer(client, case["case_id"], values={"elapsed_lesson_hours": "9"}).json()["report"]
    assert stated["decision"] == "COMPLETE" and stated["user_stated"] == ["elapsed_lesson_hours"]   # 증빙이 없을 때는 진술이 보완한다
    added = client.post(f"/api/hagwon/cases/{case['case_id']}/evidence", json={"demo": True}).json()
    after = approve(client, added).json()["report"]
    assert after["decision"] == "HOLD" and after["amount"] is None and after["draft"] is None   # 새 증빙(6시간)과 진술(9시간)이 달라 다시 묻는다
    assert after["value_conflicts"][0]["evidence_display"] == "6시간" and after["value_conflicts"][0]["user_display"] == "9시간"


def test_stale_resolution_reopens_when_the_statement_changes(client):
    case = complete_case(client)
    answer(client, case["case_id"], values={"elapsed_lesson_hours": "9"})
    answer(client, case["case_id"], values={}, resolutions={"elapsed_lesson_hours": CHOICE_USER})
    again = answer(client, case["case_id"], values={"elapsed_lesson_hours": "10"}).json()["report"]   # 진술이 바뀌면 이전 선택은 무효
    assert again["decision"] == "HOLD" and again["value_conflicts"][0]["user_display"] == "10시간"


@pytest.mark.parametrize("key", ["complete", "missing_attendance"])
def test_user_visible_text_has_no_internal_field_names(client, key):
    case = approve(client, start(client, key)).json()
    after = answer(client, case["case_id"], values={"elapsed_lesson_hours": "9"}).json()["report"]
    texts = [after["draft"] or "", after["counseling_summary"], *after["messages"], *after["reconcile_log"]]
    for q in after["questions"]:
        texts += [q["question"], q["why"], *q.get("choice_labels", {}).values()]
    for row in after["sources"]:
        texts += [row["label"], row["value"], row["source"]]
    for text in texts:
        assert not INTERNAL_NAME.search(text), text
    resolved = answer(client, case["case_id"], values={}, resolutions={"elapsed_lesson_hours": CHOICE_USER})
    if resolved.status_code == 200:
        report = resolved.json()["report"]
        for text in [report["draft"] or "", report["counseling_summary"]]:
            assert not INTERNAL_NAME.search(text), text
