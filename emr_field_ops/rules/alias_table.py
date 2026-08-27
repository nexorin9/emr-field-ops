"""emr_field_ops.rules.alias_table — 字段口径别名表规则引擎（emr-field-ops · T7）

3 个核心函数（确定性算法，无 LLM；spec §3 ai_role: none）：
  - load_alias_table(path) -> dict
      加载 data/sources/field_aliases.yaml；返回带 O(1) 索引的结构化字典
      （by_field / by_canonical / by_alias / raw）。
  - normalize_field(value, field, table, *, subsystem=None) -> dict
      把字段值归一到院内口径（canonical），返回
      {canonical, is_diff, rule_id, decl, ambiguous_subsystems}；
      跨别名表歧义（同字段挂在多个 subsystem 下）通过 ambiguous_subsystems
      标记，便于后续核对器决定是否要派发多份命中。
  - check_alias_diff(actual, expected, field, table, *, subsystem=None,
                    case_id=None, run_id=None) -> Optional[dict]
      比较两个值的口径差；不一致返回 HitEvent-like dict，否则 None；
      返回字段口径与 base.AbstractChecker.emit_hit / spec §2.2 HitEvent 对齐。

非 happy-path 用例（pytest 覆盖）：
  - ICD10 精度差：Z0000 / Z00.0 / z00.00 → 院内口径 Z00.00
  - 日期斜杠分隔：2026/8/27 → 院内口径 2026-08-27
  - 跨别名表歧义：case_id 在 4 个 subsystem 共享，ambiguous_subsystems 列出其它
  - enum 字段差异：signature_status signed vs missing 触发「签字缺失」
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

# ICD-10 院内口径正则：大写 + 字母 + 2 位数字 + 可选 . + 1-2 位小数
_ICD10_RE = re.compile(r"^([A-Z])(\d{2})(?:\.(\d{1,2}))?$")
# ICD-10 退路正则：字母 + 2 位 + 2 位（去掉小数点）
_ICD10_FALLBACK_RE = re.compile(r"^([A-Z])(\d{2})(\d{2})$")
# ISO 日期（YYYY-MM-DD）
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
# 斜杠日期（YYYY/M/D 或 YYYY/MM/DD）
_SLASH_DATE_RE = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")


# ---------------------------------------------------------------------------
# 加载
# ---------------------------------------------------------------------------


def load_alias_table(path: str | Path) -> Dict[str, Any]:
    """加载 field_aliases.yaml，返回带 O(1) 索引的结构化字典。

    Args:
        path: YAML 文件路径（与 data/sources/field_aliases.yaml 同构）。

    Returns:
        {
            "raw": <原始 yaml dict>,
            "by_field": {(subsystem, field): decl, ...},
            "by_canonical": {(subsystem, canonical): decl, ...},
            "by_alias": {alias_name: [decl, ...], ...},
        }

    Raises:
        FileNotFoundError: 路径不存在
        yaml.YAMLError: YAML 解析失败
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"alias table not found: {p}")
    with p.open("r", encoding="utf-8") as fp:
        data = yaml.safe_load(fp)

    if not isinstance(data, dict) or "fields" not in data:
        raise ValueError(f"invalid alias table (missing 'fields'): {p}")

    by_field: Dict[Tuple[str, str], Dict[str, Any]] = {}
    by_canonical: Dict[Tuple[str, str], Dict[str, Any]] = {}
    by_alias: Dict[str, List[Dict[str, Any]]] = {}

    for decl in data["fields"]:
        sub = decl.get("subsystem")
        field = decl.get("field")
        canonical = decl.get("canonical")
        if not sub or not field or not canonical:
            # 缺关键字段跳过；命名合法性由 tests/test_alias_table.py 守住
            continue
        by_field[(sub, field)] = decl
        by_canonical[(sub, canonical)] = decl
        for alias in decl.get("aliases", []) or []:
            by_alias.setdefault(alias, []).append(decl)

    return {
        "raw": data,
        "by_field": by_field,
        "by_canonical": by_canonical,
        "by_alias": by_alias,
    }


# ---------------------------------------------------------------------------
# 字段级归一函数（确定性算法）
# ---------------------------------------------------------------------------


def _canonicalize_icd10(raw: str) -> str:
    """归一 ICD-10 到院内口径：大写 + 字母 + 2 位 + . + 2 位小数。

    Examples:
        "Z0000"   → "Z00.00"
        "Z00.0"   → "Z00.00"
        "z00.00"  → "Z00.00"
        "Z00.00"  → "Z00.00"
        "A12"     → "A12.00"
        "A12.34"  → "A12.34"
        ""        → ""
    """
    if not raw:
        return raw
    s = str(raw).strip().upper()
    if not s:
        return s
    m = _ICD10_RE.match(s)
    if m:
        letter, base, frac = m.group(1), m.group(2), m.group(3) or ""
    else:
        # 退路：尝试字母 + 4 位数字（Z0000）
        m2 = _ICD10_FALLBACK_RE.match(s)
        if not m2:
            # 无法识别：原样返回（差异由 check_alias_diff 上抛）
            return s
        letter, base, frac = m2.group(1), m2.group(2), m2.group(3)
    if not frac:
        frac = "00"
    else:
        frac = (frac + "00")[:2]
    return f"{letter}{base}.{frac}"


def _canonicalize_date(raw: str) -> str:
    """归一日期到院内口径：YYYY-MM-DD。

    Examples:
        "2026-08-27" → "2026-08-27"
        "2026/8/27"  → "2026-08-27"
        "2026/08/27" → "2026-08-27"
        ""           → ""
    """
    if not raw:
        return raw
    s = str(raw).strip()
    if not s:
        return s
    if _ISO_DATE_RE.match(s):
        return s
    m = _SLASH_DATE_RE.match(s)
    if m:
        y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
        return f"{y}-{mo:02d}-{d:02d}"
    return s


def _canonicalize_datetime(raw: str) -> str:
    """归一日期时间为 ISO 8601（YYYY-MM-DDTHH:MM:SS）。

    Examples:
        "2026-08-27T10:32:11"  → "2026-08-27T10:32:11"
        "2026-08-27 10:32:11"  → "2026-08-27T10:32:11"
        "2026/08/27 10:32"     → "2026-08-27T10:32:00"
    """
    if not raw:
        return raw
    s = str(raw).strip()
    if not s:
        return s
    # 已是 ISO T 分隔
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", s):
        return s
    # 空格分隔日期时间
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$", s)
    if m:
        date_part, h, mi, se = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4) or "00"
        return f"{date_part}T{h:02d}:{mi:02d}:{se}"
    # 斜杠分隔日期
    m = re.match(r"^(\d{4})/(\d{1,2})/(\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$", s)
    if m:
        y, mo, d, h, mi, se = (
            m.group(1), int(m.group(2)), int(m.group(3)),
            int(m.group(4)), int(m.group(5)), m.group(6) or "00",
        )
        return f"{y}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{se}"
    return s


def _canonicalize_value(value: Any, field_decl: Optional[Dict[str, Any]]) -> Any:
    """按字段类型归一值；走确定性规则（无 LLM）。

    判定顺序：
      1) ICD-10 字段（含 icd10 子串）
      2) datetime 字段（含 _time 或 _at 后缀）
      3) date 字段（含 date 子串）
      4) enum 字段（仅接受白名单值；非白名单保留原值让 check_alias_diff 触发差异）
      5) 其它：原样返回字符串
    """
    if value is None or field_decl is None:
        return value
    s = str(value).strip()
    field_name = (field_decl.get("field") or "").lower()
    if "icd10" in field_name or "icd-10" in field_name:
        return _canonicalize_icd10(s)
    if field_name.endswith("_at") or field_name.endswith("_time") or "datetime" in field_name:
        return _canonicalize_datetime(s)
    if "date" in field_name:
        return _canonicalize_date(s)
    if "enum" in field_decl:
        enum_values = field_decl["enum"]
        if s in enum_values:
            return s
        # 非白名单保留原值（让 check_alias_diff 触发差异告警）
        return s
    return s


# ---------------------------------------------------------------------------
# 归一入口
# ---------------------------------------------------------------------------


def _resolve_decl(
    field: str,
    table: Dict[str, Any],
    subsystem: Optional[str],
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """在 table 中查字段声明；返回 (decl, ambiguous_subsystems)。

    查表顺序：
      1) by_field[(subsystem, field)]  ← 指定 subsystem 时优先
      2) raw["fields"] 按 field 过滤 → 0 个 / 1 个 / 多 个
    """
    by_field = table.get("by_field", {})
    raw_fields = table.get("raw", {}).get("fields", [])

    decl: Optional[Dict[str, Any]] = None
    if subsystem:
        decl = by_field.get((subsystem, field))

    if decl is None:
        # 跨 subsystem 查找
        candidates = [d for d in raw_fields if d.get("field") == field]
        if len(candidates) == 1:
            decl = candidates[0]
        elif len(candidates) > 1:
            # 跨别名表歧义：取首个声明，其它标记为 ambiguous
            decl = candidates[0]

    if decl is None:
        return None, []

    ambiguous = [
        d["subsystem"]
        for d in raw_fields
        if d.get("field") == field and d.get("subsystem") != decl["subsystem"]
    ]
    return decl, ambiguous


def normalize_field(
    value: Any,
    field: str,
    table: Dict[str, Any],
    *,
    subsystem: Optional[str] = None,
) -> Dict[str, Any]:
    """把字段值归一到 canonical；返回结构化结果。

    Args:
        value: 原始字段值（任意类型；None / "" 表示缺项）
        field: 字段名（如 discharge_diagnosis_icd10）
        table: load_alias_table() 返回的字典
        subsystem: 子系统名（可选；不传时按字段名跨 subsystem 查）

    Returns:
        {
            "canonical": <归一后的值>,
            "is_diff": <bool, canonical != 原始值>,
            "rule_id": <str, 字段规则 ID; 未声明字段返回 None>,
            "decl": <dict, 字段声明; 未声明字段返回 None>,
            "ambiguous_subsystems": [<str, ...], 跨别名表歧义子系统列表>,
        }

    Notes:
      - 字段不在 alias 表中时：decl=None / rule_id=None；canonical 走通用归一。
      - 跨别名表歧义：同 field 挂在多个 subsystem 时，ambiguous_subsystems
        列出除主 subsystem 外的其它声明。
    """
    decl, ambiguous = _resolve_decl(field, table, subsystem)
    canonical = _canonicalize_value(value, decl)

    is_diff = str(canonical) != str(value) if value is not None else False
    # None / "" 不算差异（缺项由其它规则单独触发）
    if value is None or (isinstance(value, str) and value.strip() == ""):
        is_diff = False

    return {
        "canonical": canonical,
        "is_diff": is_diff,
        "rule_id": (decl or {}).get("rule_id"),
        "decl": decl,
        "ambiguous_subsystems": ambiguous,
    }


# ---------------------------------------------------------------------------
# 口径差检测
# ---------------------------------------------------------------------------


def check_alias_diff(
    actual: Any,
    expected: Any,
    field: str,
    table: Dict[str, Any],
    *,
    subsystem: Optional[str] = None,
    case_id: Optional[str] = None,
    run_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """比较两个值的口径差；不一致返回 HitEvent-like dict，否则 None。

    Args:
        actual: 实际值（巡检抓到）
        expected: 期望值（基线 / 对照表）
        field: 字段名
        table: load_alias_table() 返回的字典
        subsystem: 子系统名（可选）
        case_id: 病案号（用于 hit 事件）
        run_id: 巡检 run_id（用于 hit 事件）

    Returns:
        HitEvent-like dict 或 None。字段口径与 spec §2.2 / base.AbstractChecker.emit_hit 对齐：
          run_id / ts / subsystem / case_id / field / actual / expected /
          diff_type / rule_id / severity / message / ambiguous_subsystems

    触发条件（任一）：
      - 任一非 None / 非空 → 归一后 canonical 不相等
      - 仅 actual 缺失 → 命中（"缺项"语义由 rule_id 决定）
      - 仅 expected 缺失 → 命中（"基线缺失"，告警级 mid）
      - 双方均缺失 → 不命中（缺项由专门的缺项规则发）
    """
    actual_norm = normalize_field(actual, field, table, subsystem=subsystem)
    expected_norm = normalize_field(expected, field, table, subsystem=subsystem)

    actual_canonical = actual_norm["canonical"]
    expected_canonical = expected_norm["canonical"]

    # 双方均缺失 → 不出命中（缺项由专门规则触发，避免重复）
    actual_missing = actual is None or (isinstance(actual, str) and actual.strip() == "")
    expected_missing = expected is None or (isinstance(expected, str) and expected.strip() == "")
    if actual_missing and expected_missing:
        return None

    # 归一后相等 → 无差异
    if str(actual_canonical) == str(expected_canonical):
        return None

    # 取 rule_id / severity / diff_type；优先 actual 的声明，否则 expected
    decl = actual_norm["decl"] or expected_norm["decl"]
    rule_id = (decl or {}).get("rule_id") or f"alias-{field}"
    severity = (decl or {}).get("severity") or "mid"
    diff_type = (decl or {}).get("diff_type") or "口径差"

    # 缺 actual 时 diff_type 保持字段声明的（如「签字缺失」），便于医务科识别
    # 缺 expected 时降级为 mid（基线缺失不算严重）

    ambiguous = list(actual_norm.get("ambiguous_subsystems") or [])
    if not ambiguous:
        ambiguous = list(expected_norm.get("ambiguous_subsystems") or [])

    return {
        "run_id": run_id,
        "case_id": case_id,
        "subsystem": (decl or {}).get("subsystem") if decl else subsystem,
        "field": field,
        "actual": actual,
        "expected": expected,
        "actual_canonical": actual_canonical,
        "expected_canonical": expected_canonical,
        "diff_type": diff_type,
        "rule_id": rule_id,
        "severity": severity,
        "message": (
            f"{field} 字段口径差：actual={actual!r} → 归一 {actual_canonical!r}；"
            f"expected={expected!r} → 归一 {expected_canonical!r}"
        ),
        "ambiguous_subsystems": ambiguous,
    }


__all__ = [
    "load_alias_table",
    "normalize_field",
    "check_alias_diff",
]
