"""Measures how well search finds the pages that answer the questions.

A question counts as answered at the rank where all the evidence it needs has been found. The
questions in evals/answers are searched as they are written, without splitting them up.

Put the files listed in documents.json into one folder, then run:
    uv run python evals/retrieval/run.py FOLDER
"""

import argparse
import statistics
import time
from pathlib import Path

import httpx
from pydantic import BaseModel, TypeAdapter

HERE = Path(__file__).parent
QUESTION_SETS = {
    "search": HERE / "questions.json",
    "analysis over several years": HERE.parent / "answers" / "questions.json",
}
CUTOFFS = (1, 5, 10)
SEARCH_LIMIT = 20
FINAL = {"completed", "completed_with_issues", "failed"}


class Source(BaseModel):
    file: str


class Question(BaseModel):
    question: str
    kind: str
    held_out: bool
    # One entry per fact that is needed: every file that states it, with the pages.
    evidence: list[dict[str, list[int]]]


class Outcome(BaseModel):
    question: Question
    # None if some of the evidence was not found.
    rank: int | None
    milliseconds: float


def upload(client: httpx.Client, folder: Path, sources: list[Source]) -> None:
    present = {item["filename"] for item in client.get("/documents").json()["items"]}
    for source in sources:
        if source.file not in present:
            content = (folder / source.file).read_bytes()
            client.post("/documents", files={"file": (source.file, content)}).raise_for_status()
    while True:
        documents = client.get("/documents").json()["items"]
        if all(document["status"] in FINAL for document in documents):
            return
        time.sleep(2)


def ask(client: httpx.Client, question: Question) -> Outcome:
    started = time.perf_counter()
    response = client.post("/search", json={"query": question.question, "limit": SEARCH_LIMIT})
    milliseconds = (time.perf_counter() - started) * 1000
    response.raise_for_status()
    found = [(passage["filename"], passage["page"]) for passage in response.json()["passages"]]
    ranks = [
        next(
            (rank for rank, (file, page) in enumerate(found, 1) if page in places.get(file, [])),
            None,
        )
        for places in question.evidence
    ]
    complete = [rank for rank in ranks if rank is not None]
    return Outcome(
        question=question,
        rank=max(complete) if len(complete) == len(ranks) else None,
        milliseconds=milliseconds,
    )


def report(name: str, outcomes: list[Outcome]) -> None:
    ranks = [outcome.rank for outcome in outcomes]
    hits = "  ".join(
        f"top {cutoff}: {sum(r is not None and r <= cutoff for r in ranks) / len(ranks):4.0%}"
        for cutoff in CUTOFFS
    )
    reciprocal = statistics.mean(1 / rank if rank else 0 for rank in ranks)
    print(f"{name:20} {len(ranks):3} questions  {hits}  MRR {reciprocal:.3f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--user", default="retrieval-evaluation")
    arguments = parser.parse_args()

    documents = TypeAdapter(list[Source]).validate_json((HERE / "documents.json").read_bytes())
    outcomes: list[Outcome] = []
    with httpx.Client(
        base_url=arguments.api, headers={"X-User-Id": arguments.user}, timeout=120
    ) as client:
        upload(client, arguments.folder, documents)
        for name, path in QUESTION_SETS.items():
            questions = TypeAdapter(list[Question]).validate_json(path.read_bytes())
            print(f"\n{name}")
            answered = [ask(client, question) for question in questions if question.evidence]
            for kind in dict.fromkeys(outcome.question.kind for outcome in answered):
                report(kind, [outcome for outcome in answered if outcome.question.kind == kind])
            for label, held_out in (("development", False), ("held out", True)):
                report(label, [o for o in answered if o.question.held_out is held_out])
            outcomes += answered

    times = sorted(outcome.milliseconds for outcome in outcomes)
    print(f"\np50 {statistics.median(times):.0f} ms, p95 {times[int(len(times) * 0.95)]:.0f} ms")
    for outcome in outcomes:
        if outcome.rank is None or outcome.rank > max(CUTOFFS):
            print(f"missed ({outcome.rank}): {outcome.question.question}")


if __name__ == "__main__":
    main()
