import math
from contextlib import closing
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from configs.rag import RagSettings
from rag.schemas import RetrievalResponse, SourcePassage


class RetrievalUnavailable(Exception):
    """The source service could not safely return a result."""


def retrieve_sources(query: str, settings: RagSettings) -> RetrievalResponse:
    """Blocking SDK operation; the API runs this in a worker thread.

    Use the standard AWS credential chain. Never load credentials from the
    document-storage configuration or send case records automatically.
    """
    try:
        with closing(boto3.Session().client(
            "bedrock-agent-runtime",
            region_name=settings.region,
            config=Config(
                connect_timeout=3,
                read_timeout=15,
                retries={"mode": "standard", "total_max_attempts": 2},
            ),
        )) as client:
            result = client.retrieve(
                knowledgeBaseId=settings.knowledge_base_id,
                retrievalQuery={"text": query},
                retrievalConfiguration={
                    "vectorSearchConfiguration": {
                        "numberOfResults": settings.max_results,
                        "overrideSearchType": "SEMANTIC",
                    }
                },
            )
    except (BotoCoreError, ClientError):
        # AWS exceptions may contain request details. Do not expose or log them.
        raise RetrievalUnavailable from None

    if result.get("guardrailAction") == "INTERVENED":
        raise RetrievalUnavailable

    passages = []
    for item in result.get("retrievalResults", [])[: settings.max_results]:
        content = item.get("content", {})
        location = item.get("location", {})
        text = content.get("text")
        uri = location.get("s3Location", {}).get("uri")
        # This integration only serves text from the configured reference corpus.
        if (
            content.get("type") != "TEXT"
            or not isinstance(text, str)
            or not text.strip()
            or location.get("type") != "S3"
            or not isinstance(uri, str)
            or not uri.startswith(settings.source_s3_prefix)
        ):
            continue
        score = item.get("score")
        if not isinstance(score, (int, float)) or not math.isfinite(score):
            score = None
        passages.append(
            SourcePassage(
                text=text,
                source_uri=uri,
                score=score,
                is_test_fixture=urlsplit(uri).path.startswith("/test-fixtures/"),
            )
        )
    return RetrievalResponse(passages=passages, has_more=bool(result.get("nextToken")))
