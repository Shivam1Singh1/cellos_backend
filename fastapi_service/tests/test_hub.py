"""Dashboard Hub passthrough tests. The bench is mocked; the forwarding is
under test."""

import httpx

from app.integrations.frappe_client import LOGIN_PATH, SESSION_PATH, WHITELISTED_METHOD

PASSWORD = "correct-horse-battery-staple"
SID = "session-hub-123"

SESSION_PAYLOAD = {
	"message": {
		"ok": True,
		"data": {
			"user": "store@example.com",
			"full_name": "Store Head",
			"roles": ["Store Head"],
			"csrf_token": "frappe-side-token",
		},
	}
}

CARDS = {
	"message": {
		"ok": True,
		"data": {
			"user": "store@example.com",
			"access": "roles",
			"total": 2,
			"categories": [
				{
					"key": "operations",
					"title": "Operations",
					"icon": "grid",
					"cards": [
						{
							"route": "/supply_chain_logistics",
							"title": "Supply Chain & Logistics",
							"description": "Inventory and distribution tracking",
							"badge": "SC",
						},
						{
							"route": "/in_transit_warehouse",
							"title": "In Transit Warehouse",
							"description": "Shipments currently in transit",
							"badge": "IT",
						},
					],
				}
			],
		},
	}
}

NO_CARDS = {
	"message": {
		"ok": True,
		"data": {"user": "nobody@example.com", "access": "roles", "total": 0, "categories": []},
	}
}

UNINSTALLED = {"exception": "Module cellos_backend is not installed"}

HUB_URL = WHITELISTED_METHOD.format(module="hub", method="cards")


def sign_in(client, frappe):
	frappe.post(LOGIN_PATH).mock(
		return_value=httpx.Response(
			200,
			json={"message": "Logged In"},
			headers={"set-cookie": "sid=%s; Path=/; HttpOnly" % SID},
		)
	)
	frappe.get(SESSION_PATH).mock(return_value=httpx.Response(200, json=SESSION_PAYLOAD))
	return client.post("/api/v1/auth/login", json={"usr": "store@example.com", "pwd": PASSWORD})


def test_it_returns_the_grouped_cards(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(HUB_URL).mock(return_value=httpx.Response(200, json=CARDS))

	response = client.get("/api/v1/dashboards")

	assert response.status_code == 200
	body = response.json()
	assert body["ok"] is True
	assert body["data"]["total"] == 2
	assert [block["key"] for block in body["data"]["categories"]] == ["operations"]
	assert route.called


def test_it_calls_the_hub_module(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(HUB_URL).mock(return_value=httpx.Response(200, json=CARDS))

	client.get("/api/v1/dashboards")

	assert "api.v1.hub.cards" in str(route.calls.last.request.url)


def test_the_callers_own_session_is_forwarded(client, frappe):
	sign_in(client, frappe)
	route = frappe.get(HUB_URL).mock(return_value=httpx.Response(200, json=CARDS))

	client.get("/api/v1/dashboards")

	assert "sid=%s" % SID in route.calls.last.request.headers.get("cookie", "")


def test_a_user_supplied_identity_is_not_forwarded(client, frappe):
	"""Whose cards these are is the session's business, never the caller's."""
	sign_in(client, frappe)
	route = frappe.get(HUB_URL).mock(return_value=httpx.Response(200, json=CARDS))

	client.get("/api/v1/dashboards?user=someone.else@example.com&roles=System+Manager")

	url = str(route.calls.last.request.url)
	assert "someone.else" not in url
	assert "roles" not in url


def test_it_needs_a_session(client, frappe):
	"""No cookie, no card list - and no call to the bench at all."""
	route = frappe.get(HUB_URL).mock(return_value=httpx.Response(200, json=CARDS))

	response = client.get("/api/v1/dashboards")

	assert response.status_code == 401
	assert response.json()["error"]["code"] == "not_authenticated"
	assert not route.called


def test_an_expired_session_is_passed_through_as_401(client, frappe):
	sign_in(client, frappe)
	frappe.get(HUB_URL).mock(
		return_value=httpx.Response(
			200,
			json={
				"message": {
					"ok": False,
					"error": {"code": "not_authenticated", "message": "Authentication required."},
				}
			},
		)
	)

	response = client.get("/api/v1/dashboards")

	assert response.status_code == 401
	assert response.json()["error"]["code"] == "not_authenticated"


def test_no_assigned_dashboards_is_a_200_with_nothing_in_it(client, frappe):
	"""An empty list is an answer, not a failure: the screen says so in words."""
	sign_in(client, frappe)
	frappe.get(HUB_URL).mock(return_value=httpx.Response(200, json=NO_CARDS))

	response = client.get("/api/v1/dashboards")

	assert response.status_code == 200
	assert response.json()["data"]["categories"] == []
	assert response.json()["data"]["total"] == 0


def test_a_missing_backend_app_is_named(client, frappe):
	sign_in(client, frappe)
	frappe.get(HUB_URL).mock(return_value=httpx.Response(417, json=UNINSTALLED))

	response = client.get("/api/v1/dashboards")

	assert response.status_code == 503
	assert response.json()["error"]["code"] == "backend_missing"


def test_a_dead_bench_is_reported_as_unavailable(client, frappe):
	sign_in(client, frappe)
	frappe.get(HUB_URL).mock(side_effect=httpx.ConnectError("down"))

	response = client.get("/api/v1/dashboards")

	assert response.status_code == 503
	assert response.json()["error"]["code"] == "upstream_unavailable"


def test_it_is_read_only(client, frappe):
	sign_in(client, frappe)
	assert client.post("/api/v1/dashboards").status_code == 405


def test_a_rejected_session_cookie_is_a_401_not_a_403(client, frappe):
	"""Frappe answers 403 + session_expired for a dead sid. 401 is the honest
	relay: sign in again, as opposed to "this is not yours"."""
	sign_in(client, frappe)
	frappe.get(HUB_URL).mock(
		return_value=httpx.Response(
			403,
			json={"session_expired": 1, "exc_type": "PermissionError"},
		)
	)

	response = client.get("/api/v1/dashboards")

	assert response.status_code == 401
	assert response.json()["error"]["code"] == "not_authenticated"


def test_a_real_permission_refusal_stays_a_403(client, frappe):
	"""Without session_expired, 403 still means signing in again will not help."""
	sign_in(client, frappe)
	frappe.get(HUB_URL).mock(
		return_value=httpx.Response(403, json={"exc_type": "PermissionError"})
	)

	response = client.get("/api/v1/dashboards")

	assert response.status_code == 403
	assert response.json()["error"]["code"] == "forbidden"
