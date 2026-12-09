"""Internal triage contract. Never serialize this through the survivor CaseResponse."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssessmentContext(StrictRecord):
    # Supplied by trusted application configuration/case intake, not model output.
    library_id: str = Field(min_length=1)
    library_version: str = Field(min_length=1)
    jurisdictions: list[str] = Field(max_length=10)
    jurisdiction_status: Literal["confirmed", "needs_clarification"]
    report_language: str = Field(min_length=1, max_length=35, pattern=r"^[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*$")
    output_language: str = Field(min_length=1, max_length=35, pattern=r"^[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*$")

    @model_validator(mode="after")
    def require_confirmed_jurisdiction(self):
        if self.jurisdiction_status == "confirmed" and not self.jurisdictions:
            raise ValueError("Confirmed jurisdiction requires at least one jurisdiction")
        if any(not item.strip() for item in self.jurisdictions):
            raise ValueError("Jurisdiction identifiers must not be blank")
        return self


class ReportReference(StrictRecord):
    item_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)


class ReportedFact(StrictRecord):
    text: str = Field(min_length=1)
    references: list[ReportReference] = Field(min_length=1)


class ReportedConduct(ReportedFact):
    label: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=320)


class TimelineEvent(ReportedFact):
    # Keep the survivor's wording; do not manufacture a date for "last week".
    reported_time: str | None
    date_precision: Literal["exact", "approximate", "unknown"]

    @model_validator(mode="after")
    def require_time(self):
        if self.date_precision == "unknown" and self.reported_time is not None:
            raise ValueError("Unknown times must not contain a claimed date")
        if self.date_precision != "unknown" and not self.reported_time:
            raise ValueError("Known or approximate times need the reported wording")
        return self


class LegalReference(StrictRecord):
    source_id: str = Field(min_length=1)
    source_version: str = Field(min_length=1)
    passage: str = Field(min_length=1)


class PossibleViolation(StrictRecord):
    category: str = Field(min_length=1)
    reasoning: str = Field(min_length=1)
    report_references: list[ReportReference] = Field(min_length=1)
    legal_references: list[LegalReference] = Field(min_length=1)
    uncertainties: list[str]


class AssessmentDraft(StrictRecord):
    schema_version: Literal["1"] = "1"
    review_status: Literal["pending_human_review"] = "pending_human_review"
    summary: list[ReportedFact] = Field(min_length=1)
    reported_conduct: list[ReportedConduct] = Field(default_factory=list, max_length=6)
    timeline: list[TimelineEvent]
    timeline_ordering: Literal["clear", "tentative", "uncertain"] = "uncertain"
    possible_violations: list[PossibleViolation]
    clarification_questions: list[str]
    limitations: list[str]
    unprocessed_evidence_ids: list[str]
    # Backward-compatible for historical assessments. New engines require this.
    affidavit_statements: list[ReportedFact] = Field(default_factory=list)

    def verify_references(
        self, report_text: dict[str, str], legal_passages: dict[tuple[str, str], str]
    ) -> None:
        """Verify quoted anchors against the exact inputs supplied to the model.

        This checks provenance, not whether a legal interpretation is correct.
        """
        refs = [ref for fact in [*self.summary, *self.timeline, *self.affidavit_statements, *self.reported_conduct] for ref in fact.references]
        for violation in self.possible_violations:
            refs.extend(violation.report_references)
            for ref in violation.legal_references:
                text = legal_passages.get((ref.source_id, ref.source_version))
                if text is None or ref.passage not in text:
                    raise ValueError("Legal citation does not match a retrieved passage")
        for event in self.timeline:
            if event.reported_time is not None and not any(
                event.reported_time.casefold() in report_text.get(ref.item_id, "").casefold() for ref in event.references
            ):
                raise ValueError("Timeline time does not match the reported wording")
        for ref in refs:
            text = report_text.get(ref.item_id)
            if text is None or ref.quote not in text:
                raise ValueError("Report reference does not match supplied case material")
