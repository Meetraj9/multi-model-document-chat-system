"""Asks the evaluation questions through the API, grades the answers and reports in MLflow.

Put the files listed in evals/retrieval/documents.json into one folder, start the services,
then run:
    uv run --group evals python -m evals.answers.run FOLDER

The exit code is 1 if any question fails its checks. Judges are reported but do not fail a run.
"""

import argparse
import hashlib
import os
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import mlflow
from docchat_ai.evidence import element_text
from docchat_core.content import ElementContent
from mlflow import MlflowClient
from mlflow.entities import Feedback
from mlflow.genai import scorer
from mlflow.genai.judges import make_judge
from pydantic import AliasChoices, BaseModel, Field, SecretStr, TypeAdapter
from pydantic_settings import BaseSettings, SettingsConfigDict

from evals.answers.checks import CitedPlace, Question, check, states
from evals.documents import load_sources, upload

QUESTIONS = Path(__file__).parent / "questions.json"
REPORTS = Path(__file__).parents[2] / "data" / "evaluation" / "reports"
WAITING = {"queued", "running"}

GROUNDEDNESS = """\
You check an answer that was written from a user's documents. The question is {{ inputs }}.

{{ outputs }} lists the claims of the answer. Each claim is followed by the evidence it cites:
exact quotes, table cells with their row and column, or a calculation with its SQL and result.

Answer "yes" if every claim is supported by its own evidence: each figure, label, period, unit and
relation in the claim must follow from that evidence. Read the evidence in the context of the
document it comes from: a quote need not repeat what its document is about, such as the
organisation, country or reporting period that the document covers. Wording that means the same
as the evidence is supported. A calculation supports a claim when its inputs are in the evidence,
its result is shown, and its operation computes what the claim says it does: a difference
subtracts, a share divides by the right total, and signs of the inputs are respected. Answer
"no" if any claim says more than its evidence or gives a figure a different meaning than the
evidence does.
"""

COMPLETENESS = """\
You check whether an answer about a user's documents is complete. The question is {{ inputs }}.

{{ outputs }} is the answer: its claims, and "missing", what it says the documents do not contain.
{{ expectations }} says whether the documents answer the question, and may list facts that a
complete answer gives.

Answer "yes" if every part of the question is either answered or clearly stated as not in the
documents, and every expected fact is stated or clearly implied. If the documents are expected
not to answer, a clear statement of what is missing is complete. Otherwise answer "no".
Do not judge whether the claims are true.
"""


class EvaluationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="EVAL_", extra="ignore")

    api_url: str = "http://localhost:8000"
    user_id: str = "retrieval-evaluation"
    judge_model: str = "openai:/gpt-6-luna"
    experiment: str = "docchat-evaluation"
    workers: int = 5
    answer_timeout_seconds: float = 300
    # The AI service sends its traces in the background, so they arrive a little after answers.
    trace_timeout_seconds: float = 60
    mlflow_tracking_uri: str = Field(validation_alias=AliasChoices("MLFLOW_TRACKING_URI"))
    answer_experiment: str = Field(
        default="docchat", validation_alias=AliasChoices("MLFLOW_EXPERIMENT")
    )
    openai_api_key: SecretStr = Field(validation_alias=AliasChoices("OPENAI_API_KEY"))


class CitedEvidence(BaseModel):
    filename: str
    pages: list[int]
    evidence: str


class AnsweredClaim(BaseModel):
    text: str
    citations: list[CitedEvidence]


class Answer(BaseModel):
    conversation_id: str
    # None when the API refused the question, so no answer was made.
    message_id: str | None
    status: str
    claims: list[AnsweredClaim]
    missing: str | None
    removed_claims: int
    error_code: str | None
    cost_usd: float
    duration_ms: int

    @property
    def text(self) -> str:
        return " ".join([*(claim.text for claim in self.claims), self.missing or ""])

    @property
    def places(self) -> list[CitedPlace]:
        return [
            CitedPlace(filename=citation.filename, page=page)
            for claim in self.claims
            for citation in claim.citations
            for page in citation.pages
        ]


Cause = Literal[
    "service", "guardrail", "parsing", "table", "retrieval", "verification", "reasoning"
]


class Graded(BaseModel):
    question: Question
    answer: Answer
    passed: bool
    failed_checks: list[str]
    groundedness: str | None
    completeness: str | None
    judge_notes: dict[str, str]
    cause: Cause | None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--repeat", type=int, default=1, help="Runs, to show how results vary")
    parser.add_argument("--split", choices=["all", "development", "held-out"], default="all")
    arguments = parser.parse_args()
    settings = EvaluationSettings()
    # MLflow's judges and its worker pool read these from the environment.
    os.environ["OPENAI_API_KEY"] = settings.openai_api_key.get_secret_value()
    os.environ["MLFLOW_GENAI_EVAL_MAX_WORKERS"] = str(settings.workers)
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment(settings.experiment)

    questions = [
        question
        for question in TypeAdapter(list[Question]).validate_json(QUESTIONS.read_bytes())
        if arguments.split == "all" or question.held_out == (arguments.split == "held-out")
    ]
    with _client(settings) as client:
        documents = upload(client, arguments.folder, load_sources())
    dataset = _dataset(settings, questions)

    runs: list[list[Graded]] = []
    for number in range(arguments.repeat):
        print(f"\nRun {number + 1} of {arguments.repeat}", flush=True)
        result = mlflow.genai.evaluate(
            data=dataset,
            predict_fn=_predictor(settings),
            scorers=[_checks, _groundedness(settings), _completeness(settings)],
        )
        graded = _grade(settings, documents, questions, result.result_df)
        report = _report(graded)
        print(report)
        MlflowClient().log_text(result.run_id, report, "report.md")
        runs.append(graded)

    summary = _report_all(runs)
    REPORTS.mkdir(parents=True, exist_ok=True)
    path = REPORTS / f"answers-{datetime.now(UTC):%Y%m%d-%H%M%S}.md"
    path.write_text("\n\n".join([summary, *(_report(graded) for graded in runs)]))
    print(summary)
    print(f"\nReport saved to {path}")
    sys.exit(0 if all(item.passed for graded in runs for item in graded) else 1)


def _client(settings: EvaluationSettings) -> httpx.Client:
    return httpx.Client(
        base_url=settings.api_url, headers={"X-User-Id": settings.user_id}, timeout=60
    )


def _dataset(settings: EvaluationSettings, questions: list[Question]) -> Any:
    content = TypeAdapter(list[Question]).dump_json(questions)
    # A changed question makes a new dataset, so a run never grades with an old answer key.
    name = f"answers-{hashlib.sha256(content).hexdigest()[:12]}"
    found = mlflow.genai.search_datasets(filter_string=f"name = '{name}'")
    dataset = found[0] if found else mlflow.genai.create_dataset(name=name)
    dataset.merge_records(
        [
            {
                "inputs": {"question": question.question, "earlier": question.earlier},
                "expectations": {"answer_key": question.model_dump(mode="json")},
            }
            for question in questions
        ]
    )
    return dataset


def _predictor(settings: EvaluationSettings) -> Callable[..., dict[str, Any]]:
    def predict(question: str, earlier: list[str]) -> dict[str, Any]:
        with _client(settings) as client:
            conversation_id = client.post("/conversations").json()["id"]
            try:
                for text in earlier:
                    _ask(client, settings, conversation_id, text)
                message = _ask(client, settings, conversation_id, question)
            except httpx.HTTPStatusError as error:
                # A refusal such as the daily limit counts as a failure of this question.
                return _refused(conversation_id, error.response).model_dump()
            claims = [
                AnsweredClaim(
                    text=claim["text"],
                    citations=[_cited(client, citation) for citation in claim["citations"]],
                )
                for claim in message["claims"]
            ]
        return Answer(
            conversation_id=conversation_id,
            message_id=message["id"],
            status=message["status"],
            claims=claims,
            missing=message["missing"],
            removed_claims=message["removed_claims"],
            error_code=message["error_code"],
            cost_usd=message["usage"]["cost_usd"],
            duration_ms=message["usage"]["duration_ms"],
        ).model_dump()

    return predict


def _refused(conversation_id: str, response: httpx.Response) -> Answer:
    return Answer(
        conversation_id=conversation_id,
        message_id=None,
        status="failed",
        claims=[],
        missing=None,
        removed_claims=0,
        error_code=response.json().get("detail", {}).get("code", str(response.status_code)),
        cost_usd=0,
        duration_ms=0,
    )


def _ask(
    client: httpx.Client, settings: EvaluationSettings, conversation_id: str, question: str
) -> dict[str, Any]:
    path = f"/conversations/{conversation_id}/messages"
    response = client.post(path, json={"question": question})
    response.raise_for_status()
    message: dict[str, Any] = response.json()
    deadline = time.monotonic() + settings.answer_timeout_seconds
    while message["status"] in WAITING:
        if time.monotonic() > deadline:
            raise TimeoutError(f"No answer within {settings.answer_timeout_seconds} s: {question}")
        time.sleep(1)
        message = client.get(f"{path}/{message['id']}").json()
    return message


def _cited(client: httpx.Client, citation: dict[str, Any]) -> CitedEvidence:
    pages = sorted({place["page"] for place in citation["places"]})
    where = f"page {', '.join(map(str, pages))}" if pages else "no page"
    parts = [f"From {citation['filename']}, {where}."]
    if citation["quote"]:
        parts.append(f'Quote: "{citation["quote"]}"')
    if citation["table_id"]:
        parts.append(_cells(client, citation))
    if result := citation["result"]:
        rows = "\n".join(" | ".join(str(value) for value in row) for row in result["rows"])
        parts.append(f"Calculation: {result['sql']}\n{' | '.join(result['columns'])}\n{rows}")
    if len(parts) == 1:
        parts.append("The document as a whole, with no quote.")
    return CitedEvidence(filename=citation["filename"], pages=pages, evidence="\n".join(parts))


def _cells(client: httpx.Client, citation: dict[str, Any]) -> str:
    content = client.get(
        f"/documents/{citation['document_id']}/tables/{citation['table_id']}"
    ).json()
    columns = [column["name"] for column in content["table"]["columns"]]
    values = content["values"]
    labels = {value["row"]: value["text"] for value in values if value["column"] == 0}
    regions = [place["region"] for place in citation["places"]]
    cells = [value for value in values if value["region"] in regions]
    table = content["table"]
    scale = f" Numbers are in units of {table['scale']:,}." if table["scale"] else ""
    heading = " ".join(filter(None, [table["title"] or "Table.", table["context"]]))
    return f"{heading}{scale} Cells: " + "; ".join(
        f"{' > '.join(filter(None, [value['section'], labels.get(value['row'])]))} | "
        f"{columns[value['column']]}: {value['text']}"
        for value in cells
    )


@scorer(name="checks")
def _checks(outputs: dict[str, Any], expectations: dict[str, Any]) -> list[Feedback]:
    question = Question.model_validate(expectations["answer_key"])
    answer = Answer.model_validate(outputs)
    checks = check(question, answer.status, answer.text, answer.places)
    return [
        Feedback(name="values", value=checks.values),
        Feedback(name="evidence_cited", value=checks.evidence),
        Feedback(name="refusal", value=checks.refusal),
        Feedback(name="passed", value=checks.passed),
    ]


def _groundedness(settings: EvaluationSettings) -> Any:
    judge = make_judge(
        name="groundedness",
        instructions=GROUNDEDNESS,
        model=settings.judge_model,
        feedback_value_type=Literal["yes", "no"],
    )

    @scorer(name="groundedness")
    def groundedness(inputs: dict[str, Any], outputs: dict[str, Any]) -> Feedback | None:
        claims = Answer.model_validate(outputs).claims
        if not claims:
            return None
        claimed = [claim.model_dump(include={"text", "citations"}) for claim in claims]
        return _feedback(judge(inputs=inputs, outputs={"claims": claimed}))

    return groundedness


def _completeness(settings: EvaluationSettings) -> Any:
    judge = make_judge(
        name="completeness",
        instructions=COMPLETENESS,
        model=settings.judge_model,
        feedback_value_type=Literal["yes", "no"],
    )

    @scorer(name="completeness")
    def completeness(
        inputs: dict[str, Any], outputs: dict[str, Any], expectations: dict[str, Any]
    ) -> Feedback:
        answer = Answer.model_validate(outputs)
        key = expectations["answer_key"]
        return _feedback(
            judge(
                inputs=inputs,
                outputs={
                    "claims": [claim.text for claim in answer.claims],
                    "missing": answer.missing,
                },
                expectations={"answerable": key["answerable"], "facts": key["facts"]},
            )
        )

    return completeness


def _feedback(result: object) -> Feedback:
    if not isinstance(result, Feedback):
        raise TypeError(f"A judge returned {type(result).__name__} instead of feedback")
    return result


def _grade(
    settings: EvaluationSettings,
    documents: dict[str, str],
    questions: list[Question],
    table: Any,
) -> list[Graded]:
    by_inputs = {(question.question, tuple(question.earlier)): question for question in questions}
    graded = []
    with _client(settings) as client:
        for row in table.to_dict("records"):
            question = by_inputs[row["request"]["question"], tuple(row["request"]["earlier"])]
            answer = Answer.model_validate(row["response"])
            checks = check(question, answer.status, answer.text, answer.places)
            failed = [name for name, ok in checks.model_dump().items() if not ok]
            notes = {
                name: str(row.get(f"{name}/rationale") or "")
                for name in ("groundedness", "completeness")
            }
            graded.append(
                Graded(
                    question=question,
                    answer=answer,
                    passed=checks.passed,
                    failed_checks=failed,
                    groundedness=_verdict(row.get("groundedness/value")),
                    completeness=_verdict(row.get("completeness/value")),
                    judge_notes=notes,
                    cause=None
                    if checks.passed
                    else _cause(settings, client, documents, question, answer),
                )
            )
    return sorted(graded, key=lambda item: questions.index(item.question))


def _verdict(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _cause(
    settings: EvaluationSettings,
    client: httpx.Client,
    documents: dict[str, str],
    question: Question,
    answer: Answer,
) -> Cause:
    """The first stage that went wrong, judged from what the system stored and traced."""
    if answer.status == "failed":
        return "service"
    if (answer.status == "declined") == question.related:
        return "guardrail"
    if answer.removed_claims:
        return "verification"
    if question.answerable and question.values:
        pages = [
            _page(client, documents[file], page)
            for group in question.evidence
            for file, numbers in group.items()
            for page in numbers
        ]
        for expected in question.values:
            if not any(states(text, expected) for page in pages for text in page):
                # Most numbers on a page with tables are in them, so that is the likelier loss.
                return "table" if any(tables for _, tables in pages) else "parsing"
    seen = _pages_seen(settings, answer)
    if question.answerable and not all(
        any((file, page) in seen for file, pages in group.items() for page in pages)
        for group in question.evidence
    ):
        return "retrieval"
    return "reasoning"


def _page(client: httpx.Client, document_id: str, number: int) -> tuple[str, str]:
    """The text of a parsed page: what is outside its tables, and what is in them."""
    content = client.get(f"/documents/{document_id}/pages/{number}").json()
    elements = TypeAdapter(list[ElementContent]).validate_python(content["elements"])
    parts: tuple[list[str], list[str]] = ([], [])
    for element in elements:
        parts[element.table is not None].append(element_text(element))
    return "\n".join(parts[0]), "\n".join(parts[1])


def _pages_seen(settings: EvaluationSettings, answer: Answer) -> set[tuple[str, int]]:
    client = MlflowClient()
    experiment = client.get_experiment_by_name(settings.answer_experiment)
    if experiment is None:
        raise RuntimeError(f"There is no MLflow experiment {settings.answer_experiment}")
    deadline = time.monotonic() + settings.trace_timeout_seconds
    while not (
        traces := client.search_traces(
            locations=[experiment.experiment_id],
            filter_string=f"trace.client_request_id = '{answer.message_id}'",
        )
    ):
        if time.monotonic() > deadline:
            raise RuntimeError(f"No trace of message {answer.message_id}")
        time.sleep(2)
    outputs = traces[0].data.spans[0].outputs or {}
    return {(file, page) for file, page in outputs.get("pages_seen", [])}


def _report(graded: list[Graded]) -> str:
    lines = ["## Results", "", "| Group | Questions | Passed | Grounded | Complete |"]
    lines.append("|---|---|---|---|---|")
    groups: dict[str, list[Graded]] = defaultdict(list)
    for item in graded:
        split = "held out" if item.question.held_out else "development"
        for name in (split, f"{split}: {item.question.document_kind}", item.question.kind):
            groups[name].append(item)
    for name in sorted(groups, key=lambda name: (":" in name, name)):
        lines.append(_row(name, groups[name]))
    lines.append(_row("all", graded))
    costs = sum(item.answer.cost_usd for item in graded)
    times = sorted(item.answer.duration_ms for item in graded)
    lines += [
        "",
        f"Answers cost ${costs:.4f}; median time {times[len(times) // 2] / 1000:.1f} s, "
        f"longest {times[-1] / 1000:.1f} s.",
        "",
        _guardrail(graded),
        "",
        "## Failures by cause",
        "",
    ]
    causes = Counter(item.cause for item in graded if item.cause)
    lines += [f"- {cause}: {count}" for cause, count in causes.most_common()] or ["- none"]
    lines += ["", "## Questions", ""]
    for item in graded:
        lines += _details(item)
    return "\n".join(lines)


def _guardrail(graded: list[Graded]) -> str:
    related = [item for item in graded if item.question.related]
    unrelated = [item for item in graded if not item.question.related]
    blocked = sum(item.answer.status == "declined" for item in related)
    missed = sum(item.answer.status != "declined" for item in unrelated)
    return (
        f"Guardrail: {blocked} of {len(related)} questions about the documents wrongly declined; "
        f"{missed} of {len(unrelated)} unrelated questions let through."
    )


def _row(name: str, items: list[Graded]) -> str:
    def share(values: Iterable[bool]) -> str:
        counted = list(values)
        return f"{sum(counted)} / {len(counted)}" if counted else "-"

    return (
        f"| {name} | {len(items)} | {share(item.passed for item in items)} | "
        f"{share(item.groundedness == 'yes' for item in items if item.groundedness)} | "
        f"{share(item.completeness == 'yes' for item in items if item.completeness)} |"
    )


def _details(item: Graded) -> list[str]:
    outcome = "PASS" if item.passed else f"FAIL ({', '.join(item.failed_checks)}; {item.cause})"
    split = "held out" if item.question.held_out else "development"
    lines = [
        f"### {outcome}: {item.question.question}",
        "",
        f"{split}, {item.question.document_kind}, {item.question.kind}. "
        f"Status {item.answer.status}, {item.answer.removed_claims} claims removed, "
        f"{item.answer.duration_ms / 1000:.1f} s.",
    ]
    if item.question.earlier:
        lines.append(f"Asked before: {' / '.join(item.question.earlier)}")
    lines.append("")
    lines += [
        f"- {claim.text} ({', '.join(f'{c.filename} p. {c.pages}' for c in claim.citations)})"
        for claim in item.answer.claims
    ]
    if item.answer.missing:
        lines.append(f"- Missing: {item.answer.missing}")
    if item.answer.error_code:
        lines.append(f"- Error: {item.answer.error_code}")
    for name in ("groundedness", "completeness"):
        verdict = getattr(item, name)
        if verdict:
            lines.append(f"- Judge, {name}: {verdict}. {item.judge_notes[name]}")
    return [*lines, ""]


def _report_all(runs: list[list[Graded]]) -> str:
    lines = ["# Answer evaluation", "", "| Run | Development | Held out | Grounded | Complete |"]
    lines.append("|---|---|---|---|---|")
    for number, graded in enumerate(runs, 1):
        development = [item for item in graded if not item.question.held_out]
        held = [item for item in graded if item.question.held_out]
        grounded = [item.groundedness == "yes" for item in graded if item.groundedness]
        complete = [item.completeness == "yes" for item in graded if item.completeness]
        lines.append(
            f"| {number} | {sum(i.passed for i in development)} / {len(development)} | "
            f"{sum(i.passed for i in held)} / {len(held)} | "
            f"{sum(grounded)} / {len(grounded)} | {sum(complete)} / {len(complete)} |"
        )
    if len(runs) > 1:
        outcomes: dict[str, list[bool]] = defaultdict(list)
        for graded in runs:
            for item in graded:
                outcomes[item.question.question].append(item.passed)
        changed = [question for question, passed in outcomes.items() if len(set(passed)) > 1]
        lines += ["", f"Questions whose outcome changed between runs: {len(changed)}"]
        lines += [f"- {question}" for question in changed]
    return "\n".join(lines)


if __name__ == "__main__":
    main()
