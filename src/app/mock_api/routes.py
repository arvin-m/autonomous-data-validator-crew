from fastapi import APIRouter
from fastapi.responses import Response

from app.mock_api.faults import EndpointName, respond_with_faults
from app.mock_api.store import store

router = APIRouter()


@router.get("/orders")
async def get_orders() -> Response:
    records = [o.model_dump(mode="json") for o in store.orders]
    return await respond_with_faults(EndpointName.ORDERS, records)


@router.get("/inventory")
async def get_inventory() -> Response:
    records = [i.model_dump(mode="json") for i in store.inventory]
    return await respond_with_faults(EndpointName.INVENTORY, records)


@router.get("/customers")
async def get_customers() -> Response:
    records = [c.model_dump(mode="json") for c in store.customers]
    return await respond_with_faults(EndpointName.CUSTOMERS, records)
