"""근거 검색 평가. 모델 없이 같은 질문과 같은 자료로 기존 방식, BM25, 결합 방식을 비교한다.

사용: uv run python -m eval.retrieval_eval eval/cases/synthetic/retrieval_dev.jsonl [--json 결과.json]
질문 형식: {"id", "industry", "question", "gold": [{"rule_id", "section_contains"}]}  (gold 가 비면 근거 없는 질문)
"""
import argparse
import json
import sys
from pathlib import Path

from eval.legacy_retrieval import rank as legacy_rank
from refundkeeper.assistant import retrieval as r
from refundkeeper.rules.registry import get_registry

METHODS = ("기존", "BM25", "결합")


def version_for(industry: str) -> str:
    rule = "hagwon_decree_annex4" if industry == "academy" else "gym_annex3_2"
    return get_registry().latest(rule).version


def ranked(method: str, question: str, industry: str) -> tuple[list, bool]:
    """(순위 목록, 모델 없이 거절했는가). 거절은 화면에 보여 줄 후보가 하나도 없다는 뜻이다."""
    version = version_for(industry)
    hits = r.corpus(version, industry)
    if method == "기존":
        found = legacy_rank(question, list(hits))
        return found, not found
    if method == "BM25":
        scores = r.bm25_scores(question, hits)
        return [hits[i] for i in r._ranking(scores)[:r.TOP]], not any(score >= r.MIN_BM25 for score in scores)
    return r.retrieve(question, version, industry=industry), not r.related(question, version, industry=industry)


def matches(hit, gold: list[dict]) -> bool:
    return any(hit.rule_id == g["rule_id"] and g["section_contains"] in hit.section for g in gold)


def evaluate(cases: list[dict]) -> dict:
    report = {}
    for method in METHODS:
        rows = []
        for case in cases:
            found, refused = ranked(method, case["question"], case["industry"])
            position = next((i for i, hit in enumerate(found, 1) if matches(hit, case["gold"])), None)
            rows.append({"id": case["id"], "answerable": bool(case["gold"]), "rank": position, "refused": refused,
                         "found": [hit.source_id for hit in found]})
        yes = [row for row in rows if row["answerable"]]
        no = [row for row in rows if not row["answerable"]]
        report[method] = {
            "hit1": [sum(row["rank"] == 1 for row in yes), len(yes)],
            "hit3": [sum(bool(row["rank"]) and row["rank"] <= 3 for row in yes), len(yes)],
            "mrr": round(sum(1 / row["rank"] for row in yes if row["rank"]) / len(yes), 3) if yes else 0.0,
            "refused_unanswerable": [sum(row["refused"] for row in no), len(no)],
            "refused_answerable": [sum(row["refused"] for row in yes), len(yes)],
            "rows": rows,
        }
    return report


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def check(path: Path) -> dict:
    """질문과 순위를 보이지 않고, 형식과 조각에 연결되지 않는 정답 표시만 확인한다."""
    cases = load(path)
    unmatched = sorted({f"{g['rule_id']} :: {g['section_contains']}" for case in cases for g in case["gold"]
                        if not any(matches(hit, [g]) for hit in r.corpus(version_for(case["industry"]), case["industry"]))})
    return {"lines": len(cases), "answerable": sum(bool(c["gold"]) for c in cases),
            "industries": sorted({c["industry"] for c in cases}), "unmatched_gold": unmatched}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--json", type=Path, help="질문별 결과까지 저장할 파일")
    parser.add_argument("--check", action="store_true", help="질문과 순위 없이 형식만 확인")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.check:
        print(json.dumps(check(args.cases), ensure_ascii=False, indent=1))
        return
    report = evaluate(load(args.cases))
    print("방식 | Hit@1 | Hit@3 | MRR | 근거 없는 질문 거절 | 근거 있는 질문을 거절")
    for method, m in report.items():
        cells = [f"{m[key][0]}/{m[key][1]}" for key in ("hit1", "hit3")]
        print(" | ".join([method, *cells, f"{m['mrr']:.3f}",
                          "{}/{}".format(*m["refused_unanswerable"]), "{}/{}".format(*m["refused_answerable"])]))
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
