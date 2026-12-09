from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class RetrievalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=2000)]


class SourcePassage(BaseModel):
    text: str
    source_uri: str = Field(description="Source identifier, not a public download URL")
    score: float | None = Field(default=None, description="Retrieval score, not legal confidence")
    is_test_fixture: bool = False


class RetrievalResponse(BaseModel):
    mode: Literal["retrieval_only"] = "retrieval_only"
    passages: list[SourcePassage]
    has_more: bool = False
