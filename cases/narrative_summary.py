"""Only display concise narrative from a current, consented assessment."""
import re
from typing import Literal

from pydantic import BaseModel

from cases.consent import processing_allowed
from cases.draft_quality import narrative_is_clean


SNAPSHOT_LIMIT = 240
SUMMARY_LIMIT = 560
SummaryStatus = Literal["ready", "generating", "human_review_only", "not_ready", "unavailable"]


class CaseSnapshot(BaseModel):
    case_snapshot: str | None
    summary_status: SummaryStatus


class CaseNarrative(CaseSnapshot):
    summary: str | None
    summary_origin: Literal["assessment"] | None


def current_assessment_result(case, job, assessment, *, stale):
    if stale or not job or job.status != "complete" or not assessment or assessment.case_id != case.id:
        return {}
    if case.assessment_context and assessment.context != case.assessment_context:
        return {}
    return assessment.result if narrative_is_clean(assessment.result) else {}


def case_narrative(case, consent, job, assessment, result, *, stale):
    status: SummaryStatus = "not_ready"
    facts = []
    if not consent or consent.user_id != case.user_id or not processing_allowed(consent, "aiCaseAssessment", case_id=case.id):
        status = "human_review_only"
    elif job and not stale and str(case.submission_consent_id) == (job.snapshot or {}).get("consent_id"):
        if job.status in {"queued", "processing"}:
            status = "generating"
        elif job.status in {"complete", "failed"}:
            status = "unavailable"
            if result and assessment.consent_id == consent.id:
                facts = concise_facts(result, job.snapshot.get("report_text", {}).values())
                if facts:
                    status = "ready"
    return CaseNarrative(case_snapshot=facts[0] if facts else None, summary_status=status,
        summary=" ".join(facts) if facts else None, summary_origin="assessment" if facts else None)


def comparable(value):
    return " ".join(re.findall(r"\w+", value.casefold()))


def concise_facts(result, report_text):
    originals = {comparable(text) for text in report_text}
    originals.discard("")
    facts = []
    seen = set()
    for item in result.get("summary", []):
        text = " ".join(item["text"].split())
        if not text or len(text) > SNAPSHOT_LIMIT:
            continue
        key = comparable(text)
        if not key or key in seen or any(
            key == original
            or (len(original.split()) >= 4 and f" {original} " in f" {key} ")
            or (len(key.split()) >= 4 and f" {key} " in f" {original} ")
            for original in originals
        ):
            continue
        if len(" ".join([*facts, text])) <= SUMMARY_LIMIT:
            facts.append(text)
            seen.add(key)
        if len(facts) == 3:
            break
    return facts
