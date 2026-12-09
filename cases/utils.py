from datetime import datetime, timezone
import secrets
from typing import TYPE_CHECKING, Any, Optional
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from configs.cases import CaseSettings, case_settings

if TYPE_CHECKING:
    from cases.models.cases import Case


def _build_prefix_pattern(
    settings: CaseSettings, dt: Optional[datetime] = None
) -> tuple[str, str]:
    """Constructs the base prefix and SQL LIKE pattern for the current period.

    Examples:
        - prefix="ADB", date_format="%y%m", sep="-" -> ("ADB-2609-", "ADB-2609-%")
        - prefix="",    date_format="%y%m", sep="-" -> ("2609-", "2609-%")
        - prefix="CASE", date_format="",   sep="-" -> ("CASE-", "CASE-%")
        - prefix="",    date_format="",   sep=""  -> ("", "%")
    """
    now = dt or datetime.now(timezone.utc)
    parts: list[str] = []

    if settings.prefix:
        parts.append(settings.prefix.strip())

    if settings.include_date and settings.date_format:
        parts.append(now.strftime(settings.date_format))

    if parts:
        base_prefix = f"{settings.separator.join(parts)}{settings.separator}"
    else:
        base_prefix = ""

    return base_prefix, f"{base_prefix}%"


def default_case_no(settings: Optional[CaseSettings] = None) -> str:
    """Generate a fallback case number based on settings with a random numeric sequence."""
    cfg = settings or case_settings
    base_prefix, _ = _build_prefix_pattern(cfg)
    max_val = 10**cfg.sequence_digits - 1
    min_val = 10 ** (cfg.sequence_digits - 1) if cfg.sequence_digits > 1 else 1
    random_num = secrets.randbelow(max_val - min_val + 1) + min_val
    return f"{base_prefix}{random_num:0{cfg.sequence_digits}d}"


async def generate_case_no(
    db: Optional[AsyncSession] = None,
    settings: Optional[CaseSettings] = None,
) -> str:
    """Generate a unique sequential case number configured by CaseSettings.

    If db is provided, queries the database for the highest sequence number in the current
    prefix/date partition and increments it by 1. Otherwise, falls back to default_case_no().
    """
    cfg = settings or case_settings

    if db is None:
        return default_case_no(cfg)

    base_prefix, like_pattern = _build_prefix_pattern(cfg)

    from cases.models.cases import Case

    query = (
        select(Case.case_no)
        .where(Case.case_no.like(like_pattern))
        .order_by(Case.case_no.desc())
        .limit(1)
    )
    result = await db.execute(query)
    latest_case_no = result.scalar_one_or_none()

    if latest_case_no and latest_case_no.startswith(base_prefix):
        suffix_str = latest_case_no[len(base_prefix) :]
        try:
            next_seq = int(suffix_str) + 1
        except ValueError:
            next_seq = 1
    else:
        next_seq = 1

    return f"{base_prefix}{next_seq:0{cfg.sequence_digits}d}"


def compute_case_hash(case: "Case") -> str:
    """Computes a deterministic SHA-256 hash representing the integrity state of a case.

    Includes:
      - Case core fields (case_no, user_id)
      - All testimonies (text, date, platform, additional_context, media checksum)
      - All case evidences (context, variant, link, status, media checksum)

    Case documents are explicitly excluded from this calculation.
    """
    import hashlib
    import json

    testimonies_data: list[dict[str, Any]] = []
    sorted_testimonies = sorted(
        getattr(case, "testimonies", []) or [],
        key=lambda t: str(getattr(t, "date_added", "")) or str(getattr(t, "id", "")),
    )

    for testimony in sorted_testimonies:
        testimony_media = getattr(testimony, "media", None)
        testimony_checksum = (
            getattr(testimony_media, "checksum", None) if testimony_media else None
        )
        testimony_date: Optional[datetime] = getattr(testimony, "date", None)
        date_str = (
            testimony_date.isoformat()
            if hasattr(testimony_date, "isoformat")
            else None
        )

        testimonies_data.append(
            {
                "id": str(getattr(testimony, "id", "")),
                "text": getattr(testimony, "text", None),
                "date": date_str,
                "platform": getattr(testimony, "platform", None),
                "additional_context": getattr(testimony, "additional_context", {})
                or {},
                "media_checksum": testimony_checksum,
            }
        )

    evidences_data: list[dict[str, Any]] = []
    sorted_evidences = sorted(
        getattr(case, "evidences", []) or [],
        key=lambda e: str(getattr(e, "date_added", "")) or str(getattr(e, "id", "")),
    )
    for ev in sorted_evidences:
        ev_media = getattr(ev, "media", None)
        ev_checksum = getattr(ev_media, "checksum", None) if ev_media else None
        evidences_data.append(
            {
                "id": str(getattr(ev, "id", "")),
                "context": getattr(ev, "context", None),
                "variant": str(getattr(ev, "variant", "")),
                "link": getattr(ev, "link", None),
                "status": str(getattr(ev, "status", "")),
                "media_checksum": ev_checksum,
            }
        )

    canonical_payload = {
        "case_no": getattr(case, "case_no", ""),
        "user_id": str(case.user_id) if getattr(case, "user_id", None) else None,
        "testimonies": testimonies_data,
        "evidences": evidences_data,
    }

    serialized = json.dumps(canonical_payload, sort_keys=True, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


async def update_case_hash_in_db(
    case_id: Any,
    db: AsyncSession,
) -> Optional[str]:
    """Reloads the case with its testimonies and evidences, computes the SHA-256 hash, and saves it."""
    from sqlalchemy.orm import selectinload
    from cases.models.cases import Case, CaseEvidence, Testimony

    query = (
        select(Case)
        .where(Case.id == case_id)
        .options(
            selectinload(Case.testimonies).selectinload(Testimony.media),
            selectinload(Case.evidences).selectinload(CaseEvidence.media),
        )
    )
    result = await db.execute(query)
    case = result.scalar_one_or_none()
    if case:
        case.case_hash = compute_case_hash(case)
        await db.commit()
        return case.case_hash
    return None
