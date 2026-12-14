"""Guard: shipped migrations must match the models under EITHER settings module.

The subject FK target is resolved per settings — the model
(autopay.core.models.get_subject_model_ref) and the migration inline the same
getattr expression — so `makemigrations --check` must stay clean in default
mode AND in subject mode (tests.settings_subject). If this test fails, a model
change was shipped without keeping the migration's inlined expression in sync
(makemigrations would regenerate a concrete target for whichever settings
were active — see the comment in autopay/migrations/0001_initial.py).
"""

import pytest
from django.core.management import call_command


@pytest.mark.django_db
def test_no_pending_migrations():
    """makemigrations --check passes under the active settings module."""
    call_command("makemigrations", "--check", "--dry-run", verbosity=0)
