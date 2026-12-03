"""同级类别复核区间领域服务。

业务脉络（对应验收场景）：

1. 负责人配置「同级类别复核区间」（分差区间 / 分差阈值 + 所选类别范围）；
2. 同一父级下的两个同级类别取得两项得分（如 物流 79、售后 78）；
3. 系统对分类树做**同一次读取**生成树版本快照，候选类别与各自父级说明都取自该快照；
4. 置信度规则按所选类别范围核验两项分差与配置阈值，分差落入区间/低于门槛时
   自动分流，生成「候选复核单」，单内冻结两个选项的实际类别身份、原分与父级说明；
5. 证据冲突导致复查中断时，候选单仍持久可取、可继续；
6. 人工办结时按发起时冻结的身份选择入选类别，单上展示触发申请的两项原分，
   并把业务更正回写分类树；之后类别更名/移动，旧单仍能还原当时的两个选项。

所有写入都经过 ``store.write_rows``，在通用动作事务内会复用同一连接提交。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# ---------------------------------------------------------------------------
# 状态与常量
# ---------------------------------------------------------------------------

TICKET_PENDING = "待复核"
TICKET_INTERRUPTED = "复查中断"
TICKET_DONE = "已办结"
TICKET_WITHDRAWN = "已撤回"
TICKET_STATUSES = [TICKET_PENDING, TICKET_INTERRUPTED, TICKET_DONE, TICKET_WITHDRAWN]

BAND_MODULE = "review_band"
TICKET_MODULE = "candidate_ticket"
SNAPSHOT_MODULE = "tree_snapshot"

COMPLETE_ACTIONS = {
    "办结", "办结复核", "人工办结", "确认办结", "办结候选单", "完成复核",
    "选择并办结", "确认入选", "入选办结", "complete", "finish",
}
INTERRUPT_ACTIONS = {"中断复查", "中断", "暂停复查", "暂停", "interrupt", "pause"}
RESUME_ACTIONS = {"继续复查", "继续", "恢复复查", "恢复", "resume", "continue"}
REPREPARE_ACTIONS = {"重新准备", "重新生成", "重新分流", "reprepare", "retry"}
WITHDRAW_ACTIONS = {"撤回工单", "撤回候选单", "取消候选单", "撤回记录"}


# ---------------------------------------------------------------------------
# 纯函数小工具
# ---------------------------------------------------------------------------

def now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today_text() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def pick(mapping: dict[str, Any], keys: list[str]) -> Any:
    """按候选键名取第一个存在（且非 None）的值。"""
    for key in keys:
        if key in mapping and mapping[key] is not None:
            value = mapping[key]
            if isinstance(value, str) and value.strip() == "":
                continue
            return value
    return None


def strict_number(value: Any, default: float | None = None) -> float | None:
    """只接受真正的数值或纯数字字符串，避免把样例文本里的数字误当阈值。"""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("，", ",").replace("%", "")
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", text):
        return float(text)
    return default


def loose_number(value: Any, default: float | None = None) -> float | None:
    """从任意文本中提取第一个数字（用于动作后缀等宽松场景）。"""
    if value is None:
        return default
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = re.search(r"[-+]?\d+(?:\.\d+)?", str(value).replace(",", ""))
    return float(match.group()) if match else default


def parse_range(raw: Any) -> tuple[float, float] | None:
    """解析区间表达：``0-5`` / ``0~5`` / ``[0,5]`` / ``≤5`` / ``5以下``。"""
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        lo, hi = strict_number(raw[0]), strict_number(raw[1])
        if lo is not None and hi is not None:
            return min(lo, hi), max(lo, hi)
        return None
    if isinstance(raw, dict):
        lo = strict_number(pick(raw, ["下限", "min", "low", "lower"]))
        hi = strict_number(pick(raw, ["上限", "max", "high", "upper"]))
        if lo is not None and hi is not None:
            return min(lo, hi), max(lo, hi)
        return None
    text = str(raw).strip()
    pair = re.search(r"(-?\d+(?:\.\d+)?)\s*[-~～至到—–]\s*(-?\d+(?:\.\d+)?)", text)
    if pair:
        return float(pair.group(1)), float(pair.group(2))
    upper = re.search(r"(?:≤|<=|不超过|低于|小于|以内|门槛|阈值)\s*(-?\d+(?:\.\d+)?)", text)
    if upper:
        return 0.0, float(upper.group(1))
    number = strict_number(text)
    if number is not None:
        return 0.0, number
    return None


def split_scope(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        refs: list[str] = []
        for item in raw:
            refs.extend(split_scope(item))
        return refs
    text = str(raw).strip()
    if text in ("全部", "所有", "all", "ALL", "*", "整个分类树"):
        return []
    parts = re.split(r"[,，、;；\n]+", text)
    return [part.strip() for part in parts if part.strip()]


def parse_action_suffix(action: str) -> str | None:
    """从 ``办结:4`` / ``办结-物流`` / ``办结（售后）`` 之类动作串里取选择。"""
    for sep in (":", "：", "-", "—", "（", "("):
        if sep in action:
            suffix = action.split(sep, 1)[1].strip().rstrip("）)").strip()
            if suffix:
                return suffix
    return None


def selection_from_payload(payload: Any) -> tuple[Any, dict[str, Any]]:
    """从通用动作载荷中解析办结选择与复核信息。"""
    values: dict[str, Any] = {}
    if payload is not None:
        raw_values = getattr(payload, "values", None)
        if isinstance(raw_values, dict):
            values.update(raw_values)
        remark = getattr(payload, "remark", None)
        if remark:
            values.setdefault("复核意见", str(remark))
    selection = pick(values, [
        "selected_category_id", "selectedCategoryId", "category_id", "categoryId",
        "selected_id", "choice_id", "option_id", "selected", "choice", "option",
        "入选类别ID", "选中类别ID", "所选类别ID", "选择类别ID", "入选类别",
        "选中类别", "选择类别", "类别身份",
    ])
    extra = {
        "reviewer": pick(values, ["复核人员", "reviewer", "操作员", "负责人"]),
        "opinion": pick(values, ["复核意见", "opinion", "意见", "备注", "remark"]),
        "reason": pick(values, ["中断原因", "reason", "原因", "冲突说明"]),
        "parent_hint": pick(values, ["父级类别", "parent_name", "父级", "parent_id", "父级ID"]),
    }
    return selection, extra


# ---------------------------------------------------------------------------
# 领域引擎
# ---------------------------------------------------------------------------

class SiblingReviewEngine:
    """无状态编排：所有持久化都走 store，便于在通用服务事务内复用。"""

    # ----- 分类树同一次读取 + 版本快照 -------------------------------------

    def read_tree(self, pinned_version: str | None = None) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        """读取一次分类树并构造快照。

        若给定 ``pinned_version`` 且该版本已归档，则用归档快照复原
        （同一树版本）；否则对 category 表做**唯一一次** ``store.rows`` 读取。
        """
        if pinned_version:
            archived = self.get_tree_archive(pinned_version)
            if archived is not None:
                return pinned_version, copy.deepcopy(archived.get("snapshot") or []), []

        rows = store.rows("category")  # 整个候选流程只读取这一次分类树
        by_id: dict[int, dict[str, Any]] = {}
        by_name: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            try:
                cid = int(row.get("id"))
            except (TypeError, ValueError):
                continue
            by_id[cid] = row
            by_name.setdefault(str(row.get("类别名称") or "").strip(), []).append(row)

        snapshot: list[dict[str, Any]] = []
        for row in rows:
            try:
                cid = int(row.get("id"))
            except (TypeError, ValueError):
                continue
            name = str(row.get("类别名称") or "").strip()
            parent_ref = str(row.get("父级类别") or "").strip()
            parent_row: dict[str, Any] | None = None
            explicit_pid = row.get("父级ID") or row.get("parent_id")
            if explicit_pid not in (None, "") and str(explicit_pid).isdigit():
                parent_row = by_id.get(int(explicit_pid))
            if parent_row is None and parent_ref:
                candidates = [
                    item for item in by_name.get(parent_ref, [])
                    if int(item.get("id")) != cid
                ]
                # 父级引用也可能写的是登记编号。
                if not candidates:
                    candidates = [
                        item for item in rows
                        if str(item.get("登记编号") or "") == parent_ref
                        and int(item.get("id")) != cid
                    ]
                if candidates:
                    parent_row = candidates[0]

            pid = int(parent_row["id"]) if parent_row is not None else (
                int(explicit_pid) if explicit_pid not in (None, "") and str(explicit_pid).isdigit() else None
            )
            parent_name = str(parent_row.get("类别名称") or parent_ref) if parent_row else parent_ref
            parent_desc = str(parent_row.get("判定说明") or "") if parent_row else ""
            code = str(row.get("登记编号") or f"CATE-{cid:04d}")
            snapshot.append({
                "category_id": cid,
                "类别ID": cid,
                "category_code": code,
                "登记编号": code,
                "name": name,
                "类别名称": name,
                "description": str(row.get("判定说明") or ""),
                "判定说明": str(row.get("判定说明") or ""),
                "owner": row.get("负责人"),
                "负责人": row.get("负责人"),
                "status": row.get("status"),
                "priority": row.get("优先级"),
                "parent_id": pid,
                "父级ID": pid,
                "parent_name": parent_name,
                "父级类别": parent_name,
                "父级名称": parent_name,
                "parent_ref": parent_ref,
                "parent_description": parent_desc,
                "父级说明": parent_desc,
                "共用业务解释": parent_desc,
            })

        canonical = json.dumps(
            [{
                "id": node["category_id"],
                "name": node["name"],
                "parent_id": node["parent_id"],
                "parent_name": node["parent_name"],
                "description": node["description"],
                "parent_description": node["parent_description"],
            } for node in snapshot],
            ensure_ascii=False, sort_keys=True,
        )
        version = "tree-" + hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]
        return version, snapshot, rows

    def archive_tree(self, version: str, snapshot: list[dict[str, Any]]) -> None:
        archives = store.rows(SNAPSHOT_MODULE)
        if any(item.get("version") == version for item in archives):
            return
        new_id = max((int(item.get("id", 0)) for item in archives), default=0) + 1
        archives.append({
            "id": new_id,
            "version": version,
            "snapshot": copy.deepcopy(snapshot),
            "archived_at": now_text(),
            "status": "已归档",
        })
        store.write_rows(SNAPSHOT_MODULE, archives)

    def get_tree_archive(self, version: str) -> dict[str, Any] | None:
        return next(
            (item for item in store.rows(SNAPSHOT_MODULE) if item.get("version") == version),
            None,
        )

    # ----- 区间配置与置信度规则 ---------------------------------------------

    def normalize_band(self, raw: dict[str, Any]) -> dict[str, Any]:
        values = raw or {}
        name = pick(values, ["配置名称", "名称", "name", "band_name", "title"]) or "同级类别复核区间"
        owner = pick(values, ["负责人", "owner", "责任人"]) or ""

        gap_lo = strict_number(
            pick(values, ["区间下限", "分差下限", "gap_min", "min_gap", "下限", "分差区间下限"]),
            0.0,
        ) or 0.0
        gap_hi = strict_number(
            pick(values, ["区间上限", "分差上限", "gap_max", "max_gap", "上限", "分差区间上限"]),
        )
        threshold = strict_number(pick(values, [
            "分差阈值", "阈值", "门槛", "分差门槛", "gap_threshold", "threshold",
            "复核阈值", "最大分差", "gap_limit",
        ]))
        range_pair = parse_range(pick(values, ["复核区间", "分差区间", "区间", "gap_range", "range", "复核分差区间"]))
        if range_pair is not None:
            gap_lo, gap_hi = range_pair
        if gap_hi is None:
            gap_hi = threshold if threshold is not None else 5.0
        if threshold is None:
            threshold = gap_hi

        score_pair = parse_range(pick(values, ["分数区间", "得分区间", "score_range", "分值区间"]))
        score_min = score_pair[0] if score_pair else strict_number(
            pick(values, ["分数下限", "score_min", "最低分"]))
        score_max = score_pair[1] if score_pair else strict_number(
            pick(values, ["分数上限", "score_max", "最高分"]))

        scope_raw = pick(values, [
            "适用类别范围", "适用范围", "适用类别", "生效范围", "所选类别范围",
            "scope", "target_scope", "范围", "parent", "父级类别", "父级",
        ])
        scope_refs = split_scope(scope_raw)

        return {
            "name": str(name),
            "owner": str(owner or ""),
            "gap_min": float(gap_lo),
            "gap_max": float(gap_hi),
            "threshold": float(threshold),
            "score_min": score_min,
            "score_max": score_max,
            "scope_raw": scope_raw if scope_raw is not None else "",
            "scope_refs": scope_refs,
            "config_id": values.get("config_id") or values.get("band_id") or values.get("配置ID"),
            "config_row": None,
        }

    def resolve_band(self, body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        settings = self.normalize_band(body)
        config_ref = pick(body, ["config_id", "band_id", "setting_id", "interval_id", "配置ID", "区间ID", "设置ID"])
        rows = store.rows(BAND_MODULE)
        cfg = self._find_record(rows, config_ref, code_keys=["登记编号", "工单编号", "配置编号"])
        if cfg is None:
            confirmed = [row for row in rows if row.get("status") == "已确认"]
            cfg = (confirmed or rows)[-1] if rows else None
        if cfg is not None:
            merged: dict[str, Any] = dict(cfg)
            params = cfg.get("配置参数")
            if isinstance(params, dict):
                # 结构化配置参数回填到规范化中文键，保证别名解析顺序一致。
                if params.get("gap_min") is not None:
                    merged["区间下限"] = params["gap_min"]
                if params.get("gap_max") is not None:
                    merged["区间上限"] = params["gap_max"]
                if params.get("threshold") is not None:
                    merged["分差阈值"] = params["threshold"]
                if params.get("scope_raw"):
                    merged["适用类别范围"] = params["scope_raw"]
                elif params.get("scope_refs"):
                    merged["适用类别范围"] = "、".join(str(ref) for ref in params["scope_refs"])
            # 请求体内显式给出的别名参数，规范化到首选中文键后覆盖已存配置，
            # 避免「scope」被配置行里的「适用类别范围」按键顺序遮蔽。
            merged.update(self._canonical_overlay(body))
            settings = self.normalize_band(merged)
            settings["config_row"] = cfg
            settings["config_id"] = cfg.get("id")
        if settings.get("config_row") is None:
            threshold_row = self.resolve_threshold_row(body, settings)
            if threshold_row is not None:
                merged_threshold = {
                    **self.threshold_settings(threshold_row),
                    **self._canonical_overlay(body),
                }
                settings = self.normalize_band(merged_threshold)
                settings["config_row"] = threshold_row
                settings["config_id"] = threshold_row.get("id")
                settings["source_module"] = "threshold"
        return settings

    def resolve_threshold_row(self, body: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any] | None:
        """把既有「阈值配置」模块作为复核区间来源（阈值参数 + 生效范围）。"""
        rows = store.rows("threshold")
        ref = pick(body, ["threshold_id", "threshold_config_id", "阈值配置ID", "阈值ID", "threshold"])
        row = self._find_record(rows, ref, code_keys=["登记编号"])
        if row is not None:
            return row
        scope_refs = settings.get("scope_refs") or []
        candidates = [r for r in rows if self.threshold_settings(r).get("分差阈值") is not None]
        if scope_refs:
            scoped = [r for r in candidates
                      if any(ref in str(r.get("生效范围") or "") for ref in scope_refs)]
            if scoped:
                candidates = scoped
        confirmed = [r for r in candidates if r.get("status") == "已确认"]
        pool = confirmed or candidates
        return pool[-1] if pool else None

    @staticmethod
    def threshold_settings(row: dict[str, Any]) -> dict[str, Any]:
        """从阈值配置行的「阈值参数」解析分差门槛/区间。"""
        param = row.get("阈值参数")
        if isinstance(param, bool):
            param = None
        if isinstance(param, (int, float)):
            return {"分差阈值": float(param), "区间下限": 0.0, "区间上限": float(param)}
        parsed: dict[str, Any] = {}
        if isinstance(param, dict):
            parsed = param
        elif isinstance(param, str):
            text = param.strip()
            try:
                loaded = json.loads(text)
                if isinstance(loaded, dict):
                    parsed = loaded
                elif isinstance(loaded, (int, float)):
                    return {"分差阈值": float(loaded), "区间下限": 0, "区间上限": float(loaded)}
            except (json.JSONDecodeError, ValueError):
                rng = parse_range(text)
                if rng is not None:
                    return {"区间下限": rng[0], "区间上限": rng[1], "分差阈值": rng[1]}
                number = strict_number(text)
                if number is not None:
                    return {"分差阈值": number, "区间下限": 0, "区间上限": number}
        out: dict[str, Any] = {}
        threshold = strict_number(pick(parsed, ["分差阈值", "阈值", "门槛", "gap_threshold", "threshold", "max_gap"]))
        if threshold is not None:
            out["分差阈值"] = threshold
            out["区间上限"] = threshold
            out["区间下限"] = strict_number(pick(parsed, ["区间下限", "gap_min", "min_gap"]), 0.0) or 0.0
        for canon, keys in [
            ("区间下限", ["区间下限", "gap_min", "min_gap"]),
            ("区间上限", ["区间上限", "gap_max", "max_gap"]),
        ]:
            value = strict_number(pick(parsed, keys))
            if value is not None:
                out[canon] = value
        if row.get("生效范围"):
            out["适用类别范围"] = row.get("生效范围")
        if row.get("配置名称"):
            out["配置名称"] = row.get("配置名称")
        if row.get("负责人"):
            out["负责人"] = row.get("负责人")
        return out

    @staticmethod
    def _canonical_overlay(values: dict[str, Any]) -> dict[str, Any]:
        """把请求中任意别名键的显式取值映射到 normalize_band 的首选规范键。"""
        alias_map: list[tuple[str, list[str]]] = [
            ("配置名称", ["配置名称", "名称", "name", "band_name", "title"]),
            ("负责人", ["负责人", "owner", "责任人"]),
            ("区间下限", ["区间下限", "分差下限", "gap_min", "min_gap", "下限", "分差区间下限"]),
            ("区间上限", ["区间上限", "分差上限", "gap_max", "max_gap", "上限", "分差区间上限"]),
            ("分差阈值", ["分差阈值", "阈值", "门槛", "分差门槛", "gap_threshold", "threshold",
                       "复核阈值", "最大分差", "gap_limit"]),
            ("复核区间", ["复核区间", "分差区间", "区间", "gap_range", "range", "复核分差区间"]),
            ("分数区间", ["分数区间", "得分区间", "score_range", "分值区间"]),
            ("适用类别范围", ["适用类别范围", "适用范围", "适用类别", "生效范围", "所选类别范围",
                        "scope", "target_scope", "范围", "parent", "父级类别", "父级"]),
        ]
        overlay: dict[str, Any] = {}
        for canonical, keys in alias_map:
            value = pick(values, keys)
            if value is not None:
                overlay[canonical] = value
        return overlay

    def resolve_rule(self, body: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any] | None:
        rule_ref = pick(body, ["rule_id", "confidence_id", "置信度规则ID", "规则ID", "置信度规则"])
        rows = store.rows("confidence")
        rule = self._find_record(rows, rule_ref, code_keys=["登记编号"])
        if rule is None:
            for row in rows:
                if row.get("status") != "已确认":
                    continue
                scope_text = str(row.get("适用类别") or "")
                refs = settings.get("scope_refs") or split_scope(scope_text)
                if not refs or any(ref and ref in scope_text for ref in refs):
                    if strict_number(row.get("最低阈值")) is not None:
                        rule = row
                        break
        return rule

    @staticmethod
    def _find_record(rows: list[dict[str, Any]], ref: Any, code_keys: list[str]) -> dict[str, Any] | None:
        if ref is None or ref == "":
            return None
        if isinstance(ref, int) or (isinstance(ref, str) and str(ref).isdigit()):
            found = next((row for row in rows if int(row.get("id", -1)) == int(ref)), None)
            if found:
                return found
        text = str(ref)
        for key in code_keys:
            found = next((row for row in rows if str(row.get(key) or "") == text), None)
            if found:
                return found
        return next((row for row in rows if str(row.get("id")) == text), None)

    # ----- 候选评分输入解析 -------------------------------------------------

    def extract_candidates(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        for key in [
            "scores", "candidates", "items", "options", "候选选项", "候选列表",
            "评分列表", "候选评分", "打分", "score_items", "pair", "两项评分",
            "评分", "分数",
        ]:
            value = body.get(key)
            if isinstance(value, list) and value:
                return [self._normalize_raw_item(item) for item in value]
            # 支持 {类别名: 得分} 或 {类别ID: 得分} 的字典写法。
            if isinstance(value, dict) and value:
                items = [
                    {"category": k, "score": v}
                    for k, v in value.items()
                    if strict_number(v) is not None
                ]
                if len(items) >= 2:
                    return [self._normalize_raw_item(item) for item in items]
        flat = self._extract_flat_pair(body)
        if flat:
            return flat
        return []

    @staticmethod
    def _normalize_raw_item(item: Any) -> dict[str, Any]:
        if isinstance(item, dict):
            normalized = dict(item)
            score = pick(item, [
                "score", "得分", "评分", "分数", "分值", "confidence", "置信度", "value", "得分值",
            ])
            if score is not None:
                normalized["score"] = score
            name = pick(item, [
                "category", "category_name", "name", "类别名称", "类别", "候选类别", "categoryName",
            ])
            if name is not None:
                normalized["category"] = name
            return normalized
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            return {"category": item[0], "score": item[1]}
        if isinstance(item, str):
            return {"category": item}
        return {}

    def _extract_flat_pair(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        suffixes = ["a", "b", "A", "B", "1", "2", "一", "二"]
        name_patterns = [
            "category_{s}", "category{s}", "类别{s}", "name_{s}", "name{s}",
            "候选类别{s}", "类别名称{s}",
        ]
        score_patterns = [
            "score_{s}", "score{s}", "得分{s}", "评分{s}", "分数{s}",
            "置信度{s}", "分值{s}", "分{s}",
        ]
        items: list[dict[str, Any]] = []
        for suffix in suffixes:
            name = None
            for pattern in name_patterns:
                name = pick(body, [pattern.format(s=suffix)])
                if name is not None:
                    break
            score = None
            for pattern in score_patterns:
                score = pick(body, [pattern.format(s=suffix)])
                if score is not None:
                    break
            if name is not None and score is not None:
                items.append({"category": name, "score": score})
        return items[:2] if len(items) >= 2 else items

    def collect_stored_scores(self, snapshot: list[dict[str, Any]], cat_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """请求未显式给分的时候，从类别挂分与预测置信度中收集同级得分。"""
        items: list[dict[str, Any]] = []
        score_keys = ["评分", "得分", "分数", "当前得分", "score"]
        for row in cat_rows:
            score = None
            for key in score_keys:
                score = strict_number(row.get(key))
                if score is not None:
                    break
            if score is None:
                continue
            items.append({
                "category_id": row.get("id"),
                "category": row.get("类别名称"),
                "score": score,
                "evidence": row.get("附注") or row.get("判定说明"),
            })
        by_name: dict[str, dict[str, Any]] = {node["name"]: node for node in snapshot}
        by_id: dict[int, dict[str, Any]] = {node["category_id"]: node for node in snapshot}
        for pred in store.rows("prediction"):
            score = strict_number(pred.get("置信度"))
            if score is None:
                continue
            target_name = str(pred.get("预测类别") or "").strip()
            node = by_name.get(target_name)
            if node is None and str(pred.get("预测类别") or "").isdigit():
                node = by_id.get(int(pred["预测类别"]))
            if node is None:
                continue
            items.append({
                "category_id": node["category_id"],
                "category": node["name"],
                "score": score,
                "evidence": pred.get("附注") or pred.get("案例编号"),
                "source": "prediction",
            })
        return items

    # ----- 身份解析（名称重合时以实际类别身份为准） -------------------------

    def resolve_node(self, item: dict[str, Any], snapshot: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
        by_id = {node["category_id"]: node for node in snapshot}
        by_code = {str(node["category_code"]): node for node in snapshot}
        by_name: dict[str, list[dict[str, Any]]] = {}
        for node in snapshot:
            by_name.setdefault(node["name"], []).append(node)

        ref = pick(item, ["category_id", "categoryId", "id", "类别ID", "类别身份ID"])
        if ref is not None:
            if isinstance(ref, int) or (isinstance(ref, str) and str(ref).isdigit()):
                node = by_id.get(int(ref))
                if node is not None:
                    return node, "category_id"
            code = str(ref)
            if code in by_code:
                return by_code[code], "category_code"

        code = pick(item, ["category_code", "code", "登记编号", "类别身份"])
        if code is not None and str(code) in by_code:
            return by_code[str(code)], "category_code"

        name = pick(item, ["category", "category_name", "name", "类别名称", "类别", "候选类别"])
        if name is not None:
            name_text = str(name).strip()
            matches = list(by_name.get(name_text, []))
            parent_hint = pick(item, ["parent", "parent_name", "父级类别", "父级", "parent_ref"])
            pid_hint = pick(item, ["parent_id", "父级ID"])
            if parent_hint is not None:
                hint = str(parent_hint).strip()
                filtered = [
                    node for node in matches
                    if node["parent_name"] == hint or node["parent_ref"] == hint
                    or str(node["parent_id"]) == hint or str(node["category_code"]) == hint
                ]
                if filtered:
                    matches = filtered
            if pid_hint is not None and str(pid_hint).isdigit():
                filtered = [node for node in matches if node["parent_id"] == int(pid_hint)]
                if filtered:
                    matches = filtered
            if len(matches) == 1:
                return matches[0], "name"
            if len(matches) > 1:
                # 同名不同父：没有父级/身份线索时保留首个，但标记歧义，办结仍以单内冻结身份为准。
                return matches[0], "name-ambiguous"

        # 树中尚不存在的候选：合成身份槽位，调用方仍可留档与核对。
        return {
            "category_id": None,
            "类别ID": None,
            "category_code": str(pick(item, ["登记编号", "code"]) or f"UNRESOLVED-{name or '?'}"),
            "登记编号": None,
            "name": str(name) if name is not None else "未命名类别",
            "类别名称": str(name) if name is not None else "未命名类别",
            "description": "", "判定说明": "",
            "parent_id": None, "父级ID": None,
            "parent_name": str(pick(item, ["parent", "父级类别"]) or ""),
            "父级类别": str(pick(item, ["parent", "父级类别"]) or ""),
            "parent_ref": str(pick(item, ["parent", "父级类别"]) or ""),
            "parent_description": "", "父级说明": "", "共用业务解释": "",
        }, "unresolved"

    # ----- 分流主流程 -------------------------------------------------------

    def prepare(self, body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        settings = self.resolve_band(body)
        rule = self.resolve_rule(body, settings)

        pinned = pick(body, ["pinned_tree_version", "tree_version", "树版本"])
        version, snapshot, cat_rows = self.read_tree(str(pinned) if pinned else None)
        if not (pinned and self.get_tree_archive(str(pinned))):
            self.archive_tree(version, snapshot)
        else:
            version = str(pinned)

        raw_items = self.extract_candidates(body)
        source = "request"
        if not raw_items:
            raw_items = self.collect_stored_scores(snapshot, cat_rows)
            source = "tree"
        if len(raw_items) < 2:
            return {
                "ok": True,
                "triggered": False,
                "message": "缺少两个同级候选评分：请在评分中给出两项类别与得分（如 物流79、售后78）",
                "tree_version": version,
                "tickets": [],
            }

        members: list[dict[str, Any]] = []
        for item in raw_items:
            score = strict_number(item.get("score"))
            if score is None:
                continue
            node, match_by = self.resolve_node(item, snapshot)
            members.append({
                "node": node,
                "score": score,
                "evidence": item.get("evidence") or item.get("证据") or "",
                "match_by": match_by,
            })

        groups: dict[str, list[dict[str, Any]]] = {}
        for member in members:
            node = member["node"]
            key = str(node.get("parent_id") or f"parent-name:{node.get('parent_name') or ''}")
            groups.setdefault(key, []).append(member)

        tickets: list[dict[str, Any]] = []
        evaluations: list[dict[str, Any]] = []
        for group_key, group_members in groups.items():
            if len(group_members) < 2:
                evaluations.append({"group": group_key, "skip": "同级分组内不足两项"})
                continue
            for i in range(len(group_members)):
                for j in range(i + 1, len(group_members)):
                    first, second = group_members[i], group_members[j]
                    gap = abs(first["score"] - second["score"])
                    reason = self._gate_reason(gap, settings, rule, first, second)
                    evaluation = {
                        "parent": first["node"].get("parent_name"),
                        "a": {"name": first["node"].get("name"), "score": first["score"],
                              "category_id": first["node"].get("category_id")},
                        "b": {"name": second["node"].get("name"), "score": second["score"],
                              "category_id": second["node"].get("category_id")},
                        "gap": gap,
                        "threshold": settings["threshold"],
                        "in_band": reason is None,
                        "reason": reason,
                    }
                    evaluations.append(evaluation)
                    if reason is not None:
                        continue
                    ticket = self._build_or_get_ticket(
                        body=body, settings=settings, rule=rule, version=version,
                        first=first, second=second, gap=gap, source=source,
                    )
                    tickets.append(ticket)

        if not tickets:
            first_eval = evaluations[-1] if evaluations else {}
            return {
                "ok": True,
                "triggered": False,
                "message": f"两项分差 {first_eval.get('gap')} 未落入复核区间"
                           f"（{settings['gap_min']}~{settings['gap_max']}，门槛 {settings['threshold']}），不生成候选复核单",
                "tree_version": version,
                "settings": self._settings_view(settings),
                "evaluations": evaluations,
                "tickets": [],
            }

        primary = tickets[0]
        return {
            "ok": True,
            "triggered": True,
            "message": (
                f"两项分差 {primary['分差']} 落入复核区间 "
                f"[{primary['复核区间']['区间下限']}, {primary['复核区间']['区间上限']}]，"
                f"已自动分流并生成候选复核单 {primary['工单编号']}，"
                f"父级「{primary['父级类别']}」及其业务说明已随同一树版本留档"
            ),
            "ticket": primary,
            "tickets": tickets,
            "tree_version": version,
            "settings": self._settings_view(settings),
            "evaluations": evaluations,
        }

    def _gate_reason(
        self,
        gap: float,
        settings: dict[str, Any],
        rule: dict[str, Any] | None,
        first: dict[str, Any],
        second: dict[str, Any],
    ) -> str | None:
        if gap < settings["gap_min"] - 1e-9 or gap > settings["gap_max"] + 1e-9:
            return f"分差 {gap} 不在复核区间 [{settings['gap_min']}, {settings['gap_max']}] 内"
        if settings["score_min"] is not None and min(first["score"], second["score"]) < settings["score_min"]:
            return f"存在得分低于分数区间下限 {settings['score_min']}"
        if settings["score_max"] is not None and max(first["score"], second["score"]) > settings["score_max"]:
            return f"存在得分高于分数区间上限 {settings['score_max']}"
        if not self._scope_matches(settings, first["node"], second["node"]):
            return "候选类别不在配置的所选类别范围内"
        if rule is not None:
            rule_threshold = strict_number(rule.get("最低阈值"))
            if rule_threshold is not None and gap > rule_threshold + 1e-9:
                return f"分差 {gap} 高于置信度规则「{rule.get('规则名称')}」阈值 {rule_threshold}"
        return None

    @staticmethod
    def _scope_matches(settings: dict[str, Any], first: dict[str, Any], second: dict[str, Any]) -> bool:
        refs = settings.get("scope_refs") or []
        if not refs:
            return True
        for node in (first, second):
            keys = {
                str(node.get("category_id")), str(node.get("parent_id")),
                str(node.get("name") or ""), str(node.get("parent_name") or ""),
                str(node.get("parent_ref") or ""), str(node.get("category_code") or ""),
            }
            parent_keys = {
                str(node.get("parent_id")), str(node.get("parent_name") or ""),
                str(node.get("parent_ref") or ""),
            }
            if any(ref in keys or ref in parent_keys for ref in refs):
                return True
        return False

    @staticmethod
    def _settings_view(settings: dict[str, Any]) -> dict[str, Any]:
        return {
            "配置名称": settings["name"],
            "负责人": settings["owner"],
            "区间下限": settings["gap_min"],
            "区间上限": settings["gap_max"],
            "分差阈值": settings["threshold"],
            "分数区间": [settings["score_min"], settings["score_max"]],
            "适用类别范围": settings["scope_raw"],
            "范围身份": settings["scope_refs"],
        }

    # ----- 候选单构造与幂等 -----------------------------------------------

    def _option_view(self, member: dict[str, Any], order: int) -> dict[str, Any]:
        node = member["node"]
        return {
            "option_id": f"opt-{node.get('category_id') or node.get('name')}-{order}",
            "选项ID": f"opt-{node.get('category_id') or node.get('name')}-{order}",
            "category_id": node.get("category_id"),
            "类别ID": node.get("category_id"),
            "category_code": node.get("category_code"),
            "类别身份": node.get("category_code"),
            "身份": node.get("category_code"),
            "类别名称": node.get("name"),
            "name": node.get("name"),
            "得分": member["score"],
            "score": member["score"],
            "原分": member["score"],
            "匹配方式": member.get("match_by"),
            "父级ID": node.get("parent_id"),
            "父级类别": node.get("parent_name"),
            "父级名称": node.get("parent_name"),
            "parent_id": node.get("parent_id"),
            "parent_name": node.get("parent_name"),
            "父级说明": node.get("parent_description"),
            "parent_description": node.get("parent_description"),
            "类别判定说明": node.get("description"),
            "判定说明": node.get("description"),
            "证据": member.get("evidence") or "",
            "evidence": member.get("evidence") or "",
        }

    def _dedup_key(self, settings: dict[str, Any], version: str, high: dict[str, Any], low: dict[str, Any]) -> str:
        pair = sorted([
            (str(high["node"].get("category_id")), high["score"]),
            (str(low["node"].get("category_id")), low["score"]),
        ], key=lambda item: item[0])
        payload = json.dumps({
            "version": version,
            "pair": pair,
            "band": [settings["gap_min"], settings["gap_max"]],
            "config": settings.get("config_id"),
        }, ensure_ascii=False, sort_keys=True)
        return "dedup-" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]

    def _build_or_get_ticket(
        self,
        *,
        body: dict[str, Any],
        settings: dict[str, Any],
        rule: dict[str, Any] | None,
        version: str,
        first: dict[str, Any],
        second: dict[str, Any],
        gap: float,
        source: str,
    ) -> dict[str, Any]:
        # 高分在前：物流79 排第一、售后78 排第二；身份排序与展示顺序无关。
        high, low = (first, second) if first["score"] >= second["score"] else (second, first)
        dedup_key = self._dedup_key(settings, version, high, low)

        tickets = store.rows(TICKET_MODULE)
        dedupe = body.get("dedupe", True)
        if dedupe is not False and not body.get("force"):
            existing = next(
                (ticket for ticket in tickets
                 if ticket.get("dedup_key") == dedup_key
                 and ticket.get("status") in (TICKET_PENDING, TICKET_INTERRUPTED)),
                None,
            )
            if existing is not None:
                existing["reused"] = True
                return existing

        options = [self._option_view(high, 0), self._option_view(low, 1)]
        parent_node = high["node"]
        now = now_text()
        new_id = max((int(row.get("id", 0)) for row in tickets), default=0) + 1
        ticket_code = f"CAND-{new_id:04d}"
        order_code = f"CR-{datetime.now().strftime('%Y%m%d')}-{new_id:04d}"

        original_scores = [
            {"类别ID": options[0]["category_id"], "类别身份": options[0]["类别身份"],
             "类别名称": options[0]["类别名称"], "原分": options[0]["得分"]},
            {"类别ID": options[1]["category_id"], "类别身份": options[1]["类别身份"],
             "类别名称": options[1]["类别名称"], "原分": options[1]["得分"]},
        ]
        ticket: dict[str, Any] = {
            "id": new_id,
            "status": TICKET_PENDING,
            "pending": True,
            "abnormal": False,
            "reused": False,
            "dedup_key": dedup_key,
            "工单编号": order_code,
            "单号": order_code,
            "候选单号": ticket_code,
            "登记编号": ticket_code,
            "类型": "同级类别候选复核单",
            "模块": TICKET_MODULE,
            "触发来源": "置信度规则" if rule is not None and settings.get("config_row") is None else "同级复核区间",
            "评分来源": source,
            "配置ID": settings.get("config_id"),
            "配置名称": settings["name"],
            "配置负责人": settings["owner"],
            "规则ID": rule.get("id") if rule else None,
            "规则名称": rule.get("规则名称") if rule else None,
            "负责人": settings["owner"] or (rule.get("负责人") if rule else "") or "",
            "复核人员": None,
            "树版本": version,
            "tree_version": version,
            "树读取": "同一次分类树读取",
            "范围": settings["scope_raw"],
            "适用类别范围": settings["scope_raw"],
            "父级ID": parent_node.get("parent_id"),
            "父级类别": parent_node.get("parent_name"),
            "父级名称": parent_node.get("parent_name"),
            "父级身份": {
                "类别ID": parent_node.get("parent_id"),
                "category_id": parent_node.get("parent_id"),
                "类别名称": parent_node.get("parent_name"),
                "父级类别": parent_node.get("parent_name"),
                "判定说明": parent_node.get("parent_description"),
                "父级说明": parent_node.get("parent_description"),
            },
            "父级说明": parent_node.get("parent_description"),
            "共用业务解释": parent_node.get("parent_description"),
            "共用解释": parent_node.get("parent_description"),
            "候选选项": options,
            "选项": options,
            "options": options,
            "两项原分": original_scores,
            "原分": [options[0]["得分"], options[1]["得分"]],
            "原始分": {
                str(options[0]["category_id"] or options[0]["类别名称"]): options[0]["得分"],
                str(options[1]["category_id"] or options[1]["类别名称"]): options[1]["得分"],
                options[0]["类别名称"]: options[0]["得分"],
                options[1]["类别名称"]: options[1]["得分"],
            },
            "分数": [options[0]["得分"], options[1]["得分"]],
            "最高分": options[0]["得分"],
            "最低分": options[1]["得分"],
            "分差": gap,
            "gap": gap,
            "分差绝对值": abs(gap),
            "复核区间": {
                "区间下限": settings["gap_min"],
                "区间上限": settings["gap_max"],
                "分差阈值": settings["threshold"],
                "阈值": settings["threshold"],
                "threshold": settings["threshold"],
            },
            "区间下限": settings["gap_min"],
            "区间上限": settings["gap_max"],
            "阈值": settings["threshold"],
            "门槛": settings["threshold"],
            "证据冲突": any(member.get("evidence_conflict") for member in (high, low)),
            "证据": [
                {"类别名称": options[0]["类别名称"], "证据": options[0]["证据"]},
                {"类别名称": options[1]["类别名称"], "证据": options[1]["证据"]},
            ],
            "中断原因": None,
            "中断时间": None,
            "中断人员": None,
            "恢复时间": None,
            "选中类别ID": None,
            "入选类别ID": None,
            "selected_category_id": None,
            "入选类别": None,
            "选中类别名称": None,
            "selected_category_name": None,
            "选中选项": None,
            "selected_option": None,
            "复核意见": None,
            "办结时间": None,
            "办结展示": None,
            "准备时间": now,
            "准备参数": self._storable_body(body),
            "附注": body.get("remark") or body.get("附注") or "",
        }
        tickets.append(ticket)
        store.write_rows(TICKET_MODULE, tickets)
        return ticket

    @staticmethod
    def _storable_body(body: dict[str, Any]) -> dict[str, Any]:
        try:
            json.dumps(body, ensure_ascii=False)
            return copy.deepcopy(body)
        except (TypeError, ValueError):
            return {"raw": str(body)}

    # ----- 读取与生命周期 --------------------------------------------------

    def list_tickets(self, status: str | None = None, scope: str | None = None) -> list[dict[str, Any]]:
        rows = list(store.rows(TICKET_MODULE))
        if status:
            rows = [row for row in rows if row.get("status") == status]
        if scope:
            needle = str(scope)
            rows = [
                row for row in rows
                if needle in str(row.get("范围") or "")
                or needle in str(row.get("父级类别") or "")
                or any(needle in str(opt.get("父级类别") or "") for opt in row.get("候选选项", []))
            ]
        rows.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
        return rows

    def find_ticket(self, ref: Any) -> dict[str, Any] | None:
        rows = store.rows(TICKET_MODULE)
        ticket = self._find_record(rows, ref, code_keys=["工单编号", "候选单号", "登记编号", "单号"])
        return ticket

    def _persist(self, ticket: dict[str, Any]) -> None:
        tickets = store.rows(TICKET_MODULE)
        for index, row in enumerate(tickets):
            if int(row.get("id", -1)) == int(ticket["id"]):
                tickets[index] = ticket
                break
        else:
            tickets.append(ticket)
        store.write_rows(TICKET_MODULE, tickets)

    def interrupt(self, ref: Any, reason: str | None = None, operator: str | None = None) -> tuple[dict[str, Any] | None, str]:
        ticket = self.find_ticket(ref)
        if ticket is None:
            return None, f"候选复核单 {ref} 不存在"
        if ticket.get("status") == TICKET_DONE:
            return ticket, f"候选复核单 {ticket.get('工单编号')} 已办结，不能中断"
        ticket["status"] = TICKET_INTERRUPTED
        ticket["pending"] = True
        ticket["证据冲突"] = True
        ticket["中断原因"] = reason or "两边证据冲突，复查中断"
        ticket["中断时间"] = now_text()
        ticket["中断人员"] = operator or ticket.get("复核人员") or ticket.get("负责人") or "复核员"
        self._persist(ticket)
        return ticket, (
            f"候选复核单 {ticket['工单编号']} 已因证据冲突中断，"
            f"发起时的两个选项与原分已留档，可随时继续取得"
        )

    def resume(self, ref: Any, operator: str | None = None) -> tuple[dict[str, Any] | None, str]:
        ticket = self.find_ticket(ref)
        if ticket is None:
            return None, f"候选复核单 {ref} 不存在"
        if ticket.get("status") == TICKET_DONE:
            return ticket, f"候选复核单 {ticket.get('工单编号')} 已办结，无需继续"
        ticket["status"] = TICKET_PENDING
        ticket["pending"] = True
        ticket["恢复时间"] = now_text()
        if operator:
            ticket["复核人员"] = operator
        self._persist(ticket)
        return ticket, f"候选复核单 {ticket['工单编号']} 已恢复复查，候选选项保持发起时快照"

    def withdraw(self, ref: Any, reason: str | None = None) -> tuple[dict[str, Any] | None, str]:
        ticket = self.find_ticket(ref)
        if ticket is None:
            return None, f"候选复核单 {ref} 不存在"
        ticket["status"] = TICKET_WITHDRAWN
        ticket["pending"] = False
        ticket["中断原因"] = reason or ticket.get("中断原因")
        self._persist(ticket)
        return ticket, f"候选复核单 {ticket['工单编号']} 已撤回，留档选项仍可查询"

    def select_option(self, ticket: dict[str, Any], selection: Any, parent_hint: Any = None) -> dict[str, Any] | None:
        options = ticket.get("候选选项") or ticket.get("options") or []
        if isinstance(selection, dict):
            parent_hint = parent_hint or selection.get("parent") or selection.get("父级类别")
            selection = pick(selection, [
                "selected_category_id", "category_id", "id", "selected_id", "choice_id",
                "option_id", "类别ID", "选中类别ID", "入选类别ID", "类别身份", "category_code",
                "selected", "choice", "selected_category", "入选类别", "选中类别", "类别名称", "name",
            ])
        if selection is None:
            return None
        text = str(selection).strip()
        # 数字优先按实际类别身份（category_id）匹配，杜绝同名误选。
        if text.isdigit():
            by_id = next((opt for opt in options if str(opt.get("category_id")) == text), None)
            if by_id is not None:
                return by_id
            by_position = next((opt for opt in options if str(opt.get("选项ID") or "").endswith(f"-{text}")), None)
            if by_position is not None:
                return by_position
        for opt in options:
            if text in (
                str(opt.get("类别身份") or ""), str(opt.get("category_code") or ""),
                str(opt.get("工单编号") or ""), str(opt.get("option_id") or ""),
            ):
                return opt
        name_matches = [opt for opt in options if str(opt.get("类别名称") or opt.get("name") or "") == text]
        if parent_hint is not None:
            hint = str(parent_hint).strip()
            narrowed = [
                opt for opt in name_matches
                if str(opt.get("父级类别") or opt.get("parent_name") or "") == hint
                or str(opt.get("父级ID") or opt.get("parent_id") or "") == hint
            ]
            if len(narrowed) == 1:
                return narrowed[0]
        if len(name_matches) == 1:
            return name_matches[0]
        if len(name_matches) > 1:
            return None  # 同名且缺少父级线索：交给调用方报歧义
        return None

    def complete(
        self,
        ref: Any,
        selection: Any,
        *,
        reviewer: str | None = None,
        opinion: str | None = None,
        parent_hint: Any = None,
    ) -> tuple[dict[str, Any] | None, str]:
        ticket = self.find_ticket(ref)
        if ticket is None:
            return None, f"候选复核单 {ref} 不存在"
        if ticket.get("status") == TICKET_DONE:
            return ticket, f"候选复核单 {ticket.get('工单编号')} 已办结，当时的两个选项与原分保持不变"
        chosen = self.select_option(ticket, selection, parent_hint)
        if chosen is None:
            identities = "；".join(
                f"{opt.get('类别名称')}(身份={opt.get('类别身份')}, 父级={opt.get('父级类别')}, 分={opt.get('得分')})"
                for opt in ticket.get("候选选项", [])
            )
            return None, f"未能按实际类别身份识别所选类别「{selection}」。发起时选项：{identities}"

        now = now_text()
        original_scores = copy.deepcopy(ticket.get("两项原分") or [])
        ticket["status"] = TICKET_DONE
        ticket["pending"] = False
        ticket["abnormal"] = False
        ticket["选中类别ID"] = chosen.get("category_id")
        ticket["入选类别ID"] = chosen.get("category_id")
        ticket["selected_category_id"] = chosen.get("category_id")
        ticket["入选类别"] = chosen.get("类别名称")
        ticket["选中类别名称"] = chosen.get("类别名称")
        ticket["selected_category_name"] = chosen.get("类别名称")
        ticket["选中选项"] = copy.deepcopy(chosen)
        ticket["selected_option"] = copy.deepcopy(chosen)
        ticket["复核人员"] = reviewer or ticket.get("复核人员") or ticket.get("负责人") or "人工复核员"
        ticket["复核意见"] = opinion or ticket.get("复核意见") or "人工核对后入选"
        ticket["办结时间"] = now
        ticket["办结原分"] = original_scores
        ticket["办结展示"] = {
            "工单编号": ticket.get("工单编号"),
            "入选类别": chosen.get("类别名称"),
            "选中类别ID": chosen.get("category_id"),
            "选中身份": chosen.get("类别身份"),
            "父级类别": chosen.get("父级类别"),
            "两项原分": [item.get("原分") for item in original_scores] if original_scores
                        else ticket.get("原分"),
            "两项分数": original_scores,
            "触发两项": [
                {"类别名称": opt.get("类别名称"), "原分": opt.get("得分")}
                for opt in ticket.get("候选选项", [])
            ],
            "分差": ticket.get("分差"),
            "配置阈值": ticket.get("阈值"),
            "树版本": ticket.get("树版本"),
            "办结时间": now,
        }
        self._apply_tree_correction(chosen, ticket)
        self._append_audit(ticket, chosen, ticket["复核人员"])
        self._persist(ticket)

        score_text = "、".join(
            f"{opt.get('类别名称')} {opt.get('得分')}" for opt in ticket.get("候选选项", [])
        )
        message = (
            f"候选复核单 {ticket['工单编号']} 已办结：入选「{chosen.get('类别名称')}」"
            f"（实际身份 {chosen.get('类别身份')}，父级「{chosen.get('父级类别')}」）；"
            f"触发申请的两项原分：{score_text}（分差 {ticket.get('分差')}，门槛 {ticket.get('阈值')}）"
        )
        return ticket, message

    def _apply_tree_correction(self, chosen: dict[str, Any], ticket: dict[str, Any]) -> None:
        """办结结论业务更正分类树：入选类别确认，并留痕工单与复核结论。"""
        cid = chosen.get("category_id")
        cats = store.rows("category")
        target = None
        if cid is not None:
            target = next((row for row in cats if int(row.get("id", -1)) == int(cid)), None)
        if target is None:
            # 身份缺失时退化为按名称+父级定位。
            target = next(
                (row for row in cats
                 if str(row.get("类别名称") or "") == str(chosen.get("类别名称") or "")
                 and str(row.get("父级类别") or "") == str(chosen.get("父级类别") or "")),
                None,
            )
        if target is not None:
            target["status"] = "已确认"
            target["pending"] = False
            target["abnormal"] = False
            target["复核工单"] = ticket.get("工单编号")
            target["最近复核结论"] = "同级候选复核入选"
            target["业务更正时间"] = now_text()
            target["复核入选身份"] = chosen.get("类别身份")
            store.write_rows("category", cats)

    def _append_audit(self, ticket: dict[str, Any], chosen: dict[str, Any], operator: str) -> None:
        audits = store.rows("audit")
        new_id = max((int(row.get("id", 0)) for row in audits), default=0) + 1
        audits.append({
            "id": new_id,
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "操作时间": today_text(),
            "操作类型": "同级候选复核办结",
            "操作人员": operator,
            "影响范围": f"{ticket.get('工单编号')} 入选 {chosen.get('类别名称')}（{chosen.get('类别身份')}）",
            "登记编号": f"AUDI-CR-{ticket.get('id'):04d}-{new_id:03d}",
            "负责人": ticket.get("负责人") or operator,
            "附注": f"触发原分 {ticket.get('原分')}，分差 {ticket.get('分差')}",
        })
        store.write_rows("audit", audits)

    def reprepare(self, ref: Any, body_overrides: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str]:
        ticket = self.find_ticket(ref)
        if ticket is None:
            return None, f"候选复核单 {ref} 不存在"
        body = dict(ticket.get("准备参数") or {})
        body.pop("reused", None)
        if body_overrides:
            body.update(body_overrides)
        # 优先用原单锁定的同一树版本复原；归档缺失时引擎会回退到当前树读取。
        body.setdefault("pinned_tree_version", ticket.get("树版本"))
        result = self.prepare(body)
        new_ticket = result.get("ticket")
        if new_ticket is None:
            return None, result.get("message", "重新准备未生成候选单")
        return new_ticket, f"已按原触发参数与树版本 {ticket.get('树版本')} 重新准备候选复核单 {new_ticket.get('工单编号')}"

    def rename_category(self, ref: Any, values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        cats = store.rows("category")
        target = self._find_record(cats, ref, code_keys=["登记编号"])
        if target is None and str(ref).isdigit():
            target = next((row for row in cats if int(row.get("id", -1)) == int(ref)), None)
        if target is None:
            return None, f"类别 {ref} 不存在"
        if values.get("类别名称") or values.get("name") or values.get("新名称"):
            target["类别名称"] = str(values.get("类别名称") or values.get("name") or values.get("新名称"))
        if values.get("父级类别") or values.get("parent_name") or values.get("新父级"):
            target["父级类别"] = str(values.get("父级类别") or values.get("parent_name") or values.get("新父级"))
        if values.get("父级ID") not in (None, ""):
            target["父级ID"] = values.get("父级ID")
        store.write_rows("category", cats)
        return target, f"类别已更名/移动为「{target.get('类别名称')}」，历史候选单仍按冻结快照留档"


engine = SiblingReviewEngine()


# ---------------------------------------------------------------------------
# 通用资源服务：把两个新模块接入统一 /api/{module} 路由与工作台
# ---------------------------------------------------------------------------

class ReviewBandService(BaseModuleService):
    MODULE = BAND_MODULE
    ENTITY = "复核区间设置"
    OPERATION_TERM = "确认区间"
    LIST_FIELDS = [
        "配置名称", "复核区间", "区间下限", "区间上限", "分差阈值", "阈值", "门槛",
        "分数区间", "适用类别范围", "适用类别", "范围", "配置参数",
        "负责人", "判定说明", "登记编号", "附注",
    ]
    REQUIRED_FIELDS = ["配置名称"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "确认区间": "已确认", "确认设置": "已确认", "确认复核区间": "已确认",
        "确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    RUN_ACTIONS = {
        "自动分流", "执行分流", "生成分流复核", "生成候选复核单",
        "同级分差核验", "核验同级分差", "执行同级复核", "运行复核区间",
    }

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        # 负责人登记区间时若一并给出两项评分，设置落库后立即分流生成候选单。
        if entry is not None and not missing and engine.extract_candidates(values):
            result = engine.prepare({**values, "config_id": entry.get("id")})
            tickets = result.get("tickets") or ([result["ticket"]] if result.get("ticket") else [])
            entry["生成候选单IDs"] = [ticket.get("id") for ticket in tickets]
            entry["最近候选单"] = tickets[0].get("工单编号") if tickets else None
            entry["最近分流消息"] = result.get("message")
        return entry, missing

    def _run_action(
        self,
        entry_id: int,
        action: str,
        payload: Any | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action in self.RUN_ACTIONS:
            cfg = store.find(self.MODULE, entry_id)
            if cfg is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            values: dict[str, Any] = {}
            if payload is not None and isinstance(getattr(payload, "values", None), dict):
                values.update(payload.values)
            body = dict(values)
            body.setdefault("config_id", entry_id)
            body.setdefault("config", cfg)
            result = engine.prepare(body)
            ticket = result.get("ticket")
            if ticket is None:
                cfg["最近分流结果"] = result.get("message")
                return cfg, result.get("message", "未生成候选复核单")
            cfg["最近候选单"] = ticket.get("工单编号")
            cfg["最近分流时间"] = now_text()
            return ticket, result.get("message", "已生成候选复核单")
        return super()._run_action(entry_id, action, payload)


class CandidateTicketService(BaseModuleService):
    MODULE = TICKET_MODULE
    ENTITY = "候选复核单"
    OPERATION_TERM = "办结候选单"
    LIST_FIELDS = [
        "工单编号", "单号", "候选单号", "类型", "触发来源", "配置名称", "规则名称",
        "树版本", "范围", "适用类别范围", "父级类别", "父级说明", "共用业务解释",
        "候选选项", "选项", "两项原分", "原分", "分差", "阈值", "复核区间",
        "入选类别", "选中类别ID", "选中选项", "复核人员", "复核意见", "办结时间",
        "中断原因", "负责人", "登记编号", "附注",
    ]
    REQUIRED_FIELDS = []
    STATUS_ORDER = TICKET_STATUSES
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS = ["撤回工单", "撤回候选单"]

    def _run_action(
        self,
        entry_id: int,
        action: str,
        payload: Any | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        ticket = store.find(self.MODULE, entry_id)
        if ticket is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        selection, extra = selection_from_payload(payload)
        suffix = parse_action_suffix(action)
        if selection is None and suffix is not None and action not in COMPLETE_ACTIONS:
            selection = suffix

        if action in COMPLETE_ACTIONS or (suffix is not None and any(verb in action for verb in ("办结", "确认入选", "入选"))):
            chosen, message = engine.complete(
                entry_id, selection,
                reviewer=extra.get("reviewer") or getattr(payload, "remark", None),
                opinion=extra.get("opinion"),
                parent_hint=extra.get("parent_hint"),
            )
            return chosen, message

        if action in INTERRUPT_ACTIONS:
            return engine.interrupt(entry_id, reason=extra.get("reason"), operator=extra.get("reviewer"))

        if action in RESUME_ACTIONS:
            return engine.resume(entry_id, operator=extra.get("reviewer"))

        if action in REPREPARE_ACTIONS:
            return engine.reprepare(entry_id, (getattr(payload, "values", None) if payload is not None else None))

        if action in WITHDRAW_ACTIONS:
            return engine.withdraw(entry_id, reason=extra.get("reason"))

        # 兼容标准状态动作（如「提交确认」）。
        if action == "提交确认":
            ticket["status"] = TICKET_PENDING
            ticket["pending"] = True
            return ticket, f"{self.ENTITY}已提交"
        if action == "撤回记录":
            return engine.withdraw(entry_id)

        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"


band_service = ReviewBandService()
ticket_service = CandidateTicketService()
