"""검증 에이전트가 재추출 에이전트에 전달하는 근거 위치와 작업 결과."""
import math
import re
from itertools import groupby
from typing import Literal

from pydantic import BaseModel, Field

from refundkeeper.extract.ocr import OcrPage

MAX_ROUNDS = 2
MAX_TARGETS_PER_ROUND = 2

# 대상 필드별 문서 종류와 OCR 줄에서 확인할 표지. 금액이나 일시는 추정하지 않는다.
LOCATORS = {
    "paid_amount": ({"receipt"}, ("결제금액", "실결제금액", "카드결제금액")),
    "contract_start": ({"contract"}, ("이용시작일", "사용개시일", "이용개시일", "이용기간", "이용유효기간")),
    "contract_days": ({"contract"}, ("총이용일수", "총계약일수")),
    "contract_sessions": ({"contract"}, ("총이용횟수", "총수업횟수")),
    "used_sessions": ({"other"}, ("이용완료횟수", "이용한횟수", "사용횟수")),
    "termination_requested_at": ({"termination_notice", "message_capture"}, ("해지요청일시", "해지요청시각")),
    "termination_arrived_at": ({"seller_reply", "registered_mail"},
                               ("접수일시", "수신일시", "도달일시", "접수되었습니다")),
}


class RepairTarget(BaseModel):
    field: str
    reason: Literal["missing", "quote_unverified"]
    doc_id: str
    page: int = Field(ge=1)
    line: int = Field(ge=0)
    bbox: tuple[int, int, int, int]

    @property
    def key(self) -> tuple:
        return self.field, self.doc_id, self.page, self.line


class ExtractionHandoff(BaseModel):
    sender: Literal["verification", "extraction"]
    receiver: Literal["extraction", "verification", "supervisor"]
    status: Literal["requested", "candidate", "no_candidate", "verified", "needs_confirmation"]
    round: int = Field(ge=1, le=MAX_ROUNDS)
    target: RepairTarget


def find_target(field: str, reason: Literal["missing", "quote_unverified"],
                approved_pages: list[tuple[str, OcrPage]]) -> RepairTarget | None:
    locator = LOCATORS.get(field)
    if locator is None:
        return None
    kinds, labels = locator
    matches = []
    for kind, page in approved_pages:
        if kind not in kinds:
            continue
        for line, group in groupby(page.words, key=lambda word: word.line):
            words = list(group)
            text = re.sub(r"[^가-힣0-9]", "", "".join(word.text for word in words))
            if not any(label in text for label in labels) or not any(char.isdigit() for char in text):
                continue
            xs, ys, ends_x, ends_y = zip(*(word.bbox for word in words))
            bbox = (max(0, math.floor(min(xs)) - 8), max(0, math.floor(min(ys)) - 8),
                    min(page.width, math.ceil(max(ends_x)) + 8), min(page.height, math.ceil(max(ends_y)) + 8))
            if bbox[2] > bbox[0] and bbox[3] > bbox[1]:
                matches.append(RepairTarget(field=field, reason=reason, doc_id=page.doc_id,
                                            page=page.page, line=line, bbox=bbox))
    # 근거 위치가 여러 개면 모델에게 하나를 고르게 하지 않고 사용자 확인으로 넘긴다.
    return matches[0] if len(matches) == 1 else None
