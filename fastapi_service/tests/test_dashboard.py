"""Dashboard passthrough tests.

The bench is mocked with respx, so what is under test here is the forwarding:
the right Frappe method is called, the callers own session cookie goes with it,
paging is validated before anything leaves, and 401/403 keep their meaning.
"""

import json

import httpx

from app.integrations.frappe_client import DASHBOARD_METHOD, LOGIN_PATH, SESSION_PATH

PASSWORD = "correct-horse-battery-staple"
SID = "session-abc123"

SESSION_PAYLOAD = {
	"message": {
		"ok": True,
		"data": {
			"user": "ha@example.com",
			"full_name": "Hospital Admin",
			"roles": ["Hospital Admin"],
			"csrf_token": "frappe-side-token",
		},
	}
}

HOSPITALS = {
	"message": {
		"ok": True,
		"data": {
			"access": "hospital_admin",
			"total": 1,
			"items": [{"name": "H1", "customer_name": "Hospital One"}],
		},
	}
}

METRICS = {
	"message": {
		"ok": True,
		"data": {"hospital": "H1", "patients": 3, "leukapheresis": 1, "infusions": 2},
	}
}

DOCTORS = {
	"message": {
		"ok": True,
		"data": {
			"hospital": "H1",
			"total": 1,
			"items": [
				{
					"name": "DOC-1",
					"name1": "Who",
					"salutation": "Dr.",
					"qualification": "MBBS",
					"email_id": "doc@example.com",
					"patients": 2,
					"inbound": 1,
					"infusion_intimations": 1,
				}
			],
		},
	}
}

PATIENTS = {
	"message": {
		"ok": True,
		"data": {
			"doctor": {
				"id": "DOC-1",
				"display_name": "Dr. Who",
				"hospital_id": "H1",
				"hospital_name": "Hospital One",
			},
			"total": 1,
			"page": 1,
			"page_size": 20,
			"kpis": {"total": 1, "clinical_feasible": 1, "enrolled": 1, "scheduled": 0},
			"items": [
				{
					"name": "P1",
					"patient_name": "Someone",
					"sex": "Female",
					"leukapheresis_date": "2026-03-04",
					"pipeline": {},
				}
			],
		},
	}
}

FORBIDDEN = {
	"message": {"ok": False, "error": {"code": "forbidden", "message": "Not permitted."}}
}
NOT_AUTHENTICATED = {
	"message": {
		"ok": False,
		"error": {"code": "not_authenticated", "message": "Authentication required."},
	}
}


def method_url(method):
	return DASHBOARD_METHOD.format(method=method)


def sign_in(client, frappe):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(
			200,
			json={"message": "Logged In"},
			headers={"set-cookie": "sid=%s; Path=/; HttpOnly" % SID},
		)
	)
	frappe.get(SESSION_PATH).mock(return_value=httpx.Response(200, json=SESSION_PAYLOAD))
	return client.post("/api/v1/auth/login", json={"usr": "ha@example.com", "pwd": PASSWORD})


# --- happy paths -------------------------------------------------------------


def test_hospitals_forwards_to_the_frappe_method(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("hospitals")).mock(
		return_value=httpx.Response(200, json=HOSPITALS)
	)

	response = client.get("/api/v1/hospitals")

	assert response.status_code == 200
	body = response.json()
	assert body["ok"] is True
	assert body["data"]["items"][0]["name"] == "H1"
	assert route.called


def test_the_callers_own_session_cookie_is_forwarded(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("hospitals")).mock(
		return_value=httpx.Response(200, json=HOSPITALS)
	)

	client.get("/api/v1/hospitals")

	# No admin key anywhere: the bench sees the users own sid.
	sent = route.calls.last.request
	assert "sid=%s" % SID in sent.headers.get("cookie", "")
	assert "api_key" not in sent.headers.get("authorization", "").lower()


def test_metrics_passes_the_hospital_id(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("hospital_metrics")).mock(
		return_value=httpx.Response(200, json=METRICS)
	)

	response = client.get("/api/v1/hospitals/H1/metrics")

	assert response.status_code == 200
	assert response.json()["data"]["patients"] == 3
	assert route.calls.last.request.url.params["hospital"] == "H1"


def test_doctors_passes_the_hospital_id(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("doctors")).mock(
		return_value=httpx.Response(200, json=DOCTORS)
	)

	response = client.get("/api/v1/hospitals/H1/doctors")

	assert response.status_code == 200
	assert response.json()["data"]["items"][0]["name"] == "DOC-1"
	assert route.calls.last.request.url.params["hospital"] == "H1"


def test_patients_passes_doctor_and_paging(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("patients")).mock(
		return_value=httpx.Response(200, json=PATIENTS)
	)

	response = client.get("/api/v1/doctors/DOC-1/patients?page=2&page_size=50")

	assert response.status_code == 200
	params = route.calls.last.request.url.params
	assert params["doctor"] == "DOC-1"
	assert params["page"] == "2"
	assert params["page_size"] == "50"


def test_an_id_with_spaces_and_commas_survives_the_round_trip(client, frappe):
	"""Real hospital ids contain both, e.g. Hemato Oncology Clinic, Vedanta."""
	sign_in(client, frappe)
	route = frappe.get(method_url("hospital_metrics")).mock(
		return_value=httpx.Response(200, json=METRICS)
	)

	response = client.get("/api/v1/hospitals/Hemato%20Oncology%20Clinic%2C%20Vedanta/metrics")

	assert response.status_code == 200
	assert route.calls.last.request.url.params["hospital"] == "Hemato Oncology Clinic, Vedanta"


def test_an_id_containing_a_slash_is_not_silently_mismatched(client, frappe):
	"""ASGI decodes %2F before routing, so such an id cannot reach the handler.

	No Customer or Healthcare Professional Profile on this site has one. What
	matters is the failure mode: the route simply does not match, so the request
	404s rather than quietly resolving to a different hospital.
	"""
	sign_in(client, frappe)
	route = frappe.get(method_url("hospital_metrics")).mock(
		return_value=httpx.Response(200, json=METRICS)
	)

	response = client.get("/api/v1/hospitals/H%2F1/metrics")

	assert response.status_code == 404
	assert not route.called


# --- paging validation -------------------------------------------------------


def test_page_size_above_the_maximum_is_rejected(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("patients")).mock(
		return_value=httpx.Response(200, json=PATIENTS)
	)

	response = client.get("/api/v1/doctors/DOC-1/patients?page_size=101")

	assert response.status_code == 400
	assert response.json()["error"]["code"] == "invalid_request"
	# Rejected before anything reached the bench.
	assert not route.called


def test_page_size_at_the_maximum_is_allowed(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("patients")).mock(return_value=httpx.Response(200, json=PATIENTS))

	assert client.get("/api/v1/doctors/DOC-1/patients?page_size=100").status_code == 200


def test_a_zero_or_negative_page_is_rejected(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("patients")).mock(
		return_value=httpx.Response(200, json=PATIENTS)
	)

	for query in ("page=0", "page=-1", "page_size=0"):
		response = client.get("/api/v1/doctors/DOC-1/patients?%s" % query)
		assert response.status_code == 400, query
	assert not route.called


def test_paging_defaults_when_omitted(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("patients")).mock(
		return_value=httpx.Response(200, json=PATIENTS)
	)

	client.get("/api/v1/doctors/DOC-1/patients")

	params = route.calls.last.request.url.params
	assert params["page"] == "1"
	assert params["page_size"] == "20"


# --- auth and scope passthrough ----------------------------------------------


def test_every_endpoint_needs_a_session(client, frappe):
	for path in (
		"/api/v1/hospitals",
		"/api/v1/hospitals/H1/metrics",
		"/api/v1/hospitals/H1/doctors",
		"/api/v1/doctors/DOC-1/patients",
	):
		response = client.get(path)
		assert response.status_code == 401, path
		assert response.json()["error"]["code"] == "not_authenticated", path


def test_forbidden_is_passed_through_as_403(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("hospital_metrics")).mock(
		return_value=httpx.Response(200, json=FORBIDDEN)
	)

	response = client.get("/api/v1/hospitals/SOMEONE-ELSE/metrics")

	assert response.status_code == 403
	assert response.json()["error"]["code"] == "forbidden"


def test_forbidden_is_not_downgraded_to_401(client, frappe):
	"""A scope refusal must not look like an expired session.

	Signing in again would not help, and the frontend shows a different screen
	for each, so the two must stay apart.
	"""
	sign_in(client, frappe)
	frappe.get(method_url("patients")).mock(return_value=httpx.Response(200, json=FORBIDDEN))

	response = client.get("/api/v1/doctors/OTHER-DOC/patients")

	assert response.status_code == 403
	assert response.json()["error"]["code"] != "not_authenticated"


def test_a_frappe_403_status_is_passed_through(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("doctors")).mock(return_value=httpx.Response(403, json=FORBIDDEN))

	response = client.get("/api/v1/hospitals/H1/doctors")

	assert response.status_code == 403


def test_not_authenticated_is_passed_through_as_401(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("hospitals")).mock(
		return_value=httpx.Response(200, json=NOT_AUTHENTICATED)
	)

	response = client.get("/api/v1/hospitals")

	assert response.status_code == 401
	assert response.json()["error"]["code"] == "not_authenticated"


def test_a_frappe_401_status_is_passed_through(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("hospitals")).mock(return_value=httpx.Response(401, json={}))

	assert client.get("/api/v1/hospitals").status_code == 401


def test_a_dead_bench_is_reported_as_unavailable(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("hospitals")).mock(side_effect=httpx.ConnectError("down"))

	response = client.get("/api/v1/hospitals")

	assert response.status_code == 503
	assert response.json()["error"]["code"] == "upstream_unavailable"


def test_a_bench_500_is_not_surfaced_as_a_scope_problem(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("hospitals")).mock(return_value=httpx.Response(500, json={}))

	response = client.get("/api/v1/hospitals")

	assert response.status_code == 503
	assert response.json()["error"]["code"] == "upstream_unavailable"


def test_an_uninstalled_backend_is_named_not_reported_as_a_crash(client, frappe):
	"""Frappe answers 417 when the app is not installed on the site.

	That is a deployment mistake, not an outage, so it gets its own code
	rather than surfacing as a 500 the operator has to go digging for.
	"""
	sign_in(client, frappe)
	frappe.get(method_url("hospitals")).mock(
		return_value=httpx.Response(
			417,
			json={
				"exception": "frappe.exceptions.ValidationError: Failed to get method "
				"for command cellos_backend.api.v1.dashboard.hospitals with App "
				"cellos_backend is not installed"
			},
		)
	)

	response = client.get("/api/v1/hospitals")

	assert response.status_code == 503
	assert response.json()["error"]["code"] == "backend_missing"
	assert "not installed" in response.json()["error"]["message"].lower()


# --- creating a hospital -----------------------------------------------------

NEW_HOSPITAL = {
	"customer_name": "Example Hospital",
	"custom_hospital_type": "Domestic",
	"custom_postal_code": "400001",
	"custom_address_line_1": "1 Example Road",
	"custom_stateprovince": "Maharashtra",
	"custom_funding_categories_for_patients": ["Self", "Trust Funding"],
}

CREATED = {
	"message": {"ok": True, "data": {"id": "Example Hospital", "name": "Example Hospital"}}
}


def test_creating_a_hospital_forwards_the_payload(client, frappe):
	login = sign_in(client, frappe)
	token = login.json()["data"]["csrf_token"]
	route = frappe.post(method_url("create_hospital")).mock(
		return_value=httpx.Response(200, json=CREATED)
	)

	response = client.post(
		"/api/v1/hospitals", json=NEW_HOSPITAL, headers={"X-CSRF-Token": token}
	)

	assert response.status_code == 200
	assert response.json()["data"]["id"] == "Example Hospital"

	sent = json.loads(route.calls.last.request.content)
	assert sent["customer_name"] == "Example Hospital"
	assert sent["custom_address_line_1"] == "1 Example Road"
	assert sent["custom_stateprovince"] == "Maharashtra"
	assert sent["custom_funding_categories_for_patients"] == ["Self", "Trust Funding"]


def test_creating_a_hospital_sends_the_callers_session(client, frappe):
	login = sign_in(client, frappe)
	token = login.json()["data"]["csrf_token"]
	route = frappe.post(method_url("create_hospital")).mock(
		return_value=httpx.Response(200, json=CREATED)
	)

	client.post("/api/v1/hospitals", json=NEW_HOSPITAL, headers={"X-CSRF-Token": token})

	assert "sid=%s" % SID in route.calls.last.request.headers.get("cookie", "")


def test_creating_a_hospital_without_csrf_is_refused(client, frappe):
	sign_in(client, frappe)
	route = frappe.post(method_url("create_hospital")).mock(
		return_value=httpx.Response(200, json=CREATED)
	)

	response = client.post("/api/v1/hospitals", json=NEW_HOSPITAL)

	assert response.status_code == 403
	assert not route.called


def test_creating_a_hospital_needs_a_session(client, frappe):
	response = client.post("/api/v1/hospitals", json=NEW_HOSPITAL)
	assert response.status_code in (401, 403)


def test_a_dead_field_name_is_rejected_rather_than_dropped(client, frappe):
	"""The old modal posted custom_address_line1, which Customer does not have.

	Frappe ignored it silently. Here the schema forbids unknown fields, so the
	typo is a 400 instead of data that quietly goes nowhere.
	"""
	login = sign_in(client, frappe)
	token = login.json()["data"]["csrf_token"]
	route = frappe.post(method_url("create_hospital")).mock(
		return_value=httpx.Response(200, json=CREATED)
	)

	response = client.post(
		"/api/v1/hospitals",
		json={**NEW_HOSPITAL, "custom_address_line1": "1 Example Road"},
		headers={"X-CSRF-Token": token},
	)

	assert response.status_code == 400
	assert not route.called


def test_a_missing_hospital_name_is_rejected(client, frappe):
	login = sign_in(client, frappe)
	token = login.json()["data"]["csrf_token"]
	route = frappe.post(method_url("create_hospital")).mock(
		return_value=httpx.Response(200, json=CREATED)
	)

	response = client.post(
		"/api/v1/hospitals",
		json={"custom_hospital_type": "Domestic"},
		headers={"X-CSRF-Token": token},
	)

	assert response.status_code == 400
	assert not route.called


def test_frappe_refusing_the_create_comes_back_as_403(client, frappe):
	"""Hospital Admin has read-only on Customer, so this is the live path."""
	login = sign_in(client, frappe)
	token = login.json()["data"]["csrf_token"]
	frappe.post(method_url("create_hospital")).mock(
		return_value=httpx.Response(200, json=FORBIDDEN)
	)

	response = client.post(
		"/api/v1/hospitals", json=NEW_HOSPITAL, headers={"X-CSRF-Token": token}
	)

	assert response.status_code == 403
	assert response.json()["error"]["code"] == "forbidden"
