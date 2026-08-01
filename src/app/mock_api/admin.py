from fastapi import APIRouter

from app.mock_api.faults import (
    FaultConfig,
    FaultInjectionRequest,
    ResetFaultsRequest,
    registry,
)

router = APIRouter(prefix="/admin")


@router.post("/inject-fault")
def inject_fault(request: FaultInjectionRequest) -> FaultConfig:
    return registry.add(request.endpoint, request.fault_type, request.params, request.expires_after)


@router.post("/reset-faults")
def reset_faults(request: ResetFaultsRequest | None = None) -> dict:
    endpoint = request.endpoint if request else None
    cleared_count = registry.reset(endpoint)
    return {
        "reset": True,
        "endpoint": endpoint.value if endpoint else "all",
        "cleared_count": cleared_count,
    }


@router.get("/faults")
def get_faults() -> dict[str, list[FaultConfig]]:
    active = registry.active()
    return {endpoint.value: faults for endpoint, faults in active.items()}
