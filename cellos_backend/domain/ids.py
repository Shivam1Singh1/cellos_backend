"""What a record identifier arriving from a client is allowed to be.

Pure Python: no frappe, no database, no request. Callers hand over whatever
the wire gave them and get back either a usable id or an exception.

Two answers, and the difference between them is the whole point of this module:

* **absent** - the parameter was not supplied at all. For an endpoint whose id
  is optional this is a real instruction: "everything I am allowed to see".
* **blank** - the parameter was supplied and carries nothing, `""` or `"  "`.
  That is a malformed request, never an instruction.

The bug this replaces came from conflating the two. `services.kanban.board`
and `services.dashboard.hospital_metrics` branched on `if hospital:`, so an
empty string took the *absent* path and widened the query to the caller's
whole scope instead of being refused. No data crossed a hospital boundary -
the fallback was still the caller's own scope - but "you sent nothing usable"
was being answered as "here is everything", and an endpoint that cannot tell a
missing id from a blank one cannot be relied on to refuse one.

Whitespace is stripped before the decision, so `" H-1 "` is the same id as
`"H-1"` and `"   "` is as blank as `""`. Without that a space is enough to
walk past a `not value` check and reach a query with a meaningless key.

A non-string that is not None - a number, a list, a dict from a JSON body - is
coerced with `str()` and then judged on its text, because that is what a filter
would do with it anyway. The one value that is *not* coerced is None, which is
absence itself.
"""

from __future__ import annotations


class BlankIdentifier(ValueError):
	"""An identifier was supplied but carries nothing usable.

	A `ValueError` rather than anything frappe-shaped: this package knows no
	transport. Services translate it - see `services.scope._clean_id`, which
	re-raises it as `frappe.ValidationError` so the endpoint answers 400.
	"""


def optional_id(value: object, label: str = "id") -> str | None:
	"""An id that may legitimately be absent.

	Returns `None` for absent, meaning "no filter - everything in scope", and
	a stripped non-empty string otherwise.

	Raises `BlankIdentifier` when the value was supplied but is blank, which is
	the case the old truthiness check got wrong.
	"""
	if value is None:
		return None

	text = str(value).strip()
	if not text:
		raise BlankIdentifier(
			"A blank %s is not a request for everything. Omit it to mean "
			"'everything I may see', or send a real %s." % (label, label)
		)
	return text


def required_id(value: object, label: str = "id") -> str:
	"""An id the endpoint cannot do anything without.

	Absent and blank are the same answer here - both are a malformed request -
	because there is no sensible default for "which patient".
	"""
	if value is None:
		raise BlankIdentifier("A %s is required." % label)

	text = str(value).strip()
	if not text:
		raise BlankIdentifier("A %s is required." % label)
	return text
