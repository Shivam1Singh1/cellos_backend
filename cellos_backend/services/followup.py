"""Follow-Up list and detail. Read-only.

A patient can have several follow-ups - Day 30, Month 2, Month 3 - which is
why this is a list rather than a single record, and why the journey reports
only the most recent one.

Scope: a follow-up inherits its patient's hospital, so both entry points
resolve the patient first and refuse anything outside the caller's scope. The
detail endpoint takes a follow-up id, so it resolves that id's patient rather
than trusting any patient sent alongside it.
"""

from __future__ import annotations

import frappe

from cellos_backend.repo import ALL_ROWS, guarded_get_list
from cellos_backend.services.scope import assert_patient, current_scope

DOCTYPE = "Follow Up"
PATIENT_FIELD = "patient"

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100

#: Columns the list shows. The old modal fetched name/creation/modified with
#: `limit: 1000`; the visit fields are added because "Day 30" identifies a
#: follow-up to a clinician far better than a document id does.
LIST_FIELDS = (
	"name",
	"follow_up_visit",
	"type_of_visit",
	"date_of_visit",
	"docstatus",
	"creation",
	"modified",
)

#: Never shown. Frappe's bookkeeping, plus the layout-only fieldtypes.
INTERNAL_FIELDS = frozenset(
	{
		"owner",
		"modified_by",
		"idx",
		"docstatus",
		"parent",
		"parentfield",
		"parenttype",
		"amended_from",
		"naming_series",
		"_user_tags",
		"_comments",
		"_assign",
		"_liked_by",
		"doctype",
	}
)

LAYOUT_FIELDTYPES = frozenset({"Section Break", "Column Break", "Tab Break", "HTML", "Button"})


def _paging(page: object, page_size: object) -> tuple[int, int]:
	try:
		page = int(page or 1)
	except (TypeError, ValueError):
		page = 1
	try:
		size = int(page_size or DEFAULT_PAGE_SIZE)
	except (TypeError, ValueError):
		size = DEFAULT_PAGE_SIZE
	return max(page, 1), max(1, min(size, MAX_PAGE_SIZE))


def list_for_patient(patient: str, page: object = 1, page_size: object = DEFAULT_PAGE_SIZE) -> dict:
	"""Follow-ups for one patient, newest first, paged."""
	scope = current_scope()
	assert_patient(scope, patient)

	page, size = _paging(page, page_size)

	total = len(
		guarded_get_list(
			DOCTYPE,
			filters=[[PATIENT_FIELD, "=", patient], ["docstatus", "!=", 2]],
			fields=["name"],
			limit_page_length=ALL_ROWS,
		)
	)

	rows = guarded_get_list(
		DOCTYPE,
		filters=[[PATIENT_FIELD, "=", patient], ["docstatus", "!=", 2]],
		fields=list(LIST_FIELDS),
		order_by="creation desc, name desc",
		limit_start=(page - 1) * size,
		limit_page_length=size,
	)

	return {
		"patient": patient,
		"total": total,
		"page": page,
		"page_size": size,
		"items": [
			{
				"name": row["name"],
				"visit": row.get("follow_up_visit"),
				"type_of_visit": row.get("type_of_visit"),
				"date_of_visit": str(row["date_of_visit"]) if row.get("date_of_visit") else None,
				# 0 draft, 1 submitted. Cancelled is filtered out above.
				"draft": row.get("docstatus") == 0,
				"created": str(row["creation"]) if row.get("creation") else None,
				"modified": str(row["modified"]) if row.get("modified") else None,
			}
			for row in rows
		],
	}


def detail(name: str) -> dict:
	"""One follow-up, as a list of labelled values.

	Built from the DocType's own field list rather than from the document's
	keys. The old modal iterated `Object.keys()` and filtered a hand-written
	list of internals, so anything Frappe added later - `_user_tags`,
	`_comments`, `_assign` - would have appeared on screen as a field.

	Child tables are reported as a count rather than dumped: the old modal
	rendered them as "[object Object]".
	"""
	if not name:
		raise frappe.ValidationError("A follow-up is required.")

	scope = current_scope()

	# The id decides which patient, and the patient decides the scope. Reading
	# the link with db.get_value keeps "may I see this" answerable before the
	# document itself is opened.
	patient = frappe.db.get_value(DOCTYPE, name, PATIENT_FIELD)
	if not patient:
		# Same answer for "no such follow-up" as for "not yours".
		raise frappe.PermissionError("Follow-up %s is not in scope for %s" % (name, scope.user))
	assert_patient(scope, patient)

	rows = guarded_get_list(DOCTYPE, filters=[["name", "=", name]], fields=["*"], limit_page_length=1)
	if not rows:
		raise frappe.PermissionError("Follow-up %s is not in scope for %s" % (name, scope.user))
	doc = rows[0]

	meta = frappe.get_meta(DOCTYPE)
	sections: list[dict] = []
	current = {"title": None, "fields": []}

	for field in meta.fields:
		if field.fieldtype == "Section Break":
			if current["fields"]:
				sections.append(current)
			current = {"title": field.label or None, "fields": []}
			continue
		if field.fieldtype in LAYOUT_FIELDTYPES or field.fieldname in INTERNAL_FIELDS:
			continue

		value = doc.get(field.fieldname)

		if field.fieldtype == "Table":
			count = len(
				guarded_get_list(
					field.options,
					filters=[["parent", "=", name], ["parenttype", "=", DOCTYPE]],
					fields=["name"],
					limit_page_length=ALL_ROWS,
				)
			)
			current["fields"].append(
				{
					"label": field.label or field.fieldname,
					"type": "table",
					"value": "%d row%s" % (count, "" if count == 1 else "s"),
				}
			)
			continue

		current["fields"].append(
			{
				"label": field.label or field.fieldname,
				"type": "attach" if field.fieldtype == "Attach" else field.fieldtype.lower(),
				"value": None if value in (None, "") else str(value),
			}
		)

	if current["fields"]:
		sections.append(current)

	return {
		"name": name,
		"patient": patient,
		"draft": doc.get("docstatus") == 0,
		"created": str(doc["creation"]) if doc.get("creation") else None,
		"modified": str(doc["modified"]) if doc.get("modified") else None,
		"sections": sections,
	}
