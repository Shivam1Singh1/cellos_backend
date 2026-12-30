from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from app.core.config import get_settings


class ReadOnlyDatabaseNotConfigured(RuntimeError):
	pass


@lru_cache
def get_read_engine() -> Engine:
	settings = get_settings()
	if not settings.read_db_url:
		raise ReadOnlyDatabaseNotConfigured(
			"CELLOS_READ_DB_URL is not set. No read-only database user has been created yet."
		)
	return create_engine(
		settings.read_db_url,
		pool_size=settings.read_db_pool_size,
		pool_pre_ping=True,
		future=True,
	)
