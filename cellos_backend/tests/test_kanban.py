"""The kanban board: scoping, column caps, and the totals invariant.

Repo mocked throughout. What is under test is the placement and the scope
check, not the SQL.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

import frappe

from cellos_backend.domain import stages
from cellos_backend.services import kanban
from cellos_backend.services import scope as scope_service

H1 = "DEL-AID-01"
H2 = "BAN-ALP-01"
ME = "ha@example.com"


class FakeFrappe:
	PermissionError = frappe.PermissionError
	ValidationError = frappe.ValidationError

	def __init__(self, user, roles):
		self.session = SimpleNamespace(user=user)
		self._roles = list(roles)

	def get_roles(self, user=None):
		return list(self._roles)


class _Case(unittest.TestCase):
	def _enter(self, user=ME, roles=("Hospital Admin",), profiles=(H1,), unreadable=frozenset()):
		scope_repo = mock.Mock()
		scope_repo.hospitals_from_profiles.return_value = list(profiles)
		scope_repo.hospitals_from_facility_contacts.return_value = []

		self.patients_repo = mock.Mock()
		self.kanban_repo = mock.Mock()
		self.kanban_repo.unreadable_sources.return_value = unreadable
		self.kanban_repo.leukapheresis_done.return_value = set()
		self.kanban_repo.inbound_done.return_value = set()
		self.kanban_repo.infusion_done.return_value = set()
		self.kanban_repo.follow_up_done.return_value = set()
		self.kanban_repo.latest_batch.return_value = {}

		patches = [
			mock.patch.object(scope_service, "frappe", FakeFrappe(user, roles)),
			mock.patch.object(scope_service, "scope_repo", scope_repo),
			mock.patch.object(scope_service, "directory_repo", mock.Mock()),
			mock.patch.object(kanban, "patients_repo", self.patients_repo),
			mock.patch.object(kanban, "kanban_repo", self.kanban_repo),
		]
		for p in patches:
			p.start()
		self.addCleanup(lambda: [p.stop() for p in patches])

	def patients(self, *ids):
		self.patients_repo.list_patients_page.return_value = [
			{"name": i, "patient_name": "P " + i, "sex": "F"} for i in ids
		]

	def column(self, data, key):
		return next(c for c in data["columns"] if c["key"] == key)


class ScopeTest(_Case):
	def test_another_hospital_is_refused_before_any_read(self):
		self._enter(profiles=[H1])
		with self.assertRaises(frappe.PermissionError):
			kanban.board(H2)
		self.patients_repo.list_patients_page.assert_not_called()
		self.kanban_repo.unreadable_sources.assert_not_called()

	def test_a_tampered_id_is_refused(self):
		self._enter(profiles=[H1])
		with self.assertRaises(frappe.PermissionError):
			kanban.board("NO-SUCH-HOSPITAL")

	def test_an_empty_id_is_a_bad_request(self):
		self._enter(profiles=[H1])
		with self.assertRaises(frappe.ValidationError):
			kanban.board("")

	def test_no_linked_hospital_refuses_every_hospital(self):
		self._enter(profiles=[])
		with self.assertRaises(frappe.PermissionError):
			kanban.board(H1)

	def test_a_user_with_no_scope_is_refused(self):
		self._enter(roles=["Sales User"], profiles=[])
		with self.assertRaises(frappe.PermissionError):
			kanban.board(H1)

	def test_guest_is_refused(self):
		self._enter(user="Guest", roles=["Guest"], profiles=[])
		with self.assertRaises(frappe.PermissionError):
			kanban.board(H1)

	def test_own_hospital_is_allowed(self):
		self._enter(profiles=[H1])
		self.patients(*[])
		data = kanban.board(H1)
		self.assertEqual(data["hospital"], H1)


class PlacementTest(_Case):
	def test_each_stage_lands_in_its_column(self):
		self._enter()
		self.patients("A", "B", "C", "D", "E", "F")
		self.kanban_repo.leukapheresis_done.return_value = {"B"}
		self.kanban_repo.inbound_done.return_value = {"C"}
		self.kanban_repo.latest_batch.return_value = {
			"D": {"name": "BATCH-D", "workflow_state": "Send to QC"},
		}
		self.kanban_repo.infusion_done.return_value = {"E"}
		self.kanban_repo.follow_up_done.return_value = {"F"}

		data = kanban.board(H1)
		self.assertEqual(self.column(data, stages.NOT_STARTED)["total"], 1)
		self.assertEqual(self.column(data, stages.LEUKAPHERESIS)["total"], 1)
		self.assertEqual(self.column(data, stages.LSM_RECEIVED)["total"], 1)
		self.assertEqual(self.column(data, stages.QC)["total"], 1)
		self.assertEqual(self.column(data, stages.INFUSION)["total"], 1)
		self.assertEqual(self.column(data, stages.FOLLOW_UP)["total"], 1)

	def test_an_unknown_workflow_state_is_unmapped(self):
		self._enter()
		self.patients("A")
		self.kanban_repo.latest_batch.return_value = {
			"A": {"name": "B1", "workflow_state": "Invented Yesterday"}
		}
		data = kanban.board(H1)
		self.assertEqual(self.column(data, stages.UNMAPPED)["total"], 1)

	def test_a_rejected_state_does_not_advance(self):
		self._enter()
		self.patients("A")
		self.kanban_repo.latest_batch.return_value = {
			"A": {"name": "B1", "workflow_state": "Rejected By QC Lead"}
		}
		data = kanban.board(H1)
		self.assertEqual(self.column(data, stages.MANUFACTURING)["total"], 1)
		self.assertEqual(self.column(data, stages.QC)["total"], 0)

	def test_an_unreadable_source_yields_stage_not_available(self):
		self._enter(unreadable=frozenset({"CarT Manufacturing"}))
		self.patients("A")
		self.kanban_repo.leukapheresis_done.return_value = {"A"}
		data = kanban.board(H1)
		self.assertEqual(self.column(data, stages.STAGE_NOT_AVAILABLE)["total"], 1)
		self.assertEqual(self.column(data, stages.LEUKAPHERESIS)["total"], 0)
		self.assertEqual(data["unreadable_sources"], ["CarT Manufacturing"])

	def test_an_unreadable_source_is_never_queried(self):
		self._enter(unreadable=frozenset({"CarT Manufacturing"}))
		self.patients("A")
		kanban.board(H1)
		self.kanban_repo.latest_batch.assert_not_called()

	def test_a_readable_late_stage_beats_a_hidden_source(self):
		self._enter(unreadable=frozenset({"CarT Manufacturing"}))
		self.patients("A")
		self.kanban_repo.follow_up_done.return_value = {"A"}
		data = kanban.board(H1)
		self.assertEqual(self.column(data, stages.FOLLOW_UP)["total"], 1)
		self.assertEqual(self.column(data, stages.STAGE_NOT_AVAILABLE)["total"], 0)


class TotalsTest(_Case):
	def test_column_totals_equal_the_patient_count(self):
		self._enter()
		ids = [chr(65 + i) for i in range(12)]
		self.patients(*ids)
		self.kanban_repo.leukapheresis_done.return_value = set(ids[:4])
		self.kanban_repo.inbound_done.return_value = set(ids[2:6])
		self.kanban_repo.follow_up_done.return_value = set(ids[10:])

		data = kanban.board(H1)
		summed = sum(c["total"] for c in data["columns"])
		self.assertEqual(summed, len(ids))
		self.assertEqual(data["total"], len(ids))

	def test_every_column_is_present_even_at_zero(self):
		self._enter()
		self.patients("A")
		data = kanban.board(H1)
		self.assertEqual([c["key"] for c in data["columns"]], list(stages.COLUMNS))

	def test_a_patient_appears_in_exactly_one_column(self):
		self._enter()
		self.patients("A")
		self.kanban_repo.leukapheresis_done.return_value = {"A"}
		self.kanban_repo.inbound_done.return_value = {"A"}
		self.kanban_repo.follow_up_done.return_value = {"A"}
		data = kanban.board(H1)
		occurrences = sum(
			1 for c in data["columns"] for item in c["items"] if item["name"] == "A"
		)
		self.assertEqual(occurrences, 1)


class ColumnLimitTest(_Case):
	def test_items_are_capped_but_the_total_is_not(self):
		self._enter()
		ids = [str(i) for i in range(25)]
		self.patients(*ids)
		data = kanban.board(H1, column_limit=10)
		col = self.column(data, stages.NOT_STARTED)
		self.assertEqual(col["total"], 25)
		self.assertEqual(len(col["items"]), 10)
		self.assertTrue(col["has_more"])

	def test_has_more_is_false_when_everything_fits(self):
		self._enter()
		self.patients("A", "B")
		col = self.column(kanban.board(H1, column_limit=10), stages.NOT_STARTED)
		self.assertFalse(col["has_more"])

	def test_the_limit_is_clamped(self):
		self._enter()
		self.patients("A")
		self.assertEqual(kanban.board(H1, column_limit=10_000)["column_limit"], kanban.MAX_COLUMN_LIMIT)
		self.assertEqual(kanban.board(H1, column_limit=0)["column_limit"], 1)

	def test_rubbish_limit_falls_back_to_the_default(self):
		self._enter()
		self.patients("A")
		self.assertEqual(kanban.board(H1, column_limit="abc")["column_limit"], kanban.DEFAULT_COLUMN_LIMIT)

	def test_the_patient_query_is_not_capped_by_the_column_limit(self):
		"""The cap is per column; the totals must still count everyone."""
		self._enter()
		self.patients(*[str(i) for i in range(30)])
		kanban.board(H1, column_limit=5)
		kwargs = self.patients_repo.list_patients_page.call_args.kwargs
		self.assertEqual(kwargs["page_length"], 0)


class BulkReadTest(_Case):
	def test_each_source_is_read_once_for_the_whole_cohort(self):
		self._enter()
		self.patients(*[str(i) for i in range(40)])
		kanban.board(H1)
		for call in (
			self.kanban_repo.leukapheresis_done,
			self.kanban_repo.inbound_done,
			self.kanban_repo.latest_batch,
			self.kanban_repo.infusion_done,
			self.kanban_repo.follow_up_done,
		):
			self.assertEqual(call.call_count, 1, call)



class FlagTest(_Case):
	"""Flags annotate a card; they never move it to another column."""

	def test_a_rejected_batch_keeps_its_stage_and_is_tagged(self):
		self._enter()
		self.patients("A")
		self.kanban_repo.latest_batch.return_value = {
			"A": {"name": "B1", "workflow_state": "Rejected By QC Lead"}
		}
		data = kanban.board(H1)
		col = self.column(data, stages.MANUFACTURING)
		self.assertEqual(col["total"], 1)
		self.assertIn(stages.FLAG_REJECTED, col["items"][0]["flags"])

	def test_a_returned_batch_is_tagged_returned_not_rejected(self):
		self._enter()
		self.patients("A")
		self.kanban_repo.latest_batch.return_value = {
			"A": {"name": "B1", "workflow_state": "Send Back for change"}
		}
		col = self.column(kanban.board(H1), stages.MANUFACTURING)
		self.assertIn(stages.FLAG_RETURNED, col["items"][0]["flags"])
		self.assertNotIn(stages.FLAG_REJECTED, col["items"][0]["flags"])

	def test_follow_up_without_an_infusion_is_flagged(self):
		"""The BAN-UAT-01 case: two patients in Follow Up, no infusion."""
		self._enter()
		self.patients("A")
		self.kanban_repo.follow_up_done.return_value = {"A"}
		col = self.column(kanban.board(H1), stages.FOLLOW_UP)
		self.assertEqual(col["total"], 1)
		self.assertIn(stages.FLAG_MISSING_EARLIER, col["items"][0]["flags"])

	def test_a_complete_record_is_not_flagged(self):
		self._enter()
		self.patients("A")
		self.kanban_repo.leukapheresis_done.return_value = {"A"}
		self.kanban_repo.inbound_done.return_value = {"A"}
		self.kanban_repo.latest_batch.return_value = {
			"A": {"name": "B1", "workflow_state": "Ready To Dispatch"}
		}
		self.kanban_repo.infusion_done.return_value = {"A"}
		self.kanban_repo.follow_up_done.return_value = {"A"}
		col = self.column(kanban.board(H1), stages.FOLLOW_UP)
		self.assertEqual(col["items"][0]["flags"], [])

	def test_an_unreadable_source_is_not_a_missing_record(self):
		"""Cannot see is not the same as never happened.

		Every readable earlier stage is proved here, so the only gaps are the
		ones behind the unreadable doctype. Those must not raise the flag.
		"""
		self._enter(unreadable=frozenset({"CarT Manufacturing"}))
		self.patients("A")
		self.kanban_repo.leukapheresis_done.return_value = {"A"}
		self.kanban_repo.inbound_done.return_value = {"A"}
		self.kanban_repo.infusion_done.return_value = {"A"}
		self.kanban_repo.follow_up_done.return_value = {"A"}
		col = self.column(kanban.board(H1), stages.FOLLOW_UP)
		self.assertNotIn(stages.FLAG_MISSING_EARLIER, col["items"][0]["flags"])

	def test_not_started_is_never_flagged_as_missing(self):
		self._enter()
		self.patients("A")
		col = self.column(kanban.board(H1), stages.NOT_STARTED)
		self.assertEqual(col["items"][0]["flags"], [])


class QaHeadTest(_Case):
	"""Send to QA Head counts as QA, not a step back to Manufacturing."""

	def test_qa_head_lands_in_qa(self):
		self._enter()
		self.patients("A")
		self.kanban_repo.latest_batch.return_value = {
			"A": {"name": "B1", "workflow_state": "Send to QA Head"}
		}
		data = kanban.board(H1)
		self.assertEqual(self.column(data, stages.QA)["total"], 1)
		self.assertEqual(self.column(data, stages.MANUFACTURING)["total"], 0)

	def test_qa_head_is_a_known_state_not_unmapped(self):
		self.assertTrue(stages.is_known_state("Send to QA Head"))
		self.assertEqual(stages.stage_for_workflow_state("Send to QA Head"), stages.QA)

	def test_every_live_workflow_state_is_known(self):
		"""Read off the live CarT workflow: none may fall into Unmapped."""
		live = [
			"Draft",
			"Send to QC",
			"Send to QA",
			"Send to QA Head",
			"Send to Manufacturing",
			"Ready To Dispatch",
			"Rejected By QC Lead",
			"Rejected By QA Head",
			"Send Back for change",
		]
		for state in live:
			with self.subTest(state=state):
				self.assertTrue(stages.is_known_state(state), state)


class UnassignedTest(_Case):
	"""The cross-hospital figure is for unrestricted callers only."""

	def test_an_admin_is_told(self):
		self._enter(user="Administrator", roles=[], profiles=[])
		self.patients("A")
		self.patients_repo.count_unassigned.return_value = 4
		data = kanban.board(H1)
		self.assertEqual(data["unassigned"], 4)

	def test_a_system_manager_is_told(self):
		self._enter(user="sm@example.com", roles=["System Manager"], profiles=[])
		self.patients("A")
		self.patients_repo.count_unassigned.return_value = 4
		self.assertEqual(kanban.board(H1)["unassigned"], 4)

	def test_a_hospital_admin_is_not_told(self):
		self._enter(profiles=[H1])
		self.patients("A")
		self.patients_repo.count_unassigned.return_value = 4
		data = kanban.board(H1)
		self.assertNotIn("unassigned", data)

	def test_a_hospital_admin_does_not_even_trigger_the_query(self):
		"""Absent rather than zero, and never counted in the first place."""
		self._enter(profiles=[H1])
		self.patients("A")
		kanban.board(H1)
		self.patients_repo.count_unassigned.assert_not_called()

	def test_a_doctor_is_not_told(self):
		self._enter(roles=["Doctor"], profiles=[H1])
		self.patients("A")
		self.assertNotIn("unassigned", kanban.board(H1))


if __name__ == "__main__":
	unittest.main()
