import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

from docchat_core.conversations import Claim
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
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.channels import UntrackedValue
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from docchat_ai.prompts import ANSWER_PROMPT, LAST_CALL, REPAIR
from docchat_ai.schemas import ProposedAnswer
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
    model: BaseChatModel, settings: AiSettings, checkpointer: BaseCheckpointSaver[Any]
) -> CompiledStateGraph[ConversationState, Toolset, Any, Any]:
    summarizer = SummarizationMiddleware(
        model,
        trigger=("tokens", settings.history_max_tokens),
        keep=("messages", settings.history_kept_messages),
    )

    async def summarise(state: ConversationState, runtime: Runtime[Toolset]) -> dict[str, Any]:
        return await summarizer.abefore_model(state, runtime) or {}  # type: ignore[arg-type]

    async def answer(state: ConversationState, runtime: Runtime[Toolset]) -> dict[str, Any]:
        verified = await _answer(model, settings, runtime.context, state["messages"])
        text = "\n".join([*(claim.text for claim in verified.claims), verified.missing or ""])
        return {"messages": [AIMessage(text.strip())], "answer": verified}

    graph = StateGraph(ConversationState, context_schema=Toolset)
    graph.add_node("summarise", summarise)
    graph.add_node("answer", answer)
    graph.add_edge(START, "summarise")
    graph.add_edge("summarise", "answer")
    graph.add_edge("answer", END)
    return graph.compile(checkpointer=checkpointer)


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

    async def ask(messages: list[AnyMessage]) -> tuple[list[AnyMessage], CheckedAnswer]:
        # Steps are bounded by the number of model calls, not by the graph.
        config = RunnableConfig(recursion_limit=10 * settings.max_model_calls)
        state = await agent.ainvoke({"messages": [*messages]}, config)
        proposed = state.get("structured_response")
        if not isinstance(proposed, ProposedAnswer):
            raise NoAnswerError
        await toolset.notify(StatusEvent(stage=AnswerStage.CHECKING))
        checked = check_answer(proposed, toolset.evidence, question)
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
    return VerifiedAnswer(checked.claims, checked.missing, len(checked.problems))
