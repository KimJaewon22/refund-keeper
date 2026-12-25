"""초안에 싣는 근거 위치·적용 기준 표기. render 와 validate 가 같은 형식을 쓴다(검증은 같은 함수로 다시 만든 줄과 비교한다).

사용자에게 보이는 문서에는 내부 문서 id(receipt, 폴더명)나 규칙 id(gym_annex3_2)를 싣지 않는다.
"""
from refundkeeper.schemas.case import Case

DOC_LABELS = {"contract": "계약서", "receipt": "결제 영수증", "termination_notice": "해지 요청 자료",
              "seller_reply": "사업자 답변", "message_capture": "전송 기록", "registered_mail": "내용증명 등 우편 서류"}
RULE_LABELS = {
    "gym_annex3_2": "체육시설법 시행령 별표 3의2",
    "hagwon_decree_annex4": "학원법 시행령 별표 4",
    "hagwon_decree": "학원법 시행령 제18조",
}


def evidence_refs(case: Case, evidence) -> str:
    """'결제 영수증 1쪽' 처럼 사람이 읽는 근거 위치. 같은 종류 문서가 여럿이면 올린 순서 번호를 붙인다."""
    docs = list(case.documents)
    parts = []
    for e in evidence:
        doc = next((d for d in docs if d.doc_id == e.doc_id), None)
        label = DOC_LABELS.get(doc.kind, "증빙 자료") if doc else "증빙 자료"
        same = [d for d in docs if doc and d.kind == doc.kind]
        if doc and len(same) > 1:
            label = f"{label} {same.index(doc) + 1}"
        parts.append(f"{label} {e.page}쪽")
    return ", ".join(parts)


def rule_ref(result) -> str:
    """적용 기준 이름과 기준 버전. 알 수 없는 id 는 내부 이름을 보이지 않고 '적용 기준'으로 쓴다."""
    return f"{RULE_LABELS.get(result.rule_id, '적용 기준')}, 기준 버전 {result.rule_version}"
