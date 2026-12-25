"""AI 사용 고지 문구. 화면에 표시하는 문구가 실제 구현과 어긋나지 않도록 한 곳에 모은다.

각 문장은 현재 코드의 동작을 그대로 서술한다(과장 금지). 동작이 바뀌면 이 문구와 테스트를 함께 고친다.
- 환급액·일수·기한: Decimal 계산 코드(rules/). AI는 계산하지 않는다.
- 증빙 추출: 선택한 방식(가상 대역 / 로컬 Ollama / 구독 CLI)에 따라 다르다.
- 후속 질문: 설정한 구독 CLI는 질문 단서로 담당과 답변 구성을 고른다(assistant/supervisor.py).
- 초안: 검증된 사건 값으로 채운 템플릿(drafts/render.py). 문장 생성에 생성형 AI를 쓰지 않는다.
"""
AI_NOTICE = ("AI 사용 고지 · 이 도구는 AI를 일부 단계에서만 사용합니다. 환급액·일수·기한은 AI가 아니라 코드가 계산하고, "
             "법적 결론이나 승소 가능성은 제공하지 않습니다. 문서는 사용자가 직접 발송합니다.")

EXTRACTION_NOTICES = {
    "demo": "현재 증빙 추출은 '가상 대역'입니다. AI가 읽는 것이 아니라 준비된 결과를 재생하므로 추출 성능을 보여주지 않습니다.",
    "ollama": "증빙 추출에 이 PC의 로컬 Ollama 비전 모델({model})을 사용합니다. 마스킹을 승인한 자료만 읽고 외부로 보내지 않습니다.",
    "cli": "증빙 추출에 구독 CLI(Codex·Claude)의 클라우드 모델을 사용합니다. 마스킹을 승인한 자료만 내려받아 사용자가 직접 전달합니다.",
    "cli_auto": "마스킹 승인 후 이 PC의 구독 CLI가 마스킹된 가상 문서 사본을 클라우드 모델로 읽습니다.",
}

# 사용자가 직접 올린 증빙(업로드) 전용 고지. 가상 사건 고지와 문구를 분리한다: 실제 개인정보가 섞여 있을 수 있기 때문이다.
UPLOAD_EXTRACTION_NOTICES = {
    "cli_auto": ("마스킹을 승인한 증빙 이미지와 추출 텍스트가 선택한 AI 서비스(구독 CLI의 클라우드 모델)로 전송됩니다. "
                 "자동 마스킹에서 누락된 정보가 없는지 확인해 주세요. 전송을 원하지 않으면 로컬 처리 방식을 선택할 수 있습니다."),
    "ollama": "증빙 추출에 이 PC의 로컬 Ollama 비전 모델({model})을 사용합니다. 마스킹을 승인한 자료만 읽고 외부로 보내지 않습니다.",
}

FOLLOWUP_NOTICE = ("구독 CLI를 켜면 질문에서 고정된 단어 단서만 골라 담당과 답변 구성을 선택합니다. "
                   "금액·날짜·인용문은 코드가 저장된 사건과 등록 원문에서 불러옵니다. "
                   "CLI 이용이 어려우면 코드 템플릿으로 답합니다.")
CLI_NOTICE = ("이 PC에 설치된 CLI에서 본인 구독으로 로그인하세요. 연결 확인은 로그인 상태를 표시합니다. "
              "모델 확인은 가상 요청을 전송하며 구독 한도를 사용할 수 있습니다. "
              "개인 시제품의 구독 CLI 자동 호출 약관 적용은 확인이 필요합니다.")
DRAFT_NOTICE = "판매자 요청문과 1372 상담 요약은 검증된 사건 값으로 채운 템플릿 문서이며, 문장 생성에 생성형 AI를 쓰지 않습니다."


def upload_extraction_notice(mode: str, model: str = "") -> str:
    """업로드(사용자 증빙) 추출 방식별 고지. 알 수 없는 방식은 예외."""
    try:
        return UPLOAD_EXTRACTION_NOTICES[mode].format(model=model or "모델 미지정")
    except KeyError:
        raise ValueError(f"업로드에서 지원하지 않는 추출 방식: {mode!r}") from None


def extraction_notice(mode: str, model: str = "") -> str:
    """추출 방식별 고지. 알 수 없는 방식을 다른 방식으로 잘못 표시하지 않도록 예외를 낸다."""
    try:
        return EXTRACTION_NOTICES[mode].format(model=model or "모델 미지정")
    except KeyError:
        raise ValueError(f"알 수 없는 증빙 추출 방식: {mode!r}") from None
