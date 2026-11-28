# -*- coding: utf-8 -*-
"""失败测甲（回测服务）：七边十二批仍标齐套 —— 这支先红。

覆盖：
1. 事故夹具下，回测批队列只许展示全边批（7 行），齐套灯以边表行数为准；
2. 缺边批次必须与齐套批分列读口，且带半批拒因；
3. 正常写口必须批边同生同灭：注入中途失败时整批回退，不留残边、不留批次头。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests._edge_fixture_util import load_accident_fixture, make_fresh_db, seed_accident


def test_queue_only_lists_complete_edge_batches(tmp_path, monkeypatch):
    """七边十二批：队列齐套灯必须以边表行数判定，半边批不得冒充齐套。"""
    from app.db import get_db
    from services import 回测 as bt_svc

    db_path = make_fresh_db(tmp_path, monkeypatch)
    fx = seed_accident(db_path)
    assert fx["total_batches"] == 12 and fx["complete_batches"] == 7

    with get_db(db_path) as conn:
        queue = bt_svc.list_complete_batches(conn)
        detail = bt_svc.batch_queue_ledger(conn)

    # 现行读口只许读全边批：12 批里仅 7 批可见
    assert len(queue) == 7
    assert all(row["齐套"] is True for row in queue)
    assert all(row["边数"] == row["期望边数"] for row in queue)

    # 队列齐套灯、边表行数、校验摘要须同数
    assert detail["total_batches"] == 12
    assert detail["complete_batches"] == 7
    assert detail["half_batches"] == 5
    assert detail["齐套灯"] is False
    assert detail["complete_edge_rows"] == sum(b["期望边数"] for b in fx["batches"] if b["齐套"])


def test_half_batches_are_split_into_half_read_port_with_reason(tmp_path, monkeypatch):
    """缺边与齐边分列读口：半边批只能出现在半边读口，且写明回退拒因。"""
    from app.db import get_db
    from services import 回测 as bt_svc

    db_path = make_fresh_db(tmp_path, monkeypatch)
    seed_accident(db_path)

    with get_db(db_path) as conn:
        half = bt_svc.list_half_batches(conn)
        complete = bt_svc.list_complete_batches(conn)

    assert len(half) == 5
    assert {row["批次号"] for row in half} == {
        "BT-FIX-008", "BT-FIX-009", "BT-FIX-010", "BT-FIX-011", "BT-FIX-012"
    }
    for row in half:
        assert row["齐套"] is False
        assert row["边数"] < row["期望边数"]
        assert row["拒因"] and "回退" in row["拒因"]
    # 两个读口禁止对倒：同一批不得同时出现在两侧
    assert not ({r["批次号"] for r in half} & {r["批次号"] for r in complete})


def test_half_batch_fingerprint_cannot_be_reflushed(tmp_path, monkeypatch):
    """半边指纹拒回刷：同一指纹重投必须被幂等拦截，不得二次成批成边。"""
    from app.db import get_db
    from services import 回测 as bt_svc

    db_path = make_fresh_db(tmp_path, monkeypatch)
    seed_accident(db_path)

    with get_db(db_path) as conn:
        before_batches = conn.execute("SELECT COUNT(*) c FROM 回测批次").fetchone()["c"]
        before_edges = conn.execute("SELECT COUNT(*) c FROM 批次边").fetchone()["c"]
        # 用半边指纹重投写口
        result = bt_svc.run_backtest_batch(conn, 1, 1, None, fingerprint="fp-fix-half-008")
        after_batches = conn.execute("SELECT COUNT(*) c FROM 回测批次").fetchone()["c"]
        after_edges = conn.execute("SELECT COUNT(*) c FROM 批次边").fetchone()["c"]

    assert result["ok"] is False
    assert "指纹" in result["error"]
    assert after_batches == before_batches
    assert after_edges == before_edges


def test_write_port_atomic_rollback_on_partial_edge_failure(tmp_path, monkeypatch):
    """切批争用注入：边写到一半失败时，批次头与已写边必须整批回退，不留半边。"""
    from app.db import get_db
    from services import 回测 as bt_svc

    db_path = make_fresh_db(tmp_path, monkeypatch)

    # 故障注入：写口在落边过程中被切批争用打断
    monkeypatch.setenv("QUANT_EDGE_FAULT", "partial")
    with get_db(db_path) as conn:
        result = bt_svc.run_backtest_batch(conn, 1, 1, None, fingerprint="fp-atomic-001")
        left_batches = conn.execute(
            "SELECT COUNT(*) c FROM 回测批次 WHERE 指纹=?", ("fp-atomic-001",)
        ).fetchone()["c"]
        left_edges = conn.execute(
            "SELECT COUNT(*) c FROM 批次边 WHERE 指纹=?", ("fp-atomic-001",)
        ).fetchone()["c"]
        archived = conn.execute(
            "SELECT COUNT(*) c FROM 批次边归档 WHERE 指纹=?", ("fp-atomic-001",)
        ).fetchone()["c"]

    assert result["ok"] is False
    assert "回退" in result["error"]
    assert result.get("reason") and "回退" in result["reason"]
    # 同生同灭：批次头与边一条都不许留在现行表
    assert left_batches == 0
    assert left_edges == 0
    # 残边沉归档，留审计痕
    assert archived >= 1
