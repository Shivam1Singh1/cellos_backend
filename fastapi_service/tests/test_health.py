def test_health_is_open_and_wrapped(client):
	response = client.get("/api/v1/health")
	assert response.status_code == 200
	body = response.json()
	assert body["ok"] is True
	assert body["data"]["status"] == "ok"


def test_unknown_route_uses_one_error_format(client):
	response = client.get("/api/v1/nope")
	assert response.status_code == 404
	assert response.json() == {"ok": False, "error": {"code": "not_found", "message": "Not found."}}
