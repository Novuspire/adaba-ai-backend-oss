"""Server-side development access. Never infer this capability from an email or client claim."""

from os import getenv
from datetime import datetime, timezone

from users.models.users import User


def is_developer(user: User) -> bool:
    configured_id = getenv("ADABA_DEVELOPER_USER_ID", "").strip()
    expiry = getenv("ADABA_DEVELOPER_ACCESS_EXPIRES_AT", "").strip()
    if getenv("ADABA_DEVELOPER_ACCESS_ENABLED", "false").strip().lower() != "true" or not configured_id or str(user.id) != configured_id:
        return False
    try:
        expires_at = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
    except ValueError:
        return False
    return expires_at.tzinfo is not None and datetime.now(timezone.utc) < expires_at


def has_role(user: User, role: str) -> bool:
    return user.role == role or (role in {"survivor", "organisation", "lawyer"} and is_developer(user))
