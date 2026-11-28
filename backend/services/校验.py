"""入参校验与 API 守卫辅助。"""
from __future__ import annotations

from app.db import rows_to_list


def require_fields(body: dict, fields: list[str]) -> tuple[bool, str]:
    for f in fields:
        if f not in body or body[f] in (None, ""):
            return False, f"缺少字段 {f}"
    return True, ""


def positive_int(value, name: str = "值") -> tuple[bool, str, int]:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return False, f"{name}须为整数", 0
    if n <= 0:
        return False, f"{name}须大于零", 0
    return True, "", n


def finite_float(value, name: str = "值") -> tuple[bool, str, float]:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return False, f"{name}须为数字", 0.0
    if x != x:
        return False, f"{name}无效", 0.0
    return True, "", x


def sanitize_direction(raw: str) -> str:
    if raw in ("多", "买", "long", "BUY"):
        return "多"
    if raw in ("空", "卖", "short", "SELL"):
        return "空"
    return "多"


def sanitize_offset(raw: str) -> str:
    if raw in ("开", "open", "OPEN"):
        return "开"
    if raw in ("平", "close", "CLOSE"):
        return "平"
    return "开"


def audit_batch_edge_rows(conn) -> list[dict]:
    """逐批以边表行数核账，绝不采信批次头状态灯。"""
    cur = conn.execute(
        """SELECT b.id, b.批次号, b.指纹, b.状态, b.期望边数, b.拒因,
                  COALESCE(e.边数, 0) AS 边数,
                  (COALESCE(e.边数, 0) = b.期望边数 AND b.期望边数 > 0) AS 齐套,
                  (b.期望边数 - COALESCE(e.边数, 0)) AS 缺口
           FROM 回测批次 b
           LEFT JOIN (SELECT 回测批次_id, COUNT(*) 边数
                      FROM 批次边 GROUP BY 回测批次_id) e
             ON e.回测批次_id = b.id
           ORDER BY b.id"""
    )
    rows = rows_to_list(cur)
    for r in rows:
        r["齐套"] = bool(r["齐套"])
    return rows


def audit_batch_edges(conn) -> dict:
    """校验摘要：批数、边表行数、齐套灯同数；有缺边即判红，禁止假绿。"""
    rows = audit_batch_edge_rows(conn)
    total = len(rows)
    complete_rows = [r for r in rows if r["齐套"]]
    half_rows = [r for r in rows if not r["齐套"]]
    complete_edge_rows = sum(r["边数"] for r in complete_rows)
    half_edge_rows = sum(r["边数"] for r in half_rows)
    archived = list_archived_residual_edges(conn)
    return {
        "total_batches": total,
        "complete_batches": len(complete_rows),
        "half_batches": len(half_rows),
        "complete_edge_rows": complete_edge_rows,
        "half_edge_rows": half_edge_rows,
        "archived_edge_rows": len(archived),
        "齐套": len(half_rows) == 0 and total > 0,
        "all_complete": len(half_rows) == 0 and total > 0,
        "half_batch_codes": [r["批次号"] for r in half_rows],
    }


def list_archived_residual_edges(conn) -> list[dict]:
    """归档残边读口：独立于现行全边集，两轨读引用不同。"""
    cur = conn.execute(
        """SELECT id, 回测批次_id, 批次号, 序号, 边码, 指纹, 拒因, 归档时刻
           FROM 批次边归档 ORDER BY id DESC"""
    )
    return rows_to_list(cur)