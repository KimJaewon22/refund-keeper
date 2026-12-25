"""학원 증빙 추출값 검증(헬스장 pipeline.verify_items 와 별개). 모델 출력은 코드가 전부 검증한다.

검사: 인용문이 OCR 원문에 있는가, 값을 인용문에서 다시 읽어도 같은가, 문서 종류에서 나올 수 있는 필드인가,
인용문이 놓인 줄에 그 항목을 가리키는 낱말이 있는가, 줄이 지시문처럼 읽히지 않는가. 같은 필드에 다른 값이 둘 이상이면 확정하지 않는다.
경과 교습시간이 출석 기준인지 시간표 기준인지는 모델이 아니라 이 모듈이 줄의 문구로 가른다.
"""
import re
from dataclasses import dataclass, field

from refundkeeper.extract.field_semantics import _INSTRUCTION_LIKE, _WHITESPACE
from refundkeeper.extract.hagwon_facts import parse_hours
from refundkeeper.extract.hagwon_prompts import HAGWON_DOC_KIND_FIELDS
from refundkeeper.extract.ocr import OcrPage
from refundkeeper.extract.pipeline import parse_amount, parse_date, parse_datetime, parse_int, parse_text
from refundkeeper.extract.quotes import locate_for_field, locate_quote
from refundkeeper.extract.vlm import RawItem
from refundkeeper.schemas.field import Evidence

PARSERS = {
    "provider_type": parse_text, "lesson_mode": parse_text, "course_start": parse_date, "course_end": parse_date,
    "total_lesson_hours": parse_hours, "elapsed_lesson_hours": parse_hours, "paid_amount": parse_amount,
    "elapsed_sessions": parse_int, "hours_per_session": parse_hours,
    "termination_requested_at": parse_datetime, "unable_from": parse_date,
    "contract_days": parse_int, "contract_sessions": parse_int,   # 헬스장 계약서 신호 전용(업종 불일치 확인에만 쓴다)
}
CUES = {
    "provider_type": re.compile(r"시설|구분|유형|업종|운영|학원|교습소|독서실|강좌|교습자"),
    "lesson_mode": re.compile(r"교습\s*방식|방식|형태|원격|대면|수업"),
    "course_start": re.compile(r"시작|개시|개강|부터|교습\s*기간"),
    "course_end": re.compile(r"종료|마감|까지|교습\s*기간"),
    "total_lesson_hours": re.compile(r"총|전체|교습\s*시간|수업\s*시간|합계"),
    "elapsed_lesson_hours": re.compile(r"출석|경과|회차|지난|진행|수강\s*시간|진도"),
    "elapsed_sessions": re.compile(r"경과|지난|진행"),
    "hours_per_session": re.compile(r"회당|1\s*회|수업\s*시간|교습\s*시간"),
    "paid_amount": re.compile(r"결제|납부|수납|지불|승인|청구|합계|실결제"),
    "termination_requested_at": re.compile(r"포기|환불|해지|취소|요청|신청"),
    "unable_from": re.compile(r"불가|제공할\s*수|중단|폐지|정지|시작일"),
    "contract_days": re.compile(r"이용\s*일수|일수|이용\s*기간|수강\s*기간"),
    "contract_sessions": re.compile(r"이용\s*횟수|횟수|세션|PT|회차\s*계약"),
}
_ATTENDANCE = re.compile(r"출석|수강\s*시간|진도")
_TIMETABLE = re.compile(r"경과|회차|시간표|지난|진행")


@dataclass
class HagwonVerified:
    doc: dict[str, str] = field(default_factory=dict)          # 확정된 필드 → 값 문자열(HagwonFacts 변환 입력)
    elapsed_timetable: str | None = None                       # 시간표 기준 경과 교습시간
    conflicts: list[str] = field(default_factory=list)         # 서로 다른 값이 둘 이상이라 확정하지 않은 필드
    rejected: list[tuple[str, str]] = field(default_factory=list)
    evidence: dict[str, list[Evidence]] = field(default_factory=dict)
    candidates: dict[str, list[tuple[str, Evidence]]] = field(default_factory=dict)   # 충돌한 필드 → 서로 다른 값 후보와 각 근거(출처)


def _cue_ok(name: str, context: str | None) -> bool:
    if not context:
        return False
    cue = CUES[name]
    return bool(cue.search(context) or cue.search(_WHITESPACE.sub("", context)))


def _instruction_like(context: str | None) -> bool:
    return bool(context and (_INSTRUCTION_LIKE.search(context) or _INSTRUCTION_LIKE.search(_WHITESPACE.sub("", context))))


def verify_hagwon_items(kind_of: dict[str, str], raw_items: list[RawItem], raw_pages: list[OcrPage]) -> HagwonVerified:
    out = HagwonVerified()
    found: dict[str, dict[object, tuple[str, Evidence]]] = {}   # 필드 → {파싱 값: (값 문자열, 근거)}
    for it in raw_items:
        parser = PARSERS.get(it.field)
        if parser is None:
            out.rejected.append((it.field, "unknown_field"))
            continue
        value = parser(it.value) if it.value is not None else None
        if value is None:
            out.rejected.append((it.field, "unparsable"))
            continue
        allowed = HAGWON_DOC_KIND_FIELDS.get(kind_of.get(it.doc_id, ""))
        if allowed is not None and it.field not in allowed:
            out.rejected.append((it.field, "field_not_allowed_for_doc_kind"))
            continue
        if parser(it.quote) != value:
            out.rejected.append((it.field, "value_quote_mismatch"))
            continue
        ev, context = locate_for_field(it.quote, raw_pages, it.doc_id, it.page,
                                       lambda ctx, n=it.field: not _instruction_like(ctx) and _cue_ok(n, ctx))
        if ev is None:
            out.rejected.append((it.field, "quote_not_found"))
            continue
        if _instruction_like(context):
            out.rejected.append((it.field, "quote_context_reads_as_instruction"))
            continue
        if not _cue_ok(it.field, context):
            out.rejected.append((it.field, "quote_context_lacks_field_cue"))
            continue
        name = it.field
        if name == "elapsed_lesson_hours":   # 출석 기준 / 시간표 기준은 줄의 문구로 코드가 가른다
            if _ATTENDANCE.search(context):
                name = "elapsed_lesson_hours"
            elif _TIMETABLE.search(context):
                name = "elapsed_timetable"
            else:
                out.rejected.append((it.field, "elapsed_basis_unclear"))
                continue
        found.setdefault(name, {}).setdefault(value, (it.value, ev))
    for name, values in found.items():
        if len(values) > 1:
            out.conflicts.append(name)
            out.candidates[name] = list(values.values())
            continue
        text, ev = next(iter(values.values()))
        out.evidence[name] = [ev]
        if name == "elapsed_timetable":
            out.elapsed_timetable = text
        elif name not in ("elapsed_sessions", "hours_per_session"):
            out.doc[name] = text
    # 시간표에 경과 회차만 있으면 회차 × 회당 시간을 코드가 곱한다(모델은 곱하지 않는다). 회차마다 수업 시간이 같다는 가정이다.
    if (out.elapsed_timetable is None and "elapsed_sessions" in found and "hours_per_session" in found
            and "elapsed_sessions" not in out.conflicts and "hours_per_session" not in out.conflicts):
        sessions = parse_int(next(iter(found["elapsed_sessions"].values()))[0])
        per_session = parse_hours(next(iter(found["hours_per_session"].values()))[0])
        if sessions is not None and per_session is not None:
            out.elapsed_timetable = f"{per_session * sessions}시간"
            out.evidence["elapsed_timetable"] = [found["elapsed_sessions"][sessions][1],
                                                 next(iter(found["hours_per_session"].values()))[1]]
    return out
