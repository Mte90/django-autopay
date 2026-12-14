# django-autopay

Recurring / off-session charge extension for [django-payments](https://django-payments.readthedocs.io/en/latest/): save a payment method once, then charge it later without the user present — across PayPal, Mollie and Stripe with one uniform API.

Documentation: https://django-autopay.readthedocs.io/en/latest/

Example: [Run the interactive demo app](https://django-autopay.readthedocs.io/en/latest/quickstart.html#run-the-demo-app)

**Status: work in progress (0.2.0).** APIs are not stable yet.

## Quick Start

### Installation

**Supported versions:** Python >= 3.10, Django >= 5.2 (tested with 5.2/6.1).

```bash
pip install "django-autopay[all]"
```

Or with uv:

```bash
uv add "django-autopay[all]"
```

**Note:** The `[api]` extra (django-bolt) requires Python >= 3.12. On Python 3.10/3.11, installing `[all]` will skip django-bolt.

### Install Extras

| Extra | Description | Python |
|-------|-------------|--------|
| `[stripe]` | Stripe provider only | >= 3.10 |
| `[paypal]` | PayPal provider only | >= 3.10 |
| `[mollie]` | Mollie provider only | >= 3.10 |
| `[api]` | REST API (django-bolt) | >= 3.12 ⚠️ |
| `[all]` | All providers + API | >= 3.12 ⚠️ |
| `[dev]` | Development dependencies | >= 3.10 |

### Install from GitHub

The package installs straight from the git repository — useful before the first PyPI release or to track `main`:

```bash
uv add "django-autopay @ git+https://github.com/Mte90/django-autopay"
```

With all providers and the REST API:

```bash
uv add "django-autopay[all] @ git+https://github.com/Mte90/django-autopay"
```

Pin a branch, tag or commit by appending `@<ref>`:

```bash
uv add "django-autopay @ git+https://github.com/Mte90/django-autopay@v0.1.0"
```

## Configurable subject model

By default, saved payment methods belong to the Django auth user (`settings.AUTH_USER_MODEL`) — exactly as before. Consumer apps whose business entities are keyed on a domain model (e.g. a `Customer` that is not a Django user) can point ownership at their own model:

```python
# settings.py
AUTOPAY_SUBJECT_MODEL = "myapp.Customer"
```

Both `SavedPaymentMethod.user` and `RefreshAttempt.initiated_by` follow the setting. The column keeps its historical name `user` — every existing query, index and consumer keeps working unchanged — with a `subject` property alias for domain-accurate code. `Payments.save_method(payment, subject=customer)` accepts the owner explicitly; all other facade methods take the subject wherever they took the user.

**How the migrations stay valid for any target.** The model resolves the target as `getattr(settings, "AUTOPAY_SUBJECT_MODEL", None) or settings.AUTH_USER_MODEL`, and the shipped migration (`autopay/migrations/0001_initial.py`) inlines the same expression instead of a concrete model or a bare settings reference. It is evaluated when the migration module loads, so each project resolves its own subject model: default deployments resolve `auth.User` (byte-for-byte the pre-0.2.0 state), subject deployments resolve their model — one migration, valid for every target, no per-consumer `makemigrations` step.

**Why not Django's `swappable` machinery.** A `ForeignKey(..., swappable=...)` only serializes a `settings.<NAME>` reference when that setting exists in every deployment (Django 6.1 `related.py`, `swappable_setting` → `SettingsReference`); deployments that do not define `AUTOPAY_SUBJECT_MODEL` — i.e. every existing one — would crash loading the migration. The `getattr` default keeps the upgrade zero-break while still resolving per project. The tradeoff: the expression is fixed at process start (like `AUTH_USER_MODEL` itself — no `override_settings`), and future regenerations of that migration field would re-emit a concrete target, so `tests/test_migrations.py` runs `makemigrations --check` in both modes to catch drift.

**Limitation:** the django-bolt REST API binds ownership to `request.user` (the authenticated auth user) and is not usable in subject-model deployments — use the `Payments` facade instead.

To test both modes, this repo ships a stub subject app and a second settings module:

```bash
uv run pytest -q                                                      # default: auth-user subject
uv run pytest -q -o DJANGO_SETTINGS_MODULE=tests.settings_subject     # non-auth SubjectModel
```
