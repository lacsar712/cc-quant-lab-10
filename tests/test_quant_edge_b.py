# -*- coding: utf-8 -*-
"""失败测乙（校验服务）：校验把缺边影误标十二齐绿 —— 这支再红。

校验服务必须独立以边表行数核账，不得只信批次头的状态灯：
- 12 批里 5 批缺边时，齐套摘要必须判红（齐套=False）；
- 校验摘要的批数、边表行数、队列灯须同数；
- 残边（归档）必须单独列示，不得计入齐套；
- 两轨（现行全边集 vs 归档残边集）读引用不同，结果禁止对倒。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests._edge_fixture_util import load_accident_fixture, make_fresh_db, seed_accident


def test_validation_flags_half_edge_batches_red(tmp_path, monkeypatch):
    """七边十二批：校验摘要不得把缺边影误标成十二齐绿。"""
    from app.db import get_db
    from services import 校验 as val_svc

    db_path = make_fresh_db(tmp_path, monkeypatch)
    fx = seed_accident(db_path)

    with get_db(db_path) as conn:
        summary = val_svc.audit_batch_edges(conn)

    # 总数对得上夹具
    assert summary["total_batches"] == fx["total_batches"] == 12
    assert summary["complete_batches"] == fx["complete_batches"] == 7
    assert summary["half_batches"] == 5
    # 关键：有缺边就必须判红，禁止假绿
    assert summary["齐套"] is False
    assert summary["all_complete"] is False


def test_validation_counts_edge_rows_not_batch_status(tmp_path, monkeypatch):
    """校验以边表行数为准：半边批次即使状态灯写着完成，也必须被揪出。"""
    from app.db import get_db
    from services import 校验 as val_svc

    db_path = make_fresh_db(tmp_path, monkeypatch)
    seed_accident(db_path)

    # 人为把半边批的批次头刷成“完成”，模拟状态灯与边表脱节的假绿现场
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE 回测批次 SET 状态='完成' WHERE 批次号 IN (?,?,?,?,?)",
            ("BT-FIX-008", "BT-FIX-009", "BT-FIX-010", "BT-FIX-011", "BT-FIX-012"),
        )
        summary = val_svc.audit_batch_edges(conn)
        per_batch = val_svc.audit_batch_edge_rows(conn)

    assert summary["齐套"] is False
    assert summary["half_batches"] == 5
    red_rows = [r for r in per_batch if r["齐套"] is False]
    assert len(red_rows) == 5
    for row in red_rows:
        assert row["边数"] < row["期望边数"]
        assert row["缺口"] == row["期望边数"] - row["边数"] > 0


def test_archived_residual_edges_excluded_from_complete_set(tmp_path, monkeypatch):
    """残边沉归档：归档边不得计入现行齐套集，两轨分列且不可对倒。"""
    from app.db import get_db
    from services import 回测 as bt_svc
    from services import 校验 as val_svc

    db_path = make_fresh_db(tmp_path, monkeypatch)
    seed_accident(db_path)

    # 先走一次故障写口，制造一笔沉归档的残边
    monkeypatch.setenv("QUANT_EDGE_FAULT", "partial")
    with get_db(db_path) as conn:
        bt_svc.run_backtest_batch(conn, 1, 1, None, fingerprint="fp-arch-001")
        summary = val_svc.audit_batch_edges(conn)
        archived = val_svc.list_archived_residual_edges(conn)
        live = bt_svc.list_complete_batches(conn)

    # 归档有残边，但现行齐套集仍是原来的 7 批，数字不被污染
    assert len(archived) >= 1
    assert summary["complete_batches"] == 7
    assert len(live) == 7
    # 两轨读引用不同：归档轨记录残边指纹，现行齐套轨不得含该指纹，两轨不可对倒
    live_fps = {row["指纹"] for row in live}
    archived_fps = {row["指纹"] for row in archived}
    assert "fp-arch-001" in archived_fps
    assert "fp-arch-001" not in live_fps
    assert not (live_fps & archived_fps)
