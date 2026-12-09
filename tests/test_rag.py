import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import boto3
from botocore.exceptions import NoCredentialsError, ReadTimeoutError
from botocore.stub import Stubber
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from configs.auth import auth_settings
from configs.rag import RagSettings, get_rag_settings
from includes.utils.database import get_db
from includes.utils.security import create_access_token
from rag.router import router


PILOT_ID = UUID("00000000-0000-4000-8000-000000000001")
PREFIX = "s3://adaba-test-reference/"
QUERY = "What label does the fictional Lantern bundle use?"


def settings(**changes):
    values = dict(
        enabled=True,
        region="eu-north-1",
        knowledge_base_id="TESTKB1234",
        source_s3_prefix=PREFIX,
        allowed_user_ids={PILOT_ID},
    )
    values.update(changes)
    return RagSettings(_env_file=None, **values)


def passage(text="The fictional Lantern bundle uses amber.", uri=None, **changes):
    value = {
        "content": {"type": "TEXT", "text": text},
        "location": {"type": "S3", "s3Location": {"uri": uri or PREFIX + "test-fixtures/example.txt"}},
        "score": 0.57,
        "metadata": {"unapproved_metadata": "must not be returned"},
    }
    value.update(changes)
    return value


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.settings = settings()
        self.user = SimpleNamespace(id=PILOT_ID)
        self.db = MagicMock()
        self.db.execute = AsyncMock(return_value=MagicMock())
        self.db.execute.return_value.scalar_one_or_none.return_value = self.user

        async def test_db():
            yield self.db

        self.app = FastAPI()
        self.app.include_router(router)
        self.app.dependency_overrides[get_db] = test_db
        self.app.dependency_overrides[get_rag_settings] = lambda: self.settings
        self.http = TestClient(self.app)
        self.addCleanup(self.http.close)
        self.auth_patch = patch.object(auth_settings, "secret_key", "test-only-signing-key-for-rag-tests-123456789")
        self.auth_patch.start()
        self.addCleanup(self.auth_patch.stop)
        self.headers = {"Authorization": "Bearer " + create_access_token(str(PILOT_ID))}

        # Explicit dummy credentials and Stubber prevent credential discovery and AWS traffic.
        self.aws = boto3.session.Session(
            aws_access_key_id="testing", aws_secret_access_key="testing"
        ).client("bedrock-agent-runtime", region_name="eu-north-1")
        self.stub = Stubber(self.aws)
        self.stub.activate()
        self.addCleanup(self.stub.deactivate)
        self.addCleanup(self.aws.close)
        self.session_patch = patch("rag.service.boto3.Session")
        self.session_factory = self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        self.session_factory.return_value.client.return_value = self.aws

    def expected_request(self):
        return {
            "knowledgeBaseId": "TESTKB1234",
            "retrievalQuery": {"text": QUERY},
            "retrievalConfiguration": {"vectorSearchConfiguration": {
                "numberOfResults": 5, "overrideSearchType": "SEMANTIC",
            }},
        }

    def request(self, body=None, headers=None):
        return self.http.post(
            "/rag/retrieve", json=body if body is not None else {"query": QUERY},
            headers=self.headers if headers is None else headers,
        )

    def test_signed_in_pilot_receives_sources_without_metadata_or_query_echo(self):
        self.stub.add_response("retrieve", {"retrievalResults": [passage()]}, self.expected_request())
        response = self.request({"query": "  " + QUERY + "  "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json(), {
            "mode": "retrieval_only",
            "has_more": False,
            "passages": [{
                "text": "The fictional Lantern bundle uses amber.",
                "source_uri": PREFIX + "test-fixtures/example.txt",
                "score": 0.57, "is_test_fixture": True,
            }],
        })
        self.stub.assert_no_pending_responses()
        config = self.session_factory.return_value.client.call_args.kwargs["config"]
        self.assertEqual(config.read_timeout, 15)
        self.assertEqual(config.retries["total_max_attempts"], 2)

    def test_missing_or_invalid_bearer_token_cannot_call_aws(self):
        for headers in ({}, {"Authorization": "Bearer invalid"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request(headers=headers).status_code, 401)
        self.session_factory.assert_not_called()

    def test_deleted_user_cannot_call_aws(self):
        self.db.execute.return_value.scalar_one_or_none.return_value = None
        self.assertEqual(self.request().status_code, 401)
        self.session_factory.assert_not_called()

    def test_authenticated_user_outside_pilot_cannot_call_aws(self):
        self.user.id = UUID("00000000-0000-4000-8000-000000000002")
        self.assertEqual(self.request().status_code, 403)
        self.session_factory.assert_not_called()

    def test_disabled_feature_cannot_call_aws(self):
        self.settings = settings(enabled=False)
        self.assertEqual(self.request().status_code, 503)
        self.session_factory.assert_not_called()

    def test_invalid_queries_and_client_selected_knowledge_base_are_rejected(self):
        for body in ({"query": "   "}, {"query": "a" * 2001}, {"query": 42},
                     {"query": QUERY, "knowledge_base_id": "OTHERKB123"},
                     {"query": QUERY, "number_of_results": 100}, {}):
            with self.subTest(body=body):
                self.assertEqual(self.request(body).status_code, 422)
        self.session_factory.assert_not_called()

    def test_empty_search_returns_no_invented_answer(self):
        self.stub.add_response("retrieve", {"retrievalResults": []}, self.expected_request())
        self.assertEqual(self.request().json(), {"mode": "retrieval_only", "passages": [], "has_more": False})

    def test_untrusted_locations_and_non_text_results_are_excluded(self):
        self.stub.add_response("retrieve", {"retrievalResults": [
            passage(uri="s3://adaba-test-reference-other/private.txt"),
            passage(uri="s3://another-bucket/private.txt"),
            passage(text="   "),
            passage(content={"type": "IMAGE", "byteContent": "data:image/png;base64,AA=="}),
            passage(uri=PREFIX + "approved/source.txt"),
        ], "nextToken": "next-page"}, self.expected_request())
        result = self.request().json()
        self.assertEqual(len(result["passages"]), 1)
        self.assertFalse(result["passages"][0]["is_test_fixture"])
        self.assertTrue(result["has_more"])

    def test_aws_errors_are_sanitized(self):
        for code in ("AccessDeniedException", "ThrottlingException", "ResourceNotFoundException"):
            with self.subTest(code=code):
                self.stub.add_client_error("retrieve", service_error_code=code,
                                           service_message="sensitive-upstream-details", expected_params=self.expected_request())
                response = self.request()
                self.assertEqual(response.status_code, 503)
                self.assertNotIn("sensitive-upstream-details", response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")

    def test_credentials_and_network_failures_are_sanitized(self):
        for error in (NoCredentialsError(), ReadTimeoutError(endpoint_url="https://private.example")):
            with self.subTest(error=type(error).__name__):
                self.session_factory.return_value.client.side_effect = error
                response = self.request()
                self.assertEqual(response.status_code, 503)
                self.assertNotIn("private.example", response.text)

    def test_guardrail_intervention_does_not_return_passages(self):
        self.stub.add_response("retrieve", {"guardrailAction": "INTERVENED", "retrievalResults": [passage()]}, self.expected_request())
        self.assertEqual(self.request().status_code, 503)


class ConfigurationTests(unittest.TestCase):
    def test_enabled_pilot_requires_complete_configuration(self):
        for invalid in ({"knowledge_base_id": ""}, {"source_s3_prefix": ""},
                        {"source_s3_prefix": "s3://bucket"}, {"source_s3_prefix": "s3:///"},
                        {"source_s3_prefix": "s3://bucket/?query=/"}, {"allowed_user_ids": set()},
                        {"max_results": 11}):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                settings(**invalid)

    def test_main_app_registers_existing_and_new_routes(self):
        from main import app

        paths = app.openapi()["paths"]
        self.assertIn("/health", paths)
        self.assertIn("/rag/retrieve", paths)
        self.assertIn("/cases", paths)


if __name__ == "__main__":
    unittest.main()
