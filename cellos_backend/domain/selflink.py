"""Nobody widens their own scope, and nobody widens it beyond their own.

Pure Python: no frappe, no database, no document. The callers hand over plain
values and get back a decision, so every rule here is testable without a site.

Why this exists. Scope is decided by two records - Healthcare Professional
Profile and Hospital Facility - and on this site the roles being scoped can
write both. A Hospital Admin holds create+submit on Profile; Sales User holds
create+write on Facility. So the restricted party could author the record that
removes their own restriction. Reading is checked everywhere; authorship was
not checked at all.

Two rules, deliberately separate:

* **No self-link.** You may not be the subject of a link you author. This
  applies to everyone except System Manager and Administrator.
* **No reaching outside your scope.** A Hospital Admin or Doctor may link
  *other* people, but only to a hospital they themselves hold. An account with
  no hospitals holds nothing, so it can link nobody.

The second rule is applied only to the levels that have a scope at all. An
account the dashboard refuses outright - PMO, Sales User - is left alone here
on purpose: those are open business questions, not decisions this module
should make quietly.

Both checks compare against the record as it was, so unrelated edits keep
working. Being named on a record somebody else created is not an offence;
*adding* yourself is. Submitting is treated as its own act, because under
`docstatus = 1` scoping the submit is the moment access is actually granted.
"""

from __future__ import annotations

from collections.abc import Iterable

#: Principals the guard does not apply to. Mirrors domain.access, kept as its
#: own constant so tightening one cannot silently loosen the other.
EXEMPT_ROLES = frozenset({"System Manager"})
EXEMPT_USERS = frozenset({"Administrator"})

#: Access levels that carry a hospital list, and are therefore held to it.
SCOPED_LEVELS = frozenset({"hospital_admin", "doctor"})


def is_exempt(user: str | None, roles: Iterable[str] | None) -> bool:
	"""Whether this caller may link anyone, including themselves."""
	return user in EXEMPT_USERS or bool(set(roles or ()) & EXEMPT_ROLES)


def same_identity(a: str | None, b: str | None) -> bool:
	"""Case-insensitive, whitespace-tolerant comparison of two identities.

	Frappe usernames are emails and the Detail rows are typed by hand, so
	"Admin@Test.com " and "admin@test.com" are the same person. The scope
	lookup already matches with LOWER(), and a guard that compared more
	strictly than the lookup would be trivially bypassed by changing the case.
	"""
	if not a or not b:
		return False
	return a.strip().lower() == b.strip().lower()


def _present(value: object) -> bool:
	return bool(value and str(value).strip())


# --- Healthcare Professional Profile ---------------------------------------


def profile_is_self_link(
	caller: str | None,
	profile_user: str | None,
	profile_customer: str | None,
) -> bool:
	"""A profile that attaches the caller to a hospital.

	Both halves matter. A profile naming the caller with no customer grants
	nothing, and a profile with a customer but a different user is somebody
	else's business.
	"""
	if not _present(profile_customer):
		return False
	return same_identity(caller, profile_user)


def profile_link_is_new(
	caller: str | None,
	profile_user: str | None,
	profile_customer: str | None,
	previous_user: str | None = None,
	previous_customer: str | None = None,
) -> bool:
	"""Whether this save is the one that creates or moves the self-link.

	Returns False when the same self-link was already there, so editing a
	phone number on a profile an administrator created for you still works.
	Changing the hospital counts as new: that is a fresh grant.
	"""
	if not profile_is_self_link(caller, profile_user, profile_customer):
		return False

	if not profile_is_self_link(caller, previous_user, previous_customer):
		return True

	# Already linked to themselves; only a change of hospital is a new grant.
	return not same_identity(profile_customer, previous_customer)


def link_is_outside_scope(
	level: str | None,
	hospitals: Iterable[str] | None,
	target_hospital: str | None,
) -> bool:
	"""Whether this caller is placing somebody at a hospital they do not hold.

	Only `hospital_admin` and `doctor` are held to this. An empty scope holds
	nothing, so an unlinked Hospital Admin cannot link anybody anywhere - which
	is the point: otherwise the quickest way to get a hospital is to grant one
	to a colleague and have them return the favour.
	"""
	if level not in SCOPED_LEVELS:
		return False
	if not _present(target_hospital):
		return False

	held = {str(h).strip().lower() for h in (hospitals or ()) if _present(h)}
	return str(target_hospital).strip().lower() not in held


# --- Hospital Facility ------------------------------------------------------


def contact_emails(rows: Iterable[dict] | None, title: str) -> set[str]:
	"""Lower-cased emails on the administration-contact rows of a facility."""
	found = set()
	for row in rows or ():
		if not same_identity(row.get("title"), title):
			continue
		email = (row.get("email") or "").strip().lower()
		if email:
			found.add(email)
	return found


def facility_names_caller(caller: str | None, rows: Iterable[dict] | None, title: str) -> bool:
	"""Whether the caller is an administration contact on this facility."""
	if not caller:
		return False
	return caller.strip().lower() in contact_emails(rows, title)


def facility_adds_self_contact(
	caller: str | None,
	rows: Iterable[dict] | None,
	previous_rows: Iterable[dict] | None,
	title: str,
) -> bool:
	"""Whether this save *adds* the caller as an administration contact.

	Set difference rather than membership, so a facility that already names the
	caller can still have its address or its other contacts edited. Retitling
	an existing row to the administration title counts as adding, because the
	title is what the scope lookup keys on.
	"""
	if not caller:
		return False
	now = contact_emails(rows, title)
	before = contact_emails(previous_rows, title)
	return caller.strip().lower() in (now - before)


def facility_moves_caller_hospital(
	caller: str | None,
	rows: Iterable[dict] | None,
	title: str,
	hospital: str | None,
	previous_hospital: str | None,
) -> bool:
	"""Repointing a facility that names the caller at a different hospital.

	The contact rows do not change, so `facility_adds_self_contact` sees
	nothing; the grant moves because the parent moved. Without this, the
	cheapest escalation is to edit one Link field.
	"""
	if not facility_names_caller(caller, rows, title):
		return False
	if not _present(previous_hospital):
		return False
	return not same_identity(hospital, previous_hospital)
