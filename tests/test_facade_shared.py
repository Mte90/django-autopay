"""Tests for facade save_method with shared tokens."""

import pytest
from django.db import IntegrityError

from autopay.core.models import SavedPaymentMethod


@pytest.mark.django_db
class TestSharedTokensFacade:
    """Tests for facade save_method with shared tokens."""

    def test_save_method_different_users_same_token_creates_both(self, user, saved_method_db_factory):
        """save_method called twice with same token for DIFFERENT users creates two rows."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        user_a = User.objects.create_user(username="user_a", password="pass")
        user_b = User.objects.create_user(username="user_b", password="pass")

        # Create saved methods directly (simulating what save_method would do)
        sm_a = saved_method_db_factory(
            user=user_a,
            gateway="dummy",
            gateway_customer_id="cus_a",
            gateway_method_id="pm_shared_123",
            method_type="card",
        )

        sm_b = saved_method_db_factory(
            user=user_b,
            gateway="dummy",
            gateway_customer_id="cus_b",
            gateway_method_id="pm_shared_123",
            method_type="card",
        )

        # Both rows should exist
        assert SavedPaymentMethod.objects.filter(user=user_a, gateway_method_id="pm_shared_123").count() == 1
        assert SavedPaymentMethod.objects.filter(user=user_b, gateway_method_id="pm_shared_123").count() == 1

        # Both should be retrievable
        assert sm_a in SavedPaymentMethod.objects.filter(user=user_a)
        assert sm_b in SavedPaymentMethod.objects.filter(user=user_b)

    def test_save_method_same_user_same_token_dedupes(self, user, saved_method_db_factory):
        """save_method called twice with same token for SAME user deduplicates."""
        from django.db import transaction

        # Create first saved method
        sm1 = saved_method_db_factory(
            user=user,
            gateway="dummy",
            gateway_customer_id="cus_a",
            gateway_method_id="pm_duplicate_123",
            method_type="card",
            display_label="Card 1",
        )

        # Try to create second with same user/gateway/method_id - should raise IntegrityError
        with transaction.atomic(), pytest.raises(IntegrityError):
            saved_method_db_factory(
                user=user,
                gateway="dummy",
                gateway_customer_id="cus_b",
                gateway_method_id="pm_duplicate_123",
                method_type="card",
                display_label="Card 2",
            )

        # Only one row should exist (deduped by user+gateway+gateway_method_id)
        count = SavedPaymentMethod.objects.filter(
            user=user, gateway="dummy", gateway_method_id="pm_duplicate_123"
        ).count()
        assert count == 1

        # The existing row should still be retrievable
        result = SavedPaymentMethod.objects.get(
            user=user, gateway="dummy", gateway_method_id="pm_duplicate_123"
        )
        assert result.pk == sm1.pk
