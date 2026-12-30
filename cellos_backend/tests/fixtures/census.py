"""Count the five doctypes Part B touches, so before and after can be compared.

Run it with::

    bench --site site_local execute \
        cellos_backend.tests.fixtures.census.run

Read-only. It opens no document and writes nothing, not even a log row.

Why a script rather than a note of the numbers: the claim being made is "only
TST- records differ", and that needs the non-TST count on its own. A single
total cannot distinguish "I added two hospitals" from "I added two and something
else deleted two".
"""

from __future__ import annotations

import json

import frappe

#: Every doctype whose row count must be accounted for, with the field that
#: says whether a row is one of ours.
#:
#: `name` for the records we name ourselves; for the autonamed ones the marker
#: has to be a field, because their naming rule belongs to the server and the
#: brief is to reuse it rather than rewrite it. See `setup_test_site` for the
#: full reasoning.
TRACKED = (
	("Customer", "name"),
	("Healthcare Professional Profile", "customer"),
	("Hospital Facility", "hospital_name"),
	("Patient", "custom_hospital_name_patient_treatment__hospital"),
	("Patient Enrolment Form", None),
)

PREFIX = "TST-"


def _counts(doctype: str, marker: str | None) -> dict:
	"""Total, ours, and theirs - counted with SQL, never with a permitted read.

	`frappe.db.count` rather than `get_all`: a census must see the whole table.
	A permission-filtered count would silently under-report and make a
	comparison meaningless.
	"""
	total = frappe.db.count(doctype)

	if marker is None:
		ours = None
	else:
		ours = frappe.db.count(doctype, {marker: ["like", PREFIX + "%"]})

	return {
		"total": total,
		"tst": ours,
		"other": None if ours is None else total - ours,
		"marker": marker,
	}


def run(label: str = "census") -> dict:
	"""Print and return the counts. The return value is what tests assert on."""
	frappe.set_user("Administrator")

	report: dict = {"site": frappe.local.site, "label": label, "counts": {}}

	width = max(len(name) for name, _ in TRACKED)
	print("\n%s on %s" % (label, frappe.local.site))
	print("%-*s %10s %10s %10s   %s" % (width, "doctype", "total", "TST-", "other", "marker"))
	print("-" * (width + 46))

	for doctype, marker in TRACKED:
		counts = _counts(doctype, marker)
		report["counts"][doctype] = counts
		print(
			"%-*s %10s %10s %10s   %s"
			% (
				width,
				doctype,
				counts["total"],
				"n/a" if counts["tst"] is None else counts["tst"],
				"n/a" if counts["other"] is None else counts["other"],
				marker or "- (no hospital link on this doctype)",
			)
		)

	print("\n%s" % json.dumps(report["counts"], indent=None, sort_keys=True))
	return report
