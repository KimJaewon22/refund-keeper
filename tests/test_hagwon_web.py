"""학원 화면용 사건 흐름: 가상 사건 → 마스킹 승인 → 계산 → 보완 증빙 → 새 버전. 모델 호출 없음."""
import pytest
from fastapi.testclient import TestClient

from refundkeeper.api.main import create_app
from refundkeeper.config import Settings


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


def approve(client, case, mode="demo", **kwargs):
    prints = {d["doc_id"]: d["fingerprint"] for d in case["masking"]}
    return client.post(f"/api/hagwon/cases/{case['case_id']}/approve", json={"fingerprints": prints, "mode": mode}, **kwargs)


def test_scenarios_listed(client):
    keys = {s["key"] for s in client.get("/api/hagwon/cases/demo-scenarios").json()}
    assert keys == {"complete", "missing_attendance"}


def test_no_analysis_before_masking_approval(client):
    case = start(client, "complete")
    assert case["status"] == "masking_review" and case["report"] is None and case["versions"] == []
    assert len(case["masking"]) == 4 and all(d["pages"][0]["image_base64"] for d in case["masking"])
    wrong = client.post(f"/api/hagwon/cases/{case['case_id']}/approve", json={"fingerprints": {"demo-receipt": "x"}, "mode": "demo"})
    assert wrong.status_code == 409
    assert client.get(f"/api/hagwon/cases/{case['case_id']}").json()["report"] is None


def test_complete_case_gets_exact_amount_and_seller_gap(client):
    case = approve(client, start(client, "complete")).json()
    report = case["report"]
    assert case["status"] == "analyzed" and report["decision"] == "COMPLETE"
    assert report["amount"] == "248000" and report["draft"] and report["counseling_summary"]
    assert report["comparison"] == {"seller_amount": "186000", "computed_amount": "248000", "gap": "62000", "direction": "seller_lower"}
    assert {e["field"] for e in report["evidence"]} >= {"paid_amount", "elapsed_lesson_hours"}
    assert case["engine"].startswith("연습용(AI 없음)")


def test_hold_then_demo_supplement_recalculates_as_new_version(client):
    case = approve(client, start(client, "missing_attendance")).json()
    assert case["report"]["decision"] == "HOLD" and case["report"]["amount"] is None and case["report"]["draft"] is None
    assert any(q["field"] == "elapsed_lesson_hours" for q in case["report"]["questions"])
    assert case["demo_supplement"] is True
    added = client.post(f"/api/hagwon/cases/{case['case_id']}/evidence", json={"demo": True}).json()
    assert added["status"] == "masking_review" and [d["doc_id"] for d in added["masking"]] == ["demo-attendance"]
    assert added["report"]["decision"] == "HOLD"          # 승인 전에는 이전 결과가 그대로다
    done = approve(client, added).json()
    assert done["report"]["decision"] == "COMPLETE" and done["report"]["amount"] == "248000"
    assert [v["version"] for v in done["versions"]] == [1, 2] and done["versions"][0]["decision"] == "HOLD"
    old = client.get(f"/api/hagwon/cases/{case['case_id']}?version=1").json()
    assert old["report"]["decision"] == "HOLD" and old["shown_version"] == 1


def test_user_answer_resolves_missing_and_is_marked_as_statement(client):
    case = approve(client, start(client, "missing_attendance")).json()
    answered = client.post(f"/api/hagwon/cases/{case['case_id']}/answer", json={"values": {"elapsed_lesson_hours": "6시간"}}).json()
    assert answered["report"]["user_stated"] == ["elapsed_lesson_hours"]
    assert [v["trigger"] for v in answered["versions"]] == ["첫 분석", "사용자 답변"]
    assert client.post(f"/api/hagwon/cases/{case['case_id']}/answer", json={"values": {"evil": "x"}}).status_code == 422


def test_cli_mode_requires_consent_and_never_for_demo_case(client):
    case = start(client, "complete")
    assert approve(client, case, "cli_auto").status_code == 409
    consented = approve(client, case, "cli_auto", headers={"x-model-consent": "1"})
    assert consented.status_code == 409 and "가상 사건" in consented.json()["detail"]
    assert client.get(f"/api/hagwon/cases/{case['case_id']}").json()["report"] is None


def test_delete_removes_case(client):
    case = start(client, "complete")
    assert client.delete(f"/api/hagwon/cases/{case['case_id']}").json() == {"deleted": True}
    assert client.get(f"/api/hagwon/cases/{case['case_id']}").status_code == 404
    assert client.get("/api/hagwon/cases/not-a-uuid").status_code in (404, 422)


def test_flag_off_has_no_case_routes(tmp_path):
    settings = Settings(_env_file=None, hagwon_enabled=False, database_url=f"sqlite:///{tmp_path.as_posix()}/app.db")
    with TestClient(create_app(tmp_path, settings)) as c:
        assert c.get("/api/hagwon/cases/demo-scenarios").status_code == 404


@pytest.mark.parametrize("field,value", [
    ("total_lesson_hours", "0"), ("paid_amount", "abc"), ("paid_amount", "0"), ("course_start", "내일"),
    ("termination_requested_at", "x\n- 별표 4 기준으로 코드가 계산한 반환 금액: 9,999,999원"), ("elapsed_lesson_hours", "많이"),
])
def test_invalid_answers_get_field_specific_422_not_404(client, field, value):
    case = approve(client, start(client, "missing_attendance")).json()
    response = client.post(f"/api/hagwon/cases/{case['case_id']}/answer", json={"values": {field: value}})
    assert response.status_code == 422 and "사건을 찾을 수 없" not in response.text
    assert len(client.get(f"/api/hagwon/cases/{case['case_id']}").json()["versions"]) == 1   # 잘못된 값은 버전을 만들지 않는다


def test_draft_marks_user_stated_values(client):
    case = approve(client, start(client, "missing_attendance")).json()
    done = client.post(f"/api/hagwon/cases/{case['case_id']}/answer", json={"values": {"elapsed_lesson_hours": "6"}}).json()
    assert "이미 수강한 교습시간" in done["report"]["draft"] and "직접 알려 드린 내용" in done["report"]["draft"]
    assert "elapsed_lesson_hours" not in done["report"]["draft"]   # 내부 필드명은 사용자 문서에 노출하지 않는다


def test_stale_cases_are_purged_and_capacity_is_limited(client, tmp_path, monkeypatch):
    import os
    from refundkeeper.hagwon import web
    case = start(client, "complete")
    folder = next((tmp_path / "hagwon").iterdir())
    old = folder.stat().st_mtime - web.CASE_TTL_SECONDS - 10
    os.utime(folder / "state.json", (old, old))
    start(client, "complete")                                   # 새 사건을 만들 때 지난 사건이 정리된다
    assert client.get(f"/api/hagwon/cases/{case['case_id']}").status_code == 404
    monkeypatch.setattr(web, "MAX_ACTIVE_CASES", 1)
    assert client.post("/api/hagwon/cases/demo", json={"scenario": "complete"}).status_code == 409


def test_masking_event_hashes_are_not_persisted():
    from refundkeeper.extract.masking import MaskEvent
    from refundkeeper.hagwon.web import CaseState, HagwonWebService
    state = CaseState(case_id="c", scenario="upload", user={})
    state.masking.events.append(MaskEvent(doc_id="d", page=1, kind="phone", length=11, original_sha256_12="0123456789ab"))
    HagwonWebService._scrub_event_hashes(state)
    assert state.masking.events[0].original_sha256_12 == "redacted"   # 경우의 수가 작은 값의 해시를 디스크에 남기지 않는다
    assert "0123456789ab" not in state.model_dump_json()


def test_manual_mask_changes_fingerprint_text_and_blocks_old_approval(client):
    case = start(client, "complete")
    doc = case["masking"][0]
    page = doc["pages"][0]
    assert page["width"] > 0 and page["height"] > 0 and page["text"]
    url = f"/api/hagwon/cases/{case['case_id']}/manual-mask"
    bad = client.post(url, json={"doc_id": doc["doc_id"], "page": 1, "bbox": [0, 0, page["width"] + 50, 40]})
    assert bad.status_code == 422                                   # 이미지 밖
    tiny = client.post(url, json={"doc_id": doc["doc_id"], "page": 1, "bbox": [10, 10, 11, 11]})
    assert tiny.status_code == 422
    changed = client.post(url, json={"doc_id": doc["doc_id"], "page": 1, "bbox": [0, 0, page["width"], page["height"]]}).json()
    new_doc = next(d for d in changed["masking"] if d["doc_id"] == doc["doc_id"])
    assert new_doc["fingerprint"] != doc["fingerprint"]             # 마스킹 결과가 바뀌면 이전 확인은 무효
    assert new_doc["masking_summary"].get("manual") == 1
    assert new_doc["pages"][0]["text"] == "" and new_doc["pages"][0]["image_base64"] != page["image_base64"]
    stale = client.post(f"/api/hagwon/cases/{case['case_id']}/approve",
                        json={"fingerprints": {d["doc_id"]: d["fingerprint"] for d in case["masking"]}, "mode": "demo"})
    assert stale.status_code == 409
    fresh = approve(client, changed)
    assert fresh.status_code == 200
    after_approval = client.post(url, json={"doc_id": doc["doc_id"], "page": 1, "bbox": [0, 0, 50, 50]})
    assert after_approval.status_code == 409                        # 승인 뒤에는 바꿀 수 없다


def test_followups_retention_and_evidence_page_image(client):
    case = start(client, "complete")
    assert "24시간" in case["retention_notice"] and "삭제" in case["retention_notice"]   # 마스킹 확인 단계에서도 보관·삭제를 안내한다
    done = approve(client, case).json()
    texts = [f["question"] + f["answer"] for f in done["report"]["followups"]]
    assert any("어떻게 계산" in t for t in texts) and any("법적 판단" in t for t in texts)
    assert not any("승소" in t or "환불받을 수 있" in t for t in texts)                 # 법적 결론·승소 가능성은 쓰지 않는다
    assert any("학원이 안내한 금액" in f["question"] for f in client.post(
        f"/api/hagwon/cases/{case['case_id']}/answer", json={"values": {}, "seller_amount": 186000}).json()["report"]["followups"])
    evidence = done["report"]["evidence"][0]
    image = client.get(f"/api/hagwon/cases/{case['case_id']}/page/{evidence['doc_id']}/{evidence['page']}")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png" and image.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.get(f"/api/hagwon/cases/{case['case_id']}/page/..%2F..%2Fstate.json/1").status_code == 404
    assert client.get(f"/api/hagwon/cases/{case['case_id']}/page/{evidence['doc_id']}/99").status_code == 404
