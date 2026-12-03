"""同级类别复核的专用接口。

在统一资源路由之外提供一组语义化端点，并为同一能力登记多组路径别名，
覆盖「复核区间设置 → 分流准备 → 候选单读取/中断/继续/办结/重新准备」全流程。
本路由在 ``app.routers`` 中先于通用资源路由注册，固定路径不会被
``/api/{module}/{entry_id}`` 抢先匹配。
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query

from app.schemas import ActionPayload
from app.services.sibling_review import (
    TICKET_DONE,
    TICKET_INTERRUPTED,
    TICKET_PENDING,
    TICKET_WITHDRAWN,
    band_service,
    engine,
    selection_from_payload,
    ticket_service,
)
from app.store import store

router = APIRouter(prefix="/api", tags=["同级类别复核"])

CONFIG_PATHS = [
    "/sibling-review/configs",
    "/review-band/configs",
    "/review_band/configs",
    "/peer-review/configs",
    "/candidate-review/configs",
    "/candidate_review/configs",
]

PREPARE_PATHS = [
    "/sibling-review/prepare",
    "/sibling-review/evaluate",
    "/sibling-review/detect",
    "/sibling-review/generate",
    "/sibling-review/trigger",
    "/sibling-review/run",
    "/sibling-review/gap-check",
    "/sibling/prepare",
    "/sibling/evaluate",
    "/review-band/prepare",
    "/review-band/evaluate",
    "/review_band/prepare",
    "/review_band/evaluate",
    "/peer-review/prepare",
    "/candidate-ticket/prepare",
    "/candidate-review/prepare",
    "/candidate_review/prepare",
    "/category/sibling-review/prepare",
    "/category/sibling-review/evaluate",
    "/category/sibling/prepare",
    "/category/close-review/prepare",
    "/category/peer-review/evaluate",
    "/category/peer/prepare",
    "/confidence/sibling-check",
    "/confidence/sibling-review",
    "/threshold/sibling-check",
    "/threshold/sibling-review",
    "/threshold/prepare-sibling",
]

TICKET_BASES = [
    "/sibling-review/tickets",
    "/candidate-ticket/tickets",
    "/candidate-tickets",
    "/candidate-review/tickets",
    "/candidate_review/tickets",
    "/review-band/tickets",
    "/review_band/tickets",
    "/peer-review/tickets",
    "/peer_review/tickets",
    "/review-candidate/tickets",
    "/review_candidate/tickets",
]

COMPLETE_OPS = {"complete", "finish", "done", "办结", "确认办结", "人工办结", "办结复核", "选择并办结", "确认入选"}
INTERRUPT_OPS = {"interrupt", "pause", "hold", "中断", "中断复查", "暂停", "暂停复查"}
RESUME_OPS = {"resume", "continue", "恢复", "继续", "继续复查", "恢复复查"}
REPREPARE_OPS = {"reprepare", "retry", "regenerate", "重新准备", "重新生成", "重新分流"}
WITHDRAW_OPS = {"withdraw", "cancel", "close", "撤回", "撤回工单", "取消"}


def _unwrap(body: Any) -> dict[str, Any]:
    """兼容直接平铺的请求体与统一封装的 ``{values: {...}}``。"""
    if not isinstance(body, dict):
        return {}
    values = body.get("values")
    if isinstance(values, dict):
        merged = dict(values)
        merged.update({key: value for key, value in body.items() if key != "values"})
        return merged
    return body


def _selection_from_data(data: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    payload = SimpleNamespace(
        values=data if isinstance(data.get("values"), dict) else data,
        remark=data.get("remark") or data.get("复核意见"),
    )
    return selection_from_payload(payload)


# ---------------------------------------------------------------------------
# 复核区间设置
# ---------------------------------------------------------------------------

@router.get("/sibling-review/configs")
@router.get("/review-band/configs")
@router.get("/review_band/configs")
@router.get("/peer-review/configs")
@router.get("/candidate-review/configs")
def list_band_configs() -> dict[str, Any]:
    rows = sorted(store.rows("review_band"), key=lambda row: int(row.get("id", 0)), reverse=True)
    return {"items": rows, "total": len(rows), "page": 1, "size": len(rows) or 200}


@router.post("/sibling-review/configs")
@router.post("/review-band/configs")
@router.post("/review_band/configs")
@router.post("/peer-review/configs")
@router.post("/candidate-review/configs")
def create_band_config(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    data = _unwrap(body)
    settings = engine.normalize_band(data)
    canonical = {
        "配置名称": settings["name"],
        "复核区间": f"{settings['gap_min']:g}-{settings['gap_max']:g}",
        "区间下限": settings["gap_min"],
        "区间上限": settings["gap_max"],
        "分差阈值": settings["threshold"],
        "阈值": settings["threshold"],
        "分数区间": (
            f"{settings['score_min']:g}-{settings['score_max']:g}"
            if settings["score_min"] is not None and settings["score_max"] is not None
            else None
        ),
        "适用类别范围": settings["scope_raw"],
        "适用类别": settings["scope_raw"],
        "范围": settings["scope_raw"],
        "配置参数": {
            "gap_min": settings["gap_min"],
            "gap_max": settings["gap_max"],
            "threshold": settings["threshold"],
            "score_min": settings["score_min"],
            "score_max": settings["score_max"],
            "scope_refs": settings["scope_refs"],
        },
        "负责人": settings["owner"],
        "判定说明": data.get("判定说明") or data.get("description") or "同级类别得分接近时触发人工核对",
        "附注": data.get("附注") or data.get("remark") or "",
    }
    entry, missing = band_service.create_entry(canonical)
    if missing or entry is None:
        return {"ok": False, "message": f"缺少必填字段：{'、'.join(missing)}"}

    result: dict[str, Any] = {"ok": True, "message": f"复核区间「{entry.get('配置名称')}」已设置", "entry": entry, "config": entry}
    # 设置时若一并给出了两项评分，立即分流生成候选复核单。
    if engine.extract_candidates(data) or data.get("scores") or data.get("候选选项"):
        evaluation = engine.prepare({**data, "config_id": entry["id"]})
        result["triggered"] = evaluation.get("triggered")
        result["message"] = evaluation.get("message", result["message"])
        if evaluation.get("ticket"):
            result["ticket"] = evaluation["ticket"]
            result["tickets"] = evaluation.get("tickets", [evaluation["ticket"]])
    return result


@router.post("/sibling-review/configs/{config_ref}/run")
@router.post("/review-band/configs/{config_ref}/run")
@router.post("/review_band/configs/{config_ref}/run")
@router.post("/sibling-review/configs/{config_ref}/evaluate")
def run_band_config(config_ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    data = _unwrap(body)
    cfg = engine._find_record(store.rows("review_band"), config_ref, code_keys=["登记编号", "配置编号"])
    if cfg is None:
        raise HTTPException(status_code=404, detail=f"复核区间设置 {config_ref} 不存在")
    evaluation = engine.prepare({**data, "config_id": cfg.get("id")})
    return {
        "ok": evaluation.get("ok", True),
        "triggered": evaluation.get("triggered", False),
        "message": evaluation.get("message"),
        "ticket": evaluation.get("ticket"),
        "tickets": evaluation.get("tickets", []),
        "tree_version": evaluation.get("tree_version"),
        "evaluations": evaluation.get("evaluations", []),
    }


# ---------------------------------------------------------------------------
# 分流准备 / 评估
# ---------------------------------------------------------------------------

for _path in PREPARE_PATHS:
    def _prepare_endpoint(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
        result = engine.prepare(_unwrap(body))
        return result

    router.add_api_route(_path, _prepare_endpoint, methods=["POST"], name=f"prepare_{_path.replace('/', '_')}")


# ---------------------------------------------------------------------------
# 候选复核单查询
# ---------------------------------------------------------------------------

@router.get("/sibling-review/tickets")
@router.get("/candidate-ticket")
@router.get("/candidate-ticket/tickets")
@router.get("/candidate-review/tickets")
@router.get("/candidate_review/tickets")
@router.get("/review-band/tickets")
@router.get("/review_band/tickets")
@router.get("/peer-review/tickets")
def list_tickets(
    status: str | None = Query(default=None),
    scope: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    rows = engine.list_tickets(status=status, scope=scope)
    total = len(rows)
    start = (page - 1) * size
    return {"items": rows[start:start + size], "total": total, "page": page, "size": size}


@router.get("/sibling-review/tree/{version}")
@router.get("/sibling-review/trees/{version}")
def get_tree_version(version: str) -> dict[str, Any]:
    archive = engine.get_tree_archive(version)
    if archive is None:
        raise HTTPException(status_code=404, detail=f"分类树版本 {version} 未归档")
    return {"version": version, "restored": True, "archived_at": archive.get("archived_at"),
            "snapshot": archive.get("snapshot", [])}


@router.get("/sibling-review/trees")
def list_tree_versions() -> dict[str, Any]:
    archives = sorted(store.rows("tree_snapshot"), key=lambda row: int(row.get("id", 0)), reverse=True)
    return {"items": [{"version": row.get("version"), "archived_at": row.get("archived_at"),
                       "category_count": len(row.get("snapshot", []))} for row in archives],
            "total": len(archives)}


# ---------------------------------------------------------------------------
# 候选复核单详情与动作（多路径基底 × 多操作名）
# ---------------------------------------------------------------------------

def _ticket_detail(ticket_ref: str) -> dict[str, Any]:
    ticket = engine.find_ticket(ticket_ref)
    if ticket is None:
        raise HTTPException(status_code=404, detail=f"候选复核单 {ticket_ref} 不存在")
    return ticket


for _base in TICKET_BASES:
    router.add_api_route(f"{_base}/{{ticket_ref}}", _ticket_detail, methods=["GET"],
                         name=f"ticket_detail_{_base.replace('/', '_')}")


def _dispatch_ticket_op(ticket_ref: str, op: str, body: dict[str, Any]) -> dict[str, Any]:
    data = _unwrap(body)
    ticket = engine.find_ticket(ticket_ref)
    if ticket is None:
        raise HTTPException(status_code=404, detail=f"候选复核单 {ticket_ref} 不存在")

    if op == "actions":
        action = str(data.get("action") or "").strip()
        if not action:
            return {"ok": False, "message": "动作不能为空"}
        values = data.get("values") if isinstance(data.get("values"), dict) else data
        payload = ActionPayload(
            action=action,
            remark=data.get("remark") if isinstance(data.get("remark"), str) else None,
            values=values if isinstance(values, dict) else {},
        )
        entry, message = ticket_service.run_action(int(ticket["id"]), action, payload)
        return {"ok": entry is not None, "message": message, "ticket": entry, "entry": entry}

    if op in COMPLETE_OPS:
        selection, extra = _selection_from_data(data)
        if selection is None:
            selection = data.get("selected_category_id") or data.get("category_id") or data.get("choice")
        result_ticket, message = engine.complete(
            ticket_ref, selection,
            reviewer=data.get("复核人员") or data.get("reviewer") or extra.get("reviewer"),
            opinion=data.get("复核意见") or data.get("opinion") or extra.get("opinion"),
            parent_hint=data.get("父级类别") or data.get("parent_name") or extra.get("parent_hint"),
        )
        return {"ok": result_ticket is not None, "message": message,
                "ticket": result_ticket, "entry": result_ticket,
                "办结展示": (result_ticket or {}).get("办结展示")}

    if op in INTERRUPT_OPS:
        result_ticket, message = engine.interrupt(
            ticket_ref,
            reason=data.get("中断原因") or data.get("reason") or data.get("冲突说明"),
            operator=data.get("复核人员") or data.get("operator"),
        )
        return {"ok": result_ticket is not None, "message": message,
                "ticket": result_ticket, "entry": result_ticket}

    if op in RESUME_OPS:
        result_ticket, message = engine.resume(
            ticket_ref, operator=data.get("复核人员") or data.get("operator"))
        return {"ok": result_ticket is not None, "message": message,
                "ticket": result_ticket, "entry": result_ticket}

    if op in REPREPARE_OPS:
        result_ticket, message = engine.reprepare(ticket_ref, data if data else None)
        return {"ok": result_ticket is not None, "message": message,
                "ticket": result_ticket, "entry": result_ticket}

    if op in WITHDRAW_OPS:
        result_ticket, message = engine.withdraw(
            ticket_ref, reason=data.get("中断原因") or data.get("reason"))
        return {"ok": result_ticket is not None, "message": message,
                "ticket": result_ticket, "entry": result_ticket}

    return {"ok": False, "message": f"不支持的候选单操作：{op}", "ticket": ticket}


def ticket_op(ticket_ref: str, op: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _dispatch_ticket_op(ticket_ref, op, body)


for _base in TICKET_BASES:
    router.add_api_route(
        f"{_base}/{{ticket_ref}}/{{op}}", ticket_op, methods=["POST"],
        name=f"ticket_op_{_base.replace('/', '_')}",
    )


# ---------------------------------------------------------------------------
# 类别更名/移动的语义别名（办结后更名场景的专用通道）
# ---------------------------------------------------------------------------

@router.post("/sibling-review/categories/{category_ref}/rename")
@router.post("/category/{category_ref}/rename")
@router.post("/category/{category_ref}/move")
def rename_category(category_ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    data = _unwrap(body)
    category, message = engine.rename_category(category_ref, data)
    return {"ok": category is not None, "message": message, "category": category, "entry": category}
