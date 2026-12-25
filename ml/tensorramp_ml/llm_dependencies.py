"""Pinned optional LLM runtime libraries, without importing ML packages."""
import sys


PINS = {"transformers": "4.51.3", "datasets": "3.6.0", "peft": "0.15.2",
        "accelerate": "1.6.0", "safetensors": "0.5.3", "jsonschema": "4.23.0",
        "numpy": "2.0.2"}
PYTHON_313_NUMPY = "2.2.6"


def runtime_pins(python_version=None):
    version = sys.version_info if python_version is None else python_version
    version_pair = tuple(version[:2])
    if version_pair > (3, 13):
        raise RuntimeError("The optional LLM runtime has no verified dependency pins for Python >3.13")
    pins = dict(PINS)
    if version_pair == (3, 13):
        pins["numpy"] = PYTHON_313_NUMPY
    return pins
