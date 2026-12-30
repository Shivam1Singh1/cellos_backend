import os

import pytest
import respx
from fastapi.testclient import TestClient

FRAPPE_BASE_URL = "http://frappe.test"
os.environ["CELLOS_FRAPPE_BASE_URL"] = FRAPPE_BASE_URL

from app.core.config import get_settings
from app.core.ratelimit import limiter
from app.main import create_app


@pytest.fixture(autouse=True)
def clear_settings_cache():
	get_settings.cache_clear()
	yield
	get_settings.cache_clear()


@pytest.fixture(autouse=True)
def reset_rate_limiter():
	"""Counters live in module state, so they would otherwise leak between tests."""
	limiter.reset()
	yield
	limiter.reset()


@pytest.fixture
def client():
	with TestClient(create_app()) as test_client:
		yield test_client


@pytest.fixture
def frappe():
	with respx.mock(base_url=FRAPPE_BASE_URL, assert_all_called=False) as router:
		yield router
