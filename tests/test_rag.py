"""근거 검색(BM25+낱말 순위), 자료 등록, 판정 결과 검증, 쉬운 설명 검사. 모델 호출 없음."""
import hashlib
import re

import pytest

from refundkeeper.assistant import rag
from refundkeeper.assistant.retrieval import corpus, related, retrieve, tokens
from refundkeeper.rules.hagwon_annex4 import HagwonInputs, Provider, Reason, calculate_annex4
from refundkeeper.rules.registry import SOURCES_DIR, get_registry
from refundkeeper.schemas.result import ResultKind

NEW_LAWS = ("installment_transactions_act", "installment_transactions_decree", "consumer_framework_act",
            "door_to_door_sales_act")


@pytest.mark.parametrize("rule_id", NEW_LAWS)
def test_new_law_sources_are_registered_with_hash_and_limits(rule_id):
    source = get_registry().latest(rule_id)
    data = (SOURCES_DIR / source.original_text_file).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(data).hexdigest() == source.original_sha256
    assert source.effective_from and source.retrieved_on == ("2026-12-26" if rule_id.startswith("installment_") else "2026-12-25") and "law.go.kr" in source.source_url
    assert "확인하지 못한 것" in source.verification
    hits = [hit for hit in corpus("2024-08-27") if hit.rule_id == rule_id]
    assert hits and all(hit.excerpt in data.decode("utf-8") for hit in hits)


def test_every_piece_has_stable_metadata():
    for version, industry in (("2024-08-27", "gym"), (get_registry().latest("hagwon_decree_annex4").version, "academy")):
        hits = corpus(version, industry)
        assert len({hit.source_id for hit in hits}) == len(hits) > 10
        assert all(hit.source_url and hit.version and hit.industry in {industry, "common"} for hit in hits)


def test_old_edition_does_not_get_current_articles():
    assert not any(hit.rule_id in NEW_LAWS or hit.rule_id.startswith("sports_facility") for hit in corpus("2016-08-02"))


def squash(text: str) -> str:
    return re.sub(r"\s", "", text)


def test_academy_chunks_match_original_table_and_calculation():
    original = (SOURCES_DIR / "originals/hagwon_decree_annex4_2026-10-01.txt").read_text(encoding="utf-8")
    chunks = [hit for hit in corpus(get_registry().latest("hagwon_decree_annex4").version, "academy")
              if hit.rule_id == "hagwon_decree_annex4"]
    assert len(chunks) == 7
    text = squash(" ".join(hit.excerpt for hit in chunks))
    # 조각에 쓴 숫자와 분수는 모두 원문에 있고, 원문의 분수는 빠짐없이 조각에 있다.
    assert set(re.findall(r"\d+(?:/\d+)?", text)) <= set(re.findall(r"\d+(?:/\d+)?", squash(original)))
    assert set(re.findall(r"\d/\d", squash(original))) == set(re.findall(r"\d/\d", text)) == {"1/3", "1/2", "2/3"}
    # 표의 칸에 섞이지 않고 한 줄에 남은 원문 표현
    for phrase in ("일할계산", "격리된", "비고", "원격교습"):
        assert phrase in squash(original) and phrase in text
    # 비고는 표 밖의 문단이라 원문과 글자 그대로 일치한다(줄바꿈만 다르다).
    for hit in chunks[-2:]:
        assert squash(hit.excerpt.removeprefix("비고 ")) in squash(original)
    # 계산 코드의 구간 비율과 같다.
    paid = 300000
    for elapsed, ratio in ((1, "2/3"), (8, "1/2"), (13, None)):
        result = calculate_annex4(HagwonInputs(reason=Reason.LEARNER_WITHDRAWAL, provider=Provider.ACADEMY, started=True,
                                               paid=paid, over_one_month=False, total_lesson_hours=20,
                                               elapsed_lesson_hours=elapsed),
                                  rounding="ROUND_HALF_UP", rounding_mode_name="ROUND_HALF_UP", rule_version="t",
                                  kind=ResultKind.OFFICIAL_APPLICABLE)
        if ratio:
            top, bottom = map(int, ratio.split("/"))
            assert result.amount_rounded == paid * top // bottom and f"{ratio}에해당하는금액" in text
        else:
            assert result.amount_rounded == 0 and "1/2경과후:없음" in text


def test_retrieval_is_deterministic_filtered_and_top_five():
    question = "할부로 결제했는데 헬스장이 문을 닫으면 남은 할부금은요?"
    first = [hit.source_id for hit in retrieve(question, "2024-08-27")]
    assert first == [hit.source_id for hit in retrieve(question, "2024-08-27")] and 0 < len(first) <= 5
    assert first[0] == "installment_transactions_act:art16"
    assert not any(hit.industry == "academy" for hit in retrieve(question, "2024-08-27"))
    assert related("오늘 점심 메뉴 추천해 줘", "2024-08-27") == []
    assert tokens("할부금 PT") == ["할부", "부금", "pt"]


def test_sentences_keep_provisos_and_amendment_marks():
    by_id = {hit.source_id: hit for hit in corpus("2024-08-27")}
    article31 = rag.sentences(by_id["door_to_door_sales_act:art31"])
    assert len(article31) == 1 and "다만," in article31[0]
    article58 = rag.sentences(by_id["consumer_framework_act:art58"])
    assert [s[0] for s in article58] == ["제", "②"] and "<개정 2026. 3. 10.>" in article58[0]
    assert rag.sentences(by_id["gym_annex3_2:conditions"]) == []
    excerpt = by_id["installment_transactions_act:art16"].excerpt
    assert all(s in excerpt for s in rag.sentences(by_id["installment_transactions_act:art16"]))


def test_judgement_rejects_unknown_ids_and_extra_fields():
    ok = rag.verify_judgement({"sufficient": True, "sentence_ids": ["s1"], "next_terms": []}, {"s1"})
    assert ok.sufficient
    for bad in ({"sufficient": True, "sentence_ids": ["s9"]}, {"sufficient": True, "sentence_ids": []},
                {"sufficient": False, "sentence_ids": [], "amount": 1}, {"sufficient": "yes", "sentence_ids": []}):
        with pytest.raises(ValueError):
            rag.verify_judgement(bad, {"s1"})
    assert rag.clean_terms(["항변권", "010-1234-5678", "http://x.kr", "항변권", "가" * 30, "할부 거래"]) == ["항변권", "할부 거래"]


def test_installment_requirements_are_shown_together():
    hits = [hit for hit in corpus("2024-08-27") if hit.source_id == "installment_transactions_act:art16"]
    first = rag.sentences(hits[0])[-1]
    chosen = rag.with_requirements([(hits[0], first)], "2024-08-27", "gym")
    text = rag.quote_block(chosen)
    assert "② 소비자는 간접할부계약인 경우" in text and "10만원" in text and "4." in text


def chosen_sentences():
    hit = next(h for h in corpus("2024-08-27") if h.source_id == "sports_facility_decree:art21-3")
    return [(hit, rag.sentences(hit)[0]), (hit, rag.sentences(hit)[1])]


@pytest.mark.parametrize("text", [
    "반환 사유가 생긴 날부터 3영업일 안에 이용료를 돌려줘야 해요.",
    "늦어지면 연 15%의 지연이자도 함께 줘야 해요.",
])
def test_grounded_plain_explanation_is_accepted(text):
    assert rag.acceptable_explanation(text, chosen_sentences())


@pytest.mark.parametrize("text", [
    "5영업일 안에 돌려줘야 해요.",                      # 원문에 없는 기한
    "이용료 10만원을 더 받게 됩니다.",                   # 원문에 없는 금액
    "당신은 환급을 받을 수 있습니다.",                   # 이 사건에 대한 결론
    "지키지 않으면 위법입니다.",
    "민법에 따라 돌려줘야 해요.",                        # 원문에 없는 법 이름
    "제99조에 따라 돌려줘야 해요.",                      # 원문에 없는 조문
    "두 달 안에 돌려줘야 해요.",
    "돌려줘야 해요. 빨리요. 꼭이요.",                    # 3문장
])
def test_ungrounded_plain_explanation_is_rejected(text):
    assert not rag.acceptable_explanation(text, chosen_sentences())
