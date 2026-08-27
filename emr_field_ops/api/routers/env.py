"""emr_field_ops.api.routers.env — 环境门检测

路由（T8）：
  - GET /api/env/check  检测 EMR 字段可读性 + 磁盘可写 + 端口空闲

参考 MediaCrawler/api/main.py 的 /api/env/check 模式，
融合后改写为：EMRFieldSource.ping() + 磁盘写测试 + 端口探测。
"""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Request

from ...sources.base import EMRFieldSource, EMRSourceError

router = APIRouter(prefix="/api/env", tags=["env"])


def _check_port_free(host: str, port: int) -> bool:
    """端口空闲检查：能 bind 即视为空闲"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


@router.get("/check")
async def env_check(request: Request) -> Dict[str, Any]:
    """环境门检测（spec.md §4 closure_dimensions「环境门」）"""
    runs_dir: Path = Path(request.app.state.runs_dir)
    emr_source: EMRFieldSource = request.app.state.emr_source

    # 1) EMR 字段数据源端口可达性
    source_status: Dict[str, Any] = {}
    try:
        source_status = emr_source.ping()
    except EMRSourceError as exc:
        source_status = {"emr_field_source": "error", "reason": str(exc)}
    except Exception as exc:  # 兜底
        source_status = {"emr_field_source": "error", "reason": repr(exc)}

    # 2) RUNS_DIR 可写性
    disk_status: Dict[str, Any] = {"disk": "ok"}
    try:
        runs_dir.mkdir(parents=True, exist_ok=True)
        probe = runs_dir / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        disk_status = {"disk": "error", "reason": str(exc)}

    # 3) PORT 空闲性（默认 8080，可被环境变量 PORT 覆盖）
    import os
    try:
        host = os.environ.get("HOST", "0.0.0.0")
        port = int(os.environ.get("PORT", "8080"))
    except ValueError:
        host, port = "0.0.0.0", 8080
    port_free = _check_port_free("127.0.0.1", port)
    port_status = {
        "host": host,
        "port": port,
        "free": port_free,
        "status": "ok" if port_free else "in_use",
    }

    # 4) 整体可跳过判定：任一关键项失败 → warn，全部 ok → ok
    overall = "ok"
    if (
        source_status.get("emr_field_source") not in ("ok", "reachable")
        or disk_status.get("disk") != "ok"
    ):
        overall = "warn"

    return {
        "overall": overall,
        "emr_field_source": source_status,
        "disk": disk_status,
        "port_8080": port_status,
    }


__all__ = ["router"]
