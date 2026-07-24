from app.mock_api.generator import generate_customers, generate_inventory, generate_orders
from app.mock_api.schemas import Customer, InventoryItem, Order


class DataStore:
    def __init__(self) -> None:
        self.customers: list[Customer] = generate_customers()
        self.inventory: list[InventoryItem] = generate_inventory()
        self.orders: list[Order] = generate_orders(
            n=200, customers=self.customers, inventory=self.inventory
        )


# Generated once at import time and held for the process lifetime; only the
# fault registry (faults.py) mutates per-request behavior on top of this.
store = DataStore()
