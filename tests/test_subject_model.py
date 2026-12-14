"""Subject-model mode: SavedPaymentMethod ownership follows AUTOPAY_SUBJECT_MODEL.

Runs only under tests.settings_subject, which points the subject FK at
tests_subject.SubjectModel — a plain non-auth stub, like the Customer model
a billing service would key payment methods on:

    uv run pytest -q -o DJANGO_SETTINGS_MODULE=tests.settings_subject

Default-mode runs skip this module; the shared `user` fixture (conftest)
yields a SubjectModel here so the rest of the suite exercises the same
create/charge/webhook/refund paths against the configured subject.
"""
import json
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.conf import settings

from autopay.core.base import AutopayProvider
from autopay.core.facade import Payments
from autopay.core.models import (
    ChargeRecord,
    SavedPaymentMethod,
    get_subject_model,
    get_subject_model_ref,
)
from autopay.core.result import ChargeStatus
from autopay.core.saved_method import SavedMethod

pytestmark = pytest.mark.skipif(
    getattr(settings, "AUTOPAY_SUBJECT_MODEL", None) != "tests_subject.SubjectModel",
    reason="subject-model mode only: run with -o DJANGO_SETTINGS_MODULE=tests.settings_subject",
)


def _make_saved_method(subject, **overrides):
    defaults = {
        "user": subject,
        "gateway": "dummy",
        "gateway_customer_id": "cust_subject",
        "gateway_method_id": "pm_subject",
        "method_type": "card",
        "display_label": "Subject Card",
    }
    defaults.update(overrides)
    return SavedPaymentMethod.objects.create(**defaults)


@pytest.mark.django_db
class TestSubjectModelTargets:
    """The FKs follow AUTOPAY_SUBJECT_MODEL; the field name stays `user`."""

    def test_subject_helpers(self):
        from tests_subject.models import SubjectModel

        assert get_subject_model_ref() == "tests_subject.SubjectModel"
        assert get_subject_model() is SubjectModel

    def test_fk_targets_subject_model(self):
        from autopay.core.models import RefreshAttempt
        from tests_subject.models import SubjectModel

        user_field = SavedPaymentMethod._meta.get_field("user")
        assert user_field.related_model is SubjectModel
        assert user_field.name == "user"  # column name unchanged (zero-break)
        initiated_by = RefreshAttempt._meta.get_field("initiated_by")
        assert initiated_by.related_model is SubjectModel

    def test_subject_property_alias(self, user):
        from tests_subject.models import SubjectModel

        sm = _make_saved_method(user)
        assert sm.subject is user

        other = SubjectModel.objects.create(name="Other")
        sm.subject = other
        assert sm.user is other
        sm.save()

        # Reverse descriptor lives on the subject model
        assert list(other.saved_payment_methods.all()) == [sm]


@pytest.mark.django_db
class TestSubjectPaths:
    """create/charge/webhook/refund with a non-auth subject, via the facade."""

    def test_create_and_list(self, user):
        sm = _make_saved_method(user)

        methods = Payments.list_saved_methods(user)
        assert [m.id for m in methods] == [sm.id]

    def test_charge(self, user):
        sm = _make_saved_method(user, gateway_method_id="pm_subject_charge")

        result = Payments.charge_off_session(sm.as_saved_method(), Decimal("25.00"), "USD")

        assert result.status == ChargeStatus.CONFIRMED
        assert result.amount_charged == Decimal("25.00")

    def test_webhook_updates_charge_and_emits_signal(self, user):
        from autopay.core.signals import webhook_processed

        sm = _make_saved_method(user, gateway_method_id="pm_subject_hook")
        ChargeRecord.objects.create(
            saved_method=sm,
            amount=1500,
            currency="EUR",
            description="Subject-mode charge",
            transaction_id="txn_subject_1",
            status=ChargeStatus.PENDING,
        )

        received = []

        def _capture(sender, **kwargs):
            received.append(kwargs)

        webhook_processed.connect(_capture, weak=False)
        try:
            result = Payments.process_webhook(
                "dummy",
                json.dumps(
                    {"id": "evt_subject_1", "type": "charge.succeeded", "transaction_id": "txn_subject_1"}
                ).encode(),
                {},
                "application/json",
            )
        finally:
            webhook_processed.disconnect(_capture)

        assert result.processed is True
        charge = ChargeRecord.objects.get(transaction_id="txn_subject_1")
        assert charge.status == ChargeStatus.CONFIRMED
        assert charge.saved_method.user == user
        assert received, "webhook_processed signal must be emitted"

    def test_refund(self, user):
        sm = _make_saved_method(user, gateway_method_id="pm_subject_refund")

        charge = Payments.charge_off_session(sm.as_saved_method(), Decimal("25.00"), "USD")
        result = Payments.refund("dummy", charge.transaction_id)

        assert result.status == ChargeStatus.REFUNDED
        assert result.amount_charged == Decimal("25.00")


class _SaveMethodProvider(AutopayProvider):
    """Minimal provider whose save_method returns a SavedMethod value object."""

    SUPPORTS_OFF_SESSION_CHARGE = True
    SUPPORTS_SAVE_METHOD = True

    def save_method(self, payment):
        return SavedMethod(
            gateway="dummy",
            gateway_customer_id="cust_subject",
            gateway_method_id="pm_subject_save",
            method_type="card",
            display_label="Subject Card",
        )


@pytest.mark.django_db
class TestSaveMethodSubject:
    """save_method: explicit subject kwarg, payment.user fallback, None path."""

    def _run(self, payment, subject=None):
        with patch("autopay.core.facade.provider_factory", return_value=_SaveMethodProvider()):
            return Payments.save_method(payment, subject=subject)

    def test_explicit_subject(self, user):
        payment = type("FakePayment", (), {"variant": "dummy", "user": None, "user_id": None})()

        result = self._run(payment, subject=user)

        assert result is not None
        sm = SavedPaymentMethod.objects.get(id=result.id)
        assert sm.user == user
        assert sm.subject == user

    def test_payment_user_fallback(self, user):
        # Default path: payment.user (the consumer Payment model's field) is
        # the subject — here a SubjectModel standing in for it.
        payment = type("FakePayment", (), {"variant": "dummy", "user": user, "user_id": user.id})()

        result = self._run(payment)

        assert result is not None
        assert SavedPaymentMethod.objects.get(id=result.id).user == user

    def test_no_subject_returns_none(self, user):
        payment = type("FakePayment", (), {"variant": "dummy", "user": None, "user_id": None})()

        assert self._run(payment) is None
        assert SavedPaymentMethod.objects.count() == 0
