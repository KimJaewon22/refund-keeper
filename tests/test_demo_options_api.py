"""데모 API: 상담 안내·내용증명 선택(set_options). 한글 폰트가 없으면 건너뛴다(demo_client 픽스처)."""
from test_demo_api import approve, demo_client  # noqa: F401  (픽스처 재사용)


def finished_vendor_case(client):
    root = "/demo/cases/vendor"
    state = client.post(root).json()
    path = f"{root}/{state['case_id']}"
    approve(client, path, state)
    client.post(path, json={"action": "hold"})
    receipt = client.post(path, json={"action": "add_receipt"}).json()
    final = approve(client, path, receipt)
    assert final["snapshot"]["draft_review"]["findings"] == []
    return path, final


def kinds(case):
    return [d["kind"] for d in case["snapshot"]["drafts"]]


def test_set_options_adds_documents_only_when_chosen_and_keeps_versions(demo_client):  # noqa: F811
    path, final = finished_vendor_case(demo_client)
    assert kinds(final) == ["seller_request", "consult_1372"] and final["versions"] == [1, 2]

    guided = demo_client.post(path, json={"action": "set_options", "consultation_guided": True}).json()
    assert kinds(guided) == ["seller_request", "consult_1372", "kca_relief_prep"] and guided["versions"] == [1, 2, 3]
    assert guided["snapshot"]["user_facts"]["consultation_guided"] is True
    assert guided["snapshot"]["draft_review"]["findings"] == []

    both = demo_client.post(path, json={"action": "set_options", "want_certified_mail": True}).json()
    assert "certified_mail" in kinds(both) and "kca_relief_prep" in kinds(both)          # 이전 선택이 유지된다

    off = demo_client.post(path, json={"action": "set_options", "consultation_guided": False,
                                       "want_certified_mail": False}).json()
    assert kinds(off) == ["seller_request", "consult_1372"]                              # 안내를 받지 않았다면 만들지 않는다
    assert [d["kind"] for d in demo_client.get(f"{path}/versions/3").json()["drafts"]] == [
        "seller_request", "consult_1372", "kca_relief_prep"]                              # 이전 버전은 그대로 열린다


def test_set_options_is_rejected_when_empty_or_not_applicable(demo_client):  # noqa: F811
    path, _ = finished_vendor_case(demo_client)
    assert demo_client.post(path, json={"action": "set_options"}).status_code == 422
    root = "/demo/cases/vendor"
    pending = demo_client.post(root).json()                                              # 마스킹 확인 대기 중
    assert demo_client.post(f"{root}/{pending['case_id']}",
                            json={"action": "set_options", "consultation_guided": True}).status_code == 409
