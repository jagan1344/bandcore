"""Identifier mapping, phase 1: database-free checks (matrix section J and tenor parsing)."""

from __future__ import annotations

import re

import pytest
from sqlalchemy import create_engine, inspect

from bondcore.config import PROJECT_ROOT
from bondcore.db import models as m
from bondcore.services.identifiers import tenor_from_ref

SRC = PROJECT_ROOT / "src" / "bondcore"


@pytest.mark.parametrize("ref,days", [("91-Day", 91), ("182-Day", 182), ("364-Day", 364), (" 91 - day ", 91),
                                      ("6.57% GS 2033", None), ("91 Day", None), ("", None), ("CMB 2026", None)])
def test_tenor_from_ref(ref, days):
    assert tenor_from_ref(ref) == days


def _py_sources():
    return [p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts]


def test_j1_isin_check_digit_only_used_inside_import_rules():
    """No code path computes an ISIN: the check-digit function is only called next to its definition."""
    users = {p.relative_to(SRC).as_posix() for p in _py_sources() if "isin_check_digit(" in p.read_text(encoding="utf-8")}
    # bonds.py defines a validator *method* named isin_check_digit; it calls isin_valid, not the generator
    users.discard("api/routers/bonds.py")
    assert users == {"marketdata/import_rules.py"}


def test_j1_no_attribute_assignment_of_isin():
    """bonds.isin is set only from the admin create endpoint's validated body and by the phase 5 review service
    (verify sets it, supersede clears it), never assigned anywhere else."""
    hits = [(p.relative_to(SRC).as_posix(), line.strip()) for p in _py_sources()
            for line in p.read_text(encoding="utf-8").splitlines() if re.search(r"\.isin\s*=(?!=)", line)]
    assert {f for f, _ in hits} <= {"services/identifier_review.py"}, hits
    assert sorted(code for _, code in hits) == ["bond.isin = c.normalized_value", "old_bond.isin = None"]


def test_schema_creates_on_sqlite_with_partial_indexes():
    eng = create_engine("sqlite://")
    m.Base.metadata.create_all(eng)
    ix = {i["name"]: i for i in inspect(eng).get_indexes("security_identifiers")}
    assert ix["uq_secid_verified_isin_value"]["unique"] and ix["uq_secid_verified_isin_bond"]["unique"]
    cols = {c["name"] for c in inspect(eng).get_columns("bonds")}
    assert {"identity_status", "tenor_days"} <= cols


@pytest.mark.parametrize("text,match", [
    ("Government of India (GoI) has announced the sale (re-issue) of four dated securities", "sale (re-issue)"),
    ("has announced the sale (issue / re-issue) of three dated securities", "sale (issue / re-issue)"),
    ("has announced the sale (issue) of one dated security", None),
    ("price based for securities which are re-issued", None),
])
def test_reissue_wording(text, match):
    from bondcore.services.identifiers import REISSUE_RE

    mt = REISSUE_RE.search(text)
    assert (mt.group(0) if mt else None) == match


def test_notification_ref():
    from bondcore.services.identifiers import NOTIFICATION_RE

    t = "9,000 F.No.4(1)-B(W&M)/2026 dated September 28, 2026 October 01, 2026 (Thursday)"
    assert NOTIFICATION_RE.search(t).group(0) == "F.No.4(1)-B(W&M)/2026 dated September 28, 2026"
    assert NOTIFICATION_RE.search("Notifications Master Directions") is None
