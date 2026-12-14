"""Stub subject model for the AUTOPAY_SUBJECT_MODEL test run.

Deliberately NOT a Django auth user: no password, no permissions, no
django.contrib.auth base — a plain domain entity like the Customer model
a billing service would key payment methods on.
"""
from django.db import models


class SubjectModel(models.Model):
    name = models.CharField(max_length=64)

    def __str__(self):
        return self.name
