"""The third credential combination: a disabled account WITH a wrong password.

`test_auth.py` already covers an unknown account, a wrong password on a live
account, and a disabled account whose password checked out. The combination
left over is the one that could leak: if a disabled account answered
`account_disabled` even when the password was wrong, the form would confirm
that the address is registered without the guesser ever knowing a password.

It cannot, and that is structural rather than lucky. In `authenticate()`
(frappe/auth.py:243-274) the order is:

    255  user = User.find_by_credentials(user, pwd)   # returns disabled users too
    258  if not user:                 -> fail("Invalid login credentials")   # unknown
    268  if not user.is_authenticated -> fail("Invalid login credentials")   # wrong pwd
    272  elif not user.enabled        -> fail("User disabled or missing")    # disabled

A wrong password sets `is_authenticated` False, so line 268 fires and the
`enabled` test on 272 is an `elif` that never runs. Frappe therefore sends the
same 401 body it sends for an unknown address, and this service maps it the
same way.

Asserted byte for byte against the unknown-account response, so a future change
to either branch fails here rather than silently widening what the form reveals.
"""

import httpx

from tests.test_auth import LOGIN_PATH, PASSWORD, mock_credentials_rejected


def test_disabled_account_with_a_wrong_password_looks_like_an_unknown_one(client, frappe):
	# What Frappe really answers at auth.py:271 for a disabled account whose
	# password did not verify: the generic message, not the disabled one.
	mock_credentials_rejected(frappe)

	disabled = client.post(
		"/api/v1/auth/login", json={"usr": "tst-auth-disabled@example.com", "pwd": PASSWORD}
	)
	unknown = client.post(
		"/api/v1/auth/login", json={"usr": "tst-auth-nobody@example.com", "pwd": PASSWORD}
	)

	assert disabled.status_code == unknown.status_code == 401
	assert disabled.json() == unknown.json()
	assert disabled.json()["error"]["code"] == "invalid_credentials"
	assert "disabled" not in disabled.text.lower()
	assert "set-cookie" not in disabled.headers


def test_the_disabled_message_needs_the_password_to_have_verified(client, frappe):
	"""The same address, two outcomes, told apart only by the password.

	This is the property worth protecting: `account_disabled` is reachable for
	an address only once its password is right, so it cannot be used to probe.
	"""
	mock_credentials_rejected(frappe)
	wrong = client.post(
		"/api/v1/auth/login", json={"usr": "tst-auth-disabled@example.com", "pwd": "wrong-" + PASSWORD}
	)

	frappe.reset()
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(401, json={"message": "User disabled or missing"})
	)
	right = client.post(
		"/api/v1/auth/login", json={"usr": "tst-auth-disabled@example.com", "pwd": PASSWORD}
	)

	assert wrong.status_code == 401
	assert wrong.json()["error"]["code"] == "invalid_credentials"
	assert right.status_code == 403
	assert right.json()["error"]["code"] == "account_disabled"
	# Same address; only the password separates the two answers.
	assert wrong.json() != right.json()
