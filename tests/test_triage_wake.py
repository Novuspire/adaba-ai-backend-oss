import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from botocore.exceptions import ClientError
from configs.triage import TriageSettings
from triage.wake import wake_worker
from triage.worker import handler

ARN = "arn:aws:lambda:eu-central-1:123456789012:function:adaba-triage-worker"


class WakeWorkerTests(unittest.TestCase):
    def settings(self, function=""):
        return TriageSettings(_env_file=None, wake_function=function)

    def test_unconfigured_wake_is_a_no_op(self):
        with patch("triage.wake.boto3.Session") as session:
            self.assertFalse(wake_worker(self.settings()))
        session.assert_not_called()

    def test_wake_invokes_the_function_asynchronously_in_its_arn_region(self):
        with patch("triage.wake.boto3.Session") as session:
            self.assertTrue(wake_worker(self.settings(ARN)))
        self.assertEqual(session.return_value.client.call_args.kwargs["region_name"], "eu-central-1")
        session.return_value.client.return_value.invoke.assert_called_once_with(
            FunctionName=ARN, InvocationType="Event", Payload=b"{}")

    def test_bare_name_uses_default_region_and_failure_is_not_fatal(self):
        with patch("triage.wake.boto3.Session") as session:
            session.return_value.client.return_value.invoke.side_effect = ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "Invoke")
            self.assertFalse(wake_worker(self.settings("adaba-triage-worker")))
        self.assertIsNone(session.return_value.client.call_args.kwargs["region_name"])


class LambdaHandlerTests(unittest.TestCase):
    def setUp(self):
        mock=patch('triage.worker.drain_email_jobs', new_callable=AsyncMock)
        mock.start(); self.addCleanup(mock.stop)
        transcription=patch('cases.transcription_worker.run',new_callable=AsyncMock)
        transcription.start(); self.addCleanup(transcription.stop)

    context = SimpleNamespace(get_remaining_time_in_millis=lambda: 900_000)

    def test_handler_drains_with_the_invocation_deadline(self):
        with patch("triage.worker.main", new=AsyncMock(return_value=False)) as main, \
                patch("triage.worker.wake_worker") as wake:
            handler({}, self.context)
        self.assertTrue(main.call_args.kwargs["drain_queue"])
        self.assertEqual(main.call_args.kwargs["remaining"](), 900)
        wake.assert_not_called()

    def test_handler_hands_unfinished_work_to_a_fresh_invocation(self):
        settings = TriageSettings(_env_file=None, wake_function=ARN)
        with patch("triage.worker.main", new=AsyncMock(return_value=True)), \
                patch("triage.worker.get_triage_settings", return_value=settings), \
                patch("triage.worker.wake_worker") as wake:
            handler({}, self.context)
        wake.assert_called_once_with(settings)


class LibraryHandlerTests(unittest.TestCase):
    def test_library_wake_does_not_drain_or_depend_on_triage(self):
        from triage.worker import handler
        from unittest.mock import AsyncMock, patch
        context = __import__("types").SimpleNamespace(get_remaining_time_in_millis=lambda: 850000)
        with patch('triage.worker.drain_email_jobs', new_callable=AsyncMock), patch('library.worker.drain', new_callable=AsyncMock) as library, patch('triage.worker.main') as triage:
            handler({'library_only': True}, context)
            library.assert_awaited_once()
            triage.assert_not_called()
