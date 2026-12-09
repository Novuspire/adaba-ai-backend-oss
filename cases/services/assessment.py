"""Persist validated drafts; callers own the transaction and authorization boundary."""
import hashlib
import json
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from cases.assessment import AssessmentContext, AssessmentDraft
from cases.models.cases import Case, CaseStatus
from cases.models.triage import CaseAssessment
from cases.preparation import build_preparation_pack, DRAFTING_POLICY_VERSION


async def store_assessment(
    db: AsyncSession, *, case: Case, draft: AssessmentDraft, context: AssessmentContext,
    report_text: dict[str, str], legal_passages: dict[tuple[str, str], str],
    model_id: str, prompt_version: str,
    evidence_inventory: list[dict] | None = None, document_templates=(), allow_fictional_templates=False,
    affidavit_fallback_enabled=True, retrieval_coverage: dict | None = None,
) -> CaseAssessment:
    if case.status == CaseStatus.DRAFT or not case.submission_consent_id:
        raise ValueError("Assessment requires a submitted case with recorded consent")
    if not model_id.strip() or not prompt_version.strip():
        raise ValueError("Model and prompt provenance are required")
    if context.jurisdiction_status != "confirmed" and draft.possible_violations:
        raise ValueError("Clarify jurisdiction before suggesting applicable legal violations")
    from cases.draft_quality import require_clean_narrative
    require_clean_narrative(draft.model_dump(mode="json"))
    draft.verify_references(report_text, legal_passages)
    if evidence_inventory is None:
        evidence_inventory = [{"id": item, "kind": "attachment", "description": None, "processing_status": "not_analyzed"}
            for item in draft.unprocessed_evidence_ids]
    if {item["id"] for item in evidence_inventory} != set(draft.unprocessed_evidence_ids) or any(
        item.get("processing_status") != "not_analyzed" for item in evidence_inventory):
        raise ValueError("evidence_inventory_mismatch")
    preparation = build_preparation_pack(draft, context, evidence_inventory, document_templates,
        allow_fictional=allow_fictional_templates, fallback_enabled=affidavit_fallback_enabled)
    coverage = {"retrieval_coverage": retrieval_coverage} if retrieval_coverage is not None else {}
    retrieval_inputs = {"retrieval_coverage": {library: {key: value for key, value in counts.items()
        if key != "cited_documents"} for library, counts in retrieval_coverage.items()}} if coverage else {}
    digest = hashlib.sha256(json.dumps({
        "unprocessed_evidence_ids": sorted(draft.unprocessed_evidence_ids),
        "report": report_text, "context": context.model_dump(),
        "sources": sorted((key[0], key[1], value) for key, value in legal_passages.items()),
        **retrieval_inputs,
        "model": model_id, "prompt": prompt_version,
        "consent": str(case.submission_consent_id),
        "preparation_policy": {"templates": [item.model_dump() for item in document_templates],
            "allow_fictional": allow_fictional_templates, "fallback_enabled": affidavit_fallback_enabled,
            "version": DRAFTING_POLICY_VERSION}, "evidence_inventory": evidence_inventory,
    }, sort_keys=True).encode()).hexdigest()
    existing = await db.scalar(select(CaseAssessment).where(CaseAssessment.case_id == case.id,
        CaseAssessment.input_digest == digest))
    if existing is not None:
        return existing
    record = CaseAssessment(
        case_id=case.id, consent_id=case.submission_consent_id,
        input_digest=digest, model_id=model_id, prompt_version=prompt_version,
        context=context.model_dump(mode="json"), result={**draft.model_dump(mode="json"),
            "case_preparation": preparation, **coverage,
            "retrieved_sources": [{"source_id": source_id, "source_version": version, "text": text}
                for (source_id, version), text in sorted(legal_passages.items())]},
    )
    db.add(record)
    await db.flush()
    return record
