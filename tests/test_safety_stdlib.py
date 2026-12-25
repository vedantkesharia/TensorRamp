import unittest
from tensorramp import providers

class SafetyTest(unittest.TestCase):
    def test_all_execution_providers_fail_closed(self):
        for name in ('local_execution', 'aws_execution', 'bedrock', 'paid_api', 'gpu_provisioning', 'artifact_upload'):
            with self.subTest(provider=name):
                with self.assertRaises(providers.ProviderDisabled):
                    getattr(providers, name).execute()
