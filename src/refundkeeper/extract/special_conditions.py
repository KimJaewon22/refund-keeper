"""계약서 쪽 텍스트에서 '계산하지 않는 계약 조건' 후보 문구를 키워드로 찾는다(순수 함수).

- 조건 키는 rules/applicability.SPECIAL_CONDITIONS 의 필드명과 같다(재사용). 이 모듈은 rules 를 import 하지 않고 키 문자열만 맞춘다.
- 결과는 "해당하나요?" 질문 후보일 뿐이다. 해당 여부를 판단하거나 계산을 보류하지 않는다(보류는 사용자 확인 뒤 별도 경로).
- 반환 조항 탐지(refund_clause_found / REFUND_KEYWORDS)와는 무관한 별도 키워드 집합이다.
- 비교는 공백 제거 + 대소문자 무시(casefold)로 한다. 그래서 키워드는 띄어쓰기 없이 적는다.
- 오탐 방지: '패키지'·'세트'·'묶음'·'정지'·'보증' 같은 단독 단어는 일반 문구에도 흔해서 넣지 않고, 결합 맥락이 드러나는 구(예: 'PT패키지', '패키지포함', '세트상품')만 둔다.
- TODO(열린 질문): 키워드 목록은 일반적인 표현 변형까지 넓혔지만 여전히 실제 계약서 표본으로 검증한 것이 아니다.
  누락(예: 어순이 다른 문장, 'PT 10회 제공'처럼 포함 표시 없는 결합)과 오탐(예: 사업자 제재의 '이용정지'는 일부러 제외)이 남아 있을 수 있다.
  후보일 뿐이며 사용자 확인 질문으로만 쓰인다.
"""
import re
from dataclasses import dataclass
from typing import Iterable

# 조건 키 -> 후보 키워드(부분 문자열 일치, 공백 제거 후 비교).
CONDITION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "receipt_includes_deposit": (
        "보증금", "예치금", "락커보증", "라커보증", "사물함보증",
    ),
    "membership_paused": (
        "일시정지", "일시중지", "휴회", "홀딩", "홀드", "회원권정지", "회원권의정지", "이용권정지",
        "정지기간", "정지신청", "정지횟수",
    ),
    "membership_transferred": (
        "양도", "양수", "명의변경", "명의이전", "명의의변경", "승계",
        "타인이용", "타인사용", "타인에게이용", "타인에게사용", "제3자이용", "제3자에게이용",
    ),
    "prior_refund_received": (
        "기환급", "기환불", "이미환불", "이미환급", "이미반환", "환불받은", "환급받은", "환불받았", "환급받았",
        "일부환불", "일부환급", "부분환불", "부분환급", "중복환불", "중복환급",
    ),
    "bundled_with_other_service": (
        "결합상품", "결합서비스", "결합회원", "결합할인", "상품결합",
        "PT패키지", "패키지상품", "패키지포함", "패키지할인", "패키지결합",
        "묶음상품", "묶음할인", "묶음판매", "세트상품", "세트할인", "번들",
        "PT포함", "PT권포함", "PT회권포함", "개인레슨포함", "개인트레이닝포함",
        "락커포함", "라커포함", "사물함포함", "운동복포함", "수건포함",
    ),
}


@dataclass(frozen=True)
class ConditionCandidate:
    condition: str   # SPECIAL_CONDITIONS 의 필드명
    quote: str       # 원문 인용(해당 줄·문장 그대로)
    page: int        # 쪽 번호


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _segments(text: str) -> list[str]:
    """줄 단위로 나누고, 한 줄이 길면 문장 부호에서 한 번 더 나눈다."""
    out: list[str] = []
    for line in text.splitlines():
        for seg in re.split(r"(?<=[.。!?])\s+", line.strip()):
            if seg:
                out.append(seg)
    return out


def find_special_condition_candidates(pages: Iterable[tuple[int, str]]) -> list[ConditionCandidate]:
    """(쪽 번호, 텍스트) 목록에서 조건 후보를 찾는다. 같은 (조건, 쪽, 인용)은 한 번만 낸다. 순서는 쪽→문장 순."""
    found: list[ConditionCandidate] = []
    seen: set[tuple[str, int, str]] = set()
    for page, text in pages:
        for seg in _segments(text):
            squashed = _squash(seg).casefold()
            for condition, keywords in CONDITION_KEYWORDS.items():
                if any(k.casefold() in squashed for k in keywords) and (condition, page, seg) not in seen:
                    seen.add((condition, page, seg))
                    found.append(ConditionCandidate(condition, seg, page))
    return found
