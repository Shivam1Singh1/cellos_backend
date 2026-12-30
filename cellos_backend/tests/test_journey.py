"""The journey, and the patient-level scope check it depends on.

Repo mocked. What is under test is the refusal, the gap detection and the
dates-only-for-reached-stages rule, not the SQL.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

import frappe

from cellos_backend.domain import stages
from cellos_backend.services import journey as journey_service
from cellos_backend.services import scope as scope_service

H1 = "DEL-AID-01"
H2 = "BAN-ALP-01"
ME = "ha@example.com"
PID = "PAT-0001"


class FakeFrappe:
	PermissionError = frappe.PermissionError
	ValidationError = frappe.ValidationError

	def __init__(self, user, roles):
		self.session = SimpleNamespace(user=user)
		self._roles = list(roles)

	def get_roles(self, user=None):
		return list(self._roles)


class _Case(unittest.TestCase):
	def _enter(
		self,
		user=ME,
		roles=("Hospital Admin",),
		profiles=(H1,),
		patient_hospital=H1,
		unreadable=frozenset(),
	):
		scope_repo = mock.Mock()
		scope_repo.hospitals_from_profiles.return_value = list(profiles)
		scope_repo.hospitals_from_facility_contacts.return_value = []

		self.journey_repo = mock.Mock()
		self.journey_repo.patient_hospital.return_value = patient_hospital
		self.journey_repo.patient_header.return_value = {
			"name": PID,
			"patient_name": "Test Patient",
			"sex": "F",
			"hospital": patient_hospital,
		}
		self.journey_repo.leukapheresis.return_value = None
		self.journey_repo.inbound.return_value = None
		self.journey_repo.manufacturing.return_value = None
		self.journey_repo.infusion.return_value = None
		self.journey_repo.follow_up.return_value = None
		self.journey_repo.follow_up_count.return_value = 0

		self.kanban_repo = mock.Mock()
		self.kanban_repo.unreadable_sources.return_value = unreadable

		patches = [
			mock.patch.object(scope_service, "frappe", FakeFrappe(user, roles)),
			mock.patch.object(scope_service, "scope_repo", scope_repo),
			mock.patch.object(scope_service, "directory_repo", mock.Mock()),
			mock.patch.object(scope_service, "journey_repo", self.journey_repo),
			mock.patch.object(journey_service, "journey_repo", self.journey_repo),
			mock.patch.object(journey_service, "kanban_repo", self.kanban_repo),
		]
		for p in patches:
			p.start()
		self.addCleanup(lambda: [p.stop() for p in patches])

	def step(self, data, key):
		return next(s for s in data["steps"] if s["key"] == key)


class AssertPatientTest(_Case):
	"""A patient id from the browser is never trusted."""

	def test_a_patient_at_my_hospital_is_allowed(self):
		self._enter(patient_hospital=H1)
		self.assertEqual(scope_service.assert_patient(scope_service.current_scope(), PID), PID)

	def test_a_patient_at_another_hospital_is_refused(self):
		self._enter(patient_hospital=H2)
		with self.assertRaises(frappe.PermissionError):
			scope_service.assert_patient(scope_service.current_scope(), PID)

	def test_an_empty_id_is_a_bad_request(self):
		self._enter()
		with self.assertRaises(frappe.ValidationError):
			scope_service.assert_patient(scope_service.current_scope(), "")

	def test_a_patient_with_no_hospital_is_refused_when_restricted(self):
		"""Belonging to no hospital is not the same as belonging to yours."""
		self._enter(patient_hospital=None)
		with self.assertRaises(frappe.PermissionError):
			scope_service.assert_patient(scope_service.current_scope(), PID)

	def test_a_patient_with_no_hospital_is_visible_to_an_admin(self):
		self._enter(user="Administrator", roles=[], profiles=[], patient_hospital=None)
		self.assertEqual(scope_service.assert_patient(scope_service.current_scope(), PID), PID)

	def test_an_unknown_patient_is_refused_like_someone_elses(self):
		"""Same exception either way, so ids cannot be enumerated."""
		self._enter(patient_hospital=None)
		scope = scope_service.current_scope()
		with self.assertRaises(frappe.PermissionError) as unknown:
			scope_service.assert_patient(scope, "NO-SUCH-PATIENT")
		self._enter(patient_hospital=H2)
		scope = scope_service.current_scope()
		with self.assertRaises(frappe.PermissionError) as other:
			scope_service.assert_patient(scope, PID)
		self.assertEqual(type(unknown.exception), type(other.exception))

	def test_an_unlinked_hospital_admin_is_refused(self):
		self._enter(profiles=[], patient_hospital=H1)
		with self.assertRaises(frappe.PermissionError):
			scope_service.assert_patient(scope_service.current_scope(), PID)


class JourneyScopeTest(_Case):
	def test_another_hospital_is_refused_before_any_clinical_read(self):
		self._enter(patient_hospital=H2)
		with self.assertRaises(frappe.PermissionError):
			journey_service.journey(PID)
		self.journey_repo.patient_header.assert_not_called()
		self.journey_repo.leukapheresis.assert_not_called()

	def test_a_user_with_no_scope_is_refused(self):
		self._enter(roles=["Sales User"], profiles=[])
		with self.assertRaises(frappe.PermissionError):
			journey_service.journey(PID)

	def test_guest_is_refused(self):
		self._enter(user="Guest", roles=["Guest"], profiles=[])
		with self.assertRaises(frappe.PermissionError):
			journey_service.journey(PID)


class JourneyShapeTest(_Case):
	def test_every_stage_is_present_in_order(self):
		self._enter()
		data = journey_service.journey(PID)
		self.assertEqual([s["key"] for s in data["steps"]], list(stages.STAGES))

	def test_nothing_on_file_is_not_started(self):
		self._enter()
		data = journey_service.journey(PID)
		self.assertEqual(data["current_stage"], stages.NOT_STARTED)
		self.assertTrue(all(not s["reached"] for s in data["steps"]))
		self.assertEqual(data["missing_stages"], [])

	def test_a_date_is_only_reported_for_a_reached_stage(self):
		"""The batch timestamp exists whatever state it is in."""
		self._enter()
		self.journey_repo.manufacturing.return_value = {
			"name": "CM-1",
			"workflow_state": "Send to QC",
			"creation": "2026-09-01 10:00:00",
			"modified": "2026-09-03 10:00:00",
		}
		data = journey_service.journey(PID)
		self.assertIsNotNone(self.step(data, stages.QC)["date"])
		# QA was never reached, so printing the batch timestamp against it
		# would invent a fact.
		self.assertIsNone(self.step(data, stages.QA)["date"])
		self.assertIsNone(self.step(data, stages.QA)["record"])

	def test_the_infusion_date_comes_from_an_infusion_record(self):
		self._enter()
		self.journey_repo.infusion.return_value = {"name": "IPM-1", "creation": "2026-09-05 00:00:00"}
		data = journey_service.journey(PID)
		step = self.step(data, stages.INFUSION)
		self.assertTrue(step["reached"])
		self.assertEqual(step["source"], "Infusion and Post-Infusion Monitoring")
		self.assertEqual(step["record"], "IPM-1")


class GapTest(_Case):
	"""Past a stage with nothing on file is neither done nor not-yet."""

	def test_a_missing_earlier_stage_is_a_gap(self):
		self._enter()
		self.journey_repo.follow_up.return_value = {"name": "FU-1", "creation": "2026-09-09 00:00:00"}
		data = journey_service.journey(PID)
		leuk = self.step(data, stages.LEUKAPHERESIS)
		self.assertFalse(leuk["reached"])
		self.assertTrue(leuk["gap"])
		self.assertIn("Leukapheresis", data["missing_stages"])

	def test_a_stage_ahead_of_the_patient_is_not_a_gap(self):
		self._enter()
		self.journey_repo.leukapheresis.return_value = {"name": "SC-1", "leukapheresis_date": "2026-09-01"}
		data = journey_service.journey(PID)
		follow = self.step(data, stages.FOLLOW_UP)
		self.assertFalse(follow["reached"])
		self.assertFalse(follow["gap"])
		self.assertEqual(data["missing_stages"], [])

	def test_a_gap_never_claims_to_be_reached(self):
		self._enter()
		self.journey_repo.follow_up.return_value = {"name": "FU-1", "creation": "2026-09-09 00:00:00"}
		data = journey_service.journey(PID)
		for step in data["steps"]:
			if step["gap"]:
				self.assertFalse(step["reached"], step["key"])
				self.assertIsNone(step["date"], step["key"])

	def test_an_unreadable_source_is_not_a_gap(self):
		"""Cannot see is not the same as never happened."""
		self._enter(unreadable=frozenset({"CarT Manufacturing"}))
		self.journey_repo.follow_up.return_value = {"name": "FU-1", "creation": "2026-09-09 00:00:00"}
		data = journey_service.journey(PID)
		manufacture = self.step(data, stages.MANUFACTURING)
		self.assertTrue(manufacture["unavailable"])
		self.assertFalse(manufacture["gap"])
		self.assertNotIn("Manufacturing", data["missing_stages"])

	def test_an_unreadable_source_is_never_queried(self):
		self._enter(unreadable=frozenset({"CarT Manufacturing"}))
		journey_service.journey(PID)
		self.journey_repo.manufacturing.assert_not_called()


if __name__ == "__main__":
	unittest.main()
