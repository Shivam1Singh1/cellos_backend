from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from cellos_backend.api.v1 import auth as auth_api
from cellos_backend.api.v1 import health as health_api
from cellos_backend.services import auth as auth_service

# These tests run against `site_local`, a real site with real accounts on it.
# Every account they touch therefore carries the `tst-` prefix, and `make_user`
# refuses to act on anything else - see `_assert_disposable`.
#
# `UNKNOWN_USER` is never created: its whole purpose is to be absent, which is
# what proves an unknown address and a real one get the same answer.
TST_PREFIX = "tst-"

ACTIVE_USER = "tst-auth-active@example.com"
DISABLED_USER = "tst-auth-disabled@example.com"
UNKNOWN_USER = "tst-auth-absent@example.com"
OTHER_USER = "tst-auth-other@example.com"

#: What `test_returns_identity_of_session_user` expects to be displayed. Derived
#: from the address the same way `make_user` derives it, so renaming an account
#: cannot leave the assertion stale.
ACTIVE_FULL_NAME = ACTIVE_USER.split("@")[0]


class NotDisposable(Exception):
	"""A test tried to create or delete an account it does not own."""


def _assert_disposable(email):
	"""Refuse any account that is not plainly ours to destroy.

	`make_user` force-deletes before inserting, so a typo in a constant would
	otherwise be enough to delete a real person's account on a live site. The
	class cleanup would roll it back, but a force delete of a User is not
	something to leave to a rollback: it cascades through linked documents, and
	"we would have restored it" is not a safety property worth relying on.
	"""
	if not email.startswith(TST_PREFIX) or not email.endswith("@example.com"):
		raise NotDisposable(
			"test_auth will only create or delete %s*@example.com accounts; "
			"%r is not one. These tests run on site_local." % (TST_PREFIX, email)
		)
	return email


def make_user(email, enabled=True):
	"""A disposable System Manager account, with no welcome mail."""
	_assert_disposable(email)

	# Belt and braces: no test in this module should ever send mail, whatever
	# a document event decides to queue.
	frappe.flags.mute_emails = True

	if frappe.db.exists("User", email):
		frappe.delete_doc("User", email, force=True, ignore_permissions=True)

	doc = frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": email.split("@")[0],
			"send_welcome_email": 0,
			"roles": [{"role": "System Manager"}],
		}
	)
	doc.flags.no_welcome_mail = True
	doc.flags.ignore_welcome_mail = True
	doc.insert(ignore_permissions=True)

	if not enabled:
		doc.db_set("enabled", 0)

	return doc


class TestHealth(FrappeTestCase):
	def test_ping_is_reachable_by_guest(self):
		frappe.set_user("Guest")
		self.assertEqual(health_api.ping(), {"ok": True, "data": {"status": "ok"}})
		frappe.set_user("Administrator")

	def test_only_health_and_forgot_password_allow_guest(self):
		self.assertIn(health_api.ping, frappe.guest_methods)
		self.assertIn(auth_api.forgot_password, frappe.guest_methods)
		self.assertNotIn(auth_api.session, frappe.guest_methods)
		self.assertIn(auth_api.session, frappe.whitelisted)

	def test_http_methods_are_pinned(self):
		methods = frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(methods.get(auth_api.session), ["GET"])
		self.assertEqual(methods.get(auth_api.forgot_password), ["POST"])
		self.assertEqual(methods.get(health_api.ping), ["GET"])


class TestSession(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_user(ACTIVE_USER)
		make_user(OTHER_USER)

	def setUp(self):
		frappe.local.response = frappe._dict()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_guest_gets_uniform_401(self):
		frappe.set_user("Guest")
		result = auth_api.session()
		self.assertEqual(
			result,
			{"ok": False, "error": {"code": "not_authenticated", "message": "Authentication required."}},
		)
		self.assertEqual(frappe.local.response["http_status_code"], 401)

	def test_returns_identity_of_session_user(self):
		frappe.set_user(ACTIVE_USER)
		result = auth_api.session()
		self.assertTrue(result["ok"])
		data = result["data"]
		self.assertEqual(data["user"], ACTIVE_USER)
		self.assertEqual(data["full_name"], ACTIVE_FULL_NAME)
		self.assertIn("System Manager", data["roles"])
		self.assertEqual(data["roles"], sorted(data["roles"]))
		self.assertTrue(data["csrf_token"])

	def test_ignores_user_supplied_by_caller(self):
		frappe.set_user(ACTIVE_USER)
		frappe.form_dict.user = OTHER_USER
		frappe.form_dict.sid = "forged"
		try:
			result = auth_api.session()
		finally:
			frappe.form_dict.pop("user", None)
			frappe.form_dict.pop("sid", None)
		self.assertEqual(result["data"]["user"], ACTIVE_USER)

	def test_session_rejects_unexpected_parameters(self):
		frappe.set_user(ACTIVE_USER)
		result = auth_api.session(user=OTHER_USER)
		self.assertEqual(
			result,
			{"ok": False, "error": {"code": "invalid_request", "message": "Unexpected parameters."}},
		)
		self.assertEqual(frappe.local.response["http_status_code"], 400)


class TestForgotPassword(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_user(ACTIVE_USER)
		make_user(DISABLED_USER, enabled=False)

	def setUp(self):
		frappe.set_user("Guest")
		frappe.local.response = frappe._dict()

	def tearDown(self):
		frappe.set_user("Administrator")

	def expected(self):
		return {"ok": True, "data": {"message": auth_service.UNIFORM_RESET_MESSAGE}}

	def test_response_is_identical_for_every_account_state(self):
		with patch.object(auth_service, "send_reset_instructions") as sender:
			responses = [
				auth_api.forgot_password(user=ACTIVE_USER),
				auth_api.forgot_password(user=UNKNOWN_USER),
				auth_api.forgot_password(user=DISABLED_USER),
				auth_api.forgot_password(user="Administrator"),
				auth_api.forgot_password(user=""),
				auth_api.forgot_password(),
			]

		for response in responses:
			self.assertEqual(response, self.expected())

		self.assertEqual(len(set(frappe.as_json(r) for r in responses)), 1)
		self.assertIsNone(frappe.local.response.get("http_status_code"))
		self.assertEqual(sender.call_count, 1)

	def test_mail_is_sent_only_for_the_enabled_account(self):
		with patch.object(auth_service, "send_reset_instructions") as sender:
			auth_api.forgot_password(user=UNKNOWN_USER)
			auth_api.forgot_password(user=DISABLED_USER)
			auth_api.forgot_password(user="Administrator")
			self.assertEqual(sender.call_count, 0)

			auth_api.forgot_password(user=ACTIVE_USER)
			self.assertEqual(sender.call_count, 1)
			self.assertEqual(sender.call_args.args[0], ACTIVE_USER)

	def test_no_email_leaves_the_process_during_tests(self):
		with patch("frappe.sendmail") as sendmail:
			with patch.object(auth_service, "send_reset_instructions"):
				auth_api.forgot_password(user=ACTIVE_USER)
			sendmail.assert_not_called()

	def test_reset_key_is_stored_only_for_the_enabled_account(self):
		with patch.object(auth_service, "send_reset_instructions"):
			auth_api.forgot_password(user=DISABLED_USER)
			self.assertFalse(frappe.db.get_value("User", DISABLED_USER, "reset_password_key"))

			auth_api.forgot_password(user=ACTIVE_USER)
			self.assertTrue(frappe.db.get_value("User", ACTIVE_USER, "reset_password_key"))

	@staticmethod
	def _clear_rate_limit(cmd, ip="198.51.100.7"):
		"""Drop the Redis counter `frappe.rate_limit` keeps for this cmd+ip."""
		frappe.cache.delete_value(f"rl:{cmd}:{ip}")

	def test_requests_are_rate_limited_per_ip(self):
		limit = frappe.get_system_settings("password_reset_limit") or 3
		cmd = "cellos_backend.api.v1.auth.forgot_password"
		frappe.form_dict.cmd = cmd
		frappe.local.request_ip = "198.51.100.7"

		# The counter lives in Redis with a one-hour window, and the class
		# rollback only covers the database - so it has to be cleared by hand,
		# both before (a previous run may have filled it) and after (so this
		# run does not fail the next one).
		#
		# `delete_value` applies `make_key` itself, so the raw key is passed.
		# Handing it an already-made key double-prefixes it and silently
		# deletes nothing, which is what made this test pass once and then fail
		# on every rerun.
		self._clear_rate_limit(cmd)

		outcomes = []
		frappe.local.request = object()
		try:
			with patch.object(auth_service, "send_reset_instructions"):
				for _unused in range(limit + 1):
					frappe.local.response = frappe._dict()
					outcomes.append(auth_api.forgot_password(user=UNKNOWN_USER))
		finally:
			del frappe.local.request
			frappe.form_dict.pop("cmd", None)
			self._clear_rate_limit(cmd)

		self.assertEqual(outcomes[0], self.expected())
		self.assertEqual(outcomes[-1]["ok"], False)
		self.assertEqual(outcomes[-1]["error"]["code"], "rate_limited")
		self.assertEqual(frappe.local.response["http_status_code"], 429)
