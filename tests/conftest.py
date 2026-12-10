import pandas as pd
import pytest
from fastapi.testclient import TestClient

from closeloop.api import create_app
from closeloop.sample_data import generate


@pytest.fixture(scope="session")
def demo_lines() -> pd.DataFrame:
    return generate()


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "test.db"))
    with TestClient(app) as c:
        yield c


@pytest.fixture
def demo_ws(client):
    return client.post("/api/demo").json()


def tb(period: str, rows: list[tuple], budget: bool = False) -> pd.DataFrame:
    """Build a small ledger frame: rows = (code, name, amount[, budget])."""
    recs = []
    for r in rows:
        recs.append({"period": period, "account_code": r[0], "account_name": r[1], "department": "",
                     "amount": float(r[2]), "budget": float(r[3]) if budget and len(r) > 3 else float("nan")})
    return pd.DataFrame(recs)
