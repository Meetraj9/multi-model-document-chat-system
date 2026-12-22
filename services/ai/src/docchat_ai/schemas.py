from pydantic import BaseModel, Field


class ProposedCitation(BaseModel):
    source: str = Field(description="Id of a source that a tool returned, such as S3 or Q1.")
    quote: str | None = Field(
        description="Exact words copied from a passage or page. Null for other sources."
    )


class ProposedClaim(BaseModel):
    text: str = Field(description="One self-contained statement.")
    citations: list[ProposedCitation]


class ProposedAnswer(BaseModel):
    claims: list[ProposedClaim]
    missing: str | None = Field(
        description="What the documents do not contain. Null if everything asked is answered."
    )
