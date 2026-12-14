"""Django settings for the subject-model test run.

Mirrors tests/settings.py but points AUTOPAY_SUBJECT_MODEL at a plain
non-auth stub model (tests_subject.SubjectModel). Run the suite with:

    uv run pytest -q -o DJANGO_SETTINGS_MODULE=tests.settings_subject
"""
from tests.settings import *

AUTOPAY_SUBJECT_MODEL = "tests_subject.SubjectModel"

INSTALLED_APPS = INSTALLED_APPS + ["tests_subject"]
