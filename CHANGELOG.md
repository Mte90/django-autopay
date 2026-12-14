# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-14

### Added

- `AUTOPAY_SUBJECT_MODEL` setting: saved payment methods can be owned by any
  model, not just the Django auth user. `SavedPaymentMethod.user` and
  `RefreshAttempt.initiated_by` follow it; the default remains
  `settings.AUTH_USER_MODEL`, so existing deployments are unaffected
  (same schema, same queries, same shipped migrations).
- `SavedPaymentMethod.subject` property alias (read/write) for the `user`
  field, for domain-accurate code in subject-model deployments.
- `get_subject_model()` / `get_subject_model_ref()` helpers in
  `autopay.core.models` (the subject-model equivalent of `get_user_model()`).
- `Payments.save_method(payment, subject=None)`: explicit owner for the saved
  method, for consumers whose django-payments `Payment.user` is not the
  payment-method owner. Defaults to `payment.user` (unchanged behavior).
- Subject-model test mode: `tests_subject` stub app (plain non-auth
  `SubjectModel`) + `tests.settings_subject` settings module; the suite runs
  green in both modes (`-o DJANGO_SETTINGS_MODULE=tests.settings_subject`).
- Migration drift guard (`tests/test_migrations.py`): `makemigrations --check`
  runs in both modes so the subject FK's inlined expression cannot silently
  regress to a concrete target.

### Changed

- `autopay/migrations/0001_initial.py` now resolves the subject FK target with
  `getattr(settings, "AUTOPAY_SUBJECT_MODEL", None) or settings.AUTH_USER_MODEL`
  instead of a bare `settings.AUTH_USER_MODEL` reference. In default deployments
  both resolve to `auth.User`, so applied state is identical; fresh
  subject-model projects get the FK on their own model with no consumer-side
  migrations. See README, "Configurable subject model", for the mechanism
  tradeoff versus Django's `swappable` machinery.
- The django-bolt REST API remains bound to `request.user` by design and is
  documented as unavailable in subject-model deployments; use the facade.

## [0.1.0]

- Initial development release (pre-announcement; see git history).
