"""emr_field_ops.api.main — FastAPI 入口

参考 MediaCrawler/api/main.py 的 CORS + 路由分组模式（spec.md §6），
融合后提供：
  - CORS：允许 WebUI dev server (http://localhost:5173) 跨域访问
  - lifespan：创建 runs/archive 目录；初始化全局 emr_source + ws_hub
  - 4 类路由：/api/check, /api/hits, /api/tickets, /api/env
  - GET /：服务自检（替代 MediaCrawler 的 serve_frontend；本项目前端是 Vite dev server）

启动命令：
    uvicorn emr_field_ops.api.main:app --host 0.0.0.0 --port 8080
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ..sources import LocalSampleSource, RestEMRSource
from ..sources.base import EMRFieldSource, EMRSourceError
from .routers import check as check_router
from .routers import env as env_router
from .routers import hits as hits_router
from .routers import tickets as tickets_router
from .routers.check import WebSocketHub

# 默认服务端口（与 .env.example 一致）
DEFAULT_PORT = int(os.environ.get("PORT", "8080"))


def _build_emr_source() -> EMRFieldSource:
    """按 EMR_SOURCE 环境变量构造数据源；默认 LocalSampleSource"""
    src = (os.environ.get("EMR_SOURCE") or "local").lower()
    if src == "rest":
        try:
            return RestEMRSource(
                base_url=os.environ.get("EMR_HTTP_BASE"),
                token=os.environ.get("EMR_HTTP_TOKEN"),
            )
        except EMRSourceError:
            # 未配置 base_url → 回退到 local，避免启动失败
            logging.getLogger(__name__).warning(
                "EMR_SOURCE=rest 但 EMR_HTTP_BASE 未配置，回退到 LocalSampleSource"
            )
            return LocalSampleSource()
    return LocalSampleSource()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时：建 runs/archive 目录 + 初始化全局 emr_source + ws_hub

    关闭时：emr_source 默认无需清理（HTTP 客户端在调用时按请求创建）。
    """
    # 优先取 create_app() 显式注入的 runs_dir，否则取环境变量，否则用 ./runs
    runs_dir_value = getattr(app.state, "_runs_dir_override", None)
    if runs_dir_value is None:
        runs_dir_value = os.environ.get("RUNS_DIR", "./runs")
    runs_dir = Path(runs_dir_value).resolve()
    runs_dir.mkdir(parents=True, exist_ok=True)
    archive_dir = runs_dir / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)

    # emr_source：优先 create_app() 注入
    emr_source_value = getattr(app.state, "_emr_source_override", None)
    if emr_source_value is None:
        emr_source_value = _build_emr_source()

    # 暴露给 routers：runs_dir / archive_dir / emr_source / ws_hub
    app.state.runs_dir = runs_dir
    app.state.archive_dir = archive_dir
    app.state.emr_source = emr_source_value
    app.state.ws_hub = WebSocketHub()
    logging.getLogger(__name__).info(
        "emr-field-ops api started: runs_dir=%s source=%s",
        runs_dir,
        app.state.emr_source.name,
    )
    try:
        yield
    finally:
        # 清理钩子；后续 task 可在此释放连接池
        pass


def create_app(
    *,
    runs_dir: Optional[str | os.PathLike[str]] = None,
    emr_source: Optional[EMRFieldSource] = None,
) -> FastAPI:
    """工厂方法（便于测试注入 runs_dir / emr_source）

    Args:
        runs_dir: 覆盖默认 RUNS_DIR
        emr_source: 覆盖默认 LocalSampleSource（测试可用 in-memory 替身）
    """
    app = FastAPI(
        title="emr-field-ops API",
        description="电子病历现场作业系统后端（核对引擎 + 工单回写）",
        version="0.1.0",
        lifespan=lifespan,
    )

    # 把注入值存到 state，lifespan 启动时优先读
    if runs_dir is not None:
        app.state._runs_dir_override = runs_dir
    if emr_source is not None:
        app.state._emr_source_override = emr_source

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",  # Vite dev server
            "http://localhost:3000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:3000",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 注册 4 类路由（参考 MediaCrawler/api/main.py 的 include_router 模式）
    app.include_router(check_router.router)
    app.include_router(hits_router.router)
    app.include_router(tickets_router.router)
    app.include_router(env_router.router)

    @app.get("/")
    async def root() -> Dict[str, Any]:
        """服务自检（替代源仓库的 serve_frontend；前端 dev server 由 Vite 提供）"""
        return {
            "service": "emr-field-ops",
            "version": "0.1.0",
            "docs": "/docs",
            "endpoints": [
                "/api/check/start",
                "/api/check/stop/{run_id}",
                "/api/check/status/{run_id}",
                "/api/check/ws/{run_id}",
                "/api/hits/{run_id}",
                "/api/hits/{run_id}/{subsystem}",
                "/api/tickets/confirm",
                "/api/tickets/reject",
                "/api/tickets/export",
                "/api/env/check",
            ],
        }

    @app.get("/api/health")
    async def health() -> Dict[str, Any]:
        return {"status": "ok"}

    return app


# 全局 app 实例（uvicorn emr_field_ops.api.main:app 直接用）
app = create_app()


__all__ = ["app", "create_app", "DEFAULT_PORT"]
