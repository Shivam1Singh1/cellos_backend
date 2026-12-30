"""PMO passthrough tests. The bench is mocked; the forwarding is under test."""

import httpx

from app.integrations.frappe_client import LOGIN_PATH, SESSION_PATH, WHITELISTED_METHOD

PASSWORD = "correct-horse-battery-staple"
SID = "session-abc123"

SESSION_PAYLOAD = {
	"message": {
		"ok": True,
		"data": {
			"user": "pmo@example.com",
			"full_name": "Programme Office",
			"roles": ["PMO"],
			"csrf_token": "frappe-side-token",
		},
	}
}

PORTFOLIO = {
	"message": {
		"ok": True,
		"data": {
			"total_hospitals": 2,
			"total_patients": 7,
			"items": [
				{"id": "H1", "name": "Alpha", "accredited": True, "zone": "\u2014"},
				{"id": "H2", "name": "Beta", "accredited": False, "zone": "\u2014"},
			],
		},
	}
}

FORBIDDEN = {
	"message": {"ok": False, "error": {"code": "forbidden", "message": "Not permitted."}}
}


def method_url(method):
	return WHITELISTED_METHOD.format(module="pmo", method=method)


def sign_in(client, frappe):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(
			200,
			json={"message": "Logged In"},
			headers={"set-cookie": "sid=%s; Path=/; HttpOnly" % SID},
		)
	)
	frappe.get(SESSION_PATH).mock(return_value=httpx.Response(200, json=SESSION_PAYLOAD))
	return client.post("/api/v1/auth/login", json={"usr": "pmo@example.com", "pwd": PASSWORD})


def test_portfolio_forwards_to_the_pmo_module(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("portfolio")).mock(
		return_value=httpx.Response(200, json=PORTFOLIO)
	)

	response = client.get("/api/v1/pmo/portfolio")

	assert response.status_code == 200
	body = response.json()
	assert body["ok"] is True
	assert body["data"]["total_hospitals"] == 2
	assert body["data"]["total_patients"] == 7
	assert len(body["data"]["items"]) == 2
	assert route.called


def test_it_calls_the_pmo_module_not_the_dashboard_one(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("portfolio")).mock(
		return_value=httpx.Response(200, json=PORTFOLIO)
	)

	client.get("/api/v1/pmo/portfolio")

	assert "api.v1.pmo.portfolio" in str(route.calls.last.request.url)


def test_the_callers_own_session_is_forwarded(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("portfolio")).mock(
		return_value=httpx.Response(200, json=PORTFOLIO)
	)

	client.get("/api/v1/pmo/portfolio")

	assert "sid=%s" % SID in route.calls.last.request.headers.get("cookie", "")


def test_it_needs_a_session(client, frappe):
	response = client.get("/api/v1/pmo/portfolio")
	assert response.status_code == 401
	assert response.json()["error"]["code"] == "not_authenticated"


def test_a_non_pmo_role_is_passed_through_as_403(client, frappe):
	"""Hospital Admin and Doctor are refused by the Frappe service."""
	sign_in(client, frappe)
	frappe.get(method_url("portfolio")).mock(return_value=httpx.Response(200, json=FORBIDDEN))

	response = client.get("/api/v1/pmo/portfolio")

	assert response.status_code == 403
	assert response.json()["error"]["code"] == "forbidden"


def test_a_dead_bench_is_reported_as_unavailable(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("portfolio")).mock(side_effect=httpx.ConnectError("down"))

	response = client.get("/api/v1/pmo/portfolio")

	assert response.status_code == 503
	assert response.json()["error"]["code"] == "upstream_unavailable"


def test_the_dashboard_routes_still_use_their_own_module(client, frappe):
	"""Generalising the client must not redirect the existing screens."""
	sign_in(client, frappe)
	route = frappe.get(
		WHITELISTED_METHOD.format(module="dashboard", method="hospitals")
	).mock(
		return_value=httpx.Response(
			200, json={"message": {"ok": True, "data": {"total": 0, "items": []}}}
		)
	)

	assert client.get("/api/v1/hospitals").status_code == 200
	assert "api.v1.dashboard.hospitals" in str(route.calls.last.request.url)


SEARCH = {
	"message": {
		"ok": True,
		"data": {"patient_id": "PAT-001", "doctor": "", "hospital_ids": ["H-1", "H-2"]},
	}
}


def test_hospital_search_forwards_the_terms(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("hospital_search")).mock(
		return_value=httpx.Response(200, json=SEARCH)
	)

	response = client.get("/api/v1/pmo/hospital-search?patient_id=PAT-001")

	assert response.status_code == 200
	assert response.json()["data"]["hospital_ids"] == ["H-1", "H-2"]
	assert "patient_id=PAT-001" in str(route.calls.last.request.url)


def test_hospital_search_omits_terms_that_were_not_given(client, frappe):
	"""An absent term must not arrive as an empty string upstream."""
	sign_in(client, frappe)
	route = frappe.get(method_url("hospital_search")).mock(
		return_value=httpx.Response(200, json=SEARCH)
	)

	client.get("/api/v1/pmo/hospital-search?patient_id=PAT-001")

	assert "doctor" not in str(route.calls.last.request.url)


def test_hospital_search_needs_a_session(client, frappe):
	route = frappe.get(method_url("hospital_search")).mock(
		return_value=httpx.Response(200, json=SEARCH)
	)
	response = client.get("/api/v1/pmo/hospital-search?patient_id=PAT-001")
	assert response.status_code == 401
	assert not route.called


def test_hospital_search_rejects_an_over_long_term_without_calling_upstream(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(method_url("hospital_search")).mock(
		return_value=httpx.Response(200, json=SEARCH)
	)

	response = client.get("/api/v1/pmo/hospital-search?patient_id=" + "x" * 200)

	assert response.status_code == 400
	assert response.json()["error"]["code"] == "invalid_request"
	assert not route.called


def test_a_non_pmo_role_is_passed_through_as_403_on_search(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("hospital_search")).mock(
		return_value=httpx.Response(200, json=FORBIDDEN)
	)
	response = client.get("/api/v1/pmo/hospital-search?doctor=Rao")
	assert response.status_code == 403
	assert response.json()["error"]["code"] == "forbidden"


def test_portfolio_carries_the_per_hospital_patient_count(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("portfolio")).mock(
		return_value=httpx.Response(
			200,
			json={
				"message": {
					"ok": True,
					"data": {
						"total_hospitals": 1,
						"total_patients": 7,
						"items": [{"id": "H1", "name": "Alpha", "accredited": True,
								   "zone": "—", "patients": 7}],
					},
				}
			},
		)
	)

	body = client.get("/api/v1/pmo/portfolio").json()

	assert body["data"]["items"][0]["patients"] == 7
	assert body["data"]["total_patients"] == 7


LETTER_META = {
	"message": {
		"ok": True,
		"data": {"id": "H-1", "name": "Alpha Hospital", "available": True,
				 "body": "NABH", "filename": "Accreditation_Letter_Alpha.pdf"},
	}
}
NO_LETTER = {
	"message": {
		"ok": True,
		"data": {"id": "H-1", "name": "Alpha Hospital", "available": False,
				 "body": "—", "filename": "Accreditation_Letter_Alpha.pdf"},
	}
}


def test_a_hospital_with_no_letter_is_404_not_403(client, frappe):
	"""403 claimed the caller was refused; they were not - there is no letter."""
	sign_in(client, frappe)
	frappe.get(method_url("accreditation_letter_meta")).mock(
		return_value=httpx.Response(200, json=NO_LETTER)
	)

	response = client.get("/api/v1/pmo/hospitals/H-1/accreditation-letter")

	assert response.status_code == 404
	body = response.json()
	assert body["error"]["code"] == "not_found"
	assert "Alpha Hospital" in body["error"]["message"]
	assert "accrediting body" in body["error"]["message"]


def test_the_print_engine_is_not_called_when_there_is_no_letter(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("accreditation_letter_meta")).mock(
		return_value=httpx.Response(200, json=NO_LETTER)
	)
	pdf = frappe.get("/api/method/frappe.utils.print_format.download_pdf").mock(
		return_value=httpx.Response(200, content=b"%PDF-1.4")
	)

	client.get("/api/v1/pmo/hospitals/H-1/accreditation-letter")

	assert not pdf.called


def test_a_role_refusal_on_the_letter_is_still_403(client, frappe):
	"""The 404 must not swallow a genuine refusal."""
	sign_in(client, frappe)
	frappe.get(method_url("accreditation_letter_meta")).mock(
		return_value=httpx.Response(200, json=FORBIDDEN)
	)

	response = client.get("/api/v1/pmo/hospitals/H-1/accreditation-letter")

	assert response.status_code == 403
	assert response.json()["error"]["code"] == "forbidden"


def test_a_letter_that_exists_is_streamed_as_pdf(client, frappe):
	sign_in(client, frappe)
	frappe.get(method_url("accreditation_letter_meta")).mock(
		return_value=httpx.Response(200, json=LETTER_META)
	)
	frappe.get("/api/method/frappe.utils.print_format.download_pdf").mock(
		return_value=httpx.Response(200, content=b"%PDF-1.4 fake")
	)

	response = client.get("/api/v1/pmo/hospitals/H-1/accreditation-letter")

	assert response.status_code == 200
	assert response.headers["content-type"] == "application/pdf"
	assert response.headers["cache-control"] == "no-store, private"
	assert "Accreditation_Letter_Alpha.pdf" in response.headers["content-disposition"]
	assert response.content.startswith(b"%PDF")
