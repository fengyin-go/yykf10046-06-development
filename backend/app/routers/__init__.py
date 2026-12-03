"""业务路由汇总：语义化的同级复核路由先注册，统一资源路由兜底。

顺序很重要：``sibling`` 中存在 ``/api/sibling-review/tickets/{ref}`` 等
多段固定路径，必须先于 ``resource`` 的 ``/api/{module}/{entry_id}`` 匹配。
"""
from __future__ import annotations

from app.routers import sibling, resource

ROUTERS = [sibling, resource]
