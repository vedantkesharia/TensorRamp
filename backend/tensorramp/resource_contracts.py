"""Typed resource requests and inventory reports; memory units are integer bytes."""
from typing import List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

Precision = Literal["fp32", "fp16", "bf16", "int8", "int4"]


class ResourceRequirements(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    cpu_millicores: int = Field(default=1000, ge=1, le=1000000)
    ram_bytes: int = Field(default=0, ge=0, le=2**50)
    gpu_count: int = Field(default=0, ge=0, le=1)
    min_vram_bytes: int = Field(default=0, ge=0, le=2**50)
    precisions: List[Precision] = Field(default_factory=list)
    gpu_vendor: Optional[str] = Field(default=None, max_length=64)
    gpu_model: Optional[str] = Field(default=None, max_length=128)
    estimated_runtime_seconds: int = Field(default=60, ge=1, le=86400)
    priority: int = Field(default=0, ge=0, le=100)
    workload_type: Literal["training", "inference"] = "training"

    @model_validator(mode="after")
    def check_gpu(self):
        if self.gpu_count == 0 and (self.min_vram_bytes or self.precisions or self.gpu_vendor or self.gpu_model):
            raise ValueError("GPU constraints require one GPU")
        if self.gpu_count and not self.min_vram_bytes:
            raise ValueError("GPU request requires positive per-device VRAM")
        if len(set(self.precisions)) != len(self.precisions):
            raise ValueError("Duplicate precisions")
        return self


class DeviceCapability(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=128)
    vendor: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=128)
    total_vram_bytes: int = Field(gt=0, le=2**50)
    allocatable_vram_bytes: int = Field(ge=0, le=2**50)
    compute_capability: Optional[str] = Field(default=None, max_length=32)
    precisions: List[Precision]
    availability: Literal["available", "unavailable", "quarantined", "reclaiming"] = "available"

    @model_validator(mode="after")
    def check_capacity(self):
        if self.allocatable_vram_bytes > self.total_vram_bytes or len(set(self.precisions)) != len(self.precisions):
            raise ValueError("Invalid device capacity or precision list")
        return self


class HardwareInventory(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    worker_id: str = Field(min_length=1, max_length=36)
    execution_environment: str = Field(min_length=1, max_length=64)
    architecture: str = Field(min_length=1, max_length=64)
    cpu_millicores: int = Field(gt=0, le=1000000)
    ram_bytes: int = Field(gt=0, le=2**50)
    classification: Literal["simulated", "physical"]
    health: Literal["healthy", "unhealthy"]
    generation: int = Field(ge=1, le=2**63-1)
    devices: List[DeviceCapability] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def unique_devices(self):
        if len({d.id for d in self.devices}) != len(self.devices):
            raise ValueError("Duplicate device identity")
        return self
