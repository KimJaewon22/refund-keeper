import pytest
from pydantic import ValidationError
from typing import get_args
from refundkeeper.api.demo import Scenario, UploadFacts
from refundkeeper.api.main import app
from refundkeeper.rules.applicability import Industry, ApplicabilityFacts, check_applicability


def test_scope():
    assert set(get_args(Scenario)) == {"contract", "pt", "vendor", "vendor_explicit", "upload"}
    assert "/api/other-sports/worksheet" not in app.openapi()["paths"]
    assert UploadFacts(industry="gym").industry == Industry.GYM


@pytest.mark.parametrize("value", ["pilates", "yoga", "other", "academy"])
def test_reject_out_of_scope_gym_upload(value):
    with pytest.raises(ValidationError):
        UploadFacts(industry=value)
    result = check_applicability(ApplicabilityFacts(industry=value))
    assert result.reasons[0].code == "INDUSTRY_NOT_COVERED"
    assert not result.reference_only


@pytest.mark.parametrize("cue", ["요가", "필라테스", "수영장", "헬스장과 골프"])
def test_out_of_scope_evidence(cue):
    from types import SimpleNamespace
    from refundkeeper.extract.industry_guess import outside_scope
    assert outside_scope([SimpleNamespace(doc_id="doc", page=1, text=cue)])
    assert not outside_scope([SimpleNamespace(doc_id="doc", page=1, text="헬스장 회원권")])
