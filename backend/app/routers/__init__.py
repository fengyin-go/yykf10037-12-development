"""业务路由汇总：离场流转路由 + 通用资源路由 + 跨模块协同路由。"""
from __future__ import annotations

from app.routers import cross_module, evacuation, resource

# evacuation 含固定前缀 /api/evacuation，放在通用资源 /api/{module} 之前注册，
# 避免被动态路径抢先匹配。
ROUTERS = [evacuation, resource, cross_module]
