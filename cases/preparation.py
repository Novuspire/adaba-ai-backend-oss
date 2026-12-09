"""Internal drafting pack. Templates supply structure, never another person's facts."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

DRAFTING_POLICY_VERSION = "2"


class AffidavitSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    heading: str = Field(min_length=1, max_length=200)
    content: Literal["facts", "missing_details", "evidence_inventory", "execution_placeholder"]


class AffidavitTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=100)
    jurisdiction: str = Field(min_length=1, max_length=100)
    language: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=200)
    # Organization-controlled, anonymized headings and required fields only.
    heading_lines: list[str] = Field(default_factory=list, max_length=20)
    required_fields: list[str] = Field(default_factory=list, max_length=30)
    sections: list[AffidavitSection] = Field(default_factory=list, max_length=20)
    drafting_guidance: list[str] = Field(default_factory=list, max_length=20)
    approval_reference: str = Field(min_length=1, max_length=200)
    fictional: bool = False

    @model_validator(mode="after")
    def require_facts_section(self):
        if self.sections and sum(item.content == "facts" for item in self.sections) != 1:
            raise ValueError("An affidavit template must contain exactly one factual section")
        return self


def select_affidavit_template(context, templates=(), *, allow_fictional=False):
    matching = [item for item in templates if item.jurisdiction in context.jurisdictions
        and context.jurisdiction_status == "confirmed" and len(context.jurisdictions) == 1
        and item.language == context.output_language
        and (not item.fictional or allow_fictional)]
    return matching[0] if len(matching) == 1 else None


def build_preparation_pack(draft, context, evidence_inventory, templates=(), *, allow_fictional=False, fallback_enabled=True):
    template = select_affidavit_template(context, templates, allow_fictional=allow_fictional)
    blockers = []
    review_requirements = []
    if context.jurisdiction_status != "confirmed":
        review_requirements.append("Confirm the applicable jurisdiction.")
    if template is None and not fallback_enabled:
        blockers.append("Select one lawyer-approved affidavit template for the jurisdiction and output language.")
    elif template is None:
        review_requirements.append("Generic draft: a lawyer must adapt it to the applicable jurisdiction and court requirements.")
    if not draft.affidavit_statements:
        blockers.append("Generate and review the affidavit factual statements.")
    # Never infer the deponent's identity/address from their account or invent
    # signatures, a sworn date, an oath or the source of a person's knowledge.
    fields = list(dict.fromkeys(["deponent_full_name", "basis_of_knowledge_for_each_paragraph",
        *(template.required_fields if template else [])]))
    statements = [{"number": index, **fact.model_dump(mode="json"), "knowledge_basis": "requires_survivor_confirmation"}
        for index, fact in enumerate(draft.affidavit_statements, 1)]
    mode = "approved_template" if template else "generic_fallback" if fallback_enabled else "template_required"
    sections = template.sections if template and template.sections else [
        AffidavitSection(heading="Statement of facts", content="facts"),
        AffidavitSection(heading="Details to confirm", content="missing_details"),
        AffidavitSection(heading="Execution", content="execution_placeholder")]
    rendered_sections = []
    if not blockers:
        for section in sections:
            if section.content == "facts":
                text = "\n".join(f"{item['number']}. {item['text']}" for item in statements)
            elif section.content == "missing_details":
                text = "\n".join(f"{name}: [TO BE CONFIRMED]" for name in fields)
            elif section.content == "evidence_inventory":
                text = "\n".join(f"{item['id']} — {item['kind']} — not examined" for item in evidence_inventory) or "No evidence submitted."
            else:
                text = "[Signing and any required swearing to be arranged after legal review.]"
            rendered_sections.append({"heading": section.heading, "content": section.content, "text": text})
    title = template.title if template else "Affidavit — unsworn draft"
    notice = "UNSWORN DRAFT — requires survivor confirmation and lawyer review; not ready for signing or filing."
    heading_lines = template.heading_lines if template else []
    rendered_text = "\n\n".join([notice, *heading_lines, title,
        *(section["heading"] + "\n" + section["text"] for section in rendered_sections)]) if not blockers else None
    return {
        "version": DRAFTING_POLICY_VERSION, "review_status": "pending_human_review",
        "affidavit": {
            "status": "needs_configuration" if blockers else "draft_for_review",
            "drafting_mode": mode,
            "title": title, "heading_lines": heading_lines, "sections": rendered_sections, "rendered_text": rendered_text,
            "notice": notice,
            "template": template.model_dump(mode="json") if template else None,
            "paragraphs": statements,
            "missing_fields": [{"field": name, "value": None} for name in fields],
            "blockers": blockers,
            "review_requirements": review_requirements,
            "court_compliance_status": "not_validated",
            "execution_status": "not_sworn_or_signed",
        },
        "evidence_inventory": {
            "items": evidence_inventory,
            "notice": "Inventory of submitted attachments and links only. Contents and authenticity have not been examined.",
            "no_evidence_submitted": not evidence_inventory,
        },
        "lawyer_clarification_questions": list(dict.fromkeys(draft.clarification_questions)),
        "review_checklist": ["Confirm each factual statement with the survivor, including whose knowledge it reflects.",
            "Resolve missing identity details and jurisdiction-specific template requirements.",
            "Review legal references and tentative classifications separately from the affidavit facts.",
            "Inspect supporting evidence; do not treat an inventory as verification.",
            "Arrange any required signing or swearing through the appropriate process."],
    }
