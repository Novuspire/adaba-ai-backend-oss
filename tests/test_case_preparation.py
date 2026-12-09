import unittest
from pydantic import ValidationError
from cases.assessment import AssessmentContext, AssessmentDraft
from cases.preparation import AffidavitTemplate, build_preparation_pack
from configs.triage import TriageSettings
from triage.queue import processor_spec

TEXT = "My neighbour told me that a stranger had sent a message."


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.context = AssessmentContext(library_id="test", library_version="1", jurisdictions=["TEST"],
            jurisdiction_status="confirmed", report_language="en", output_language="en")
        self.draft = AssessmentDraft(summary=[{"text": "The reporter describes information from a neighbour.",
            "references": [{"item_id": "story", "quote": TEXT}]}], timeline=[], possible_violations=[],
            clarification_questions=["When did your neighbour tell you?"], limitations=[], unprocessed_evidence_ids=[],
            affidavit_statements=[{"text": "My neighbour told me that a stranger had sent a message.",
                "references": [{"item_id": "story", "quote": TEXT}]}])
        self.template = AffidavitTemplate(id="fictional", version="1", jurisdiction="TEST", language="en",
            title="Fictional drafting exercise", heading_lines=["FICTIONAL — NOT A COURT FORM"],
            required_fields=["incident_date"], approval_reference="engineering-fixture", fictional=True)

    def test_no_template_keeps_facts_and_flags_missing_fields_without_inventing_identity_or_execution(self):
        pack = build_preparation_pack(self.draft, self.context, [])
        affidavit = pack["affidavit"]
        self.assertEqual(affidavit["status"], "draft_for_review")
        self.assertEqual(affidavit["drafting_mode"], "generic_fallback")
        self.assertIn(TEXT, affidavit["rendered_text"])
        self.assertEqual(affidavit["blockers"], [])
        self.assertIsNone(affidavit["template"])
        self.assertEqual(affidavit["paragraphs"][0]["knowledge_basis"], "requires_survivor_confirmation")
        self.assertEqual(affidavit["paragraphs"][0]["text"], TEXT)
        self.assertTrue(all(field["value"] is None for field in affidavit["missing_fields"]))
        self.assertEqual(affidavit["execution_status"], "not_sworn_or_signed")
        self.assertTrue(pack["evidence_inventory"]["no_evidence_submitted"])
        self.assertEqual(pack["lawyer_clarification_questions"], self.draft.clarification_questions)

    def test_template_requires_exact_jurisdiction_language_and_fictional_opt_in(self):
        for context, fictional in [(self.context, False),
            (self.context.model_copy(update={"jurisdictions": ["OTHER"]}), True),
            (self.context.model_copy(update={"output_language": "fr"}), True),
            (self.context.model_copy(update={"jurisdiction_status": "needs_clarification"}), True),
            (self.context.model_copy(update={"jurisdictions": ["TEST", "OTHER"]}), True)]:
            pack = build_preparation_pack(self.draft, context, [], [self.template], allow_fictional=fictional)
            self.assertIsNone(pack["affidavit"]["template"])
        affidavit = build_preparation_pack(self.draft, self.context, [], [self.template], allow_fictional=True)["affidavit"]
        self.assertEqual(affidavit["status"], "draft_for_review")
        self.assertEqual(affidavit["template"]["version"], "1")
        self.assertIn("incident_date", [field["field"] for field in affidavit["missing_fields"]])
        self.assertEqual(affidavit["execution_status"], "not_sworn_or_signed")

    def test_ambiguous_templates_are_not_selected_automatically(self):
        pack = build_preparation_pack(self.draft, self.context, [], [self.template, self.template], allow_fictional=True)
        self.assertIsNone(pack["affidavit"]["template"])
        self.assertEqual(pack["affidavit"]["drafting_mode"], "generic_fallback")

    def test_template_required_policy_is_available_without_disabling_other_outputs(self):
        pack = build_preparation_pack(self.draft, self.context, [], fallback_enabled=False)
        self.assertEqual(pack["affidavit"]["status"], "needs_configuration")
        self.assertEqual(pack["affidavit"]["drafting_mode"], "template_required")
        self.assertIsNone(pack["affidavit"]["rendered_text"])
        self.assertTrue(pack["lawyer_clarification_questions"])

    def test_unknown_jurisdiction_still_gets_generic_draft_without_claiming_court_compliance(self):
        context = self.context.model_copy(update={"jurisdictions": [], "jurisdiction_status": "needs_clarification"})
        affidavit = build_preparation_pack(self.draft, context, [], [self.template], allow_fictional=True)["affidavit"]
        self.assertEqual(affidavit["status"], "draft_for_review")
        self.assertEqual(affidavit["drafting_mode"], "generic_fallback")
        self.assertTrue(affidavit["rendered_text"])
        self.assertEqual(affidavit["court_compliance_status"], "not_validated")
        self.assertTrue(affidavit["review_requirements"])

    def test_generic_fallback_does_not_manufacture_a_document_without_reported_facts(self):
        self.draft.affidavit_statements = []
        affidavit = build_preparation_pack(self.draft, self.context, [])["affidavit"]
        self.assertEqual(affidavit["status"], "needs_configuration")
        self.assertIsNone(affidavit["rendered_text"])
        self.assertTrue(affidavit["blockers"])

    def test_approved_template_controls_headings_order_and_fields_without_generic_overrides(self):
        template = AffidavitTemplate(**{**self.template.model_dump(), "heading_lines": ["APPROVED TEST HEADING"],
            "sections": [{"heading": "Required details", "content": "missing_details"},
                {"heading": "Reported facts", "content": "facts"}],
            "drafting_guidance": ["Preserve who told the reporter each fact."]})
        affidavit = build_preparation_pack(self.draft, self.context, [], [template], allow_fictional=True)["affidavit"]
        self.assertEqual(affidavit["drafting_mode"], "approved_template")
        self.assertEqual([section["heading"] for section in affidavit["sections"]], ["Required details", "Reported facts"])
        self.assertIn("APPROVED TEST HEADING", affidavit["rendered_text"])
        self.assertLess(affidavit["rendered_text"].index("Required details"), affidavit["rendered_text"].index("Reported facts"))
        self.assertIn("incident_date: [TO BE CONFIRMED]", affidavit["rendered_text"])
        with self.assertRaises(ValidationError):
            AffidavitTemplate(**{**template.model_dump(), "sections": [{"heading": "Details", "content": "missing_details"}]})

    def test_fallback_is_environment_independent_and_policy_changes_are_versioned(self):
        import os
        from unittest.mock import patch
        policies = []
        for environment in ["development", "production"]:
            with patch.dict(os.environ, {"APP_ENV": environment}):
                settings = TriageSettings(_env_file=None)
                self.assertTrue(settings.affidavit_fallback_enabled)
                policies.append(processor_spec(settings))
        self.assertEqual(policies[0], policies[1])
        settings.affidavit_fallback_enabled = False
        self.assertNotEqual(policies[0], processor_spec(settings))

    def test_affidavit_cannot_cite_a_template_or_legal_passage_as_a_survivor_fact(self):
        self.draft.affidavit_statements[0].references[0].quote = "A statement from another person's affidavit"
        with self.assertRaises(ValueError):
            self.draft.verify_references({"story": TEXT}, {})

    def test_template_policy_is_versioned_and_rejects_raw_client_samples(self):
        settings = TriageSettings(_env_file=None)
        before = processor_spec(settings)
        settings.approved_affidavit_templates = [self.template]
        self.assertNotEqual(before, processor_spec(settings))
        with self.assertRaises(ValidationError):
            AffidavitTemplate(**self.template.model_dump(), sample_text="Previous client facts must not be copied")
