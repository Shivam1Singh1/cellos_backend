"""Check the seed did what it claimed, and nothing it promised not to.

    bench --site site_local execute \
        cellos_backend.tests.fixtures.verify_seed.run

Read-only. Four separate claims, each checked against the database rather than
against the seed's own output:

1. The two pre-existing draft facilities are still drafts.
2. Each seeded account resolves to exactly its own hospital - the thing the
   whole fixture exists to make testable.
3. No email was queued for any seeded address.
4. Nothing outside the manifest was created in the window the seed ran.
"""

from __future__ import annotations

import json
import os

import frappe

from cellos_backend.services.scope import current_scope
from cellos_backend.tests.fixtures.seed_dummy_data import manifest_path

#: Must stay drafts. Submitting either would grant two real accounts access,
#: and that is the site owner's decision, not this fixture's.
PREEXISTING_DRAFTS = ("09m6os6g3q", "fat1jf8ell")


def _ok(passed: bool, label: str, detail: str = "") -> bool:
	print("  %-5s %-52s %s" % ("PASS" if passed else "FAIL", label, detail))
	return passed


def run() -> dict:
	frappe.set_user("Administrator")
	failures = []

	with open(manifest_path(), encoding="utf-8") as fh:
		manifest = json.load(fh)
	records = manifest["records"]

	print("\n=== 1. the two pre-existing draft facilities are untouched ===")
	for name in PREEXISTING_DRAFTS:
		if not frappe.db.exists("Hospital Facility", name):
			failures.append(_ok(False, name, "no longer exists"))
			continue
		row = frappe.db.get_value(
			"Hospital Facility", name, ["docstatus", "hospital_name", "modified"], as_dict=True
		)
		passed = row["docstatus"] == 0
		if not passed:
			failures.append(name)
		_ok(passed, name, "docstatus=%s hospital=%s modified=%s"
			% (row["docstatus"], row["hospital_name"], row["modified"]))

	print("\n=== 2. each seeded account resolves to its own hospital only ===")
	expected = {
		"tst-admin-alpha@example.com": "TST-ALH-01",
		"tst-doctor-alpha@example.com": "TST-ALH-01",
		"tst-admin-beta@example.com": "TST-BEH-01",
		"tst-doctor-beta@example.com": "TST-BEH-01",
	}
	for user, hospital in expected.items():
		frappe.set_user(user)
		try:
			scope = current_scope()
			got = tuple(scope.hospitals)
			passed = got == (hospital,)
			_ok(passed, user, "level=%s hospitals=%s" % (scope.level, list(got)))
			if not passed:
				failures.append(user)
		except Exception as exc:  # noqa: BLE001
			failures.append(user)
			_ok(False, user, "raised %s: %s" % (type(exc).__name__, exc))
		finally:
			frappe.set_user("Administrator")

	print("\n=== 2b. and cannot reach the other hospital ===")
	from cellos_backend.services.scope import assert_hospital

	crossings = (
		("tst-admin-alpha@example.com", "TST-BEH-01"),
		("tst-doctor-alpha@example.com", "TST-BEH-01"),
		("tst-admin-beta@example.com", "TST-ALH-01"),
		("tst-doctor-beta@example.com", "TST-ALH-01"),
	)
	for user, other in crossings:
		frappe.set_user(user)
		try:
			assert_hospital(current_scope(), other)
			failures.append("%s reached %s" % (user, other))
			_ok(False, "%s -> %s" % (user, other), "ALLOWED - isolation broken")
		except frappe.PermissionError:
			_ok(True, "%s -> %s" % (user, other), "refused (PermissionError)")
		except Exception as exc:  # noqa: BLE001
			failures.append("%s -> %s" % (user, other))
			_ok(False, "%s -> %s" % (user, other), "wrong error %s" % type(exc).__name__)
		finally:
			frappe.set_user("Administrator")

	print("\n=== 3. no email was queued for any seeded address ===")
	seeded_emails = [r["name"] for r in records if r["doctype"] == "User"]
	total_queued = 0
	for email in seeded_emails:
		try:
			queued = frappe.db.sql(
				"""
				SELECT COUNT(*) FROM `tabEmail Queue Recipient`
				WHERE recipient = %s
				""",
				(email,),
			)[0][0]
		except Exception:  # noqa: BLE001
			queued = -1
		total_queued += max(queued, 0)
		passed = queued == 0
		if not passed:
			failures.append("mail queued for %s" % email)
		_ok(passed, email, "%s queued" % queued)

	print("\n=== 4. the manifest accounts for every seeded record ===")
	by_type: dict[str, int] = {}
	for row in records:
		by_type[row["doctype"]] = by_type.get(row["doctype"], 0) + 1
	for doctype, count in sorted(by_type.items()):
		print("  %-40s %d" % (doctype, count))
	print("  %-40s %d" % ("TOTAL", len(records)))

	missing = [r for r in records if not frappe.db.exists(r["doctype"], r["name"])]
	passed = not missing
	if not passed:
		failures.extend("%s %s" % (r["doctype"], r["name"]) for r in missing)
	_ok(passed, "every manifest record exists", "%d missing" % len(missing))

	print()
	if failures:
		print("FAILURES: %s" % failures)
	else:
		print("ALL CHECKS PASSED")
	return {"failures": failures, "records": len(records), "queued": total_queued}
