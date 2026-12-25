from enum import StrEnum

from pydantic import BaseModel, Field


class DraftKind(StrEnum):
    SELLER_REQUEST = "seller_request"      # 판매자 요청문
    CONSULT_SUMMARY_1372 = "consult_1372"  # 1372 상담용 사건 요약
    CERTIFIED_MAIL = "certified_mail"      # 내용증명 문안(선택)
    KCA_RELIEF_PREP = "kca_relief_prep"    # 한국소비자원 온라인 피해구제 준비 자료(상담 안내를 받은 사건에 한해)


DRAFT_LABELS = {
    DraftKind.SELLER_REQUEST: "판매자 요청문",
    DraftKind.CONSULT_SUMMARY_1372: "1372 상담용 사건 요약",
    DraftKind.CERTIFIED_MAIL: "내용증명 문안(선택)",
    DraftKind.KCA_RELIEF_PREP: "한국소비자원 피해구제 준비 자료",
}
# 기본 문서. 나머지는 사용자의 선택(내용증명) 또는 상담 안내 확인(피해구제 준비 자료)이 있을 때만 만든다.
DEFAULT_DRAFT_KINDS = frozenset({DraftKind.SELLER_REQUEST, DraftKind.CONSULT_SUMMARY_1372})


def expected_draft_kinds(*, certified_mail: bool = False, consultation_guided: bool = False) -> frozenset[DraftKind]:
    kinds = set(DEFAULT_DRAFT_KINDS)
    if certified_mail:
        kinds.add(DraftKind.CERTIFIED_MAIL)
    if consultation_guided:
        kinds.add(DraftKind.KCA_RELIEF_PREP)
    return frozenset(kinds)


class Draft(BaseModel):
    kind: DraftKind
    case_id: str
    case_version: int
    body: str
    ai_disclosure: bool = True  # AI 사용 고지 표시


class DraftFinding(BaseModel):
    code: str
    message: str
    kind: DraftKind | None = None


class DraftReview(BaseModel):
    findings: list[DraftFinding] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.findings
