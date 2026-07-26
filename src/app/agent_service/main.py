from fastapi import FastAPI

from app.mock_api.faults import EndpointName

from .runner import run_cycle

app = FastAPI(title="agent-service")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/run-cycle")
def run_cycle_endpoint(entity_type: EndpointName | None = None) -> dict[str, dict[str, int]]:
    """Fetch from the mock upstream API, validate, and run the agent graph over every
    incident found. Omit entity_type to run all three endpoints in one call."""
    entity_types = [entity_type] if entity_type is not None else list(EndpointName)
    return {et.value: run_cycle(et) for et in entity_types}
