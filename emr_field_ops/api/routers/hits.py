"""emr_field_ops.api.routers.hits — 命中清单浏览

路由（spec.md §6 参考地基 + T8）：
  - GET /api/hits/{run_id}              返回 hits 目录的 subsystem 摘要
  - GET /api/hits/{run_id}/{subsystem}  流式读 jsonl，返回前 200 行

参考 MediaCrawler/api/routers/data_router.py 的扫描 + 列表模式，
融合后改写为按 subsystem 切片的 hits 清单。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(prefix="/api/hits", tags=["hits"])


def _runs_dir(request: Request) -> Path:
    return Path(request.app.state.runs_dir)


@router.get("/{run_id}")
async def list_hits(run_id: str, request: Request) -> Dict[str, Any]:
    """返回 hits 目录所有 subsystem 的摘要（命中数 + 文件路径 + 时间范围）"""
    runs_dir = _runs_dir(request)
    hits_dir = runs_dir / run_id / "hits"
    if not hits_dir.exists():
        # run 未启动或无命中 → 返回空摘要而不是 404（便于前端重试）
        return {
            "run_id": run_id,
            "hits_dir": str(hits_dir),
            "subsystems": [],
            "total": 0,
        }

    subsystems: List[Dict[str, Any]] = []
    total = 0
    first_ts = None
    last_ts = None
    for path in sorted(hits_dir.glob("*.jsonl")):
        count = 0
        sub_first = None
        sub_last = None
        try:
            with path.open("r", encoding="utf-8") as fp:
                for line in fp:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    count += 1
                    ts = rec.get("ts")
                    if ts:
                        if sub_first is None or ts < sub_first:
                            sub_first = ts
                        if sub_last is None or ts > sub_last:
                            sub_last = ts
        except OSError:
            continue
        subsystems.append(
            {
                "subsystem": path.stem,
                "file": str(path),
                "hits": count,
                "first_ts": sub_first,
                "last_ts": sub_last,
            }
        )
        total += count
        if sub_first and (first_ts is None or sub_first < first_ts):
            first_ts = sub_first
        if sub_last and (last_ts is None or sub_last > last_ts):
            last_ts = sub_last

    return {
        "run_id": run_id,
        "hits_dir": str(hits_dir),
        "subsystems": subsystems,
        "total": total,
        "first_ts": first_ts,
        "last_ts": last_ts,
    }


@router.get("/{run_id}/{subsystem}")
async def list_hits_by_subsystem(
    run_id: str,
    subsystem: str,
    request: Request,
    limit: int = Query(default=200, ge=1, le=2000),
) -> Dict[str, Any]:
    """返回指定 subsystem 的前 N 行命中（默认 200）"""
    runs_dir = _runs_dir(request)
    path = runs_dir / run_id / "hits" / f"{subsystem}.jsonl"
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"未找到 subsystem={subsystem!r} 的 hits 文件: {path}",
        )

    hits: List[Dict[str, Any]] = []
    truncated = False
    try:
        with path.open("r", encoding="utf-8") as fp:
            for i, line in enumerate(fp):
                if i >= limit:
                    # 还有更多：标记 truncated
                    truncated = True
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    hits.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"读取 hits 失败: {exc}",
        )

    return {
        "run_id": run_id,
        "subsystem": subsystem,
        "file": str(path),
        "hits": hits,
        "returned": len(hits),
        "truncated": truncated,
    }


__all__ = ["router"]
