"""Nexi XPay provider for django-autopay.

Implements Hosted Payment Page (HPP) for on-session checkout with
card-tokenization enrollment for recurring billing, and MIT (Mandate
Initiation Transaction) for off-session recurring charges.

Transport: JSON over HTTPS. Auth header `X-Api-Key` (UUID-format key) on
every call; `Correlation-Id` (UUID v4) mandatory on all calls.

Base URLs:
  - prod:  https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v1
  - sandbox: https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1
"""
import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone as django_timezone
from payments import PaymentError, PaymentStatus, RedirectNeeded

from autopay.core.base import AutopayProvider
from autopay.core.result import (
    ChargeResult,
    ChargeStatus,
    ValidationResult,
    WebhookEventResult,
)
from autopay.core.saved_method import SavedMethod

logger = logging.getLogger(__name__)


class NexiAutopayProvider(AutopayProvider):
    """Nexi XPay provider with on-session HPP and off-session MIT support.

    Supports:
      - On-session: Hosted Payment Page (HPP) with recurrence enrollment
        (MIT_UNSCHEDULED for recurring billing)
      - Off-session: MIT (Mandate Initiation Transaction) for recurring charges
      - Webhooks: S2S notifications for HPP events (not MIT)
    """

    SUPPORTS_OFF_SESSION_CHARGE = True
    SUPPORTS_LIST_METHODS = True
    SUPPORTS_REVOKE = True
    SUPPORTS_VALIDATE = True
    SUPPORTS_REFRESH = False
    SUPPORTS_REFUND = True
    SUPPORTS_WEBHOOK_VERIFICATION = True

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v1",
        language: str = "eng",
        **kwargs: Any,
    ) -> None:
        """Initialize the Nexi provider.

        Args:
            api_key: Nexi API key (required)
            base_url: Nexi API base URL (prod or sandbox)
            language: UI language (ita|eng)
        """
        if not api_key or not api_key.strip():
            raise ValueError("api_key is required for Nexi provider")

        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.language = language
        self._session = requests.Session()

        # Optional IP allowlist
        self._allowed_ips = getattr(settings, "AUTOPAY_NEXI_ALLOWED_IPS", None)

        super().__init__(**kwargs)

    def _api_headers(self, correlation_id: str | None = None, idempotency_key: str | None = None) -> dict[str, str]:
        """Build headers for API requests."""
        headers = {
            "X-Api-Key": self.api_key,
            "Content-Type": "application/json",
        }
        if correlation_id:
            headers["Correlation-Id"] = correlation_id
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _correlation_id(self) -> str:
        """Generate a UUID v4 correlation ID."""
        import uuid

        return str(uuid.uuid4())

    def _minor_to_amount(self, minor: int) -> Decimal:
        """Convert minor units to Decimal."""
        return Decimal(minor) / 100

    def _to_minor_units(self, amount: Decimal) -> int:
        """Convert Decimal to minor units (Nexi uses strings, but we convert internally)."""
        return int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    # -- On-session: get_form ------------------------------------------------

    def get_form(self, payment) -> Any:
        """Initiate HPP flow with recurrence enrollment.

        Creates an HPP order with:
          - actionType: PAY
          - recurrence: CONTRACT_CREATION with MIT_UNSCHEDULED
        """
        correlation_id = self._correlation_id()

        # Build request body
        body = {
            "order": {
                "orderId": f"ap{payment.pk}",
                "amount": str(self._to_minor_units(payment.total)),
                "currency": payment.currency.upper(),
                "customerId": f"apc{payment.pk}",
                "description": payment.description or "",
                "customerInfo": {
                    "cardHolderName": payment.billing_first_name or "",
                    "cardHolderEmail": payment.billing_email or "",
                },
            },
            "paymentSession": {
                "actionType": "PAY",
                "amount": str(self._to_minor_units(payment.total)),
                "captureType": "IMPLICIT",
                "language": self.language,
                "paymentService": "cards",
                "resultUrl": self.get_return_url(payment),
                "cancelUrl": self.get_return_url(payment),
                "notificationUrl": self._build_notification_url(payment),
                "recurrence": {
                    "action": "CONTRACT_CREATION",
                    "contractId": f"c{payment.pk}",
                    "contractType": "MIT_UNSCHEDULED",
                },
            },
        }

        resp = self._session.post(
            f"{self.base_url}/orders/hpp",
            json=body,
            headers=self._api_headers(correlation_id),
            timeout=30,
        )

        if resp.status_code != 200:
            raise RuntimeError(f"Nexi HPP init failed: {resp.status_code} {resp.text}")

        data = resp.json()
        hosted_page = data.get("hostedPage")
        if not hosted_page:
            raise RuntimeError("Nexi response missing hostedPage")

        # Store all 4 attrs in payment.extra_data via payment.attrs
        payment.attrs.nexi_security_token = data.get("securityToken", "")
        payment.attrs.nexi_contract_id = f"c{payment.pk}"
        payment.attrs.nexi_customer_id = f"apc{payment.pk}"
        payment.attrs.nexi_order_id = body["order"]["orderId"]
        payment.save()

        raise RedirectNeeded(hosted_page)

    def _build_notification_url(self, payment) -> str:
        """Build the notification URL for HPP webhooks.

        Follows the pattern from mollie provider, using django.urls.reverse
        for the autopay webhook route.
        """
        from django.conf import settings

        site_base = getattr(settings, "AUTOPAY_SITE_BASE_URL", "")
        if not site_base:
            raise ImproperlyConfigured("AUTOPAY_SITE_BASE_URL must be configured")

        # Use reverse to build the webhook path for the nexi variant
        webhook_path = reverse("autopay_webhook", kwargs={"variant": "nexi"})
        return site_base + webhook_path

    # -- On-session: process_data --------------------------------------------

    def get_token_from_request(self, payment, request) -> str:
        """Extract orderId from request (GET param)."""
        return request.GET.get("orderId", "")

    def process_data(self, payment, request):
        """Handle the customer's browser return from the Nexi hosted page.

        Redirect parameters are never trusted: the authoritative outcome is
        fetched from ``GET /orders/{orderId}`` and mapped onto the payment,
        then the browser is redirected to the success or failure URL.
        """
        try:
            order_id = payment.attrs.nexi_order_id
        except AttributeError:
            order_id = self.get_token_from_request(payment, request)
        if not order_id:
            raise PaymentError(code=400, message="Nexi orderId missing on payment return")

        resp = self._session.get(
            f"{self.base_url}/orders/{order_id}",
            headers=self._api_headers(self._correlation_id()),
            timeout=30,
        )
        if resp.status_code != 200:
            raise PaymentError(
                code=resp.status_code,
                message=f"Nexi order lookup failed for {order_id}: HTTP {resp.status_code}",
            )

        operations = resp.json().get("order", {}).get("operations", [])
        if not operations:
            raise PaymentError(code=404, message=f"Nexi order {order_id} has no operations")

        latest = max(operations, key=lambda x: x.get("operationTime", ""))
        operation_result = latest.get("operationResult", "")
        payment.transaction_id = latest.get("operationId", "")
        payment.save()

        if operation_result in ("EXECUTED", "THREEDS_VALIDATED"):
            payment.captured_amount = payment.total
            payment.change_status(PaymentStatus.CONFIRMED)
            return redirect(payment.get_success_url())
        if operation_result in ("PENDING", "AUTHORIZED"):
            payment.change_status(PaymentStatus.WAITING)
            return redirect(payment.get_failure_url())
        if operation_result == "DECLINED":
            payment.change_status(PaymentStatus.REJECTED)
            return redirect(payment.get_failure_url())
        if operation_result == "CANCELED":
            payment.change_status(PaymentStatus.CANCELLED)
            return redirect(payment.get_failure_url())
        payment.change_status(PaymentStatus.ERROR)
        return redirect(payment.get_failure_url())

    # -- Off-session: save_method --------------------------------------------

    def save_method(self, payment) -> SavedMethod | None:
        """Save method after successful on-session enrollment.

        Reads paymentInstrumentInfo from the last HPP operation to get
        card details (brand, last4, expiry).
        """
        # Use hasattr-style check (direct attribute access via PaymentAttributeProxy)
        try:
            order_id = payment.attrs.nexi_order_id
        except AttributeError:
            return None

        if not order_id:
            return None

        try:
            resp = self._session.get(
                f"{self.base_url}/orders/{order_id}",
                headers=self._api_headers(),
                timeout=30,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            operations = data.get("order", {}).get("operations", [])
            if not operations:
                return None
            latest = max(operations, key=lambda x: x.get("operationTime", ""))
            payment_instrument = latest.get("paymentInstrumentInfo", {})
        except (requests.RequestException, ValueError, KeyError) as e:
            logger.warning("Error fetching Nexi order %s: %s", order_id, e)
            return None

        brand = payment_instrument.get("paymentInstrument", {}).get("brand", "")
        last4 = payment_instrument.get("paymentInstrument", {}).get("last4", "????")
        expiry = payment_instrument.get("paymentInstrument", {}).get("expiryDate", "")

        display_label = f"{brand or 'CARD'} •••• {last4}" if brand else f"Card •••• {last4}"

        # Read other attrs safely
        try:
            customer_id = payment.attrs.nexi_customer_id or ""
            contract_id = payment.attrs.nexi_contract_id or ""
        except AttributeError:
            return None

        return SavedMethod(
            gateway="nexi",
            gateway_customer_id=customer_id,
            gateway_method_id=contract_id,
            method_type="card",
            display_label=display_label,
            metadata={
                "brand": brand,
                "last4": last4,
                "expiry": expiry,
            },
            is_active=True,
        )

    # -- Off-session: charge_off_session ------------------------------------

    def charge_off_session(
        self,
        saved_method: SavedMethod,
        amount: Decimal,
        currency: str,
        description: str = "",
        idempotency_key: str | None = None,
        metadata: dict | None = None,
    ) -> ChargeResult:
        """Charge off-session via MIT.

        Note: No webhook sent for MIT — use get_charge_status for sync polling.
        """
        import uuid

        correlation_id = self._correlation_id()

        if idempotency_key:
            # Retry safety: a retry with the same key must replay the same
            # order at Nexi (fresh random orderIds would double-charge), so
            # the orderId is derived deterministically. Hex stays within
            # Nexi's allowed charset and "m" + 17 hex chars meets the
            # 18-char recommendation.
            order_id = "m" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:17]
        else:
            order_id = f"m{uuid.uuid4().hex[:14]}"

        body = {
            "order": {
                "orderId": order_id,
                "amount": str(self._to_minor_units(amount)),
                "currency": currency.upper(),
                "customerId": saved_method.gateway_customer_id,
                "description": description[:255] if description else "",
            },
            "contractId": saved_method.gateway_method_id,
            "actionType": "PAY",
        }

        resp = self._session.post(
            f"{self.base_url}/orders/mit",
            json=body,
            headers=self._api_headers(correlation_id, idempotency_key),
            timeout=30,
        )

        if resp.status_code == 200:
            data = resp.json()
            operation = data.get("operation", {})
            operation_id = operation.get("operationId", "")
            operation_result = operation.get("operationResult", "")

            return self._map_charge_result(operation_result, operation_id, amount, currency, data)
        else:
            error_data = resp.json() if resp.content else {}
            return ChargeResult(
                status=ChargeStatus.FAILED,
                message=f"Nexi MIT error: {error_data.get('errors', [{}])[0].get('description', 'Unknown error') if error_data else 'HTTP error'}",
                transaction_id=None,
                raw_response={"status_code": resp.status_code, "body": error_data},
                amount_charged=None,
                currency=currency,
                requires_action=None,
                created_at=django_timezone.now(),
            )

    def _map_charge_result(
        self,
        operation_result: str,
        operation_id: str,
        amount: Decimal,
        currency: str,
        raw_response: dict,
    ) -> ChargeResult:
        """Map Nexi operationResult to ChargeStatus."""
        now = django_timezone.now()

        if operation_result == "EXECUTED":
            return ChargeResult(
                status=ChargeStatus.CONFIRMED,
                message="Charged successfully",
                transaction_id=operation_id,
                raw_response=raw_response,
                amount_charged=amount,
                currency=currency.upper(),
                requires_action=None,
                created_at=now,
            )
        elif operation_result == "PENDING":
            return ChargeResult(
                status=ChargeStatus.PENDING,
                message="Charge processing",
                transaction_id=operation_id,
                raw_response=raw_response,
                amount_charged=None,
                currency=currency.upper(),
                requires_action=None,
                created_at=now,
            )
        elif operation_result == "AUTHORIZED":
            return ChargeResult(
                status=ChargeStatus.PENDING,
                message="Authorization pending capture",
                transaction_id=operation_id,
                raw_response=raw_response,
                amount_charged=None,
                currency=currency.upper(),
                requires_action=None,
                created_at=now,
            )
        elif operation_result in ("DECLINED", "DENIED_BY_RISK", "THREEDS_FAILED", "FAILED", "CANCELED"):
            return ChargeResult(
                status=ChargeStatus.FAILED,
                message=f"Nexi charge failed: {operation_result}",
                transaction_id=operation_id,
                raw_response=raw_response,
                amount_charged=None,
                currency=currency.upper(),
                requires_action=None,
                created_at=now,
            )
        elif operation_result in ("VOIDED", "REFUNDED"):
            return ChargeResult(
                status=ChargeStatus.REFUNDED,
                message=f"Nexi {operation_result}",
                transaction_id=operation_id,
                raw_response=raw_response,
                amount_charged=None,
                currency=currency.upper(),
                requires_action=None,
                created_at=now,
            )
        else:
            return ChargeResult(
                status=ChargeStatus.PENDING,
                message=f"Unexpected Nexi status: {operation_result}",
                transaction_id=operation_id,
                raw_response=raw_response,
                amount_charged=None,
                currency=currency.upper(),
                requires_action=None,
                created_at=now,
            )

    # -- Off-session: get_charge_status -------------------------------------

    def get_charge_status(self, transaction_id: str) -> ChargeResult:
        """Poll the status of a transaction."""
        resp = self._session.get(
            f"{self.base_url}/operations/{transaction_id}",
            headers=self._api_headers(),
            timeout=30,
        )

        if resp.status_code != 200:
            return ChargeResult(
                status=ChargeStatus.FAILED,
                message=f"Nexi status lookup failed: {resp.status_code}",
                transaction_id=transaction_id,
                raw_response={"status_code": resp.status_code},
                amount_charged=None,
                currency=None,
                requires_action=None,
                created_at=django_timezone.now(),
            )

        data = resp.json()
        operation = data.get("operation", {})
        operation_result = operation.get("operationResult", "")
        return self._map_charge_result(operation_result, transaction_id, 0, "EUR", {"operation": operation})

    # -- Refund -------------------------------------------------------------

    def refund(
        self,
        transaction_id: str,
        amount: Decimal | None = None,
        reason: str = "",
    ) -> ChargeResult:
        """Refund a confirmed charge.

        Full refund if amount=None, partial otherwise.
        """
        import uuid

        correlation_id = self._correlation_id()
        idempotency_key = str(uuid.uuid4())

        # Fetch operation details
        resp = self._session.get(
            f"{self.base_url}/operations/{transaction_id}",
            headers=self._api_headers(correlation_id),
            timeout=30,
        )

        if resp.status_code != 200:
            return ChargeResult(
                status=ChargeStatus.FAILED,
                message=f"Nexi refund lookup failed: {resp.status_code}",
                transaction_id=None,
                raw_response={"status_code": resp.status_code},
                amount_charged=None,
                currency=None,
                requires_action=None,
                created_at=django_timezone.now(),
            )

        data = resp.json()
        operation = data.get("operation", {})
        operation_currency = operation.get("operationCurrency", "EUR")
        operation_amount = operation.get("operationAmount", 0)

        # Get refundable amount from actions endpoint
        actions_url = f"{self.base_url}/operations/{transaction_id}/actions"
        resp_actions = self._session.get(actions_url, headers=self._api_headers(correlation_id), timeout=30)
        actions_data = resp_actions.json() if resp_actions.status_code == 200 else {}
        default_amount = actions_data.get("defaultAmount", None)

        if amount is None:
            # Full refund: use defaultAmount if present, else operationAmount
            refund_amount = default_amount if default_amount is not None else operation_amount
        else:
            refund_amount = self._to_minor_units(amount)

        # POST refund
        body = {
            "amount": str(refund_amount),
            "currency": operation_currency,
            "description": reason[:255] if reason else "",
        }

        resp = self._session.post(
            f"{self.base_url}/operations/{transaction_id}/refunds",
            json=body,
            headers=self._api_headers(correlation_id, idempotency_key),
            timeout=30,
        )

        if resp.status_code == 200:
            data = resp.json()
            refund_op_id = data.get("operationId", transaction_id)
            resp_status = self._session.get(
                f"{self.base_url}/operations/{refund_op_id}",
                headers=self._api_headers(),
                timeout=30,
            )
            if resp_status.status_code == 200:
                refund_data = resp_status.json()
                refund_op = refund_data.get("operation", {})
                refund_result = refund_op.get("operationResult", "")

                if refund_result == "VOIDED":
                    return ChargeResult(
                        status=ChargeStatus.REFUNDED,
                        message="Full refund processed",
                        transaction_id=refund_op_id,
                        raw_response=refund_data,
                        amount_charged=Decimal(data.get("amount", 0)) / 100,
                        currency=operation_currency,
                        requires_action=None,
                        created_at=django_timezone.now(),
                    )
                elif refund_result == "EXECUTED":
                    return ChargeResult(
                        status=ChargeStatus.PENDING,
                        message="Partial refund processing",
                        transaction_id=refund_op_id,
                        raw_response=refund_data,
                        amount_charged=Decimal(data.get("amount", 0)) / 100,
                        currency=operation_currency,
                        requires_action=None,
                        created_at=django_timezone.now(),
                    )
                elif refund_result == "REFUNDED":
                    return ChargeResult(
                        status=ChargeStatus.REFUNDED,
                        message="Refund completed",
                        transaction_id=refund_op_id,
                        raw_response=refund_data,
                        amount_charged=Decimal(data.get("amount", 0)) / 100,
                        currency=operation_currency,
                        requires_action=None,
                        created_at=django_timezone.now(),
                    )
                elif refund_result in ("PENDING", "AUTHORIZED"):
                    return ChargeResult(
                        status=ChargeStatus.PENDING,
                        message=f"Refund {refund_result}",
                        transaction_id=refund_op_id,
                        raw_response=refund_data,
                        amount_charged=Decimal(data.get("amount", 0)) / 100,
                        currency=operation_currency,
                        requires_action=None,
                        created_at=django_timezone.now(),
                    )
                else:
                    return ChargeResult(
                        status=ChargeStatus.FAILED,
                        message=f"Unexpected refund status: {refund_result}",
                        transaction_id=refund_op_id,
                        raw_response=refund_data,
                        amount_charged=None,
                        currency=operation_currency,
                        requires_action=None,
                        created_at=django_timezone.now(),
                    )
            else:
                return ChargeResult(
                    status=ChargeStatus.FAILED,
                    message=f"Nexi refund status lookup failed: {resp_status.status_code}",
                    transaction_id=None,
                    raw_response={"status_code": resp_status.status_code},
                    amount_charged=None,
                    currency=operation_currency,
                    requires_action=None,
                    created_at=django_timezone.now(),
                )
        else:
            error_data = resp.json() if resp.content else {}
            return ChargeResult(
                status=ChargeStatus.FAILED,
                message=f"Nexi refund failed: {error_data.get('errors', [{}])[0].get('description', 'Unknown error') if error_data else 'HTTP error'}",
                transaction_id=None,
                raw_response={"status_code": resp.status_code, "body": error_data},
                amount_charged=None,
                currency=operation_currency,
                requires_action=None,
                created_at=django_timezone.now(),
            )

    # -- Off-session: list_saved_methods ------------------------------------

    def list_saved_methods(self, customer_id: str) -> list[SavedMethod]:
        """List saved methods for a customer."""
        resp = self._session.get(
            f"{self.base_url}/contracts/customers/{customer_id}",
            headers=self._api_headers(),
            timeout=30,
        )

        if resp.status_code != 200:
            return []

        data = resp.json()
        contracts = data.get("contracts", [])

        methods = []
        for contract in contracts:
            contract_id = contract.get("contractId", "")
            contract_type = contract.get("contractType", "")
            expiry = contract.get("contractExpiryDate", "")

            methods.append(
                SavedMethod(
                    gateway="nexi",
                    gateway_customer_id=customer_id,
                    gateway_method_id=contract_id,
                    method_type="card",
                    display_label="Nexi Contract ••••",
                    metadata={
                        "contract_type": contract_type,
                        "expiry": expiry,
                    },
                    is_active=expiry == "" or datetime.fromisoformat(expiry.replace("Z", "+00:00")) > django_timezone.now().replace(tzinfo=timezone.utc),
                )
            )

        return methods

    # -- Off-session: revoke_method -----------------------------------------

    def revoke_method(self, saved_method: SavedMethod) -> None:
        """Revoke a saved method."""
        resp = self._session.post(
            f"{self.base_url}/contracts/{saved_method.gateway_method_id}/deactivation",
            headers=self._api_headers(),
            timeout=30,
        )

        if resp.status_code not in (200, 204):
            raise RuntimeError(f"Nexi revoke failed: {resp.status_code} {resp.text}")

    # -- Off-session: validate_method ---------------------------------------

    def validate_method(self, saved_method: SavedMethod) -> ValidationResult:
        """Validate a saved method without charging."""
        customer_id = saved_method.gateway_customer_id

        resp = self._session.get(
            f"{self.base_url}/contracts/customers/{customer_id}",
            headers=self._api_headers(),
            timeout=30,
        )

        if resp.status_code != 200:
            return ValidationResult(
                is_valid=False,
                is_expired=False,
                needs_refresh=True,
                reason="Nexi contract lookup failed",
                checked_at=django_timezone.now(),
                raw_response={"status_code": resp.status_code},
            )

        data = resp.json()
        contracts = data.get("contracts", [])

        contract_found = False
        for contract in contracts:
            if contract.get("contractId") == saved_method.gateway_method_id:
                contract_found = True
                expiry = contract.get("contractExpiryDate", "")
                is_expired = False
                if expiry:
                    try:
                        exp_dt = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
                        is_expired = exp_dt < django_timezone.now().replace(tzinfo=timezone.utc)
                    except ValueError:
                        is_expired = False

                if is_expired:
                    return ValidationResult(
                        is_valid=False,
                        is_expired=True,
                        needs_refresh=True,
                        reason=f"Contract expired on {expiry}",
                        checked_at=django_timezone.now(),
                        raw_response=contract,
                    )

                return ValidationResult(
                    is_valid=True,
                    is_expired=False,
                    needs_refresh=False,
                    reason="Valid contract found",
                    checked_at=django_timezone.now(),
                    raw_response=contract,
                )

        if not contract_found:
            return ValidationResult(
                is_valid=False,
                is_expired=False,
                needs_refresh=True,
                reason="Contract not found",
                checked_at=django_timezone.now(),
                raw_response={"contracts": contracts},
            )

        return ValidationResult(
            is_valid=True,
            is_expired=False,
            needs_refresh=False,
            reason="Contract found and valid",
            checked_at=django_timezone.now(),
            raw_response=contracts,
        )

    # -- Webhook verification -----------------------------------------------

    def verify_webhook_request(self, raw_body: bytes, headers: dict[str, str]) -> bool:
        """Verify Nexi webhook request.

        Authenticity = securityToken comparison (constant-time).
        Optional IP allowlist via AUTOPAY_NEXI_ALLOWED_IPS setting.
        """
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return False

        # Extract orderId (check both locations)
        operation = payload.get("operation", {})
        order_id = operation.get("orderId") or payload.get("orderId")
        if not order_id:
            return False

        # Look up payment
        from payments import get_payment_model

        Payment = get_payment_model()
        try:
            payment = Payment.objects.get(pk=int(order_id.replace("ap", "")))
        except (ValueError, Payment.DoesNotExist):
            return False

        # Compare securityToken (constant-time)
        try:
            stored_token = payment.attrs.nexi_security_token or ""
        except AttributeError:
            stored_token = ""
        payload_token = payload.get("securityToken", "")
        if not hmac.compare_digest(stored_token, payload_token):
            return False

        # IP allowlist check
        if self._allowed_ips:
            client_ip = headers.get("REMOTE_ADDR", "")
            if client_ip not in self._allowed_ips:
                return False

        return True

    def webhook_event_id(self, payload: dict) -> str:
        """Extract event ID from webhook payload."""
        return payload.get("eventId", "")

    def webhook_event_type(self, payload: dict) -> str:
        """Extract event type from webhook payload."""
        operation = payload.get("operation", {})
        op_type = operation.get("operationType", "")

        if op_type in ("AUTHORIZATION", "CAPTURE", "VOID", "CARD_VERIFICATION"):
            return "payment.status"
        elif op_type == "REFUND":
            return "refund"
        return "payment.status"

    def process_webhook_event(self, event_type: str, payload: dict) -> WebhookEventResult | None:
        """Process Nexi webhook event."""
        operation = payload.get("operation", {})
        operation_result = operation.get("operationResult", "")

        if operation_result in ("EXECUTED", "THREEDS_VALIDATED"):
            return WebhookEventResult(
                processed=True,
                action="status_update",
                transaction_id=operation.get("operationId", ""),
                new_status=ChargeStatus.CONFIRMED,
            )
        elif operation_result in ("PENDING", "AUTHORIZED"):
            return WebhookEventResult(
                processed=True,
                action="status_update",
                transaction_id=operation.get("operationId", ""),
                new_status=ChargeStatus.PENDING,
            )
        elif operation_result in ("DECLINED", "DENIED_BY_RISK", "THREEDS_FAILED", "FAILED", "CANCELED"):
            return WebhookEventResult(
                processed=True,
                action="status_update",
                transaction_id=operation.get("operationId", ""),
                new_status=ChargeStatus.FAILED,
            )
        elif operation_result == "VOIDED":
            return WebhookEventResult(
                processed=True,
                action="status_update",
                transaction_id=operation.get("operationId", ""),
                new_status=ChargeStatus.REFUNDED,
            )
        elif operation_result == "REFUNDED":
            return WebhookEventResult(
                processed=True,
                action="refund",
                transaction_id=operation.get("operationId", ""),
            )

        return WebhookEventResult(processed=False, action="ignored", transaction_id=None)


# Django settings integration
def get_nexi_provider() -> NexiAutopayProvider:
    """Lazy provider factory for django-payments."""
    from django.conf import settings

    variant = getattr(settings, "PAYMENT_VARIANTS", {}).get("nexi", None)
    if not variant:
        raise ImproperlyConfigured("Nexi variant not configured in PAYMENT_VARIANTS")

    provider_class, options = variant
    return provider_class(**options)
