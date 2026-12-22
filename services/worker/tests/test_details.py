from typing import Any, cast

from docchat_core.issues import Issue, IssueKind
from docchat_core.model_limits import SharedRateLimiter
from docchat_worker.details import Detail, Details, DetailsReader, PageText
from docchat_worker.settings import WorkerSettings
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableLambda


class Limiter:
    async def add_tokens(self, count: int) -> None:
        pass


class Model:
    def __init__(self, reading: Details | Exception) -> None:
        self.reading = reading
        self.shown: list[str] = []

    def with_structured_output(self, schema: type[Details], **_: Any) -> Any:
        async def read(messages: Any) -> Details:
            self.shown.append(str(messages[-1].content))
            if isinstance(self.reading, Exception):
                raise self.reading
            return self.reading

        return RunnableLambda(read)


PAGES = [
    PageText(number=1, text="Annual Review 2025\nNorthwind Shipping Ltd"),
    PageText(number=2, text="Published 3 March 2026"),
    PageText(number=3, text=""),
    PageText(number=4, text="Contents"),
]


def reader(model: Model, **settings: Any) -> DetailsReader:
    return DetailsReader(
        cast(BaseChatModel, model),
        cast(SharedRateLimiter, Limiter()),
        WorkerSettings(**settings),
    )


async def read(
    details_reader: DetailsReader, pages: list[PageText]
) -> tuple[list[Detail], list[Issue]]:
    return await details_reader.read(pages, details_reader.counter())


async def test_details_are_kept_only_where_printed_on_the_page_given() -> None:
    model = Model(
        Details(
            details=[
                Detail(name="title", value="Annual  review 2025", page=1),
                Detail(name="published", value="3 March 2026", page=2),
                Detail(name="organisation", value="Northwind Shipping Ltd", page=2),
                Detail(name="sector", value="Logistics", page=1),
                Detail(name="year", value="202", page=1),
            ]
        )
    )

    details, issues = await read(reader(model), PAGES)

    assert [(detail.name, detail.page) for detail in details] == [
        ("title", 1),
        ("published", 2),
    ]
    assert issues == []


async def test_only_the_first_pages_with_text_are_shown() -> None:
    model = Model(Details(details=[]))

    await read(reader(model, details_pages=2), PAGES)

    assert "[Page 2]" in model.shown[0]
    assert "[Page 4]" not in model.shown[0]


async def test_a_failed_reading_is_recorded() -> None:
    details, issues = await read(reader(Model(TimeoutError())), PAGES)

    assert details == []
    assert [issue.kind for issue in issues] == [IssueKind.DETAILS_NOT_READ]


async def test_a_document_without_text_is_not_sent() -> None:
    model = Model(Details(details=[]))

    assert await read(reader(model), [PageText(number=1, text=" ")]) == ([], [])
    assert model.shown == []
