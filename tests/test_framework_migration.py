import importlib.util
from pathlib import Path
import unittest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from alembic.migration import MigrationContext
from alembic.operations import Operations

class MigrationTests(unittest.TestCase):
    def test_upgrade_unique_history_and_downgrade(self):
        module_path=Path(__file__).resolve().parents[1]/'migrations/versions/y6d123_assessment_framework.py'
        spec=importlib.util.spec_from_file_location('framework_migration',module_path)
        migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)
        engine=sa.create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE "case" (id CHAR(32) PRIMARY KEY)')
            conn.exec_driver_sql('CREATE TABLE "user" (id CHAR(32) PRIMARY KEY)')
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                inspector=sa.inspect(conn)
                self.assertIn('case_framework_review',inspector.get_table_names())
                self.assertEqual(inspector.get_unique_constraints('case_framework_review')[0]['column_names'],['case_id','version'])
                self.assertEqual(len(inspector.get_foreign_keys('case_framework_review')),2)
                migration.downgrade()
                self.assertNotIn('case_framework_review',sa.inspect(conn).get_table_names())
        engine.dispose()
