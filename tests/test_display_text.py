"""헬스장·PT·학원의 API 응답과 초안에 사용자에게 보이면 안 되는 표기가 없는지 확인한다.

내부 계산값(amount_exact 등 데이터 필드)은 Decimal 그대로라 대상이 아니다. 한글이 들어간 문자열, 곧 화면에 문장으로
보이는 값과 산식 입력값 표를 검사한다.
"""
import re

import pytest
from fastapi.testclient import TestClient

from refundkeeper.api.main import create_app
from refundkeeper.config import Settings
from refundkeeper.money import josa, won

# 화면에 문장으로 나오지 않는 내부 기록과 원본 데이터
SKIP_KEYS = {"events", "verification", "image_base64", "fingerprint", "fingerprints", "quote", "text", "excerpt",
             "source_url", "article_url"}
FORBIDDEN = {
    "소수점 금액": re.compile(r"\d\.\d+\s*원|\d+\.\d{3,}"),
    "쉼표 없는 금액": re.compile(r"(?<![\d,])\d{4,}\s*원"),
    "TODO": re.compile(r"TODO"),
    "내부 이름": re.compile(r"(?<![A-Za-z_])[a-z]+_[a-z_]+(?![A-Za-z_])"),
    "괄호 조사": re.compile(r"을\(를\)|이\(가\)|은\(는\)|와\(과\)|\(으\)로"),
    "이전 고지": re.compile(r"AI 보조"),
}


def texts(node, path=""):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in SKIP_KEYS:
                continue
            if key == "inputs" and isinstance(value, dict):   # 산식 입력값 표: 값이 숫자만이어도 화면에 나온다
                for name, item in value.items():
                    yield f"{path}.inputs.{name}", f"{name} {item}"
                continue
            yield from texts(value, f"{path}.{key}")
    elif isinstance(node, list):
        for item in node:
            yield from texts(item, path)
    elif isinstance(node, str) and re.search("[가-힣]", node):
        yield path, node


def problems(payload) -> list[str]:
    found = []
    for path, value in texts(payload):
        for name, pattern in FORBIDDEN.items():
            if name == "쉼표 없는 금액" and ".seller_formula.candidates.inputs" in path:
                continue   # 사업자 산식 후보의 입력값은 숫자 문자열이며 화면과 답변에서 원 표기를 붙인다
            match = pattern.search(value)
            if match:
                found.append(f"{name} @ {path}: {value[max(0, match.start() - 40):match.end() + 20]!r}")
    return found


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, hagwon_enabled=True, cli_enabled=False,
                        database_url=f"sqlite:///{tmp_path.as_posix()}/app.db")
    with TestClient(create_app(tmp_path, settings)) as c:
        yield c


QUESTIONS = ["결제 증빙 위치와 정상가 공제 내역 그리고 1372 상담 요약도 보여줘", "환급액 얼마예요?",
             "보증금도 이용료에 포함되나요?", "판매자 요청문 초안 보여줘"]


@pytest.mark.parametrize("scenario", ["vendor", "vendor_explicit", "contract", "pt"])
def test_gym_and_pt_responses_have_no_developer_text(client, scenario):
    root = f"/demo/cases/{scenario}"
    started = client.post(root)
    if started.status_code == 409 and "폰트" in started.text:
        pytest.skip("한글 폰트 없음")
    state = started.json()
    path = f"{root}/{state['case_id']}"
    seen = [state]

    def approve(current):
        response = client.post(path, json={"action": "approve_masking", "fingerprints": {
            d["doc_id"]: d["fingerprint"] for d in current["masking"]}})
        assert response.status_code == 200, response.text
        seen.append(response.json())
        return response.json()

    current = approve(state)
    if scenario.startswith("vendor"):
        seen.append(client.post(path, json={"action": "hold"}).json())
        added = client.post(path, json={"action": "add_receipt"}).json()
        seen.append(added)
        current = approve(added)
    assert current["snapshot"] is not None
    for question in QUESTIONS:
        response = client.post(f"{path}/follow-up", json={"question": question})
        assert response.status_code == 200
        seen.append(response.json())
    assert problems(seen) == []


@pytest.mark.parametrize("scenario", ["complete", "missing_attendance"])
def test_academy_responses_have_no_developer_text(client, scenario):
    started = client.post("/api/hagwon/cases/demo", json={"scenario": scenario})
    if started.status_code == 409 and "폰트" in started.text:
        pytest.skip("한글 폰트 없음")
    case = started.json()
    approved = client.post(f"/api/hagwon/cases/{case['case_id']}/approve", json={
        "fingerprints": {d["doc_id"]: d["fingerprint"] for d in case["masking"]}, "mode": "demo"}).json()
    assert approved["report"] is not None
    assert problems([case, approved]) == []


def test_won_and_josa():
    assert won("146666.6666666666666666666666667", "ROUND_HALF_UP") == "146,667원"
    assert won("30000.0", "ROUND_HALF_UP") == "30,000원"
    assert josa("결제액", "을", "를") == "결제액을"
    assert josa("이용 횟수", "이", "가") == "이용 횟수가"
    assert josa("248,000원", "은", "는") == "248,000원은"
