"""emr_field_ops.alias_table_validate — 字段口径别名表合法性校验 CLI（T32）

CLI 入口（spec §3「改别名表前先 dry-run」）：

    python -m emr_field_ops.alias_table_validate \\
        data/sources/field_aliases.yaml \\
        --samples-root data/samples \\
        --runs-dir ./runs \\
        --run-id alias-validate-2026-08-28 \\
        --out alias_validate_report.json

校验项（按 task.json §32 步骤 2）：
  (a) **命名冲突** — 同 (subsystem, field) 重复声明，或同 (subsystem, canonical)
      重复声明；以及跨 subsystem 同 canonical 未在 shared_canonicals 显式声明
      优先级（任一发生 → ERROR + exit 1）。
  (b) **跨子系统引用合法性** — shared_canonicals 里声明的 subsystem 必须在
      fields 表里有同名 canonical 字段；未声明 → ERROR + exit 1。
  (c) **字段覆盖率** — 扫 data/samples/<subsystem>/*.json 收集实际字段集合，
      与 aliases 表覆盖字段对比，缺失字段清单输出 WARN（exit 0 但 stderr
      输出告警）。覆盖率 ≥80% 视为健康。
  (d) **JSON Schema 合法性** — version / subsystem / severity / diff_type /
      pattern 可编译 / enum 非空 list（任何 schema 违反 → ERROR）。
  (e) **rule_id 命名约定** — rule_id 必须以 <子系统>- 开头（前缀不一致 → ERROR）。

退出码语义（task.json §32 步骤 3）：
  - 全部 OK → exit 0
  - 仅 WARN（覆盖率告警） → exit 0 但 stderr 输出告警
  - 任意 ERROR（命名冲突 / 跨子系统引用缺失 / schema 违反 / rule_id 命名）
    → exit 1

写审计（spec §4 closure_dimensions「安全审计」）：
  - 调 ``AuditLogger.append(action=AuditAction.ALIAS_TABLE_VALIDATE, ...)``
    写入 ``runs/<run_id>/audit.log``，payload 含版本号 + 错误计数 + 告警计数
    + 字段覆盖率 + missing_fields 列表，便于信息科追溯。
  - audit log 是「干跑」证据；不修改 EMR / 任何业务数据。

不修改任何 EMR / HIS 数据；纯只读校验，便于医务科 / 信息科在改别名表前
先 dry-run。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

import yaml

from .audit import AuditAction, create_audit_logger


# ---------------------------------------------------------------------------
# 常量（与 data/sources/field_aliases.schema.json + spec §2.2 一致）
# ---------------------------------------------------------------------------

VALID_SUBSYSTEM_DIRS: Tuple[str, ...] = (
    "case_header",
    "consent",
    "order",
    "nursing",
)

VALID_SEVERITIES: Tuple[str, ...] = ("high", "mid", "low")

VALID_DIFF_TYPES: Tuple[str, ...] = (
    "缺项",
    "口径差",
    "时间序冲突",
    "签字缺失",
    "版本不一致",
)

# rule_id 前缀映射（命名约定：<子系统>-...）
RULE_ID_PREFIX: Dict[str, str] = {
    "case_header": "首页-",
    "consent": "同意书-",
    "order": "医嘱-",
    "nursing": "护理-",
}

# 默认覆盖率阈值（覆盖率 < 80% → WARN）
COVERAGE_WARN_THRESHOLD = 0.80

DEFAULT_REPORT_BASENAME = "alias_validate_report"


# ---------------------------------------------------------------------------
# 异常类型
# ---------------------------------------------------------------------------


class AliasTableValidationError(Exception):
    """致命校验错误（exit 1）"""


class AliasTableLoadError(AliasTableValidationError):
    """YAML 加载或 schema 字段缺失"""


# ---------------------------------------------------------------------------
# 报告 dataclass-like dict（顶层 keys 固定）
# ---------------------------------------------------------------------------


def _empty_report(
    *,
    yaml_path: Path,
    samples_root: Path,
    run_id: str,
) -> Dict[str, Any]:
    """返回空报告骨架（便于测试断言 keys 完整）"""
    return {
        "yaml_path": str(yaml_path),
        "samples_root": str(samples_root),
        "run_id": run_id,
        "version": None,
        "fields_total": 0,
        "subsystems_covered": [],
        "errors": [],          # List[Dict]; 每条 {kind, message, location?}
        "warnings": [],        # List[Dict]; 同上
        "coverage": {},        # Dict[subsystem, dict{declared, actual, ratio, missing[]}]
        "shared_canonicals": [],  # List[canonical_name]
        "ok": False,           # 全绿才 True
        "exit_code": 1,        # 默认 1（无 errors 时会改为 0）
    }


# ---------------------------------------------------------------------------
# 加载 + schema 校验
# ---------------------------------------------------------------------------


def _load_yaml(path: Path) -> Dict[str, Any]:
    """加载 field_aliases.yaml，失败抛 AliasTableLoadError"""
    if not path.is_file():
        raise AliasTableLoadError(f"YAML 不存在: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise AliasTableLoadError(f"YAML 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise AliasTableLoadError(f"YAML 顶层必须是 mapping（实际 {type(data).__name__}）")
    if "fields" not in data:
        raise AliasTableLoadError("YAML 缺少 'fields' 顶层键")
    if not isinstance(data["fields"], list) or not data["fields"]:
        raise AliasTableLoadError("'fields' 必须是非空 list")
    return data


def _validate_decl_schema(
    decl: Dict[str, Any],
    idx: int,
    errors: List[Dict[str, Any]],
) -> None:
    """校验单条字段声明的 schema 合法性（追加到 errors 列表）

    检查项：
      - subsystem / field / canonical / aliases / severity / diff_type / rule_id 必填
      - subsystem ∈ VALID_SUBSYSTEM_DIRS
      - severity ∈ VALID_SEVERITIES
      - diff_type ∈ VALID_DIFF_TYPES
      - rule_id 前缀匹配 RULE_ID_PREFIX[subsystem]
      - aliases 非空 list + 元素唯一 + canonical ∈ aliases
      - pattern 字段如存在则必须可被 re.compile
      - enum 字段如存在则必须非空 list
    """
    loc = f"fields[{idx}]"
    required = ("subsystem", "field", "canonical", "aliases", "severity", "diff_type", "rule_id")
    for k in required:
        if k not in decl or decl[k] is None:
            errors.append({
                "kind": "schema_missing_field",
                "message": f"{loc}: 必填字段 {k!r} 缺失",
                "location": loc,
            })

    sub = decl.get("subsystem")
    if sub is not None and sub not in VALID_SUBSYSTEM_DIRS:
        errors.append({
            "kind": "schema_subsystem_invalid",
            "message": f"{loc}: subsystem={sub!r} 不在白名单 {VALID_SUBSYSTEM_DIRS}",
            "location": loc,
        })

    sev = decl.get("severity")
    if sev is not None and sev not in VALID_SEVERITIES:
        errors.append({
            "kind": "schema_severity_invalid",
            "message": f"{loc}: severity={sev!r} 不在白名单 {VALID_SEVERITIES}",
            "location": loc,
        })

    dt = decl.get("diff_type")
    if dt is not None and dt not in VALID_DIFF_TYPES:
        errors.append({
            "kind": "schema_diff_type_invalid",
            "message": f"{loc}: diff_type={dt!r} 不在白名单 {VALID_DIFF_TYPES}",
            "location": loc,
        })

    rid = decl.get("rule_id")
    sub_for_prefix = sub if sub in RULE_ID_PREFIX else None
    if rid is not None and sub_for_prefix is not None:
        expected = RULE_ID_PREFIX[sub_for_prefix]
        if not rid.startswith(expected):
            errors.append({
                "kind": "rule_id_prefix_mismatch",
                "message": (
                    f"{loc}: rule_id={rid!r} 必须以 {expected!r} 开头"
                    f"（subsystem={sub!r} 的命名约定）"
                ),
                "location": loc,
            })

    aliases = decl.get("aliases")
    if aliases is not None:
        if not isinstance(aliases, list) or len(aliases) == 0:
            errors.append({
                "kind": "schema_aliases_invalid",
                "message": f"{loc}: aliases 必须非空 list",
                "location": loc,
            })
        else:
            if len(set(aliases)) != len(aliases):
                errors.append({
                    "kind": "schema_aliases_duplicates",
                    "message": f"{loc}: aliases 含重复元素: {aliases}",
                    "location": loc,
                })
            canon = decl.get("canonical")
            if canon is not None and canon not in aliases:
                errors.append({
                    "kind": "schema_canonical_not_in_aliases",
                    "message": (
                        f"{loc}: canonical={canon!r} 不在 aliases 中"
                        "（保证口径归一对调用方透明）"
                    ),
                    "location": loc,
                })

    pattern = decl.get("pattern")
    if pattern is not None:
        try:
            re.compile(pattern)
        except re.error as exc:
            errors.append({
                "kind": "schema_pattern_uncompilable",
                "message": f"{loc}: pattern={pattern!r} 不可编译 → {exc}",
                "location": loc,
            })

    enum = decl.get("enum")
    if enum is not None:
        if not isinstance(enum, list) or not enum:
            errors.append({
                "kind": "schema_enum_invalid",
                "message": f"{loc}: enum 必须非空 list",
                "location": loc,
            })


def _validate_yaml_version(
    data: Dict[str, Any],
    errors: List[Dict[str, Any]],
) -> str | None:
    """校验 version 字段（spec §2 schema），返回 version 字符串"""
    version = data.get("version")
    if version is None:
        errors.append({
            "kind": "schema_version_missing",
            "message": "YAML 缺少 'version' 顶层键",
            "location": "<root>",
        })
        return None
    if not isinstance(version, str) or not re.match(r"^rs-v\d+$", version):
        errors.append({
            "kind": "schema_version_invalid",
            "message": f"version={version!r} 不符合 ^rs-v\\d+$",
            "location": "<root>",
        })
    return version if isinstance(version, str) else None


# ---------------------------------------------------------------------------
# 命名冲突 + 跨子系统引用
# ---------------------------------------------------------------------------


def _validate_naming_conflicts(
    data: Dict[str, Any],
    errors: List[Dict[str, Any]],
) -> Tuple[
    Dict[Tuple[str, str], Dict[str, Any]],
    Dict[Tuple[str, str], Dict[str, Any]],
    Set[str],
]:
    """校验命名冲突 + 返回已声明 (subsystem, field) → decl 索引 + shared_canonicals

    Returns:
        declared: {(subsystem, field): decl}
        declared_by_canonical: {(subsystem, canonical): decl}
        shared_set: shared_canonicals 中的 canonical 集合
    """
    declared: Dict[Tuple[str, str], Dict[str, Any]] = {}
    declared_by_canonical: Dict[Tuple[str, str], Dict[str, Any]] = {}
    canon_in_sub: Dict[Tuple[str, str], int] = {}  # (sub, canonical) → 次数
    canon_to_subs: Dict[str, List[str]] = {}       # canonical → [subsystem...]

    for idx, decl in enumerate(data["fields"]):
        sub = decl.get("subsystem")
        field = decl.get("field")
        canon = decl.get("canonical")
        if not sub or not field:
            continue
        key = (sub, field)
        if key in declared:
            errors.append({
                "kind": "naming_conflict_field_duplicate",
                "message": (
                    f"fields[{idx}]: (subsystem={sub!r}, field={field!r}) "
                    f"在表里重复声明"
                ),
                "location": f"fields[{idx}]",
            })
        declared[key] = decl

        if canon:
            ckey = (sub, canon)
            declared_by_canonical[ckey] = decl
            canon_in_sub[ckey] = canon_in_sub.get(ckey, 0) + 1
            if canon_in_sub[ckey] > 1:
                errors.append({
                    "kind": "naming_conflict_canonical_in_subsystem",
                    "message": (
                        f"fields[{idx}]: (subsystem={sub!r}, canonical={canon!r}) "
                        f"在同一 subsystem 内重复（出现 {canon_in_sub[ckey]} 次）"
                    ),
                    "location": f"fields[{idx}]",
                })
            canon_to_subs.setdefault(canon, []).append(sub)

    # 跨 subsystem 同 canonical 未在 shared_canonicals 显式声明 → ERROR
    shared_set: Set[str] = set()
    for sc in data.get("shared_canonicals", []) or []:
        if not isinstance(sc, dict):
            continue
        cname = sc.get("canonical")
        if cname:
            shared_set.add(cname)
        # 检查 shared_canonicals 内的 subsystem 字段是否都已声明
        if not isinstance(sc.get("subsystems"), list) or len(set(sc["subsystems"])) < 2:
            errors.append({
                "kind": "shared_canonical_subsystems_invalid",
                "message": (
                    f"shared_canonicals 中的 canonical={cname!r} "
                    f"subsystems 必须为 ≥2 个不重复元素"
                ),
                "location": f"shared_canonicals[{cname!r}]",
            })
            continue
        for sub in sc["subsystems"]:
            if sub not in VALID_SUBSYSTEM_DIRS:
                errors.append({
                    "kind": "shared_canonical_subsystem_invalid",
                    "message": (
                        f"shared_canonicals[{cname!r}].subsystems 含非法 "
                        f"subsystem={sub!r}"
                    ),
                    "location": f"shared_canonicals[{cname!r}]",
                })
                continue
            if (sub, cname) not in declared_by_canonical:
                errors.append({
                    "kind": "cross_subsystem_ref_undeclared",
                    "message": (
                        f"shared_canonicals 声明 canonical={cname!r} 属于 "
                        f"subsystem={sub!r}，但 fields 表里没找到 "
                        f"(subsystem={sub!r}, canonical={cname!r})"
                    ),
                    "location": f"shared_canonicals[{cname!r}]",
                })

    # 检查未在 shared_canonicals 声明的 canonical 是否被多 subsystem 共享
    for canon, subs in canon_to_subs.items():
        if canon in shared_set:
            continue
        unique_subs = set(subs)
        if len(unique_subs) > 1:
            errors.append({
                "kind": "naming_conflict_canonical_multi_subsystem",
                "message": (
                    f"canonical={canon!r} 被多个 subsystem 声明 "
                    f"({sorted(unique_subs)}) 但未在 shared_canonicals "
                    f"显式声明优先级"
                ),
                "location": f"<canonical {canon!r}>",
            })

    return declared, declared_by_canonical, shared_set


# ---------------------------------------------------------------------------
# 字段覆盖率（与 data/samples/ 实际字段对比）
# ---------------------------------------------------------------------------


def _scan_sample_fields(samples_root: Path) -> Dict[str, Set[str]]:
    """扫 samples_root/<subsystem>/*.json → {subsystem: set(实际字段)}"""
    out: Dict[str, Set[str]] = {}
    for sub in VALID_SUBSYSTEM_DIRS:
        sub_dir = samples_root / sub
        fields: Set[str] = set()
        if not sub_dir.is_dir():
            out[sub] = fields
            continue
        for path in sorted(sub_dir.glob("*.json")):
            try:
                body = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(body, dict):
                fields.update(str(k) for k in body.keys())
        out[sub] = fields
    return out


def _compute_coverage(
    declared: Dict[Tuple[str, str], Dict[str, Any]],
    samples_root: Path,
    warnings: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """字段覆盖率：declared 字段 ∩ 实际样例字段 → 覆盖率 + missing 列表

    Returns:
        {subsystem: {declared, actual, covered, ratio, missing[]}}
    """
    actual = _scan_sample_fields(samples_root)
    coverage: Dict[str, Dict[str, Any]] = {}
    for sub in VALID_SUBSYSTEM_DIRS:
        declared_fields = {f for (s, f) in declared.keys() if s == sub}
        actual_fields = actual.get(sub, set())
        covered = declared_fields & actual_fields
        missing = sorted(declared_fields - actual_fields)
        denom = max(len(declared_fields), 1)
        ratio = round(len(covered) / denom, 4) if denom else 1.0
        coverage[sub] = {
            "declared": len(declared_fields),
            "actual": len(actual_fields),
            "covered": len(covered),
            "ratio": ratio,
            "missing": missing,
        }
        if 0 < ratio < COVERAGE_WARN_THRESHOLD:
            warnings.append({
                "kind": "coverage_low",
                "message": (
                    f"subsystem={sub!r} 字段覆盖率 {ratio:.0%} 低于阈值 "
                    f"{COVERAGE_WARN_THRESHOLD:.0%}（missing={missing}）"
                ),
                "location": f"samples/{sub}",
            })
        elif declared_fields and not actual_fields:
            warnings.append({
                "kind": "coverage_no_samples",
                "message": (
                    f"subsystem={sub!r} 表内声明 {len(declared_fields)} 个字段，"
                    f"但 samples_root={samples_root}/{sub} 无样例"
                ),
                "location": f"samples/{sub}",
            })
    return coverage


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def validate_alias_table(
    *,
    yaml_path: Path,
    samples_root: Path,
    run_id: str = "alias-validate",
) -> Dict[str, Any]:
    """主入口：加载 + 校验 + 输出报告 dict

    Args:
        yaml_path: field_aliases.yaml 路径
        samples_root: 脱敏样例根目录（含 4 个 subsystem 子目录）
        run_id: 用于 audit 写入的 run_id（默认 alias-validate）

    Returns:
        report dict（顶层 keys 见 _empty_report）

    Raises:
        AliasTableLoadError: YAML 不存在或顶层结构错误（schema 致命问题）
        AliasTableValidationError: 当前未使用，保留以备扩展
    """
    report = _empty_report(
        yaml_path=yaml_path, samples_root=samples_root, run_id=run_id
    )
    errors: List[Dict[str, Any]] = report["errors"]
    warnings: List[Dict[str, Any]] = report["warnings"]

    # 1) 加载 + schema 校验
    try:
        data = _load_yaml(yaml_path)
    except AliasTableLoadError as exc:
        errors.append({
            "kind": "yaml_load_error",
            "message": str(exc),
            "location": str(yaml_path),
        })
        report["ok"] = False
        report["exit_code"] = 1
        return report

    version = _validate_yaml_version(data, errors)
    report["version"] = version

    # 2) 字段声明 schema 校验（每条字段独立检）
    for idx, decl in enumerate(data["fields"]):
        _validate_decl_schema(decl, idx, errors)

    # 3) 命名冲突 + 跨子系统引用
    declared, declared_by_canonical, shared_set = _validate_naming_conflicts(
        data, errors
    )
    report["shared_canonicals"] = sorted(shared_set)

    # 4) 字段覆盖率（samples_root 不存在不抛错，按空覆盖处理）
    if not samples_root.is_dir():
        warnings.append({
            "kind": "samples_root_missing",
            "message": (
                f"samples_root={samples_root} 不存在，字段覆盖率按 0 处理"
            ),
            "location": str(samples_root),
        })
        coverage = {
            sub: {
                "declared": sum(1 for s in declared.keys() if s == sub),
                "actual": 0,
                "covered": 0,
                "ratio": 0.0,
                "missing": sorted(f for (s, f) in declared.keys() if s == sub),
            }
            for sub in VALID_SUBSYSTEM_DIRS
        }
    else:
        coverage = _compute_coverage(declared, samples_root, warnings)
    report["coverage"] = coverage

    # 5) 汇总
    subs_with_decl = sorted({s for (s, _) in declared.keys()})
    report["subsystems_covered"] = subs_with_decl
    report["fields_total"] = len(declared)
    report["ok"] = len(errors) == 0
    report["exit_code"] = 0 if report["ok"] else 1
    return report


# ---------------------------------------------------------------------------
# 写报告 + audit
# ---------------------------------------------------------------------------


def _write_report(report: Dict[str, Any], out_path: Path) -> None:
    """写 JSON 报告（UTF-8，indent=2）"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _now_iso() -> str:
    """当前 UTC 时间（ISO 8601 秒精度）"""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_audit(
    report: Dict[str, Any],
    *,
    runs_dir: Path,
    run_id: str,
    actor: str = "cli",
) -> Dict[str, Any]:
    """写一行 ALIAS_TABLE_VALIDATE 审计；返回 audit_record dict

    Args:
        report: validate_alias_table() 返回的字典
        runs_dir: ``runs/`` 根目录
        run_id: 巡检 run_id（与 validate_alias_table.run_id 一致）
        actor: 审计操作者（默认 cli）

    Returns:
        写入的 audit record dict（含 ts / actor / action / payload_hash / payload）
    """
    logger = create_audit_logger(runs_dir=runs_dir, run_id=run_id)
    payload = {
        "yaml_path": report["yaml_path"],
        "samples_root": report["samples_root"],
        "version": report["version"],
        "fields_total": report["fields_total"],
        "subsystems_covered": report["subsystems_covered"],
        "shared_canonicals": report["shared_canonicals"],
        "errors_count": len(report["errors"]),
        "warnings_count": len(report["warnings"]),
        "errors_summary": [
            {"kind": e["kind"], "message": e["message"]}
            for e in report["errors"][:20]
        ],
        "warnings_summary": [
            {"kind": w["kind"], "message": w["message"]}
            for w in report["warnings"][:20]
        ],
        "coverage": {
            sub: {
                "declared": cov["declared"],
                "covered": cov["covered"],
                "ratio": cov["ratio"],
                "missing_count": len(cov["missing"]),
            }
            for sub, cov in report["coverage"].items()
        },
        "ok": report["ok"],
        "exit_code": report["exit_code"],
        "validated_at": _now_iso(),
    }
    return logger.append(
        action=AuditAction.ALIAS_TABLE_VALIDATE,
        actor=actor,
        payload=payload,
    )


# ---------------------------------------------------------------------------
# argparse CLI 入口
# ---------------------------------------------------------------------------


def _build_argparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m emr_field_ops.alias_table_validate",
        description=(
            "校验 field_aliases.yaml 合法性 + 字段覆盖率 + 跨子系统引用；"
            "退出码 0=全绿，1=ERROR；WARN 不影响退出码但 stderr 输出告警。"
            "\n审计写入 runs/<run_id>/audit.log，"
            "action=ALIAS_TABLE_VALIDATE。"
        ),
    )
    parser.add_argument(
        "yaml_path",
        help="field_aliases.yaml 路径（默认 data/sources/field_aliases.yaml）",
        nargs="?",
        default=None,
    )
    parser.add_argument(
        "--samples-root",
        default=None,
        help="脱敏样例根目录（默认 <project>/data/samples）",
    )
    parser.add_argument(
        "--runs-dir",
        default=os.environ.get("RUNS_DIR", "./runs"),
        help="RUNS_DIR 根目录（默认 ./runs）",
    )
    parser.add_argument(
        "--run-id",
        default=None,
        help=(
            "用于 audit 写入的 run_id（默认根据 yaml_path basename 自动生成，"
            "如 alias-validate-2026-08-28）"
        ),
    )
    parser.add_argument(
        "--out",
        default=None,
        help=(
            f"报告输出路径（默认 runs/<run_id>/{DEFAULT_REPORT_BASENAME}.json）"
        ),
    )
    parser.add_argument(
        "--actor",
        default=os.environ.get("EMR_ACTOR", "cli"),
        help="审计操作者（默认 cli）",
    )
    parser.add_argument(
        "--no-audit",
        action="store_true",
        help="跳过 audit.log 写入（仅用于本地 dry-run 调试）",
    )
    return parser


def _resolve_yaml_path(arg: str | None) -> Path:
    """默认 yaml 路径：<cwd>/data/sources/field_aliases.yaml"""
    if arg:
        return Path(arg).resolve()
    return (Path.cwd() / "data" / "sources" / "field_aliases.yaml").resolve()


def _resolve_samples_root(arg: str | None) -> Path:
    """默认 samples 根目录：<cwd>/data/samples"""
    if arg:
        return Path(arg).resolve()
    return (Path.cwd() / "data" / "samples").resolve()


def _resolve_run_id(arg: str | None, yaml_path: Path) -> str:
    """默认 run_id：alias-validate-<日期>"""
    if arg:
        return arg
    from datetime import datetime, timezone
    date_part = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return f"alias-validate-{date_part}"


def _resolve_out_path(arg: str | None, runs_dir: Path, run_id: str) -> Path:
    """默认输出路径：runs/<run_id>/<DEFAULT_REPORT_BASENAME>.json"""
    if arg:
        return Path(arg).resolve()
    return (runs_dir / run_id / f"{DEFAULT_REPORT_BASENAME}.json").resolve()


def _format_warnings_for_stderr(report: Dict[str, Any]) -> str:
    """格式化 WARN 为 stderr 输出（task.json §32 步骤 3 要求）"""
    if not report["warnings"]:
        return ""
    lines = [f"[alias_table_validate] {len(report['warnings'])} WARN:"]
    for w in report["warnings"]:
        lines.append(f"  - [{w['kind']}] {w['message']}  ({w.get('location', '')})")
    return "\n".join(lines)


def main(argv: List[str] | None = None) -> int:
    parser = _build_argparser()
    args = parser.parse_args(argv)

    yaml_path = _resolve_yaml_path(args.yaml_path)
    samples_root = _resolve_samples_root(args.samples_root)
    runs_dir = Path(args.runs_dir).resolve()
    run_id = _resolve_run_id(args.run_id, yaml_path)
    out_path = _resolve_out_path(args.out, runs_dir, run_id)

    report = validate_alias_table(
        yaml_path=yaml_path,
        samples_root=samples_root,
        run_id=run_id,
    )

    # 写报告
    _write_report(report, out_path)

    # 写 audit（除非 --no-audit）
    if not args.no_audit:
        try:
            write_audit(
                report, runs_dir=runs_dir, run_id=run_id, actor=args.actor
            )
        except OSError as exc:
            print(
                f"[alias_table_validate] audit 写入失败: {exc}",
                file=sys.stderr,
            )

    # stdout 主摘要
    print(
        f"[alias_table_validate] OK={report['ok']}  "
        f"version={report['version']}  "
        f"fields_total={report['fields_total']}  "
        f"subsystems_covered={report['subsystems_covered']}"
    )
    print(
        f"  - errors: {len(report['errors'])}    warnings: {len(report['warnings'])}"
    )
    for sub, cov in report["coverage"].items():
        print(
            f"  - coverage[{sub}]: {cov['covered']}/{cov['declared']} "
            f"({cov['ratio']:.0%})  missing={len(cov['missing'])}"
        )
    print(f"  - report: {out_path}")
    if not args.no_audit:
        print(f"  - audit: runs/{run_id}/audit.log  action=ALIAS_TABLE_VALIDATE")

    # stderr 告警
    warning_text = _format_warnings_for_stderr(report)
    if warning_text:
        print(warning_text, file=sys.stderr)

    return report["exit_code"]


if __name__ == "__main__":
    sys.exit(main())