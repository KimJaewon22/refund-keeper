"""학원 가상 사건(화면 체험용). 모두 가상 문서이며 실제 개인정보·실제 학원과 무관하다.

OCR 을 거치지 않고 줄 단위 문서를 직접 이미지로 그린다(단어 위치를 알고 있으므로 마스킹·인용 확인은 실제와 같은 코드가 한다).
'가상 대역' 추출기가 돌려주는 항목도 여기에 고정해 둔다. 모델 호출은 없다.
"""
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from refundkeeper.extract.ocr import OcrPage, OcrWord
from refundkeeper.extract.vlm import RawItem

WIDTH, MARGIN, LINE_HEIGHT, FONT_SIZE = 1000, 60, 56, 30


@dataclass(frozen=True)
class DemoDoc:
    doc_id: str
    kind: str
    pages: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class DemoScenario:
    key: str
    title: str
    summary: str
    user: dict
    docs: tuple[DemoDoc, ...]
    items: tuple[tuple[str, str, str, int, str], ...]        # (field, value, doc_id, page, quote)
    supplement_docs: tuple[DemoDoc, ...] = ()
    supplement_items: tuple[tuple[str, str, str, int, str], ...] = ()
    seller_amount: int | None = None
    extra: dict = field(default_factory=dict)


_HEAD = ("공모전 시연용 가상 문서", "가상 학원 D · 시연용 수강생 D")
ENROLLMENT = DemoDoc("demo-enrollment", "contract", ((
    "수강 신청서", *_HEAD, "시설 구분 : 학원", "교습 방식 : 대면 교습", "교습 시작일 : 2026-01-18", "교습 종료일 : 2026-02-14",
    "총 교습시간 : 20시간", "주 5회, 회당 1시간 수업", "1 / 1쪽"),))
RECEIPT = DemoDoc("demo-receipt", "receipt", ((
    "결제 확인서", *_HEAD, "결제일 : 2026-01-16", "실결제액 : 372,000원"),))
NOTICE = DemoDoc("demo-notice", "termination_notice", ((
    "수강 포기·환불 요청 기록", *_HEAD, "환불 요청 일시 : 2026-01-26 13:25", "수강을 포기하고 남은 교습비 환불을 요청합니다."),))
ATTENDANCE = DemoDoc("demo-attendance", "other", ((
    "출석부", *_HEAD, "출석 횟수 : 6회", "출석 교습시간 합계 : 6시간"),))

_BASE_ITEMS = (
    ("provider_type", "학원", "demo-enrollment", 1, "학원"),
    ("lesson_mode", "대면 교습", "demo-enrollment", 1, "대면 교습"),
    ("course_start", "2026-01-18", "demo-enrollment", 1, "2026-01-18"),
    ("course_end", "2026-02-14", "demo-enrollment", 1, "2026-02-14"),
    ("total_lesson_hours", "20시간", "demo-enrollment", 1, "20시간"),
    ("paid_amount", "372,000원", "demo-receipt", 1, "372,000원"),
    ("termination_requested_at", "2026-01-26 13:25", "demo-notice", 1, "2026-01-26 13:25"),
)
_ATTENDANCE_ITEM = ("elapsed_lesson_hours", "6시간", "demo-attendance", 1, "6시간")
_USER = {"provider_type": "academy", "lesson_mode": "offline", "return_reason": "learner_withdrawal", "period_within_one_month": True}

SCENARIOS: dict[str, DemoScenario] = {s.key: s for s in (
    DemoScenario(
        key="complete", title="증빙이 모두 있는 사건",
        summary="수강신청서·결제확인서·출석부·환불 요청 기록이 모두 있어 금액까지 계산됩니다.",
        user=_USER, docs=(ENROLLMENT, RECEIPT, ATTENDANCE, NOTICE), items=(*_BASE_ITEMS, _ATTENDANCE_ITEM), seller_amount=186_000),
    DemoScenario(
        key="missing_attendance", title="출석부가 빠진 사건(보완 체험)",
        summary="출석부가 없어 처음에는 계산하지 않고 보류합니다. 출석부를 추가하면 다시 계산합니다.",
        user=_USER, docs=(ENROLLMENT, RECEIPT, NOTICE), items=_BASE_ITEMS,
        supplement_docs=(ATTENDANCE,), supplement_items=(_ATTENDANCE_ITEM,), seller_amount=186_000),
)}


def render_document(doc: DemoDoc, page_number: int, directory: Path, font_path: str) -> tuple[Path, OcrPage]:
    """가상 문서 한 쪽을 PNG 로 그리고, 단어 위치가 정확한 OCR 결과를 함께 돌려준다."""
    lines = doc.pages[page_number - 1]
    font = ImageFont.truetype(font_path, FONT_SIZE)
    height = MARGIN * 2 + LINE_HEIGHT * len(lines)
    image = Image.new("RGB", (WIDTH, height), "white")
    draw = ImageDraw.Draw(image)
    words: list[OcrWord] = []
    for index, line in enumerate(lines):
        x, y = MARGIN, MARGIN + LINE_HEIGHT * index
        for token in line.split():
            draw.text((x, y), token, fill="black", font=font)
            left, top, right, bottom = draw.textbbox((x, y), token, font=font)
            words.append(OcrWord(text=token, line=index, bbox=(float(left), float(top), float(right), float(bottom))))
            x = right + int(FONT_SIZE * 0.45)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{doc.doc_id}_p{page_number}.png"
    image.save(path)
    return path, OcrPage(doc_id=doc.doc_id, page=page_number, width=WIDTH, height=height, engine="demo-render", words=words)


def demo_items(scenario: DemoScenario, include_supplement: bool) -> list[RawItem]:
    rows = scenario.items + (scenario.supplement_items if include_supplement else ())
    return [RawItem(field=f, value=v, doc_id=d, page=p, quote=q) for f, v, d, p, q in rows]
