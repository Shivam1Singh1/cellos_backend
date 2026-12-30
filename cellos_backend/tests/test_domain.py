"""Tests for the pure domain rules.

No bench, no database, no HTTP: every module under domain/ is importable on its
own, which is the point of keeping it free of frappe.
"""

import unittest

from cellos_backend.domain import access, forms, pipeline, stages


def _rows(*docstatuses):
	"""Rows oldest first, named in sequence, with the given docstatus values."""
	return [{"name": "DOC-%d" % i, "docstatus": d} for i, d in enumerate(docstatuses, 1)]


def _chain(*keys):
	"""One submitted row for each named form."""
	return {key: _rows(1) for key in keys}


#: The clinical chain, fully submitted, with inbound deliberately absent.
CLINICAL_CHAIN = (
	"baseline",
	"slot_booking",
	"bridging",
	"lymphodepletion",
	"ice_assessment",
	"infusion",
)


class FormsTest(unittest.TestCase):
	def test_forms_are_in_pipeline_order(self):
		self.assertEqual(
			list(forms.FORMS),
			[
				"enrolment",
				"baseline",
				"slot_booking",
				"inbound",
				"bridging",
				"lymphodepletion",
				"ice_assessment",
				"infusion",
				"follow_up",
			],
		)

	def test_patient_field_differs_per_doctype(self):
		self.assertEqual(forms.FORMS["enrolment"].patient_field, "microcrispr_patient_id")
		self.assertEqual(forms.FORMS["slot_booking"].patient_field, "patient_id")
		self.assertEqual(forms.FORMS["bridging"].patient_field, "patient")

	def test_by_doctype_covers_every_form(self):
		self.assertEqual(len(forms.BY_DOCTYPE), len(forms.FORMS))
		for form in forms.FORMS.values():
			self.assertIs(forms.BY_DOCTYPE[form.doctype], form)

	def test_only_follow_up_repeats(self):
		repeating = [key for key, form in forms.FORMS.items() if form.multiple]
		self.assertEqual(repeating, ["follow_up"])

	def test_every_requirement_names_a_real_form(self):
		for form in forms.FORMS.values():
			if form.requires:
				self.assertIn(form.requires, forms.FORMS, form.key)

	def test_form_is_frozen(self):
		with self.assertRaises(Exception):
			forms.FORMS["baseline"].doctype = "Something Else"


class NewPatientTest(unittest.TestCase):
	def setUp(self):
		self.resolved = pipeline.resolve_pipeline({})

	def test_every_form_is_reported(self):
		self.assertEqual(set(self.resolved), set(forms.FORMS))

	def test_the_two_entry_points_are_open(self):
		for key in ("enrolment", "baseline"):
			self.assertEqual(self.resolved[key]["state"], pipeline.STATE_ADD, key)
			self.assertTrue(self.resolved[key]["can_add"], key)
			self.assertIsNone(self.resolved[key]["blocked_by"], key)

	def test_everything_downstream_is_locked(self):
		expected = {
			"slot_booking": "baseline",
			"inbound": "slot_booking",
			"bridging": "slot_booking",
			"lymphodepletion": "bridging",
			"ice_assessment": "lymphodepletion",
			"infusion": "ice_assessment",
			"follow_up": "infusion",
		}
		for key, blocker in expected.items():
			entry = self.resolved[key]
			self.assertEqual(entry["state"], pipeline.STATE_LOCKED, key)
			self.assertEqual(entry["blocked_by"], blocker, key)
			self.assertEqual(entry["docs"], [], key)
			self.assertFalse(entry["can_add"], key)

	def test_none_is_accepted_like_an_empty_mapping(self):
		self.assertEqual(pipeline.resolve_pipeline(None), self.resolved)

	def test_unknown_keys_in_the_input_are_ignored(self):
		self.assertEqual(pipeline.resolve_pipeline({"not_a_form": _rows(1)}), self.resolved)


class DraftDoesNotUnlockTest(unittest.TestCase):
	def test_a_draft_prerequisite_leaves_the_next_form_locked(self):
		resolved = pipeline.resolve_pipeline({"baseline": _rows(0)})
		self.assertEqual(resolved["baseline"]["state"], pipeline.STATE_DRAFT)
		self.assertEqual(resolved["slot_booking"]["state"], pipeline.STATE_LOCKED)
		self.assertEqual(resolved["slot_booking"]["blocked_by"], "baseline")

	def test_a_draft_cannot_be_joined_by_a_second_document(self):
		resolved = pipeline.resolve_pipeline({"baseline": _rows(0)})
		self.assertFalse(resolved["baseline"]["can_add"])

	def test_submitting_it_unlocks_the_next_form(self):
		resolved = pipeline.resolve_pipeline({"baseline": _rows(1)})
		self.assertEqual(resolved["baseline"]["state"], pipeline.STATE_SUBMITTED)
		self.assertEqual(resolved["slot_booking"]["state"], pipeline.STATE_ADD)
		self.assertTrue(resolved["slot_booking"]["can_add"])

	def test_a_later_draft_supersedes_an_earlier_submission(self):
		resolved = pipeline.resolve_pipeline({"baseline": _rows(1, 0)})
		self.assertEqual(resolved["baseline"]["state"], pipeline.STATE_DRAFT)
		# A submitted row is still on file, so the next form stays open.
		self.assertEqual(resolved["slot_booking"]["state"], pipeline.STATE_ADD)


class BranchTest(unittest.TestCase):
	def setUp(self):
		self.resolved = pipeline.resolve_pipeline(_chain("baseline", "slot_booking"))

	def test_slot_booking_opens_both_branches_at_once(self):
		for key in ("inbound", "bridging"):
			self.assertEqual(self.resolved[key]["state"], pipeline.STATE_ADD, key)
			self.assertIsNone(self.resolved[key]["blocked_by"], key)
			self.assertTrue(self.resolved[key]["can_add"], key)

	def test_the_chain_beyond_bridging_is_still_locked(self):
		self.assertEqual(self.resolved["lymphodepletion"]["blocked_by"], "bridging")
		self.assertEqual(self.resolved["ice_assessment"]["blocked_by"], "lymphodepletion")
		self.assertEqual(self.resolved["infusion"]["blocked_by"], "ice_assessment")
		self.assertEqual(self.resolved["follow_up"]["blocked_by"], "infusion")


class InboundDoesNotGateTest(unittest.TestCase):
	def setUp(self):
		self.resolved = pipeline.resolve_pipeline(_chain(*CLINICAL_CHAIN))

	def test_inbound_has_no_documents_at_all(self):
		self.assertEqual(self.resolved["inbound"]["state"], pipeline.STATE_ADD)
		self.assertEqual(self.resolved["inbound"]["docs"], [])

	def test_the_clinical_chain_still_completes(self):
		for key in ("bridging", "lymphodepletion", "ice_assessment", "infusion"):
			self.assertEqual(self.resolved[key]["state"], pipeline.STATE_SUBMITTED, key)

	def test_follow_up_is_reachable_without_inbound(self):
		self.assertEqual(self.resolved["follow_up"]["state"], pipeline.STATE_ADD)
		self.assertTrue(self.resolved["follow_up"]["can_add"])

	def test_inbound_blocks_nothing(self):
		blockers = {entry["blocked_by"] for entry in self.resolved.values()}
		self.assertNotIn("inbound", blockers)

	def test_a_cancelled_inbound_changes_nothing_clinical(self):
		docs = _chain(*CLINICAL_CHAIN)
		docs["inbound"] = _rows(2)
		resolved = pipeline.resolve_pipeline(docs)
		self.assertEqual(resolved["follow_up"]["state"], pipeline.STATE_ADD)
		self.assertEqual(resolved["infusion"]["state"], pipeline.STATE_SUBMITTED)


class CancelledIsIgnoredTest(unittest.TestCase):
	def test_a_cancelled_row_does_not_unlock_the_next_form(self):
		resolved = pipeline.resolve_pipeline({"baseline": _rows(2)})
		self.assertEqual(resolved["baseline"]["state"], pipeline.STATE_ADD)
		self.assertEqual(resolved["baseline"]["docs"], [])
		self.assertEqual(resolved["slot_booking"]["state"], pipeline.STATE_LOCKED)

	def test_cancelling_the_only_submission_re_locks_the_next_form(self):
		live = pipeline.resolve_pipeline({"baseline": _rows(1)})
		self.assertEqual(live["slot_booking"]["state"], pipeline.STATE_ADD)
		cancelled = pipeline.resolve_pipeline({"baseline": _rows(2)})
		self.assertEqual(cancelled["slot_booking"]["state"], pipeline.STATE_LOCKED)

	def test_a_cancelled_row_is_stripped_from_the_output(self):
		resolved = pipeline.resolve_pipeline({"baseline": _rows(1), "slot_booking": _rows(2)})
		self.assertEqual(resolved["slot_booking"]["docs"], [])
		self.assertEqual(resolved["slot_booking"]["state"], pipeline.STATE_ADD)
		self.assertTrue(resolved["slot_booking"]["can_add"])

	def test_a_surviving_submission_still_counts(self):
		resolved = pipeline.resolve_pipeline({"baseline": _rows(2, 1)})
		self.assertEqual(len(resolved["baseline"]["docs"]), 1)
		self.assertEqual(resolved["baseline"]["state"], pipeline.STATE_SUBMITTED)
		self.assertEqual(resolved["slot_booking"]["state"], pipeline.STATE_ADD)

	def test_a_cancelled_latest_row_does_not_decide_the_state(self):
		resolved = pipeline.resolve_pipeline({"baseline": _rows(1, 2)})
		self.assertEqual(resolved["baseline"]["state"], pipeline.STATE_SUBMITTED)


class MultipleFollowUpsTest(unittest.TestCase):
	def _with_follow_ups(self, *docstatuses):
		docs = _chain(*CLINICAL_CHAIN)
		if docstatuses:
			docs["follow_up"] = _rows(*docstatuses)
		return pipeline.resolve_pipeline(docs)

	def test_another_follow_up_can_always_be_started(self):
		entry = self._with_follow_ups(1, 1, 1)["follow_up"]
		self.assertEqual(entry["state"], pipeline.STATE_SUBMITTED)
		self.assertEqual(len(entry["docs"]), 3)
		self.assertTrue(entry["can_add"])

	def test_an_open_follow_up_still_allows_another(self):
		resolved = self._with_follow_ups(1, 0)
		self.assertEqual(resolved["follow_up"]["state"], pipeline.STATE_DRAFT)
		self.assertTrue(resolved["follow_up"]["can_add"])

	def test_single_use_forms_refuse_a_second_document(self):
		resolved = self._with_follow_ups()
		self.assertFalse(resolved["infusion"]["can_add"])
		self.assertFalse(resolved["baseline"]["can_add"])

	def test_cancelled_follow_ups_are_not_counted(self):
		resolved = self._with_follow_ups(1, 2, 1)
		self.assertEqual(len(resolved["follow_up"]["docs"]), 2)

	def test_follow_ups_keep_their_order(self):
		docs = self._with_follow_ups(1, 1)["follow_up"]["docs"]
		self.assertEqual([row["name"] for row in docs], ["DOC-1", "DOC-2"])


class MissingPrerequisiteTest(unittest.TestCase):
	def test_entry_points_have_no_prerequisite(self):
		self.assertIsNone(pipeline.missing_prerequisite("Patient Enrolment Form", []))
		self.assertIsNone(pipeline.missing_prerequisite("Baseline Assessment", []))

	def test_it_names_the_blocking_doctype(self):
		self.assertEqual(
			pipeline.missing_prerequisite("Slot Booking Form", []),
			"Baseline Assessment",
		)
		self.assertEqual(
			pipeline.missing_prerequisite("Follow Up", []),
			"Infusion and Post-Infusion Monitoring",
		)

	def test_both_branches_name_slot_booking(self):
		for doctype in ("In - Bound", "Bridging"):
			self.assertEqual(
				pipeline.missing_prerequisite(doctype, ["Baseline Assessment"]),
				"Slot Booking Form",
				doctype,
			)

	def test_a_satisfied_prerequisite_blocks_nothing(self):
		self.assertIsNone(
			pipeline.missing_prerequisite("Slot Booking Form", ["Baseline Assessment"])
		)

	def test_an_unknown_doctype_is_not_blocked(self):
		self.assertIsNone(pipeline.missing_prerequisite("Sales Invoice", []))

	def test_any_iterable_of_submitted_doctypes_works(self):
		self.assertIsNone(
			pipeline.missing_prerequisite("Slot Booking Form", {"Baseline Assessment"})
		)

	def test_it_agrees_with_resolve_pipeline(self):
		resolved = pipeline.resolve_pipeline({})
		for form in forms.FORMS.values():
			blocked = resolved[form.key]["state"] == pipeline.STATE_LOCKED
			named = pipeline.missing_prerequisite(form.doctype, [])
			self.assertEqual(blocked, named is not None, form.key)


class StageResolverTest(unittest.TestCase):
	"""Evidence decides the stage, not a status field.

	The previous version of this class tested a lookup keyed on
	CarT Manufacturing.status - a column that does not exist on that doctype,
	and whose values are not valid options of Patient.status either. Every
	patient therefore resolved to the default and the old board had one
	populated column. The resolver now weighs records that prove a stage.
	"""

	def ev(self, **kw):
		return stages.Evidence(**kw)

	def test_no_evidence_is_not_started(self):
		self.assertEqual(stages.resolve(self.ev()), stages.NOT_STARTED)

	def test_not_started_is_not_leukapheresis(self):
		"""The old default silently claimed collection had happened."""
		self.assertNotEqual(stages.resolve(self.ev()), stages.LEUKAPHERESIS)

	def test_each_stage_in_turn(self):
		cases = [
			(dict(leukapheresis=True), stages.LEUKAPHERESIS),
			(dict(leukapheresis=True, inbound=True), stages.LSM_RECEIVED),
			(dict(inbound=True, manufacturing=True), stages.MANUFACTURING),
			(dict(manufacturing=True, workflow_state="Send to QC"), stages.QC),
			(dict(manufacturing=True, workflow_state="Send to QA"), stages.QA),
			(dict(manufacturing=True, workflow_state="Ready To Dispatch"), stages.READY_DISPATCH),
			(dict(infusion=True), stages.INFUSION),
			(dict(follow_up=True), stages.FOLLOW_UP),
		]
		for kwargs, expected in cases:
			with self.subTest(expected=expected):
				self.assertEqual(stages.resolve(self.ev(**kwargs)), expected)

	def test_furthest_reached_wins(self):
		out = stages.resolve(
			self.ev(leukapheresis=True, inbound=True, manufacturing=True, follow_up=True)
		)
		self.assertEqual(out, stages.FOLLOW_UP)

	def test_a_later_record_survives_a_missing_earlier_one(self):
		"""Records go astray; the later claim is the stronger one."""
		self.assertEqual(stages.resolve(self.ev(infusion=True)), stages.INFUSION)

	def test_a_rejected_state_is_not_progress(self):
		for state in ("Rejected By QC Lead", "Rejected By QA Head"):
			with self.subTest(state=state):
				out = stages.resolve(self.ev(manufacturing=True, workflow_state=state))
				self.assertEqual(out, stages.MANUFACTURING)

	def test_other_known_states_do_not_advance_past_manufacturing(self):
		# "Send to QA Head" is deliberately absent: it now counts as QA.
		for state in ("Draft", "Send to Manufacturing", "Send Back for change"):
			with self.subTest(state=state):
				out = stages.resolve(self.ev(manufacturing=True, workflow_state=state))
				self.assertEqual(out, stages.MANUFACTURING)

	def test_a_blank_state_is_known(self):
		self.assertTrue(stages.is_known_state(None))
		self.assertTrue(stages.is_known_state("   "))
		out = stages.resolve(self.ev(manufacturing=True, workflow_state=None))
		self.assertEqual(out, stages.MANUFACTURING)

	def test_an_unknown_state_is_unmapped_not_absorbed(self):
		out = stages.resolve(self.ev(manufacturing=True, workflow_state="Sent to the Moon"))
		self.assertEqual(out, stages.UNMAPPED)

	def test_unmapped_wins_over_earlier_evidence(self):
		"""A new state must be visible the day it appears."""
		out = stages.resolve(
			self.ev(leukapheresis=True, inbound=True, manufacturing=True, workflow_state="???")
		)
		self.assertEqual(out, stages.UNMAPPED)

	def test_every_column_has_a_label(self):
		for column in stages.COLUMNS:
			self.assertIn(column, stages.LABELS)
			self.assertTrue(stages.LABELS[column])

	def test_tally_reports_every_column_even_at_zero(self):
		counts = stages.tally([stages.INFUSION, stages.INFUSION])
		self.assertEqual(set(counts), set(stages.COLUMNS))
		self.assertEqual(counts[stages.INFUSION], 2)
		self.assertEqual(counts[stages.NOT_STARTED], 0)


class UnreadableSourceTest(unittest.TestCase):
	"""An unreadable source is not an absence.

	On this site Doctor has no read permission on CarT Manufacturing, so the
	middle of the pipeline is invisible to them. Reporting the earlier stage
	would be a claim about the patient that the data does not support.
	"""

	CART = "CarT Manufacturing"

	def test_an_early_stage_with_a_hidden_later_source_is_not_available(self):
		out = stages.resolve(
			stages.Evidence(leukapheresis=True, unreadable=frozenset({self.CART}))
		)
		self.assertEqual(out, stages.STAGE_NOT_AVAILABLE)

	def test_no_evidence_with_a_hidden_source_is_not_available(self):
		out = stages.resolve(stages.Evidence(unreadable=frozenset({self.CART})))
		self.assertEqual(out, stages.STAGE_NOT_AVAILABLE)

	def test_a_readable_late_stage_settles_it(self):
		"""Nothing hidden could be further on than Follow Up."""
		out = stages.resolve(
			stages.Evidence(follow_up=True, unreadable=frozenset({self.CART}))
		)
		self.assertEqual(out, stages.FOLLOW_UP)

	def test_infusion_also_settles_it(self):
		out = stages.resolve(
			stages.Evidence(infusion=True, unreadable=frozenset({self.CART}))
		)
		self.assertEqual(out, stages.INFUSION)

	def test_a_hidden_source_below_the_furthest_does_not_matter(self):
		"""Supply Chain is before Follow Up, so hiding it changes nothing."""
		out = stages.resolve(
			stages.Evidence(follow_up=True, unreadable=frozenset({"Supply Chain"}))
		)
		self.assertEqual(out, stages.FOLLOW_UP)

	def test_nothing_hidden_behaves_normally(self):
		out = stages.resolve(stages.Evidence(leukapheresis=True))
		self.assertEqual(out, stages.LEUKAPHERESIS)


class AccessTest(unittest.TestCase):
	def test_administrator_sees_everything(self):
		self.assertEqual(access.resolve_access("Administrator", []), "all")

	def test_system_manager_sees_everything(self):
		self.assertEqual(access.resolve_access("someone@example.com", ["System Manager"]), "all")

	def test_hospital_admin_and_doctor_scopes(self):
		self.assertEqual(access.resolve_access("a@example.com", ["Hospital Admin"]), "hospital_admin")
		self.assertEqual(access.resolve_access("b@example.com", ["Doctor"]), "doctor")

	def test_unknown_roles_get_nothing(self):
		self.assertEqual(access.resolve_access("c@example.com", []), "none")
		self.assertEqual(access.resolve_access("c@example.com", ["Sales User"]), "none")
		self.assertEqual(access.resolve_access("c@example.com", None), "none")

	def test_system_manager_outranks_the_narrower_roles(self):
		self.assertEqual(
			access.resolve_access("d@example.com", ["Doctor", "Hospital Admin", "System Manager"]),
			"all",
		)

	def test_hospital_admin_outranks_doctor(self):
		self.assertEqual(
			access.resolve_access("e@example.com", ["Doctor", "Hospital Admin"]),
			"hospital_admin",
		)

	def test_administrator_wins_even_with_a_narrow_role(self):
		self.assertEqual(access.resolve_access("Administrator", ["Doctor"]), "all")

	def test_role_order_does_not_matter(self):
		self.assertEqual(
			access.resolve_access("f@example.com", ["Hospital Admin", "Doctor"]),
			access.resolve_access("f@example.com", ["Doctor", "Hospital Admin"]),
		)


class UnrestrictedRolesTest(unittest.TestCase):
	"""Only System Manager and the Administrator account are unrestricted.

	PMO was removed from this set deliberately. The PMO portfolio screen is
	unaffected -- it gates on services.pmo.require_pmo, which never consults
	resolve_access -- so what changed is only PMO's reach into patient data.
	"""

	def test_pmo_is_not_unrestricted(self):
		self.assertNotIn("PMO", access.UNRESTRICTED_ROLES)

	def test_pmo_alone_gets_no_access(self):
		"""A PMO-only account is refused by the hospital endpoints."""
		self.assertEqual(access.resolve_access("pmo@example.com", ["PMO"]), "none")

	def test_system_manager_is_unrestricted(self):
		self.assertIn("System Manager", access.UNRESTRICTED_ROLES)
		self.assertEqual(access.resolve_access("sm@example.com", ["System Manager"]), "all")

	def test_administrator_is_unrestricted_as_a_user(self):
		self.assertEqual(access.resolve_access("Administrator", []), "all")

	def test_only_two_principals_are_unrestricted(self):
		"""Guards the set itself, so a future role cannot be added unnoticed."""
		self.assertEqual(set(access.UNRESTRICTED_ROLES), {"System Manager"})
		self.assertEqual(set(access.UNRESTRICTED_USERS), {"Administrator"})

	def test_pmo_no_longer_outranks_hospital_admin(self):
		"""Most PMO accounts here also hold Hospital Admin: they are now scoped."""
		self.assertEqual(
			access.resolve_access("x@example.com", ["Hospital Admin", "PMO"]),
			"hospital_admin",
		)

	def test_pmo_no_longer_outranks_doctor(self):
		self.assertEqual(access.resolve_access("x@example.com", ["Doctor", "PMO"]), "doctor")

	def test_role_order_does_not_matter(self):
		self.assertEqual(
			access.resolve_access("x@example.com", ["PMO", "Hospital Admin"]),
			access.resolve_access("x@example.com", ["Hospital Admin", "PMO"]),
		)

	def test_sales_user_gets_no_access(self):
		"""Decided deliberately: the old page let Sales User see every hospital."""
		self.assertEqual(access.resolve_access("sales@example.com", ["Sales User"]), "none")

	def test_sales_user_with_a_scoped_role_is_scoped_not_refused(self):
		self.assertEqual(
			access.resolve_access("s@example.com", ["Sales User", "Doctor"]), "doctor"
		)

	def test_hospital_admin_alone_is_unchanged(self):
		self.assertEqual(
			access.resolve_access("ha@example.com", ["Hospital Admin"]), "hospital_admin"
		)

	def test_doctor_alone_is_unchanged(self):
		self.assertEqual(access.resolve_access("dr@example.com", ["Doctor"]), "doctor")

	def test_an_unmapped_role_is_still_refused(self):
		self.assertEqual(access.resolve_access("x@example.com", ["Sales User"]), "none")

	def test_projects_manager_is_not_unrestricted(self):
		"""Reaching the PMO screen is not the same as seeing every hospital."""
		self.assertNotIn("Projects Manager", access.UNRESTRICTED_ROLES)
		self.assertEqual(
			access.resolve_access("pm@example.com", ["Projects Manager"]), "none"
		)


class IsPmoTest(unittest.TestCase):
	"""Who may open the PMO dashboard, which is a separate question to scope."""

	def test_pmo_may(self):
		self.assertTrue(access.is_pmo(["PMO"]))

	def test_projects_manager_may(self):
		"""The old roleRoutes mapped this role to /pmo-dashboard."""
		self.assertTrue(access.is_pmo(["Projects Manager"]))

	def test_system_manager_may(self):
		self.assertTrue(access.is_pmo(["System Manager"]))

	def test_hospital_admin_may_not(self):
		self.assertFalse(access.is_pmo(["Hospital Admin"]))

	def test_doctor_may_not(self):
		self.assertFalse(access.is_pmo(["Doctor"]))

	def test_no_roles_may_not(self):
		self.assertFalse(access.is_pmo([]))
		self.assertFalse(access.is_pmo(None))

	def test_one_matching_role_among_many_is_enough(self):
		self.assertTrue(access.is_pmo(["Doctor", "Sales User", "PMO"]))

	def test_being_unrestricted_does_not_imply_pmo(self):
		"""Administrator is unrestricted by user, not by any PMO role."""
		self.assertEqual(access.resolve_access("Administrator", []), "all")
		self.assertFalse(access.is_pmo([]))


if __name__ == "__main__":

	unittest.main()
