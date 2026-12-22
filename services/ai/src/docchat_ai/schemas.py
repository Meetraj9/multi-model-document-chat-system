from typing import Literal

from pydantic import BaseModel, Field

Coverage = Literal["all", "part", "none"]


class ProposedCitation(BaseModel):
    source: str = Field(description="Id of a source that a tool returned, such as S3 or Q1.")
    quote: str | None = Field(
        description="Exact words copied from a passage or page. Null for other sources."
    )


class ProposedClaim(BaseModel):
    text: str = Field(description="One self-contained statement.")
    citations: list[ProposedCitation]


class ProposedChart(BaseModel):
    source: str = Field(description="Id of the query result to draw, such as Q2.")
    mark: Literal["bar", "line", "point", "area"]
    x: str = Field(description="Column of the query result for the horizontal axis.")
    y: str = Field(description="Column of the query result with the numbers to draw.")
    color: str | None = Field(description="Column that splits the data into series, or null.")
    title: str


class ProposedAnswer(BaseModel):
    claims: list[ProposedClaim]
    missing: str | None = Field(
        description="What the documents do not contain. Null if everything asked is answered."
    )
    chart: ProposedChart | None = Field(
        description=(
            "A chart of one query result that a claim cites, only when it makes the answer "
            "clearer, such as a trend or a comparison of several values. Null otherwise."
        )
    )
    coverage: Coverage = Field(
        description=(
            "How much of what was asked the claims answer: all, part, or none when they give only "
            "related facts or there are no claims."
        )
    )


class Relevance(BaseModel):
    relevant: bool = Field(
        description="True if the question asks about the user's documents or what they may contain."
    )
    reason: str = Field(
        description=(
            "For a question that is not relevant, one sentence to the user that says what can be "
            "asked here. Empty otherwise."
        )
    )
