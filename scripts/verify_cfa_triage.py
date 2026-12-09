"""Live provider check in an isolated in-memory DB. Only the embedded fictional story is sent.

Run: CFA_SANDBOX_API_KEY=... python -m scripts.verify_cfa_triage [--upload-fixture]
The key should be supplied in the environment, never pasted as a command argument.
Uploading creates a fictional provider document; deletion is not yet exposed by the gateway.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
import httpx
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from cases.assessment import AssessmentContext
from configs.triage import TriageSettings
from includes.utils.database import Base, auto_discover_models, get_db
from includes.utils.security import create_access_token
from main import app
from triage.cfa_engine import CfaAssessmentEngine
from triage.worker import run_once
from users.models.users import User

FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/triage/cfa-fictional-contact-rule.txt"
STORY = "[FICTIONAL TEST] Yesterday I asked an invented sender to stop contacting me. After that request, the sender sent me two more unwanted messages. I have no evidence files ready."


async def verify(upload=False):
    key = os.environ.get("CFA_SANDBOX_API_KEY", "")
    if not key:
        raise SystemExit("Set the server-only CFA_SANDBOX_API_KEY environment variable.")
    settings = TriageSettings(_env_file=None, cfa_api_key=key, library_id="fictional-cfa-pilot",
        library_version="test-v1", allow_fictional_sources=True,
        cfa_private_knowledge_base_id=os.environ.get("CFA_PRIVATE_KNOWLEDGE_BASE_ID", ""))
    if not settings.cfa_private_knowledge_base_id:
        raise SystemExit("Set CFA_PRIVATE_KNOWLEDGE_BASE_ID to the private store for your team.")
    provider = CfaAssessmentEngine(settings)
    if upload:
        async with httpx.AsyncClient(timeout=65, follow_redirects=False) as client:
            response = await client.post(settings.cfa_base_url.rstrip("/") + "/v1/rag/ingest",
                headers={"Authorization": "Bearer " + key}, files={"file": (FIXTURE.name, FIXTURE.read_bytes(), "text/plain")},
                data={"request": json.dumps({"ingest_options": {"vector_store": {"custom_llm_provider": "bedrock",
                    "vector_store_id": settings.cfa_private_knowledge_base_id, "aws_region_name": "eu-west-2"}}})})
            if response.status_code != 200:
                raise SystemExit(f"Fictional upload failed: HTTP {response.status_code}")
            print("Fictional upload receipt:", response.json().get("id"))
    hits = []
    for attempt in range(12):
        result = await asyncio.to_thread(provider._post,
            f"/v1/vector_stores/{settings.cfa_private_knowledge_base_id}/search", {"query": "CFA-CEDAR-3816 fictional repeated unwanted contact", "max_num_results": 8})
        hits = [hit for hit in result.get("data", []) if any("CFA-CEDAR-3816" in c.get("text", "") for c in hit.get("content", []) if isinstance(c, dict))]
        if hits: break
        await asyncio.sleep(5)
    if not hits:
        raise SystemExit("Fictional source is not indexed yet; rerun without --upload-fixture.")
    approvals = []
    for hit in hits:
        text = "\n".join(c["text"] for c in hit["content"] if c.get("type") == "text")
        approvals.append({"file_id": hit["file_id"], "passage_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "title": "Fictional Cedar rule (not law)", "jurisdiction": "TEST", "source_version": "test-v1", "fictional": True})
    auto_discover_models()
    database = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with database.begin() as conn: await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(database, expire_on_commit=False)
    async with sessions() as db:
        owner = User(email="fictional-cfa-survivor@example.invalid")
        staff = User(email="fictional-cfa-staff@example.invalid", role="organisation")
        lawyer = User(email="fictional-cfa-lawyer@example.invalid", role="lawyer")
        db.add_all([owner, staff, lawyer]); await db.commit()
        owner_id, staff_id, lawyer_id = owner.id, staff.id, lawyer.id
    settings = TriageSettings(_env_file=None, enabled=True, cfa_api_key=key, allowed_user_ids={owner_id},
        cfa_private_knowledge_base_id=settings.cfa_private_knowledge_base_id, cfa_base_url=settings.cfa_base_url,
        library_id="fictional-cfa-pilot", library_version="test-v1", allow_fictional_sources=True,
        approved_cfa_passages=approvals,
        approved_affidavit_templates=[{"id": "fictional-structure", "version": "test-v1", "jurisdiction": "TEST",
            "language": "en", "title": "Fictional affidavit drafting exercise — not a court form",
            "heading_lines": ["FICTIONAL TEST — NOT FOR FILING"], "required_fields": ["incident_dates"],
            "approval_reference": "engineering-fixture-only", "fictional": True}])
    async def isolated_db():
        async with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = isolated_db
    def auth(user_id): return {"Authorization": "Bearer " + create_access_token(subject=str(user_id))}
    output = {"fictional": True, "approved_test_passages": approvals}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated-test") as client:
            profile_response = await client.put('/lawyer/profile', headers=auth(lawyer_id), json={'country':'Fictional Country','city':'Fictional City','professional_title':'Lawyer','practising_jurisdiction':'TEST','registration_body':'Fictional Registry','registration_number':'TEST-001'})
            if profile_response.status_code != 200: raise RuntimeError('Fictional lawyer profile could not be completed.')
            def check(response, expected=200):
                if response.status_code != expected: raise RuntimeError(f"Isolated API check failed: HTTP {response.status_code}")
                return response.json()
            check(await client.post("/case-consents", headers=auth(owner_id), json={"version": "2026-10-05-v1",
                "encryptedStorage": True, "aiAndLawyerReview": True, "editBeforeSubmission": True, "legalSupportSharing": True}), 201)
            for confirmed in [True, False]:
                case_id = str(uuid4())
                check(await client.put(f"/case-reports/{case_id}", headers=auth(owner_id), json={"testimony": STORY,
                    "platforms": ["fictional chat"], "share_with_lawyer": True}))
                with patch("cases.routers.mutations.get_triage_settings", return_value=settings):
                    check(await client.post(f"/cases/{case_id}/submit", headers=auth(owner_id)))
                    check(await client.post(f"/cases/{case_id}/submit", headers=auth(owner_id)))
                await run_once(sessions, settings, CfaAssessmentEngine(settings))
                if confirmed:
                    with patch("cases.review.get_triage_settings", return_value=settings):
                        check(await client.put(f"/review/cases/{case_id}/assessment-context", headers=auth(staff_id),
                            json=AssessmentContext(library_id=settings.library_id, library_version=settings.library_version,
                                jurisdictions=["TEST"], jurisdiction_status="confirmed", report_language="en", output_language="en").model_dump()))
                    with patch("cases.review.get_triage_settings", return_value=settings):
                        check(await client.post(f"/review/cases/{case_id}/triage", headers=auth(staff_id)))
                    await run_once(sessions, settings, CfaAssessmentEngine(settings))
                assessment = check(await client.get(f"/review/cases/{case_id}/assessment", headers=auth(staff_id)))
                if assessment["status"] != "complete":
                    raise RuntimeError("Live fictional assessment failed: " + str(assessment.get("error_code")))
                draft = assessment["assessment"]["result"]
                if confirmed and not draft["possible_violations"]:
                    raise RuntimeError("Fictional source was not classified; inspect the pilot output")
                if not confirmed and draft["possible_violations"]:
                    raise RuntimeError("Unconfirmed jurisdiction produced a legal claim")
                pack = draft["case_preparation"]
                if not pack["affidavit"]["paragraphs"] or pack["affidavit"]["execution_status"] != "not_sworn_or_signed":
                    raise RuntimeError("Fictional affidavit factual draft is missing or has an invalid execution status")
                if pack["affidavit"]["status"] != "draft_for_review" or pack["affidavit"]["drafting_mode"] != ("approved_template" if confirmed else "generic_fallback"):
                    raise RuntimeError("Affidavit template/jurisdiction gate failed")
                if not pack["evidence_inventory"]["no_evidence_submitted"]:
                    raise RuntimeError("Unexpected evidence invented in preparation pack")
                check(await client.put(f"/review/cases/{case_id}/assignment", headers=auth(staff_id), json={"lawyer_id": str(lawyer_id)}))
                check(await client.get(f"/review/cases/{case_id}/assessment", headers=auth(lawyer_id)))
                check(await client.get(f"/review/cases/{case_id}/preparation", headers=auth(lawyer_id)))
                if (await client.get(f"/review/cases/{case_id}/assessment", headers=auth(owner_id))).status_code != 404:
                    raise RuntimeError("Internal assessment visible to survivor")
                if (await client.get(f"/review/cases/{case_id}/preparation", headers=auth(owner_id))).status_code != 404:
                    raise RuntimeError("Internal draft documents visible to survivor")
                output["confirmed_jurisdiction" if confirmed else "unresolved_jurisdiction"] = assessment
    finally:
        app.dependency_overrides.clear(); await database.dispose()
    target = FIXTURE.parent / "cfa-fictional-assessment-output.json"
    target.write_text(json.dumps(output, indent=2, default=str) + "\n")
    print("PASS: HTTP report -> queued worker -> live CFA -> stored staff/lawyer draft; survivor blocked.")
    print("PASS: optional evidence, repeated submission, unresolved jurisdiction abstention.")
    print("PASS: affidavit facts, template/jurisdiction gating, optional-evidence inventory and private preparation endpoint.")
    print("Fictional output:", target)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(); parser.add_argument("--upload-fixture", action="store_true")
    asyncio.run(verify(parser.parse_args().upload_fixture))
