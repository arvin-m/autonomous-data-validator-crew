from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class OrderStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    RETURNED = "returned"


class LoyaltyTier(str, Enum):
    BRONZE = "bronze"
    SILVER = "silver"
    GOLD = "gold"
    PLATINUM = "platinum"


class Customer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: str
    first_name: str
    last_name: str
    email: str
    phone: str
    address: str
    city: str
    state: str
    zip_code: str
    country: str
    loyalty_tier: LoyaltyTier
    loyalty_points: int = Field(strict=True)
    created_at: datetime


class InventoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    product_name: str
    category: str
    unit_price: float = Field(strict=True)
    quantity_available: int
    warehouse_location: str
    reorder_threshold: int
    last_restocked_at: datetime


class OrderLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    quantity: int
    unit_price: float


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str
    customer_id: str
    line_items: list[OrderLineItem]
    status: OrderStatus
    order_date: datetime
    shipping_address: str
    total_amount: float = Field(strict=True)
    payment_method: str
