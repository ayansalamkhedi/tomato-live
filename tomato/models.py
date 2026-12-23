from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (AliasChoices, BaseModel, ConfigDict, Field, FiniteFloat,
                      StringConstraints, field_validator, model_validator)

ID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Money = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
Count = Annotated[int, Field(strict=True, ge=0, le=1000)]
Status = Literal["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Point(Model):
    lat: float = Field(ge=-90, le=90, strict=True)
    lng: float = Field(ge=-180, le=180, strict=True, validation_alias=AliasChoices("lng", "lon"))


class Ping(Point):
    timestamp: FiniteFloat | None = None  # informational only, never drives online status
    heading: float | None = Field(default=None, ge=0, le=360)
    speed: float | None = Field(default=None, ge=0)


class Fixtures(Model):
    riders: Count
    restaurants: Count
    customers: Count
    near: Point
    rider_capacity: int = Field(default=2, ge=1, le=20, strict=True)


class Credential(BaseModel):
    id: str
    token: str


class RiderCredential(Credential):
    capacity: int


class Actors(BaseModel):
    riders: list[RiderCredential]
    restaurants: list[Credential]
    customers: list[Credential]


class Item(Model):
    name: ID | None = None
    item_id: ID | int | None = Field(None, validation_alias=AliasChoices("item_id", "id", "sku", "menu_item_id"))
    quantity: int = Field(default=1, ge=1, le=1000, strict=True, validation_alias=AliasChoices("quantity", "qty"))
    price: Money | None = Field(default=None, validation_alias=AliasChoices("price", "unit_price"))

    @model_validator(mode="after")
    def description(self):
        if self.name is None and self.item_id is None:
            raise ValueError("Supply item name or item_id")
        return self


class NewOrder(Model):
    restaurant_id: ID
    customer_id: ID | None = None
    items: list[Item] = Field(default_factory=list, max_length=100)
    total: Money | None = Field(None, validation_alias=AliasChoices("total", "amount", "total_amount"))
    delivery_location: Point | None = Field(None, validation_alias=AliasChoices(
        "delivery_location", "dropoff", "drop", "delivery", "dropoff_location", "delivery_address"))
    pickup_location: Point | None = Field(None, validation_alias=AliasChoices("pickup_location", "pickup"))

    @model_validator(mode="before")
    @classmethod
    def flat_coords(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            for prefix in ("delivery", "dropoff", "drop", "pickup"):
                if f"{prefix}_lat" in data and f"{prefix}_lng" in data:
                    key = "pickup_location" if prefix == "pickup" else "delivery_location"
                    if key not in data:
                        data[key] = {k: data.pop(f"{prefix}_{k}") for k in ("lat", "lng")}
        return data

    @model_validator(mode="after")
    def calculate(self):
        if self.items and all(i.price is not None for i in self.items):
            subtotal = sum(i.quantity * i.price for i in self.items)
            if subtotal > Decimal("9999999999.99"):
                raise ValueError("Subtotal exceeds the supported amount")
            if self.total is not None and self.total != subtotal:
                raise ValueError("total must match item subtotal")
            self.total = subtotal
        if self.total is None:
            raise ValueError("Supply total or priced items")
        return self


class Change(Model):
    status: Status = Field(validation_alias=AliasChoices("status", "new_status", "to"))

    @field_validator("status", mode="before")
    @classmethod
    def normalize(cls, value):
        return value.strip().upper().replace("CANCELED", "CANCELLED") if isinstance(value, str) else value


class PaymentData(Model):
    order_id: ID
    amount: Money


class Payment(Model):
    id: ID
    type: Literal["payment.succeeded"]
    data: PaymentData


class Question(Model):
    order_id: ID
    question: str = Field(min_length=1, max_length=500,
                          validation_alias=AliasChoices("question", "message", "query"))


class OrderView(BaseModel):
    id: str
    order_id: str
    status: Status
    total: float
    customer_id: str
    restaurant_id: str
    rider_id: str | None
    paid: bool
    payment_status: str
    pickup_location: Point
    delivery_location: Point
    rider_location: Point | None
    rider_online: bool | None
    eta_seconds: int | None
    eta_minutes: int | None
    eta: int | None
    created_at: float
    updated_at: float


class Offer(BaseModel):
    order_id: str
    offer_id: str
    expires_at: float
    distance_km: float
    radius_km: float


class Offers(BaseModel):
    offers: list[Offer]


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[dict] = []


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class LocationReceipt(BaseModel):
    rider_id: str
    online: bool
    last_seen: float


class PaymentReceipt(BaseModel):
    received: bool
    order_id: str
    paid: bool


class Stop(Point):
    action: Literal["pickup", "dropoff"]
    order_id: str
    eta_seconds: int


class Itinerary(BaseModel):
    batched: bool
    distance_km: float
    stops: list[Stop]


class ToolCall(BaseModel):
    name: Literal["get_order_tracking", "classify_delay"]
    arguments: dict[str, str]
    result: dict


class SupportReply(BaseModel):
    answer: str
    order_id: str
    status: Status
    intent: Literal["track", "delay", "other"]
    eta_seconds: int | None
    delay_reason: str | None
    tool_calls: list[ToolCall]


class DelayEntry(BaseModel):
    order_id: str
    status: Status
    reason: str
    explanation: str
    stage_seconds: int
    threshold_exceeded: bool


class DelayReport(BaseModel):
    counts: dict[str, int]
    orders: list[DelayEntry]
