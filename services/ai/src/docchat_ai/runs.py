import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import openai
from docchat_core.auth import AuthUnavailableError
from docchat_core.conversations import (
    ACTIVE_MESSAGE_STATUSES,
    Conversation,
    Message,
    MessageStatus,
    StoredCitation,
    TokenUsage,
    Usage,
)
from docchat_core.database import SessionFactory
from docchat_core.events import (
    AnswerEvents,
    ChartEvent,
    ClaimEvent,
    DoneEvent,
    ErrorEvent,
    RefusalEvent,
)
from docchat_core.model_limits import SharedRateLimiter, TokenCounter
from docchat_core.tracing import trace
from langchain.agents.structured_output import StructuredOutputError
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from docchat_ai.agent import ConversationState, NoAnswerError, VerifiedAnswer
from docchat_ai.settings import AiSettings
from docchat_ai.tools import SignInExpiredError, ToolsConnector, ToolsUnavailableError
from docchat_ai.toolset import Toolset

logger = logging.getLogger(__name__)

NOTHING_FOUND = "The documents do not contain enough information to answer this question."
NOT_ABOUT_DOCUMENTS = "This question is not about your documents. Ask about what they contain."

_INVALID = ErrorEvent(
    code="invalid_answer", message="The answer could not be completed. Try asking again."
)
_FAILURES: dict[type[Exception], ErrorEvent] = {
    openai.RateLimitError: ErrorEvent(
        code="model_busy", message="The language model is busy. Try again in a minute."
    ),
    openai.OpenAIError: ErrorEvent(
        code="model_unavailable", message="The language model did not respond. Try again shortly."
    ),
    ToolsUnavailableError: ErrorEvent(
        code="search_unavailable",
        message="Your documents cannot be searched right now. Try again shortly.",
    ),
    SignInExpiredError: ErrorEvent(
        code="sign_in_expired", message="Your sign-in has expired. Sign in and ask again."
    ),
    AuthUnavailableError: ErrorEvent(
        code="sign_in_unavailable",
        message="Sign-in cannot be checked right now. Try again shortly.",
    ),
    StructuredOutputError: _INVALID,
    NoAnswerError: _INVALID,
    TimeoutError: ErrorEvent(
        code="timed_out", message="Answering took too long. Try a narrower question."
    ),
}
_UNEXPECTED = ErrorEvent(
    code="answer_failed", message="Something went wrong while answering. Try again."
)
_INTERRUPTED = ErrorEvent(
    code="interrupted", message="Answering was interrupted. Send the question again."
)


@dataclass
class Runs:
    """Answers questions in the background. Postgres holds the state of each one."""

    settings: AiSettings
    sessions: SessionFactory
    tools: ToolsConnector
    events: AnswerEvents
    limiter: SharedRateLimiter
    conversation: CompiledStateGraph[ConversationState, Toolset, Any, Any]
    checkpointer: BaseCheckpointSaver[Any]
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    def __post_init__(self) -> None:
        self._slots = asyncio.Semaphore(self.settings.max_concurrent_runs)

    async def start(self, message_id: UUID, user_token: str) -> bool:
        """Returns False if there is no such question waiting."""
        claimed = await self._claim(message_id)
        if claimed is None:
            return False
        task = asyncio.create_task(self._run(*claimed, user_token))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def fail_stale(self) -> None:
        """Ends questions whose replica stopped, so that their conversations can go on."""
        async with self.sessions.begin() as session:
            stale = await session.scalars(
                update(Message)
                .where(
                    Message.status.in_(ACTIVE_MESSAGE_STATUSES),
                    Message.updated_at < func.now() - self.settings.stale_run_after,
                )
                .values(
                    status=MessageStatus.FAILED,
                    error_code=_INTERRUPTED.code,
                    error_message=_INTERRUPTED.message,
                )
                .returning(Message.id)
            )
            message_ids = list(stale)
        for message_id in message_ids:
            logger.warning("Question %s was interrupted", message_id)
            await self.events.publish(message_id, _INTERRUPTED)

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _run(self, message: Message, owner_id: str, user_token: str) -> None:
        started = time.monotonic()
        counter = TokenCounter(self.limiter)
        work = asyncio.create_task(self._answer(message, owner_id, user_token, counter))
        heartbeat = asyncio.create_task(self._keep_alive(message.id, work.cancel))
        verified: VerifiedAnswer | None = None
        failure: ErrorEvent | None = None
        try:
            verified = await work
        except asyncio.CancelledError:
            work.cancel()
            # Cancelled by the user, or the service is stopping.
            failure = _INTERRUPTED
        except Exception as error:
            logger.exception("Question %s failed", message.id)
            failure = next(
                (event for kind, event in _FAILURES.items() if isinstance(error, kind)),
                _UNEXPECTED,
            )
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
        usage = self._usage(counter, started)
        await self._save(message.id, owner_id, verified, failure, usage)

    async def _answer(
        self, message: Message, owner_id: str, user_token: str, counter: TokenCounter
    ) -> VerifiedAnswer:
        token = await self.tools.exchange(user_token, owner_id)
        async with self.tools.connect(token) as library:
            toolset = Toolset(
                library=library,
                settings=self.settings,
                notify=lambda event: self.events.publish(message.id, event),
            )
            return await self._converse(message, owner_id, toolset, counter)

    async def _converse(
        self, message: Message, owner_id: str, toolset: Toolset, counter: TokenCounter
    ) -> VerifiedAnswer:
        config = RunnableConfig(
            configurable={"thread_id": str(message.conversation_id)}, callbacks=[counter]
        )
        with trace(
            "answer",
            request_id=str(message.id),
            session_id=str(message.conversation_id),
            user_id=owner_id,
            inputs={"question": message.question},
        ) as span:
            async with self._slots, asyncio.timeout(self.settings.run_timeout.total_seconds()):
                state = await self.conversation.ainvoke(
                    {"messages": [HumanMessage(message.question)]},
                    config,
                    context=toolset,
                    # A question that fails or is cancelled leaves no trace in the conversation.
                    durability="exit",
                )
                await self.checkpointer.aprune([str(message.conversation_id)])
            verified: VerifiedAnswer = state["answer"]
            span.set_outputs(
                {
                    "claims": [claim.text for claim in verified.claims],
                    "missing": verified.missing,
                    "removed_claims": verified.removed_claims,
                    "chart": verified.chart.title if verified.chart else None,
                    "pages_seen": toolset.evidence.pages_seen(),
                }
            )
            return verified

    async def _claim(self, message_id: UUID) -> tuple[Message, str] | None:
        async with self.sessions.begin() as session:
            message: Message | None = await session.scalar(
                update(Message)
                .where(Message.id == message_id, Message.status == MessageStatus.QUEUED)
                .values(status=MessageStatus.RUNNING, updated_at=func.now())
                .returning(Message)
            )
            if message is None:
                return None
            owner_id = await session.scalar(
                select(Conversation.owner_id).where(Conversation.id == message.conversation_id)
            )
        return (message, owner_id) if owner_id else None

    async def _keep_alive(self, message_id: UUID, cancel: Callable[[], object]) -> None:
        """Also notices when the user cancels, which any replica of the API may have recorded."""
        while True:
            await asyncio.sleep(self.settings.heartbeat_interval.total_seconds())
            try:
                async with self.sessions.begin() as session:
                    running = await session.scalar(
                        update(Message)
                        .where(Message.id == message_id, Message.status == MessageStatus.RUNNING)
                        .values(updated_at=func.now())
                        .returning(Message.id)
                    )
            except Exception:
                logger.exception("Could not record that question %s is running", message_id)
                continue
            if running is None:
                cancel()
                return

    async def _save(
        self,
        message_id: UUID,
        owner_id: str,
        verified: VerifiedAnswer | None,
        failure: ErrorEvent | None,
        usage: Usage,
    ) -> None:
        claims = verified.claims if verified else []
        missing = verified.missing if verified else None
        if verified and verified.declined:
            missing = missing or NOT_ABOUT_DOCUMENTS
        elif verified and (not claims or verified.coverage == "none"):
            missing = missing or NOTHING_FOUND
        status = _status(verified, missing)
        async with self.sessions.begin() as session:
            tokens = usage.input_tokens + usage.output_tokens
            # The API counts the question when it is asked; its tokens are known only now.
            await session.execute(
                insert(TokenUsage)
                .values(message_id=message_id, owner_id=owner_id, tokens=tokens)
                .on_conflict_do_update(
                    index_elements=[TokenUsage.message_id], set_={"tokens": tokens}
                )
            )
            message = await session.get(Message, message_id, with_for_update=True)
            if message is None:
                return
            # What was used is recorded for a cancelled question too.
            message.model = self.settings.model_name
            for name, value in usage.model_dump().items():
                setattr(message, name, value)
            if message.status is not MessageStatus.RUNNING:
                return
            message.status = status
            message.claims = [claim.text for claim in claims]
            message.missing = missing
            message.removed_claims = verified.removed_claims if verified else 0
            chart = verified.chart if verified else None
            message.chart = chart.model_dump(mode="json") if chart else None
            if failure:
                message.error_code, message.error_message = failure.code, failure.message
            session.add_all(
                StoredCitation(
                    message_id=message_id,
                    claim=number,
                    position=position,
                    document_id=citation.document_id,
                    content=citation.model_dump(mode="json"),
                )
                for number, claim in enumerate(claims)
                for position, citation in enumerate(claim.citations)
            )
        for number, claim in enumerate(claims):
            await self.events.publish(
                message_id, ClaimEvent(position=number, text=claim.text, citations=claim.citations)
            )
        if chart:
            await self.events.publish(message_id, ChartEvent(chart=chart))
        if missing:
            await self.events.publish(message_id, RefusalEvent(reason=missing))
        await self.events.publish(
            message_id,
            failure
            or DoneEvent(
                outcome=status,
                removed_claims=verified.removed_claims if verified else 0,
                usage=usage,
            ),
        )

    def _usage(self, counter: TokenCounter, started: float) -> Usage:
        settings = self.settings
        new_input = counter.input_tokens - counter.cached_input_tokens
        cost = (
            new_input * settings.model_input_price
            + counter.cached_input_tokens * settings.model_cached_input_price
            + counter.output_tokens * settings.model_output_price
        )
        return Usage(
            model_calls=counter.calls,
            input_tokens=counter.input_tokens,
            cached_input_tokens=counter.cached_input_tokens,
            output_tokens=counter.output_tokens,
            cost_usd=cost / 1_000_000,
            duration_ms=round((time.monotonic() - started) * 1000),
        )


def _status(verified: VerifiedAnswer | None, missing: str | None) -> MessageStatus:
    if verified is None:
        return MessageStatus.FAILED
    if verified.declined:
        return MessageStatus.DECLINED
    # Related facts around an answer that is missing do not make it a partial answer.
    if not verified.claims or verified.coverage == "none":
        return MessageStatus.REFUSED
    return MessageStatus.PARTLY_ANSWERED if missing else MessageStatus.ANSWERED
