import pytest
from fastapi.testclient import TestClient

from closeloop.api import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "test.db"))
    with TestClient(app) as c:
        yield c


@pytest.fixture
def demo_ws(client):
    return client.post("/api/demo").json()
