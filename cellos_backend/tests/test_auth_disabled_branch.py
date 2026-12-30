"""Which branch of `authenticate()` each credential combination reaches.

The property under test: a disabled account whose password is wrong must be
indistinguishable from an address that does not exist. If it were not, the
sign-in form would confirm that an address is registered to anyone willing to
type a wrong password at it.

`frappe/auth.py:243-274` decides this in three ordered steps:

    255  user = User.find_by_credentials(user, pwd)
    258  if not user:                  -> fail("Invalid login credentials")  # unknown
    268  if not user.is_authenticated: -> fail("Invalid login credentials")  # wrong pwd
    272  elif not user.enabled:        -> fail("User disabled or missing")   # disabled

Lines 258 and 268 send the same literal; 272 is the only one that names the
account state, and it is an `elif`, so a wrong password short-circuits past it.

This asserts the determinant - what `find_by_credentials` returns - rather than
driving `authenticate()` itself, because `fail()` writes an Authentication Log
and calls `frappe.db.commit()` (auth.py:310-316), which would both touch a live
site and break this case's rollback. The mapping from each branch to the
response the Vue app sees is covered in
`fastapi_service/tests/test_auth_disabled_combination.py`.
"""

import frappe
from frappe.core.doctype.user.user import User
from frappe.tests.utils import FrappeTestCase
from frappe.utils.password import update_password

from cellos_backend.tests.test_auth import DISABLED_USER, UNKNOWN_USER, make_user

#: Only ever set on a tst- account created by `make_user`, which force-deletes
#: anything that is not plainly disposable.
KNOWN_PASSWORD = "tst-Disabled-Branch-9f2a"
WRONG_PASSWORD = "not-" + KNOWN_PASSWORD


class TestDisabledAccountIsIndistinguishable(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Disabled, with a password we know, so "wrong password" and "right
		# password" can be told apart deliberately rather than by accident.
		make_user(DISABLED_USER, enabled=False)
		update_password(DISABLED_USER, KNOWN_PASSWORD)
		# UNKNOWN_USER is never created. That is the whole point of it.
		if frappe.db.exists("User", UNKNOWN_USER):
			raise AssertionError(
				"%s exists; it must be absent for this comparison to mean anything"
				% UNKNOWN_USER
			)

	def test_an_unknown_address_is_not_found_at_all(self):
		"""Reaches auth.py:258 - the generic message."""
		self.assertFalse(User.find_by_credentials(UNKNOWN_USER, WRONG_PASSWORD))

	def test_a_disabled_account_with_a_wrong_password_fails_on_the_password(self):
		"""Reaches auth.py:268 - the same generic message, not the disabled one.

		`find_by_credentials` returns disabled users too (user.py:743-748), so
		the account is found; what matters is that `is_authenticated` is False,
		because that makes line 268 fire and leaves the `enabled` test on 272
		unreached.
		"""
		found = User.find_by_credentials(DISABLED_USER, WRONG_PASSWORD)

		self.assertTrue(found, "a disabled account is still found by credentials")
		self.assertFalse(
			found["is_authenticated"],
			"a wrong password must fail on the password, before the enabled check",
		)

	def test_the_disabled_state_is_only_reachable_once_the_password_verified(self):
		"""Reaches auth.py:272 - the only branch that names the account state."""
		found = User.find_by_credentials(DISABLED_USER, KNOWN_PASSWORD)

		self.assertTrue(found)
		self.assertTrue(found["is_authenticated"], "the password given here is the right one")
		self.assertFalse(found["enabled"], "and the account is switched off")

	def test_a_wrong_password_never_exposes_the_enabled_flag(self):
		"""The two guessable cases must be indistinguishable to the caller.

		An unknown address yields nothing; a disabled one yields a record that
		has already failed on the password. Neither carries a usable signal, and
		both land on the same literal one line apart.
		"""
		unknown = User.find_by_credentials(UNKNOWN_USER, WRONG_PASSWORD)
		disabled = User.find_by_credentials(DISABLED_USER, WRONG_PASSWORD)

		self.assertFalse(unknown)
		self.assertFalse(disabled["is_authenticated"])
