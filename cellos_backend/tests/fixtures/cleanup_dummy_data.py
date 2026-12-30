"""Remove exactly the records `seed_dummy_data` created. Nothing else.

Dry run (safe, the default)::

    bench --site site_local execute \
        cellos_backend.tests.fixtures.cleanup_dummy_data.run

Real deletion, only with explicit approval::

    bench --site site_local execute \
        cellos_backend.tests.fixtures.cleanup_dummy_data.run \
        --kwargs "{'confirm': 'DELETE'}"

The manifest is the only source of truth. This script never searches for
records by `TST-` pattern, by creation date, or by any other heuristic, and
never deletes a record that is not on the list - even one that obviously looks
like test data. A pattern sweep on a site with 75 real customers is exactly
the mistake worth engineering against: `TST-` happens to be free today, and a
future real hospital in Tamil Nadu could collide with it tomorrow.

Three further refusals:

* **Not on the list, not touched.** Each row is re-checked against the
  manifest before deletion.
* **Changed since seeding, not touched.** Each manifest entry carries the
  `modified` value the record actually had when the seed finished with it. If
  the record's `modified` differs now, somebody edited it afterwards; it is
  reported and skipped, because the edit may matter to them. The comparison is
  against that recorded value and not against the manifest's wall-clock time:
  the seed submits a facility a millisecond after inserting it, so a time-based
  check flagged the seed's own submit and made those records permanently
  un-cleanable. The first dry run caught exactly that.
* **Depended on, not forced.** `frappe.delete_doc` runs with `force=False`, so
  a link from a record outside the manifest aborts that deletion rather than
  cascading. A submitted document is cancelled first, which is the documented
  way to remove one - and the only `cancel` in this codebase, applied solely
  to documents the seed itself submitted.

Deletion order is the reverse of creation, so children go before parents and a
link check never fires on something about to be removed anyway.
"""

from __future__ import annotations

import json
import os

import frappe

from cellos_backend.tests.fixtures.seed_dummy_data import (
	ALLOWED_SITES,
	WrongSite,
	manifest_path,
)

#: Removed last. A Customer is linked to by its facility, profiles and
#: patients, so it cannot go first; a User is linked to by its profile.
#: Lower sorts earlier, i.e. is deleted sooner.
DELETE_ORDER = {
	"Patient": 10,
	"Hospital Facility": 20,
	"Healthcare Professional Profile": 30,
	"facilities available in the hospital": 40,
	"inhouse laboratory facility": 40,
	"Customer": 50,
	"User": 60,
}


def _assert_allowed_site() -> str:
	site = getattr(frappe.local, "site", None)
	if site not in ALLOWED_SITES:
		raise WrongSite(
			"cleanup_dummy_data refuses to run on %r. Allowed: %s."
			% (site, ", ".join(sorted(ALLOWED_SITES)))
		)
	return site


def _load() -> dict:
	path = manifest_path()
	if not os.path.exists(path):
		raise FileNotFoundError(
			"No manifest at %s. Nothing was seeded, or it was already cleaned "
			"up. This script will not guess what to delete." % path
		)
	with open(path, encoding="utf-8") as fh:
		return json.load(fh)


def _sort_key(row: dict) -> tuple:
	# Within a doctype, newest first: later patients were created after
	# earlier ones and nothing links between them.
	return (DELETE_ORDER.get(row["doctype"], 99), row.get("at", ""))


def _inspect(row: dict) -> dict:
	"""Current state of one manifest row, without changing anything."""
	doctype, name = row["doctype"], row["name"]

	if not frappe.db.exists(doctype, name):
		return {**row, "state": "gone", "detail": "already absent"}

	current = frappe.db.get_value(
		doctype, name, ["modified", "docstatus"], as_dict=True
	) or {}

	# "Edited by somebody else" means the row's `modified` is not the one the
	# seed recorded for it. Comparing against the manifest's wall-clock `at`
	# instead would flag the seed's own submit, which lands a millisecond after
	# the insert - and those records could then never be cleaned up.
	seeded_modified = row.get("modified")
	modified = str(current.get("modified") or "")
	changed = bool(seeded_modified and modified and modified != seeded_modified)

	# Links from records *outside* the manifest are the reason to stop.
	linked = []
	try:
		for link in frappe.get_all(
			"DocType Link", filters={"link_doctype": doctype}, fields=["parent", "link_fieldname"]
		):
			if link.parent in ("DocType", "Version"):
				continue
			try:
				count = frappe.db.count(link.parent, {link.link_fieldname: name})
			except Exception:  # noqa: BLE001
				continue
			if count:
				linked.append("%s.%s x%d" % (link.parent, link.link_fieldname, count))
	except Exception:  # noqa: BLE001
		linked = ["(link scan unavailable)"]

	return {
		**row,
		"state": "changed" if changed else "present",
		"docstatus_now": current.get("docstatus"),
		"modified_now": modified,
		"detail": "; ".join(linked) if linked else "no inbound links found",
	}


def backfill_modified() -> dict:
	"""Record each row's current `modified` on a manifest written without it.

	Only needed for manifests created before the seed started storing
	`modified` - without it every row reads as "unknown", which `_inspect`
	treats as not-changed, i.e. the permissive direction.

	This writes to the manifest, never to a record. It is accurate only while
	nothing has edited the rows since seeding; it prints every value it sets so
	that can be judged rather than assumed.
	"""
	_assert_allowed_site()
	frappe.set_user("Administrator")

	payload = _load()
	changed = 0
	for row in payload.get("records", []):
		if row.get("modified"):
			continue
		if not frappe.db.exists(row["doctype"], row["name"]):
			continue
		row["modified"] = str(frappe.db.get_value(row["doctype"], row["name"], "modified") or "")
		print("  %-32s %-28s modified=%s" % (row["doctype"], row["name"], row["modified"]))
		changed += 1

	if changed:
		tmp = manifest_path() + ".tmp"
		with open(tmp, "w", encoding="utf-8") as fh:
			json.dump(payload, fh, indent=2)
		os.replace(tmp, manifest_path())
	print("\nbackfilled %d row(s)" % changed)
	return {"backfilled": changed}


def run(confirm: str = "") -> dict:
	"""Dry run unless `confirm` is exactly "DELETE"."""
	site = _assert_allowed_site()
	frappe.flags.mute_emails = True
	frappe.set_user("Administrator")

	payload = _load()
	records = payload.get("records", [])
	owned = {(r["doctype"], r["name"]) for r in records}

	dry = confirm != "DELETE"
	mode = "DRY RUN - nothing will be deleted" if dry else "REAL DELETION"

	print("cleanup_dummy_data on %s" % site)
	print("Manifest : %s" % manifest_path())
	print("Seeded   : %s by %s" % (payload["meta"].get("created_at"),
								   payload["meta"].get("created_by")))
	print("Records  : %d" % len(records))
	print("Mode     : %s\n" % mode)

	plan = [_inspect(row) for row in sorted(records, key=_sort_key)]

	print("%-3s %-32s %-28s %-9s %-9s %s"
		  % ("#", "doctype", "name", "state", "docstat", "notes"))
	print("-" * 120)
	for i, row in enumerate(plan, 1):
		print("%-3d %-32s %-28s %-9s %-9s %s"
			  % (i, row["doctype"], row["name"], row["state"],
				 row.get("docstatus_now", "-"), row["detail"]))

	present = [r for r in plan if r["state"] == "present"]
	changed = [r for r in plan if r["state"] == "changed"]
	gone = [r for r in plan if r["state"] == "gone"]

	print("\nwould delete : %d" % len(present))
	print("skip (edited): %d" % len(changed))
	print("already gone : %d" % len(gone))

	if changed:
		print("\nEdited since seeding - these are SKIPPED, decide by hand:")
		for row in changed:
			print("  %s %s" % (row["doctype"], row["name"]))
			print("      seed recorded modified=%s" % row.get("modified"))
			print("      now           modified=%s" % row.get("modified_now"))

	if dry:
		print("\nDry run only. To delete, re-run with:")
		print('  --kwargs "{\'confirm\': \'DELETE\'}"')
		return {"mode": "dry-run", "plan": plan}

	# --- real deletion ----------------------------------------------------
	print("\n--- deleting ---")
	deleted, failed = [], []
	for row in present:
		doctype, name = row["doctype"], row["name"]

		# Re-check ownership immediately before acting, not only at load time.
		if (doctype, name) not in owned:
			failed.append((doctype, name, "not on the manifest - refused"))
			continue

		try:
			if row.get("docstatus_now") == 1:
				doc = frappe.get_doc(doctype, name)
				doc.flags.ignore_permissions = True
				doc.cancel()
				print("  cancelled %s %s" % (doctype, name))

			frappe.delete_doc(
				doctype, name,
				force=False,            # a link from outside aborts, never cascades
				ignore_permissions=True,
				delete_permanently=True,
			)
			deleted.append((doctype, name))
			print("  deleted   %s %s" % (doctype, name))
		except Exception as exc:  # noqa: BLE001
			failed.append((doctype, name, str(exc)[:160]))
			print("  FAILED    %s %s: %s" % (doctype, name, str(exc)[:160]))

	if failed:
		frappe.db.rollback()
		print("\n%d deletion(s) failed. Rolled back - nothing was removed." % len(failed))
		for doctype, name, why in failed:
			print("  %s %s: %s" % (doctype, name, why))
		return {"mode": "failed", "deleted": [], "failed": failed}

	frappe.db.commit()
	print("\nDeleted %d records." % len(deleted))

	# The manifest is only retired once every row is accounted for.
	if not changed:
		retired = manifest_path() + ".done"
		os.replace(manifest_path(), retired)
		print("Manifest retired to %s" % retired)
	else:
		print("Manifest kept: %d edited record(s) still need a decision." % len(changed))

	return {"mode": "deleted", "deleted": deleted, "skipped": changed}
