import pytest
from sqlalchemy import text

from app.database import engine


def test_configured_engine_uses_approved_test_database():
    url = engine.url
    assert url.drivername == "mysql+pymysql"
    assert url.host == "127.0.0.1"
    assert url.port == 3307
    assert url.database == "buildora_test"
    assert url.username == "buildora_test_user"

    try:
        with engine.connect() as connection:
            database, account, server_port = connection.execute(
                text("SELECT DATABASE(), CURRENT_USER(), @@port")
            ).one()
    except Exception:
        pytest.fail("Could not verify the configured test database identity.", pytrace=False)

    assert database == "buildora_test"
    assert account == "buildora_test_user@127.0.0.1"
    assert int(server_port) == 3307
