"""业务路由汇总：通用资源路由 + S19 工作流语义路由。

工作流路由必须先于通用资源路由注册：``/api/workflow/cases`` 这类两段路径
会被资源路由的 ``GET /api/{module}/{entry_id}``（entry_id 为 int）抢先匹配。
"""
from __future__ import annotations

from app.routers import resource, workflow

ROUTERS = [workflow, resource]
