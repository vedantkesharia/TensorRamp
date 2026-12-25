"""Fail-closed placeholders: no provider contains external execution code."""
class ProviderDisabled(RuntimeError):
    pass

class DisabledProvider:
    def execute(self, *args, **kwargs):
        raise ProviderDisabled('Execution is disabled')

local_execution = DisabledProvider()
aws_execution = DisabledProvider()
bedrock = DisabledProvider()
paid_api = DisabledProvider()
gpu_provisioning = DisabledProvider()
artifact_upload = DisabledProvider()
