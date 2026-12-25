"""날짜와 시각이 붙어 읽힌 해지 요청 일시를 계좌번호로 오인해 가리지 않는다(신규 30건 S01 재현).
반대로 실제 계좌번호는 계속 가린다."""
import pytest
from helpers import make_page

from refundkeeper.extract.masking import MaskingReport, mask_page


def masked_text(line: str) -> str:
    page, _ = mask_page(make_page([line]), MaskingReport())
    return page.layout()[0]


@pytest.mark.parametrize("line", [
    "해지 의사 제출: 2026-02-0418:13",
    "해지 신청일 2026.03.1509:05",
    "요청 일시 2026/11/0923:59 접수",
    "결재 해지 의사 제출 2026-04-1711•24",   # OCR 이 콜론을 점으로 읽음
])
def test_date_with_glued_hour_is_kept(line):
    assert masked_text(line) == line


@pytest.mark.parametrize("line", [
    "입금 계좌 2026-02-0418",           # 콜론이 없으면 계좌번호일 수 있어 계속 가린다
    "해지 의사 제출: 2026-02-0434:13",   # 시(時)가 24 이상이면 날짜+시각이 아니다
    "계좌번호 110-234-567890",
])
def test_account_like_numbers_are_still_masked(line):
    assert "[마스킹]" in masked_text(line)
