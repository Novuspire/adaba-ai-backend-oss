"""Authorized, version-bound document workspace, reviews and downloads."""
import asyncio
from typing import Literal
from uuid import UUID
from datetime import timezone
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from cases.review import get_assessment, review_case
from cases.models.triage import PreparationReview
from cases.models.cases import CaseStatus
from cases.document_exports import DOCUMENT_TYPES, document_body, render_document
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.models.users import User
from users.identity import account_display_name
from users.authorization import has_role
from system.models.audit import AuditAction
from system.services.audit import log_audit_event

router = APIRouter(prefix="/review/cases", tags=["Case documents"])
DocumentType = Literal["affidavit", "evidence_inventory", "clarifications", "case_summary"]


class ReviewedViolation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    category: str = Field(min_length=1, max_length=150)
    reasoning: str = Field(min_length=1, max_length=4000)
    uncertainties: list[str] = Field(default_factory=list, max_length=10)
    source_ids: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def bounded_items(self):
        if any(not value.strip() or len(value)>1000 or "\0" in value for value in [*self.uncertainties,*self.source_ids]):
            raise ValueError("Use non-empty, bounded uncertainty and source entries")
        if "\0" in self.category or "\0" in self.reasoning: raise ValueError("Remove null characters")
        return self


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assessment_id: UUID
    document_type: DocumentType
    decision: Literal["reviewed", "changes_requested"]
    expected_review_id: UUID | None = None
    notes: str = Field(default="", max_length=4000)
    reviewed_violations: list[ReviewedViolation] | None = Field(default=None, max_length=20)
    edited_text: str | None = Field(default=None, min_length=1, max_length=60000)

    @model_validator(mode="after")
    def review_fields(self):
        if "\0" in self.notes or (self.edited_text is not None and "\0" in self.edited_text):
            raise ValueError("Remove null characters from the review text")
        if self.decision == "changes_requested" and not self.notes.strip():
            raise ValueError("Explain the changes that are needed")
        if self.edited_text is not None and (self.document_type != "affidavit" or not self.edited_text.strip()):
            raise ValueError("Only the affidavit draft can be edited here")
        if self.reviewed_violations is not None and (self.document_type != "case_summary" or self.decision != "reviewed" or not self.notes.strip()):
            raise ValueError("Classification corrections require a reviewed case assessment and a reason")
        return self


def review_json(record):
    date = record.date_added
    if date.tzinfo is None: date = date.replace(tzinfo=timezone.utc)
    return {"id": str(record.id), "document_type": record.document_type, "decision": record.decision,
        "notes": record.notes, "document_text": record.document_text, "reviewer": record.reviewer_label,
        "reviewed_at": date.isoformat(), "reviewed_violations": record.reviewed_violations}


async def latest_reviews(db, assessment_id):
    records = (await db.scalars(select(PreparationReview).where(PreparationReview.assessment_id == assessment_id)
        .order_by(PreparationReview.date_added.desc(), PreparationReview.id.desc()))).all()
    latest = {}
    for record in records:
        latest.setdefault(record.document_type, record)
    return latest


def require_current(assessment, assessment_id):
    record = assessment.get("assessment")
    if assessment["status"] != "complete" or not record or record["id"] != assessment_id:
        raise HTTPException(409, "The case assessment changed or is processing. Reload the documents before continuing.")
    return record


@router.get("/{case_id}/documents", summary="Read the case document workspace",
    description="Organization staff and the assigned lawyer receive the current assessment, document texts and "
        "reviews for that exact assessment version. Reviews are not court approval or proof of execution.")
async def documents_workspace(case_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    assessment = await get_assessment(case_id, db, user)
    record = assessment.get("assessment")
    documents = []
    if record and assessment["status"] == "complete" and record["result"].get("case_preparation"):
        reviews = await latest_reviews(db, record["id"])
        for kind, title in DOCUMENT_TYPES.items():
            review = reviews.get(kind)
            try: text, error = document_body(record["result"], kind), None
            except ValueError as failure: text, error = None, str(failure)
            # A review can never make a currently blocked generated artifact available.
            from cases.document_exports import readable_document_text
            documents.append({"type": kind, "title": title, "text": readable_document_text(kind, review.document_text if review and text is not None else text),
                "unavailable_reason": error, "review": review_json(review) if review else None})
    return {**assessment, "documents": documents}


@router.post("/{case_id}/document-reviews", summary="Save an internal document review",
    description="Append-only, version-specific review with optional affidavit edits or structured lawyer classification corrections. Corrections require a reason and source IDs from the current assessment. Original AI output remains immutable. Stale assessment/review IDs "
        "conflict rather than overwrite another reviewer. Does not sign, swear, file, release or change case readiness.")
async def save_document_review(case_id: UUID, payload: ReviewRequest, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id)
    if case.status == CaseStatus.CLOSED:
        raise HTTPException(409, "Closed case documents are read-only.")
    assessment = require_current(await get_assessment(case_id, db, user), payload.assessment_id)
    previous = (await latest_reviews(db, payload.assessment_id)).get(payload.document_type)
    if (previous.id if previous else None) != payload.expected_review_id:
        raise HTTPException(409, "Another reviewer updated this document. Reload before saving your review.")
    try: original = document_body(assessment["result"], payload.document_type)
    except ValueError as error: raise HTTPException(409, str(error)) from None
    reviewed = previous.reviewed_violations if previous else None
    if payload.reviewed_violations is not None:
        if not has_role(user, "lawyer"): raise HTTPException(403, "Only the assigned lawyer can correct classifications.")
        sources = {source["source_id"] for source in assessment["result"].get("retrieved_sources", [])}
        if any(source_id not in sources for item in payload.reviewed_violations for source_id in item.source_ids):
            raise HTTPException(422, "Choose references from the current assessment's retrieved sources.")
        reviewed = [item.model_dump() for item in payload.reviewed_violations]
        original = document_body(assessment["result"], "case_summary", reviewed)
    record = PreparationReview(assessment_id=payload.assessment_id, reviewer_id=user.id,
        reviewer_label=account_display_name(user)[:255],
        reviewed_violations=reviewed, document_type=payload.document_type, decision=payload.decision, notes=payload.notes.strip(),
        document_text=original if payload.reviewed_violations is not None else payload.edited_text if payload.edited_text is not None else previous.document_text if previous else original)
    db.add(record); await db.flush()
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type="case", resource_id=case_id,
        actor_id=user.id, actor_email=user.email, description="Case document review recorded",
        details={"assessment_id": str(payload.assessment_id), "document_type": payload.document_type,
            "review_id": str(record.id), "decision": payload.decision, "edited": payload.edited_text is not None, "classifications_corrected": payload.reviewed_violations is not None})
    await db.commit(); await db.refresh(record)
    return review_json(record)


@router.get("/{case_id}/documents/{document_type}/download", summary="Download an internal draft as Word or PDF",
    description="Re-checks current case access and exact assessment/review versions on every download. "
        "Returns an attachment with no-store headers; no permanent public download URL is created.")
async def download_document(case_id: UUID, document_type: DocumentType,
    assessment_id: UUID, format: Literal["docx", "pdf"] = Query(default="docx"), review_id: UUID | None = None,
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    case = await review_case(db, user, case_id)
    assessment = require_current(await get_assessment(case_id, db, user), assessment_id)
    review = (await latest_reviews(db, assessment_id)).get(document_type)
    if (review.id if review else None) != review_id:
        raise HTTPException(409, "This document review changed. Reload before downloading.")
    try:
        original = document_body(assessment["result"], document_type)
        body = review.document_text if review else original
        from cases.document_exports import readable_document_text
        body = readable_document_text(document_type, body)
        metadata = ["Case: " + case.case_no, "Assessment: " + str(assessment_id),
            "Review: " + (review.decision.replace("_", " ") if review else "pending human review"),
            "Model: " + assessment["model_id"], "Prompt: " + assessment["prompt_version"]]
        if review: metadata += ["Reviewer: " + review.reviewer_label, "Review ID: " + str(review.id), "Review notes: " + review.notes]
        # No network access, filesystem input or markup interpretation is permitted in body text.
        data = await asyncio.to_thread(render_document, DOCUMENT_TYPES[document_type], body, metadata, format)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    await log_audit_event(db, action=AuditAction.UPDATE, resource_type="case", resource_id=case_id,
        actor_id=user.id, actor_email=user.email, description="Case document downloaded",
        details={"assessment_id": str(assessment_id), "document_type": document_type, "format": format})
    await db.commit()
    media = "application/pdf" if format == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="case-{case_id}-{document_type}.{format}"',
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
