"""학원 기능을 붙여도 헬스장 추출 지시문·필드 정의가 한 글자도 바뀌지 않았는지 고정한다.

값은 학원 구현 전(2026-12-18)의 현재 값이다. 학원 필드는 별도 모듈에 두므로 이 값이 바뀌면
헬스장 경로가 의도치 않게 변경된 것이다(v7 평가 FREEZE의 prompt_version 과도 맞물린다).
"""
import hashlib
import json

from refundkeeper.extract import field_semantics as fs
from refundkeeper.extract import prompts

GYM_PROMPT_VERSION = "extract-2026-12-11.1"
GYM_FINGERPRINT = "24417415850b7db5"
GYM_INSTRUCTIONS_SHA256 = "7533811cc5b09a76f0dc0eea75be77a052b2fd062c427da8adb9e7fe3be99df0"
GYM_FIELD_TABLE_SHA256 = "a251ff33830d80a28f685ff601e76634ed8fdd225f17c6f3d093d0ff91c7c8f4"


def _field_table_sha256() -> str:
    payload = json.dumps(
        {k: sorted(v) if not isinstance(v, dict) else v for k, v in fs.DOC_KIND_FIELDS.items()},
        sort_keys=True, ensure_ascii=False, default=sorted,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def test_gym_prompt_version_and_instructions_are_unchanged():
    assert prompts.PROMPT_VERSION == GYM_PROMPT_VERSION
    assert prompts.instructions_fingerprint() == GYM_FINGERPRINT
    assert hashlib.sha256(prompts.extraction_instructions().encode()).hexdigest() == GYM_INSTRUCTIONS_SHA256


def test_gym_field_table_is_unchanged():
    assert len(fs.DOC_KIND_FIELDS) == 7
    assert _field_table_sha256() == GYM_FIELD_TABLE_SHA256
