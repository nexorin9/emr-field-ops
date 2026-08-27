"""emr_field_ops.checkers.base — 核对器抽象基类

提供 4 项核心能力：
  - run(case) -> List[HitEvent]   子类实现
  - emit_hit(...) -> dict         构造命中事件；同 run 内 (case_id, field, rule_id) 幂等
  - _append_jsonl(hit)            追加到 runs/<run_id>/hits/<subsystem>.jsonl（线程安全）
  - _dedup_key(...)               run_id + case_id + field + rule_id 幂等键

设计要点（spec.md §4 closure_dimensions 落地）：
  - hits 目录按 subsystem 分片，append-only；
  - 幂等去重键 = run_id + case_id + field + rule_id，
    同 run 内同一 case 同 field 同 rule 只落 1 条 JSONL（spec §3 命中归因确定性）。
  - 跨 run 隔离（run_id 本身唯一），不需要再叠加 run epoch。
  - 不依赖 LLM；命中归因走确定性规则（spec §3 ai_role: none）。
"""

from __future__ import annotations

import json
import os
import threading
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

# 默认 runs 目录（可被环境变量 RUNS_DIR 覆盖；测试通过 runs_dir 参数覆盖）
DEFAULT_RUNS_DIR = os.environ.get("RUNS_DIR", "./runs")


class AbstractChecker(ABC):
    """核对器抽象基类

    子类需实现：
      - subsystem: str（与 CheckerFactory.CRAWLERS 的 key 对齐）
      - run(case) -> List[HitEvent]：内部使用 self.emit_hit(...) 构造命中事件

    注：原占位基类位于 checkers/__init__.py（已删除）；
    真实含 emit_hit / _append_jsonl / _dedup_key 的实现位于本文件，
    由 checkers/__init__.py re-export。
    """

    #: 子类必须覆盖：子系统标识（与 field_aliases.yaml 的 subsystem 字符串对齐）
    subsystem: str = ""

    def __init__(self, runs_dir: Optional[Path] = None) -> None:
        self.runs_dir = Path(runs_dir) if runs_dir else Path(DEFAULT_RUNS_DIR)
        # 进程内 dedup 锁（多核对器并发写同一 JSONL 时防行交错）
        self._lock = threading.Lock()
        # per-run dedup key set；run_id -> Set[str]
        self._seen_dedup_keys: Dict[str, Set[str]] = {}

    # ------------------------------------------------------------------
    # 抽象入口：子类必须实现
    # ------------------------------------------------------------------

    @abstractmethod
    def run(self, case: Dict[str, Any]) -> List[Dict[str, Any]]:
        """对单条病例执行核对，返回命中事件列表

        子类实现建议：
            hits: List[dict] = []
            for rule in self._rules(case):
                hit = self.emit_hit(...)
                if hit is not None:
                    hits.append(hit)
            return hits

        子类可选择只 collect 不落盘（落盘由统一的 fan-out 调度器负责），
        也可直接调用 self._append_jsonl(hit) 自行落盘。
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # 命中事件构造（子类调用入口）
    # ------------------------------------------------------------------

    def emit_hit(
        self,
        *,
        run_id: str,
        case_id: str,
        field: str,
        rule_id: str,
        actual: Any,
        expected: Any,
        diff_type: str,
        severity: str,
        message: Optional[str] = None,
        ts: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """构造一条命中事件；同 run 内 (case_id, field, rule_id) 已存在则跳过。

        Returns:
            dict 命中事件（含 run_id / ts / subsystem / case_id / field /
                  actual / expected / diff_type / rule_id / severity / message），
                  或 None 表示已去重跳过。
        """
        if not case_id:
            # 没有 case_id 视为异常输入，不构造 hit
            return None
        dedup = self._dedup_key(run_id, case_id, field, rule_id)
        with self._lock:
            seen = self._seen_dedup_keys.setdefault(run_id, set())
            if dedup in seen:
                return None
            seen.add(dedup)
        hit: Dict[str, Any] = {
            "run_id": run_id,
            "ts": ts or datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "subsystem": self.subsystem,
            "case_id": case_id,
            "field": field,
            "actual": actual,
            "expected": expected,
            "diff_type": diff_type,
            "rule_id": rule_id,
            "severity": severity,
        }
        if message is not None:
            hit["message"] = message
        return hit

    # ------------------------------------------------------------------
    # JSONL 落盘
    # ------------------------------------------------------------------

    def _hits_path(self, run_id: str) -> Path:
        """runs/<run_id>/hits/<subsystem>.jsonl"""
        return self.runs_dir / run_id / "hits" / f"{self.subsystem}.jsonl"

    def _append_jsonl(self, hit: Dict[str, Any]) -> None:
        """追加一条 hit 到 hits/<subsystem>.jsonl（线程安全）"""
        path = self._hits_path(hit["run_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(hit, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            with path.open("a", encoding="utf-8") as fp:
                fp.write(line + "\n")

    # ------------------------------------------------------------------
    # 幂等去重
    # ------------------------------------------------------------------

    @staticmethod
    def _dedup_key(run_id: str, case_id: str, field: str, rule_id: str) -> str:
        """幂等去重键：run_id + case_id + field + rule_id

        设计：跨 run 由 run_id 天然隔离；同 run 内同一 case 同 field 同 rule 只落 1 条。
        """
        return f"{run_id}|{case_id}|{field}|{rule_id}"


__all__ = ["AbstractChecker"]