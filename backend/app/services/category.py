"""分类树领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

分类树是同级复核的唯一读取来源：生成候选单时会对 category 表做一次完整读取，
候选类别与其父级说明都取自这一次读取的快照。类别身份以记录 id / 登记编号为准，
名称重合时不按名称覆盖身份。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class CategoryService(BaseModuleService):
    MODULE = "category"
    ENTITY = "类别"
    OPERATION_TERM = "确认类别"
    ACTION_HOLD = None
    # 父级ID/类别ID 用于同名类别消歧；评分字段允许把两项得分挂在类别上参与分流。
    LIST_FIELDS = [
        "类别名称", "父级类别", "判定说明", "优先级", "登记编号", "负责人", "附注",
        "类别ID", "父级ID", "评分", "得分", "分数",
    ]
    REQUIRED_FIELDS = ["类别名称", "父级类别", "判定说明"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认类别": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    RENAME_ACTIONS = {"更名", "修改名称", "重命名", "类别更名", "修改类别名称"}
    MOVE_ACTIONS = {"移动类别", "调整父级", "移动父级", "调整分类"}
    SIBLING_ACTIONS = {
        "同级复核分流", "生成候选复核单", "生成分流复核", "同级分差核验",
        "执行同级复核", "自动分流",
    }

    def _action_values(self, payload: Any | None) -> dict[str, Any]:
        values: dict[str, Any] = {}
        if payload is not None:
            raw = getattr(payload, "values", None)
            if isinstance(raw, dict):
                values.update(raw)
            remark = getattr(payload, "remark", None)
            if remark and not values.get("新名称") and not values.get("类别名称"):
                values.setdefault("新名称", str(remark))
        return values

    def _run_action(
        self,
        entry_id: int,
        action: str,
        payload: Any | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        # 更名 / 移动父级：办结后更名场景通过该通道保留可追溯的树变更。
        if action in self.RENAME_ACTIONS or action in self.MOVE_ACTIONS:
            values = self._action_values(payload)
            new_name = (
                values.get("类别名称") or values.get("新名称") or values.get("name")
                or values.get("类别新名称")
            )
            new_parent = (
                values.get("父级类别") or values.get("新父级") or values.get("父级名称")
                or values.get("parent_name")
            )
            new_parent_id = values.get("父级ID") or values.get("parent_id")
            if new_name:
                entry["类别名称"] = str(new_name)
            if new_parent:
                entry["父级类别"] = str(new_parent)
            if new_parent_id not in (None, ""):
                entry["父级ID"] = new_parent_id
            if not new_name and not new_parent and new_parent_id in (None, ""):
                return None, "更名/移动需要提供「类别名称」或「父级类别」"
            entry["status"] = "已确认" if entry.get("status") in (None, "草稿") else entry.get("status")
            entry["pending"] = False
            return entry, f"类别「{entry.get('类别名称')}」已{action}"

        # 在某个类别（通常是父级）上直接发起同级复核分流。
        if action in self.SIBLING_ACTIONS:
            from app.services.sibling_review import engine

            values = self._action_values(payload)
            body = dict(values)
            body.setdefault("scope", entry.get("类别名称"))
            body.setdefault("scope_id", entry.get("id"))
            result = engine.prepare(body)
            ticket = result.get("ticket")
            if ticket is None:
                return None, result.get("message", "未生成候选复核单")
            entry["最近候选单"] = ticket.get("工单编号")
            return ticket, result.get("message", "已生成候选复核单")

        return super()._run_action(entry_id, action, payload)
