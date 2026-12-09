import unittest
from unittest.mock import MagicMock, patch
from botocore.exceptions import ClientError
from cases.assessment import AssessmentContext
from configs.triage import TriageSettings
from triage.engine import BedrockAssessmentEngine


class SourceBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.settings = TriageSettings(_env_file=None, source_s3_prefix="s3://approved-library/", knowledge_base_id="TESTSTORE0")
        self.context = AssessmentContext(library_id="local-laws", library_version="2", jurisdictions=["NG"],
            jurisdiction_status="confirmed", report_language="en", output_language="en")
        self.source = {"content": {"type": "TEXT", "text": "Fictional approved rule."},
            "location": {"type": "S3", "s3Location": {"uri": "s3://approved-library/v2/rule.txt"}},
            "metadata": {"publication_status": "approved", "library_id": "local-laws", "library_version": "2",
                "jurisdiction": "NG", "source_version": "2"}}
        self.retrieval = MagicMock()
        self.s3 = MagicMock()
        self.session = MagicMock()
        self.session.client.side_effect = lambda name, **kwargs: self.retrieval if name == "bedrock-agent-runtime" else self.s3

    def test_server_filters_and_returned_metadata_both_enforce_scope(self):
        wrong = dict(self.source, metadata=dict(self.source["metadata"], jurisdiction="GH"))
        self.retrieval.retrieve.return_value = {"retrievalResults": [wrong, self.source]}
        with patch("triage.engine.boto3.Session", return_value=self.session):
            result = BedrockAssessmentEngine(self.settings).retrieve({"story": "A fictional threat was reported."}, self.context)
        self.assertEqual(len(result), 1)
        conditions = self.retrieval.retrieve.call_args.kwargs["retrievalConfiguration"]["vectorSearchConfiguration"]["filter"]["andAll"]
        self.assertIn({"equals": {"key": "jurisdiction", "value": "NG"}}, conditions)
        self.s3.head_object.assert_called_once_with(Bucket="approved-library", Key="v2/rule.txt")

    def test_deleted_source_is_excluded_even_if_index_returns_it(self):
        self.retrieval.retrieve.return_value = {"retrievalResults": [self.source]}
        self.s3.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        with patch("triage.engine.boto3.Session", return_value=self.session):
            self.assertEqual(BedrockAssessmentEngine(self.settings).retrieve({"story": "Fictional report"}, self.context), {})
