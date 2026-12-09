"""Consistent UTC encoding for server-owned API timestamps, including SQLite."""
from datetime import datetime, timezone
from pydantic import BaseModel, field_serializer


class TimestampResponse(BaseModel):
    @field_serializer("date_added", "last_updated", "submitted_at", check_fields=False)
    def serialize_timestamp(self, value: datetime | None):
        if value is None:
            return None
        # Server-created timestamps are always UTC. SQLite drops the timezone
        # marker when loading DateTime(timezone=True); restore it at the boundary.
        return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).isoformat()
