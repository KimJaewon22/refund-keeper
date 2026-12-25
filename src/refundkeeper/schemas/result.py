"""규칙 결과. 결과에는 항상 규칙 ID와 버전을 포함한다 (명세 5.2)."""
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field as PField


class ResultKind(StrEnum):
    OFFICIAL_APPLICABLE = "official_applicable"  # 적용 요건 모두 확인된 공식 기준 계산값
    ASSUMPTION_BASED = "assumption_based"        # 현재 가정으로 계산한 금액(증빙 없는 입력 포함). 공식 값이 아니다
    CONTRACT_LITERAL = "contract_literal"        # 계약서 문구 그대로 적용한 참고값
    VENDOR_STATED = "vendor_stated"              # 사업자가 안내한 금액
    REFERENCE_ONLY = "reference_only"            # 확정·시행 전 기준, 참고 화면에만 표시


class Applicability(StrEnum):
    APPLICABLE = "APPLICABLE"
    NEEDS_CONFIRMATION = "NEEDS_CONFIRMATION"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class Reason(BaseModel):
    code: str   # 테스트·화면 분기용 안정 코드
    message: str
    resolvable: bool = True  # 사용자의 행동(증빙 추가·확인·입력)으로 상태가 바뀔 수 있는가
    unblock: str = ""        # "무엇이 바뀌면 다시 계산할 수 있는가"


class ApplicabilityResult(BaseModel):
    status: Applicability
    reasons: list[Reason] = PField(default_factory=list)   # 결과를 막는 사유
    notes: list[Reason] = PField(default_factory=list)     # 막지 않는 결과 옆 주석
    contract_literal: bool = False  # 계약서가 환급 산식을 명시: 약정 존재 분기(계약서 문구 적용값은 M4)
    reference_only: bool = False  # 요가·필라테스 등: 공식 값 없이 참고 모드로만 처리

    def codes(self) -> set[str]:
        return {r.code for r in self.reasons}

    def has_terminal_reason(self) -> bool:
        """사용자가 풀 수 없는 사유가 하나라도 있는가(있으면 질문하지 않고 결과로 종료)."""
        return any(not r.resolvable for r in self.reasons)

    def unblock_conditions(self) -> list[str]:
        return [r.unblock for r in self.reasons if r.unblock]


class RuleResult(BaseModel):
    rule_id: str
    rule_version: str
    kind: ResultKind
    clause: str | None = None                 # 가목 | 나목
    amount_exact: Decimal | None = None       # 원 미만 처리 전 (Decimal 전체 정밀도)
    amount_rounded: Decimal | None = None     # ROUNDING_MODE 적용 후
    rounding_note: str = ""                   # 화면 표시용: 법정 값 아님을 명시
    formula: str = ""                         # 사람이 읽는 산식
    inputs: dict[str, str] = PField(default_factory=dict)
    missing_facts: list[str] = PField(default_factory=list)  # 확정 불가 시 부족한 사실
    status: str = "OK"                        # OK | NEEDS_CONFIRMATION
    notes: list[str] = PField(default_factory=list)
    recompute_conditions: list[str] = PField(default_factory=list)  # 무엇이 바뀌면 다시 계산 가능한지
    date_basis: str | None = None             # 반환사유 발생일 기준: requested_at | arrived_at (법적 기준은 미정)
    date_basis_variants: dict[str, Decimal] = PField(default_factory=dict)  # 날짜 기준별 amount_exact
    assumed_inputs: list[str] = PField(default_factory=list)  # 증빙 없이 사용자가 진술한 입력 필드(확정치와 구분)
    day_count_policy: str | None = None       # 적용된 일수 계산 정책
    day_count_source: str | None = None       # setting | contract
    policy_variants: dict[str, Decimal] = PField(default_factory=dict)  # 정책별 amount_exact
    # 가입 프로모션 변형: 공식 금액은 그대로 두고 입력 하나만 바꾼 값(서비스 기간 분모, 페이백 차감 등).
    # 어느 쪽이 맞는지는 정하지 않았다(TODO: 법령 해석 필요). 변형끼리 조합하지 않는다.
    promotion_variants: dict[str, Decimal] = PField(default_factory=dict)
    # 확정·시행 전 기준(reference_only)의 참고 금액. amount_* 와 섞지 않는다: 초안·사업자 안내액 비교·후속 답변은
    # amount_* 만 읽으므로, 이 필드의 금액은 화면의 참고 표시에만 쓰이고 사업자에게 보내는 문구로 흘러가지 않는다.
    reference_amount_exact: Decimal | None = None
    reference_amount_rounded: Decimal | None = None
    reference_basis: str = ""                 # 참고 금액의 출처·한계 문구(화면 표시용)
