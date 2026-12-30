import json

import httpx

from app.integrations.frappe_client import (
	FORGOT_PASSWORD_PATH,
	LOGIN_PATH,
	LOGOUT_PATH,
	SESSION_PATH,
)
from app.core.config import get_settings
from app.core.ratelimit import limiter
from app.services.auth import UNIFORM_RESET_MESSAGE

PASSWORD = "correct-horse-battery-staple"
SESSION_PAYLOAD = {
	"message": {
		"ok": True,
		"data": {
			"user": "clinician@example.com",
			"full_name": "Test Clinician",
			"roles": ["System Manager", "Clinical Team"],
			"csrf_token": "frappe-side-token",
		},
	}
}


def mock_login_ok(frappe):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(
			200,
			json={"message": "Logged In"},
			headers={"set-cookie": "sid=session-abc123; Path=/; HttpOnly"},
		)
	)
	frappe.get(SESSION_PATH).mock(return_value=httpx.Response(200, json=SESSION_PAYLOAD))


def sign_in(client, frappe):
	mock_login_ok(frappe)
	return client.post("/api/v1/auth/login", json={"usr": "clinician@example.com", "pwd": PASSWORD})


def test_login_returns_identity_and_sets_httponly_session(client, frappe):
	response = sign_in(client, frappe)

	assert response.status_code == 200
	body = response.json()
	assert body["ok"] is True
	assert body["data"]["user"] == "clinician@example.com"
	assert body["data"]["full_name"] == "Test Clinician"
	assert body["data"]["roles"] == ["Clinical Team", "System Manager"]

	cookies = response.headers.get_list("set-cookie")
	session_cookie = next(c for c in cookies if c.startswith("cellos_session="))
	csrf_cookie = next(c for c in cookies if c.startswith("cellos_csrf="))
	assert "HttpOnly" in session_cookie
	assert "HttpOnly" not in csrf_cookie
	assert "samesite=lax" in session_cookie.lower()


def test_login_never_echoes_the_password(client, frappe):
	response = sign_in(client, frappe)
	assert PASSWORD not in response.text
	assert "session-abc123" not in response.text


def mock_credentials_rejected(frappe):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(401, json={"message": "Invalid login credentials"})
	)


def test_login_gives_one_answer_for_both_kinds_of_failure(client, frappe):
	"""An unknown account and a wrong password must be indistinguishable.

	Frappe already answers identically for both (auth.py:260 and :271). Telling
	them apart would turn the sign-in form into a way to test which addresses
	are registered, so the responses are compared byte for byte here.
	"""
	mock_credentials_rejected(frappe)

	known = client.post("/api/v1/auth/login", json={"usr": "clinician@example.com", "pwd": PASSWORD})
	unknown = client.post("/api/v1/auth/login", json={"usr": "nobody@example.com", "pwd": PASSWORD})

	assert known.status_code == unknown.status_code == 401
	assert known.json() == unknown.json()
	assert known.json()["error"]["code"] == "invalid_credentials"
	assert known.json()["error"]["message"] == "Invalid username or password."
	assert "set-cookie" not in known.headers


def test_a_failed_login_makes_no_follow_up_lookup(client, frappe):
	"""Nothing may go out that could confirm an account exists."""
	mock_credentials_rejected(frappe)

	client.post("/api/v1/auth/login", json={"usr": "nobody@example.com", "pwd": PASSWORD})

	called = [str(call.request.url) for call in frappe.calls]
	assert called == [f"http://frappe.test{LOGIN_PATH}"]


def test_failed_login_never_echoes_the_password(client, frappe):
	mock_credentials_rejected(frappe)

	response = client.post("/api/v1/auth/login", json={"usr": "clinician@example.com", "pwd": PASSWORD})

	assert PASSWORD not in response.text


def test_login_rejects_unknown_fields(client):
	response = client.post(
		"/api/v1/auth/login",
		json={"usr": "a@b.com", "pwd": PASSWORD, "role": "System Manager"},
	)
	assert response.status_code == 400
	assert response.json()["error"]["code"] == "invalid_request"


def test_login_reports_upstream_outage(client, frappe):
	frappe.post(LOGIN_PATH).mock(side_effect=httpx.ConnectError("refused"))

	response = client.post("/api/v1/auth/login", json={"usr": "a@b.com", "pwd": PASSWORD})

	assert response.status_code == 503
	assert response.json()["error"]["code"] == "upstream_unavailable"


def test_me_requires_a_session(client):
	response = client.get("/api/v1/auth/me")
	assert response.status_code == 401
	assert response.json()["error"]["code"] == "not_authenticated"


def test_me_returns_identity_for_a_live_session(client, frappe):
	login = sign_in(client, frappe)

	response = client.get("/api/v1/auth/me")

	assert response.status_code == 200
	data = response.json()["data"]
	assert data["user"] == "clinician@example.com"
	assert data["full_name"] == "Test Clinician"
	assert data["roles"] == ["Clinical Team", "System Manager"]
	assert data["csrf_token"] == login.json()["data"]["csrf_token"]


def test_me_does_not_leak_the_frappe_session_id(client, frappe):
	sign_in(client, frappe)
	response = client.get("/api/v1/auth/me")
	assert "session-abc123" not in response.text


def test_forced_reset_response_is_readable_both_ways(client, frappe):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(
			200,
			json={"message": "Password Reset", "redirect_to": "/update-password?key=xyz"},
		)
	)

	body = client.post(
		"/api/v1/auth/login", json={"usr": "stale@example.com", "pwd": PASSWORD}
	).json()

	assert body["data"]["status"] == "password_reset_required"
	assert body["message"] == "Password Reset"
	assert body["redirect_to"] == "/update-password?key=xyz"


def test_me_does_not_accept_a_caller_supplied_user(client, frappe):
	sign_in(client, frappe)

	response = client.get("/api/v1/auth/me", params={"user": "administrator@example.com"})

	assert response.status_code == 200
	assert response.json()["data"]["user"] == "clinician@example.com"


def test_me_rejects_an_expired_session(client, frappe):
	sign_in(client, frappe)
	frappe.get(SESSION_PATH).mock(return_value=httpx.Response(403, json={"exc_type": "PermissionError"}))

	response = client.get("/api/v1/auth/me")

	assert response.status_code == 401
	assert response.json()["error"]["code"] == "not_authenticated"


def test_logout_without_csrf_is_refused(client, frappe):
	sign_in(client, frappe)

	response = client.post("/api/v1/auth/logout")

	assert response.status_code == 403
	assert response.json()["error"]["code"] == "forbidden"


def test_logout_with_csrf_clears_cookies(client, frappe):
	login = sign_in(client, frappe)
	token = login.json()["data"]["csrf_token"]
	frappe.post(LOGOUT_PATH).mock(return_value=httpx.Response(200, json={"message": "Logged Out"}))

	response = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": token})

	assert response.status_code == 200
	cleared = " ".join(response.headers.get_list("set-cookie"))
	assert "cellos_session=" in cleared
	assert "cellos_csrf=" in cleared
	assert client.get("/api/v1/auth/me").status_code == 401


def test_logout_rejects_a_mismatched_csrf_token(client, frappe):
	sign_in(client, frappe)

	response = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "not-the-token"})

	assert response.status_code == 403


def test_forgot_password_is_uniform_for_every_address(client, frappe):
	frappe.post(FORGOT_PASSWORD_PATH).mock(
		return_value=httpx.Response(200, json={"message": {"ok": True, "data": {"message": UNIFORM_RESET_MESSAGE}}})
	)

	bodies = []
	for address in ["clinician@example.com", "absent@example.com", "disabled@example.com", "Administrator"]:
		# More addresses than the hourly limit allows; throttling has its own
		# test, and here it would mask the thing being checked.
		limiter.reset()
		reply = client.post("/api/v1/auth/forgot-password", json={"user": address})
		assert reply.status_code == 200
		bodies.append(reply.text)

	assert len(set(bodies)) == 1
	assert UNIFORM_RESET_MESSAGE in bodies[0]


def test_forgot_password_surfaces_rate_limiting(client, frappe):
	frappe.post(FORGOT_PASSWORD_PATH).mock(return_value=httpx.Response(429, json={}))

	response = client.post("/api/v1/auth/forgot-password", json={"user": "clinician@example.com"})

	assert response.status_code == 429
	assert response.json()["error"]["code"] == "rate_limited"


def test_login_reports_a_forced_password_reset(client, frappe):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(
			200,
			json={"message": "Password Reset", "redirect_to": "/update-password?key=abc"},
		)
	)

	response = client.post("/api/v1/auth/login", json={"usr": "stale@example.com", "pwd": PASSWORD})

	assert response.status_code == 200
	data = response.json()["data"]
	assert data["status"] == "password_reset_required"
	assert data["reset_url"] == "/update-password?key=abc"
	assert "set-cookie" not in response.headers


def test_login_prompts_for_a_second_factor_without_signing_in(client, frappe):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(200, json={"tmp_id": "t1", "verification": {"method": "OTP"}})
	)

	response = client.post("/api/v1/auth/login", json={"usr": "tfa@example.com", "pwd": PASSWORD})

	assert response.status_code == 200
	data = response.json()["data"]
	assert data["status"] == "two_factor_required"
	assert data["tmp_id"] == "t1"
	assert "OTP" in data["prompt"]
	# No session is issued until the code is accepted.
	assert "set-cookie" not in response.headers


def test_second_factor_is_forwarded_and_completes_the_sign_in(client, frappe):
	sent = {}

	def capture(request):
		sent.update(json.loads(request.content))
		return httpx.Response(
			200,
			json={"message": "Logged In"},
			headers={"set-cookie": "sid=session-abc123; Path=/; HttpOnly"},
		)

	frappe.post(LOGIN_PATH).mock(side_effect=capture)
	frappe.get(SESSION_PATH).mock(return_value=httpx.Response(200, json=SESSION_PAYLOAD))

	response = client.post(
		"/api/v1/auth/login",
		json={"usr": "tfa@example.com", "pwd": PASSWORD, "otp": "123456", "tmp_id": "t1"},
	)

	assert response.status_code == 200
	assert response.json()["data"]["status"] == "authenticated"
	assert sent["otp"] == "123456"
	assert sent["tmp_id"] == "t1"


def test_successful_login_is_labelled_authenticated(client, frappe):
	response = sign_in(client, frappe)
	assert response.json()["data"]["status"] == "authenticated"


def test_login_is_rate_limited_per_caller(client, frappe):
	"""Frappe sees one address for every caller now, so the limit lives here."""
	mock_credentials_rejected(frappe)

	settings = get_settings()
	for _ in range(settings.login_rate_limit):
		assert client.post("/api/v1/auth/login", json={"usr": "a@b.com", "pwd": PASSWORD}).status_code == 401

	blocked = client.post("/api/v1/auth/login", json={"usr": "a@b.com", "pwd": PASSWORD})

	assert blocked.status_code == 429
	assert blocked.json()["error"]["code"] == "rate_limited"


def test_forgot_password_is_rate_limited_per_caller(client, frappe):
	frappe.post(FORGOT_PASSWORD_PATH).mock(
		return_value=httpx.Response(200, json={"message": {"ok": True, "data": {}}})
	)

	settings = get_settings()
	for _ in range(settings.forgot_password_rate_limit):
		assert client.post("/api/v1/auth/forgot-password", json={"user": "a@b.com"}).status_code == 200

	blocked = client.post("/api/v1/auth/forgot-password", json={"user": "a@b.com"})

	assert blocked.status_code == 429


def test_caller_address_is_forwarded_to_frappe(client, frappe):
	"""Frappe keys its own limits on X-Forwarded-For (frappe/auth.py:66)."""
	seen = {}

	def capture(request):
		seen["xff"] = request.headers.get("x-forwarded-for")
		return httpx.Response(401, json={"message": "Invalid login credentials"})

	frappe.post(LOGIN_PATH).mock(side_effect=capture)

	client.post("/api/v1/auth/login", json={"usr": "a@b.com", "pwd": PASSWORD})

	assert seen["xff"] == "testclient"


def test_a_spoofed_forwarded_header_cannot_set_the_rate_limit_key(client, frappe):
	"""An untrusted peer must not pick its own bucket by sending the header."""
	mock_credentials_rejected(frappe)

	settings = get_settings()
	for i in range(settings.login_rate_limit):
		client.post(
			"/api/v1/auth/login",
			json={"usr": "a@b.com", "pwd": PASSWORD},
			headers={"X-Forwarded-For": f"10.0.0.{i}"},
		)

	blocked = client.post(
		"/api/v1/auth/login",
		json={"usr": "a@b.com", "pwd": PASSWORD},
		headers={"X-Forwarded-For": "10.0.0.250"},
	)

	assert blocked.status_code == 429


# --- one specific message per failure, without naming which credential ------


def test_blank_fields_are_named_without_reaching_frappe(client, frappe):
	for body in ({"usr": "", "pwd": PASSWORD}, {"usr": "a@b.com", "pwd": ""}, {"usr": "   ", "pwd": PASSWORD}):
		response = client.post("/api/v1/auth/login", json=body)

		assert response.status_code == 400
		assert response.json()["error"]["code"] == "missing_credentials"
		assert response.json()["error"]["message"] == "Enter both your username and your password."

	# Nothing was asked of Frappe for any of them.
	assert not frappe.calls


def test_disabled_account_is_named_because_the_password_already_verified(client, frappe):
	"""Safe to disclose: Frappe only says this once the password checked out.

	find_by_credentials() returns disabled users too (user.py:743); authenticate()
	tests `not user.is_authenticated` first and only falls to the disabled branch
	on the elif (auth.py:268-274). So this message cannot be provoked by guessing.
	"""
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(401, json={"message": "User disabled or missing"})
	)

	response = client.post("/api/v1/auth/login", json={"usr": "off@example.com", "pwd": PASSWORD})

	assert response.status_code == 403
	assert response.json()["error"]["code"] == "account_disabled"
	assert "disabled" in response.json()["error"]["message"].lower()


def test_a_wrong_password_never_produces_the_disabled_message(client, frappe):
	"""The guard that keeps the disabled message from becoming an oracle."""
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(401, json={"message": "Invalid login credentials"})
	)

	response = client.post("/api/v1/auth/login", json={"usr": "off@example.com", "pwd": "wrong"})

	assert response.status_code == 401
	assert response.json()["error"]["code"] == "invalid_credentials"
	assert "disabled" not in response.text.lower()


def test_rate_limit_from_frappe_is_reported_as_such(client, frappe):
	frappe.post(LOGIN_PATH).mock(return_value=httpx.Response(429, json={}))

	response = client.post("/api/v1/auth/login", json={"usr": "a@b.com", "pwd": PASSWORD})

	assert response.status_code == 429
	assert response.json()["error"]["code"] == "rate_limited"


def test_expired_password_without_a_link_is_named(client, frappe):
	"""Frappe forced a reset but offered nowhere to do it."""
	frappe.post(LOGIN_PATH).mock(return_value=httpx.Response(200, json={"message": "Password Reset"}))

	response = client.post("/api/v1/auth/login", json={"usr": "stale@example.com", "pwd": PASSWORD})

	assert response.status_code == 401
	assert response.json()["error"]["code"] == "password_expired"
	assert "expired" in response.json()["error"]["message"].lower()


def test_server_down_is_distinguished_from_a_bad_password(client, frappe):
	frappe.post(LOGIN_PATH).mock(side_effect=httpx.ConnectError("refused"))

	response = client.post("/api/v1/auth/login", json={"usr": "a@b.com", "pwd": PASSWORD})

	assert response.status_code == 503
	assert response.json()["error"]["code"] == "upstream_unavailable"
	assert "reach" in response.json()["error"]["message"].lower()


def test_password_sign_in_turned_off_is_named(client, frappe):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(
			401, json={"message": "Login with username and password is not allowed."}
		)
	)

	response = client.post("/api/v1/auth/login", json={"usr": "a@b.com", "pwd": PASSWORD})

	assert response.status_code == 403
	assert response.json()["error"]["code"] == "forbidden"


def test_each_failure_has_its_own_code_except_the_two_that_must_match(client, frappe):
	"""Every distinct cause gets its own code; unknown user and wrong password share one."""
	seen = {}

	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(401, json={"message": "Invalid login credentials"})
	)
	seen["unknown_user"] = client.post(
		"/api/v1/auth/login", json={"usr": "nobody@example.com", "pwd": PASSWORD}
	).json()["error"]["code"]
	seen["wrong_password"] = client.post(
		"/api/v1/auth/login", json={"usr": "clinician@example.com", "pwd": "nope"}
	).json()["error"]["code"]

	assert seen["unknown_user"] == seen["wrong_password"] == "invalid_credentials"

	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(401, json={"message": "User disabled or missing"})
	)
	seen["disabled"] = client.post(
		"/api/v1/auth/login", json={"usr": "off@example.com", "pwd": PASSWORD}
	).json()["error"]["code"]

	seen["blank"] = client.post(
		"/api/v1/auth/login", json={"usr": "", "pwd": ""}
	).json()["error"]["code"]

	frappe.post(LOGIN_PATH).mock(side_effect=httpx.ConnectError("refused"))
	seen["server_down"] = client.post(
		"/api/v1/auth/login", json={"usr": "a@b.com", "pwd": PASSWORD}
	).json()["error"]["code"]

	assert seen == {
		"unknown_user": "invalid_credentials",
		"wrong_password": "invalid_credentials",
		"disabled": "account_disabled",
		"blank": "missing_credentials",
		"server_down": "upstream_unavailable",
	}
