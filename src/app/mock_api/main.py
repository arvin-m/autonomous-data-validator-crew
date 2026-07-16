from fastapi import FastAPI

app = FastAPI(title="mock-upstream-api")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
