"""Exercise the actual worker process without FastAPI's model-import side effects."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from sqlalchemy.ext.asyncio import create_async_engine
from includes.utils.database import Base, auto_discover_models


class WorkerEntrypointTests(unittest.IsolatedAsyncioTestCase):
    async def test_standalone_startup_check_and_empty_queue(self):
        with tempfile.TemporaryDirectory(prefix="adaba-worker-test-") as directory:
            url = "sqlite+aiosqlite:///" + str(Path(directory) / "fictional.db")
            auto_discover_models()
            engine = create_async_engine(url)
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            await engine.dispose()
            environment = {**os.environ, "DB_URL": url, "TRIAGE_ENABLED": "true", "TRIAGE_PROVIDER": "cfa",
                "CFA_SANDBOX_API_KEY": "fictional-test-key", "TRIAGE_ALLOWED_USER_IDS": json.dumps([str(uuid4())]),
                "CFA_PRIVATE_KNOWLEDGE_BASE_ID": "private-test-store",
                "TRIAGE_LIBRARY_ID": "fictional", "TRIAGE_LIBRARY_VERSION": "test-v1"}
            for flag in ["--check", "--once", "--drain"]:
                result = await asyncio.to_thread(subprocess.run, [sys.executable, "-m", "triage.worker", flag], env=environment,
                    cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)

    async def test_email_only_worker_starts_without_fastapi_and_reuses_process(self):
        with tempfile.TemporaryDirectory(prefix='adaba-email-worker-test-') as directory:
            url='sqlite+aiosqlite:///' + str(Path(directory) / 'fictional.db')
            auto_discover_models()
            engine=create_async_engine(url)
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            await engine.dispose()
            environment={**os.environ, 'DB_URL':url, 'DB_CONNECT_ARGS':'{}',
                'EMAIL_PROVIDER':'resend', 'EMAIL_RESEND_API_KEY':'fictional-test-key',
                'EMAIL_CASE_NOTIFICATIONS_ENABLED':'true'}
            script='''from triage.worker import handler
class Context:
    def get_remaining_time_in_millis(self): return 60000
for _ in range(2): handler({'email_only': True}, Context())
'''
            result=await asyncio.to_thread(subprocess.run,[sys.executable,'-c',script],env=environment,
                cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stderr)
