"""Tests for Nexi XPay provider.

Uses responses to mock HTTP calls. Zero real network.
"""
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
import responses
from django.test import RequestFactory, override_settings
from django.urls import reverse
from payments import PaymentStatus, RedirectNeeded
from payments.models import PaymentAttributeProxy

from autopay.core.base import is_autopay_capable
from autopay.core.result import ChargeStatus
from autopay.core.saved_method import SavedMethod

try:
    from autopay.providers.nexi import NexiAutopayProvider
except ImportError:
    pytest.skip("Nexi provider not installed", allow_module_level=True)


@pytest.fixture
def nexi_provider():
    """Crea un provider Nexi con settings di test."""
    return NexiAutopayProvider(
        api_key="test_dummy",
        base_url="https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1",
        language="eng",
    )


@pytest.fixture
def saved_method():
    """Crea un SavedMethod per i test."""
    return SavedMethod(
        gateway="nexi",
        gateway_customer_id="apc123",
        gateway_method_id="c123",
        method_type="card",
        display_label="Card •••• 4242",
        is_active=True,
        metadata={"brand": "visa", "last4": "4242", "expiry": "2027-12"},
    )


class TestCapabilityFlags:
    """Test capability flags."""

    def test_supports_off_session_charge(self, nexi_provider):
        """SUPPORTS_OFF_SESSION_CHARGE = True."""
        assert nexi_provider.SUPPORTS_OFF_SESSION_CHARGE is True

    def test_supports_list_methods(self, nexi_provider):
        """SUPPORTS_LIST_METHODS = True."""
        assert nexi_provider.SUPPORTS_LIST_METHODS is True

    def test_supports_revoke(self, nexi_provider):
        """SUPPORTS_REVOKE = True."""
        assert nexi_provider.SUPPORTS_REVOKE is True

    def test_supports_validate(self, nexi_provider):
        """SUPPORTS_VALIDATE = True."""
        assert nexi_provider.SUPPORTS_VALIDATE is True

    def test_supports_refresh_false(self, nexi_provider):
        """SUPPORTS_REFRESH = False."""
        assert nexi_provider.SUPPORTS_REFRESH is False

    def test_supports_refund(self, nexi_provider):
        """SUPPORTS_REFUND = True."""
        assert nexi_provider.SUPPORTS_REFUND is True

    def test_supports_webhook_verification(self, nexi_provider):
        """SUPPORTS_WEBHOOK_VERIFICATION = True."""
        assert nexi_provider.SUPPORTS_WEBHOOK_VERIFICATION is True

    def test_is_autopay_capable(self, nexi_provider):
        """is_autopay_capable returns True."""
        assert is_autopay_capable(nexi_provider) is True


class TestInit:
    """Test __init__."""

    def test_requires_api_key(self):
        """__init__ raises ValueError if api_key is missing."""
        with pytest.raises(ValueError, match="api_key is required"):
            NexiAutopayProvider(api_key="")

    def test_requires_non_empty_api_key(self):
        """__init__ raises ValueError if api_key is whitespace."""
        with pytest.raises(ValueError, match="api_key is required"):
            NexiAutopayProvider(api_key="   ")

    def test_default_base_url(self):
        """Default base_url is prod."""
        provider = NexiAutopayProvider(api_key="test")
        assert provider.base_url == "https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v1"

    def test_custom_base_url(self):
        """Custom base_url is preserved."""
        provider = NexiAutopayProvider(api_key="test", base_url="https://custom.nexi.com/api")
        assert provider.base_url == "https://custom.nexi.com/api"

    def test_default_language(self):
        """Default language is 'eng'."""
        provider = NexiAutopayProvider(api_key="test")
        assert provider.language == "eng"


class TestChargeOffSession:
    """Test charge_off_session."""

    @responses.activate
    def test_executed_confirmed(self, nexi_provider, saved_method):
        """EXECUTED -> CONFIRMED."""
        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/orders/mit",
            json={
                "operation": {
                    "operationId": "mit_123",
                    "operationResult": "EXECUTED",
                    "operationAmount": 9999,
                    "operationCurrency": "EUR",
                }
            },
            status=200,
        )

        result = nexi_provider.charge_off_session(
            saved_method=saved_method,
            amount=Decimal("99.99"),
            currency="EUR",
            description="Test charge",
        )

        assert result.status == ChargeStatus.CONFIRMED
        assert result.transaction_id == "mit_123"
        assert result.amount_charged == Decimal("99.99")
        assert result.currency == "EUR"

    @responses.activate
    def test_pending(self, nexi_provider, saved_method):
        """PENDING -> PENDING."""
        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/orders/mit",
            json={
                "operation": {
                    "operationId": "mit_456",
                    "operationResult": "PENDING",
                    "operationAmount": 5000,
                    "operationCurrency": "EUR",
                }
            },
            status=200,
        )

        result = nexi_provider.charge_off_session(
            saved_method=saved_method,
            amount=Decimal("50.00"),
            currency="EUR",
        )

        assert result.status == ChargeStatus.PENDING

    @responses.activate
    def test_declined_failed(self, nexi_provider, saved_method):
        """DECLINED -> FAILED."""
        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/orders/mit",
            json={
                "operation": {
                    "operationId": "mit_789",
                    "operationResult": "DECLINED",
                    "operationAmount": 2500,
                    "operationCurrency": "EUR",
                }
            },
            status=200,
        )

        result = nexi_provider.charge_off_session(
            saved_method=saved_method,
            amount=Decimal("25.00"),
            currency="EUR",
        )

        assert result.status == ChargeStatus.FAILED

    @responses.activate
    def test_network_error_failed(self, nexi_provider, saved_method):
        """Network error -> FAILED without raising."""
        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/orders/mit",
            json={"errors": [{"code": "GW0000", "description": "Connection timeout"}]},
            status=503,
        )

        result = nexi_provider.charge_off_session(
            saved_method=saved_method,
            amount=Decimal("99.99"),
            currency="EUR",
        )

        assert result.status == ChargeStatus.FAILED
        assert "timeout" in result.message.lower()

    @responses.activate
    def test_minor_units_conversion(self, nexi_provider, saved_method):
        """Amount converted to minor units in request body."""
        def request_callback(request):
            import json
            body = json.loads(request.body)
            amount = body["order"]["amount"]
            assert amount == "9999"  # 99.99 EUR in minor units, string per XPay spec
            return (200, {}, '{"operation": {"operationId": "mit_123", "operationResult": "EXECUTED"}}')

        responses.add_callback(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/orders/mit",
            callback=request_callback,
        )

        result = nexi_provider.charge_off_session(
            saved_method=saved_method,
            amount=Decimal("99.99"),
            currency="EUR",
        )

        assert result.status == ChargeStatus.CONFIRMED

    @responses.activate
    def test_idempotency_key_deterministic_retry(self, nexi_provider, saved_method):
        """Same idempotency_key -> same orderId + Idempotency-Key header (no double charge on retry)."""
        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/orders/mit",
            json={"operation": {"operationId": "mit_idem", "operationResult": "EXECUTED"}},
            status=200,
        )

        for _ in range(2):
            result = nexi_provider.charge_off_session(
                saved_method=saved_method,
                amount=Decimal("10.00"),
                currency="EUR",
                idempotency_key="retry-key-1",
            )
            assert result.status == ChargeStatus.CONFIRMED

        first = json.loads(responses.calls[0].request.body)["order"]["orderId"]
        second = json.loads(responses.calls[1].request.body)["order"]["orderId"]
        assert first == second
        assert first.startswith("m")
        assert len(first) == 18
        assert responses.calls[0].request.headers["Idempotency-Key"] == "retry-key-1"
        assert responses.calls[1].request.headers["Idempotency-Key"] == "retry-key-1"

    @responses.activate
    def test_without_idempotency_key_random_order_id(self, nexi_provider, saved_method):
        """No idempotency_key -> fresh orderId per call, no Idempotency-Key header."""
        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/orders/mit",
            json={"operation": {"operationId": "mit_rand", "operationResult": "EXECUTED"}},
            status=200,
        )

        for _ in range(2):
            nexi_provider.charge_off_session(
                saved_method=saved_method,
                amount=Decimal("10.00"),
                currency="EUR",
            )

        first = json.loads(responses.calls[0].request.body)["order"]["orderId"]
        second = json.loads(responses.calls[1].request.body)["order"]["orderId"]
        assert first != second
        assert "Idempotency-Key" not in responses.calls[0].request.headers


class TestGetChargeStatus:
    """Test get_charge_status."""

    @responses.activate
    def test_voided_refunded(self, nexi_provider):
        """VOIDED/REFUNDED -> REFUNDED."""
        for op_result in ("VOIDED", "REFUNDED"):
            responses.add(
                responses.GET,
                "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_void",
                json={
                    "operation": {
                        "operationId": "mit_void",
                        "operationResult": op_result,
                        "operationAmount": 9999,
                        "operationCurrency": "EUR",
                    }
                },
                status=200,
            )

            result = nexi_provider.get_charge_status("mit_void")

            assert result.status == ChargeStatus.REFUNDED

    @responses.activate
    def test_executed(self, nexi_provider):
        """EXECUTED -> CONFIRMED."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_123",
            json={
                "operation": {
                    "operationId": "mit_123",
                    "operationResult": "EXECUTED",
                    "operationAmount": 9999,
                    "operationCurrency": "EUR",
                }
            },
            status=200,
        )

        result = nexi_provider.get_charge_status("mit_123")

        assert result.status == ChargeStatus.CONFIRMED

    @responses.activate
    def test_pending(self, nexi_provider):
        """PENDING -> PENDING."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_456",
            json={
                "operation": {
                    "operationId": "mit_456",
                    "operationResult": "PENDING",
                    "operationAmount": 5000,
                    "operationCurrency": "EUR",
                }
            },
            status=200,
        )

        result = nexi_provider.get_charge_status("mit_456")

        assert result.status == ChargeStatus.PENDING

    @responses.activate
    def test_lookup_error_failed(self, nexi_provider):
        """Lookup error -> FAILED."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_789",
            json={"error": "Not found"},
            status=404,
        )

        result = nexi_provider.get_charge_status("mit_789")

        assert result.status == ChargeStatus.FAILED


class TestRefund:
    """Test refund."""

    @responses.activate
    def test_full_refund_voided(self, nexi_provider):
        """Full refund (amount=None) -> VOIDED -> REFUNDED."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_123",
            json={
                "operation": {
                    "operationId": "mit_123",
                    "operationResult": "EXECUTED",
                    "operationAmount": 9999,
                    "operationCurrency": "EUR",
                    "operationTime": "2024-01-01T10:00:00Z",
                }
            },
            status=200,
        )

        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_123/actions",
            json={"defaultAmount": 9999},
            status=200,
        )

        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_123/refunds",
            json={"operationId": "refund_123", "amount": 9999},
            status=200,
        )

        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/refund_123",
            json={
                "operation": {
                    "operationId": "refund_123",
                    "operationResult": "VOIDED",
                    "operationAmount": 9999,
                    "operationCurrency": "EUR",
                }
            },
            status=200,
        )

        result = nexi_provider.refund("mit_123", amount=None, reason="Test refund")

        assert result.status == ChargeStatus.REFUNDED

    @responses.activate
    def test_partial_refund_executed(self, nexi_provider):
        """Partial refund -> EXECUTED -> PENDING."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_456",
            json={
                "operation": {
                    "operationId": "mit_456",
                    "operationResult": "EXECUTED",
                    "operationAmount": 10000,
                    "operationCurrency": "EUR",
                    "operationTime": "2024-01-01T10:00:00Z",
                }
            },
            status=200,
        )

        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_456/actions",
            json={"defaultAmount": 10000},
            status=200,
        )

        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_456/refunds",
            json={"operationId": "refund_456", "amount": 5000},
            status=200,
        )

        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/refund_456",
            json={
                "operation": {
                    "operationId": "refund_456",
                    "operationResult": "EXECUTED",
                    "operationAmount": 5000,
                    "operationCurrency": "EUR",
                }
            },
            status=200,
        )

        result = nexi_provider.refund("mit_456", amount=Decimal("50.00"), reason="Partial")

        assert result.status == ChargeStatus.PENDING

    @responses.activate
    def test_refund_error_failed(self, nexi_provider):
        """Refund error -> FAILED."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_789",
            json={
                "operation": {
                    "operationId": "mit_789",
                    "operationResult": "EXECUTED",
                    "operationAmount": 5000,
                    "operationCurrency": "EUR",
                    "operationTime": "2024-01-01T10:00:00Z",
                }
            },
            status=200,
        )

        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_789/actions",
            json={"defaultAmount": 5000},
            status=200,
        )

        def refund_callback(request):
            return (400, {}, '{"errors": [{"code": "GW0001", "description": "Already refunded"}]}')

        responses.add_callback(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_789/refunds",
            callback=refund_callback,
        )

        result = nexi_provider.refund("mit_789", amount=Decimal("25.00"), reason="Test")
        assert result.status == ChargeStatus.FAILED
        assert "Already refunded" in result.message


class TestListSavedMethods:
    """Test list_saved_methods."""

    @responses.activate
    def test_returns_methods(self, nexi_provider):
        """Returns list of SavedMethod from contracts."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/contracts/customers/apc123",
            json={
                "contracts": [
                    {
                        "contractId": "c1",
                        "contractType": "MIT_UNSCHEDULED",
                        "contractExpiryDate": "2027-12-31T23:59:59Z",
                    },
                    {
                        "contractId": "c2",
                        "contractType": "MIT_UNSCHEDULED",
                        "contractExpiryDate": "2025-06-30T23:59:59Z",
                    },
                ]
            },
            status=200,
        )

        methods = nexi_provider.list_saved_methods("apc123")

        assert len(methods) == 2
        assert methods[0].gateway_method_id == "c1"
        assert methods[0].metadata["contract_type"] == "MIT_UNSCHEDULED"
        assert methods[1].gateway_method_id == "c2"


class TestRevokeMethod:
    """Test revoke_method."""

    @responses.activate
    def test_success(self, nexi_provider, saved_method):
        """Revoke succeeds on 200/204."""
        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/contracts/c123/deactivation",
            json={},
            status=200,
        )

        nexi_provider.revoke_method(saved_method)
        # No exception = success

    @responses.activate
    def test_error_raises(self, nexi_provider, saved_method):
        """Revoke error raises RuntimeError."""
        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/contracts/c123/deactivation",
            json={"error": "Not found"},
            status=404,
        )

        with pytest.raises(RuntimeError, match="Nexi revoke failed"):
            nexi_provider.revoke_method(saved_method)


class TestValidateMethod:
    """Test validate_method."""

    @responses.activate
    def test_valid(self, nexi_provider):
        """Valid contract -> ValidationResult with is_valid=True."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/contracts/customers/apc123",
            json={
                "contracts": [
                    {
                        "contractId": "c123",
                        "contractType": "MIT_UNSCHEDULED",
                        "contractExpiryDate": "2027-12-31T23:59:59Z",
                    }
                ]
            },
            status=200,
        )

        result = nexi_provider.validate_method(
            SavedMethod(
                gateway="nexi",
                gateway_customer_id="apc123",
                gateway_method_id="c123",
                method_type="card",
            )
        )

        assert result.is_valid is True
        assert result.is_expired is False
        assert result.needs_refresh is False

    @responses.activate
    def test_expired(self, nexi_provider):
        """Expired contract -> ValidationResult with is_expired=True."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/contracts/customers/apc123",
            json={
                "contracts": [
                    {
                        "contractId": "c123",
                        "contractType": "MIT_UNSCHEDULED",
                        "contractExpiryDate": "2020-01-01T23:59:59Z",
                    }
                ]
            },
            status=200,
        )

        result = nexi_provider.validate_method(
            SavedMethod(
                gateway="nexi",
                gateway_customer_id="apc123",
                gateway_method_id="c123",
                method_type="card",
            )
        )

        assert result.is_valid is False
        assert result.is_expired is True
        assert result.needs_refresh is True

    @responses.activate
    def test_not_found(self, nexi_provider):
        """Contract not found -> is_valid=False, needs_refresh=True."""
        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/contracts/customers/apc123",
            json={"contracts": []},
            status=200,
        )

        result = nexi_provider.validate_method(
            SavedMethod(
                gateway="nexi",
                gateway_customer_id="apc123",
                gateway_method_id="c_missing",
                method_type="card",
            )
        )

        assert result.is_valid is False
        assert result.needs_refresh is True



class TestWebhookVerify:
    """Test webhook verification."""

    def test_malformed_json(self, nexi_provider):
        """Malformed JSON -> False."""
        assert nexi_provider.verify_webhook_request(b"not json", {"REMOTE_ADDR": "1.1.1.1"}) is False

    def test_missing_order_id(self, nexi_provider):
        """Missing orderId -> False."""
        raw_body = json.dumps({
            "eventId": "evt_123",
            "securityToken": "token_123",
        }).encode("utf-8")

        assert nexi_provider.verify_webhook_request(raw_body, {"REMOTE_ADDR": "1.1.1.1"}) is False

    def test_ip_allowlist_fail(self, nexi_provider):
        """IP not in allowlist -> False."""
        assert nexi_provider.verify_webhook_request(
            json.dumps({"eventId": "evt"}).encode(),
            {"REMOTE_ADDR": "1.2.3.4"},  # Not in allowlist
        ) is False


class TestWebhookEvent:
    """Test webhook_event_type and process_webhook_event."""

    def test_webhook_event_id(self, nexi_provider):
        """Extract eventId from payload."""
        payload = {
            "eventId": "evt_123",
            "securityToken": "token",
            "operation": {"operationId": "op_123"},
        }
        assert nexi_provider.webhook_event_id(payload) == "evt_123"

    def test_webhook_event_type(self, nexi_provider):
        """Extract event type from operationType."""
        payload = {"operation": {"operationType": "AUTHORIZATION", "operationId": "op1"}}
        assert nexi_provider.webhook_event_type(payload) == "payment.status"

        payload = {"operation": {"operationType": "REFUND", "operationId": "op2"}}
        assert nexi_provider.webhook_event_type(payload) == "refund"

    @pytest.mark.parametrize(
        "op_type,op_result,expected_status",
        [
            ("AUTHORIZATION", "EXECUTED", ChargeStatus.CONFIRMED),
            ("CARD_VERIFICATION", "THREEDS_VALIDATED", ChargeStatus.CONFIRMED),
            ("AUTHORIZATION", "PENDING", ChargeStatus.PENDING),
            ("DECLINED", "DECLINED", ChargeStatus.FAILED),
            ("REFUND", "VOIDED", ChargeStatus.REFUNDED),
        ],
    )
    def test_process_webhook_event(self, nexi_provider, op_type, op_result, expected_status):
        """process_webhook_event maps operationResult to ChargeStatus."""
        payload = {
            "eventId": "evt_123",
            "securityToken": "token",
            "operation": {
                "operationType": op_type,
                "operationId": "op_123",
                "operationResult": op_result,
            },
        }

        result = nexi_provider.process_webhook_event("payment.status", payload)

        assert result.processed is True
        assert result.action == "status_update"
        assert result.transaction_id == "op_123"
        assert result.new_status == expected_status


class TestFacadeRoundTrip:
    """Test facade integration."""

    @responses.activate
    def test_refund_through_facade(self, nexi_provider):
        """Refund via facade.Payments.refund."""
        from autopay.core.facade import Payments

        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_123",
            json={
                "operation": {
                    "operationId": "mit_123",
                    "operationResult": "EXECUTED",
                    "operationAmount": 9999,
                    "operationCurrency": "EUR",
                    "operationTime": "2024-01-01T10:00:00Z",
                }
            },
            status=200,
        )

        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_123/actions",
            json={"defaultAmount": 9999},
            status=200,
        )

        responses.add(
            responses.POST,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/mit_123/refunds",
            json={"operationId": "refund_123", "amount": 9999},
            status=200,
        )

        responses.add(
            responses.GET,
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1/operations/refund_123",
            json={
                "operation": {
                    "operationId": "refund_123",
                    "operationResult": "VOIDED",
                    "operationAmount": 9999,
                    "operationCurrency": "EUR",
                }
            },
            status=200,
        )

        result = Payments.refund("nexi", "mit_123", amount=Decimal("99.99"), reason="Test")

        assert result.status == ChargeStatus.REFUNDED


class FakePayment:
    """Minimal django-payments BasePayment stand-in using the real attribute proxy."""

    def __init__(self, pk=1, total=Decimal("50.00"), currency="EUR"):
        self.pk = pk
        self.id = pk
        self.total = total
        self.currency = currency
        self.description = "Test order"
        self.billing_first_name = "Mario"
        self.billing_last_name = "Rossi"
        self.billing_email = "mario@example.com"
        self.extra_data = ""
        self.transaction_id = ""
        self.status = PaymentStatus.WAITING
        self.captured_amount = Decimal(0)
        self.message = ""
        self.saved = 0

    @property
    def attrs(self):
        return PaymentAttributeProxy(self)

    def save(self, *args, **kwargs):
        self.saved += 1

    def change_status(self, status, message=""):
        self.status = status
        self.message = message
        self.save()

    def get_success_url(self):
        return "/payment/success/"

    def get_failure_url(self):
        return "/payment/failure/"

    def get_process_url(self):
        return f"/process/{self.pk}/"


class TestOnSession:
    """On-session HPP flow: get_form, process_data, save_method, notificationUrl."""

    BASE = "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1"

    @responses.activate
    @override_settings(AUTOPAY_SITE_BASE_URL="https://example.com")
    def test_get_form_redirects_and_persists_attrs(self, nexi_provider):
        payment = FakePayment(pk=7)
        responses.post(
            f"{self.BASE}/orders/hpp",
            json={"hostedPage": "https://xpay.example/hosted/abc", "securityToken": "tok-123"},
            status=200,
        )
        with pytest.raises(RedirectNeeded) as excinfo:
            nexi_provider.get_form(payment)
        assert excinfo.value.args[0] == "https://xpay.example/hosted/abc"

        body = json.loads(responses.calls[0].request.body)
        assert body["order"]["orderId"] == "ap7"
        assert body["order"]["amount"] == "5000"
        assert body["order"]["currency"] == "EUR"
        assert body["order"]["customerId"] == "apc7"
        assert body["paymentSession"]["actionType"] == "PAY"
        assert body["paymentSession"]["amount"] == "5000"
        assert body["paymentSession"]["recurrence"] == {
            "action": "CONTRACT_CREATION",
            "contractId": "c7",
            "contractType": "MIT_UNSCHEDULED",
        }
        expected_url = "https://example.com" + reverse("autopay_webhook", kwargs={"variant": "nexi"})
        assert body["paymentSession"]["notificationUrl"] == expected_url
        assert body["paymentSession"]["resultUrl"]
        assert body["paymentSession"]["cancelUrl"]

        assert payment.attrs.nexi_security_token == "tok-123"
        assert payment.attrs.nexi_contract_id == "c7"
        assert payment.attrs.nexi_customer_id == "apc7"
        assert payment.attrs.nexi_order_id == "ap7"
        assert payment.saved >= 1

    @override_settings(AUTOPAY_SITE_BASE_URL="https://example.com")
    def test_notification_url(self, nexi_provider):
        payment = FakePayment(pk=7)
        expected = "https://example.com" + reverse("autopay_webhook", kwargs={"variant": "nexi"})
        assert nexi_provider._build_notification_url(payment) == expected

    def test_get_token_from_request(self, nexi_provider):
        request = RequestFactory().get("/process/", {"orderId": "ap7"})
        assert nexi_provider.get_token_from_request(FakePayment(pk=7), request) == "ap7"

    @responses.activate
    @override_settings(AUTOPAY_SITE_BASE_URL="https://example.com")
    def test_process_data_success(self, nexi_provider):
        payment = FakePayment(pk=7, total=Decimal("50.00"))
        responses.post(
            f"{self.BASE}/orders/hpp",
            json={"hostedPage": "https://xpay.example/hosted/abc", "securityToken": "tok-123"},
            status=200,
        )
        with pytest.raises(RedirectNeeded):
            nexi_provider.get_form(payment)

        responses.get(
            f"{self.BASE}/orders/ap7",
            json={
                "order": {
                    "orderId": "ap7",
                    "operations": [
                        {
                            "operationId": "op-77",
                            "operationResult": "EXECUTED",
                            "operationTime": "2026-12-18T10:00:00Z",
                        }
                    ],
                }
            },
            status=200,
        )
        request = RequestFactory().get("/process/", {"orderId": "ap7"})
        response = nexi_provider.process_data(payment, request)
        assert response.url == "/payment/success/"
        assert payment.status == PaymentStatus.CONFIRMED
        assert payment.transaction_id == "op-77"
        assert payment.captured_amount == Decimal("50.00")

    @responses.activate
    def test_process_data_declined(self, nexi_provider):
        payment = FakePayment(pk=8)
        payment.attrs.nexi_order_id = "ap8"
        responses.get(
            f"{self.BASE}/orders/ap8",
            json={
                "order": {
                    "operations": [
                        {
                            "operationId": "op-88",
                            "operationResult": "DECLINED",
                            "operationTime": "2026-12-18T10:00:00Z",
                        }
                    ],
                }
            },
            status=200,
        )
        response = nexi_provider.process_data(payment, RequestFactory().get("/process/"))
        assert response.url == "/payment/failure/"
        assert payment.status == PaymentStatus.REJECTED
        assert payment.transaction_id == "op-88"

    @responses.activate
    def test_process_data_pending(self, nexi_provider):
        payment = FakePayment(pk=9)
        payment.attrs.nexi_order_id = "ap9"
        responses.get(
            f"{self.BASE}/orders/ap9",
            json={
                "order": {
                    "operations": [
                        {
                            "operationId": "op-99",
                            "operationResult": "PENDING",
                            "operationTime": "2026-12-18T10:00:00Z",
                        }
                    ],
                }
            },
            status=200,
        )
        response = nexi_provider.process_data(payment, RequestFactory().get("/process/"))
        assert response.url == "/payment/failure/"
        assert payment.status == PaymentStatus.WAITING

    @responses.activate
    @override_settings(AUTOPAY_SITE_BASE_URL="https://example.com")
    def test_save_method_round_trip(self, nexi_provider):
        payment = FakePayment(pk=11)
        responses.post(
            f"{self.BASE}/orders/hpp",
            json={"hostedPage": "https://xpay.example/hosted/abc", "securityToken": "tok-123"},
            status=200,
        )
        with pytest.raises(RedirectNeeded):
            nexi_provider.get_form(payment)

        responses.get(
            f"{self.BASE}/orders/ap11",
            json={
                "order": {
                    "orderId": "ap11",
                    "operations": [
                        {
                            "operationId": "op-111",
                            "operationResult": "EXECUTED",
                            "operationTime": "2026-12-18T10:00:00Z",
                            "paymentInstrumentInfo": {
                                "paymentInstrument": {
                                    "brand": "VISA",
                                    "last4": "4242",
                                    "expiryDate": "2027-12",
                                }
                            },
                        }
                    ],
                }
            },
            status=200,
        )
        method = nexi_provider.save_method(payment)
        assert method is not None
        assert method.gateway == "nexi"
        assert method.gateway_customer_id == "apc11"
        assert method.gateway_method_id == "c11"
        assert method.method_type == "card"
        assert method.display_label == "VISA •••• 4242"
        assert method.metadata == {"brand": "VISA", "last4": "4242", "expiry": "2027-12"}

    def test_save_method_without_attrs_returns_none(self, nexi_provider):
        assert nexi_provider.save_method(FakePayment(pk=12)) is None

    def test_verify_webhook_valid_and_invalid_token(self, nexi_provider, monkeypatch):
        payment = FakePayment(pk=7)
        payment.attrs.nexi_security_token = "tok-123"

        class FakePaymentModel:
            class DoesNotExist(Exception):
                pass

            objects = SimpleNamespace(get=lambda **kw: payment)

        monkeypatch.setattr("payments.get_payment_model", lambda: FakePaymentModel)

        payload = {
            "eventId": "e-1",
            "securityToken": "tok-123",
            "operation": {
                "orderId": "ap7",
                "operationId": "op-77",
                "operationResult": "EXECUTED",
                "operationType": "AUTHORIZATION",
            },
        }
        raw = json.dumps(payload).encode()
        assert nexi_provider.verify_webhook_request(raw, {"REMOTE_ADDR": "1.2.3.4"}) is True

        payload["securityToken"] = "wrong-token"
        raw = json.dumps(payload).encode()
        assert nexi_provider.verify_webhook_request(raw, {"REMOTE_ADDR": "1.2.3.4"}) is False
