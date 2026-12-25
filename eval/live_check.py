"""실제 구독 CLI 확인. 호출 수를 파일에 남기고 상한에서 멈춘다. 합성 증빙과 합성 질문만 보낸다.

사용: uv run python -m eval.live_check --log 호출기록.jsonl questions 질문.jsonl --answerable 8 --unanswerable 4
      uv run python -m eval.live_check --log 호출기록.jsonl pt
      uv run python -m eval.live_check --log 호출기록.jsonl serve
기록에는 제공자, 모델, 단계, 결과 코드, 걸린 시간만 남긴다. 질문과 증빙 본문은 남기지 않는다.
"""
import argparse
import hashlib
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from threading import Lock
from time import perf_counter

from eval.agent_eval import pt_snapshot
from eval.retrieval_eval import load, matches, version_for
from refundkeeper.assistant import retrieval
from refundkeeper.assistant.subscription_cli import CliFailure, SubscriptionCli
from refundkeeper.assistant.supervisor import Supervisor
from refundkeeper.config import Settings

CAP = 60
STAGES = (("환불지기 후속 질문 분류", "routing"), ("환불지기 근거 판정", "judge"), ("sentences의 법령", "plain"),
          ("담당 설명 구성", "explanation"), ("검증을 끝낸", "synthesis"))


def entries(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def used(log: Path) -> int:
    return sum(entry["event"] == "start" for entry in entries(log))


def install_counter(log: Path, label: str = "") -> None:
    """SubscriptionCli.call 을 감싸 모든 실제 호출을 세고 CAP 에서 멈춘다."""
    original, lock = SubscriptionCli.call, Lock()

    def write(entry: dict) -> None:
        with log.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def call(self, route, prompt, **kwargs):
        stage = next((name for start, name in STAGES if prompt.startswith(start)),
                     "extraction" if kwargs.get("images") else "other")
        with lock:
            number = used(log) + 1
            if number > CAP:
                raise CliFailure("limit")
            write({"event": "start", "n": number, "label": label, "stage": stage, "provider": route.provider,
                   "model": route.model, "at": datetime.now().isoformat(timespec="seconds")})
        started, outcome = perf_counter(), "failed"
        try:
            result = original(self, route, prompt, **kwargs)
            outcome = "replied"
            return result
        except CliFailure as failure:
            outcome = failure.code
            raise
        finally:
            write({"event": "end", "n": number, "outcome": outcome, "seconds": round(perf_counter() - started, 1)})

    SubscriptionCli.call = call


def pick(cases: list[dict], answerable: int, unanswerable: int) -> list[dict]:
    """고르는 규칙: 근거 있는 질문과 없는 질문 각각에서 sha256(id) 값이 작은 순서."""
    order = sorted(cases, key=lambda case: hashlib.sha256(case["id"].encode()).hexdigest())
    return ([c for c in order if c["gold"]][:answerable] + [c for c in order if not c["gold"]][:unanswerable])


def run_questions(args) -> None:
    cases = load(args.cases)
    chosen = ([c for c in cases if c["id"] in args.ids] if args.ids else
              pick(cases, args.answerable, args.unanswerable))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        snapshot = pt_snapshot(Path(directory))
    agent = Supervisor(Settings(cli_enabled=True))
    print("상태", agent.cli.statuses())
    for case in chosen:
        if used(args.log) >= args.stop_at:
            print(case["id"], "실행하지 않음(호출 상한)")
            continue

        started = perf_counter()
        response = (agent.ask_law(case["question"], industry="academy", model_consent=True)
                    if case["industry"] == "academy" else agent.answer(case["question"], snapshot, model_consent=True))
        seconds = round(perf_counter() - started, 1)
        law = next((a for a in response.answers if a.worker == "rules"), None)
        confirmed = bool(law and law.status == "answered" and law.sources)
        hits = law.sources if law else []
        gold = any(matches(hit, case["gold"]) for hit in hits)
        row = {"id": case["id"], "answerable": bool(case["gold"]), "action": response.action,
               "confirmed": confirmed, "gold_in_shown": gold, "plain_shown": bool(law and law.plain),
               "calls": response.model_calls, "seconds": seconds, "shown": [hit.source_id for hit in hits],
               "steps": [f"{s.name}:{s.status}" for s in response.steps]}
        print(json.dumps(row, ensure_ascii=False))
        if args.out:
            with args.out.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    agent.close()
    print("누적 호출", used(args.log), "/", CAP)


def run_pt(args) -> None:
    """대표 PT 사례: 증빙 읽기(실제 모델)부터 요청문까지."""
    from fastapi.testclient import TestClient

    from refundkeeper.api.main import create_app

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        base = Path(directory)
        settings = Settings(cli_enabled=True, database_url=f"sqlite:///{base.as_posix()}/app.db")
        with TestClient(create_app(base, settings), base_url="http://localhost",
                        client=("127.0.0.1", 50000)) as client:
            consent = {"x-model-consent": "1"}
            started = perf_counter()
            state = client.post("/demo/cases/pt", json={"mode": "cli_auto"}, headers=consent).json()
            done = client.post(f"/demo/cases/pt/{state['case_id']}", headers=consent, json={
                "action": "approve_masking",
                "fingerprints": {d["doc_id"]: d["fingerprint"] for d in state["masking"]}}).json()
            snapshot = done.get("snapshot")
            print(json.dumps({
                "seconds": round(perf_counter() - started, 1), "extraction_error": done.get("extraction_error"),
                "cli": (done.get("extraction") or {}).get("cli"),
                "status": snapshot and snapshot["result"]["status"],
                "amount": snapshot and snapshot["result"]["amount_rounded"],
                "drafts": snapshot and [d["kind"] for d in snapshot["drafts"]],
                "issues": [i["field"] for i in done.get("issues", [])]}, ensure_ascii=False))
    print("누적 호출", used(args.log), "/", CAP)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    questions = sub.add_parser("questions")
    questions.add_argument("cases", type=Path)
    questions.add_argument("--ids", nargs="*", default=[])
    questions.add_argument("--answerable", type=int, default=8)
    questions.add_argument("--unanswerable", type=int, default=4)
    questions.add_argument("--stop-at", type=int, default=CAP)
    questions.add_argument("--out", type=Path)
    sub.add_parser("pt")
    sub.add_parser("serve")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    args.log = args.log.resolve()
    install_counter(args.log, args.command)
    if args.command == "questions":
        run_questions(args)
    elif args.command == "pt":
        run_pt(args)
    else:
        import runpy
        runpy.run_module("refundkeeper.api", run_name="__main__")


if __name__ == "__main__":
    main()
