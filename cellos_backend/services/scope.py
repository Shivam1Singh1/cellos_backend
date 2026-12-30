"""Who the caller is and what they are allowed to look at.

The level comes from `domain.access.resolve_access`; the hospital list comes
from `repo.scope`. Every other service starts by calling `current_scope()` and
then checking the thing that was asked for against it, so no endpoint can skip
the check by forgetting a filter.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import frappe

from cellos_backend.domain.access import (
	ACCESS_ALL,
	ACCESS_DOCTOR,
	ACCESS_HOSPITAL_ADMIN,
	ACCESS_NONE,
	resolve_access,
)
from cellos_backend.domain.ids import BlankIdentifier, optional_id, required_id
from cellos_backend.repo import directory as directory_repo
from cellos_backend.repo import journey as journey_repo
from cellos_backend.repo import scope as scope_repo


@dataclass(frozen=True)
class Scope:
	"""Resolved access for one request."""

	user: str
	level: str
	#: Hospitals the user may see. Meaningless when level is "all", which is
	#: unrestricted; `is_restricted` is the flag to branch on.
	hospitals: tuple[str, ...] = field(default_factory=tuple)

	@property
	def is_restricted(self) -> bool:
		return self.level != ACCESS_ALL

	def allows(self, hospital: str) -> bool:
		if not self.is_restricted:
			return True
		return hospital in self.hospitals


def current_scope() -> Scope:
	"""Scope for the session user.

	A caller with no recognised role is refused here rather than being handed
	an empty result set, so "you may not" does not get mistaken for "there is
	nothing".
	"""
	user = frappe.session.user
	roles = frappe.get_roles(user)
	level = resolve_access(user, roles)

	if level == ACCESS_NONE:
		raise frappe.PermissionError(
			"No CellOS dashboard access for %s (roles: %s)"
			% (user, ", ".join(sorted(roles)) or "no roles")
		)

	if level == ACCESS_ALL:
		return Scope(user=user, level=level)

	hospitals = list(scope_repo.hospitals_from_profiles(user))

	# Hospital Admins pick up hospitals a second way: being named as the
	# administration point of contact on a Hospital Facility. Doctors do not.
	if level == ACCESS_HOSPITAL_ADMIN:
		for hospital in scope_repo.hospitals_from_facility_contacts(user):
			if hospital not in hospitals:
				hospitals.append(hospital)

	return Scope(user=user, level=level, hospitals=tuple(hospitals))


def visible_hospital_names(scope: Scope) -> list[str] | None:
	"""Names to narrow a query to, or None for unrestricted."""
	return None if not scope.is_restricted else list(scope.hospitals)


def clean_required_id(value: object, label: str) -> str:
	"""A usable id, or `frappe.ValidationError` for a 400.

	The rule lives in `domain.ids`, which knows no transport; this is the one
	place it becomes an HTTP answer, so every endpoint refuses a blank id the
	same way and with the same status.
	"""
	try:
		return required_id(value, label)
	except BlankIdentifier as exc:
		raise frappe.ValidationError(str(exc)) from exc


def clean_optional_id(value: object, label: str) -> str | None:
	"""An id that may be absent. `None` means "everything in scope".

	Absent and blank are deliberately different: see `domain.ids`. Omitting the
	parameter asks for the caller's whole scope; sending `""` or `"  "` is a
	malformed request and is refused.
	"""
	try:
		return optional_id(value, label)
	except BlankIdentifier as exc:
		raise frappe.ValidationError(str(exc)) from exc


def assert_hospital(scope: Scope, hospital: str) -> str:
	"""Refuse a hospital the caller is not attached to.

	The id is normalised first, so a blank or whitespace-only value is a 400
	before any scope comparison happens, and ` H-1 ` is the same hospital as
	`H-1` rather than a miss.
	"""
	hospital = clean_required_id(hospital, "hospital")

	if not scope.allows(hospital):
		# Same answer whether the hospital exists or merely is not theirs, so
		# this cannot be used to probe which hospitals are on the system.
		raise frappe.PermissionError(
			"Hospital %s is not in scope for %s (level: %s)" % (hospital, scope.user, scope.level)
		)
	return hospital


def assert_doctor(scope: Scope, doctor: str) -> dict:
	"""Refuse a doctor outside the caller's hospitals; return the profile."""
	doctor = clean_required_id(doctor, "doctor")

	profile = directory_repo.get_doctor(doctor)
	if not profile:
		raise frappe.ValidationError("No such doctor.")

	# A profile with no hospital cannot be placed, so nobody but an
	# unrestricted caller may read through it.
	hospital = profile.get("customer")
	if not hospital:
		if scope.is_restricted:
			raise frappe.PermissionError(
				"Doctor %s has no hospital, so is not in scope for %s" % (doctor, scope.user)
			)
		return profile

	assert_hospital(scope, hospital)
	return profile


def assert_patient(scope: Scope, patient: str) -> str:
	"""Refuse a patient outside the caller's hospitals. Returns the id.

	The hospital is read with `frappe.db.get_value`, deliberately bypassing
	permission on Patient: the question "may I see this patient" has to be
	answerable *before* a permitted read is attempted, or an unreadable patient
	would look identical to one at another hospital.

	A patient that does not exist and a patient at somebody else's hospital are
	refused with the same error, so the endpoint cannot be used to discover
	which patient ids are real. A patient on no hospital at all is refused to
	every restricted caller - belonging to no hospital is not the same as
	belonging to yours.
	"""
	patient = clean_required_id(patient, "patient")

	hospital = journey_repo.patient_hospital(patient)

	if not hospital:
		if scope.is_restricted:
			raise frappe.PermissionError(
				"Patient %s is not in scope for %s" % (patient, scope.user)
			)
		return patient

	assert_hospital(scope, hospital)
	return patient
