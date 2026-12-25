"""가려진 영수증에서 날짜 바로 앞의 결제 라벨을 확인한다.

결제일은 이용 시작일을 변경하는 근거가 아니라, 사용자 확인 질문의 단서다.
한 줄에 다른 날짜가 있어도 각 날짜의 인접 라벨을 독립적으로 확인한다.
"""
import re
from datetime import date

from refundkeeper.extract.pipeline import parse_date

_COMPACT_DATE = re.compile(r"(\d{4})\s*[-./년]?\s*(\d{2})\s*[-./월]?\s*(\d{2})\s*일?")
_DATE = re.compile(r"(?<!\d)(?:\d{4}\s*[-./년]\s*\d{1,2}\s*[-./월]\s*\d{1,2}\s*일?|"
                   + _COMPACT_DATE.pattern + r")(?!\d)")
# 날짜에 직접 이어진 라벨만 사용한다. 발행일·결제기한·승인 취소일 등의 날짜는 제외된다.
_PAYMENT_LABEL = re.compile(
    r"(?<![가-힣])(?:실제\s*)?(?:카드\s*)?(?:결제|거래|승인|납부|수납|입금)"
    r"(?:\s*완료)?(?:\s*(?:일자|일시|일|날짜))?\s*[:：=/|]?\s*$"
)
_NEGATIVE_LABEL = re.compile(r"취소\s*(?:후\s*)?$|예정\s*$|미\s*$|재\s*$")
_CANCEL = re.compile(r"(?:부분|일부|승인|결제|거래|전액)\s*취소|취소\s*(?:일자|일시|일|금액)")
_REAPPROVAL = re.compile(r"재\s*(?:승인|결제)|다시\s*(?:승인|결제)")
_INSTALLMENT = re.compile(r"할부\s*(?:기간|개월|회차|금액|결제)|(?:[2-9]|[1-9]\d+)\s*개월\s*(?:무이자\s*)?할부")


def find_payment_dates(pages: list[tuple[int, str]]) -> set[date]:
    found: set[date] = set()
    for _page, text in pages:
        previous = ""
        for line in text.splitlines():
            end = 0
            for match in _DATE.finditer(line):
                prefix = line[end:match.start()]
                # 라벨만 윗줄에 있고 날짜가 다음 줄 맨 앞에 있는 경우.
                if end == 0 and not prefix.strip():
                    prefix = previous
                end = match.end()
                label = _PAYMENT_LABEL.search(prefix)
                if label is None or _NEGATIVE_LABEL.search(prefix[:label.start()]):
                    continue
                value = match.group(0)
                parsed = parse_date(value)
                if parsed is None and (compact := _COMPACT_DATE.fullmatch(value)):
                    # OCR이 구분자만 빠뜨린 경우, 거래일 라벨에 연결된 정확히 여덟 숫자는 YYYYMMDD로 읽는다.
                    # 숫자를 고치거나 일·월 자릿수를 추정하지 않는다. 결과는 확인 질문의 단서다.
                    parsed = parse_date("-".join(compact.groups()))
                if parsed is not None:
                    found.add(parsed)
            previous = line
    return found


def payment_ambiguities(pages: list[tuple[int, str]]) -> list[str]:
    text = "\n".join(page for _, page in pages)
    return [label for found, label in (
        (len(find_payment_dates(pages)) > 1, "서로 다른 거래 날짜"),
        (_CANCEL.search(text), "취소 내역"),
        (_REAPPROVAL.search(text), "재승인·재결제 내역"),
        (_INSTALLMENT.search(text), "할부 표기"),
    ) if found]
