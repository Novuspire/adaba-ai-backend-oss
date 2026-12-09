import unittest
from unittest.mock import patch
from configs.storage import StorageSettings
from includes.services.storage.factory import get_storage_service

class StorageConfigurationTests(unittest.TestCase):
    def test_empty_optional_endpoint_uses_aws_default_and_custom_endpoint_is_preserved(self):
        for configured, expected in [(None, None), ('', None), ('  ', None), ('https://storage.example.invalid', 'https://storage.example.invalid')]:
            with self.subTest(endpoint=configured), patch('includes.services.storage.factory.S3StorageService') as constructor:
                get_storage_service(StorageSettings(_env_file=None, provider='aws_s3', s3_endpoint_url=configured))
                self.assertEqual(constructor.call_args.kwargs['endpoint_url'], expected)
