"""붙여넣은 채팅에서 후보 추출: 마스킹 → 추출(모델 또는 규칙 하한선) → 인용문 검증.

- 외부(모델)로 나가는 텍스트는 항상 마스킹된 텍스트다. 마스킹 모듈(extract/masking)은 수정하지 않고 호출만 한다.
- 모델 호출은 주입 가능한 함수 ModelFn(prompt)->dict 로 받는다(구독 CLI 방식: subscription_model_fn). 테스트는 가짜 함수만 쓴다.
- 모델 실패·형식 오류는 규칙 하한선(rules_fallback)으로 되돌리고 notes 에 남긴다. 모델은 금액·날짜·법적 결론을 만들지 못한다
  (스키마에 필드가 없고 extra 필드는 거부).
- 규칙 하한선은 측정용 바닥선이다. eval/chat_intent_baseline.py 로 정확도를 잰다. 평가셋에 맞춰 키워드를 고치지 않는다.
"""
import re
from collections.abc import Callable

from pydantic import ValidationError

from refundkeeper.chat.schema import CandidateKind, ChatCandidate, ChatExtraction, DeductionType, Strength
from refundkeeper.chat.verify import verify_candidates
from refundkeeper.extract.masking import MaskingReport, mask_page
from refundkeeper.extract.ocr import OcrPage, OcrWord

ModelFn = Callable[[str], dict]

MEMBER_SPEAKERS = ("회원", "고객", "나", "저")
_SPEAKER = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?([가-힣A-Za-z]{1,10})\s*[:：]\s*(.*)$")
_TIMESTAMP = re.compile(r"^\s*\[?(\d{4}[-./]\d{1,2}[-./]\d{1,2}\.?\s*(?:오전|오후)?\s*\d{1,2}:\d{2})\]?")

_CANCEL = re.compile(r"해지|해쥐|해제|회원권\s*(?:끊|종료|취소)|이용권\s*(?:끊|종료|취소)|끝내\s*(?:주|달)"
                     r"|그만\s*(?:다닐게|둘게|할게|다닙니다)|남은\s*(?:기간|이용권)")
_HEDGE = re.compile(r"할까|할지|려나|싶|모르|생각|고민|하면|지도|해볼까|아직|나을")
_INQUIRY = re.compile(r"\?|문의|궁금|하려면|되나요|돼요|가능|어떻게")
_REFUND = re.compile(r"환불|환급|돌려")
_OFFER = re.compile(r"해\s*드[리릴]|드릴게|가능합니다|진행해")
_REFUSAL = re.compile(r"안\s*[돼됩]|불가|어렵|거절|못\s*해")
_DEDUCTIONS = [(DeductionType.PENALTY, re.compile(r"위약금")),
               (DeductionType.CARD_FEE, re.compile(r"카드\s*수수료|결제\s*수수료")),
               (DeductionType.GIFT, re.compile(r"사은품|증정"))]


def mask_text(text: str) -> tuple[str, dict[str, int]]:
    """붙여넣은 텍스트를 줄·단어로 나눠 기존 마스킹 모듈에 넘기고, 마스킹된 텍스트와 종류별 건수를 돌려준다."""
    # 줄 맨 앞의 타임스탬프는 개인정보가 아니다. 그런데 기존 마스커의 계좌번호 패턴이 2026-11-20 같은 날짜를 계좌로 오인해
    # 가리므로, 마스킹 동안만 자리표시자로 바꿨다가 되돌린다(마스커는 수정하지 않는다). 줄 중간의 날짜는 보호하지 않는다.
    protected: dict[str, str] = {}

    def _protect(line: str) -> str:
        if (m := _TIMESTAMP.match(line)):
            key = f"⟦TS{len(protected)}⟧"
            protected[key] = m.group(1)
            return line[:m.start(1)] + key + line[m.end(1):]
        return line

    lines = [_protect(line) for line in text.splitlines()]
    words = [OcrWord(text=tok, line=li, bbox=(10.0 + 10 * k, 10.0 + 30.0 * li, 20.0 + 10 * k, 30.0 + 30.0 * li))
             for li, line in enumerate(lines) for k, tok in enumerate(line.split())]
    page = OcrPage(doc_id="chat", page=1, width=1000, height=max(1000, 40 * len(lines)), engine="paste", words=words)
    report = MaskingReport()
    masked, _ = mask_page(page, report)
    out = masked.layout()[0]
    for key, original in protected.items():
        out = out.replace(key, original)
    return out, report.summary()


def _lines(masked_text: str):
    for line in masked_text.splitlines():
        m = _SPEAKER.match(line)
        speaker, body = (m.group(1), m.group(2).strip()) if m else (None, line.strip())
        if body:
            yield line, speaker, body


def rule_candidates(masked_text: str) -> list[ChatCandidate]:
    """키워드 하한선. 화자 표기가 없으면 모든 줄을 회원 발화로 본다."""
    out: list[ChatCandidate] = []
    labeled = any(s for _, s, _ in _lines(masked_text))
    for line, speaker, body in _lines(masked_text):
        member = speaker in MEMBER_SPEAKERS or not labeled
        seller = speaker is not None and speaker not in MEMBER_SPEAKERS
        if member and _CANCEL.search(body):
            hedged, inquiry = bool(_HEDGE.search(body)), bool(_INQUIRY.search(body))
            if not (inquiry and not hedged):          # 절차 문의·질문은 해지 의사로 보지 않는다
                strength = Strength.AMBIGUOUS if hedged or inquiry else Strength.CLEAR
                out.append(ChatCandidate(kind=CandidateKind.CANCEL_INTENT, quote=body, strength=strength))
                if (t := _TIMESTAMP.match(line)):
                    out.append(ChatCandidate(kind=CandidateKind.CANCEL_REQUEST_TIME, quote=t.group(1)))
        if seller and _REFUND.search(body):
            if _REFUSAL.search(body):
                out.append(ChatCandidate(kind=CandidateKind.SELLER_REFUSAL, quote=body))
            elif _OFFER.search(body):
                out.append(ChatCandidate(kind=CandidateKind.SELLER_OFFER, quote=body))
        for kind, pat in _DEDUCTIONS:
            if pat.search(body):
                out.append(ChatCandidate(kind=CandidateKind.DEDUCTION_MENTION, quote=body, deduction=kind))
    return out


INSTRUCTIONS = (
    "아래는 개인정보가 가려진 채팅입니다. 후보만 JSON 객체 {\"candidates\":[...]} 로 반환하세요. 각 후보는 "
    "kind(cancel_intent|cancel_request_time|seller_offer|seller_refusal|deduction_mention), quote(원문에서 그대로 복사한 문장), "
    "cancel_intent 이면 strength(clear|ambiguous), deduction_mention 이면 deduction(penalty|card_fee|gift)만 가집니다. "
    "금액·날짜·환불 가능 여부 판단·법적 결론·승소 가능성은 쓰지 마세요. 확실하지 않은 해지 의사는 ambiguous 로 표시하세요.\n\n"
    # cancel_request_time 의 뜻: 모델이 '해지 요청 문장'으로 오해하면 문장 전체나 종료일을 시각으로 내서 일정이 어긋난다.
    # 코드가 인용에서 날짜·시각 패턴을 직접 읽으므로 표기만 복사하게 한다(모델은 날짜를 만들거나 바꾸지 않는다).
    # cancel_intent 의 뜻: 모델이 '해지'라는 단어만 보고 일부 해지·문의를 전체 해지로 확정하면 거짓 확정이 된다.
    # 계약 전체를 끝내려는 의사만 clear, 판단이 갈리면 ambiguous, 해지 의사가 아니면 후보를 만들지 않게 한다(일반 규칙).
    "cancel_intent 는 이용자 본인이 계약·회원권·수강권 전체를 끝내려는 의사를 밝힌 문장에만 씁니다. 다음은 cancel_intent 후보를 만들지 마세요: "
    "(1) 계약은 유지하고 일부만 끝내는 요청(부가서비스·옵션·대여·보관함·주차 같은 덧붙은 항목, 자동결제만, 일부 횟수·일부 기간만, 정지·휴회·양도·변경), "
    "(2) 규정·절차·가능 여부·금액을 묻는 질문이고 해지하겠다는 말이 없는 경우, (3) 다른 사람의 해지 이야기, (4) 이미 낸 해지 요청을 거두는 말. "
    "해지할지 말지 고민하거나 조건부·가정으로 말하면 ambiguous 로 쓰세요. 전체 해지인지 일부인지 문장만으로 판단되지 않으면 clear 로 쓰지 말고 ambiguous 로 쓰세요.\n\n"
    "cancel_request_time 은 이용자가 해지를 요청한 바로 그 메시지에 붙어 있는 날짜·시각 표기(예: 2025-03-07 14:20, 3/7 오후 2:20)만 "
    "quote 로 씁니다. 원문에 적힌 표기를 글자 그대로 복사하고, 연도나 시각이 빠져 있으면 빠진 대로 복사하세요. 다음은 시각이 아니므로 "
    "이 종류로 쓰지 마세요: 해지를 요청하는 문장 자체(그것은 cancel_intent 입니다), 사업자 메시지에 붙은 시각, 해지와 무관한 메시지의 시각, "
    "'다음 주부터·분기 말·3월 1일자' 같은 이용 종료·적용 예정일, 등록일·결제일, '조금 전·그저께' 같은 상대적 표현. "
    "해지를 요청한 메시지에 날짜·시각 표기가 없으면 cancel_request_time 후보를 만들지 마세요. 해지 요청이 여러 번이면 가장 먼저 한 메시지의 표기를 쓰세요.\n\n"
    "채팅:\n"
)


def build_prompt(masked_text: str) -> str:
    return INSTRUCTIONS + masked_text


def subscription_model_fn(cli, route) -> ModelFn:
    """구독 CLI(assistant.subscription_cli.SubscriptionCli) 호출을 ModelFn 으로 감싼다. 호출은 기존 어댑터가 한다."""
    return lambda prompt: cli.call(route, prompt)


# 후처리 안전망: 모델이 clear 로 냈어도 '<항목>만 해지/해제/취소/끝내' 꼴(일부만 끝내는 말투)이면 확정하지 않고 사용자 확인으로 돌린다.
# '이번 달까지만 하고 해지'처럼 '만' 뒤에 다른 말이 끼면 걸리지 않고, 전체·전부·모두·둘 다가 함께 있으면 걸지 않는다.
_PARTIAL_ONLY = re.compile(r"[가-힣0-9]만\s*(?:해지|해제|취소|끝내|끊|빼|중지|중단|반납|종료)")
_WHOLE_MARK = re.compile(r"전체|전부|모두|둘\s*다|다\s*해지")


def downgrade_partial_cancel(candidates: list[ChatCandidate]) -> list[ChatCandidate]:
    """일부만 끝내는 말투의 clear 해지 의사를 ambiguous 로 내린다(금액·날짜와 무관한 보수적 보정, 사용자 확인 단계는 그대로)."""
    out = []
    for c in candidates:
        if (c.kind is CandidateKind.CANCEL_INTENT and c.strength is Strength.CLEAR
                and _PARTIAL_ONLY.search(c.quote) and not _WHOLE_MARK.search(c.quote)):
            c = c.model_copy(update={"strength": Strength.AMBIGUOUS})
        out.append(c)
    return out


def _model_candidates(response: dict) -> tuple[list[ChatCandidate], int]:
    items = response.get("candidates")
    if not isinstance(items, list):
        raise ValueError("candidates 배열 필요")
    parsed, bad = [], 0
    for item in items:
        try:
            parsed.append(ChatCandidate.model_validate(item))
        except (ValidationError, TypeError):
            bad += 1                                         # 금액 같은 금지 필드·형식 오류는 버린다
    return parsed, bad


def extract_chat_candidates(text: str, model_fn: ModelFn | None = None) -> ChatExtraction:
    masked, summary = mask_text(text)
    notes: list[str] = []
    discarded = 0
    engine = "rules"
    if model_fn is not None:
        try:
            candidates, discarded = _model_candidates(model_fn(build_prompt(masked)))
            candidates = downgrade_partial_cancel(candidates)
            engine = "model"
        except Exception as exc:  # 모델·CLI 실패는 어떤 종류든 하한선으로 되돌린다(내용은 노출하지 않는다)
            candidates = rule_candidates(masked)
            engine = "rules_fallback"
            notes.append(f"모델 호출이 실패해 규칙 기반 후보로 대체했습니다({type(exc).__name__}).")
    else:
        candidates = rule_candidates(masked)
    verified, dropped = verify_candidates(candidates, masked, "model" if engine == "model" else "rules")
    return ChatExtraction(engine=engine, masked_text=masked, masking_summary=summary, candidates=verified,
                          discarded=discarded + dropped, notes=notes)


def intent_label(extraction: ChatExtraction) -> str:
    """대화 단위 의도: clear > ambiguous > none. 평가용 요약이며 사건 확정이 아니다."""
    strengths = {c.strength for c in extraction.candidates if c.kind is CandidateKind.CANCEL_INTENT}
    return "clear" if Strength.CLEAR in strengths else "ambiguous" if Strength.AMBIGUOUS in strengths else "none"
