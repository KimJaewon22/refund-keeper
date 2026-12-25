"""로컬 실행 기록(JSON 한 줄씩). Langfuse 없이 동작한다.

단계 이름, 도구, 상태, 근거 ID, 제공자와 모델, 시간만 넘긴다. 증빙 본문, 질문 원문, 이름, 금액, 예외 본문은 넘기지 않는다.
"""
import json
import logging
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)
FILE_NAME = "run_log.jsonl"


def append(path: Path | None, entry: dict) -> None:
    if path is None:
        return
    line = json.dumps({"at": datetime.now().isoformat(timespec="seconds"), **entry}, ensure_ascii=False)
    try:
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
    except OSError as error:   # 기록 실패가 처리를 막지 않게 한다
        logger.warning("실행 기록 저장 실패 (%s)", type(error).__name__)
