# -*- coding: utf-8 -*-
"""失败测丙（争用）：切批双刀争用丢边 —— 这支也红。

覆盖：
1. 同票并发双请求顶切边：同一指纹并发写两笔，只许一笔成批成边，禁止双成；
2. 故障注入下并发写不得出现丢边（边数=期望边数），失败者整批回退、残边沉归档；
3. 跨表双写（回测批次 / 批次边 / 权益点）须同票，批次头与边表行数始终守恒。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests._edge_fixture_util import make_fresh_db


def _concurrent_same_fingerprint(
    db_path: str, fingerprint: str, fault: str | None, monkeypatch
):
    """两条线程持各自连接、用同一指纹顶切同一个写口。"""
    from app.db import get_db
    from services import 回测 as bt_svc

    if fault:
        monkeypatch.setenv("QUANT_EDGE_FAULT", fault)
    else:
        monkeypatch.delenv("QUANT_EDGE_FAULT", raising=False)

    results: list[dict] = []
    errors: list[Exception] = []
    barrier = threading.Barrier(2)

    def worker():
        try:
            with get_db(db_path) as conn:
                barrier.wait(timeout=10)
                results.append(
                    bt_svc.run_backtest_batch(conn, 1, 1, None, fingerprint=fingerprint)
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)
    return results, errors


def test_concurrent_same_fingerprint_no_double_commit(tmp_path, monkeypatch):
    """同票双刀：只许一笔成功，禁止双成两批两边。"""
    from app.db import get_db

    db_path = make_fresh_db(tmp_path, monkeypatch)
    results, errors = _concurrent_same_fingerprint(
        db_path, "fp-contend-001", None, monkeypatch
    )

    assert not errors
    successes = [r for r in results if r.get("ok")]
    rejects = [r for r in results if not r.get("ok")]
    assert len(successes) == 1
    assert len(rejects) == 1
    assert "指纹" in rejects[0]["error"]

    with get_db(db_path) as conn:
        batch_rows = conn.execute(
            "SELECT COUNT(*) c FROM 回测批次 WHERE 指纹=?", ("fp-contend-001",)
        ).fetchone()["c"]
        edge_rows = conn.execute(
            "SELECT COUNT(*) c FROM 批次边 WHERE 指纹=?", ("fp-contend-001",)
        ).fetchone()["c"]
        batch = conn.execute(
            "SELECT 期望边数 FROM 回测批次 WHERE 指纹=?", ("fp-contend-001",)
        ).fetchone()

    # 只落一批，且该批边数齐套，无重复边
    assert batch_rows == 1
    assert edge_rows == batch["期望边数"]


def test_concurrent_fault_injection_never_loses_edges(tmp_path, monkeypatch):
    """争用叠加切批故障：要么全边成批，要么整批回退沉归档，绝不留半边现行批。"""
    from app.db import get_db

    db_path = make_fresh_db(tmp_path, monkeypatch)
    results, errors = _concurrent_same_fingerprint(
        db_path, "fp-contend-fault", "partial", monkeypatch
    )

    assert not errors
    # 故障下两笔都不许带着半边成功
    assert all(not r.get("ok") for r in results)

    with get_db(db_path) as conn:
        live_batches = conn.execute(
            "SELECT COUNT(*) c FROM 回测批次 WHERE 指纹=?", ("fp-contend-fault",)
        ).fetchone()["c"]
        live_edges = conn.execute(
            "SELECT COUNT(*) c FROM 批次边 WHERE 指纹=?", ("fp-contend-fault",)
        ).fetchone()["c"]
        archived = conn.execute(
            "SELECT COUNT(*) c FROM 批次边归档 WHERE 指纹=?", ("fp-contend-fault",)
        ).fetchone()["c"]

    # 现行表零残留；失败的残边全部沉归档
    assert live_batches == 0
    assert live_edges == 0
    assert archived >= 1


def test_cross_table_writes_share_one_ticket_and_stay_conserved(tmp_path, monkeypatch):
    """跨表双写同票：批次、边、权益点同生，任何现行批都满足边数=期望边数。"""
    from app.db import get_db
    from services import 回测 as bt_svc

    db_path = make_fresh_db(tmp_path, monkeypatch)
    with get_db(db_path) as conn:
        ok = bt_svc.run_backtest_batch(conn, 1, 1, None, fingerprint="fp-ticket-001")
        assert ok["ok"] is True
        bid = ok["batch_id"]
        batch = conn.execute(
            "SELECT * FROM 回测批次 WHERE id=?", (bid,)
        ).fetchone()
        edge_count = conn.execute(
            "SELECT COUNT(*) c FROM 批次边 WHERE 回测批次_id=?", (bid,)
        ).fetchone()["c"]
        equity_count = conn.execute(
            "SELECT COUNT(*) c FROM 权益点 WHERE 回测批次_id=?", (bid,)
        ).fetchone()["c"]

    # 同票：边与权益点挂同一批次；守恒：边数等于批次声明的期望边数
    assert batch["指纹"] == "fp-ticket-001"
    assert edge_count == batch["期望边数"]
    assert equity_count >= 1
    # 全库守恒巡检：现行批不存在任何缺边批
    with get_db(db_path) as conn:
        orphans = conn.execute(
            """SELECT b.id FROM 回测批次 b
               LEFT JOIN (SELECT 回测批次_id, COUNT(*) c FROM 批次边 GROUP BY 回测批次_id) e
               ON e.回测批次_id = b.id
               WHERE COALESCE(e.c, 0) <> b.期望边数"""
        ).fetchall()
    assert orphans == []
