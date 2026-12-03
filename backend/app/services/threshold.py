"""阈值配置领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

阈值配置的「阈值参数 / 生效范围」也可作为同级类别复核区间的来源，
在阈值记录上执行同级分差核验动作时直接驱动候选单生成。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ThresholdService(BaseModuleService):
    MODULE = "threshold"
    ENTITY = "阈值配置"
    OPERATION_TERM = "确认阈值"
    ACTION_HOLD = None
    LIST_FIELDS = ["配置名称", "阈值参数", "生效范围", "最后修改", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["配置名称", "阈值参数", "生效范围"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认阈值": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    SIBLING_ACTIONS = {
        "核验同级分差", "同级分差核验", "生成候选复核单", "同级复核",
        "执行同级复核", "自动分流", "设置复核区间",
    }

    def _create_entry(self, values: dict[str, Any]):
        entry, missing = super()._create_entry(values)
        # 阈值配置登记时若携带两项评分，也立即按该阈值驱动同级分流。
        if entry is not None and not missing:
            from app.services.sibling_review import engine

            if engine.extract_candidates(values):
                result = engine.prepare({**values, "threshold_id": entry.get("id")})
                tickets = result.get("tickets") or ([result["ticket"]] if result.get("ticket") else [])
                entry["生成候选单IDs"] = [ticket.get("id") for ticket in tickets]
                entry["最近候选单"] = tickets[0].get("工单编号") if tickets else None
        return entry, missing

    def _run_action(
        self,
        entry_id: int,
        action: str,
        payload: Any | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action in self.SIBLING_ACTIONS:
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            from app.services.sibling_review import engine

            values: dict[str, Any] = {}
            if payload is not None and isinstance(getattr(payload, "values", None), dict):
                values.update(payload.values)
            body = dict(values)
            body.setdefault("threshold_id", entry_id)
            body.setdefault("scope", entry.get("生效范围"))
            result = engine.prepare(body)
            ticket = result.get("ticket")
            if ticket is None:
                return None, result.get("message", "未生成候选复核单")
            return ticket, result.get("message", "已生成候选复核单")
        return super()._run_action(entry_id, action, payload)
