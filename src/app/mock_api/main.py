from fastapi import FastAPI

from app.mock_api import admin, routes

app = FastAPI(title="mock-upstream-api")
app.include_router(routes.router)
app.include_router(admin.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
