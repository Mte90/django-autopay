# Nexi XPay Provider

Nexi integration for django-autopay with Hosted Payment Page (HPP) for on-session checkout and MIT (Merchant-Initiated Transaction) for off-session recurring charges.

## Installation

```bash
pip install "django-autopay[nexi]"
```

Or with uv:

```bash
uv add "django-autopay[nexi]"
```

## Setup

### 1. Create Nexi Account

1. Go to the [Nexi developer portal](https://developer.nexi.it/)
2. Get your API key from the XPay Web Back Office (Admin → APIKey)
3. Configure the notification URL in the XPay back office

### 2. Configure PAYMENT_VARIANTS

```python
# settings.py
import os

PAYMENT_VARIANTS = {
    "nexi": (
        "autopay.providers.nexi.NexiAutopayProvider",
        {
            "api_key": os.environ["NEXI_API_KEY"],
            "base_url": os.environ.get(
                "NEXI_BASE_URL",
                "https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v1",
            ),
            "language": "eng",  # ita|eng
        },
    ),
}
```

**Constructor parameters:**
- `api_key` (required): Nexi API key (UUID format)
- `base_url` (optional): Nexi API base URL
  - Production: `https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v1`
  - Sandbox: `https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1`
- `language` (optional, default="eng"): UI language (ita|eng)

### 3. Configure Base URL

Required for notification URLs:

```python
# settings.py
AUTOPAY_SITE_BASE_URL = "https://yourdomain.com"
```

### 4. Configure Webhook Endpoint

Configure Nexi to send notifications to the autopay webhook route (prefix depends on where you include `autopay.core.urls`):

```
POST /payments/webhook/nexi/
```

Or via the included URLs:

```python
# urls.py
from django.urls import include, path

urlpatterns = [
    path("", include("autopay.core.urls")),
]
```

## Features

### On-Session Checkout (HPP)

Nexi supports Hosted Payment Page (HPP) with automatic card-tokenization enrollment for recurring billing.

The provider plugs into django-payments: `get_form(payment)` creates the HPP order and raises `RedirectNeeded(hostedPage)` for the browser redirect; on the customer's return, the mounted django-payments process URL invokes `process_data(payment, request)`, which fetches the authoritative status from `GET /orders/{orderId}` (redirect parameters are never trusted), sets `payment.transaction_id` to the operation id, updates the payment status, and redirects to the payment's success/failure URL.

**Flow:**
1. User clicks "Pay with Nexi"
2. `get_form()` creates HPP order with `recurrence: CONTRACT_CREATION`
3. User is redirected to Nexi hosted page
4. User completes payment (card enrollment + authorization)
5. Nexi redirects back to your `resultUrl`
6. `process_data()` fetches order status and updates payment

**Recurrence Enrollment:**
- On successful payment, Nexi enrolls `MIT_UNSCHEDULED` contract
- Contract ID is stored in `payment.attrs.nexi_contract_id`
- Card details (brand, last4, expiry) are extracted and saved

### Off-Session Charges (MIT)

MIT (Merchant-Initiated Transaction) enables recurring charges without user present.

```python
from autopay.core.facade import Payments
from decimal import Decimal

# Charge using the enrolled contract
result = Payments.charge_off_session(
    saved_method=saved_method,
    amount=Decimal("25.00"),
    currency="EUR",
    description="Monthly subscription",
)

# Check status (MIT is synchronous, but PENDING is possible)
status = Payments.get_charge_status("nexi", result.transaction_id)
```

**Important:** MIT does not send webhooks — the operation result is returned synchronously as `CONFIRMED`, `PENDING`, or `FAILED`.

**Retry safety:** pass `idempotency_key` to `Payments.charge_off_session`: it is sent as the `Idempotency-Key` header and the Nexi `orderId` is derived from it, so a retry with the same key replays the same order instead of charging twice. Without a key, each call gets a fresh `orderId`.

### Save Method

After a successful on-session enrollment, call `save_method()` to extract the contract details:

```python
from autopay.core.facade import Payments

# After user completes on-session payment
saved_method = Payments.save_method(payment)
# The facade persists the SavedPaymentMethod row automatically.
# saved_method is a SavedMethod value object with gateway data.
```

### Validation

Validate a contract without charging:

```python
from autopay.core.facade import Payments

result = Payments.validate_method(saved_method)

# result.is_valid = True if contract is active
# result.is_expired = True if contractExpiryDate is in the past
# result.needs_refresh = True if validation failed
```

### List Saved Methods

List all active contracts for a customer:

```python
from autopay.core.facade import Payments

methods = Payments.list_saved_methods(user)
for method in methods:
    print(method.display_label, method.metadata)
```

### Revoke Method

Revoke a contract:

```python
from autopay.core.facade import Payments

Payments.revoke_method(saved_method)
```

### Refund

Refund a confirmed charge:

```python
from autopay.core.facade import Payments
from decimal import Decimal

# Full refund
result = Payments.refund("nexi", transaction_id, amount=None, reason="Customer request")

# Partial refund
result = Payments.refund("nexi", transaction_id, amount=Decimal("12.50"), reason="Partial")
```

## Webhooks

### Endpoint Wiring

Configure Nexi to send notifications to the autopay webhook route (prefix depends on where you include `autopay.core.urls`):

```
POST /autopay/payments/webhook/nexi/
```

### Content Type

Nexi sends **JSON** webhooks:

```json
{
  "eventId": "evt_xxx",
  "eventTime": "2024-01-01T10:00:00Z",
  "securityToken": "token_xxx",
  "operation": {
    "orderId": "ap123",
    "operationId": "op_xxx",
    "operationType": "AUTHORIZATION",
    "operationResult": "EXECUTED",
    ...
  }
}
```

### Verification

Nexi webhooks are verified via `securityToken` comparison:
- The token is compared against `payment.attrs.nexi_security_token` stored during HPP initialization
- Optional IP allowlist via `AUTOPAY_NEXI_ALLOWED_IPS` setting

**Gateway IPs:**
- `185.198.117.13`
- `185.198.117.14`
- `185.198.118.13`
- `185.198.118.14`

### Event Types

| OperationType | OperationResult | ChargeStatus |
|--------------|----------------|--------------|
| AUTHORIZATION | EXECUTED | CONFIRMED |
| AUTHORIZATION | PENDING | PENDING |
| AUTHORIZATION | DECLINED | FAILED |
| CARD_VERIFICATION | THREEDS_VALIDATED | CONFIRMED |
| REFUND | VOIDED | REFUNDED |
| REFUND | REFUNDED | REFUNDED |

## Capability Flags

```python
SUPPORTS_OFF_SESSION_CHARGE = True
SUPPORTS_LIST_METHODS = True
SUPPORTS_REVOKE = True
SUPPORTS_VALIDATE = True
SUPPORTS_REFRESH = False  # Card substitution needs on-session HPP flow
SUPPORTS_REFUND = True
SUPPORTS_WEBHOOK_VERIFICATION = True
```

## Supported Contract Types

- **MIT_UNSCHEDULED** — merchant-initiated unscheduled contract: charge any amount, at any time (default, fits recurring billing with variable amounts)
- **MIT_SCHEDULED** — Scheduled recurring charges (not yet supported)
- **CIT** — Credit card installment (not yet supported)

## PCI Compliance

Nexi HPP is PCI SAQ A compliant:
- Card data is never handled by your system
- All card tokenization occurs on Nexi's hosted page
- Only the `securityToken` and `contractId` are stored

## Sandbox Testing

Use test mode for development:

```python
PAYMENT_VARIANTS = {
    "nexi": (
        "autopay.providers.nexi.NexiAutopayProvider",
        {
            "api_key": "test_YourTestKey",
            "base_url": "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1",
        },
    ),
}
```

## Limitations

- `SUPPORTS_REFRESH = False` — Card substitution requires a new on-session HPP enrollment
- No 3DS support for MIT (only HPP supports 3DS via THREEDS_VALIDATED)
- MIT charges are synchronous (no webhook, use `get_charge_status` if PENDING)
