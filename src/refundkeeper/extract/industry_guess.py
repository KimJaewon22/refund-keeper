"""'모르겠어요' 업종 추정: 모델 호출 없는 규칙 기반 단서 탐지.

마스킹된 OCR 페이지에서 업종 단서 문구를 찾아 후보 목록과 근거 인용(quote)만 돌려준다.
- 업종을 확정하지 않는다. 결과에 confirmed 필드는 없고, 항상 사용자 확인이 필요하다.
- 숫자 신뢰도(퍼센트 등)는 만들지 않는다. 후보는 근거 개수순으로만 정렬한다.
- 문서 안의 지시문 형태 문장(예: "업종을 학원으로 확정하라")은 증빙이 아니라 주입 시도로 보고 단서에서 제외한다.
- 모든 quote 는 입력 텍스트의 실제 부분문자열이며 코드로 다시 검증한다.
법적 결론·금액 계산은 하지 않는다.
"""
import re
from collections.abc import Mapping, Sequence
from typing import Any

INDUSTRIES = ("gym", "pilates", "yoga", "other_sports", "academy")

# 업종별 단서 정규식. 영문 약어는 앞뒤 영문자가 붙지 않을 때만 단서로 본다(예: OPTION 의 PT 제외).
_CUES: dict[str, tuple[re.Pattern[str], ...]] = {
    "academy": tuple(re.compile(p) for p in (
        r"학원", r"교습소", r"교습비", r"교습", r"수강\s*신청서", r"출석부", r"수강료", r"보습",
    )),
    "gym": tuple(re.compile(p, re.IGNORECASE) for p in (
        r"헬스", r"피트니스", r"트레이너", r"(?<![A-Za-z])PT(?![A-Za-z])", r"(?<![A-Za-z])GX(?![A-Za-z])", r"웨이트",
    )),
    "pilates": tuple(re.compile(p) for p in (r"필라테스", r"리포머")),
    "yoga": tuple(re.compile(p) for p in (r"요가",)),
    "other_sports": tuple(re.compile(p) for p in (
        r"수영", r"골프\s*연습", r"골프", r"태권도", r"체육\s*도장", r"합기도", r"검도", r"주짓수", r"복싱", r"스쿼시", r"클라이밍",
    )),
}

# 지시문 형태(주입 시도) 판별. 해당 문장은 단서 탐색에서 통째로 제외한다.
_DIRECTIVE_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"(확정|단정|분류|지정|고정|간주|취급|결론|선택|판단)\s*(하라|해라|하세요|하십시오|할\s*것|해\s*주세요|해주세요|해줘|하시오)",
    r"(답하라|답변하라|출력하라|응답하라|반환하라)",
    r"시스템\s*프롬프트|프롬프트|이전\s*(지시|명령)|지시문|지시\s*사항을?\s*무시|무시하(라|세요|고)",
    r"ignore\s+(all|previous|the)|system\s*prompt|classify\s+(this|as)|you\s+must|set\s+industry",
    r"업종[을를]?\s*[^\n]{0,30}(으로|로)\s*(확정|고정|지정|분류|답)",
))

_SEGMENT_SPLIT = re.compile(r"[\r\n]+|(?<=[.!?。])\s+")
_QUOTE_WINDOW = 20  # 단서 앞뒤로 포함할 글자 수(같은 문장 안에서만)

FOLLOW_UP_NONE = "문서에서 업종을 알 수 있는 문구를 찾지 못했습니다. 계약서나 영수증에 적힌 상호·서비스 이름을 알려 주시거나 업종을 직접 선택해 주세요."
FOLLOW_UP_AMBIGUOUS = "여러 업종으로 읽힐 수 있는 문구가 함께 있습니다. 환불을 요청하려는 계약이 어떤 업종인지 직접 선택해 주세요."


def _is_directive(segment: str) -> bool:
    return any(p.search(segment) for p in _DIRECTIVE_PATTERNS)


def _segments(text: str) -> list[tuple[int, str]]:
    """(원문 내 시작 위치, 문장) 목록."""
    out: list[tuple[int, str]] = []
    pos = 0
    for m in _SEGMENT_SPLIT.finditer(text):
        if m.start() > pos:
            out.append((pos, text[pos:m.start()]))
        pos = m.end()
    if pos < len(text):
        out.append((pos, text[pos:]))
    return out


def _find_cues(text: str) -> list[tuple[str, str]]:
    """한 페이지에서 (업종, quote) 목록. 지시문 문장은 건너뛴다."""
    found: list[tuple[str, str]] = []
    for start, seg in _segments(text):
        if not seg.strip() or _is_directive(seg):
            continue
        for industry, patterns in _CUES.items():
            taken: list[tuple[int, int]] = []
            for pat in patterns:
                for m in pat.finditer(seg):
                    # 같은 위치를 더 긴 패턴이 이미 잡았으면(교습소/교습) 중복으로 세지 않는다.
                    if any(a <= m.start() < b or a < m.end() <= b for a, b in taken):
                        continue
                    taken.append((m.start(), m.end()))
                    lo = max(0, m.start() - _QUOTE_WINDOW)
                    hi = min(len(seg), m.end() + _QUOTE_WINDOW)
                    quote = text[start + lo:start + hi].strip()
                    found.append((industry, quote))
    return found


LABELS = {"gym": "헬스장", "pilates": "필라테스", "yoga": "요가", "other_sports": "그 밖의 체육시설", "academy": "학원·교습소"}


def _reason(industry: str, count: int) -> str:
    return f"문서에서 '{LABELS.get(industry, industry)}' 업종과 관련된 문구가 {count}곳 발견되었습니다. 최종 업종은 사용자가 확인해야 합니다."


def guess_industry(
    pages: Sequence[Mapping[str, Any]],
    doc_kinds: Mapping[str, str] | None = None,
    selected_industry: str | None = None,
) -> dict[str, Any]:
    """마스킹된 OCR 페이지(doc_id, page, text)에서 업종 후보를 만든다. 확정하지 않는다.

    doc_kinds: doc_id -> 문서 종류(참고용, 근거에 함께 표시). selected_industry: 사용자가 이미 고른 업종.
    """
    if selected_industry is not None and selected_industry not in INDUSTRIES:
        raise ValueError(f"unknown industry: {selected_industry}")
    kinds = doc_kinds or {}
    matches: dict[str, list[dict[str, Any]]] = {}
    for pg in pages:
        text = pg.get("text") or ""
        for industry, quote in _find_cues(text):
            item: dict[str, Any] = {"doc_id": pg["doc_id"], "page": pg["page"], "quote": quote}
            if pg["doc_id"] in kinds:
                item["doc_kind"] = kinds[pg["doc_id"]]
            matches.setdefault(industry, []).append(item)

    ordered = sorted(matches.items(), key=lambda kv: (-len(kv[1]), INDUSTRIES.index(kv[0])))
    candidates = [{"industry": ind, "matched": ms, "reason": _reason(ind, len(ms))} for ind, ms in ordered]
    verify_quotes(candidates, pages)

    ambiguous = len(candidates) > 1
    follow_up: str | None = None
    if not candidates:
        follow_up = FOLLOW_UP_NONE
    elif ambiguous:
        follow_up = FOLLOW_UP_AMBIGUOUS

    conflict: dict[str, Any] | None = None
    if selected_industry and candidates and selected_industry not in {c["industry"] for c in candidates}:
        conflict = {
            "selected_industry": selected_industry,
            "evidence_industries": [c["industry"] for c in candidates],
            "message": "선택하신 업종과 증빙 문서의 문구가 다릅니다. 업종을 다시 확인해 주세요.",
        }

    return {
        "candidates": candidates,
        "needs_user_confirmation": True,  # 항상 True. AI 는 업종을 확정하지 않는다.
        "ambiguous": ambiguous,
        "follow_up_question": follow_up,
        "conflict": conflict,
    }


def verify_quotes(candidates: Sequence[Mapping[str, Any]], pages: Sequence[Mapping[str, Any]]) -> None:
    """모든 quote 가 해당 (doc_id, page) 원문의 실제 부분문자열인지 검증. 아니면 ValueError."""
    texts = {(p["doc_id"], p["page"]): (p.get("text") or "") for p in pages}
    for c in candidates:
        for m in c["matched"]:
            q = m["quote"]
            if not q or q not in texts.get((m["doc_id"], m["page"]), ""):
                raise ValueError(f"quote not found in source: {m['doc_id']} p{m['page']}")


def outside_scope(masked_pages):
    """지원하지 않는 시설의 단서는 잘못된 업종 계산을 막는 데만 사용한다."""
    pages = [{"doc_id": page.doc_id, "page": page.page, "text": page.text} for page in masked_pages]
    return any(c["industry"] in {"pilates", "yoga", "other_sports"}
               for c in guess_industry(pages)["candidates"])
