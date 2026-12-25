"""학원 서비스: 비활성화 플래그, 질문·체크리스트·초안, 헬스장 결과 불변. 모델 호출 없음."""
import pytest

from refundkeeper.config import Settings
from refundkeeper.extract.vlm import RawItem
from refundkeeper.hagwon.service import HagwonDisabled, analyze_hagwon_case
from refundkeeper.rules.applicability import Industry

from tests.test_hagwon_pipeline import KEYS, PLANS, SPECS, pages_of

ON = Settings(_env_file=None, hagwon_enabled=True)


def raw_for(case_id: str):
    spec = SPECS[case_id]
    docs = spec["docs"]
    fields = {k: v for k, v in spec["fields"].items() if k not in (spec.get("resume_fields") or {})}
    items = [RawItem(field=k, value=v["value"], doc_id=v["doc_id"], page=v["page"], quote=v["quote"]) for k, v in fields.items()]
    return {d["doc_id"]: d["kind"] for d in docs}, items, pages_of(docs)


def test_feature_flag_defaults_off_and_blocks_the_service():
    assert Settings(_env_file=None).hagwon_enabled is False
    kinds, items, pages = raw_for("B02")
    with pytest.raises(HagwonDisabled):
        analyze_hagwon_case(Settings(_env_file=None), PLANS["B02"]["initial_facts"], kinds, items, pages)


def test_complete_case_has_draft_checklist_and_disclaimer_without_legal_conclusion():
    kinds, items, pages = raw_for("B02")
    report = analyze_hagwon_case(ON, PLANS["B02"]["initial_facts"], kinds, items, pages)
    assert report.decision == "COMPLETE" and report.questions == []
    assert "법률 전문가 검토 전" in " ".join(report.notices)
    assert report.draft and "승소" not in report.draft and "위법" not in report.draft and "판례" not in report.draft
    assert f"{report.result.amount_rounded:,}원" in report.draft
    assert report.checklist


def test_hold_case_asks_only_for_missing_fields_and_has_no_draft():
    spec = SPECS["N01"]                                   # 영수증 보완 전: 납부액이 없다
    kinds, items, pages = raw_for("N01")
    report = analyze_hagwon_case(ON, PLANS["N01"]["initial_facts"], kinds, items, pages)
    assert report.decision == "HOLD" and [q["field"] for q in report.questions] == ["paid_amount"]
    assert report.draft is None and spec


def test_user_supplied_value_resumes_the_case():
    kinds, items, pages = raw_for("N01")
    report = analyze_hagwon_case(ON, PLANS["N01"]["initial_facts"], kinds, items, pages, user_values={"paid_amount": "262,000원"})
    assert report.decision == "COMPLETE"


def test_out_of_scope_case_gives_guidance_without_amount_draft_or_checklist():
    kinds, items, pages = raw_for("H01")
    report = analyze_hagwon_case(ON, PLANS["H01"]["initial_facts"], kinds, items, pages)
    assert report.decision == "GUIDANCE" and report.result is None and report.draft is None and report.checklist == []
    assert report.hold_reasons == KEYS["H01"]["hold_reasons"]


def test_enabling_hagwon_does_not_change_the_gym_industry_values():
    assert [i.value for i in Industry][:4] == ["gym", "pilates", "yoga", "other"]


def test_gym_upload_path_still_rejects_academy_even_when_enabled():
    from pydantic import ValidationError

    from refundkeeper.api.demo import UploadFacts
    with pytest.raises(ValidationError):
        UploadFacts(industry="academy")
    assert UploadFacts(industry="gym").industry is Industry.GYM
