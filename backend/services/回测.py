"""回测批调度与权益曲线写入。

批边同生同灭（quant-10）：
- 一个写口事务内同时落 回测批次头 / 批次边 / 权益点，任一失败整批回退；
- 指纹幂等：同一指纹重投一律拒绝，禁止双成、禁止半边回刷；
- 残边沉 批次边归档 留审计痕，现行表永不保留缺边批；
- 读口分列：全边批走现行读口，缺边批只在半边读口/归档可见，两轨不可对倒。
"""
from __future__ import annotations

import os
import random
from datetime import datetime

from app.config import Config
from app.db import rows_to_list

from services import 品种 as sym_svc
from services import 策略 as strat_svc


def _batch_code() -> str:
    return "BT" + datetime.now().strftime("%Y%m%d%H%M%S") + str(random.randint(100, 999))


def _edge_budget(bars: list[dict], slow: int) -> int:
    """每根可计算 K 线对应一条边，边数与权益点同票。"""
    return sum(1 for i in range(len(bars)) if i >= slow and i > 0)


def _begin_immediate(conn) -> None:
    # 切批双刀争用：以 IMMEDIATE 抢写锁，配合 busy_timeout，把并发写串行化
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("BEGIN IMMEDIATE")


def _archive_residual_edges(db_path: str | None, rows, code: str, fingerprint: str | None, reason: str) -> int:
    """残边沉归档：用独立连接/独立事务落审计痕，不受主写口回滚影响。"""
    if not rows:
        return 0
    from app.db import get_db

    payload = [
        (None, code, r["序号"], r["边码"], r["指纹"] or fingerprint, reason)
        for r in rows
    ]
    with get_db(db_path) as arc_conn:
        arc_conn.executemany(
            """INSERT INTO 批次边归档 (回测批次_id, 批次号, 序号, 边码, 指纹, 拒因)
               VALUES (?,?,?,?,?,?)""",
            payload,
        )
    return len(payload)


def run_backtest_batch(
    conn,
    strategy_id: int,
    symbol_id: int,
    capital: float | None = None,
    fingerprint: str | None = None,
) -> dict:
    strat = strat_svc.get_strategy(conn, strategy_id)
    sym = sym_svc.get_symbol(conn, symbol_id)
    if not strat or not sym:
        return {"ok": False, "error": "策略或品种不存在"}
    bars = sym_svc.list_klines(conn, symbol_id, limit=200)
    if len(bars) < 10:
        return {"ok": False, "error": "K线样本不足，请先装载品种"}

    fp = fingerprint or ("fp-" + _batch_code())
    # 指纹幂等：现行批与归档残边命中同一指纹一律拒回刷
    hit_live = conn.execute(
        "SELECT id FROM 回测批次 WHERE 指纹=?", (fp,)
    ).fetchone()
    hit_arch = conn.execute(
        "SELECT 1 FROM 批次边归档 WHERE 指纹=? LIMIT 1", (fp,)
    ).fetchone()
    if hit_live or hit_arch:
        return {"ok": False, "error": f"指纹 {fp} 已存在，禁止重复回刷", "fingerprint": fp}

    start_cap = float(capital or Config.DEFAULT_CAPITAL)
    code = _batch_code()
    params = strat.get("参数对象") or {}
    fast = int(params.get("fast", 5))
    slow = int(params.get("slow", 20))
    expected_edges = _edge_budget(bars, slow)
    fault = os.environ.get("QUANT_EDGE_FAULT", "")

    _begin_immediate(conn)
    # 持写锁后在事务内复检指纹：并发双刀的第二刀在此被干净拦截，不依赖 UNIQUE 报错
    locked_hit = conn.execute(
        "SELECT id FROM 回测批次 WHERE 指纹=?", (fp,)
    ).fetchone()
    if locked_hit:
        conn.rollback()
        return {"ok": False, "error": f"指纹 {fp} 已存在，禁止重复回刷", "fingerprint": fp}
    bid = None
    try:
        conn.execute(
            """INSERT INTO 回测批次
               (批次号, 策略_id, 品种_id, 起始资金, 状态, 指纹, 期望边数)
               VALUES (?,?,?,?,'运行中',?,?)""",
            (code, strategy_id, symbol_id, start_cap, fp, expected_edges),
        )
        bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        equity = start_cap
        peak = start_cap
        max_dd = 0.0
        wins = 0
        trades = 0
        closes = [b["收"] for b in bars]
        edge_seq = 0
        for i in range(len(closes)):
            if i >= slow and i > 0:
                ma_f = sum(closes[i - fast : i]) / fast
                ma_s = sum(closes[i - slow : i]) / slow
                signal = 1 if ma_f > ma_s else -1
                ret = (closes[i] - closes[i - 1]) / closes[i - 1] * signal
                equity *= 1 + ret * 0.35
                trades += 1
                if ret > 0:
                    wins += 1
                edge_seq += 1
                # 批次边与权益点同票同生
                conn.execute(
                    """INSERT INTO 批次边 (回测批次_id, 序号, 边码, 指纹)
                       VALUES (?,?,?,?)""",
                    (bid, edge_seq, f"{code}-E{edge_seq:02d}", fp),
                )
                # 故障注入：切批争用在落边中途打断，强制走半批回退
                if fault == "partial" and edge_seq == max(1, expected_edges // 2):
                    raise RuntimeError("切批争用：边写入被打断")
            peak = max(peak, equity)
            dd = (peak - equity) / peak if peak else 0
            max_dd = max(max_dd, dd)
            conn.execute(
                """INSERT INTO 权益点 (回测批次_id, 序号, 时间, 净值, 持仓市值)
                   VALUES (?,?,?,?,?)""",
                (bid, i + 1, bars[i]["时间"], round(equity, 2), round(equity * 0.3, 2)),
            )

        if edge_seq != expected_edges:
            raise RuntimeError(f"边数不齐：期望{expected_edges}实写{edge_seq}")

        win_rate = (wins / trades) if trades else 0
        conn.execute(
            """UPDATE 回测批次
               SET 结束资金=?, 状态='完成', 胜率=?, 最大回撤=?, 拒因=NULL WHERE id=?""",
            (round(equity, 2), round(win_rate, 4), round(max_dd, 4), bid),
        )
        conn.commit()
    except Exception as exc:
        reason = f"半批整批回退：{exc}"
        # 回滚前先取出残边快照，再用独立事务沉归档，保住审计痕
        residual = []
        if bid is not None:
            residual = conn.execute(
                "SELECT 序号, 边码, 指纹 FROM 批次边 WHERE 回测批次_id=? ORDER BY 序号",
                (bid,),
            ).fetchall()
        conn.rollback()
        archived = _archive_residual_edges(Config.database(), residual, code, fp, reason)
        return {
            "ok": False,
            "error": reason,
            "reason": reason,
            "fingerprint": fp,
            "archived_edges": archived,
        }

    return {
        "ok": True,
        "batch_id": bid,
        "batch_code": code,
        "fingerprint": fp,
        "expected_edges": expected_edges,
        "start_capital": start_cap,
        "end_capital": round(equity, 2),
        "win_rate": round(win_rate, 4),
        "max_drawdown": round(max_dd, 4),
    }


_BATCH_EDGE_COLUMNS = """
           b.id, b.批次号, b.策略_id, b.品种_id, b.起始资金, b.结束资金,
           b.状态, b.胜率, b.最大回撤, b.运行时刻, b.指纹, b.期望边数, b.拒因,
           s.名称 AS 策略名, p.代码 AS 品种代码,
           COALESCE(e.边数, 0) AS 边数,
           (COALESCE(e.边数, 0) = b.期望边数 AND b.期望边数 > 0) AS 齐套
"""


def _batch_edge_base() -> str:
    return (
        "FROM 回测批次 b "
        "JOIN 策略 s ON s.id = b.策略_id "
        "JOIN 品种 p ON p.id = b.品种_id "
        "LEFT JOIN (SELECT 回测批次_id, COUNT(*) 边数 FROM 批次边 GROUP BY 回测批次_id) e "
        "ON e.回测批次_id = b.id "
    )


def list_complete_batches(conn) -> list[dict]:
    """现行读口：只返回边表行数=期望边数的全边批。"""
    cur = conn.execute(
        f"""SELECT {_BATCH_EDGE_COLUMNS}
            {_batch_edge_base()}
            WHERE COALESCE(e.边数, 0) = b.期望边数 AND b.期望边数 > 0
            ORDER BY b.id DESC"""
    )
    return [_normalize_batch_row(r) for r in rows_to_list(cur)]


def list_half_batches(conn) -> list[dict]:
    """半边读口：边表行数<期望边数的缺边批，带半批拒因。"""
    cur = conn.execute(
        f"""SELECT {_BATCH_EDGE_COLUMNS}
            {_batch_edge_base()}
            WHERE COALESCE(e.边数, 0) < b.期望边数 OR b.期望边数 = 0
            ORDER BY b.id DESC"""
    )
    return [_normalize_batch_row(r) for r in rows_to_list(cur)]


def _normalize_batch_row(row: dict) -> dict:
    row["齐套"] = bool(row["齐套"])
    return row


def list_batches(conn) -> list[dict]:
    """页面列表默认走全边读口（现行列只读全边批）。"""
    return list_complete_batches(conn)


def batch_queue_ledger(conn) -> dict:
    """队列账册：齐套灯、批数、边表行数同数，供队列详情与校验对账。"""
    total = conn.execute("SELECT COUNT(*) c FROM 回测批次").fetchone()["c"]
    complete_rows = conn.execute(
        """SELECT COUNT(*) c FROM (
               SELECT b.id FROM 回测批次 b
               JOIN (SELECT 回测批次_id, COUNT(*) c FROM 批次边 GROUP BY 回测批次_id) e
                 ON e.回测批次_id = b.id AND e.c = b.期望边数
               WHERE b.期望边数 > 0)"""
    ).fetchone()["c"]
    half = total - complete_rows
    complete_edge_rows = conn.execute(
        """SELECT COALESCE(SUM(e.c),0) s FROM (
               SELECT b.id, b.期望边数 FROM 回测批次 b
               JOIN (SELECT 回测批次_id, COUNT(*) c FROM 批次边 GROUP BY 回测批次_id) e
                 ON e.回测批次_id = b.id AND e.c = b.期望边数
               WHERE b.期望边数 > 0) d
           JOIN (SELECT 回测批次_id, COUNT(*) c FROM 批次边 GROUP BY 回测批次_id) e
             ON e.回测批次_id = d.id"""
    ).fetchone()["s"]
    archived = conn.execute("SELECT COUNT(*) c FROM 批次边归档").fetchone()["c"]
    return {
        "total_batches": total,
        "complete_batches": complete_rows,
        "half_batches": half,
        "complete_edge_rows": complete_edge_rows,
        "archived_edge_rows": archived,
        "齐套灯": half == 0 and total > 0,
    }


def list_edges(conn, batch_id: int) -> list[dict]:
    """边表卡片：单批边表行。"""
    cur = conn.execute(
        """SELECT id, 回测批次_id, 序号, 边码, 指纹, 写入时刻
           FROM 批次边 WHERE 回测批次_id=? ORDER BY 序号""",
        (batch_id,),
    )
    return rows_to_list(cur)


def list_archived_edges(conn) -> list[dict]:
    """归档读口：残边审计轨，与现行全边轨读引用不同。"""
    cur = conn.execute(
        """SELECT id, 回测批次_id, 批次号, 序号, 边码, 指纹, 拒因, 归档时刻
           FROM 批次边归档 ORDER BY id DESC"""
    )
    return rows_to_list(cur)


def batch_equity_curve(conn, batch_id: int) -> list[dict]:
    cur = conn.execute(
        """SELECT 序号, 时间, 净值, 持仓市值 FROM 权益点
           WHERE 回测批次_id=? ORDER BY 序号""",
        (batch_id,),
    )
    return rows_to_list(cur)
