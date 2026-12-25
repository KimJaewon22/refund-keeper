"""실제 전송 없이 두 CLI의 승인, 장애 전환, 교차 검토를 검사한다."""
import pytest
from fastapi.testclient import TestClient

from refundkeeper.api.main import create_app
from refundkeeper.assistant.subscription_cli import CliFailure, SubscriptionCli
from refundkeeper.config import Settings
from tests.test_demo_api import _pt_items

CONSENT = {"x-model-consent": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, cli_enabled=True,
                        database_url=f"sqlite:///{tmp_path.as_posix()}/app.db")
    monkeypatch.setattr(SubscriptionCli, "status", lambda self, provider: "connected")
    with TestClient(create_app(tmp_path, settings), base_url="http://localhost",
                    client=("127.0.0.1", 50000)) as test:
        yield test


def test_modes(client):
    options = client.get("/demo/options").json()
    assert set(options["extraction_notices"]) == {"demo", "cli", "cli_auto"}
    assert set(options["upload_extraction_notices"]) == {"cli", "cli_auto"}
    assert set(options["cli_labels"]) == {"claude", "codex"}
    assert client.post("/demo/cases/pt", json={"mode": "local"}).status_code == 422
    assert client.post("/demo/cases/pt", json={"mode": "cli_auto"}).status_code == 409
    assert client.get("/demo/options", headers={"origin": "https://example.org"}).status_code == 403


@pytest.mark.parametrize("connected,fail,expected", [
    ({"claude"}, set(), ["claude"]),
    ({"codex"}, set(), ["codex"]),
    ({"claude", "codex"}, set(), ["claude", "codex"]),
    ({"claude", "codex"}, {"claude"}, ["claude", "codex"]),
    ({"claude", "codex"}, {"claude", "codex"}, ["claude", "codex"]),
])
def test_approved_extract(client, monkeypatch, connected, fail, expected):
    calls = []
    def call(self, route, prompt, *, images=()):
        calls.append(route.provider)
        assert images and all(name.endswith(".png") and data for name, data in images)
        if route.provider in fail:
            raise CliFailure("timeout")
        return {"items": [item.model_dump(mode="json") for item in _pt_items()]}

    monkeypatch.setattr(SubscriptionCli, "call", call)
    monkeypatch.setattr(SubscriptionCli, "status",
                        lambda self, p: "connected" if p in connected else "missing")
    root = "/demo/cases/pt"
    state = client.post(root, json={"mode": "cli_auto"}, headers=CONSENT).json()
    path = f"{root}/{state['case_id']}"
    body = {"action": "approve_masking",
            "fingerprints": {d["doc_id"]: d["fingerprint"] for d in state["masking"]}}
    assert client.post(path, json=body).status_code == 409
    assert not calls
    response = client.post(path, json=body, headers=CONSENT)
    assert response.status_code == 200
    data = response.json()
    assert calls == expected
    if fail == connected:
        assert data["snapshot"] is None and data["extraction_error"]
    else:
        assert data["snapshot"]["result"]["amount_rounded"] == "195000"
        assert data["extraction"]["cli"] == ("codex" if "claude" not in connected - fail else "claude")
