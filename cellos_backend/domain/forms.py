"""Static shape of the CarT patient pipeline.

Pure data: no frappe, no FastAPI, no database access. The ordering and the
prerequisite links mirror the gating the legacy dashboard performs in
JavaScript (apps/mycart/mycart/public/js/hospital_dashboard.js), which is the
only place those rules exist today.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Form:
	"""One step of the pipeline.

	`patient_field` differs per DocType, which is why it is carried here rather
	than assumed: enrolment keys off `microcrispr_patient_id` and slot booking
	off `patient_id`, while the rest use plain `patient`.
	"""

	key: str
	doctype: str
	patient_field: str
	requires: str | None = None
	multiple: bool = False


# Declaration order is the pipeline order, and FORMS preserves it.
_ORDER: tuple[Form, ...] = (
	Form("enrolment", "Patient Enrolment Form", "microcrispr_patient_id"),
	Form("baseline", "Baseline Assessment", "patient"),
	Form("slot_booking", "Slot Booking Form", "patient_id", requires="baseline"),
	# Slot booking opens two independent branches: logistics (inbound) and
	# clinical (bridging onwards). Neither waits on the other.
	Form("inbound", "In - Bound", "patient", requires="slot_booking"),
	Form("bridging", "Bridging", "patient", requires="slot_booking"),
	Form("lymphodepletion", "Lymphodepleting Chemotherapy", "patient", requires="bridging"),
	Form("ice_assessment", "Pre-Infusion ICE assessment", "patient", requires="lymphodepletion"),
	Form("infusion", "Infusion and Post-Infusion Monitoring", "patient", requires="ice_assessment"),
	# The only step that repeats: a patient accrues many follow-ups.
	Form("follow_up", "Follow Up", "patient", requires="infusion", multiple=True),
)

FORMS: dict[str, Form] = {form.key: form for form in _ORDER}

BY_DOCTYPE: dict[str, Form] = {form.doctype: form for form in _ORDER}
