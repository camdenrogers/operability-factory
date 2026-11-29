from ..models.profile import FactoryProfile
from .base import AdapterError, BackendAdapter, CompileInput
from .dynatrace import DynatraceAdapter
from .gcp import GcpAdapter
from .grafana import GrafanaAdapter


def adapter_for(profile: FactoryProfile) -> BackendAdapter:
    if profile.backend.type == "grafana":
        return GrafanaAdapter(profile.backend.grafana)
    if profile.backend.type == "dynatrace":
        return DynatraceAdapter()
    return GcpAdapter()


__all__ = ["AdapterError", "BackendAdapter", "CompileInput", "adapter_for"]
