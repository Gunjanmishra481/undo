"""How Undo talks to a payment app (the partner). See docs/partner-api.md for the HTTP contract."""
from .base import PartnerAdapter, PartnerError, Payee, PaymentRecord

__all__ = ["PartnerAdapter", "PartnerError", "Payee", "PaymentRecord"]
