"""AI 의미 기반 반환 조항 탐지(키워드 탐지의 보완 경로).

역할 분담(CLAUDE.md): 모델은 '이 쪽에 이런 종류의 조항이 있고 원문은 이렇다'만 제출한다. 법적 결론·금액·승소 가능성은 묻지도 받지도 않는다.
코드는 제출된 인용(quote)이 그 쪽 OCR 텍스트에 실제로 있는지만 검증한다. 검증을 통과한 주장만 '조항 있음'으로 본다.
키워드 탐지(`refund_clause_found`)와는 합집합이다: 한쪽이라도 찾으면 '조항 있음'(과탐지 = 안전한 방향).
모델을 못 쓰면 키워드만 쓰고, 호출부가 '자동 탐지는 일부만 찾습니다' 안내를 보여야 한다(소스가 keyword_only·model_error).
"""
import re
from typing import Callable

from refundkeeper.extract.clauses import refund_clause_found
from refundkeeper.extract.ocr import OcrPage

# 프롬프트를 바꾸면 이 값을 올린다(평가 동결 기록에 같이 남긴다).
PROMPT_VERSION = "clause-semantic-v1"
CLAUSE_TYPES = ("refund", "non_refundable", "penalty", "deduction", "termination", "transfer", "suspension", "extension")
MIN_QUOTE_CHARS = 6      # 공백을 뺀 인용이 이보다 짧으면 어디에나 우연히 들어 있을 수 있어 거부한다
MAX_CLAIMS = 20
_SPACE = re.compile(r"\s+")


def _compact(text: str) -> str:
    return _SPACE.sub("", text)


def build_prompt(pages: list[OcrPage]) -> str:
    body = "\n\n".join(f"[쪽 {page.page}]\n{page.text}" for page in pages)
    return (
        "다음은 헬스장·학원·PT 이용계약서를 OCR로 읽은 텍스트다. 이용 종료·해지·취소 때 이용료의 반환(환불) 금액이나 조건, "
        "환불 불가, 위약금, 공제, 양도, 일시정지, 기간 연장처럼 '반환'에 영향을 주는 조항이 있으면 찾아라.\n"
        f"조항 종류는 다음 중 하나만 쓴다: {', '.join(CLAUSE_TYPES)}.\n"
        "규칙: 텍스트에 실제로 있는 문장만 quote에 그대로 옮겨라(바꿔 쓰거나 요약하지 마라). 금액 계산, 법적 결론, 승소 가능성, "
        "판결 인용은 쓰지 않는다. 해당 조항이 없으면 빈 목록을 낸다.\n"
        '답은 JSON 한 개만: {"claims": [{"type": "...", "quote": "...", "page": 1}]}\n\n'
        f"{body}"
    )


def verified_claims(answer, pages: list[OcrPage]) -> list[dict]:
    """모델 답에서 '그 쪽 텍스트에 인용이 실제로 있는' 주장만 남긴다. 형식이 틀린 항목은 조용히 버린다."""
    claims = answer.get("claims") if isinstance(answer, dict) else None
    if not isinstance(claims, list):
        return []
    text_by_page = {page.page: _compact(page.text) for page in pages}
    accepted = []
    for item in claims[:MAX_CLAIMS]:
        if not isinstance(item, dict):
            continue
        kind, quote, number = item.get("type"), item.get("quote"), item.get("page")
        if kind not in CLAUSE_TYPES or not isinstance(quote, str) or type(number) is not int:
            continue
        compact_quote = _compact(quote)
        if len(compact_quote) < MIN_QUOTE_CHARS or compact_quote not in text_by_page.get(number, ""):
            continue
        accepted.append({"type": kind, "quote": quote, "page": number})
    return accepted


def refund_clause_found_union(pages: list[OcrPage], ask: Callable[[str], dict] | None) -> tuple[bool, str]:
    """(조항 있음, 근거 경로). 경로: keyword / model / model_none / model_error / keyword_only.
    키워드가 이미 찾았으면 모델을 부르지 않는다(구독 사용량 절약, 결과는 합집합이라 같다)."""
    if refund_clause_found(pages):
        return True, "keyword"
    if ask is None or not pages:
        return False, "keyword_only"
    try:
        answer = ask(build_prompt(pages))
    except Exception:  # 모델·CLI 오류는 어떤 종류든 키워드 결과로 되돌린다(탐지 실패가 계산을 막지 않게)
        return False, "model_error"
    return (True, "model") if verified_claims(answer, pages) else (False, "model_none")
