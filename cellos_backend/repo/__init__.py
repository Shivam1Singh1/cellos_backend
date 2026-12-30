"""Data access. The only layer that queries the database.

Everything here returns plain dicts and lists; no rule is decided in this
package. Two habits are deliberate:

* **Bulk only.** Every function takes a collection and issues one query for the
  whole collection. Nothing in here runs a query inside a loop, which is what
  made the old dashboard fire a request per patient per form.
* **Permissions are never bypassed.** Reads go through `frappe.get_list`, which
  applies the role permissions and any user permissions. `frappe.get_all` is
  used in exactly one place, `repo.scope`, and only to work out which hospitals
  the calling user is attached to.
"""

from __future__ import annotations

from typing import Any

import frappe

#: Frappe pages at 20 rows by default; 0 means "every row".
ALL_ROWS = 0


def guarded_get_list(doctype: str, **kwargs: Any) -> list[dict]:
	"""`frappe.get_list` that names the doctype and the role when it is refused.

	The shared `endpoint` decorator turns PermissionError into a deliberately
	vague 403 for the caller, so the detail here is for the server-side
	traceback rather than the response body. Nothing is logged: writing an
	Error Log row would be a database write.
	"""
	try:
		return frappe.get_list(doctype, **kwargs)
	except frappe.PermissionError as exc:
		roles = ", ".join(sorted(frappe.get_roles(frappe.session.user))) or "no roles"
		raise frappe.PermissionError(
			"Not permitted to read %s as %s (roles: %s)" % (doctype, frappe.session.user, roles)
		) from exc


def chunked(values: list[str], size: int = 500) -> list[list[str]]:
	"""Split an `in` filter so a long patient list cannot blow the SQL limit.

	Still one query per chunk rather than one per item, so the query count stays
	proportional to the page size divided by `size`, not to the page size.
	"""
	if not values:
		return []
	return [values[i : i + size] for i in range(0, len(values), size)]
