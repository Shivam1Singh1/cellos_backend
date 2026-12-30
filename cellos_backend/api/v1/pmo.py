"""PMO dashboard endpoints. Read-only.

Thin: whitelist, wrap in the shared `endpoint` decorator, hand to the service.
Role enforcement lives in `services.pmo.require_pmo`, so it applies whatever
the UI chose to render.
"""

import frappe

from cellos_backend.api.v1 import endpoint
from cellos_backend.services import pmo


@frappe.whitelist(methods=["GET"])
@endpoint
def portfolio():
	"""Hospital portfolio grid plus the two header figures."""
	return pmo.portfolio()


@frappe.whitelist(methods=["GET"])
@endpoint
def hospital_search(patient_id=None, doctor=None):
	"""Hospital ids matching a patient id and/or a doctor name.

	Ids only: the two lookups behind the Patient-Id and Doctor filter boxes
	need Patient and Healthcare Professional Profile, neither of which the
	browser may read, and neither of which is returned here.
	"""
	return pmo.hospital_search(patient_id=patient_id, doctor=doctor)


@frappe.whitelist(methods=["GET"])
@endpoint
def hospital_detail(hospital):
	"""Facility tags and the gap-analysis summary for one hospital."""
	return pmo.hospital_detail(hospital)


@frappe.whitelist(methods=["GET"])
@endpoint
def doctors(hospital):
	"""Doctors at one hospital, with counts only - no patient records."""
	return pmo.doctors(hospital)


@frappe.whitelist(methods=["GET"])
@endpoint
def accreditation_letter_meta(hospital):
	"""Whether an accreditation letter exists, checked before it is rendered."""
	return pmo.accreditation_letter_meta(hospital)


@frappe.whitelist(methods=["GET"])
@endpoint
def hospital_for_edit(hospital):
	"""Form values plus a `modified` stamp per record, for the two write forms."""
	return pmo.hospital_for_edit(hospital)


@frappe.whitelist(methods=["POST"])
@endpoint
def update_hospital(hospital=None, values=None, modified=None):
	"""Write the hospital basic-info form. Allow-listed fields only."""
	return pmo.update_hospital(hospital=hospital, values=values, modified=modified)


@frappe.whitelist(methods=["POST"])
@endpoint
def create_hospital_address(hospital=None, values=None, request_id=None):
	"""Add an address to a hospital. The link is built server-side."""
	return pmo.create_hospital_address(
		hospital=hospital, values=values, request_id=request_id
	)


@frappe.whitelist(methods=["POST"])
@endpoint
def update_hospital_address(
	hospital=None, address=None, values=None, modified=None, confirm_shared=None
):
	"""Edit an address that belongs to a hospital."""
	return pmo.update_hospital_address(
		hospital=hospital,
		address=address,
		values=values,
		modified=modified,
		confirm_shared=confirm_shared,
	)


@frappe.whitelist(methods=["POST"])
@endpoint
def create_doctor(hospital=None, values=None, confirm_duplicate=None, request_id=None):
	"""Add a doctor to a hospital, as a draft. `user` is not accepted."""
	return pmo.create_doctor(
		hospital=hospital,
		values=values,
		confirm_duplicate=confirm_duplicate,
		request_id=request_id,
	)
