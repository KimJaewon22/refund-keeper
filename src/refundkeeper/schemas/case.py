"""사건 스키마. 금액은 float 금지, Decimal 사용."""
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field as PField

from .field import Evidence, Field
from .promotion import Promotion


class ArrivalGrade(StrEnum):
    """해지 도달 증빙 등급. 어느 등급이 법적으로 충분한지는 정하지 않았다(TODO)."""
    BUSINESS_ACK = "business_ack"          # 사업자가 접수·수신을 확인한 답변
    MESSAGE_RECORD = "message_record"      # 문자·카톡 등 전송 기록
    REGISTERED_MAIL = "registered_mail"    # 내용증명 등 도달 증명 우편
    USER_STATEMENT = "user_statement"      # 사용자 진술뿐(증빙 없음) → 가정 입력


class DeductionItem(BaseModel):
    label: str
    amount: Decimal
    evidence: Evidence | None = None


class Document(BaseModel):
    doc_id: str
    kind: str  # contract | receipt | termination_notice | seller_reply | other
    masked: bool = False


class Case(BaseModel):
    case_id: str
    version: int = 1
    documents: list[Document] = PField(default_factory=list)
    # 아래는 각각 별도 필드 (명세 5.1)
    paid_amount: Field[Decimal] = PField(default_factory=Field)       # 결제액(실제 낸 금액)
    list_price: Field[Decimal] = PField(default_factory=Field)        # 정상가
    discounted_price: Field[Decimal] = PField(default_factory=Field)  # 할인가
    contract_start: Field[date] = PField(default_factory=Field)
    first_visit: Field[date] = PField(default_factory=Field)          # 이용개시일 판단용
    contract_days: Field[int] = PField(default_factory=Field)         # 기간제 총 이용일수
    contract_sessions: Field[int] = PField(default_factory=Field)     # 횟수제 총 횟수
    contract_end: Field[date] = PField(default_factory=Field)         # 이용(유효)기간 마지막날
    used_sessions: Field[int] = PField(default_factory=Field)         # 횟수제 이용한 횟수
    termination_requested_at: Field[datetime] = PField(default_factory=Field)  # 해지 요청 시각
    termination_arrived_at: Field[datetime] = PField(default_factory=Field)    # 해지 도달 시각
    arrival_grades: list[ArrivalGrade] = PField(default_factory=list)          # 도달 증빙 등급(여러 개 가능)
    termination_proof: Field[str] = PField(default_factory=Field)     # 해지 전달 수단 설명(자유 텍스트)
    seller_deductions: Field[Decimal] = PField(default_factory=Field) # 사업자 공제 항목 합계
    vendor_refund_amount: Field[Decimal] = PField(default_factory=Field)   # 사업자가 안내한 환급액
    vendor_formula_text: Field[str] = PField(default_factory=Field)       # 사업자가 명시한 산식 문구
    contract_refund_text: Field[str] = PField(default_factory=Field)     # 계약서에 명시된 반환 조항 원문
    vendor_deduction_items: list[DeductionItem] = PField(default_factory=list)
    # 가입 프로모션. 비어 있으면 기존 계산 경로와 결과가 그대로여야 한다(tests/test_promotion_invariance.py).
    promotions: list[Promotion] = PField(default_factory=list)
