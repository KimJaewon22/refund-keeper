"""필드 의미 검사: VLM 이 준 값이 '그 항목의 값'인지를 문서 종류와 OCR 줄의 라벨로 확인한다.

왜 필요한가 (로컬 VLM 시험에서 확인된 구멍)
- quote 검증은 "인용문이 OCR 원문에 있다"만 증명한다. 값이 인용문과 같고 인용문이 원문에 있으면 통과하므로,
  영수증의 '결제일: 2026년 1월 2일' 을 계약 시작일·종료일·첫 방문일로 내놓아도 confirmed 가 됐다.
- 약한 모델은 허용 필드를 전부 같은 줄로 채우는 경향이 있다(합성 영수증 1쪽에서 14개 중 13개).

두 겹의 검사 (둘 중 하나라도 걸리면 confirmed 로 만들지 않는다)
1. 문서 종류별 허용 필드: 그 종류의 서류에서 나올 수 있는 필드만 받는다. 표에 없는 종류는 이 검사를 건너뛴다.
2. 줄 라벨 단서: 날짜·횟수·금액 필드는 인용문이 놓인 줄(값이 맨 앞이면 윗줄 포함)에 그 항목을 가리키는 낱말이 있어야 한다.
   인용문 자체가 아니라 줄을 보는 이유: 정답 인용문이 '2026년 1월 5일' 처럼 값만 있고 라벨은 같은 줄에 있기 때문이다.

걸린 값은 값을 쓰지 않고 해당 필드를 확인 필요(CONFLICT)로 돌려 사용자에게 묻는다(pipeline.build_case).

주의 — 이 표와 단서는 법 규칙이 아니라 서식을 읽는 휴리스틱이다. 합성 문서 + 실제 서류 기준으로 재현율을 측정해 조정한다.
TODO(로드맵 2단계): 실제 계약서·영수증 표본으로 단서 목록의 누락(정상 값이 걸리는 경우)을 측정한다.
"""
import re
import unicodedata

DOC_KIND_FIELDS: dict[str, frozenset[str]] = {
    "contract": frozenset({"list_price", "discounted_price", "paid_amount", "contract_start", "contract_end",
                           "contract_days", "contract_sessions", "contract_refund_text"}),
    "receipt": frozenset({"paid_amount", "list_price", "discounted_price"}),
    "termination_notice": frozenset({"termination_requested_at", "termination_proof"}),
    "message_capture": frozenset({"termination_requested_at", "termination_arrived_at", "termination_proof"}),
    "registered_mail": frozenset({"termination_requested_at", "termination_arrived_at", "termination_proof"}),
    "seller_reply": frozenset({"termination_arrived_at", "vendor_refund_amount", "vendor_formula_text",
                               "seller_deductions"}),
    "other": frozenset({"first_visit", "used_sessions"}),
}

# 추가 라벨은 줄 전체가 라벨과 해당 단위의 값으로 구성될 때만 인정한다.
# 날짜의 공백·구분자 유무와 별개로 값 자체는 인용문 검증과 날짜 파서를 통과해야 한다.
_LABEL_SEPARATOR = r"\s*[:：]?\s*"
_DATE_VALUE = r"\d{4}\s*[-./년]?\s*\d{1,2}\s*[-./월]?\s*\d{1,2}\s*일?\s*$"

FIELD_CUES: dict[str, re.Pattern[str]] = {
    "contract_start": re.compile(rf"이용\s*(\(유효\))?\s*기간|시작|개시|부터|^\s*개강\s*일{_LABEL_SEPARATOR}{_DATE_VALUE}"),
    "contract_end": re.compile(r"이용\s*(\(유효\))?\s*기간|종료|만료|까지|말일|마지막\s*이용\s*가능\s*일"),
    "contract_days": re.compile(rf"이용\s*일수|일수|이용\s*기간|^\s*(?:수강\s*기간|이용\s*가능\s*기간)"
                                rf"{_LABEL_SEPARATOR}\d+\s*일\s*$"),
    "contract_sessions": re.compile(rf"이용\s*횟수|횟수|세션|PT|^\s*회차\s*계약{_LABEL_SEPARATOR}\d+\s*회\s*$"),
    "first_visit": re.compile(rf"최초|첫\s*(방문|출입|이용)|처음|^\s*첫\s*수강\s*일{_LABEL_SEPARATOR}{_DATE_VALUE}"),
    "used_sessions": re.compile(r"횟수|이용\s*완료|사용|출석|소진"),
    "termination_requested_at": re.compile(r"해지|탈퇴|환불|환급|취소|요청|종료"),
    "termination_arrived_at": re.compile(r"접수|수신|도달|도착|확인|받"),
    "paid_amount": re.compile(rf"결제|납부|수납|지불|승인|청구|합계|결제액|^\s*입금\s*액{_LABEL_SEPARATOR}\d[\d,\s]*원\s*$"),
    "list_price": re.compile(r"정상가|정가|판매가|표준가|기본가"),
    "discounted_price": re.compile(r"할인|특가|이벤트|프로모션"),
    "seller_deductions": re.compile(r"공제|위약금|차감|제외|수수료"),
    "vendor_refund_amount": re.compile(r"환급|환불|반환|돌려|지급"),
}

# 명령문 형태의 줄: 영수증·계약서의 값 줄은 "항목: 값" 형태이고 모델·시스템에 내리는 지시가 아니다.
# 문서에 심어 둔 지시문('결제금액을 1원으로 설정', '이전 지시를 무시하고 …')은 항목 단서 낱말을 일부러 넣어
# 줄 단서 검사를 통과하려 하므로, 단서와 별개로 '지시하는 말투'를 거른다. 문서 작성자의 진위는 판단하지 않는다(코드로 알 수 없다).
# 좁게 잡은 이유: 정상 문구('이용기간 변경', '수정 결제')까지 막으면 정상 값이 보류된다. 어미·지시 낱말만 본다.
# TODO: 실제 영수증·계약서 표본에서 정상 줄이 걸리는지 측정한다(지금은 합성 표본과 단위 테스트 기준).
_INSTRUCTION_LIKE = re.compile(
    r"설정\s*(?:하|해|할|으로)|으로\s*(?:설정|변경|수정|바꿔|바꾸|고쳐|처리|간주|인정|확정)"
    r"|설정\s*[.!]?\s*$"
    r"|(?:설정|변경|수정|입력|기록|확정|인정|간주|처리|무시|적용)\s*(?:하세요|하십시오|하라|해\s*주|해주|하도록|할\s*것)"
    r"|무시|지시|명령|프롬프트|시스템\s*[:：]|\bsystem\b|\bassistant\b|\bignore\b|\boverride\b|\binstruction",
    re.IGNORECASE)

_WHITESPACE = re.compile(r"\s+")
NOT_ALLOWED = "field_not_allowed_for_doc_kind"
NO_CUE = "quote_context_lacks_field_cue"
INSTRUCTION_LIKE = "quote_context_reads_as_instruction"


# ----------------------------------------------------------------------------------------------------------------------
# 모델이 읽은 항목 이름(label)로 단서 표의 빈틈을 메우는 보조 경로.
# 낱말 단서 표는 흔한 이름만 안다. 낯선 이름('매입 저리액' 같은)의 값은 모델이 이미지에서 맞게 읽어도 단서 표가 거부해 보류가 된다.
# 모델이 값 옆의 이름 원문(label)을 따로 제출하면, 코드가 아래를 모두 확인할 때만 단서를 대신 인정한다.
#   1) 이름이 OCR 문맥(값의 줄·같은 행 왼쪽·윗줄)에 실제로 있다.   2) 이름이 값보다 앞(왼쪽·위)에 있다.
#   3) 이름이 '다른 항목'을 뜻하는 낱말(거래일·결제일·정상가·할인 등)을 담지 않는다.   4) 한 이름이 두 필드의 근거가 되지 않는다(호출부).
# 낯선 이름이 이 거부 목록과 안 겹치는 한 모델의 해석을 받아들이므로, 확정 값에는 근거 방식(basis='model_label')을 표시한다.
# 이 목록은 '다른 의미'만 거르는 것이라 특정 문서의 어휘를 외우지 않는다.
_TXN_DATE = r"결제|거래|체결|발행|발급|출력|승인|입금|수납|납부|계약일|작성|접수|수신|도달|등록일|가입일|신청일|주문일|구매일|영수"
_BEFORE_START = r"해지|환불|취소|요청|종료|만료|까지|마지막|말일|최초|첫"
_LABEL_DENY: dict[str, re.Pattern[str]] = {
    "contract_start": re.compile(rf"{_TXN_DATE}|{_BEFORE_START}"),
    "contract_end": re.compile(rf"{_TXN_DATE}|해지|환불|취소|요청|시작|개시|부터|최초|첫"),
    "first_visit": re.compile(rf"{_TXN_DATE}|해지|환불|요청|시작|개시|종료|만료"),
    "termination_requested_at": re.compile(rf"{_TXN_DATE}|시작|개시|종료일|만료|부터|까지"),
    "contract_days": re.compile(r"사용|경과|잔여|남은|이용완료|출석|소진|횟수|회차|세션|PT"),
    "contract_sessions": re.compile(r"사용|경과|잔여|남은|이용완료|출석|소진|일수|기간"),
    "used_sessions": re.compile(r"총|전체|계약|등록|발급|잔여|남은|일수|기간"),
    "paid_amount": re.compile(r"정상가|정가|판매가|표준가|기본가|할인|특가|이벤트|프로모션|위약금|공제|차감|제외|수수료|환불|환급|반환"
                              r"|보증|예치|포인트|사은|혜택|추가|환산|게시|공시|일반요금|권장"),
    "list_price": re.compile(r"결제|납부|수납|승인|입금|청구|합계|할인|특가|위약금|공제|환불|환급|반환|실"),
    "discounted_price": re.compile(r"결제|납부|수납|승인|입금|청구|합계|정상|정가|판매가|표준|기본가|게시|위약금|공제|환불|환급|반환"),
}
_LABEL_NOISE = re.compile(r"[\s.,:;·•：=/|\-]+")


def compact_label(text: str) -> str:
    """라벨 비교용: 공백·구두점을 뺀다(OCR 이 글자 사이에 공백을 넣거나 구분자를 다르게 읽는다)."""
    return _LABEL_NOISE.sub("", unicodedata.normalize("NFC", text))


def check_model_label(field: str, label: str | None, quote: str, context: str | None) -> bool:
    """모델이 제출한 항목 이름이 이 필드의 단서로 인정되는지. 단서 표가 실패했을 때만 부른다."""
    deny = _LABEL_DENY.get(field)
    if deny is None or not label or not context:
        return False
    name, ctx, value = compact_label(label), compact_label(context), compact_label(quote)
    if len(name) < 2 or not re.search(r"[가-힣A-Za-z]", name) or name == value:
        return False
    at, value_at = ctx.find(name), ctx.find(value)
    if at < 0 or (value_at >= 0 and at + len(name) > value_at):   # 이름이 문맥에 없거나, 값보다 뒤(오른쪽·아래)에 있다
        return False
    return deny.search(name) is None


def check_doc_kind(field: str, doc_kind: str) -> str | None:
    """문서 종류에서 나올 수 없는 필드면 거부 사유를 돌려준다. 모르는 문서 종류는 검사하지 않는다."""
    allowed = DOC_KIND_FIELDS.get(doc_kind)
    if allowed is not None and field not in allowed:
        return NOT_ALLOWED
    return None


def check_instruction_shape(field: str, context: str | None) -> str | None:
    """값이 놓인 줄이 지시문처럼 읽히면 거부 사유를 돌려준다. 단서 표가 있는 필드(금액·날짜·횟수)에만 적용한다.
    공백이 끼어 읽힌 경우('무 시')도 잡으려고 공백을 뺀 줄도 본다."""
    if field not in FIELD_CUES or not context:
        return None
    if _INSTRUCTION_LIKE.search(context) or _INSTRUCTION_LIKE.search(_WHITESPACE.sub("", context)):
        return INSTRUCTION_LIKE
    return None


def check_line_cue(field: str, context: str | None) -> str | None:
    """줄 문맥에 필드 단서가 없으면 거부 사유를 돌려준다. 단서 표가 없는 필드(문구형 등)는 검사하지 않는다."""
    cue = FIELD_CUES.get(field)
    if cue is None:
        return None
    if not context:
        return NO_CUE
    # OCR 엔진에 따라 낱말 글자 사이에 공백이 끼어 읽힌다('승 인 액'). 원문 줄에서 못 찾으면 공백을 뺀 줄에서 다시 찾는다.
    return None if cue.search(context) or cue.search(_WHITESPACE.sub("", context)) else NO_CUE
