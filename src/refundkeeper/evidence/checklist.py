"""증빙 체크리스트: 사건 상태에서 코드 규칙으로 계산한다(모델 호출 없음).

- 상태: secured(확보) | missing(부족) | not_applicable(해당 없음).
- "확보"는 해당 종류의 문서가 있거나 관련 필드가 증빙으로 확인(CONFIRMED)된 경우다.
  사용자 진술뿐(USER_STATED)인 값은 확보로 보지 않는다.
- 대체 증빙은 아래 규칙 표에 적힌 안내일 뿐이며, 어떤 증빙이 법적으로 충분한지는 정하지 않는다.
  TODO(확인 필요): 대체 증빙의 효력은 검토자 확인 전이다. 해지 도달 증빙 등급은 legal-open-items.md 5항.
"""
from typing import Literal

from pydantic import BaseModel, Field

from refundkeeper.graph.nodes import PeriodType, period_type_of
from refundkeeper.graph.state import Snapshot
from refundkeeper.schemas.case import Case
from refundkeeper.schemas.field import FieldStatus

Status = Literal["secured", "missing", "not_applicable"]

# 문서 종류 별칭(시연 데이터는 notice, 스키마는 termination_notice).
DOC_KINDS = {
    "contract": {"contract"},
    "payment": {"receipt"},
    "termination_request": {"termination_notice", "notice", "message_capture", "registered_mail"},
    "seller_reply": {"seller_reply"},
    "attendance": {"visit_log"},
}
# 항목별로 증빙 확인에 쓰는 필드.
RELATED_FIELDS = {
    "contract": ["contract_start", "contract_days", "contract_sessions", "contract_refund_text"],
    "payment": ["paid_amount"],
    "termination_request": ["termination_requested_at"],
    "seller_reply": ["vendor_refund_amount", "vendor_formula_text"],
    "attendance": ["used_sessions", "first_visit"],
}
LABELS = {
    "contract": "계약서", "payment": "결제 증빙", "termination_request": "해지 요청 기록",
    "seller_reply": "사업자 답변", "attendance": "출석 기록",
}
# 코드 규칙 표: 부족할 때 안내하는 대체 증빙.
ALTERNATIVES = {
    "contract": ["회원권 신청서·이용약관 화면 캡처", "가입 때 받은 안내 문자·이메일"],
    "payment": ["카드 승인 문자", "계좌이체 내역", "카드사 앱 결제 내역 캡처"],
    "termination_request": ["문자·카카오톡 해지 요청 전송 화면", "이메일 발송 내역", "내용증명 접수증"],
    "seller_reply": ["답변 문자·카카오톡 캡처", "답변 이메일"],
    "attendance": ["출입 기록 앱 화면", "예약·출석 내역 캡처"],
}




class ChecklistItem(BaseModel):
    key: str
    label: str
    status: Status
    required: bool                                   # 이 사건의 계산에 필수인가
    fields: list[str] = Field(default_factory=list)  # 확인에 쓴 필드
    doc_ids: list[str] = Field(default_factory=list)
    note: str = ""
    alternatives: list[str] = Field(default_factory=list)


class Checklist(BaseModel):
    items: list[ChecklistItem] = Field(default_factory=list)

    @property
    def missing_required(self) -> list[str]:
        return [i.key for i in self.items if i.required and i.status == "missing"]


def _fields_of(case: Case, names: list[str], status: FieldStatus) -> list[str]:
    return [n for n in names if getattr(case, n).status is status]


def build_checklist(case: Case, period: PeriodType | None, industry=None) -> Checklist:
    items: list[ChecklistItem] = []
    for key in DOC_KINDS:
        docs = [d.doc_id for d in case.documents if d.kind in DOC_KINDS[key]]
        confirmed = _fields_of(case, RELATED_FIELDS[key], FieldStatus.CONFIRMED)
        stated = _fields_of(case, RELATED_FIELDS[key], FieldStatus.USER_STATED)
        required = key in ("contract", "payment", "termination_request")
        note = ""
        if key == "attendance":
            required = period is PeriodType.SESSIONS
            if period is PeriodType.TERM and not docs and not confirmed:
                # 기간제 환급 계산은 출석 기록을 필수 입력으로 쓰지 않는다(REQUIRED_BY_PERIOD).
                items.append(ChecklistItem(key=key, label=LABELS[key], status="not_applicable", required=False,
                                           note="기간제는 환급 계산에 출석 기록이 필수가 아닙니다. 이용개시일 판단에는 참고할 수 있습니다."))
                continue
        if key == "seller_reply":
            note = "사업자 답변이 아직 없으면 비워 두어도 계산에는 영향이 없습니다."
        if docs or confirmed:
            items.append(ChecklistItem(key=key, label=LABELS[key], status="secured", required=required,
                                       fields=confirmed, doc_ids=docs))
            continue
        if stated:
            note = "직접 입력한 값뿐이라 증빙으로 확인되지 않았습니다. " + note
        items.append(ChecklistItem(key=key, label=LABELS[key], status="missing", required=required, fields=stated,
                                   note=note.strip(), alternatives=list(ALTERNATIVES[key])))
    return Checklist(items=items)


def snapshot_checklist(snapshot: Snapshot) -> Checklist:
    return build_checklist(snapshot.case, period_type_of(snapshot.case, snapshot.user_facts),
                           industry=snapshot.user_facts.industry)
