from base64 import b64decode
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from refundkeeper.api.main import create_app
from refundkeeper.assistant.supervisor import WORKERS
from refundkeeper.config import Settings
from refundkeeper.extract.ollama import OllamaUnavailable, OllamaVlm
from refundkeeper.extract.vlm import RawExtraction, RawItem


@pytest.fixture
def demo_client(tmp_path):
    from demo.synth_evidence import FontNotFound, find_font

    try:
        find_font()
    except FontNotFound as exc:
        pytest.skip(str(exc))
    with TestClient(create_app(tmp_path, Settings(database_url=f"sqlite:///{tmp_path.as_posix()}/app.db"))) as client:
        yield client


def approve(client, path, state):
    payload = {"action": "approve_masking", "fingerprints": {
        doc["doc_id"]: doc["fingerprint"] for doc in state["masking"]}}
    response = client.post(path, json=payload)
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("scenario,status", [("vendor", "hypothesis"), ("vendor_explicit", "confirmed")])
def test_demo_recalculates_and_keeps_drafts(demo_client, scenario, status):
    root = f"/demo/cases/{scenario}"
    state = demo_client.post(root).json()
    path = f"{root}/{state['case_id']}"
    assert state["masking"] and state["masking"][0]["pages"][0]["image_base64"]
    blocked = demo_client.post(f"{path}/follow-up", json={"question": "결제 증빙은 어디에 있어?"}).json()
    assert not blocked["answers"] and "마스킹" in blocked["message"]
    assert demo_client.post(path, json={"action": "approve_masking"}).status_code == 409
    review = approve(demo_client, path, state)
    assert review["snapshot"] is None and review["issues"][0]["field"] == "paid_amount"
    hold = demo_client.post(path, json={"action": "hold"}).json()["snapshot"]
    assert hold["version"] == 1 and hold["result"]["amount_exact"] is None
    request_draft = next(draft for draft in hold["drafts"] if draft["kind"] == "seller_request")
    assert "승인·취소 내역을 보내 주시기 바랍니다." in request_draft["body"]
    receipt = demo_client.post(path, json={"action": "add_receipt"}).json()
    assert [d["doc_id"] for d in receipt["masking"]] == ["receipt"]
    final = approve(demo_client, path, receipt)
    snapshot = final["snapshot"]
    assert snapshot["draft_review"]["findings"] == []
    seller = snapshot["seller_formula"]
    assert final["versions"] == [1, 2] and snapshot["result"]["amount_rounded"] == "146667"
    assert snapshot["seller_gap"] == "24667"
    assert seller["status"] == status and seller["amount"] == "122000" and seller["reproduced"]
    if status == "hypothesis":
        assert seller["candidates"][0]["inputs"]["이용료 기준액"] == "360000"
    assert demo_client.get(f"{path}/versions/1").json() == hold
    answer = demo_client.post(f"{path}/follow-up", json={
        "question": "결제 증빙 위치와 정상가 공제 내역 그리고 1372 상담 요약도 보여줘"}).json()
    assert answer["version"] == 2 and [part["worker"] for part in answer["answers"]] == ["evidence", "vendor", "drafts"]
    assert answer["answers"][0]["evidence"][0]["doc_id"] == "receipt"
    assert [draft["kind"] for draft in answer["answers"][2]["drafts"]] == ["consult_1372"]
    older = demo_client.post(f"{path}/follow-up", json={"question": "결제 증빙은?", "version": 1}).json()
    assert older["answers"][0]["status"] == "needs_confirmation" and older["version"] == 1
    rule = demo_client.post(f"{path}/follow-up", json={"question": "보증금도 이용료에 포함되나요?"}).json()
    assert rule["answers"][0]["sources"][0]["section"] == "비고 2 이용료"
    assert "보증금" in rule["answers"][0]["sources"][0]["excerpt"]
    assert demo_client.get(path).json()["snapshot"] == snapshot
    for draft in snapshot["drafts"]:
        assert draft["case_version"] == 2 and draft["ai_disclosure"] and "146,667원" in draft["body"]
        assert all(phrase not in draft["body"] for phrase in (
            "승소", "위법", "무효", "소송 대리", "변호사 대체", "2025누6423", "대신 제출"))


def test_contract_reference_has_separate_result(demo_client):
    root = "/demo/cases/contract"
    state = demo_client.post(root).json()
    snapshot = approve(demo_client, f"{root}/{state['case_id']}", state)["snapshot"]
    assert snapshot["contract_reference"]["amount_exact"] == "150000"
    assert snapshot["result"]["amount_exact"] is None
    assert snapshot["case"]["contract_refund_text"]["evidence"][0]["page"] == 2


def test_followup_keeps_other_answers_when_worker_fails(demo_client, monkeypatch, caplog):
    root = "/demo/cases/pt"
    state = demo_client.post(root).json()
    path = f"{root}/{state['case_id']}"
    snapshot = approve(demo_client, path, state)["snapshot"]
    endpoint = f"{path}/follow-up"

    def fail(*_args):
        raise RuntimeError("private worker error detail")

    question = {"question": "결제 증빙과 사업자 공제 내역을 알려줘", "version": snapshot["version"]}
    with monkeypatch.context() as patch:
        patch.setitem(WORKERS, "vendor", fail)
        response = demo_client.post(endpoint, json=question)
        assert response.status_code == 200
        result = response.json()
        assert result["version"] == snapshot["version"]
        assert result["failed_workers"] == ["vendor"]
        assert [part["worker"] for part in result["answers"]] == ["evidence"]
        assert result["answers"][0]["evidence"][0]["doc_id"] == "receipt"
        assert "private worker error detail" not in response.text + caplog.text
        only_failed = demo_client.post(endpoint, json={"question": "사업자 공제 내역"})
        assert only_failed.status_code == 200
        assert only_failed.json()["failed_workers"] == ["vendor"]
        assert not only_failed.json()["answers"] and not only_failed.json()["message"]

    recovered = demo_client.post(endpoint, json=question).json()
    assert not recovered["failed_workers"]
    assert [part["worker"] for part in recovered["answers"]] == ["evidence", "vendor"]


def test_draft_gate_withholds_unsafe_drafts_but_keeps_verified_result(demo_client, monkeypatch):
    from refundkeeper.graph import nodes

    render = nodes.make_drafts

    def unsafe(*args, **kwargs):
        first, second = render(*args, **kwargs)
        changed = first.body.replace("195,000원", "196,000원").replace("해지 요청 일시 2026", "해지 요청 일시 2025")
        return [first.model_copy(update={"body": changed + "\nTODO: 승소를 보장합니다."}), second]

    monkeypatch.setattr(nodes, "make_drafts", unsafe)
    root = "/demo/cases/pt"
    state = demo_client.post(root).json()
    path = f"{root}/{state['case_id']}"
    snapshot = approve(demo_client, path, state)["snapshot"]
    assert snapshot["result"]["amount_rounded"] == "195000"
    assert snapshot["drafts"] == []
    assert {finding["code"] for finding in snapshot["draft_review"]["findings"]} == {
        "AMOUNT_MISMATCH", "DATE_MISMATCH", "PLACEHOLDER", "UNSUPPORTED_LANGUAGE",
    }
    answer = demo_client.post(f"{path}/follow-up", json={"question": "1372 상담 요약"}).json()["answers"][0]
    assert answer["status"] == "needs_confirmation" and not answer["drafts"]


def _pt_items():
    from demo.synth_evidence import doc_lines, truth_for

    name = "set6_pt_sessions"
    truth = truth_for(name, dict.fromkeys(doc_lines(name), []))
    return [RawItem(field=field, **values) for field, values in truth["fields"].items()]


def test_cli_extraction_accepts_only_approved_source_documents(demo_client):
    root = "/demo/cases/pt"
    state = demo_client.post(root, json={"mode": "cli", "cli": "claude"}).json()
    path = f"{root}/{state['case_id']}"
    assert state["extraction"]["cli"] == "claude" and state["masking"] and not state["cli_docs"]
    assert demo_client.post(path, json={"action": "import_cli", "cli_output": '{"items":[]}'}).status_code == 409
    approved = approve(demo_client, path, state)
    assert approved["cli_docs"] and not approved["masking"]
    fingerprints = {doc["doc_id"]: doc["fingerprint"] for doc in approved["cli_docs"]}
    assert demo_client.post(path, json={"action": "import_cli", "fingerprints": fingerprints,
                                        "cli_output": "{}"}).status_code == 422
    items = _pt_items() + [
        RawItem(field="paid_amount", value="400000", doc_id="contract", page=1, quote="400,000원"),
        RawItem(field="termination_proof", value="홍가상", doc_id="notice", page=1, quote="홍가상"),
    ]
    response = demo_client.post(path, json={"action": "import_cli", "fingerprints": fingerprints,
                                             "cli_output": RawExtraction(items=items).model_dump_json()})
    assert response.status_code == 200
    snapshot = response.json()["snapshot"]
    assert snapshot["result"]["amount_rounded"] == "195000"
    assert snapshot["case"]["paid_amount"]["evidence"][0]["doc_id"] == "receipt"
    assert snapshot["case"]["termination_proof"]["value"] == "문자메시지 전송"
    assert demo_client.get(path).json()["extraction"]["mode"] == "cli"


@pytest.mark.parametrize("primary,secondary,disagree", [("codex", "claude", False), ("claude", "codex", True)])
def test_dual_cli_keeps_agent_assignments_and_checks_both_results(demo_client, primary, secondary, disagree):
    root = "/demo/cases/pt"
    options = {"mode": "cli", "cli": primary, "cli_model": "primary-model",
               "review_cli": secondary, "review_cli_model": "review-model"}
    assert demo_client.post(root, json={**options, "review_cli": primary}).status_code == 422
    state = demo_client.post(root, json=options).json()
    path = f"{root}/{state['case_id']}"
    assert not state["cli_docs"]
    approved = approve(demo_client, path, state)
    fingerprints = {doc["doc_id"]: doc["fingerprint"] for doc in approved["cli_docs"]}
    items = _pt_items()
    used_sessions = next(item for item in items if item.field == "used_sessions")
    paid = next(item for item in items if item.field == "paid_amount")
    body = {"action": "import_cli", "fingerprints": fingerprints, "cli_output": RawExtraction(
        items=[item for item in items if item.field != "paid_amount"]).model_dump_json()}
    assert demo_client.post(path, json=body).status_code == 422
    assert demo_client.post(path, json={**body, "cli_review_output": "{}"}).status_code == 422
    review_items = [paid, used_sessions.model_copy(update={"confidence": .8})]
    if disagree:
        # 검토자가 계약서 2쪽 'PT 수업은 1회 50분이다'의 1회를 총 횟수로 잘못 읽은 현실적 불일치(같은 문서에서 다른 값이 검증됨)
        review_items.append(RawItem(field="contract_sessions", value="1", doc_id="contract", page=2, quote="1회"))
    body["cli_review_output"] = RawExtraction(items=review_items).model_dump_json()
    assert demo_client.post(path, json={**body, "fingerprints": {}}).status_code == 409
    completed = demo_client.post(path, json=body)
    assert completed.status_code == 200
    current = demo_client.get(path).json()
    assert all(current["extraction"][key] == value for key, value in options.items())
    assert "primary-model" in current["agent_engines"]["증빙 추출 에이전트"]
    assert "review-model" in current["agent_engines"]["증빙 교차 검토 에이전트"]
    assert "코드로 적용 판정과 계산" in current["agent_engines"]["법령 검색·환급 계산 도구"]
    if disagree:
        assert current["snapshot"] is None
        issue = next(issue for issue in current["issues"] if issue["kind"] == "choose_period_type")
        assert "총 이용횟수(계약서)의 값이 충돌" in issue["message"]
        held = demo_client.post(path, json={"action": "hold"}).json()["snapshot"]
        assert held["case"]["contract_sessions"]["status"] == "conflict"
        assert held["result"]["amount_exact"] is None
    else:
        assert current["snapshot"]["result"]["amount_rounded"] == "195000"
        assert len(current["snapshot"]["case"]["used_sessions"]["evidence"]) == 1
        assert current["snapshot"]["case"]["paid_amount"]["evidence"][0]["doc_id"] == "receipt"


@pytest.mark.parametrize("role,source", [("primary", "Codex CLI"), ("review", "Claude Code")])
def test_dual_cli_fallback_requires_explicit_choice_and_records_documents(demo_client, role, source):
    root = "/demo/cases/pt"
    options = {"mode": "cli", "cli": "codex", "review_cli": "claude"}
    state = demo_client.post(root, json=options).json()
    path = f"{root}/{state['case_id']}"
    outputs = {"cli_output": "invalid JSON", "cli_review_output": "invalid JSON"}
    assert demo_client.post(path, json={"action": "import_cli", "cli_fallback": role, **outputs}).status_code == 409
    approved = approve(demo_client, path, state)
    fingerprints = {doc["doc_id"]: doc["fingerprint"] for doc in approved["cli_docs"]}
    body = {"action": "import_cli", "fingerprints": fingerprints}
    assert demo_client.post(path, json={**body, **outputs, "cli_fallback": role}).status_code == 422
    outputs["cli_output" if role == "primary" else "cli_review_output"] = RawExtraction(items=_pt_items()).model_dump_json()
    assert demo_client.post(path, json={**body, **outputs}).status_code == 422
    assert not demo_client.get(path).json()["cli_fallbacks"]
    result = demo_client.post(path, json={**body, **outputs, "cli_fallback": role})
    assert result.status_code == 200
    snapshot = result.json()["snapshot"]
    assert snapshot["result"]["amount_rounded"] == "195000"
    assert set(snapshot["cli_fallbacks"]) == set(fingerprints)
    assert all(label.startswith(source) for label in snapshot["cli_fallbacks"].values())
    assert demo_client.get(f"{path}/versions/1").json()["cli_fallbacks"] == snapshot["cli_fallbacks"]


def test_ollama_retries_after_approval_without_silent_demo_fallback(demo_client, monkeypatch):
    root = "/demo/cases/pt"
    calls = []
    items = _pt_items()

    def read_page(self, *, doc_id, kind, page, image, ocr):
        calls.append((self.name, doc_id, page))
        assert "masked" in image.parts and "홍가상" not in ocr
        if len(calls) == 1:
            raise OllamaUnavailable("로컬 모델을 확인하세요.")
        return RawExtraction(items=[x for x in items if (x.doc_id, x.page) == (doc_id, page)])

    monkeypatch.setattr(OllamaVlm, "read_page", read_page)
    state = demo_client.post(root, json={"mode": "ollama", "model": "gemma4:e4b"}).json()
    assert calls == []
    path = f"{root}/{state['case_id']}"
    failed = approve(demo_client, path, state)
    assert failed["extraction_error"] and failed["snapshot"] is None and len(calls) == 1
    result = demo_client.post(path, json={"action": "retry_extraction"}).json()
    assert result["snapshot"]["result"]["amount_rounded"] == "195000"
    assert {model for model, _, _ in calls} == {"gemma4:e4b"}


@pytest.mark.parametrize("recovered", [True, False])
def test_ollama_reextracts_only_target_then_verifies(demo_client, monkeypatch, recovered):
    initial_pages, region_requests = [], []
    items = _pt_items()

    def read_page(self, *, doc_id, kind, page, image, ocr):
        initial_pages.append((doc_id, page))
        return RawExtraction(items=[i for i in items if (i.doc_id, i.page) == (doc_id, page)
                                    and i.field != "paid_amount"])

    def read_region(self, *, doc_id, kind, page, image, bbox, ocr, field):
        region_requests.append((field, doc_id, page, bbox))
        assert field == "paid_amount" and "결제금액" in ocr and "카드번호" not in ocr
        assert "masked" in image.parts and bbox[3] - bbox[1] < 100
        amount = next(i for i in items if i.field == "paid_amount")
        amount = amount if recovered else amount.model_copy(update={"value": "400000"})
        # 잘라낸 영역에서 다른 필드를 덧붙여도 이전 필드를 변경하지 않는다.
        unwanted = amount.model_copy(update={"field": "list_price"})
        return RawExtraction(items=[amount, unwanted])

    monkeypatch.setattr(OllamaVlm, "read_page", read_page)
    monkeypatch.setattr(OllamaVlm, "read_region", read_region)
    root = "/demo/cases/pt"
    initial = demo_client.post(root, json={"mode": "ollama"}).json()
    path = f"{root}/{initial['case_id']}"
    assert not initial_pages and not region_requests
    result = approve(demo_client, path, initial)
    assert len(initial_pages) == len(set(initial_pages))
    assert len(region_requests) == 1 and region_requests[0][:3] == ("paid_amount", "receipt", 1)
    if recovered:
        snapshot = result["snapshot"]
        assert snapshot["result"]["amount_rounded"] == "195000"
        assert snapshot["case"]["list_price"]["value"] == "400000"
        assert snapshot["case"]["paid_amount"]["evidence"][0]["doc_id"] == "receipt"
        trail = snapshot["extraction_handoffs"]
    else:
        assert result["snapshot"] is None
        assert any(issue["field"] == "paid_amount" for issue in result["issues"])
        trail = result["extraction_handoffs"]
        held = demo_client.post(path, json={"action": "hold"}).json()["snapshot"]
        assert held["result"]["amount_rounded"] is None and held["extraction_handoffs"] == trail
        assert len(region_requests) == 1
    assert [event["status"] for event in trail] == [
        "requested", "candidate", "verified" if recovered else "needs_confirmation",
    ]
    assert [(event["sender"], event["receiver"]) for event in trail] == [
        ("verification", "extraction"), ("extraction", "verification"), ("verification", "supervisor"),
    ]


def test_fastapi_serves_default_html_and_assets():
    client = TestClient(create_app())
    page = client.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert page.text == client.get("/preview/").text
    assert client.get("/app.js").status_code == 200
    assert client.get("/style.css").status_code == 200
    assert client.get("/health").json() == {"status": "ok"}


def test_cli_bundle_uses_only_current_approved_documents(demo_client):
    state = demo_client.post("/demo/cases/pt", json={"mode": "cli", "review_cli": "claude"}).json()
    path = f"/demo/cases/pt/{state['case_id']}"
    assert demo_client.get(f"{path}/cli-bundle").status_code == 409
    approved = approve(demo_client, path, state)
    download = demo_client.get(f"{path}/cli-bundle")
    assert download.status_code == 200 and download.headers["content-type"] == "application/zip"
    with ZipFile(BytesIO(download.content)) as archive:
        expected = {f"{doc['doc_id']}_p{page['page']}.png": page["image_base64"]
                    for doc in approved["cli_docs"] for page in doc["pages"]}
        assert set(archive.namelist()) == set(expected) | {"extraction-request.txt", "review-request.txt"}
        assert all(archive.read(name) == b64decode(encoded) for name, encoded in expected.items())
        for role in ("extraction", "review"):
            prompt = archive.read(f"{role}-request.txt").decode("utf-8")
            assert all(name in prompt for name in expected)
    demo_client.post(path, json={"action": "hold"}).raise_for_status()
    assert demo_client.get(f"{path}/cli-bundle").status_code == 409


def test_user_can_answer_period_type_when_the_contract_total_is_unusable(demo_client):
    """총 이용횟수가 충돌해 기간 유형을 알 수 없을 때, 사용자가 계약서를 보고 알려 주면 보류가 풀리고 결과는 가정 입력으로 표시된다."""
    root = "/demo/cases/pt"
    options = {"mode": "cli", "cli": "claude", "cli_model": "primary-model",
               "review_cli": "codex", "review_cli_model": "review-model"}
    state = demo_client.post(root, json=options).json()
    path = f"{root}/{state['case_id']}"
    approved = approve(demo_client, path, state)
    fingerprints = {doc["doc_id"]: doc["fingerprint"] for doc in approved["cli_docs"]}
    items = _pt_items()
    used_sessions = next(item for item in items if item.field == "used_sessions")
    paid = next(item for item in items if item.field == "paid_amount")
    conflicting = RawItem(field="contract_sessions", value="1", doc_id="contract", page=2, quote="1회")
    body = {"action": "import_cli", "fingerprints": fingerprints,
            "cli_output": RawExtraction(items=[item for item in items if item.field != "paid_amount"] + [paid]).model_dump_json(),
            "cli_review_output": RawExtraction(items=[paid, used_sessions.model_copy(update={"confidence": .8}),
                                                      conflicting]).model_dump_json()}
    assert demo_client.post(path, json=body).status_code == 200
    assert any(i["kind"] == "choose_period_type" for i in demo_client.get(path).json()["issues"])

    answer = {"action": "answer_field"}
    assert demo_client.post(path, json={**answer, "contract_days": 30, "contract_sessions": 20}).status_code == 422   # 둘 다는 거부
    assert demo_client.post(path, json={**answer, "contract_sessions": 0}).status_code == 422                          # 범위 밖
    assert demo_client.post(path, json={**answer, "contract_days": 100000}).status_code == 422
    response = demo_client.post(path, json={**answer, "contract_sessions": 20})
    assert response.status_code == 200
    snapshot = response.json()["snapshot"]
    assert snapshot["case"]["contract_sessions"]["status"] == "user_stated"      # 증빙이 아니라 사용자 진술
    assert not any(i["kind"] == "choose_period_type" for i in demo_client.get(path).json()["issues"])
    assert snapshot["result"]["kind"] == "assumption_based"                     # 공식 값이 아니라 가정 입력 기반으로 표시
    assert snapshot["result"]["amount_rounded"] == "195000"
    # 이미 풀린 뒤에는 같은 질문에 다시 답할 수 없다
    assert demo_client.post(path, json={**answer, "contract_sessions": 20}).status_code == 409


@pytest.fixture
def start_issue():
    from refundkeeper.graph.state import Issue

    return Issue(field="contract_start", kind="choose_start_date", message="이용 시작일을 선택하세요.",
                 candidates=[{"value": "2026-01-03"}, {"value": "2026-01-05"}])


@pytest.mark.parametrize("representation", ["dict", "object", "absent"])
def test_open_issue_candidate_values(start_issue, representation):
    from refundkeeper.api.demo import open_issue_candidate_values
    from refundkeeper.graph.runner import RunOutcome

    if representation == "dict":
        out = RunOutcome("interrupted", {"issues": [start_issue.model_dump()]}, {})
    else:
        out = RunOutcome("completed", None, {"issues": [start_issue] if representation == "object" else []})
    values = open_issue_candidate_values(out, "contract_start", "choose_start_date")
    assert values == (set() if representation == "absent" else {"2026-01-03", "2026-01-05"})
    assert not open_issue_candidate_values(out, "contract_end", "choose_start_date")
    assert not open_issue_candidate_values(out, "contract_start", "missing")


@pytest.mark.parametrize("question_open,answer,status", [
    (True, "2026-01-04", 422), (False, "2026-01-03", 409),
])
def test_answer_field_rejects_invalid_start_date(demo_client, monkeypatch, start_issue, question_open, answer, status):
    from refundkeeper.graph.runner import RunOutcome

    state = demo_client.post("/demo/cases/vendor").json()
    path = f"/demo/cases/vendor/{state['case_id']}"
    if question_open:
        out = RunOutcome("interrupted", {"kind": "evidence_issue", "issues": [start_issue.model_dump()]}, {})
        monkeypatch.setattr(demo_client.app.state.demo, "current", lambda runner, thread: out)
    response = demo_client.post(path, json={"action": "answer_field", "contract_start": answer})
    assert response.status_code == status
