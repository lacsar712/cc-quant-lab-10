# -*- coding: utf-8 -*-
from pathlib import Path

import pytest
import pytest_asyncio

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clear_edge_fault():
    """故障注入变量不得跨用例泄漏，避免污染正常写口。"""
    import os

    os.environ.pop("QUANT_EDGE_FAULT", None)
    yield
    os.environ.pop("QUANT_EDGE_FAULT", None)


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    from app.db import init_db
    from app.seed import seed_database

    init_db(str(db_file))
    seed_database(str(db_file))
    from app.main import app as quart_app

    async with quart_app.test_client() as c:
        yield c