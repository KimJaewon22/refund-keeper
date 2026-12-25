"""가입 프로모션 감지(정규식, 로컬·무료). 후보를 만들 뿐 법적 의미는 판단하지 않는다.

규칙
- 확정(confirmed)은 매칭된 문구가 OCR 원문에서 다시 찾아질 때만(quotes.locate_quote). 못 찾으면 버린다.
- 단위가 없는 '12+3' 같은 표기는 확정하지 않고 후보(MISSING)로만 남겨 사용자에게 묻는다.
- 개월을 일수로 바꾸지 않는다(TODO: 달력 개월인지 30일인지 확인 필요). 문서에 적힌 값을 그대로 기록한다.
- 감지 대상 문서: 계약서·영수증·기타. 사업자 답변의 사은품 공제 주장은 여기서 다루지 않는다(별도 경로).
- 이 표는 서식을 읽는 휴리스틱이다. 놓치는 표현(미탐)은 tests/test_promotion_extract.py 의 표에 기록하고,
  놓쳐도 계산이 틀리지 않도록 프로모션이 없는 것으로 보지 않고 질문으로 보완한다(P3).
"""
import re
from decimal import Decimal

from refundkeeper.extract.ocr import OcrPage
from refundkeeper.extract.quotes import locate_quote
from refundkeeper.schemas.field import FieldStatus
from refundkeeper.schemas.promotion import Promotion, PromotionType as T

SCANNED_KINDS = frozenset({"contract", "receipt", "other"})

_AMOUNT = r"(\d[\d,]*)\s*원"
_SERVICE_PLUS = re.compile(r"(\d{1,2})\s*개월\s*\+\s*(?:서비스\s*)?(\d{1,2})\s*개월")
# '서비스 3개월', '3개월 서비스'만 확정한다. '12개월 서비스 이용권'(유료 기간을 가리키는 말)은 제외한다.
_SERVICE_LABEL = re.compile(r"서비스\s*(\d{1,2})\s*개월|(\d{1,2})\s*개월\s*서비스(?!\s*(?:이용|회원|권|기간))")
# '서비스 기간 12개월'은 추가 기간인지 유료 기간인지 문구만으로 알 수 없어 후보로만 남긴다(사용자에게 묻는다).
_SERVICE_PERIOD_WORD = re.compile(r"서비스\s*기간\s*(\d{1,2})\s*개월")
# 혜택이 없다는 뜻의 문구('사은품 없음', '페이백 불가')는 혜택으로 보지 않는다.
_NO_BENEFIT = re.compile(r"^\s*[:：]?\s*(?:없|해당\s*없|미\s*(?:지급|제공|증정)|불가|지급\s*안|제공\s*안|X\b|-\s*$)")
_BARE_PLUS = re.compile(r"(?<![\d\-+])(\d{1,2})\s*\+\s*(\d{1,2})(?![\d\-+])")
_PERCENT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%\s*(?:할인|DC|OFF)", re.I)
_AMOUNT_DISCOUNT = re.compile(_AMOUNT + r"\s*할인")
_FREE_PT = re.compile(r"(?:PT|피티|퍼스널\s*트레이닝)\s*(\d{1,3})\s*회\s*(?:무료|제공|증정|서비스)"
                      r"|무료\s*(?:PT|피티|퍼스널\s*트레이닝)\s*(\d{1,3})\s*회", re.I)
_GIFT = re.compile(r"사은품\s*(?:증정)?\s*[:：]?\s*(\S.*)$")
_GIFT_VALUE = re.compile(_AMOUNT + r"\s*상당")
_PAYBACK = re.compile(r"(?:페이백|캐시백)(?:[^\d\n]{0,12}" + _AMOUNT + r")?")
_NONREFUNDABLE = re.compile(r"(?:환불|반환|환급)\s*(?:이|은|도)?\s*불가(?:능)?|환불\s*(?:이|은)?\s*(?:안|되지)\s*(?:됩니다|됨|않)")
# 부정·조건 문맥: '환불 불가 사유가 아닌 경우' 처럼 불가를 말하지 않는 문장은 제외한다.
_NEGATED = re.compile(r"불가(?:능)?\s*(?:사유|항목)?\s*(?:가|이)?\s*아닌|불가(?:능)?\s*(?:하지|하진)")


def _amount(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _lines(page: OcrPage) -> list[str]:
    by_line: dict[int, list[str]] = {}
    for w in page.words:
        by_line.setdefault(w.line, []).append(w.text)
    return [" ".join(by_line[k]) for k in sorted(by_line)]


def _candidates(line: str) -> list[tuple[Promotion, str]]:
    """한 줄에서 (프로모션 초안, 인용할 문구) 목록. 증빙 연결은 호출자가 한다."""
    out: list[tuple[Promotion, str]] = []

    def add(kind: T, quote: str, **kw):
        out.append((Promotion(type=kind, label=quote.strip(), **kw), quote))

    if m := _SERVICE_PLUS.search(line):
        add(T.SERVICE_PERIOD, m.group(0), months=int(m.group(2)))
    elif m := _SERVICE_LABEL.search(line):
        add(T.SERVICE_PERIOD, m.group(0), months=int(m.group(1) or m.group(2)))
    elif m := _SERVICE_PERIOD_WORD.search(line):
        add(T.SERVICE_PERIOD, m.group(0))          # 개월 수는 있으나 의미가 모호: 후보로만(months 없음)
    elif "개월" not in line and (m := _BARE_PLUS.search(line)):
        add(T.SERVICE_PERIOD, m.group(0))      # 단위 없음: 후보로만 남긴다(months 없음)

    for m in _PERCENT.finditer(line):
        add(T.LIST_PRICE_DISCOUNT, m.group(0), percent=Decimal(m.group(1)))
    for m in _AMOUNT_DISCOUNT.finditer(line):
        add(T.LIST_PRICE_DISCOUNT, m.group(0), amount=_amount(m.group(1)))

    if m := _FREE_PT.search(line):
        add(T.FREE_SERVICE, m.group(0), sessions=int(m.group(1) or m.group(2)))

    if (m := _GIFT.search(line)) and not _NO_BENEFIT.match(m.group(1)):
        value = _GIFT_VALUE.search(m.group(1))
        add(T.GIFT, m.group(0), amount=_amount(value.group(1)) if value else None)

    if (m := _PAYBACK.search(line)) and not _NO_BENEFIT.match(line[m.end():]):
        add(T.PAYBACK, m.group(0), amount=_amount(m.group(1)) if m.group(1) else None)

    if (m := _NONREFUNDABLE.search(line)) and not _NEGATED.search(line):
        add(T.NONREFUNDABLE_CLAUSE, m.group(0))
    return out


def detect_promotions(pages: list[OcrPage], kind_of: dict[str, str]) -> list[Promotion]:
    """OCR 쪽 목록에서 프로모션 후보를 찾는다. 문서 종류가 감지 대상이 아니면 건너뛴다."""
    found: list[Promotion] = []
    seen: set[tuple[T, str]] = set()
    for page in pages:
        if kind_of.get(page.doc_id) not in SCANNED_KINDS:
            continue
        for line in _lines(page):
            for promo, quote in _candidates(line):
                key = (promo.type, re.sub(r"\s+", "", quote))
                if key in seen:
                    continue
                evidence = locate_quote(quote, [page], page.doc_id, page.page)
                if evidence is None:
                    continue                      # 원문에서 다시 찾지 못하면 버린다
                seen.add(key)
                evidence_list = [evidence]
                is_candidate_only = promo.type is T.SERVICE_PERIOD and promo.months is None
                status = FieldStatus.MISSING if is_candidate_only else FieldStatus.CONFIRMED
                found.append(promo.model_copy(update={"evidence": evidence_list, "status": status}))
    return found
