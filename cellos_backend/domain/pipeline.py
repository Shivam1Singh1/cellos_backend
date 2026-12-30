"""Pipeline state resolution.

Pure Python: callers fetch the rows, this decides what they mean. Nothing here
imports frappe or touches a database, so the rules can be tested without a
bench and reused by any transport.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from cellos_backend.domain.forms import BY_DOCTYPE, FORMS

#: docstatus values, named so the comparisons below read as intent.
DRAFT_DOCSTATUS = 0
SUBMITTED_DOCSTATUS = 1
CANCELLED_DOCSTATUS = 2

STATE_LOCKED = "locked"
STATE_ADD = "add"
STATE_DRAFT = "draft"
STATE_SUBMITTED = "submitted"

Row = Mapping[str, Any]


def _active(rows: Sequence[Row] | None) -> list[Row]:
	"""Rows that still count.

	A cancelled document is ignored outright rather than treated as a draft:
	cancelling the only submitted row must re-lock whatever it unlocked.
	"""
	return [row for row in rows or () if row.get("docstatus") != CANCELLED_DOCSTATUS]


def _has_submitted(rows: Iterable[Row]) -> bool:
	return any(row.get("docstatus") == SUBMITTED_DOCSTATUS for row in rows)


def resolve_pipeline(docs: Mapping[str, Sequence[Row]] | None) -> dict[str, dict[str, Any]]:
	"""Resolve every form in FORMS against the rows a patient already has.

	`docs` maps a form key to its rows, oldest first; each row needs at least
	`name` and `docstatus`. Missing keys are treated as "no rows yet", so a
	caller may pass only what it looked up.

	Returns one entry per form key, each with:
	  state      locked | add | draft | submitted
	  blocked_by the form key holding it up, else None
	  docs       the rows that count, cancelled ones removed
	  can_add    whether a new document may be started now
	"""
	active = {key: _active((docs or {}).get(key)) for key in FORMS}
	resolved: dict[str, dict[str, Any]] = {}

	for key, form in FORMS.items():
		# FORMS is ordered so a prerequisite is always resolved before the form
		# that needs it, but the check reads the input rows directly and so does
		# not depend on that.
		if form.requires and not _has_submitted(active[form.requires]):
			resolved[key] = {
				"state": STATE_LOCKED,
				"blocked_by": form.requires,
				"docs": [],
				"can_add": False,
			}
			continue

		rows = active[key]
		if not rows:
			state = STATE_ADD
		elif rows[-1].get("docstatus") == SUBMITTED_DOCSTATUS:
			# Oldest first, so the last row is the current one.
			state = STATE_SUBMITTED
		else:
			state = STATE_DRAFT

		resolved[key] = {
			"state": state,
			"blocked_by": None,
			"docs": rows,
			"can_add": not rows or form.multiple,
		}

	return resolved


def missing_prerequisite(doctype: str, submitted_doctypes: Iterable[str]) -> str | None:
	"""The DocType that must be submitted before `doctype` may be created.

	Returns None when nothing blocks it: the form has no prerequisite, its
	prerequisite is already submitted, or the DocType is not part of the
	pipeline at all.
	"""
	form = BY_DOCTYPE.get(doctype)
	if form is None or not form.requires:
		return None

	required = FORMS[form.requires]
	if required.doctype in set(submitted_doctypes or ()):
		return None
	return required.doctype
