"""학원법 시행령 별표 4(교습비등 반환기준) 출처 등록. 계산 코드는 아직 없고, 원문과 한계만 고정한다."""
import hashlib

from refundkeeper.assistant.retrieval import corpus
from refundkeeper.rules.registry import SOURCES_DIR, get_registry

RULE_ID = "hagwon_decree_annex4"


def source():
    (src,) = get_registry().versions(RULE_ID)
    return src


def test_stored_original_matches_registry_hash_and_contains_the_annex_text():
    src = source()
    data = (SOURCES_DIR / src.original_text_file).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(data).hexdigest() == src.original_sha256
    assert (SOURCES_DIR / src.original_file).read_bytes()[:5] == b"%PDF-"
    text = data.decode("utf-8")
    assert "교습비등 반환기준(제18조제3항 관련)" in text and "[별표 4]" in text
    # 표 셀이 줄바꿈으로 섞여 저장되므로(추출본의 알려진 특성) 한 줄 안에 남는 조각으로 확인한다
    assert "시간의 1/3 경" in text and "습비등의 2/3에" in text and "비고" in text and "원격교습" in text
    assert src.retrieved_on == "2026-11-25" and "law.go.kr" in src.source_url


def test_registry_does_not_invent_dates_or_hide_limits():
    src = source()
    assert src.effective_from is None                              # 별표 자체의 시행일은 확인하지 않았다
    assert str(src.annex_revised) == "2020-03-31" and "2026. 10. 1." in src.decree
    assert src.amount_impact == "unknown"
    # 눈 대조한 범위와 확인하지 못한 범위를 모두 적는다. 적용 대상(요가·필라테스 포함 여부)은 임의로 정하지 않는다.
    assert "눈으로 읽어" in src.verification and "확인하지 못한 것" in src.verification
    assert "검토자 확인" in src.verification and "임의로 정하지 않는다" in src.verification


def test_annex_is_not_used_by_search_or_calculation_yet():
    """아직 이 별표로 계산하거나 검색 근거로 내보내지 않는다(헬스장 공식 규칙에 영향 없음)."""
    assert get_registry().latest("gym_annex3_2").version == "2024-08-27"
    assert not any(hit.rule_id == RULE_ID for hit in corpus("2024-08-27"))
