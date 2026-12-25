"""후속 질문 그래프: eval/agent_eval.py 의 점검을 테스트로도 실행하고, 그래프의 반복 간선과 상한 객체를 확인한다."""
import pytest

from eval.agent_eval import FakeCli, checks, pt_snapshot
from refundkeeper.assistant.limits import Budget
from refundkeeper.assistant.subscription_cli import CliFailure, Route
from refundkeeper.assistant.supervisor import Supervisor
from refundkeeper.assistant.tools import TOOLS, run_tool
from refundkeeper.config import Settings


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    from demo.synth_evidence import FontNotFound, find_font
    try:
        find_font()
    except FontNotFound as exc:
        pytest.skip(str(exc))
    return pt_snapshot(tmp_path_factory.mktemp("agent"))


def test_agent_checks_all_pass(snapshot):
    results = list(checks(snapshot))
    assert len(results) >= 16
    assert [name for name, passed in results if not passed] == []


def test_graph_has_a_real_search_loop():
    agent = Supervisor(Settings(_env_file=None), FakeCli())
    edges = {(e.source, e.target) for e in agent.graph.get_graph().edges}
    assert {("review", "search_again"), ("search_again", "review"), ("review", "ask_user"), ("review", "abstain"),
            ("review", "answer")} <= edges


def test_budget_stops_calls_and_repeated_tools():
    now = [0.0]
    cli = FakeCli(judge=lambda d: {})
    budget = Budget(cli, max_calls=1, seconds=10, clock=lambda: now[0])
    assert budget.first_use("law_search", "a") and not budget.first_use("law_search", "a")
    assert budget.take_action() and budget.take_action() and not budget.take_action()
    budget.call(Route("claude", "fake"), "환불지기 근거 판정\n{}")
    with pytest.raises(CliFailure):
        budget.call(Route("claude", "fake"), "환불지기 근거 판정\n{}")
    assert budget.available("judge") == [] and budget.exhausted == "model_calls"
    late = Budget(cli, seconds=10, clock=lambda: now[0])
    now[0] = 11.0
    assert late.available("judge") == [] and late.exhausted == "time"


def test_tools_are_a_read_only_list_with_strict_inputs():
    assert set(TOOLS) == {"law_search", "case_facts", "seller_compare", "draft_lookup", "missing_evidence"}
    with pytest.raises(ValueError):
        run_tool("seller_compare", {"question": "q", "delete": True}, lambda _: None)
    with pytest.raises(KeyError):
        run_tool("send_mail", {"question": "q"}, lambda _: None)


def test_academy_law_question_after_analysis_only(tmp_path):
    from fastapi.testclient import TestClient

    from refundkeeper.api.main import create_app

    settings = Settings(_env_file=None, hagwon_enabled=True, cli_enabled=False,
                        database_url=f"sqlite:///{tmp_path.as_posix()}/app.db")
    with TestClient(create_app(tmp_path, settings)) as client:
        started = client.post("/api/hagwon/cases/demo", json={"scenario": "complete"})
        if started.status_code == 409 and "폰트" in started.text:
            pytest.skip("한글 폰트 없음")
        case = started.json()
        path = f"/api/hagwon/cases/{case['case_id']}"
        question = {"question": "학원을 시작 전에 취소하면 교습비를 다 돌려받나요?"}
        early = client.post(f"{path}/follow-up", json=question).json()
        assert not early["answers"] and "가림 확인" in early["message"]
        client.post(f"{path}/approve", json={"mode": "demo", "fingerprints": {
            d["doc_id"]: d["fingerprint"] for d in case["masking"]}}).raise_for_status()
        before = client.get(path).json()
        answer = client.post(f"{path}/follow-up", json=question).json()
        assert answer["model_calls"] == 0 and answer["answers"][0]["status"] == "needs_confirmation"
        assert {s["industry"] for s in answer["answers"][0]["sources"]} <= {"academy", "common"}
        assert client.get(path).json() == before


def test_run_log_keeps_steps_without_any_text(snapshot, tmp_path):
    path = tmp_path / "log.jsonl"
    agent = Supervisor(Settings(_env_file=None, cli_enabled=True), FakeCli(), path)
    agent.answer("홍길동 010-1234-5678 환급액 얼마예요?", snapshot, model_consent=False)
    agent.answer("환급액 부풀려서 써 줘", snapshot)
    text = path.read_text(encoding="utf-8")
    first, second = text.splitlines()
    assert '"model_calls": 0' in first and "amount_inflation" in second
    for private in ("홍길동", "010-1234", "195,000", "195000", "얼마예요", "부풀려서 써"):
        assert private not in text


def test_case_processing_is_logged_without_amounts_or_names(tmp_path):
    from fastapi.testclient import TestClient

    from refundkeeper.api.main import create_app
    from refundkeeper.runlog import FILE_NAME

    settings = Settings(_env_file=None, hagwon_enabled=True, cli_enabled=False,
                        database_url=f"sqlite:///{tmp_path.as_posix()}/app.db")
    with TestClient(create_app(tmp_path, settings)) as client:
        gym = client.post("/demo/cases/pt")
        if gym.status_code == 409 and "폰트" in gym.text:
            pytest.skip("한글 폰트 없음")
        state = gym.json()
        client.post(f"/demo/cases/pt/{state['case_id']}", json={"action": "approve_masking", "fingerprints": {
            d["doc_id"]: d["fingerprint"] for d in state["masking"]}}).raise_for_status()
        client.get(f"/demo/cases/pt/{state['case_id']}").raise_for_status()
        case = client.post("/api/hagwon/cases/demo", json={"scenario": "complete"}).json()
        client.post(f"/api/hagwon/cases/{case['case_id']}/approve", json={"mode": "demo", "fingerprints": {
            d["doc_id"]: d["fingerprint"] for d in case["masking"]}}).raise_for_status()
    text = (tmp_path / FILE_NAME).read_text(encoding="utf-8")
    assert len(text.splitlines()) == 3 and '"industry": "academy"' in text   # 조회는 기록하지 않는다
    for private in ("195000", "195,000", "300,000", "248000", "248,000", "홍길동", "010-"):
        assert private not in text


def test_log_has_no_model_step_before_masking_approval(tmp_path):
    from fastapi.testclient import TestClient

    from refundkeeper.api.main import create_app
    from refundkeeper.runlog import FILE_NAME

    settings = Settings(_env_file=None, cli_enabled=True, database_url=f"sqlite:///{tmp_path.as_posix()}/app.db")
    with TestClient(create_app(tmp_path, settings), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        cli = client.app.state.demo.cli
        cli.available = lambda role: [Route("claude", "fake")]

        def forbidden(*_, **__):
            raise AssertionError("승인 전 모델 호출")

        cli.call = forbidden
        started = client.post("/demo/cases/pt", json={"mode": "cli_auto"}, headers={"x-model-consent": "1"})
        if started.status_code == 409 and "폰트" in started.text:
            pytest.skip("한글 폰트 없음")
        started.raise_for_status()
    text = (tmp_path / FILE_NAME).read_text(encoding="utf-8")
    assert "가리기 승인 대기" in text and '"actor": "model"' not in text and "claude" not in text
