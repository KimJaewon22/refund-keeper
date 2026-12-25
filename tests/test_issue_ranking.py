"""쟁점 순위 규칙. 질문은 이 테스트를 위해 새로 쓴 것이다(공개 상담 제목을 옮기지 않는다)."""
import pytest

from refundkeeper.assistant.retrieval import corpus, issue_ranking, retrieve
from refundkeeper.rules.registry import get_registry


def _version(industry):
    return get_registry().latest("hagwon_decree_annex4" if industry == "academy" else "gym_annex3_2").version


def _top(question, industry):
    hits = corpus(_version(industry), industry)
    order = issue_ranking(question, hits)
    return hits[order[0]].source_id if order else None


@pytest.mark.parametrize("industry, question, expected", [
    ("gym", "다니던 헬스장이 폐업한다는데 남은 이용료는요", "gym_annex3_2:na"),
    ("gym", "헬스장 그만두려니 위약금을 내라고 해요", "gym_annex3_2:ga"),
    ("gym", "할부로 결제했는데 남은 할부금 지급을 거절하고 싶어요", "installment_transactions_act:art16"),
    ("gym", "환불을 며칠 안에 해 줘야 하나요", "sports_facility_decree:art21-3"),
    ("academy", "학원을 중간에 그만두면 수강료 환불이 되나요", "hagwon_decree_annex4:item3-ga"),
    ("academy", "학원 환급은 며칠 안에 해 줘야 하나요", "hagwon_decree:art18"),
    ("academy", "학원이 폐강했다고 통보했어요", "hagwon_decree_annex4:item2"),
])
def test_issue_puts_the_industry_standard_first(industry, question, expected):
    assert _top(question, industry) == expected
    assert retrieve(question, _version(industry), industry=industry)[0].source_id == expected


@pytest.mark.parametrize("industry, question", [
    ("gym", "헬스장에서 운동하다 다쳤는데 환불이랑 치료비를 받을 수 있나요"),
    ("gym", "헬스장 사물함에 둔 물건을 분실했는데 환불해 주나요"),
    ("academy", "학원 계단에서 부상을 당해 해지하고 싶어요"),
    ("academy", "운전면허 학원 수강료 환불"),
])
def test_questions_outside_registered_law_get_no_issue_ranking(industry, question):
    assert issue_ranking(question, corpus(_version(industry), industry)) == []


def test_academy_decree_is_not_offered_to_gym_cases():
    assert "hagwon_decree:art18" not in {h.source_id for h in corpus(_version("gym"), "gym")}
