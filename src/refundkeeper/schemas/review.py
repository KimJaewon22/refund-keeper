"""반환 약정 부재 확인 (refund_terms_absent).

값이 True 가 되려면 세 가지가 모두 필요하다.
  (a) 사용자가 계약서·약관 전 페이지를 제출 (검토한 페이지 목록이 선언한 전체 쪽수를 모두 덮음)
  (b) 추출기가 반환사유·반환금액 관련 조항을 찾지 못함
  (c) 사용자가 그 사실을 확인
어느 하나라도 빠지면 True 가 될 수 없다. 계약서 미제출이나 일부 페이지 제출을 "약정 없음"으로 보지 않는다.
"""
from typing import Literal

from pydantic import BaseModel, Field

# 발견된 반환 관련 조항의 종류 (추출기/사용자가 지정, 미지정이면 None)
#   refund_formula        : 계약서가 환급 산식(반환금액 계산 방법)을 명시 → 약정 존재 분기(contract_literal)
#   day_count_method_only : 일수 계산 방식만 명시 → NEEDS_CONFIRMATION
ClauseKind = Literal["refund_formula", "day_count_method_only"]


class ContractDocumentReview(BaseModel):
    reviewed_pages: list[int] = Field(default_factory=list)
    declared_total_pages: int | None = Field(default=None, ge=1)    # 문서의 쪽 표기(OCR)에서 읽은 전체 쪽수
    user_declared_total_pages: int | None = Field(default=None, ge=1)   # 사용자가 알린 전체 쪽수(두 출처를 따로 보관)
    extractor_found_refund_clause: bool | None = None
    # 쪽 표기 자체의 문제: conflict(총 쪽수가 서로 다름) | order_mismatch(표기의 쪽 번호가 올린 순서와 다름). 사용자 입력으로 덮지 않는다.
    page_mark_problem: Literal["conflict", "order_mismatch"] | None = None

    def page_count_conflict(self) -> bool:
        """쪽 표기가 스스로 어긋나거나(충돌·순서 불일치), 문서 표기와 사용자 입력이 서로 다르면 True. 어느 쪽도 우선하지 않고 보류한다."""
        if self.page_mark_problem is not None:
            return True
        return (self.declared_total_pages is not None and self.user_declared_total_pages is not None
                and self.declared_total_pages != self.user_declared_total_pages)

    def effective_total_pages(self) -> int | None:
        if self.page_count_conflict():
            return None
        return self.declared_total_pages or self.user_declared_total_pages

    def covers_all_pages(self) -> bool:
        """제출한 쪽이 1..전체 쪽수와 정확히 같아야 한다(빠진 쪽·범위 밖 쪽·중복 쪽이 있으면 False)."""
        total = self.effective_total_pages()
        if not total:
            return False
        return len(self.reviewed_pages) == len(set(self.reviewed_pages)) \
            and set(self.reviewed_pages) == set(range(1, total + 1))


class RefundTermsReview(ContractDocumentReview):
    user_declares_all_pages_submitted: bool = False             # (a)의 사용자 선언
    user_confirmed_absent: bool = False                         # (c)
    user_confirmed_present: bool = False                        # 계약서에 조항이 있음을 직접 확인한 진술
    found_clause_kind: ClauseKind | None = None                 # 조항이 발견된 경우 그 종류
    documents: dict[str, ContractDocumentReview] = Field(default_factory=dict)

    def page_count_conflict(self) -> bool:
        """문서가 여럿이면 문서 중 하나라도 표기와 입력이 다를 때 True."""
        if self.documents:
            return any(document.page_count_conflict() for document in self.documents.values())
        return super().page_count_conflict()

    def all_pages_reviewed(self) -> bool:
        if not self.user_declares_all_pages_submitted:
            return False
        if self.documents:
            return all(document.covers_all_pages() for document in self.documents.values())
        return self.covers_all_pages()

    @property
    def refund_terms_absent(self) -> bool | None:
        """True: (a)(b)(c) 모두 충족. False: 반환 조항 발견. None: 아직 알 수 없음."""
        if self.extractor_found_refund_clause is True or self.user_confirmed_present:
            return False
        if self.all_pages_reviewed() and self.extractor_found_refund_clause is False \
                and self.user_confirmed_absent:
            return True
        return None
