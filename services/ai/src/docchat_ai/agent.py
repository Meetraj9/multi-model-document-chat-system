import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

from docchat_core.conversations import Chart, Claim
from docchat_core.events import AnswerStage, StatusEvent
from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    SummarizationMiddleware,
)
from langchain.agents.structured_output import ProviderStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.channels import UntrackedValue
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from docchat_ai.charts import ChartRules
from docchat_ai.prompts import ANSWER_PROMPT, GUARD_PROMPT, LAST_CALL, REPAIR
from docchat_ai.schemas import Coverage, ProposedAnswer, Relevance
from docchat_ai.settings import AiSettings
from docchat_ai.toolset import Toolset
from docchat_ai.verification import CheckedAnswer, check_answer

logger = logging.getLogger(__name__)


class NoAnswerError(Exception):
    """The model did not produce an answer in the agreed structure."""


@dataclass(frozen=True)
class VerifiedAnswer:
    claims: list[Claim]
    missing: str | None
    removed_claims: int
    coverage: Coverage
    chart: Chart | None = None
    declined: bool = False


class ConversationState(MessagesState):
    """Only questions and verified answers are kept, never the text the tools returned."""

    answer: Annotated[VerifiedAnswer, UntrackedValue]


class AnswerOnLastCall(AgentMiddleware[Any, None]):
    """Makes the model answer with what it has, once it has used its number of calls."""

    def __init__(self, max_calls: int) -> None:
        super().__init__()
        self._max_calls = max_calls
        self._calls = 0

    async def awrap_model_call(
        self,
        request: ModelRequest[None],
        handler: Callable[[ModelRequest[None]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        self._calls += 1
        if self._calls >= self._max_calls:
            request = request.override(
                tools=[], messages=[*request.messages, HumanMessage(LAST_CALL)]
            )
        return await handler(request)


def build_conversation(
    model: BaseChatModel,
    guard_model: BaseChatModel,
    settings: AiSettings,
    checkpointer: BaseCheckpointSaver[Any],
) -> CompiledStateGraph[ConversationState, Toolset, Any, Any]:
    summarizer = SummarizationMiddleware(
        model,
        trigger=("tokens", settings.history_max_tokens),
        keep=("messages", settings.history_kept_messages),
    )

    async def summarise(state: ConversationState, runtime: Runtime[Toolset]) -> dict[str, Any]:
        return await summarizer.abefore_model(state, runtime) or {}  # type: ignore[arg-type]

    async def guard(state: ConversationState, runtime: Runtime[Toolset]) -> dict[str, Any]:
        relevance = await _judge_relevance(
            guard_model, settings, runtime.context, state["messages"]
        )
        if relevance.relevant:
            return {}
        declined = VerifiedAnswer([], relevance.reason or None, 0, "none", declined=True)
        return {"messages": [AIMessage(relevance.reason)], "answer": declined}

    def after_guard(state: ConversationState) -> str:
        answer = state.get("answer")
        return END if answer is not None and answer.declined else "answer"

    async def answer(state: ConversationState, runtime: Runtime[Toolset]) -> dict[str, Any]:
        verified = await _answer(model, settings, runtime.context, state["messages"])
        text = "\n".join([*(claim.text for claim in verified.claims), verified.missing or ""])
        return {"messages": [AIMessage(text.strip())], "answer": verified}

    graph = StateGraph(ConversationState, context_schema=Toolset)
    graph.add_node("summarise", summarise)
    graph.add_node("guard", guard)
    graph.add_node("answer", answer)
    graph.add_edge(START, "summarise")
    graph.add_edge("summarise", "guard")
    graph.add_conditional_edges("guard", after_guard, ["answer", END])
    graph.add_edge("answer", END)
    return graph.compile(checkpointer=checkpointer)


async def _judge_relevance(
    model: BaseChatModel, settings: AiSettings, toolset: Toolset, history: list[AnyMessage]
) -> Relevance:
    library, user_id = toolset.library, toolset.user_id
    documents = await library.list_documents(user_id=user_id)
    opening = settings.guard_opening_characters
    listed = "\n".join(
        f"- {document.filename}: "
        + "".join(f"{detail.name}: {detail.value}; " for detail in document.details)
        + document.opening[:opening]
        for document in documents[: settings.guard_max_documents]
    )
    found = await library.search(
        user_id=user_id,
        query=str(history[-1].content),
        document_ids=None,
        kinds=None,
        limit=settings.guard_passages,
    )
    shown = settings.guard_passage_characters
    passages = "\n".join(
        f"- {item.passage.filename}, page {item.passage.page}: {item.passage.text[:shown]}"
        for item in found
    )
    context = (
        f"The user's documents:\n{listed or 'None yet.'}\n\n"
        f"Passages that a search for the question found:\n{passages or 'None.'}"
    )
    judge = model.with_structured_output(Relevance, strict=True)
    relevance = await judge.ainvoke([SystemMessage(GUARD_PROMPT), HumanMessage(context), *history])
    if not isinstance(relevance, Relevance):
        raise NoAnswerError
    return relevance


async def _answer(
    model: BaseChatModel, settings: AiSettings, toolset: Toolset, history: list[AnyMessage]
) -> VerifiedAnswer:
    agent = create_agent(
        model,
        toolset.tools(),
        system_prompt=ANSWER_PROMPT,
        middleware=[AnswerOnLastCall(settings.max_model_calls)],
        response_format=ProviderStrategy(ProposedAnswer, strict=True),
    )
    question = str(history[-1].content)
    charts = ChartRules(settings.chart_schema_url, settings.chart_max_points)

    async def ask(messages: list[AnyMessage]) -> tuple[list[AnyMessage], CheckedAnswer]:
        # Steps are bounded by the number of model calls, not by the graph.
        config = RunnableConfig(recursion_limit=10 * settings.max_model_calls)
        state = await agent.ainvoke({"messages": [*messages]}, config)
        proposed = state.get("structured_response")
        if not isinstance(proposed, ProposedAnswer):
            raise NoAnswerError
        await toolset.notify(StatusEvent(stage=AnswerStage.CHECKING))
        checked = check_answer(proposed, toolset.evidence, question, charts)
        for problem in checked.problems:
            logger.warning("A claim failed verification: %s", problem)
        return state["messages"], checked

    await toolset.notify(StatusEvent(stage=AnswerStage.THINKING))
    messages, checked = await ask(history)
    if checked.problems:
        problems = "\n".join(f"- {item.claim}\n  {item.reason}" for item in checked.problems)
        _, repaired = await ask([*messages, HumanMessage(REPAIR.format(problems=problems))])
        # A repair that proves nothing must not cost the claims that were already proven.
        if repaired.claims or not checked.claims:
            checked = repaired
    return VerifiedAnswer(
        checked.claims, checked.missing, len(checked.problems), checked.coverage, checked.chart
    )
