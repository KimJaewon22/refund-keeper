"""계약서 OCR 텍스트에서 반환 조항 탐지 / 전체 쪽수 표기 탐지 (코드 기반, 보수적).

refund_terms_absent 의 (b) "추출기가 반환사유·반환금액 관련 조항을 찾지 못함"에 쓴다.
보수적 설계: 단독 키워드이거나, 금액·지급·이용 종료 표현이 한 줄에 함께 나오면 "발견"으로 본다(과탐지 = 안전한 방향).
무관한 '취소'(예약·개인정보 동의)는 계약·금액 맥락이 없으면 제외한다. 공백은 OCR 이 끼워 넣을 수 있어 지우고 비교한다.
한계: 완전하지 않다. 표현을 아주 다르게 쓴 조항은 놓칠 수 있다 → 사용자 확인 단계(c)가 필수인 이유.
VLM 이 조항을 해석하는 경로는 어댑터 구현 후 이 탐지기와 OR 로 결합한다(TODO).
"""
import re

from refundkeeper.extract.ocr import OcrPage
from refundkeeper.schemas.review import ContractDocumentReview

# 단독으로 반환 관련 조항 후보가 되는 표현(과탐지 = 안전한 방향).
# '취소'는 예약·개인정보 동의 취소 같은 무관한 문장이 많아 단독 키워드에서 뺐다(아래 _CANCEL_MONEY 맥락에서만 인정).
REFUND_KEYWORDS = ["환불", "반환", "환급", "환수", "위약금", "해지", "해약", "중도해약", "공제",
                   "돌려", "되돌려", "반납", "refund"]
# 키워드를 바꿔 쓴 조항을 잡는 문맥 조합. 줄 안에서 두 묶음이 함께 나오면 후보로 본다.
#  (a) 금액·잔여분 표현 + 지급 동사:   "잔여 이용료를 입금한다", "미사용 기간분은 일할 계산하여 송금"
#  (b) 이용 종료 표현 + 금액·잔여분:   "퇴회 처리 시 이용료 잔액은", "이용을 종료하면 잔여 이용료의 90%"
#  (c) 계약성 취소 + 금액 표현:        "가입 취소 시 이용료는"
# 근거: 일반 한국어 계약 문구의 표현 유형이며, 특정 평가 표본의 문장에서 따오지 않았다.
_MONEY_WORDS = ["이용료", "수강료", "회비", "대금", "금액", "잔액", "잔여", "미사용", "사용하지않은", "사용하지아니한",
                "남은기간", "남은일수", "이미낸", "이미납부", "납부한", "납입한", "일할", "정산"]
_PAYOUT_WORDS = ["지급", "입금", "송금", "지불", "차감", "계좌"]   # '정산'은 금액 표현 쪽에만 둔다(한 단어가 양쪽을 채우지 않게)
_END_WORDS = ["종료", "중단", "퇴회", "탈퇴", "탈회", "퇴관", "퇴원", "그만", "포기", "철회", "중도"]
_CANCEL_MONEY = ["계약", "가입", "등록", "회원권", "이용권", "수강", "결제", "이용료", "대금"]
# 쪽 표기 후보. 날짜("개시일 1/15")·할부("할부 1/6")와 구별하려고 두 형태만 인정한다.
#  (1) 줄 전체가 쪽 표기(장식 기호 허용): "- 1 / 3 쪽 -", "1 / 3", "Page 1/3"
#  (2) 단위(쪽·페이지·p)가 붙은 표기이며, 앞에 날짜·할부 문맥이 없는 경우
_FOOTER_LINE = re.compile(r"^[\W_]*(?:page|p\.?|페이지)?\s*(\d+)\s*/\s*(\d+)\s*(?:쪽|페이지|page|p)?[\W_]*$", re.IGNORECASE)
_FOOTER_UNIT = re.compile(r"(\d+)\s*/\s*(\d+)\s*(?:쪽|페이지|page|p\b)", re.IGNORECASE)
_NOT_PAGE_CONTEXT = re.compile(r"할부|개시|시작|종료|만료|일자|날짜|[0-9]\s*월|개월|회차|기간|\d+\s*일")


def _has(compact: str, words: list[str]) -> bool:
    return any(w in compact for w in words)


def is_refund_clause_line(line: str) -> bool:
    """한 줄이 반환·정산 관련 조항 후보인지. 공백은 OCR 이 끼워 넣기 쉬워 지우고 비교한다."""
    compact = re.sub(r"\s+", "", line).lower()
    if not compact:
        return False
    if _has(compact, REFUND_KEYWORDS):
        return True
    if "취소" in compact and _has(compact, _CANCEL_MONEY):
        return True
    if _has(compact, _MONEY_WORDS) and _has(compact, _PAYOUT_WORDS):
        return True
    return _has(compact, _END_WORDS) and _has(compact, _MONEY_WORDS)


def find_refund_clause_pages(pages: list[OcrPage]) -> list[tuple[int, str]]:
    hits = []
    for pg in pages:
        previous_unmatched = ""
        for raw_line in pg.text.split("\n"):
            line = raw_line.strip()
            if is_refund_clause_line(line):
                hits.append((pg.page, line))
                previous_unmatched = ""
                continue
            if previous_unmatched and line:
                joined = f"{previous_unmatched} {line}"
                if is_refund_clause_line(joined):
                    hits.append((pg.page, joined))
            previous_unmatched = line
    return hits


def refund_clause_found(pages: list[OcrPage]) -> bool:
    return bool(find_refund_clause_pages(pages))


def detect_page_marks(pages: list[OcrPage]) -> tuple[int | None, str | None]:
    """'1 / 3 쪽' 형태의 쪽 표기를 읽어 (전체 쪽수, 문제)를 돌려준다.

    - 표기 없음: (None, None) → 사용자 입력 허용
    - 표기 일치: (전체 쪽수, None)
    - 서로 다른 전체 쪽수가 함께 있음: (None, "conflict") → 보류(사용자 입력으로 덮지 않는다)
    - 표기의 쪽 번호가 올린 순서와 다름(예: 3/3 쪽이 첫 번째 파일): (None, "order_mismatch") → 순서를 확인

    날짜·할부 같은 'n/m' 은 쪽 표기로 보지 않는다(줄 전체가 쪽 표기이거나, 단위가 붙고 앞 문맥이 날짜·할부가 아닐 때만).
    TODO: 쪽 표기는 문서 하단에 있다는 위치 조건(bbox)도 함께 확인하면 더 안전하다."""
    totals, out_of_order = set(), False
    for pg in pages:
        for line in pg.text.split("\n"):
            line = line.strip()
            m = _FOOTER_LINE.match(line)
            if m is None:
                m = _FOOTER_UNIT.search(line)
                if m is not None and _NOT_PAGE_CONTEXT.search(line[:m.start()]):
                    m = None
            if m is None:
                continue
            cur, tot = int(m.group(1)), int(m.group(2))
            if 1 <= cur <= tot <= 200:
                totals.add(tot)
                out_of_order = out_of_order or cur != pg.page
    if len(totals) > 1:
        return None, "conflict"
    if out_of_order:
        return None, "order_mismatch"
    return (totals.pop() if totals else None), None


def detect_declared_total_pages(pages: list[OcrPage]) -> int | None:
    """표기가 일치할 때만 전체 쪽수를 돌려준다(표기 없음·충돌·순서 불일치는 None). 구분이 필요하면 detect_page_marks."""
    return detect_page_marks(pages)[0]


def review_contract_pages(pages: list[OcrPage]) -> ContractDocumentReview:
    total, problem = detect_page_marks(pages)
    return ContractDocumentReview(
        reviewed_pages=[page.page for page in pages],
        declared_total_pages=total, page_mark_problem=problem,
        extractor_found_refund_clause=refund_clause_found(pages) if pages else None,
    )
