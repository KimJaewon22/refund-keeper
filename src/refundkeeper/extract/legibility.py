"""OCR 이 글자를 거의 읽지 못한 쪽 판별(코드 기반). 흐린·어두운·잘린 이미지에서 빈 결과가 조용히 다음 단계로 넘어가지 않게 한다.

기준은 '의미 있는 글자 수'(한글·영문·숫자, 마스킹 표시 제외)가 최소치 미만인지뿐이다.
TODO: 해상도·문서 영역 비율·문서 종류별 필수 단서(금액·날짜)는 촬영본 평가가 있어야 기준을 정할 수 있다.
"""
import re

from refundkeeper.extract.masking import MASK_TOKEN

MIN_READABLE_CHARS = 10   # 영수증 한 쪽도 이보다는 많다. 실제 촬영본 평가 전의 보수적 임시값.
_MEANINGFUL = re.compile(r"[0-9A-Za-z가-힣]")

UNREADABLE_MESSAGE = ("글자를 충분히 읽지 못한 쪽이 있습니다({pages}쪽). 문서 전체가 보이도록 밝은 곳에서 다시 촬영해 주세요. "
                      "이 이미지로는 환급액을 계산하지 않습니다.")


def readable_chars(text: str) -> int:
    return len(_MEANINGFUL.findall(text.replace(MASK_TOKEN, "")))


def is_unreadable(text: str) -> bool:
    return readable_chars(text) < MIN_READABLE_CHARS


def unreadable_message(pages: list[int]) -> str:
    return UNREADABLE_MESSAGE.format(pages=", ".join(str(p) for p in pages))
