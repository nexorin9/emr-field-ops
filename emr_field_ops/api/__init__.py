"""emr_field_ops.api — FastAPI 后端

对外暴露 4 类路由（与 spec.md §6 参考地基对照）：
  - /api/check/*    巡检启停 / 状态 / WebSocket 实时命中流（T8）
  - /api/hits/*     命中清单浏览（T8）
  - /api/tickets/*  整改工单状态推进 / 导出（T8）
  - /api/env/check  环境门检测（T8）

参考 MediaCrawler/api/main.py 的 CORS + lifespan + 路由分组模式，
融合后改写为核对引擎（CheckerFactory 派发）+ 工单状态机。
"""

from __future__ import annotations

__all__ = ["main"]
