"""사용자에게 보이는 금액과 조사 표기. 내부 계산값(Decimal)은 바꾸지 않는다."""
from decimal import Decimal

from refundkeeper.config import Settings


def whole_won(value, rounding: str | None = None) -> Decimal:
    """설정의 원 미만 처리 방식을 적용한 정수 금액."""
    return Decimal(str(value)).quantize(Decimal("1"), rounding=rounding or Settings().rounding())


def won(value, rounding: str | None = None) -> str:
    return f"{whole_won(value, rounding):,}원"


_DIGITS_WITH_FINAL = "013678"   # 영·일·삼·육·칠·팔


def josa(word: str, with_final: str, without_final: str) -> str:
    """받침에 맞는 조사를 붙인다. 괄호나 따옴표는 건너뛰고 마지막 글자를 본다."""
    for char in reversed(word):
        if "가" <= char <= "힣":
            return word + (with_final if (ord(char) - ord("가")) % 28 else without_final)
        if char.isdigit():
            return word + (with_final if char in _DIGITS_WITH_FINAL else without_final)
    return word + without_final
