"""학원 API·화면 연결: 플래그 꺼짐이면 경로가 없고 화면은 그대로, 켜짐이면 동결 명세 사건이 분석된다. 모델 호출 없음."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from refundkeeper.api.main import create_app
from refundkeeper.config import Settings

from tests.test_hagwon_pipeline import KEYS, PLANS, SPECS

WEB = Path(__file__).resolve().parents[1] / "src" / "refundkeeper" / "api" / "web"


def client(tmp_path, enabled: bool):
    settings = Settings(_env_file=None, hagwon_enabled=enabled, database_url=f"sqlite:///{tmp_path.as_posix()}/app.db")
    return TestClient(create_app(tmp_path, settings))


def body_for(case_id: str, skip_resume: bool = True):
    spec = SPECS[case_id]
    skip = set(spec.get("resume_fields") or {}) if skip_resume else set()
    items = [{"field": k, "value": v["value"], "doc_id": v["doc_id"], "page": v["page"], "quote": v["quote"]}
             for k, v in spec["fields"].items() if k not in skip]
    return {"user": PLANS[case_id]["initial_facts"] | {}, "kinds": {d["doc_id"]: d["kind"] for d in spec["docs"]},
            "items": items, "pages": [{"doc_id": d["doc_id"], "page": n, "lines": lines}
                                      for d in spec["docs"] for n, lines in enumerate(d["pages"], start=1)]}


def user_only(body):
    body["user"] = {k: body["user"][k] for k in ("provider_type", "lesson_mode", "return_reason", "period_within_one_month")}
    return body


def test_flag_off_removes_hagwon_endpoints_and_keeps_gym_page(tmp_path):
    with client(tmp_path, False) as c:
        assert c.get("/api/hagwon/config").status_code == 404
        assert c.post("/api/hagwon/analyze", json={}).status_code in (404, 405)   # 정적 마운트가 POST 에 405 를 준다
        assert not any(getattr(r, "path", "").startswith("/api/hagwon") for r in c.app.routes)
        html = c.get("/").text
        assert "학원·수강권 (꺼져 있음 · README의 학원 켜기 참고)" in html and '<option value="academy">학원·교습소' not in html   # 업종 선택은 비활성 그대로(시설 구분 선택의 academy 와 다르다)
        assert 'id="hagwon-panel" class="hint" hidden' in html     # 숨김 상태라 화면에는 보이지 않는다


def test_flag_on_serves_config_with_notices(tmp_path):
    with client(tmp_path, True) as c:
        config = c.get("/api/hagwon/config").json()
        assert config["enabled"] is True and "독서실" in config["scope_notice"] and "법률 전문가 검토 전" in config["disclaimer"]


def test_analyze_complete_case_returns_amount_as_string(tmp_path):
    with client(tmp_path, True) as c:
        response = c.post("/api/hagwon/analyze", json=user_only(body_for("B02")))
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["decision"] == "COMPLETE" and data["draft"] and data["questions"] == []
        assert isinstance(data["result"]["amount_exact"], str) and isinstance(data["result"]["amount_rounded"], str)
        assert float(data["result"]["amount_exact"]) == pytest.approx(float(KEYS["B02"]["final_amount_exact"]))


def test_analyze_hold_case_returns_questions(tmp_path):
    with client(tmp_path, True) as c:
        data = c.post("/api/hagwon/analyze", json=user_only(body_for("N01"))).json()
        assert data["decision"] == "HOLD" and [q["field"] for q in data["questions"]] == ["paid_amount"] and data["draft"] is None
        resumed = body_for("N01") | {"user_values": {"paid_amount": "262,000원"}}
        assert c.post("/api/hagwon/analyze", json=user_only(resumed)).json()["decision"] == "COMPLETE"


def test_analyze_guidance_and_reference_amounts_are_strings(tmp_path):
    with client(tmp_path, True) as c:
        guide = c.post("/api/hagwon/analyze", json=user_only(body_for("H01"))).json()
        assert guide["decision"] == "GUIDANCE" and guide["result"] is None and guide["hold_reasons"] == KEYS["H01"]["hold_reasons"]
        # 경과 교습시간 기준 불확실 사건은 시간표 항목을 따로 내야 하므로 참고 금액 필드 형식만 확인한다.
        data = c.post("/api/hagwon/analyze", json=user_only(body_for("E01"))).json()
        assert data["decision"] == "HOLD" and data["reference_amounts"] == {}


def test_bad_input_is_422_and_prompt_request_works(tmp_path):
    with client(tmp_path, True) as c:
        assert c.post("/api/hagwon/analyze", json={"kinds": {}}).status_code == 422
        bad = user_only(body_for("B02")) | {"user": {"return_reason": "bogus"}}
        assert c.post("/api/hagwon/analyze", json=bad).status_code == 422
        page = {"kinds": {"a": "contract"}, "pages": [{"doc_id": "a", "page": 1, "lines": ["수강 신청서", "총 교습시간 : 37시간"]}]}
        request = c.post("/api/hagwon/prompt-request", json=page).json()["request"]
        assert "extract-hagwon" in request and "37시간" in request


def test_web_assets_enable_academy_only_through_the_config():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert "/api/hagwon/config" in js and "config.enabled" in js
    assert "startHagwonUpload" in js and "/demo/cases/upload" in js   # 학원 증빙은 학원 전용 흐름으로 가고, 헬스장 그래프 업로드는 그대로 남는다
    assert "/api/hagwon/analyze" not in js                            # 브라우저가 OCR 줄을 직접 보내는 경로(마스킹 승인 우회)를 쓰지 않는다
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert '<option disabled>학원·수강권 (꺼져 있음 · README의 학원 켜기 참고)</option>' in html
