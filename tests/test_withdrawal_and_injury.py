"""할부 청약 철회(7일)와 다침·치료비 질문. 질문은 이 테스트를 위해 새로 쓴 것이다."""
import pytest

from eval.agent_eval import FakeCli, pt_snapshot
from refundkeeper.assistant import rag
from refundkeeper.assistant.grounded import FOCUSES, question_cues
from refundkeeper.assistant.retrieval import corpus, is_injury, related, retrieve
from refundkeeper.assistant.supervisor import INJURY_NOTE, Supervisor, case_tasks
from refundkeeper.config import Settings
from refundkeeper.rules.registry import get_registry

ART8, ART9, DEC6 = ("installment_transactions_act:art8", "installment_transactions_act:art9",
                    "installment_transactions_decree:art6")
ART16, DEC11 = "installment_transactions_act:art16", "installment_transactions_decree:art11"


def _version(industry):
    return get_registry().latest("hagwon_decree_annex4" if industry == "academy" else "gym_annex3_2").version


@pytest.mark.parametrize("industry", ["gym", "academy"])
@pytest.mark.parametrize("question", [
    "할부로 결제했는데 7일 안에 취소할 수 있나요",
    "카드 할부 계약을 일주일 안에 해지하고 싶어요",
    "할부 청약 철회는 어떻게 해요",
])
def test_withdrawal_questions_find_article_8_with_exceptions(industry, question):
    top = [h.source_id for h in retrieve(question, _version(industry), industry=industry)[:3]]
    assert set(top) == {ART8, DEC6, ART9}   # 답의 순서는 with_requirements 가 정한다
    assert {h.source_id for h in related(question, _version(industry), industry=industry)} == set(top)


@pytest.mark.parametrize("question", [
    "헬스장이 폐업했는데 남은 할부금은 어떻게 해요",
    "카드 할부로 긁었는데 남은 할부금 안 내도 되나요?",
    "할부로 샀는데 17일째 해지했어요, 지급 거절 되나요",
    "할부 항변권을 7일 안에 써야 하나요 취소했어요",
])
def test_remaining_installment_questions_still_find_article_16(question):
    assert retrieve(question, _version("gym"))[0].source_id == ART16


def test_withdrawal_and_defense_requirements_are_not_mixed():
    hits = {h.source_id: h for h in corpus(_version("gym"))}
    chosen = rag.with_requirements([(hits[ART8], rag.sentences(hits[ART8])[0])], _version("gym"), "gym")
    text = rag.quote_block(chosen)
    assert {h.source_id for h, _ in chosen} == {ART8, ART9, DEC6}
    assert "7일" in text and "② 소비자는 다음 각 호" in text and "할부가격이 10만원 미만" in text
    defense = rag.with_requirements([(hits[ART16], rag.sentences(hits[ART16])[0])], _version("gym"), "gym")
    assert {h.source_id for h, _ in defense} == {ART16, DEC11}


def test_each_article_links_to_itself():
    hits = {h.source_id: h.source_url for h in corpus(_version("gym"))}
    assert hits[ART8].endswith("/제8조") and hits[ART9].endswith("/제9조") and hits[ART16].endswith("/제16조")


def test_seven_days_is_the_only_number_in_cues():
    cues = question_cues("할부로 37일 전에 결제하고 7일 안에 취소, 계좌 123-456-789012")
    assert "7일" in cues and not any(ch.isdigit() for cue in cues if cue != "7일" for ch in cue)
    assert "7일" not in question_cues("37일째 해지했어요")


@pytest.mark.parametrize("question", [
    "운동하다 다쳤는데 치료비를 받을 수 있나요?", "기구에 찔려 병원에 갔어요 배상되나요", "아이가 학원에서 다쳤어요",
])
@pytest.mark.parametrize("industry", ["gym", "academy"])
def test_injury_questions_end_with_1372_without_models_or_articles(industry, question):
    assert is_injury(question)
    assert retrieve(question, _version(industry), industry=industry) == []
    assert related(question, _version(industry), industry=industry) == []
    reply = Supervisor(Settings(cli_enabled=True)).ask_law(question, industry=industry, model_consent=True)
    assert reply.action == "abstain" and reply.model_calls == 0
    assert "1372" in reply.answers[0].detail and not reply.answers[0].sources


@pytest.mark.parametrize("question", ["해지한다 치면 위약금이 얼마예요", "폐업하면 환불은요"])
def test_injury_words_do_not_catch_ordinary_questions(question):
    assert not is_injury(question)


@pytest.mark.parametrize("question, industry, first", [
    ("허리를 다쳐서 더 못 다니는데 환불되나요?", "gym", "gym_annex3_2:ga"),
    ("병원 진단서 있으면 위약금 안 내도 되나요?", "gym", "gym_annex3_2:ga"),
    ("기구에 찔려 병원에 갔어요 환불되나요", "gym", "gym_annex3_2:ga"),
    ("아이가 학원에서 다쳐서 그만둬요", "academy", "hagwon_decree_annex4:item3-ga"),
])
def test_refund_because_of_injury_uses_refund_rules_with_a_note(question, industry, first):
    assert not is_injury(question)
    assert retrieve(question, _version(industry), industry=industry)[0].source_id == first
    reply = Supervisor(Settings(cli_enabled=False)).ask_law(question, industry=industry, model_consent=False)
    assert reply.answers[0].sources[0].source_id == first and "1372" in reply.answers[0].detail


@pytest.mark.parametrize("question, worker", [
    ("왜 122,000원이에요?", "vendor"), ("왜 금액이 달라요?", "vendor"), ("이 금액은 어떻게 나온 거예요?", "vendor"),
    ("사업자한테 뭐라고 물어봐요?", "drafts"), ("헬스장에 어떻게 말해요?", "drafts"),
])
def test_core_case_questions_go_to_the_right_worker_without_a_model(question, worker):
    tasks = case_tasks(question)
    assert [task.worker for task in tasks] == [worker]
    assert all(set(task.focus) <= FOCUSES[task.worker].keys() for task in tasks)


@pytest.mark.parametrize("question", [
    "위약금이 왜 30,000원이에요?", "환불은 며칠 안에 해줘야 해요?", "법령 근거를 어떻게 확인해요?",
    "폐업하면 어떻게 요청해야 환불되나요", "카드사에 서면을 어떻게 보내요", "내용증명은 어떻게 보내요?",
])
def test_other_questions_are_still_classified(question):
    assert case_tasks(question) == []


def test_question_about_our_own_amount_goes_to_the_calculation():
    assert case_tasks("왜 146,667원이에요?", 146667)[0].worker == "rules"
    assert case_tasks("왜 122,000원이에요?", 146667)[0].worker == "vendor"


@pytest.mark.parametrize("question", ["ㅎㅇ", "??", "ㅠㅠ"])
def test_input_without_words_gets_help_not_1372(question):
    reply = Supervisor(Settings(cli_enabled=False)).ask_law(question, industry="gym", model_consent=False)
    assert reply.action == "answer" and not reply.answers and reply.message


@pytest.mark.parametrize("found", [True, False])
def test_injury_refund_question_with_models_on_skips_routing(tmp_path, found):
    """모델을 켠 경로. 분류 모델이 되묻기를 골라도 환급 기준이 나와야 하고, 근거 판정은 건너뛰지 않는다."""
    def judge(data):
        ids = list(data["sentences"])[:1] if found else []
        return {"sufficient": found, "sentence_ids": ids, "next_terms": []}

    cli = FakeCli(routing=lambda _: {"decision": "clarify", "tasks": []}, judge=judge)
    reply = Supervisor(Settings(cli_enabled=True), cli).answer("허리를 다쳐서 더 못 다니는데 환불되나요?", pt_snapshot(tmp_path))
    assert "routing" not in cli.kinds() and "judge" in cli.kinds()
    rules = next(answer for answer in reply.answers if answer.worker == "rules")
    assert "1372" in rules.detail
    if found:
        assert "gym_annex3_2:ga" in [hit.source_id for hit in rules.sources] and INJURY_NOTE in rules.detail
    else:
        assert reply.action == "abstain"


def test_injury_question_that_also_asks_for_a_draft_keeps_both(tmp_path):
    cli = FakeCli(judge=lambda data: {"sufficient": True, "sentence_ids": list(data["sentences"])[:1], "next_terms": []})
    reply = Supervisor(Settings(cli_enabled=True), cli).answer(
        "허리를 다쳐서 그만두려는데 환불 요청문 써 주세요", pt_snapshot(tmp_path))
    answers = {answer.worker: answer for answer in reply.answers}
    assert {"rules", "drafts"} <= answers.keys() and "routing" not in cli.kinds()
    assert INJURY_NOTE in answers["rules"].detail
