"""Read-only dashboard endpoints.

Thin on purpose: whitelist, wrap in the shared `endpoint` decorator, hand over
to a service. No rules, no queries, no scope logic here - if any of that
appears in this file it is in the wrong layer.

All four are GET only. `endpoint` turns the service exceptions into the
response codes the frontend already understands: PermissionError into
`forbidden` / 403 and ValidationError into `invalid_request` / 400.
"""

import frappe

from cellos_backend.api.v1 import endpoint
from cellos_backend.services import dashboard
from cellos_backend.services import followup as followup_service
from cellos_backend.services import journey as journey_service
from cellos_backend.services import kanban as kanban_service


@frappe.whitelist(methods=["GET"])
@endpoint
def hospitals():
	"""Hospitals the signed-in user may see."""
	return dashboard.list_hospitals()


@frappe.whitelist(methods=["GET"])
@endpoint
def hospital_metrics(hospital=None):
	"""Patient, leukapheresis and infusion counts for one hospital."""
	return dashboard.hospital_metrics(hospital)


@frappe.whitelist(methods=["GET"])
@endpoint
def doctors(hospital=None):
	"""Doctors at one hospital, each with their patient and document counts."""
	return dashboard.list_doctors(hospital)


@frappe.whitelist(methods=["GET"])
@endpoint
def patients(doctor, page=1, page_size=dashboard.DEFAULT_PAGE_SIZE):
	"""One page of a doctor patients, each with its resolved pipeline."""
	return dashboard.list_patients(doctor, page=page, page_size=page_size)


@frappe.whitelist(methods=["POST"])
@endpoint
def create_hospital(**payload):
	"""Create a hospital (a Customer in the Hospital group).

	The only write in this module. Frappe permission on Customer decides
	whether it is allowed, so a caller who may not create one gets a 403.
	"""
	return dashboard.create_hospital(payload)


@frappe.whitelist(methods=["GET"])
@endpoint
def kanban(hospital=None, column_limit=kanban_service.DEFAULT_COLUMN_LIMIT):
	"""Patients at one hospital, placed in pipeline columns. Read-only."""
	return kanban_service.board(hospital, column_limit)


@frappe.whitelist(methods=["GET"])
@endpoint
def journey(patient):
	"""One patient's path through the pipeline, with dates. Read-only."""
	return journey_service.journey(patient)


@frappe.whitelist(methods=["GET"])
@endpoint
def follow_ups(patient, page=1, page_size=followup_service.DEFAULT_PAGE_SIZE):
	"""Follow-ups for one patient, newest first. Read-only."""
	return followup_service.list_for_patient(patient, page, page_size)


@frappe.whitelist(methods=["GET"])
@endpoint
def follow_up(name):
	"""One follow-up, as labelled sections. Read-only."""
	return followup_service.detail(name)
