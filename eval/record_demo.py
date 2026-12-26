"""합성 헬스장 사례를 실제 구독 CLI로 한 번 실행하고, 화면에서 볼 기록 JSON 을 만든다.

사용: uv run python -m eval.record_demo <기록.json> --log <호출기록.jsonl>
      --dry-run 은 모델을 부르지 않고 연습용 추출로 기록 형식만 확인한다.
저장하는 것: 모델이 돌려준 JSON(답 부분만), 단계별 시간, 코드가 버린 값과 이유, 보낸 자료의 해시.
계정 정보와 CLI 의 원래 출력 봉투는 담지 않는다. 로컬 경로나 메일 주소 꼴이 남으면 저장하지 않고 멈춘다.
"""
import argparse
import hashlib
import json
import re
import tempfile
from datetime import datetime
from pathlib import Path
from time import perf_counter

from fastapi.testclient import TestClient

from refundkeeper.api.main import create_app
from refundkeeper.assistant.subscription_cli import CliFailure, SubscriptionCli
from refundkeeper.config import Settings

from eval.live_check import STAGES

CAP = 25
QUESTIONS = ("문 닫기 전에 미리 알려줘야 하는 거 아니에요?",
             "카드 할부로 긁었는데 남은 할부금 안 내도 되나요?",
             "운동하다 다쳤는데 치료비를 받을 수 있나요?")
PRIVATE = re.compile(r"[A-Za-z]:\\\\|/Users/|AppData|[\w.+-]+@[\w-]+\.[a-z]{2,}", re.I)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def install_recorder(calls: list, log: Path, limit: list) -> None:
    original = SubscriptionCli.call

    def call(self, route, prompt, **kwargs):
        used = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
        if used >= limit[0]:
            raise CliFailure("limit")
        stage = next((name for start, name in STAGES if prompt.startswith(start)),
                     "extraction" if kwargs.get("images") else "other")
        entry = {"n": used + 1, "stage": stage, "provider": route.provider, "model": route.model,
                 "at": datetime.now().isoformat(timespec="seconds"), "prompt_sha256": sha(prompt.encode("utf-8")),
                 "image_sha256": [sha(content) for _, content in kwargs.get("images", ())]}
        with log.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps({k: entry[k] for k in ("n", "stage", "provider", "model", "at")}) + "\n")
        calls.append(entry)
        started = perf_counter()
        try:
            entry["response"] = original(self, route, prompt, **kwargs)
            entry["outcome"] = "replied"
            return entry["response"]
        except CliFailure as failure:
            entry["outcome"] = failure.code
            raise
        finally:
            entry["seconds"] = round(perf_counter() - started, 1)

    SubscriptionCli.call = call


def dump(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {k: dump(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [dump(v) for v in value]
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--cap", type=int, default=CAP)
    args = parser.parse_args()
    args.log = args.log.resolve()
    calls: list[dict] = []
    install_recorder(calls, args.log, [args.cap])
    mode = "demo" if args.dry_run else "cli_auto"
    record = {"recorded_at": datetime.now().isoformat(timespec="seconds"), "scenario": "vendor", "mode": mode,
              "synthetic": "저장소의 가상 사례(헬스장 90일 이용권). 실제 개인정보가 없는 합성 증빙이다.",
              "rounds": [], "followups": []}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        base = Path(directory)
        settings = Settings(cli_enabled=True, database_url=f"sqlite:///{base.as_posix()}/app.db")
        with TestClient(create_app(base, settings), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
            consent = {} if args.dry_run else {"x-model-consent": "1"}
            body = {"mode": mode}   # cli_auto 는 교차 검토 CLI 를 스스로 고른다
            started = perf_counter()
            state = client.post("/demo/cases/vendor", json=body, headers=consent).json()
            if "case_id" not in state:
                raise SystemExit(f"시작 실패: {state}")
            url = f"/demo/cases/vendor/{state['case_id']}"
            added = False
            for _ in range(4):
                if state.get("masking"):
                    sent = [{"doc_id": d["doc_id"], "kind": d["kind"], "masked_text": [p["text"] for p in d["pages"]]}
                            for d in state["masking"]]
                    state = client.post(url, headers=consent, json={
                        "action": "approve_masking",
                        "fingerprints": {d["doc_id"]: d["fingerprint"] for d in state["masking"]}}).json()
                    values = client.app.state.demo.runners["vendor"].get(f"vendor:{state['case_id']}").values
                    record["rounds"].append({
                        "approved_docs": sent, "seconds_since_start": round(perf_counter() - started, 1),
                        "extraction_error": state.get("extraction_error", ""),
                        "rejected": dump(values.get("rejected", [])), "case": dump(values.get("case")),
                        "issues": state.get("issues", []), "handoffs": state.get("extraction_handoffs", []),
                        "reviewed_by": values["extraction"].reviewed_by, "engines": state.get("agent_engines", {}),
                        "raw_items": dump(values.get("raw_items", [])), "value_conflicts": dump(values.get("value_conflicts", []))})
                    continue
                paid_missing = any(i["field"] == "paid_amount" for i in state.get("issues", []))
                if not added and paid_missing:   # 영수증이 없어 확정하지 않은 상태를 남기고 영수증을 더한다
                    added = True
                    record["before_receipt"] = state["issues"]
                    state = client.post(url, headers=consent, json={"action": "add_receipt"}).json()
                    continue
                break
            snapshot = state.get("snapshot")
            record["result"] = snapshot and {k: snapshot.get(k) for k in ("result", "variant_amounts", "drafts", "issues")}
            for question in QUESTIONS if snapshot and not args.dry_run else ():
                began = perf_counter()
                first = len(calls)
                reply = client.post(url + "/follow-up", headers=consent, json={"question": question}).json()
                record["followups"].append({"question": question, "seconds": round(perf_counter() - began, 1),
                                            "call_numbers": [c["n"] for c in calls[first:]], "response": reply})
    record["calls"] = calls
    text = json.dumps(record, ensure_ascii=False, indent=1) + "\n"
    if found := PRIVATE.search(text):
        raise SystemExit(f"개인 정보로 보이는 문자열이 있어 저장하지 않았습니다: {found.group(0)!r}")
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(json.dumps({"rounds": len(record["rounds"]), "calls": [(c["stage"], c["outcome"], c["seconds"]) for c in calls],
                      "amount": snapshot and snapshot["result"]["amount_rounded"],
                      "followups": [(f["seconds"], f["response"].get("action")) for f in record["followups"]]},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
