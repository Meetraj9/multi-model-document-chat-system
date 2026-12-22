import asyncio
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from io import BytesIO
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import openai
import pytest
from docchat_ai.agent import build_conversation
from docchat_ai.checkpoints import delete_orphans, open_checkpointer
from docchat_ai.runs import Runs
from docchat_ai.settings import AiSettings
from docchat_ai.tools import ToolCallError, ToolsConnector
from docchat_api import conversations
from docchat_api.ai import AiClient, AiUnavailableError
from docchat_api.limits import LimitReachedError
from docchat_api.resources import Resources
from docchat_api.settings import ApiSettings
from docchat_core.chunks import Chunk, ChunkKind
from docchat_core.content import ElementKind, Region
from docchat_core.conversations import Conversation, Message, MessageStatus, TokenUsage
from docchat_core.database import SessionFactory
from docchat_core.documents import (
    Document,
    DocumentStatus,
    Element,
    MediaType,
    Page,
    PageStatus,
    Table,
)
from docchat_core.events import AnswerEvent, AnswerEvents, ClaimEvent, DoneEvent, ErrorEvent
from docchat_core.index import ChunkIndex, IndexedChunk
from docchat_core.model_limits import SharedRateLimiter
from docchat_core.settings import CoreSettings
from docchat_core.storage import FileStorage
from docchat_core.tables import ColumnKind, TableColumn, TablePlace, TableValue, write_table
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import delete, func, select, text, update

from .conftest import StartMcp, database_url
from .identity import Identity, SignedInUser

REGION = Region(left=0.1, top=0.1, right=0.9, bottom=0.2)

type Reply = Callable[[list[BaseMessage]], AIMessage]


class ScriptedModel(BaseChatModel):
    """Replies from a function of the conversation so far, in place of a language model."""

    reply: Any
    delay: float = 0
    tools_offered: list[int]
    # What the relevance check decides.
    relevant: bool = True

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **_: Any) -> Any:
        self.tools_offered.append(len(tools))
        return self

    def with_structured_output(self, schema: Any, **_: Any) -> Any:
        reason = "" if self.relevant else "Ask about your documents."

        async def decide(_: list[BaseMessage]) -> Any:
            return schema.model_validate({"relevant": self.relevant, "reason": reason})

        return RunnableLambda(decide)

    def _generate(self, *_: Any, **__: Any) -> ChatResult:
        raise NotImplementedError

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **_: Any,
    ) -> ChatResult:
        await asyncio.sleep(self.delay)
        message = cast(Reply, self.reply)(messages)
        message.usage_metadata = {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}
        return ChatResult(generations=[ChatGeneration(message=message)])


def call(name: str, **arguments: object) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": arguments, "id": uuid4().hex}])


def answer(
    *claims: tuple[str, str, str | None],
    missing: str | None = None,
    coverage: str | None = None,
    chart: dict[str, object] | None = None,
) -> AIMessage:
    covered = "none" if not claims else "part" if missing else "all"
    return AIMessage(
        json.dumps(
            {
                "claims": [
                    {"text": claim, "citations": [{"source": source, "quote": quote}]}
                    for claim, source, quote in claims
                ],
                "missing": missing,
                "coverage": coverage or covered,
                "chart": chart,
            }
        )
    )


def results(messages: list[BaseMessage]) -> list[str]:
    """What the tools returned for the current question."""
    found: list[str] = []
    for message in messages:
        if isinstance(message, HumanMessage) and "could not be verified" not in str(
            message.content
        ):
            found = []
        elif isinstance(message, ToolMessage):
            found.append(str(message.content))
    return found


def question(messages: list[BaseMessage]) -> str:
    return next(str(m.content) for m in reversed(messages) if isinstance(m, HumanMessage))


def read_stock(messages: list[BaseMessage]) -> AIMessage:
    """Finds the passage and quotes the number that it holds."""
    found = results(messages)
    if not found:
        return call("search_documents", query="bolts in stock")
    quote = next(line for line in found[-1].splitlines() if "bolts are in stock" in line)
    return answer((quote, "S1", quote))


@pytest.fixture
async def mcp_url(start_mcp: StartMcp) -> str:
    return await start_mcp()


@pytest.fixture
def ai_settings(
    settings: CoreSettings, sessions: SessionFactory, identity: Identity, mcp_url: str
) -> AiSettings:
    return AiSettings(
        **settings.model_dump(exclude={"database_url"}),
        database_url=database_url(sessions),
        openai_api_key=SecretStr("unused"),
        heartbeat_interval=0.1,  # type: ignore[arg-type]
        max_model_calls=6,
        mcp_url=mcp_url,
        auth_token_url=identity.token_url,
    )


@pytest.fixture
async def redis(settings: CoreSettings) -> AsyncIterator[Redis]:
    redis = Redis.from_url(str(settings.redis_url))
    yield redis
    await redis.aclose()


@pytest.fixture
async def checkpointer(ai_settings: AiSettings) -> AsyncIterator[AsyncPostgresSaver]:
    async with open_checkpointer(ai_settings) as checkpointer:
        yield checkpointer


type MakeRuns = Callable[..., Runs]


@pytest.fixture
async def make_runs(
    ai_settings: AiSettings,
    sessions: SessionFactory,
    storage: FileStorage,
    index: ChunkIndex,
    redis: Redis,
    checkpointer: AsyncPostgresSaver,
) -> AsyncIterator[MakeRuns]:
    started: list[Runs] = []

    def make(reply: Reply, delay: float = 0, relevant: bool = True, **changes: object) -> Runs:
        settings = ai_settings.model_copy(update=changes)
        model = ScriptedModel(reply=reply, delay=delay, tools_offered=[], relevant=relevant)
        runs = Runs(
            settings=settings,
            sessions=sessions,
            tools=ToolsConnector(settings),
            events=AnswerEvents(redis),
            limiter=SharedRateLimiter(redis, name=uuid4().hex, requests=1_000, tokens=1_000_000),
            conversation=build_conversation(model, model, settings, checkpointer),
            checkpointer=checkpointer,
        )
        started.append(runs)
        return runs

    yield make
    for runs in started:
        await runs.stop()


@pytest.fixture
async def resources(
    settings: CoreSettings,
    sessions: SessionFactory,
    storage: FileStorage,
    index: ChunkIndex,
    redis: Redis,
) -> AsyncIterator[Resources]:
    ai = AiClient("http://127.0.0.1:9", timeout_seconds=1)
    yield Resources(
        settings=ApiSettings(
            **settings.model_dump(), ai_url="http://127.0.0.1:9", event_poll_seconds=0.2
        ),
        sessions=sessions,
        storage=storage,
        broker=cast(Any, None),
        events=cast(Any, None),
        index=index,
        answers=AnswerEvents(redis),
        ai=ai,
        verifier=cast(Any, None),
    )
    await ai.close()


async def add_document(
    runs: Runs,
    index: ChunkIndex,
    storage: FileStorage,
    *,
    owner: SignedInUser,
    passage: str,
    filename: str = "stock.pdf",
) -> tuple[UUID, UUID]:
    """A finished document with one passage and one table of two rows."""
    document = Document(
        id=uuid4(),
        owner_id=owner.subject,
        filename=filename,
        media_type=MediaType.PDF,
        size_bytes=1,
        sha256=uuid4().hex,
        status=DocumentStatus.COMPLETED,
        page_count=1,
    )
    table = Table(
        id=uuid4(),
        document_id=document.id,
        position=0,
        title="Stock by month",
        columns=[
            TableColumn(name="Item", kind=ColumnKind.TEXT).model_dump(),
            TableColumn(name="May", kind=ColumnKind.NUMBER).model_dump(),
            TableColumn(name="June", kind=ColumnKind.NUMBER).model_dump(),
        ],
        places=[TablePlace(page=1, region=REGION).model_dump()],
        row_count=2,
        scale=None,
        flags=[],
    )
    rows = [("Bolts", 200.0, 250.0), ("Nuts", 80.0, 60.0)]
    values = [
        TableValue(
            row=row,
            column=column,
            section=None,
            text=str(value),
            value=value if isinstance(value, float) else None,
            unit=None,
            page=1,
            region=REGION,
        )
        for row, cells in enumerate(rows)
        for column, value in enumerate(cells)
    ]
    chunk = Chunk(
        id=uuid4(),
        document_id=document.id,
        position=0,
        page=1,
        kind=ChunkKind.TEXT,
        heading_path=[],
        text=passage,
        regions=[REGION.model_dump()],
        table_id=table.id,
        content_key=uuid4().hex,
    )
    async with runs.sessions.begin() as session:
        session.add(document)
        await session.flush()
        session.add(Page(document_id=document.id, number=1, status=PageStatus.PARSED))
        await session.flush()
        session.add(
            Element(
                document_id=document.id,
                page_number=1,
                position=0,
                kind=ElementKind.TEXT,
                text=passage,
                left=0.1,
                top=0.1,
                right=0.9,
                bottom=0.2,
            )
        )
        session.add_all([table, chunk])
    await storage.upload(
        table.values_key, BytesIO(write_table(values)), "application/vnd.apache.parquet"
    )
    await index.add(
        [
            IndexedChunk(
                id=chunk.id,
                user_id=owner.subject,
                document_id=document.id,
                page=1,
                kind=chunk.kind,
                content_key=chunk.content_key,
                text=passage,
            )
        ]
    )
    return document.id, table.id


@dataclass(frozen=True)
class Chat:
    id: UUID
    user: SignedInUser


async def new_conversation(runs: Runs, owner: SignedInUser) -> Chat:
    conversation = Conversation(owner_id=owner.subject, title="t")
    async with runs.sessions.begin() as session:
        session.add(conversation)
    return Chat(conversation.id, owner)


async def ask(runs: Runs, chat: Chat, words: str) -> UUID:
    message = Message(conversation_id=chat.id, question=words)
    async with runs.sessions.begin() as session:
        session.add(message)
    assert await runs.start(message.id, chat.user.token)
    return message.id


async def finished(runs: Runs, message_id: UUID) -> Message:
    while True:
        async with runs.sessions() as session:
            message = await session.get_one(Message, message_id)
        if message.status not in (MessageStatus.QUEUED, MessageStatus.RUNNING):
            return message
        await asyncio.sleep(0.02)


async def events_of(runs: Runs, message_id: UUID) -> list[AnswerEvent]:
    """The events up to the one that ends the answer, which is where a client stops."""
    while True:
        received: list[AnswerEvent] = []
        async for _, event in runs.events.read(message_id, "0-0", 1_000):
            received.append(event)
            if isinstance(event, DoneEvent | ErrorEvent):
                return received


async def test_an_answer_is_streamed_stored_and_counted(
    make_runs: MakeRuns, index: ChunkIndex, identity: Identity, storage: FileStorage
) -> None:
    runs, owner = make_runs(read_stock), await identity.new_user()
    document_id, _ = await add_document(
        runs, index, storage, owner=owner, passage="Today 731 bolts are in stock."
    )
    message_id = await ask(runs, await new_conversation(runs, owner), "How many bolts are there?")
    message = await finished(runs, message_id)
    assert message.status is MessageStatus.ANSWERED
    assert (message.model_calls, message.input_tokens, message.output_tokens) == (2, 200, 20)
    assert message.cost_usd > 0

    received = await events_of(runs, message_id)
    (claim,) = [event for event in received if isinstance(event, ClaimEvent)]
    assert claim.text == "Today 731 bolts are in stock."
    assert claim.citations[0].document_id == document_id
    assert claim.citations[0].places == [TablePlace(page=1, region=REGION)]
    assert isinstance(received[-1], DoneEvent)


async def test_a_calculation_on_a_table_is_cited(
    make_runs: MakeRuns,
    index: ChunkIndex,
    resources: Resources,
    identity: Identity,
    storage: FileStorage,
) -> None:
    def reply(messages: list[BaseMessage]) -> AIMessage:
        found = results(messages)
        steps = [
            call("search_documents", query="stock"),
            call("describe_table", table="T1"),
            call(
                "query_tables",
                tables=["T1"],
                sql="""SELECT ("June" / "May" - 1) * 100 FROM T1 WHERE "Item" = 'Bolts'""",
            ),
            answer(("Bolts grew by 25%.", "Q1", None)),
        ]
        return steps[len(found)]

    runs, owner = make_runs(reply), await identity.new_user()
    _, table_id = await add_document(runs, index, storage, owner=owner, passage="Stock of items.")
    message = await finished(
        runs, await ask(runs, await new_conversation(runs, owner), "How did bolts grow?")
    )
    assert message.status is MessageStatus.ANSWERED
    (claim,) = (await conversations.load_claims(resources, [message]))[message.id]
    (citation,) = claim.citations
    assert citation.table_id == table_id
    assert citation.result is not None
    assert citation.result.rows == [[25.0]]


async def test_a_chart_draws_a_cited_query_result(
    make_runs: MakeRuns,
    index: ChunkIndex,
    resources: Resources,
    identity: Identity,
    storage: FileStorage,
) -> None:
    sql = """SELECT "Item", "May", "June" FROM T1"""
    drawn = {
        "source": "Q1",
        "mark": "bar",
        "x": "Item",
        "y": "June",
        "color": None,
        "title": "June",
    }

    def reply(messages: list[BaseMessage]) -> AIMessage:
        steps = [
            call("search_documents", query="stock"),
            call("describe_table", table="T1"),
            call("query_tables", tables=["T1"], sql=sql),
            answer(("There were 250 bolts in June.", "Q1", None), chart=drawn),
        ]
        return steps[len(results(messages))]

    runs, owner = make_runs(reply), await identity.new_user()
    await add_document(runs, index, storage, owner=owner, passage="Stock of items.")
    message_id = await ask(runs, await new_conversation(runs, owner), "Show the stock in June.")
    message = await finished(runs, message_id)
    assert message.chart is not None
    assert message.chart["spec"]["mark"]["type"] == "bar"
    assert {"Item": "Bolts", "May": 200.0, "June": 250.0} in message.chart["spec"]["data"]["values"]
    names = [type(event).__name__ for event in await events_of(runs, message_id)]
    assert names.index("ChartEvent") > names.index("ClaimEvent")


async def test_an_altered_number_is_never_shown(
    make_runs: MakeRuns, index: ChunkIndex, identity: Identity, storage: FileStorage
) -> None:
    def reply(messages: list[BaseMessage]) -> AIMessage:
        if not results(messages):
            return call("search_documents", query="bolts in stock")
        return answer(("There are 713 bolts.", "S1", "Today 731 bolts are in stock"))

    runs, owner = make_runs(reply), await identity.new_user()
    await add_document(runs, index, storage, owner=owner, passage="Today 731 bolts are in stock.")
    message_id = await ask(runs, await new_conversation(runs, owner), "How many bolts are there?")
    message = await finished(runs, message_id)
    assert message.status is MessageStatus.REFUSED
    assert (message.claims, message.removed_claims) == ([], 1)
    assert all("713" not in event.model_dump_json() for event in await events_of(runs, message_id))


async def test_a_wrong_claim_can_be_corrected_once(
    make_runs: MakeRuns, index: ChunkIndex, identity: Identity, storage: FileStorage
) -> None:
    def reply(messages: list[BaseMessage]) -> AIMessage:
        if not results(messages):
            return call("search_documents", query="bolts in stock")
        number = 731 if "713" in question(messages) else 713
        return answer((f"There are {number} bolts.", "S1", "Today 731 bolts are in stock"))

    runs, owner = make_runs(reply), await identity.new_user()
    await add_document(runs, index, storage, owner=owner, passage="Today 731 bolts are in stock.")
    message = await finished(
        runs, await ask(runs, await new_conversation(runs, owner), "How many bolts are there?")
    )
    assert message.claims == ["There are 731 bolts."]
    assert message.removed_claims == 0


async def test_an_unanswerable_question_is_refused_with_a_reason(
    make_runs: MakeRuns, index: ChunkIndex, identity: Identity
) -> None:
    runs = make_runs(lambda _: answer(missing="The price of bolts is not given."))
    message = await finished(
        runs,
        await ask(
            runs, await new_conversation(runs, await identity.new_user()), "What do bolts cost?"
        ),
    )
    assert message.status is MessageStatus.REFUSED
    assert message.missing == "The price of bolts is not given."


async def test_a_question_unrelated_to_the_documents_is_declined(
    make_runs: MakeRuns, identity: Identity
) -> None:
    def reply(_: list[BaseMessage]) -> AIMessage:
        raise AssertionError("A declined question must not reach the agent.")

    runs = make_runs(reply, relevant=False)
    message = await finished(
        runs,
        await ask(
            runs, await new_conversation(runs, await identity.new_user()), "Write me a poem."
        ),
    )
    assert message.status is MessageStatus.DECLINED
    assert message.missing == "Ask about your documents."
    assert message.claims == []


async def test_related_facts_alone_make_a_refusal(
    make_runs: MakeRuns, index: ChunkIndex, identity: Identity, storage: FileStorage
) -> None:
    def reply(messages: list[BaseMessage]) -> AIMessage:
        if not results(messages):
            return call("search_documents", query="bolts")
        return answer(
            ("There are 731 bolts.", "S1", "Today 731 bolts are in stock"),
            missing="The price of bolts is not given.",
            coverage="none",
        )

    runs, owner = make_runs(reply), await identity.new_user()
    await add_document(runs, index, storage, owner=owner, passage="Today 731 bolts are in stock.")
    message = await finished(
        runs, await ask(runs, await new_conversation(runs, owner), "What do bolts cost?")
    )
    assert message.status is MessageStatus.REFUSED
    assert message.claims == ["There are 731 bolts."]


async def test_documents_that_are_not_ready_are_named_as_such(
    make_runs: MakeRuns, sessions: SessionFactory, identity: Identity
) -> None:
    owner = await identity.new_user()
    async with sessions.begin() as session:
        for name, status in (("a", DocumentStatus.PARSING), ("b", DocumentStatus.FAILED)):
            session.add(
                Document(
                    owner_id=owner.subject,
                    filename=f"{name}.pdf",
                    media_type=MediaType.PDF,
                    size_bytes=1,
                    sha256=uuid4().hex * 2,
                    status=status,
                )
            )
    seen: list[str] = []

    def reply(messages: list[BaseMessage]) -> AIMessage:
        seen[:] = results(messages)
        return answer(missing="It is not ready.") if seen else call("list_documents")

    runs = make_runs(reply)
    message = await finished(runs, await ask(runs, await new_conversation(runs, owner), "What?"))
    assert message.status is MessageStatus.REFUSED
    assert seen == [
        "a.pdf cannot be used yet: it is being processed.\n"
        "b.pdf cannot be used: it could not be read."
    ]


async def test_tools_never_reach_another_users_documents(
    make_runs: MakeRuns, index: ChunkIndex, identity: Identity, storage: FileStorage
) -> None:
    seen: list[str] = []

    def reply(messages: list[BaseMessage]) -> AIMessage:
        found = results(messages)
        seen.extend(found[len(seen) :])
        steps = [
            call("list_documents"),
            call("search_documents", query="secret bolts"),
            call("get_page", document="D1", page=1),
            call("query_tables", tables=["T1"], sql="SELECT * FROM T1"),
            answer(missing="Nothing."),
        ]
        return steps[len(found)]

    runs = make_runs(reply)
    document_id, table_id = await add_document(
        runs, index, storage, owner=await identity.new_user(), passage="Secret bolts."
    )
    intruder = await identity.new_user()
    await finished(runs, await ask(runs, await new_conversation(runs, intruder), "What is there?"))
    assert len(seen) == 4
    assert all("secret bolts." not in text.lower() for text in seen)
    # Not even with the other document's real ids, over MCP with the intruder's own token.
    token = await runs.tools.exchange(intruder.token, intruder.subject)
    async with runs.tools.connect(token) as tools:
        with pytest.raises(ToolCallError):
            await tools.get_page(document_id=document_id, page=1)
        with pytest.raises(ToolCallError):
            await tools.get_table(table_id=table_id)
        with pytest.raises(ToolCallError):
            await tools.query(tables={"T": table_id}, sql="SELECT * FROM T")


async def test_many_users_can_ask_at_once(
    make_runs: MakeRuns, index: ChunkIndex, identity: Identity, storage: FileStorage
) -> None:
    runs = make_runs(read_stock, delay=0.05)
    owners = list(await asyncio.gather(*(identity.new_user() for _ in range(8))))
    for number, owner in enumerate(owners):
        await add_document(
            runs, index, storage, owner=owner, passage=f"Today {1000 + number} bolts are in stock."
        )
    asked = [
        await ask(runs, await new_conversation(runs, owner), "How many bolts?") for owner in owners
    ]
    answers = await asyncio.gather(*(finished(runs, message_id) for message_id in asked))
    assert [message.claims for message in answers] == [
        [f"Today {1000 + number} bolts are in stock."] for number in range(len(owners))
    ]


async def test_a_restart_keeps_the_conversation_but_not_document_text(
    make_runs: MakeRuns, index: ChunkIndex, identity: Identity, storage: FileStorage
) -> None:
    runs, owner = make_runs(read_stock), await identity.new_user()
    await add_document(
        runs,
        index,
        storage,
        owner=owner,
        passage="Today 731 bolts are in stock.\nThe code is walrus.",
    )
    conversation_id = await new_conversation(runs, owner)
    await finished(runs, await ask(runs, conversation_id, "How many bolts?"))

    histories: list[list[str]] = []

    def remember(messages: list[BaseMessage]) -> AIMessage:
        histories.append([str(message.content) for message in messages[1:]])
        return answer(missing="Nothing.")

    restarted = make_runs(remember)
    await finished(restarted, await ask(restarted, conversation_id, "And nuts?"))
    assert histories == [["How many bolts?", "Today 731 bolts are in stock.", "And nuts?"]]
    async with runs.sessions() as session:
        stored = await session.scalar(
            text(
                "SELECT count(*) FROM checkpoints.checkpoint_blobs WHERE thread_id = :thread "
                "AND position('walrus'::bytea IN blob) > 0"
            ),
            {"thread": str(conversation_id)},
        )
    assert stored == 0


async def test_a_long_conversation_is_summarised(make_runs: MakeRuns, identity: Identity) -> None:
    lengths: list[int] = []

    def reply(messages: list[BaseMessage]) -> AIMessage:
        if len(messages) == 1:
            return AIMessage("They spoke about bolts.")
        lengths.append(len(messages))
        return answer(missing="Nothing. " + "word " * 40)

    runs = make_runs(reply, history_max_tokens=300, history_kept_messages=2)
    conversation_id = await new_conversation(runs, await identity.new_user())
    for number in range(8):
        message = await finished(runs, await ask(runs, conversation_id, f"Question {number}?"))
        assert message.status is MessageStatus.REFUSED
    assert max(lengths) < 12


async def test_a_cancelled_question_stops_and_leaves_the_conversation_usable(
    make_runs: MakeRuns, resources: Resources, identity: Identity
) -> None:
    runs = make_runs(lambda _: answer(missing="Nothing."), delay=0.5)
    conversation_id = await new_conversation(runs, await identity.new_user())
    message_id = await ask(runs, conversation_id, "A question")
    await conversations.cancel(resources, message_id)
    received = await events_of(runs, message_id)
    assert isinstance(received[-1], DoneEvent)
    assert received[-1].outcome is MessageStatus.CANCELLED
    await asyncio.sleep(0.7)
    assert (await finished(runs, message_id)).status is MessageStatus.CANCELLED
    after = await finished(runs, await ask(runs, conversation_id, "Another"))
    assert after.status is MessageStatus.REFUSED


async def test_a_busy_model_ends_the_question_with_a_clear_reason(
    make_runs: MakeRuns, identity: Identity
) -> None:
    def reply(_: list[BaseMessage]) -> AIMessage:
        response = httpx.Response(429, request=httpx.Request("POST", "http://model"))
        raise openai.RateLimitError("slow down", response=response, body=None)

    runs = make_runs(reply)
    conversation_id = await new_conversation(runs, await identity.new_user())
    message_id = await ask(runs, conversation_id, "A question")
    message = await finished(runs, message_id)
    assert (message.status, message.error_code) == (MessageStatus.FAILED, "model_busy")
    assert isinstance((await events_of(runs, message_id))[-1], ErrorEvent)


async def test_an_answer_without_the_agreed_structure_fails(
    make_runs: MakeRuns, identity: Identity
) -> None:
    runs = make_runs(lambda _: AIMessage("Just some words"))
    message = await finished(
        runs, await ask(runs, await new_conversation(runs, await identity.new_user()), "A question")
    )
    assert message.error_code == "invalid_answer"


async def test_the_model_must_answer_on_its_last_call(
    make_runs: MakeRuns, identity: Identity
) -> None:
    def reply(messages: list[BaseMessage]) -> AIMessage:
        if "No more tools" in question(messages):
            return answer(missing="It was not found.")
        return call("list_documents")

    runs = make_runs(reply, max_model_calls=3)
    message = await finished(
        runs, await ask(runs, await new_conversation(runs, await identity.new_user()), "A question")
    )
    assert message.model_calls == 3
    assert message.missing == "It was not found."


async def test_a_question_of_a_stopped_service_is_ended(
    make_runs: MakeRuns, identity: Identity
) -> None:
    runs = make_runs(read_stock)
    message = Message(
        conversation_id=(await new_conversation(runs, await identity.new_user())).id,
        question="Lost",
        status=MessageStatus.RUNNING,
    )
    async with runs.sessions.begin() as session:
        session.add(message)
    await runs.fail_stale()
    async with runs.sessions() as session:
        assert (await session.get_one(Message, message.id)).status is MessageStatus.RUNNING
    async with runs.sessions.begin() as session:
        await session.execute(
            update(Message)
            .where(Message.id == message.id)
            .values(updated_at=func.now() - 2 * runs.settings.stale_run_after)
        )
    await runs.fail_stale()
    assert (await finished(runs, message.id)).error_code == "interrupted"


async def test_a_deleted_conversation_is_forgotten(
    make_runs: MakeRuns, checkpointer: AsyncPostgresSaver, identity: Identity
) -> None:
    runs = make_runs(lambda _: answer(missing="Nothing."))
    kept, removed = [await new_conversation(runs, await identity.new_user()) for _ in range(2)]
    for conversation_id in (kept, removed):
        message = await finished(runs, await ask(runs, conversation_id, "A question"))
    async with runs.sessions.begin() as session:
        await session.execute(delete(Conversation).where(Conversation.id == removed.id))
    await delete_orphans(runs.sessions, checkpointer)
    async with runs.sessions() as session:
        threads = set(
            await session.scalars(text("SELECT DISTINCT thread_id FROM checkpoints.checkpoints"))
        )
        used = await session.scalar(
            select(TokenUsage.tokens).where(TokenUsage.message_id == message.id)
        )
    assert str(kept.id) in threads
    assert str(removed.id) not in threads
    # What it used still counts towards the limit.
    assert used == 110


async def test_deleting_a_document_removes_what_was_quoted_from_it(
    make_runs: MakeRuns,
    index: ChunkIndex,
    resources: Resources,
    identity: Identity,
    storage: FileStorage,
) -> None:
    runs, owner = make_runs(read_stock), await identity.new_user()
    document_id, _ = await add_document(
        runs, index, storage, owner=owner, passage="Today 731 bolts are in stock."
    )
    message = await finished(
        runs, await ask(runs, await new_conversation(runs, owner), "How many bolts?")
    )
    async with runs.sessions.begin() as session:
        await session.execute(delete(Document).where(Document.id == document_id))
    (claim,) = (await conversations.load_claims(resources, [message]))[message.id]
    assert claim.citations == []


async def test_a_finished_answer_can_be_followed_after_its_events_are_gone(
    make_runs: MakeRuns,
    index: ChunkIndex,
    resources: Resources,
    redis: Redis,
    identity: Identity,
    storage: FileStorage,
) -> None:
    runs, owner = make_runs(read_stock), await identity.new_user()
    await add_document(runs, index, storage, owner=owner, passage="Today 731 bolts are in stock.")
    message = await finished(
        runs, await ask(runs, await new_conversation(runs, owner), "How many bolts?")
    )
    live = [event async for _, event in conversations.follow(resources, message, None)]
    await redis.delete(f"events:messages:{message.id}")
    stored = [event async for _, event in conversations.follow(resources, message, None)]
    assert stored == live[-2:]


async def test_a_question_is_not_lost_when_the_ai_service_is_down(resources: Resources) -> None:
    conversation = await conversations.create_conversation(resources, owner_id=uuid4().hex)
    for _ in range(2):
        with pytest.raises(AiUnavailableError):
            await conversations.ask(resources, conversation, "A question", "unused")
    messages = await conversations.list_messages(resources, conversation.id)
    assert [message.error_code for message in messages] == ["answering_unavailable"] * 2


async def test_only_one_question_at_a_time_and_a_daily_limit(resources: Resources) -> None:
    conversation = await conversations.create_conversation(resources, owner_id=uuid4().hex)
    used = TokenUsage(
        message_id=uuid4(),
        owner_id=conversation.owner_id,
        tokens=resources.settings.daily_tokens_per_user + 1,
    )
    async with resources.sessions.begin() as session:
        session.add_all([Message(conversation_id=conversation.id, question="First"), used])
    with pytest.raises(LimitReachedError):
        await conversations.ask(resources, conversation, "Second", "unused")
    async with resources.sessions.begin() as session:
        await session.delete(used)
    with pytest.raises(conversations.AlreadyAnsweringError):
        await conversations.ask(resources, conversation, "Second", "unused")
    async with resources.sessions() as session:
        count = await session.scalar(
            select(func.count()).where(Message.conversation_id == conversation.id)
        )
    assert count == 1
