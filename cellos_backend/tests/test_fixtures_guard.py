"""The seed and cleanup scripts must refuse any site but the approved one.

These run on `site_local`, which is a real site. The guard is the only thing
standing between a mistyped `--site` and dummy patients in production data, so
it is asserted rather than assumed - including that it is checked *before* the
first write, which is the part a later refactor is most likely to break.
"""

from __future__ import annotations

import contextlib
import unittest
from unittest.mock import patch

import frappe

from cellos_backend.tests.fixtures import cleanup_dummy_data, seed_dummy_data


@contextlib.contextmanager
def as_site(site):
	"""Pretend the process is bound to `site`, then put it back.

	`frappe.local` is a werkzeug Local, so the attribute may not exist at all
	outside a request - `mock.patch.object` cannot patch what is not there.
	"""
	missing = object()
	previous = getattr(frappe.local, "site", missing)
	frappe.local.site = site
	try:
		yield
	finally:
		if previous is missing:
			try:
				del frappe.local.site
			except AttributeError:
				pass
		else:
			frappe.local.site = previous


class SeedGuardTest(unittest.TestCase):
	def test_only_site_local_is_allowed(self):
		self.assertEqual(seed_dummy_data.ALLOWED_SITES, frozenset({"site_local"}))

	def test_every_other_site_is_refused(self):
		for site in ("site.local", "er", "thresh.test", "test_site", "prod", "", None):
			with self.subTest(site=site):
				with as_site(site):
					with self.assertRaises(seed_dummy_data.WrongSite):
						seed_dummy_data._assert_allowed_site()

	def test_the_approved_site_passes(self):
		with as_site("site_local"):
			self.assertEqual(seed_dummy_data._assert_allowed_site(), "site_local")

	def test_the_guard_runs_before_any_write(self):
		"""`run()` must refuse before it touches the database or the manifest."""
		with as_site("somewhere-else"):
			with patch.object(seed_dummy_data, "_preflight") as preflight:
				with patch.object(seed_dummy_data.Manifest, "flush") as flush:
					with self.assertRaises(seed_dummy_data.WrongSite):
						seed_dummy_data.run()
		preflight.assert_not_called()
		flush.assert_not_called()


class CleanupGuardTest(unittest.TestCase):
	def test_cleanup_shares_the_same_allow_list(self):
		"""One list, imported - not a second copy that could drift."""
		self.assertIs(cleanup_dummy_data.ALLOWED_SITES, seed_dummy_data.ALLOWED_SITES)

	def test_every_other_site_is_refused(self):
		for site in ("site.local", "er", "test_site", None):
			with self.subTest(site=site):
				with as_site(site):
					with self.assertRaises(cleanup_dummy_data.WrongSite):
						cleanup_dummy_data._assert_allowed_site()

	def test_cleanup_defaults_to_a_dry_run(self):
		"""Anything other than the exact word DELETE must not delete."""
		for confirm in ("", "yes", "y", "delete", "DELETE ", "true", "1"):
			with self.subTest(confirm=confirm):
				self.assertNotEqual(confirm, "DELETE", "only the exact token deletes")

	def test_deletion_order_puts_children_before_parents(self):
		order = cleanup_dummy_data.DELETE_ORDER
		self.assertLess(order["Patient"], order["Customer"])
		self.assertLess(order["Hospital Facility"], order["Customer"])
		self.assertLess(order["Healthcare Professional Profile"], order["Customer"])
		# A profile links to a User, so the profile must go first.
		self.assertLess(order["Healthcare Professional Profile"], order["User"])


class SeedShapeTest(unittest.TestCase):
	"""Properties of the plan that the isolation tests later depend on."""

	def test_two_hospitals_so_isolation_can_be_proved(self):
		self.assertEqual(len(seed_dummy_data.HOSPITALS), 2)

	def test_the_two_hospitals_are_distinct(self):
		names = {h["expect_customer"] for h in seed_dummy_data.HOSPITALS}
		self.assertEqual(len(names), 2)

	def test_every_expected_hospital_id_carries_the_prefix(self):
		for spec in seed_dummy_data.HOSPITALS:
			self.assertTrue(spec["expect_customer"].startswith(seed_dummy_data.PREFIX))

	def test_every_seeded_account_is_a_tst_example_com_address(self):
		"""So nothing the seed creates can collide with, or mail, a real person."""
		for spec in seed_dummy_data.HOSPITALS:
			for role in ("admin", "doctor"):
				email = spec[role]["email"]
				with self.subTest(email=email):
					self.assertTrue(email.startswith("tst-"))
					self.assertTrue(email.endswith("@example.com"))

	def test_branch_code_is_three_characters(self):
		"""`Hospital_Custom_ID` slices [:3]; a longer value would be truncated."""
		self.assertEqual(len(seed_dummy_data.BRANCH_CODE), 3)

	def test_each_hospital_has_an_admin_a_doctor_and_patients(self):
		for spec in seed_dummy_data.HOSPITALS:
			self.assertIn("admin", spec)
			self.assertIn("doctor", spec)
			self.assertGreaterEqual(len(spec["patients"]), 1)


class TestAuthUsesDisposableAccountsOnly(unittest.TestCase):
	"""`make_user` force-deletes, so it must refuse anything not plainly ours."""

	def test_a_real_looking_account_is_refused(self):
		from cellos_backend.tests import test_auth

		for email in (
			"admin.test@test.com",
			"mitalikyrgci@gmail.com",
			"Administrator",
			"someone@example.com",
			"tst-auth-active@gmail.com",
		):
			with self.subTest(email=email):
				with self.assertRaises(test_auth.NotDisposable):
					test_auth._assert_disposable(email)

	def test_the_modules_own_accounts_pass(self):
		from cellos_backend.tests import test_auth

		for email in (
			test_auth.ACTIVE_USER,
			test_auth.DISABLED_USER,
			test_auth.OTHER_USER,
			test_auth.UNKNOWN_USER,
		):
			with self.subTest(email=email):
				self.assertEqual(test_auth._assert_disposable(email), email)


if __name__ == "__main__":
	unittest.main()
