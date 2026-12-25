"""증빙 추적 필드 (명세 5.1). 모든 추출값은 Field 구조를 가진다."""
from enum import StrEnum
from typing import Generic, TypeVar

from pydantic import BaseModel, Field as PField

T = TypeVar("T")


class FieldStatus(StrEnum):
    CONFIRMED = "confirmed"
    CONFLICT = "conflict"
    MISSING = "missing"
    USER_STATED = "user_stated"


class Evidence(BaseModel):
    doc_id: str
    page: int = PField(ge=1)
    bbox: tuple[float, float, float, float] | None = None  # x0, y0, x1, y1
    quote: str  # OCR 원문에 실제로 존재해야 함 (verify 단계에서 코드가 검사)
    # 이 값이 그 항목의 값이라고 본 근거. None 이면 코드의 낱말 단서 표, 'model_label' 이면 모델이 읽은 항목 이름을 코드가 확인한 것
    basis: str | None = None


class Field(BaseModel, Generic[T]):
    value: T | None = None
    status: FieldStatus = FieldStatus.MISSING
    evidence: list[Evidence] = PField(default_factory=list)
    confidence: float | None = PField(default=None, ge=0, le=1)
    updated_by: str = "system"  # system | user | vlm

    @classmethod
    def missing(cls) -> "Field[T]":
        return cls()
