"""The `access` field survives the trip from Frappe to the browser.

Regression tests for a bug the stubbed screenshots hid and only a real login
exposed: `SessionData` is the model that shapes the response, and it listed
three fields. Frappe sent `access`, `model_dump()` dropped it, and the SPA
guard - reading a missing value as "none" - sent a Hospital Admin to /home.

Both doors are covered. The field reaches the browser through login and
through the session endpoint, and the two must agree.
"""

import httpx

from app.integrations.frappe_client import LOGIN_PATH, SESSION_PATH

PASSWORD = "correct-horse-battery-staple"


def session_payload(access="hospital_admin"):
	data = {
		"user": "clinician@example.com",
		"full_name": "Test Clinician",
		"roles": ["Hospital Admin"],
		"csrf_token": "frappe-side-token",
	}
	if access is not None:
		data["access"] = access
	return {"message": {"ok": True, "data": data}}


def arrange(frappe, access="hospital_admin"):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(
			200,
			json={"message": "Logged In"},
			headers={"set-cookie": "sid=session-abc123; Path=/; HttpOnly"},
		)
	)
	frappe.get(SESSION_PATH).mock(
		return_value=httpx.Response(200, json=session_payload(access))
	)


def sign_in(client, frappe):
	return client.post(
		"/api/v1/auth/login", json={"usr": "clinician@example.com", "pwd": PASSWORD}
	)


# --- login ------------------------------------------------------------------


def test_login_returns_the_access_level(client, frappe):
	arrange(frappe)
	body = sign_in(client, frappe).json()
	assert body["data"]["access"] == "hospital_admin"


def test_login_passes_every_level_through_unchanged(client, frappe):
	for level in ("all", "hospital_admin", "doctor", "none"):
		arrange(frappe, access=level)
		body = sign_in(client, frappe).json()
		assert body["data"]["access"] == level, level


# --- session ----------------------------------------------------------------


def test_session_returns_the_access_level(client, frappe):
	arrange(frappe)
	sign_in(client, frappe)
	body = client.get("/api/v1/auth/me").json()
	assert body["data"]["access"] == "hospital_admin"


def test_session_passes_every_level_through_unchanged(client, frappe):
	for level in ("all", "hospital_admin", "doctor", "none"):
		arrange(frappe, access=level)
		sign_in(client, frappe)
		body = client.get("/api/v1/auth/me").json()
		assert body["data"]["access"] == level, level


def test_login_and_session_agree(client, frappe):
	arrange(frappe, access="doctor")
	login = sign_in(client, frappe).json()
	me = client.get("/api/v1/auth/me").json()
	assert login["data"]["access"] == me["data"]["access"] == "doctor"


# --- the failure modes ------------------------------------------------------


def test_a_backend_that_omits_access_defaults_to_none(client, frappe):
	"""Fail closed. An older backend must not widen anybody by omission."""
	arrange(frappe, access=None)
	assert sign_in(client, frappe).json()["data"]["access"] == "none"
	assert client.get("/api/v1/auth/me").json()["data"]["access"] == "none"


def test_access_is_never_silently_absent(client, frappe):
	"""The original bug: the key vanished rather than arriving wrong."""
	arrange(frappe)
	for body in (
		sign_in(client, frappe).json(),
		client.get("/api/v1/auth/me").json(),
	):
		assert "access" in body["data"], body["data"].keys()
