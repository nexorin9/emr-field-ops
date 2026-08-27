"""emr_field_ops.compare_baseline — Excel 台账 vs EMR 巡检 hits 差异对照 CLI（T21）

CLI 入口（spec §3 工作闭环「Excel 抽检 vs 巡检」基础方案对比）：

    python -m emr_field_ops.compare_baseline <run_id> --baseline baseline.xlsx

- 用 ``openpyxl`` 读 baseline xlsx（期望含 ``case_id`` / ``field`` 列，可选
  ``expected`` / ``actual`` / ``subsystem`` / ``severity`` 等）；
- 读 ``runs/<run_id>/hits/*.jsonl`` 全部核对引擎命中事件；
- 按 ``(case_id, field)`` 键交叉对比 → 输出 ``baseline_diff.csv``（UTF-8 BOM），
  每行带 ``source`` 列（``baseline`` / ``crawler`` / ``both``）区分三方来源：
    - ``both``        — 巡检 + 台账都记录了该差异（口径相互印证）
    - ``crawler_only`` — 巡检新发现，台账尚未记录（巡检比人工台账敏感）
    - ``baseline_only`` — 台账记录但巡检未命中（巡检可能漏检，需人工复核）
- 调 ``AuditLogger.append(action=AuditAction.COMPARE_BASELINE, ...)`` 写入
  ``runs/<run_id>/audit.log`` 一行审计，含 ``payload_hash`` 与 ``counts``。
- 不修改任何 EMR / HIS 数据；纯只读对比，便于医务科对账。

字段口径与 spec §2.2 HitEvent 字段保持一致；CSV 列序固定，医务科可直接
把 diff 导入 Excel 看「来源」列做处置分类。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

from .audit import AuditAction, create_audit_logger


# CSV 字段顺序（与 spec §2.2 HitEvent 字段一致；source 列是本任务新增）
CSV_FIELDS: List[str] = [
    "run_id",
    "case_id",
    "subsystem",
    "field",
    "source",
    "actual",
    "expected",
    "rule_id",
    "diff_type",
    "severity",
    "message",
]

# source 列取值（spec §3「来源分类」语义）
SOURCE_BOTH = "both"
SOURCE_CRAWLER_ONLY = "crawler_only"
SOURCE_BASELINE_ONLY = "baseline_only"

DEFAULT_OUT_BASENAME = "baseline_diff"


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------


def _hits_dir(runs_dir: Path, run_id: str) -> Path:
    """``runs/<run_id>/hits/`` 路径派生"""
    return runs_dir / run_id / "hits"


def _now_iso() -> str:
    """当前 UTC 时间，秒精度（ISO 8601）"""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_crawler_hits(runs_dir: Path, run_id: str) -> List[Dict[str, Any]]:
    """读 ``runs/<run_id>/hits/*.jsonl`` 全部命中事件

    行为：
      - hits 目录不存在 → 空列表（上层 compare_baseline 抛 CompareBaselineError）
      - JSONL 单行解析失败 → 跳过（避免单行损坏拖垮整批对比）
      - 非 dict 行 → 跳过
    """
    hits_dir = _hits_dir(runs_dir, run_id)
    if not hits_dir.exists():
        return []

    hits: List[Dict[str, Any]] = []
    for path in sorted(hits_dir.glob("*.jsonl")):
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                hits.append(data)
    return hits


def _read_baseline_xlsx(xlsx_path: Path) -> List[Dict[str, Any]]:
    """读 baseline xlsx 文件，期望列：``case_id`` / ``field`` 必填

    兼容列名（中文优先，英文兜底）：
      - case_id / 病案号 / 住院号（统一为 case_id）
      - field / 字段
      - expected / 期望值 / 规范值
      - actual / 当前值 / 命中值
      - subsystem / 子系统
      - severity / 严重度
      - diff_type / 差异类型
      - rule_id / 规则 ID
      - message / 备注

    Raises:
        CompareBaselineError: xlsx 不存在 / 缺少必填列 / openpyxl 未安装
    """
    try:
        from openpyxl import load_workbook  # type: ignore[import-untyped]
    except ImportError as exc:
        raise CompareBaselineError(
            "openpyxl 未安装；请 pip install openpyxl>=3.1"
        ) from exc

    if not xlsx_path.exists():
        raise CompareBaselineError(
            f"baseline xlsx 不存在: {xlsx_path}"
        )

    # 中文 → 英文列名映射（spec §2.2 字段口径兼容）
    HEADER_ALIASES: Dict[str, str] = {
        "case_id": "case_id",
        "病案号": "case_id",
        "住院号": "case_id",
        "field": "field",
        "字段": "field",
        "expected": "expected",
        "期望值": "expected",
        "规范值": "expected",
        "actual": "actual",
        "当前值": "actual",
        "命中值": "actual",
        "subsystem": "subsystem",
        "子系统": "subsystem",
        "severity": "severity",
        "严重度": "severity",
        "diff_type": "diff_type",
        "差异类型": "diff_type",
        "rule_id": "rule_id",
        "规则ID": "rule_id",
        "规则id": "rule_id",
        "message": "message",
        "备注": "message",
    }

    wb = load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        ws = wb.active
        rows: List[Dict[str, Any]] = []
        headers: List[str] = []
        seen_header = False
        for row in ws.iter_rows(values_only=True):
            if not seen_header:
                headers = [
                    str(c).strip() if c is not None else "" for c in row
                ]
                # 校验必填列
                mapped = {HEADER_ALIASES.get(h, h) for h in headers if h}
                if "case_id" not in mapped or "field" not in mapped:
                    raise CompareBaselineError(
                        f"baseline xlsx 缺少必填列 case_id / field；实际列：{headers}"
                    )
                seen_header = True
                continue
            if not any(row):
                continue  # 跳过空行
            record: Dict[str, Any] = {}
            for h, v in zip(headers, row):
                if not h:
                    continue
                canonical = HEADER_ALIASES.get(h, h)
                record[canonical] = "" if v is None else (
                    str(v).strip() if isinstance(v, str) else v
                )
            if record.get("case_id") and record.get("field"):
                rows.append(record)
        return rows
    finally:
        wb.close()


def _hit_key(hit: Dict[str, Any]) -> str:
    """命中事件的对比键 ``case_id|field``"""
    return f"{hit.get('case_id', '')}|{hit.get('field', '')}"


def _baseline_key(record: Dict[str, Any]) -> str:
    """baseline xlsx 行的对比键 ``case_id|field``"""
    return f"{record.get('case_id', '')}|{record.get('field', '')}"


def _coerce_str(value: Any) -> str:
    """把任意值转字符串；None 视作空串（避免 CSV 写出 'None'）"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


# ---------------------------------------------------------------------------
# 主流程：交叉对比
# ---------------------------------------------------------------------------


def _build_diff_rows(
    crawler_hits: List[Dict[str, Any]],
    baseline_rows: List[Dict[str, Any]],
    run_id: str,
) -> List[Dict[str, Any]]:
    """按 ``(case_id, field)`` 交叉对比 → 返回 diff 行列表

    输出每行字段：
        run_id / case_id / subsystem / field / source / actual / expected /
        rule_id / diff_type / severity / message

    source 取值：
      - ``both``        — 两边都有
      - ``crawler_only`` — 巡检独有（台账尚未记录）
      - ``baseline_only`` — 台账独有（巡检未命中，需人工复核是否巡检漏检）
    """
    by_hit: Dict[str, Dict[str, Any]] = {_hit_key(h): h for h in crawler_hits}
    by_baseline: Dict[str, Dict[str, Any]] = {
        _baseline_key(r): r for r in baseline_rows
    }

    seen: Set[str] = set()
    diffs: List[Dict[str, Any]] = []

    # 1) both：两源都记录该 (case_id, field)
    for key in set(by_hit) & set(by_baseline):
        seen.add(key)
        h = by_hit[key]
        b = by_baseline[key]
        diffs.append(
            {
                "run_id": run_id,
                "case_id": h.get("case_id", "") or b.get("case_id", ""),
                "subsystem": h.get("subsystem", "") or b.get("subsystem", ""),
                "field": h.get("field", "") or b.get("field", ""),
                "source": SOURCE_BOTH,
                "actual": _coerce_str(h.get("actual"))
                or _coerce_str(b.get("actual")),
                "expected": _coerce_str(h.get("expected"))
                or _coerce_str(b.get("expected")),
                "rule_id": _coerce_str(h.get("rule_id"))
                or _coerce_str(b.get("rule_id")),
                "diff_type": _coerce_str(h.get("diff_type"))
                or _coerce_str(b.get("diff_type")),
                "severity": _coerce_str(h.get("severity"))
                or _coerce_str(b.get("severity")),
                "message": _coerce_str(h.get("message"))
                or _coerce_str(b.get("message")),
            }
        )

    # 2) crawler_only：巡检独有
    for key in set(by_hit) - seen:
        seen.add(key)
        h = by_hit[key]
        diffs.append(
            {
                "run_id": run_id,
                "case_id": _coerce_str(h.get("case_id")),
                "subsystem": _coerce_str(h.get("subsystem")),
                "field": _coerce_str(h.get("field")),
                "source": SOURCE_CRAWLER_ONLY,
                "actual": _coerce_str(h.get("actual")),
                "expected": _coerce_str(h.get("expected")),
                "rule_id": _coerce_str(h.get("rule_id")),
                "diff_type": _coerce_str(h.get("diff_type")),
                "severity": _coerce_str(h.get("severity")),
                "message": _coerce_str(h.get("message")),
            }
        )

    # 3) baseline_only：台账独有（巡检未命中，需人工复核是否巡检漏检）
    for key in set(by_baseline) - seen:
        b = by_baseline[key]
        # baseline_only 行必须带「需人工复核」标记，便于医务科一眼识别
        # source 列已带 baseline_only，但 message 加可读提示更稳妥
        base_msg = _coerce_str(b.get("message"))
        if base_msg:
            message = f"{base_msg} [台账独有条目·需人工复核]"
        else:
            message = "Excel 台账有此项但 EMR 巡检未发现，需人工复核"
        diffs.append(
            {
                "run_id": run_id,
                "case_id": _coerce_str(b.get("case_id")),
                "subsystem": _coerce_str(b.get("subsystem")),
                "field": _coerce_str(b.get("field")),
                "source": SOURCE_BASELINE_ONLY,
                "actual": _coerce_str(b.get("actual")),
                "expected": _coerce_str(b.get("expected")),
                "rule_id": _coerce_str(b.get("rule_id")),
                "diff_type": _coerce_str(b.get("diff_type")) or "台账独有条目",
                "severity": _coerce_str(b.get("severity")),
                "message": message,
            }
        )

    # 排序：source 优先级（both > crawler_only > baseline_only）→ case_id → field
    source_order = {
        SOURCE_BOTH: 0,
        SOURCE_CRAWLER_ONLY: 1,
        SOURCE_BASELINE_ONLY: 2,
    }
    diffs.sort(
        key=lambda d: (
            source_order.get(d["source"], 99),
            d.get("case_id", ""),
            d.get("field", ""),
        )
    )
    return diffs


def _write_diff_csv(path: Path, diffs: List[Dict[str, Any]]) -> int:
    """写 diff CSV（UTF-8 BOM + spec §2.2 字段口径）

    Returns:
        写入的行数（含 header 行）
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for d in diffs:
            writer.writerow({k: d.get(k, "") for k in CSV_FIELDS})
    return 1 + len(diffs)


# ---------------------------------------------------------------------------
# 公共 API + CLI 入口
# ---------------------------------------------------------------------------


class CompareBaselineError(Exception):
    """对比失败（CLI 退出码 1）"""


def compare_baseline(
    *,
    runs_dir: Path,
    run_id: str,
    baseline_path: Path,
    out_basename: str = DEFAULT_OUT_BASENAME,
    actor: str = "cli",
) -> Dict[str, Any]:
    """对比 baseline xlsx 与巡检 hits → 输出 diff CSV + 写 audit

    Args:
        runs_dir: ``runs/`` 根目录
        run_id: 巡检 run id
        baseline_path: Excel xlsx 台账路径
        out_basename: 输出 CSV basename（不含扩展名）
        actor: 审计操作者（默认 ``cli``）

    Returns:
        ``{run_id, baseline_path, csv_path, rows_written, counts, audit_record}``

    Raises:
        CompareBaselineError: 无巡检命中 / baseline 为空 / 对比结果为空 /
                              baseline xlsx 不存在或缺必填列
    """
    crawler_hits = _read_crawler_hits(runs_dir, run_id)
    baseline_rows = _read_baseline_xlsx(baseline_path)

    if not crawler_hits:
        raise CompareBaselineError(
            f"run 暂无巡检命中可对比: run_id={run_id} (runs_dir={runs_dir})"
        )
    if not baseline_rows:
        raise CompareBaselineError(
            f"baseline xlsx 为空或无可用条目: {baseline_path}"
        )

    diffs = _build_diff_rows(crawler_hits, baseline_rows, run_id)
    if not diffs:
        raise CompareBaselineError(
            "对比结果为空（既无共同项，也无差异项）"
        )

    csv_path = runs_dir / run_id / f"{out_basename}.csv"
    rows_written = _write_diff_csv(csv_path, diffs)

    counts = {
        SOURCE_BOTH: sum(1 for d in diffs if d["source"] == SOURCE_BOTH),
        SOURCE_CRAWLER_ONLY: sum(
            1 for d in diffs if d["source"] == SOURCE_CRAWLER_ONLY
        ),
        SOURCE_BASELINE_ONLY: sum(
            1 for d in diffs if d["source"] == SOURCE_BASELINE_ONLY
        ),
    }

    logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
    audit_record = logger.append(
        action=AuditAction.COMPARE_BASELINE,
        actor=actor,
        payload={
            "baseline_path": str(baseline_path),
            "out_basename": out_basename,
            "csv_path": str(csv_path),
            "rows_written": rows_written,
            "counts": counts,
            "crawler_hits_count": len(crawler_hits),
            "baseline_rows_count": len(baseline_rows),
            "compared_at": _now_iso(),
        },
    )

    return {
        "run_id": run_id,
        "baseline_path": str(baseline_path),
        "csv_path": str(csv_path),
        "rows_written": rows_written,
        "counts": counts,
        "audit_record": audit_record,
    }


def _build_argparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m emr_field_ops.compare_baseline",
        description=(
            "对比 Excel xlsx 台账与 EMR 巡检 hits，输出含来源列"
            "（both / crawler_only / baseline_only）的差异对照 CSV。"
            "审计写入 runs/<run_id>/audit.log，actor 默认为 cli。"
        ),
    )
    parser.add_argument(
        "run_id",
        help="巡检 run_id（对应 runs/<run_id>/ 目录）",
    )
    parser.add_argument(
        "--baseline",
        required=True,
        help=(
            "Excel xlsx 台账路径（必填；至少含 case_id / field 两列，"
            "可含 expected / actual / subsystem / severity / diff_type / rule_id / message）"
        ),
    )
    parser.add_argument(
        "--out",
        default=DEFAULT_OUT_BASENAME,
        help=f"输出 CSV basename（不含扩展名，默认 {DEFAULT_OUT_BASENAME}）",
    )
    parser.add_argument(
        "--runs-dir",
        default=os.environ.get("RUNS_DIR", "./runs"),
        help="RUNS_DIR 根目录（默认 ./runs；亦可由环境变量 RUNS_DIR 注入）",
    )
    parser.add_argument(
        "--actor",
        default=os.environ.get("EMR_ACTOR", "cli"),
        help="审计操作者（默认 cli，可被 EMR_ACTOR 环境变量覆盖）",
    )
    return parser


def main(argv: List[str] | None = None) -> int:
    parser = _build_argparser()
    args = parser.parse_args(argv)
    runs_dir = Path(args.runs_dir).resolve()
    baseline_path = Path(args.baseline).resolve()

    try:
        result = compare_baseline(
            runs_dir=runs_dir,
            run_id=args.run_id,
            baseline_path=baseline_path,
            out_basename=args.out,
            actor=args.actor,
        )
    except CompareBaselineError as exc:
        print(f"[compare_baseline] 失败: {exc}", file=sys.stderr)
        return 1

    counts = result["counts"]
    print(
        f"[compare_baseline] OK  run_id={result['run_id']}  "
        f"rows={result['rows_written']}  "
        f"both={counts[SOURCE_BOTH]} "
        f"crawler_only={counts[SOURCE_CRAWLER_ONLY]} "
        f"baseline_only={counts[SOURCE_BASELINE_ONLY]}"
    )
    print(f"  - csv: {result['csv_path']}")
    payload_hash = result["audit_record"].get("payload_hash", "")
    print(f"  - audit: {payload_hash[:32]}…  (runs/{result['run_id']}/audit.log)")
    return 0


if __name__ == "__main__":
    sys.exit(main())