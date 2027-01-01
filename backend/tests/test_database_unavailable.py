"""What the API says when its database is down. Needs no database.

The production database once ran out of memory for weeks. Every endpoint
answered with a bare 500 and /health discarded the reason, so the cause was
visible nowhere.
"""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from arbitrium.api import main
from arbitrium.db import engine as db_engine

# Port 1 refuses immediately, so these fail fast without a network timeout.
DEAD = create_engine(
    "postgresql+psycopg://nobody:hunter2@127.0.0.1:1/none", connect_args={"connect_timeout": 2}
)


@pytest.fixture
def client(monkeypatch):
    def dead_db():
        with Session(DEAD) as session:
            yield session

    monkeypatch.setattr(main, "engine", DEAD)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_db, dead_db)
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", ["/divergences", "/performance", "/activity"])
def test_data_endpoints_answer_503_when_the_database_is_down(client, path):
    response = client.get(path)
    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable"}
    assert response.headers["retry-after"] == "10"


def test_health_stays_200_and_logs_why(client, caplog):
    with caplog.at_level(logging.ERROR, logger=main.logger.name):
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["database"] == "unavailable"
    assert "could not reach the database" in caplog.text
    assert "hunter2" not in caplog.text


def test_strict_health_is_503_when_the_database_is_down(client):
    assert client.get("/health?strict=true").status_code == 503


def test_each_process_holds_few_connections():
    """The api and scheduler together must stay small for a 512 MB Postgres."""
    pool = db_engine.engine.pool
    assert pool.size() + pool._max_overflow <= 6
