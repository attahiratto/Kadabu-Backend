# app/models/__init__.py
from .messages import ExpenseClaim, Notification, PushSubscription
from .orders import Order, OrderEvent, OrderItem, order_number_seq
from .organisations import DEFAULT_ORGANISATION_SLUG, Organisation
from .people import AuditLog, OtpCode, Session, User, UserChangeRequest, UserRole
from .sales import Customer, Sale, SaleItem, SalePayment, sale_number_seq
from .setup import Driver, ExpenseType, File, Product, Warehouse
from .stock import (
    SpotCheck,
    SpotCheckLine,
    StockLevel,
    StockMovement,
    StockRequest,
    StockRequestLine,
    stock_request_number_seq,
)
from .sync import SyncReceipt

# Tables no session may UPDATE or DELETE (enforced by a trigger in the first migration).
APPEND_ONLY_TABLES = ("audit_log", "order_events", "stock_movements", "sale_payments")

__all__ = [
    "APPEND_ONLY_TABLES",
    "DEFAULT_ORGANISATION_SLUG",
    "Organisation",
    "AuditLog",
    "Customer",
    "Driver",
    "ExpenseClaim",
    "ExpenseType",
    "File",
    "Notification",
    "Order",
    "OrderEvent",
    "OrderItem",
    "OtpCode",
    "Product",
    "PushSubscription",
    "Sale",
    "SaleItem",
    "SalePayment",
    "SyncReceipt",
    "Session",
    "SpotCheck",
    "SpotCheckLine",
    "StockLevel",
    "StockMovement",
    "StockRequest",
    "StockRequestLine",
    "User",
    "UserChangeRequest",
    "UserRole",
    "Warehouse",
    "order_number_seq",
    "sale_number_seq",
    "stock_request_number_seq",
]
