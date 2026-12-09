from contextlib import closing
import json
import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from configs.triage import TriageSettings


def wake_worker(settings: TriageSettings, payload: dict | None = None) -> bool:
    """Blocking SDK call; callers run this in a worker thread after the job commits.

    Starts the worker function asynchronously with an empty payload. Without a
    configured function this is a no-op. A failed wake is never fatal: the job
    is already committed and the scheduled safety run claims it.
    """
    if not settings.wake_function:
        return False
    # A function ARN names its own region; a bare name uses the default region.
    parts = settings.wake_function.split(":")
    region = parts[3] if parts[0] == "arn" and len(parts) > 3 else None
    try:
        with closing(boto3.Session().client("lambda", region_name=region, config=Config(
                connect_timeout=3, read_timeout=5, retries={"mode": "standard", "total_max_attempts": 2}))) as client:
            client.invoke(FunctionName=settings.wake_function, InvocationType="Event", Payload=json.dumps(payload).encode() if payload is not None else b"{}")
    except (BotoCoreError, ClientError):
        # AWS exceptions may contain request details. Do not expose or log them.
        return False
    return True
