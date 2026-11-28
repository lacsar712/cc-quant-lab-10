# -*- coding: utf-8 -*-
"""quant-10 批边同生：事故夹具装载助手（仅供测试使用）。

事故形态：十二笔回测批、仅七笔边表齐套、五笔半边。
半边批次的指纹禁止回刷，残边沉归档，现行读口只许看到全边批。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "fixtures" / "batch_edge_half.json"


def load_accident_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def make_fresh_db(tmp_path, monkeypatch):
    """初始化独立临时库并完成种子，返回数据库路径。"""
    db_file = tmp_path / "edge_test.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    from app.db import init_db
    from app.seed import seed_database

    init_db(str(db_file))
    seed_database(str(db_file))
    return str(db_file)


def seed_accident(db_path: str) -> dict:
    """把事故夹具直接落到边表：12 批、7 齐套、5 半边（残边只入边表，不入归档）。

    这是对“切批争用丢边”事故现场的忠实复刻，不经过正常写口，
    用于验证读口与校验服务面对脏现场时不得假绿。
    """
    from app.db import get_db

    data = load_accident_fixture()
    with get_db(db_path) as conn:
        for item in data["batches"]:
            conn.execute(
                """INSERT INTO 回测批次
                   (批次号, 策略_id, 品种_id, 起始资金, 状态, 指纹, 期望边数, 拒因)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    item["批次号"],
                    data["seed_strategy_id"],
                    data["seed_symbol_id"],
                    item["起始资金"],
                    "完成" if item["齐套"] else "排队",
                    item["指纹"],
                    item["期望边数"],
                    item["拒因"],
                ),
            )
            bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            for seq in range(1, item["实写边数"] + 1):
                conn.execute(
                    """INSERT INTO 批次边
                       (回测批次_id, 序号, 边码, 指纹)
                       VALUES (?,?,?,?)""",
                    (bid, seq, f"{item['批次号']}-E{seq:02d}", item["指纹"]),
                )
    return data
