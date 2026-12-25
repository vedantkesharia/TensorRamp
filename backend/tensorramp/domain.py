from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field, ConfigDict, model_serializer
from .resource_contracts import ResourceRequirements

class Manifest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    schema_version: Literal['1'] = '1'
    model_reference: str = Field(min_length=1, max_length=500)
    model_revision: str = Field(min_length=1, max_length=200)
    dataset_reference: str = Field(min_length=1, max_length=500)
    dataset_fingerprint: str = Field(min_length=1, max_length=200)
    training_method: Literal['full', 'lora', 'qlora']
    training_config: Dict = Field(default_factory=dict)
    seed: int = Field(ge=0)
    required_capabilities: List[str] = Field(default_factory=list)
    expected_artifacts: List[str] = Field(default_factory=list)
    checkpoint_config: Dict = Field(default_factory=dict)
    environment: Dict = Field(default_factory=dict)
    resources: Optional[ResourceRequirements] = None

    @model_serializer(mode="wrap")
    def serialize_manifest(self, handler):
        data = handler(self)
        # Historical manifest hashes did not include this optional field.
        if self.resources is None:
            data.pop("resources", None)
        return data

TRANSITIONS = {'queued': {'cancelled'}, 'cancelled': set()}
def validate_transition(current, target):
    if target not in TRANSITIONS.get(current, set()):
        raise ValueError('Invalid job state transition')
