"""人工复核领域服务：复核确认后最终类别回写关联预测，纠错触发标注更新。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ReviewService(BaseModuleService):
    MODULE = "review"
    ENTITY = "人工复核"
    OPERATION_TERM = "确认复核"
    LIST_FIELDS = ["预测编号", "复核人员", "复核意见", "最终类别", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["预测编号", "复核人员", "复核意见"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认复核": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def find_prediction(self, pred_id: str) -> dict[str, Any] | None:
        """按案例编号查找关联预测记录。"""
        for row in store.rows("prediction"):
            if str(row.get("案例编号", "")) == pred_id:
                return row
        return None

    def _run_action(
        self,
        entry_id: int,
        action: str,
        payload: Any | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if target == "已确认":
            predictions = store.rows("prediction")
            pred = next(
                (row for row in predictions
                 if str(row.get("案例编号", "")) == str(entry.get("预测编号", ""))),
                None,
            )
            if pred is None:
                return None, f"未找到预测编号 {entry.get('预测编号')} 的关联预测"
            pred["status"] = "已确认"
            pred["pending"] = False
            store.write_rows("prediction", predictions)
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"
