"""quote 검증: 추출값의 인용문이 OCR 원문에 실제로 존재하는지 코드가 검사한다 (명세 5.1).

- 비교는 공백·개행·NFC 정규화 후 부분 문자열 일치다(OCR 은 띄어쓰기가 흔들리기 때문).
- OCR 이 자주 혼동하거나 빠뜨리는 구두점(: . , ; · •)은 비교에서 무시한다(예: 14:30 ↔ 14.30 ↔ 1430, 문장 끝 마침표 누락).
  숫자·한글은 엄격히 비교한다. 금액 값은 별도로 파서가 구두점을 버리고 정수로 비교하므로, 이 완화로 다른 금액이
  통과하지는 않는다(숫자열이 다르면 거부). 한계: OCR 이 글자 자체를 잘못 읽은 경우(예: 122,000원 → 12기000원)는
  정규화로 구제할 수 없다 — 다른 OCR 엔진과의 앙상블이나 VLM 영역 재확인이 필요하다(로드맵 2단계).
- 찾으면 해당 단어들의 bbox 합집합을 근거 좌표로 연결한다(모델이 준 bbox 는 신뢰하지 않고 덮어쓴다).
- 못 찾으면 그 근거는 버린다. 검증된 근거가 하나도 없으면 값은 신뢰하지 않는다:
    값이 있으면 CONFLICT(값과 근거 불일치), 값이 없으면 MISSING.
"""
import re
import unicodedata

from refundkeeper.extract.ocr import OcrPage
from refundkeeper.schemas.field import Evidence, Field, FieldStatus

_IGNORED_PUNCT = str.maketrans("", "", ".,:;·•：")


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", s)).translate(_IGNORED_PUNCT)


def _find_all(full: str, q: str, owner: list[int] | None = None):
    """인용문이 나타나는 모든 시작 위치. 인용문이 숫자로 시작/끝나면 원문의 앞/뒤도 숫자이면 안 된다.
    (그렇지 않으면 '15,000원' 안에서 '5,000원' 이 '존재'하는 것으로 검증돼 값이 위조될 수 있다.)
    owner[k] 는 공백을 뺀 원문 k번째 글자가 속한 OCR 단어 번호다. 주어지면 앞/뒤 숫자가 '같은 단어' 안에 붙어 있을 때만 거부한다.
    2단 배치에서 옆 칸 값(2026-01-07 다음 줄의 2026-02-07)이 공백 제거로 이어 붙어 정상 값이 거부되던 문제를 막는다."""
    def fused(a: int, b: int) -> bool:
        return owner is None or owner[a] == owner[b]

    start = full.find(q)
    while start >= 0:
        end = start + len(q)
        if not ((q[0].isdigit() and start > 0 and full[start - 1].isdigit() and fused(start - 1, start))
                or (q[-1].isdigit() and end < len(full) and full[end].isdigit() and fused(end - 1, end))):
            yield start
        start = full.find(q, start + 1)


def _find_bounded(full: str, q: str) -> int:
    """첫 번째 일치 위치. 없으면 -1."""
    return next(_find_all(full, q), -1)


def _matches(quote: str, pages: list[OcrPage], doc_id: str | None, page: int | None):
    """quote 가 일치하는 모든 위치를 (쪽, 일치한 단어 인덱스 목록, 쪽 전체에서의 시작 오프셋, 단어별 오프셋)으로 차례로 낸다."""
    q = _norm(quote)
    if not q:
        return
    # 기본 엔진 쪽을 먼저, 다음에 같은 쪽을 다른 엔진이 읽은 결과(alt_pages)를 본다. 한 엔진의 오독으로 정상 값이 탈락하는 것을 막는다.
    for pg in (p for base in pages for p in (base, *base.alt_pages)):
        if (doc_id and pg.doc_id != doc_id) or (page and pg.page != page):
            continue
        # 공백 제거 텍스트에서 단어별 오프셋을 다시 계산한다.
        flat, spans, pos = [], [], 0
        for w in pg.words:
            t = _norm(w.text)
            spans.append((pos, pos + len(t)))
            flat.append(t)
            pos += len(t)
        full = "".join(flat)
        owner = [k for k, t in enumerate(flat) for _ in t]
        for i in _find_all(full, q, owner):
            j = i + len(q)
            # 서로 다른 OCR 줄의 숫자 조각을 붙여 하나의 금액·횟수로 만들 수 없다.
            # 한 줄 내부의 OCR 띄어쓰기 오독에 대한 기존 정규화는 유지한다.
            if any(full[k - 1].isdigit() and full[k].isdigit()
                   and pg.words[owner[k - 1]].line != pg.words[owner[k]].line
                   for k in range(i + 1, j)):
                continue
            idx = [k for k, (a, b) in enumerate(spans) if a < j and i < b]
            if idx:
                yield pg, idx, i, spans


def _locate(quote: str, pages: list[OcrPage], doc_id: str | None, page: int | None):
    """quote 가 처음 일치하는 (쪽, 일치한 단어 인덱스 목록)을 돌려준다. 없으면 None."""
    first = next(_matches(quote, pages, doc_id, page), None)
    return None if first is None else (first[0], first[1])


def _evidence(pg: OcrPage, idx: list[int], quote: str) -> Evidence:
    xs0, ys0, xs1, ys1 = zip(*(pg.words[k].bbox for k in idx))
    return Evidence(doc_id=pg.doc_id, page=pg.page, quote=quote, bbox=(min(xs0), min(ys0), max(xs1), max(ys1)))


def _context(pg: OcrPage, idx: list[int], start: int, spans) -> str:
    """일치한 위치가 놓인 OCR 줄의 전체 텍스트(라벨 포함). 값이 줄의 맨 앞이면 라벨이 윗줄로 넘어간 것으로 보고 윗줄도 붙인다."""
    line = pg.words[idx[0]].line
    text = " ".join(w.text for w in pg.words if w.line == line)
    # 값 앞에 (구두점을 뺀) 글자가 없고 값이 단어의 맨 앞이면 줄 맨 앞이다. OCR 이 '결제금액:' 을 윗줄로 나눠 ':' 만 남기는 경우도 포함한다.
    before = "".join(w.text for k, w in enumerate(pg.words) if w.line == line and k < idx[0])
    at_line_start = not _norm(before) and start == spans[idx[0]][0]   # 라벨과 값이 한 단어로 묶인 경우는 start 가 달라 맨 앞이 아니다
    earlier = [w.line for w in pg.words if w.line < line]
    if at_line_start and earlier:
        prev_line = max(earlier)
        text = " ".join(w.text for w in pg.words if w.line == prev_line) + " " + text
    # 라벨 열과 값 열이 OCR 줄로 갈라진 2단 배치: 줄 번호는 달라도 화면에서 같은 행(세로로 겹침)의 왼쪽 단어가 라벨이다.
    left = _same_row_left(pg, idx, line)
    return (left + " " + text) if left else text


def _same_row_left(pg: OcrPage, idx: list[int], line: int) -> str:
    """값의 단어들과 세로로 절반 이상 겹치고 값보다 왼쪽에 있는, 다른 OCR 줄의 단어들(왼쪽부터)."""
    x0 = min(pg.words[k].bbox[0] for k in idx)
    y0 = min(pg.words[k].bbox[1] for k in idx)
    y1 = max(pg.words[k].bbox[3] for k in idx)
    row = []
    for k, w in enumerate(pg.words):
        if k in idx or w.line == line or w.bbox[2] > x0:
            continue
        overlap = min(y1, w.bbox[3]) - max(y0, w.bbox[1])
        if overlap >= 0.5 * min(y1 - y0, w.bbox[3] - w.bbox[1]) > 0:
            row.append(w)
    return " ".join(w.text for w in sorted(row, key=lambda w: w.bbox[0]))


def locate_quote(quote: str, pages: list[OcrPage], doc_id: str | None = None,
                 page: int | None = None) -> Evidence | None:
    found = _locate(quote, pages, doc_id, page)
    return None if found is None else _evidence(found[0], found[1], quote)


def line_context(quote: str, pages: list[OcrPage], doc_id: str | None = None, page: int | None = None) -> str | None:
    """quote 가 처음 일치하는 위치의 OCR 줄 텍스트. 필드 의미 검사(extract/field_semantics.py)가 줄의 라벨로 항목을 판단하는 데 쓴다."""
    first = next(_matches(quote, pages, doc_id, page), None)
    return None if first is None else _context(first[0], first[1], first[2], first[3])


def locate_for_field(quote: str, pages: list[OcrPage], doc_id: str | None, page: int | None,
                     accept) -> tuple[Evidence | None, str | None]:
    """같은 값이 한 쪽의 여러 줄에 나올 수 있다(예: 계약일과 이용 시작일이 같은 날짜). 모든 일치 위치 중 줄 문맥이
    accept(문맥)를 만족하는 첫 위치를 근거(좌표 포함)로 고른다. 만족하는 곳이 없으면 첫 일치 위치를 돌려주고 호출자가 거부한다."""
    chosen = None
    for pg, idx, start, spans in _matches(quote, pages, doc_id, page):
        candidate = (_evidence(pg, idx, quote), _context(pg, idx, start, spans))
        if chosen is None:
            chosen = candidate
        if accept(candidate[1]):
            return candidate
    return chosen if chosen is not None else (None, None)


def verify_field(field: Field, pages: list[OcrPage]) -> Field:
    """증빙 quote 를 검증하고 근거 좌표를 연결한 새 Field 를 돌려준다."""
    verified = [ev for e in field.evidence
                if (ev := locate_quote(e.quote, pages, e.doc_id, e.page)) is not None]
    if verified:
        return field.model_copy(update={"evidence": verified})
    status = FieldStatus.CONFLICT if field.value is not None else FieldStatus.MISSING
    return field.model_copy(update={"evidence": [], "status": status})
