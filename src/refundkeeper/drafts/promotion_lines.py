"""초안에 싣는 '가입 혜택' 줄. render 와 validate 가 같은 형식을 쓴다(검증은 case 에서 다시 만든 줄과 초안을 비교한다).

- 증빙으로 확정(인용 위치 표시)됐거나 사용자가 알려 준 혜택만 싣는다. 사용자 진술은 '증빙 없음'으로 밝힌다.
- 문서에 적힌 문구 원문(label)은 싣지 않는다(자유 텍스트가 초안에 섞이지 않게 한다).
- 변형 금액(promotion_variants)은 싣지 않는다. 어느 해석이 맞는지 정하지 않았기 때문이다.
- 혜택의 법적 효력이나 환급액에 미치는 영향은 쓰지 않는다. 사업자에게 산정 근거를 요청하는 문장만 둔다.
"""
from refundkeeper.drafts.refs import evidence_refs
from refundkeeper.schemas.case import Case
from refundkeeper.schemas.field import FieldStatus
from refundkeeper.schemas.promotion import PromotionType as T

LABEL = "가입 혜택"
REQUEST = ("가입 시 혜택(서비스 기간·사은품·페이백 등)이 환급 금액 산정에 어떻게 반영되었는지도 "
           "항목별 산식과 근거 조항으로 알려주시기 바랍니다.")
_NAMES = {T.SERVICE_PERIOD: "서비스 기간", T.LIST_PRICE_DISCOUNT: "정상가 대비 할인", T.FREE_SERVICE: "무료 서비스",
          T.GIFT: "사은품", T.PAYBACK: "페이백·캐시백", T.NONREFUNDABLE_CLAUSE: "계약서의 '환불 불가' 취지 문구"}


ONE_YEAR_MARK = "이용기간이 1년 이상"   # applicability 의 TERM_ONE_YEAR_OR_MORE 사유 문구의 시작(엔진 출력을 바꾸지 않으려고 문구로 식별)


def one_year_lines(result, has_promotions: bool) -> list[str]:
    """가입 혜택이 있는 1년 이상 계약에 금액을 내지 않은 이유와 사업자에게 요청할 내용. 금액·법적 결론은 쓰지 않는다.
    혜택이 없는 사건의 초안은 기존과 같게 둔다."""
    if not has_promotions or result.status == "OK" or not any(ONE_YEAR_MARK in m for m in result.missing_facts):
        return []
    return ["- 이용기간이 1년 이상이라 별표 적용 여부가 확인되기 전에는 환급 금액을 계산하지 않았습니다.",
            "- 사업자에게 계약 기간과 서비스 기간의 구분, 환급 금액 산정 방식을 서면으로 요청합니다."]


def promotion_fact_lines(case: Case) -> list[str]:
    lines = []
    for p in case.promotions:
        if p.status is FieldStatus.CONFIRMED and p.evidence:
            source = evidence_refs(case, p.evidence)
        elif p.status is FieldStatus.USER_STATED:
            source = "사용자 진술, 증빙 없음"
        else:
            continue                                   # 확정되지 않은 후보는 싣지 않는다
        parts = []
        if p.months:
            parts.append(f"{p.months}개월")
        if p.days:
            parts.append(f"{p.days}일")
        if p.sessions:
            parts.append(f"{p.sessions}회")
        if p.percent is not None:
            parts.append(f"{p.percent.normalize():f}%")
        if p.amount is not None:
            parts.append(f"{p.amount:,}원")
        detail = f" {' '.join(parts)}" if parts else ""
        lines.append(f"- {LABEL} {_NAMES[p.type]}{detail} ({source})")
    return lines
