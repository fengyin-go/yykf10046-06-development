"""置信度规则领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

同级复核场景下，已确认的置信度规则按「适用类别」圈定同级范围，
用「最低阈值」承载两项分差的配置门槛（分差低于门槛即生成候选复核单）。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ConfidenceService(BaseModuleService):
    MODULE = "confidence"
    ENTITY = "置信度规则"
    OPERATION_TERM = "确认规则"
    ACTION_HOLD = None
    LIST_FIELDS = ["规则名称", "最低阈值", "适用类别", "处理动作", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["规则名称", "最低阈值", "适用类别"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认规则": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    SIBLING_ACTIONS = {
        "核验同级分差", "同级分差核验", "生成候选复核单", "同级复核", "执行同级复核",
    }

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
            body.setdefault("rule_id", entry_id)
            body.setdefault("threshold", entry.get("最低阈值"))
            body.setdefault("scope", entry.get("适用类别"))
            result = engine.prepare(body)
            ticket = result.get("ticket")
            if ticket is None:
                return None, result.get("message", "未生成候选复核单")
            return ticket, result.get("message", "已生成候选复核单")
        return super()._run_action(entry_id, action, payload)
