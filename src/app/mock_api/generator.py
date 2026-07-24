import random

from faker import Faker

from app.mock_api.schemas import (
    Customer,
    InventoryItem,
    LoyaltyTier,
    Order,
    OrderLineItem,
    OrderStatus,
)

# Fixed seeds make the baseline dataset identical across process restarts,
# which the scenario harness relies on for repeatable runs.
fake = Faker()
Faker.seed(1337)
random.seed(1337)

PRODUCT_CATEGORIES = [
    "Electronics",
    "Home & Kitchen",
    "Apparel",
    "Sporting Goods",
    "Toys & Games",
    "Books",
    "Beauty",
    "Grocery",
]

PAYMENT_METHODS = ["credit_card", "debit_card", "paypal", "gift_card", "store_credit"]


def generate_customers(n: int = 50) -> list[Customer]:
    customers = []
    for i in range(1, n + 1):
        customers.append(
            Customer(
                customer_id=f"CUST-{i:05d}",
                first_name=fake.first_name(),
                last_name=fake.last_name(),
                email=fake.email(),
                phone=fake.phone_number(),
                address=fake.street_address(),
                city=fake.city(),
                state=fake.state_abbr(),
                zip_code=fake.zipcode(),
                country="US",
                loyalty_tier=random.choice(list(LoyaltyTier)),
                loyalty_points=random.randint(0, 10_000),
                created_at=fake.date_time_between(start_date="-2y", end_date="now"),
            )
        )
    return customers


def generate_inventory(n: int = 100) -> list[InventoryItem]:
    inventory = []
    for i in range(1, n + 1):
        inventory.append(
            InventoryItem(
                sku=f"SKU-{i:05d}",
                product_name=fake.catch_phrase(),
                category=random.choice(PRODUCT_CATEGORIES),
                unit_price=round(random.uniform(4.99, 499.99), 2),
                quantity_available=random.randint(0, 500),
                warehouse_location=f"WH-{random.randint(1, 6)}",
                reorder_threshold=random.randint(10, 50),
                last_restocked_at=fake.date_time_between(start_date="-90d", end_date="now"),
            )
        )
    return inventory


def generate_orders(
    n: int,
    customers: list[Customer],
    inventory: list[InventoryItem],
) -> list[Order]:
    orders = []
    for i in range(1, n + 1):
        customer = random.choice(customers)
        line_item_count = random.randint(1, 3)
        chosen_items = random.sample(inventory, k=line_item_count)
        line_items = [
            OrderLineItem(
                sku=item.sku,
                quantity=random.randint(1, 5),
                unit_price=item.unit_price,
            )
            for item in chosen_items
        ]
        total_amount = round(
            sum(li.unit_price * li.quantity for li in line_items), 2
        )
        orders.append(
            Order(
                order_id=f"ORD-{i:06d}",
                customer_id=customer.customer_id,
                line_items=line_items,
                status=random.choice(list(OrderStatus)),
                order_date=fake.date_time_between(start_date="-1y", end_date="now"),
                shipping_address=f"{customer.address}, {customer.city}, {customer.state} {customer.zip_code}",
                total_amount=total_amount,
                payment_method=random.choice(PAYMENT_METHODS),
            )
        )
    return orders
