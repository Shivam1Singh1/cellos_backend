"""Nobody widens their own scope, and only a submitted record grants it.

Three layers, all without a site: the pure rules, the document hooks with a
stub document, and the two service-level consequences (create_hospital and the
scope lookups failing closed).
"""

import unittest
from types import SimpleNamespace
from unittest import mock

import frappe

from cellos_backend.domain import selflink
from cellos_backend.repo import scope as scope_repo
from cellos_backend.services import dashboard
from cellos_backend.services import guard
from cellos_backend.services import scope as scope_service

TITLE = scope_repo.ADMIN_CONTACT_TITLE
ME = "ha@example.com"
SOMEONE = "other@example.com"
H1 = "DEL-AID-01"
H2 = "BAN-ALP-01"


class FakeFrappe:
	PermissionError = frappe.PermissionError
	ValidationError = frappe.ValidationError

	def __init__(self, user, roles):
		self.session = SimpleNamespace(user=user)
		self._roles = list(roles)

	def get_roles(self, user=None):
		return list(self._roles)

	def throw(self, message, exc=None):
		raise (exc or frappe.ValidationError)(message)


class FakeDoc:
	"""Just enough of a Frappe document for the guards."""

	def __init__(self, before=None, **values):
		self._values = values
		self._before = before

	def get(self, key, default=None):
		return self._values.get(key, default)

	def get_doc_before_save(self):
		return self._before


def _scope_repo(hospitals):
	"""A scope repo stub that reports the given hospitals from profiles."""
	repo = mock.Mock()
	repo.hospitals_from_profiles.return_value = list(hospitals)
	repo.hospitals_from_facility_contacts.return_value = []
	return repo

# --------------------------------------------------------------- pure rules


class ExemptionTest(unittest.TestCase):
	def test_administrator_is_exempt(self):
		self.assertTrue(selflink.is_exempt("Administrator", []))

	def test_system_manager_is_exempt(self):
		self.assertTrue(selflink.is_exempt(ME, ["System Manager"]))

	def test_hospital_admin_is_not_exempt(self):
		self.assertFalse(selflink.is_exempt(ME, ["Hospital Admin"]))

	def test_pmo_is_not_exempt(self):
		"""PMO can write both doctypes, so it is exactly who this is for."""
		self.assertFalse(selflink.is_exempt(ME, ["PMO"]))

	def test_sales_user_is_not_exempt(self):
		self.assertFalse(selflink.is_exempt(ME, ["Sales User"]))


class IdentityTest(unittest.TestCase):
	def test_case_and_space_are_ignored(self):
		self.assertTrue(selflink.same_identity("  HA@Example.com ", "ha@example.com"))

	def test_different_people_are_different(self):
		self.assertFalse(selflink.same_identity(ME, SOMEONE))

	def test_missing_values_never_match(self):
		self.assertFalse(selflink.same_identity(None, None))
		self.assertFalse(selflink.same_identity("", ""))


class ProfileRuleTest(unittest.TestCase):
	def test_linking_yourself_is_a_self_link(self):
		self.assertTrue(selflink.profile_is_self_link(ME, ME, H1))

	def test_case_does_not_evade_it(self):
		self.assertTrue(selflink.profile_is_self_link(ME, "HA@EXAMPLE.COM", H1))

	def test_linking_somebody_else_is_not(self):
		self.assertFalse(selflink.profile_is_self_link(ME, SOMEONE, H1))

	def test_naming_yourself_with_no_hospital_grants_nothing(self):
		self.assertFalse(selflink.profile_is_self_link(ME, ME, None))
		self.assertFalse(selflink.profile_is_self_link(ME, ME, "   "))

	def test_a_new_self_link_is_new(self):
		self.assertTrue(selflink.profile_link_is_new(ME, ME, H1))

	def test_an_unrelated_edit_to_an_existing_link_is_allowed(self):
		self.assertFalse(
			selflink.profile_link_is_new(ME, ME, H1, previous_user=ME, previous_customer=H1)
		)

	def test_moving_your_own_link_to_another_hospital_is_new(self):
		self.assertTrue(
			selflink.profile_link_is_new(ME, ME, H2, previous_user=ME, previous_customer=H1)
		)

	def test_taking_over_somebody_elses_profile_is_new(self):
		self.assertTrue(
			selflink.profile_link_is_new(
				ME, ME, H1, previous_user=SOMEONE, previous_customer=H1
			)
		)

	def test_adding_a_hospital_to_your_own_unlinked_profile_is_new(self):
		self.assertTrue(
			selflink.profile_link_is_new(ME, ME, H1, previous_user=ME, previous_customer=None)
		)


class FacilityRuleTest(unittest.TestCase):
	def rows(self, *emails, title=TITLE):
		return [{"title": title, "email": e} for e in emails]

	def test_adding_yourself_is_caught(self):
		self.assertTrue(
			selflink.facility_adds_self_contact(ME, self.rows(ME), [], TITLE)
		)

	def test_case_does_not_evade_it(self):
		self.assertTrue(
			selflink.facility_adds_self_contact(ME, self.rows("HA@Example.COM"), [], TITLE)
		)

	def test_being_there_already_is_not_adding(self):
		self.assertFalse(
			selflink.facility_adds_self_contact(ME, self.rows(ME), self.rows(ME), TITLE)
		)

	def test_editing_another_contact_on_a_facility_you_are_on_is_allowed(self):
		self.assertFalse(
			selflink.facility_adds_self_contact(
				ME, self.rows(ME, SOMEONE), self.rows(ME), TITLE
			)
		)

	def test_adding_somebody_else_is_allowed(self):
		self.assertFalse(
			selflink.facility_adds_self_contact(ME, self.rows(SOMEONE), [], TITLE)
		)

	def test_a_row_with_a_different_title_does_not_count(self):
		"""Only the administration-contact row grants scope."""
		other = [{"title": "Name of the Billing Contact", "email": ME}]
		self.assertFalse(selflink.facility_adds_self_contact(ME, other, [], TITLE))

	def test_no_rows_is_fine(self):
		self.assertFalse(selflink.facility_adds_self_contact(ME, None, None, TITLE))


# ------------------------------------------------------------ the two hooks


class ProfileGuardTest(unittest.TestCase):
	"""The self-link rule on its own.

	The caller is given both hospitals so the separate out-of-scope rule never
	fires here; that one has its own class below.
	"""

	def _run(self, user, roles, doc):
		with mock.patch.object(guard, "frappe", FakeFrappe(user, roles)):
			with mock.patch.object(guard, "scope_repo", _scope_repo([H1, H2])):
				guard.guard_profile(doc)

	def test_a_hospital_admin_cannot_link_itself(self):
		with self.assertRaises(frappe.PermissionError):
			self._run(ME, ["Hospital Admin"], FakeDoc(user=ME, customer=H1))

	def test_a_doctor_cannot_link_itself(self):
		with self.assertRaises(frappe.PermissionError):
			self._run(ME, ["Doctor"], FakeDoc(user=ME, customer=H1))

	def test_a_system_manager_can(self):
		self._run(ME, ["System Manager"], FakeDoc(user=ME, customer=H1))

	def test_administrator_can(self):
		self._run("Administrator", [], FakeDoc(user="Administrator", customer=H1))

	def test_linking_somebody_else_is_allowed(self):
		self._run(ME, ["Hospital Admin"], FakeDoc(user=SOMEONE, customer=H1))

	def test_an_unrelated_edit_still_works(self):
		before = FakeDoc(user=ME, customer=H1)
		self._run(ME, ["Hospital Admin"], FakeDoc(user=ME, customer=H1, before=before))

	def test_moving_your_link_to_another_hospital_is_refused(self):
		before = FakeDoc(user=ME, customer=H1)
		with self.assertRaises(frappe.PermissionError):
			self._run(ME, ["Hospital Admin"], FakeDoc(user=ME, customer=H2, before=before))


class FacilityGuardTest(unittest.TestCase):
	def _doc(self, emails, before_emails=None):
		before = (
			FakeDoc(detail=[{"title": TITLE, "email": e} for e in before_emails])
			if before_emails is not None
			else None
		)
		return FakeDoc(detail=[{"title": TITLE, "email": e} for e in emails], before=before)

	def _run(self, user, roles, doc):
		with mock.patch.object(guard, "frappe", FakeFrappe(user, roles)):
			guard.guard_facility(doc)

	def test_a_sales_user_cannot_add_itself(self):
		with self.assertRaises(frappe.PermissionError):
			self._run(ME, ["Sales User"], self._doc([ME]))

	def test_a_pmo_cannot_add_itself(self):
		with self.assertRaises(frappe.PermissionError):
			self._run(ME, ["PMO"], self._doc([ME]))

	def test_a_system_manager_can(self):
		self._run(ME, ["System Manager"], self._doc([ME]))

	def test_adding_somebody_else_is_allowed(self):
		self._run(ME, ["Sales User"], self._doc([SOMEONE]))

	def test_editing_a_facility_you_are_already_on_is_allowed(self):
		self._run(ME, ["Sales User"], self._doc([ME, SOMEONE], before_emails=[ME]))

	def test_a_facility_with_no_contacts_is_fine(self):
		self._run(ME, ["Sales User"], self._doc([]))


# ------------------------------------------------- scope: submitted only


class SubmittedOnlyTest(unittest.TestCase):
	"""A draft is not a decision, and a cancelled record is a reversed one."""

	def test_the_profile_lookup_asks_for_submitted(self):
		with mock.patch.object(scope_repo, "frappe") as fake:
			fake.get_all.return_value = []
			scope_repo.hospitals_from_profiles(ME)
		filters = fake.get_all.call_args.kwargs["filters"]
		self.assertEqual(filters["docstatus"], 1)

	def test_the_facility_lookup_asks_for_submitted(self):
		with mock.patch.object(scope_repo, "frappe") as fake:
			fake.db.sql.return_value = []
			scope_repo.hospitals_from_facility_contacts(ME)
		sql = fake.db.sql.call_args.args[0]
		params = fake.db.sql.call_args.args[1]
		self.assertIn("hf.docstatus = %(submitted)s", sql)
		self.assertEqual(params["submitted"], 1)
		self.assertNotIn("docstatus != 2", sql)


class LookupFailsClosedTest(unittest.TestCase):
	"""A lookup that breaks must mean 'no hospitals', never 'no restriction'."""

	def test_a_broken_profile_lookup_returns_nothing(self):
		with mock.patch.object(scope_repo, "frappe") as fake:
			fake.get_all.side_effect = RuntimeError("db gone")
			fake.session.user = ME
			self.assertEqual(scope_repo.hospitals_from_profiles(ME), [])
			self.assertTrue(fake.log_error.called, "the real error must be logged")

	def test_a_broken_facility_lookup_returns_nothing(self):
		with mock.patch.object(scope_repo, "frappe") as fake:
			fake.db.sql.side_effect = RuntimeError("db gone")
			fake.session.user = ME
			self.assertEqual(scope_repo.hospitals_from_facility_contacts(ME), [])
			self.assertTrue(fake.log_error.called)

	def test_a_failure_to_log_does_not_break_the_request(self):
		with mock.patch.object(scope_repo, "frappe") as fake:
			fake.get_all.side_effect = RuntimeError("db gone")
			fake.log_error.side_effect = RuntimeError("log gone too")
			fake.session.user = ME
			self.assertEqual(scope_repo.hospitals_from_profiles(ME), [])


# ------------------------------------------------- create_hospital gating


def _patch_scope(user, roles, profiles=()):
	scope_repo_mock = mock.Mock()
	scope_repo_mock.hospitals_from_profiles.return_value = list(profiles)
	scope_repo_mock.hospitals_from_facility_contacts.return_value = []
	return [
		mock.patch.object(scope_service, "frappe", FakeFrappe(user, roles)),
		mock.patch.object(scope_service, "scope_repo", scope_repo_mock),
		mock.patch.object(scope_service, "directory_repo", mock.Mock()),
		mock.patch.object(dashboard, "frappe", FakeFrappe(user, roles)),
	]


class CreateHospitalGateTest(unittest.TestCase):
	VALID = {"customer_name": "Example Hospital", "custom_hospital_type": "Domestic"}

	def _enter(self, user, roles, profiles=()):
		self.directory_repo = mock.Mock()
		self.directory_repo.existing_hospital_names.return_value = {}
		self.directory_repo.list_hospitals.return_value = []
		self.directory_repo.create_hospital.return_value = {
			"name": "H-1",
			"customer_name": "Example Hospital",
		}
		patches = _patch_scope(user, roles, profiles) + [
			mock.patch.object(dashboard, "directory_repo", self.directory_repo),
			mock.patch.object(dashboard, "patients_repo", mock.Mock()),
		]
		for p in patches:
			p.start()
		self.addCleanup(lambda: [p.stop() for p in patches])

	def test_system_manager_may_create(self):
		self._enter("sm@example.com", ["System Manager"])
		out = dashboard.create_hospital(dict(self.VALID))
		self.assertEqual(out["id"], "H-1")

	def test_administrator_may_create(self):
		self._enter("Administrator", [])
		dashboard.create_hospital(dict(self.VALID))
		self.directory_repo.create_hospital.assert_called_once()

	def test_hospital_admin_is_refused(self):
		self._enter(ME, ["Hospital Admin"], profiles=[H1])
		with self.assertRaises(frappe.PermissionError):
			dashboard.create_hospital(dict(self.VALID))
		self.directory_repo.create_hospital.assert_not_called()

	def test_an_unlinked_hospital_admin_is_refused(self):
		"""The live case: create on Customer came from an unrelated role."""
		self._enter(ME, ["Hospital Admin", "Sales User", "Store Head"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.create_hospital(dict(self.VALID))
		self.directory_repo.create_hospital.assert_not_called()

	def test_pmo_is_refused(self):
		self._enter(ME, ["PMO", "Hospital Admin"], profiles=[H1])
		with self.assertRaises(frappe.PermissionError):
			dashboard.create_hospital(dict(self.VALID))

	def test_sales_user_is_refused_by_scope_before_anything_else(self):
		self._enter(ME, ["Sales User"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.create_hospital(dict(self.VALID))

	def test_the_permission_check_runs_before_validation(self):
		"""A refused caller must not learn that a hospital name is taken."""
		self._enter(ME, ["Hospital Admin"], profiles=[H1])
		self.directory_repo.existing_hospital_names.return_value = {
			"example hospital": "EXISTING-1"
		}
		with self.assertRaises(frappe.PermissionError):
			dashboard.create_hospital(dict(self.VALID))
		self.directory_repo.existing_hospital_names.assert_not_called()

	def test_a_rubbish_payload_from_an_admin_is_still_rejected(self):
		self._enter("sm@example.com", ["System Manager"])
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital({"customer_name": ""})

	def test_can_create_is_true_for_a_system_manager(self):
		self._enter("sm@example.com", ["System Manager"])
		self.assertTrue(dashboard.list_hospitals()["can_create"])

	def test_can_create_is_false_for_a_hospital_admin(self):
		self._enter(ME, ["Hospital Admin"], profiles=[H1])
		self.assertFalse(dashboard.list_hospitals()["can_create"])

	def test_can_create_is_false_for_pmo(self):
		"""can_create and the endpoint must agree; both say no."""
		self._enter(ME, ["PMO", "Hospital Admin"], profiles=[H1])
		self.assertFalse(dashboard.list_hospitals()["can_create"])


class GuestTest(unittest.TestCase):
	"""A guest has no CellOS scope at all, so every entry point refuses."""

	def _enter(self):
		patches = _patch_scope("Guest", ["Guest"]) + [
			mock.patch.object(dashboard, "directory_repo", mock.Mock()),
			mock.patch.object(dashboard, "patients_repo", mock.Mock()),
		]
		for p in patches:
			p.start()
		self.addCleanup(lambda: [p.stop() for p in patches])

	def test_guest_cannot_list_hospitals(self):
		self._enter()
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_hospitals()

	def test_guest_cannot_read_metrics(self):
		self._enter()
		with self.assertRaises(frappe.PermissionError):
			dashboard.hospital_metrics(H1)

	def test_guest_cannot_create_a_hospital(self):
		self._enter()
		with self.assertRaises(frappe.PermissionError):
			dashboard.create_hospital(
				{"customer_name": "X", "custom_hospital_type": "Domestic"}
			)

	def test_guest_is_not_exempt_from_the_self_link_guard(self):
		self.assertFalse(selflink.is_exempt("Guest", ["Guest"]))



# ------------------------------------------- the four gaps, closed


class SubmitIsItsOwnGrantTest(unittest.TestCase):
	"""(a) Submitting a draft that links you, however it got there.

	Under docstatus=1 scoping the submit is the moment access is granted, and
	at that moment nothing about the document has changed - so a before/after
	comparison waves it through. It is checked on its own.
	"""

	def _run(self, user, roles, doc, method, hospitals=()):
		"""The caller's hospitals are a parameter: hard-coding an empty scope
		here shadowed whatever the test had set up, so every case tripped the
		out-of-scope rule instead of the one under test."""
		with mock.patch.object(guard, "frappe", FakeFrappe(user, roles)):
			with mock.patch.object(guard, "scope_repo", _scope_repo(hospitals)):
				guard.guard_profile(doc, method)

	def test_submitting_a_draft_someone_else_created_is_refused(self):
		"""The document is unchanged by this save; it is still a grant."""
		before = FakeDoc(user=ME, customer=H1)
		doc = FakeDoc(user=ME, customer=H1, before=before)
		with self.assertRaises(frappe.PermissionError):
			self._run(ME, ["Hospital Admin"], doc, "before_submit", hospitals=[H1])

	def test_the_same_save_is_allowed_outside_submit(self):
		"""Editing an existing link's other fields must keep working."""
		before = FakeDoc(user=ME, customer=H1)
		doc = FakeDoc(user=ME, customer=H1, before=before)
		self._run(ME, ["Hospital Admin"], doc, "validate", hospitals=[H1])

	def test_submitting_somebody_elses_link_is_allowed(self):
		before = FakeDoc(user=SOMEONE, customer=H1)
		doc = FakeDoc(user=SOMEONE, customer=H1, before=before)
		self._run(ME, ["Hospital Admin"], doc, "before_submit", hospitals=[H1])

	def test_a_system_manager_may_submit_its_own(self):
		before = FakeDoc(user=ME, customer=H1)
		doc = FakeDoc(user=ME, customer=H1, before=before)
		self._run(ME, ["System Manager"], doc, "before_submit")


class MovingAnExistingLinkTest(unittest.TestCase):
	"""(b) Changing the hospital on a record that already names you."""

	def test_changing_customer_on_your_own_profile_is_refused(self):
		before = FakeDoc(user=ME, customer=H1)
		doc = FakeDoc(user=ME, customer=H2, before=before)
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, ["Hospital Admin"])):
			with mock.patch.object(guard, "scope_repo", _scope_repo([H1, H2])):
				with self.assertRaises(frappe.PermissionError):
					guard.guard_profile(doc, "validate")

	def test_moving_a_facility_that_names_you_is_refused(self):
		"""The contact rows do not change; the grant moves with the parent."""
		rows = [{"title": TITLE, "email": ME}]
		before = FakeDoc(detail=rows, hospital_name=H1)
		doc = FakeDoc(detail=rows, hospital_name=H2, before=before)
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, ["Sales User"])):
			with self.assertRaises(frappe.PermissionError):
				guard.guard_facility(doc, "validate")

	def test_moving_a_facility_that_names_somebody_else_is_allowed(self):
		rows = [{"title": TITLE, "email": SOMEONE}]
		before = FakeDoc(detail=rows, hospital_name=H1)
		doc = FakeDoc(detail=rows, hospital_name=H2, before=before)
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, ["Sales User"])):
			guard.guard_facility(doc, "validate")

	def test_editing_a_facility_without_moving_it_is_allowed(self):
		rows = [{"title": TITLE, "email": ME}]
		before = FakeDoc(detail=rows, hospital_name=H1)
		doc = FakeDoc(detail=rows, hospital_name=H1, before=before)
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, ["Sales User"])):
			guard.guard_facility(doc, "validate")


class RetitlingARowTest(unittest.TestCase):
	"""(c) Promoting a row that already carries your email."""

	def test_retitling_your_own_row_to_the_admin_title_is_refused(self):
		before = FakeDoc(detail=[{"title": "Name of the Billing Contact", "email": ME}])
		doc = FakeDoc(detail=[{"title": TITLE, "email": ME}], before=before)
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, ["Sales User"])):
			with self.assertRaises(frappe.PermissionError):
				guard.guard_facility(doc, "validate")

	def test_retitling_somebody_elses_row_is_allowed(self):
		before = FakeDoc(detail=[{"title": "Name of the Billing Contact", "email": SOMEONE}])
		doc = FakeDoc(detail=[{"title": TITLE, "email": SOMEONE}], before=before)
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, ["Sales User"])):
			guard.guard_facility(doc, "validate")


class CaseAndSpacingTest(unittest.TestCase):
	"""(d) The same person, typed differently."""

	VARIANTS = ("  ha@example.com", "HA@EXAMPLE.COM", "Ha@Example.Com  ", " hA@eXaMpLe.CoM ")

	def test_a_profile_self_link_survives_every_variant(self):
		for spelling in self.VARIANTS:
			with self.subTest(spelling=spelling):
				self.assertTrue(selflink.profile_is_self_link(ME, spelling, H1))

	def test_a_facility_self_contact_survives_every_variant(self):
		for spelling in self.VARIANTS:
			with self.subTest(spelling=spelling):
				self.assertTrue(
					selflink.facility_adds_self_contact(
						ME, [{"title": TITLE, "email": spelling}], [], TITLE
					)
				)

	def test_the_title_match_is_also_tolerant(self):
		rows = [{"title": "  name of the administration point of contact ", "email": ME}]
		self.assertTrue(selflink.facility_adds_self_contact(ME, rows, [], TITLE))

	def test_the_guard_refuses_a_variant_spelling(self):
		doc = FakeDoc(user="  HA@Example.com ", customer=H1)
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, ["Hospital Admin"])):
			with mock.patch.object(guard, "scope_repo", _scope_repo([H1])):
				with self.assertRaises(frappe.PermissionError):
					guard.guard_profile(doc, "validate")


class LinkingOthersIsBoundedByYourScopeTest(unittest.TestCase):
	"""A Hospital Admin may link other people, but only to their own hospitals."""

	def _run(self, roles, scope_hospitals, target, method="validate"):
		doc = FakeDoc(user=SOMEONE, customer=target)
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, roles)):
			with mock.patch.object(guard, "scope_repo", _scope_repo(scope_hospitals)):
				guard.guard_profile(doc, method)

	def test_linking_someone_to_your_own_hospital_is_allowed(self):
		self._run(["Hospital Admin"], [H1], H1)

	def test_linking_someone_to_another_hospital_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self._run(["Hospital Admin"], [H1], H2)

	def test_an_unlinked_hospital_admin_can_link_nobody(self):
		with self.assertRaises(frappe.PermissionError):
			self._run(["Hospital Admin"], [], H1)

	def test_a_doctor_is_held_to_the_same_rule(self):
		with self.assertRaises(frappe.PermissionError):
			self._run(["Doctor"], [H1], H2)

	def test_a_system_manager_is_not_held_to_it(self):
		self._run(["System Manager"], [], H2)

	def test_pmo_is_left_alone_pending_a_business_decision(self):
		"""Open question, deliberately not decided here."""
		self._run(["PMO"], [], H2)

	def test_a_sales_user_is_left_alone_pending_a_business_decision(self):
		self._run(["Sales User"], [], H2)

	def test_the_scope_rule_is_checked_after_the_self_link_rule(self):
		"""A self-link to your OWN hospital is still a self-link."""
		doc = FakeDoc(user=ME, customer=H1)
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, ["Hospital Admin"])):
			with mock.patch.object(guard, "scope_repo", _scope_repo([H1])):
				with self.assertRaises(frappe.PermissionError):
					guard.guard_profile(doc, "validate")


class ScopeHelperTest(unittest.TestCase):
	"""The guard must not crash on an account the dashboard refuses."""

	def test_an_unscoped_account_resolves_without_raising(self):
		with mock.patch.object(guard, "frappe", FakeFrappe(ME, ["Sales User"])):
			with mock.patch.object(guard, "scope_repo", _scope_repo([])):
				level, hospitals = guard._caller_scope(ME, ["Sales User"])
		self.assertEqual(level, "none")
		self.assertEqual(hospitals, [])

	def test_a_hospital_admin_merges_both_lookups(self):
		repo = mock.Mock()
		repo.hospitals_from_profiles.return_value = [H1]
		repo.hospitals_from_facility_contacts.return_value = [H2, H1]
		with mock.patch.object(guard, "scope_repo", repo):
			level, hospitals = guard._caller_scope(ME, ["Hospital Admin"])
		self.assertEqual(level, "hospital_admin")
		self.assertEqual(sorted(hospitals), sorted([H1, H2]))

	def test_a_doctor_uses_profiles_only(self):
		repo = mock.Mock()
		repo.hospitals_from_profiles.return_value = [H1]
		repo.hospitals_from_facility_contacts.return_value = [H2]
		with mock.patch.object(guard, "scope_repo", repo):
			_, hospitals = guard._caller_scope(ME, ["Doctor"])
		self.assertEqual(hospitals, [H1])
		repo.hospitals_from_facility_contacts.assert_not_called()


if __name__ == "__main__":
	unittest.main()
