"""emr_field_ops.rules.time_sequence — 确定性时间序区间算法规则引擎（T18）

4 个核心 API（纯 Python datetime 比较，无 LLM；spec §3 ai_role: none）：
  - parse_ts(raw) -> Optional[datetime]
      解析 ISO 8601 字符串（YYYY-MM-DD 或 YYYY-MM-DDTHH:MM:SS）
      到 tz-aware UTC datetime；空值或解析失败返回 None。
  - time_in_range(ts, lo, hi) -> bool
      判定 ts ∈ [lo, hi]（含边界，闭区间）。
  - check_pair(ts_a, ts_b, *, constraint, ...) -> Optional[dict]
      检查 ts_a 与 ts_b 是否满足单一约束；违反约束返回 HitEvent-like dict，
      满足返回 None。constraint 含 kind / rule_id / field_a / field_b
      / actual / expected / diff_type / severity 等字段。
  - check_chain(events, constraints, *, ...) -> List[dict]
      遍历 events × constraints，对每条违反的约束返回一条 hit dict。
      events = [{"name": str, "ts": str|datetime}, ...]
      constraints = [{"kind": "before"|"after"|"within", "a": str, "b": str,
                       "rule_id": str, "field_a": str, "field_b": str,
                       "diff_type": str, "severity": str, ...}, ...]

非 happy-path 用例（pytest 覆盖）：
  - 医嘱时间反向（order_time < admission_date）
  - 医嘱出院后（order_time > discharge_date）
  - 生命体征逆序（pulse_value < breath_value；纯数值比较，落到 time_sequence 同名规则）
  - 补签重排（signed_at > valid_until）
  - 跨日（valid_until 当日有效；valid_until == as_of_date 不触发过期）
  - 区间内 / 区间外 / 边界值（含端点）

字段口径（spec §2.2 HitEvent 对齐）：
  - run_id / ts / subsystem / case_id / field / actual / expected
  - diff_type / rule_id / severity / message
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

# 院内 ISO 日期正则：YYYY-MM-DD
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
# 院内 ISO 日期时间正则：YYYY-MM-DDTHH:MM:SS（可选小数秒）
_ISO_DATETIME_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?$"
)


# ---------------------------------------------------------------------------
# 时间戳解析
# ---------------------------------------------------------------------------


def parse_ts(raw: Union[str, datetime, None]) -> Optional[datetime]:
    """解析 ISO 8601 字符串或 datetime 到 tz-aware UTC datetime。

    Args:
        raw: ISO 8601 字符串（YYYY-MM-DD 或 YYYY-MM-DDTHH:MM:SS），
             或 datetime 实例，或 None。

    Returns:
        tz-aware UTC datetime；解析失败或空值返回 None。

    Examples:
        >>> parse_ts("2026-08-27") -> datetime(2026, 8, 27, 0, 0, tzinfo=UTC)
        >>> parse_ts("2026-08-27T10:32:11") -> datetime(2026, 8, 27, 10, 32, 11, tzinfo=UTC)
        >>> parse_ts("2026-08-27 10:32:11") -> datetime(2026, 8, 27, 10, 32, 11, tzinfo=UTC)
        >>> parse_ts("") -> None
        >>> parse_ts("not-a-date") -> None
        >>> parse_ts(None) -> None
    """
    if raw is None:
        return None
    if isinstance(raw, datetime):
        # 已是 datetime；如无 tzinfo 则视为 UTC（医院场景统一 UTC 内部表示）
        if raw.tzinfo is None:
            return raw.replace(tzinfo=timezone.utc)
        return raw
    s = str(raw).strip()
    if not s:
        return None
    # 仅日期 YYYY-MM-DD
    m_date = _ISO_DATE_RE.match(s)
    if m_date:
        y, mo, d = int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3))
        try:
            return datetime(y, mo, d, 0, 0, 0, tzinfo=timezone.utc)
        except ValueError:
            return None
    # 日期时间 YYYY-MM-DDTHH:MM:SS 或 YYYY-MM-DD HH:MM:SS
    m_dt = _ISO_DATETIME_RE.match(s)
    if m_dt:
        y, mo, d = int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3))
        hh, mm, ss = (
            int(m_dt.group(4)),
            int(m_dt.group(5)),
            int(m_dt.group(6) or 0),
        )
        try:
            return datetime(y, mo, d, hh, mm, ss, tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# 区间判定
# ---------------------------------------------------------------------------


def time_in_range(
    ts: Union[str, datetime, None],
    lo: Union[str, datetime, None],
    hi: Union[str, datetime, None],
) -> bool:
    """判定 ts ∈ [lo, hi]（闭区间，含两端点）。

    Args:
        ts: 待判定的时间戳（字符串或 datetime）。
        lo: 区间下界（含）。
        hi: 区间上界（含）。

    Returns:
        True iff lo <= ts <= hi 且三者均可解析。

    Notes:
        任一参数为 None 或解析失败返回 False（"无法判定"=视为不在区间内）。
        调用方需自行决定 None 如何处理（spec §3 缺项由其它规则报告）。
    """
    ts_dt = parse_ts(ts)
    lo_dt = parse_ts(lo)
    hi_dt = parse_ts(hi)
    if ts_dt is None or lo_dt is None or hi_dt is None:
        return False
    return lo_dt <= ts_dt <= hi_dt


# ---------------------------------------------------------------------------
# HitEvent-like dict 构造（与 base.AbstractChecker.emit_hit 对齐）
# ---------------------------------------------------------------------------


def _build_hit(
    *,
    run_id: str,
    case_id: str,
    field: str,
    actual: Any,
    expected: Any,
    rule_id: str,
    diff_type: str,
    severity: str,
    message: Optional[str] = None,
    subsystem: str = "",
) -> Dict[str, Any]:
    """构造一条 HitEvent-like dict（字段口径与 spec §2.2 完全一致）。

    字段：run_id / ts / subsystem / case_id / field / actual / expected
         / diff_type / rule_id / severity / (message 可选)
    """
    hit: Dict[str, Any] = {
        "run_id": run_id,
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "subsystem": subsystem,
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


# ---------------------------------------------------------------------------
# 单约束判定
# ---------------------------------------------------------------------------


def check_pair(
    ts_a: Union[str, datetime, None],
    ts_b: Union[str, datetime, None],
    *,
    constraint: Mapping[str, Any],
    case_id: str = "",
    run_id: str = "",
    subsystem: str = "",
) -> Optional[Dict[str, Any]]:
    """检查 ts_a 与 ts_b 是否满足单一时间序约束；违反则返回 hit dict。

    constraint 字段：
      - kind: 'before' | 'after' | 'within'
          'before': ts_a 必须严格早于 ts_b（违反 → ts_a >= ts_b）
          'after':  ts_a 必须严格晚于 ts_b（违反 → ts_a <= ts_b）
          'within': ts_a ∈ [ts_b, ts_c]（constraint 需额外含 'hi'；违反 → ts_a 越界）
      - rule_id: str 规则标识（如「医嘱-时间序-医嘱时间」）
      - field_a: str ts_a 对应字段名（如 'order_time'）
      - field_b: str ts_b 对应字段名（如 'admission_date'）
      - diff_type: str 命中类型（如 '时间序冲突'）
      - severity: str 严重度（high / mid / low）
      - hi: 仅 'within' 约束需要；区间上界（字符串或 datetime）
      - message: 可选 自定义消息

    Returns:
        hit dict（违反约束时）或 None（满足 / 无法判定）。
        无法判定（ts_a 或 ts_b 为 None）返回 None（避免误报，缺项由其它规则报告）。
    """
    kind = constraint.get("kind")
    if kind not in ("before", "after", "within"):
        raise ValueError(f"unsupported constraint kind: {kind!r}")

    dt_a = parse_ts(ts_a)
    dt_b = parse_ts(ts_b)
    if dt_a is None or dt_b is None:
        # 无法判定 → 不报时间序冲突（缺项由其它规则报告）
        return None

    rule_id = constraint.get("rule_id", "")
    field_a = constraint.get("field_a", "")
    field_b = constraint.get("field_b", "")
    diff_type = constraint.get("diff_type", "时间序冲突")
    severity = constraint.get("severity", "high")
    message = constraint.get("message")

    if kind == "before":
        # 要求 dt_a < dt_b；违反当 dt_a >= dt_b
        if dt_a >= dt_b:
            return _build_hit(
                run_id=run_id,
                case_id=case_id,
                field=field_a,
                actual=str(ts_a) if ts_a is not None else None,
                expected=str(ts_b) if ts_b is not None else None,
                rule_id=rule_id,
                diff_type=diff_type,
                severity=severity,
                subsystem=subsystem,
                message=message
                or f"{field_a} ({ts_a}) 未早于 {field_b} ({ts_b})",
            )
        return None

    if kind == "after":
        # 要求 dt_a > dt_b；违反当 dt_a <= dt_b
        if dt_a <= dt_b:
            return _build_hit(
                run_id=run_id,
                case_id=case_id,
                field=field_a,
                actual=str(ts_a) if ts_a is not None else None,
                expected=str(ts_b) if ts_b is not None else None,
                rule_id=rule_id,
                diff_type=diff_type,
                severity=severity,
                subsystem=subsystem,
                message=message
                or f"{field_a} ({ts_a}) 未晚于 {field_b} ({ts_b})",
            )
        return None

    # kind == "within"
    hi_raw = constraint.get("hi")
    dt_hi = parse_ts(hi_raw)
    if dt_hi is None:
        # 区间上界缺失 → 无法判定，不报
        return None
    if not (dt_b <= dt_a <= dt_hi):
        return _build_hit(
            run_id=run_id,
            case_id=case_id,
            field=field_a,
            actual=str(ts_a) if ts_a is not None else None,
            expected=f"[{ts_b}, {hi_raw}]",
            rule_id=rule_id,
            diff_type=diff_type,
            severity=severity,
            subsystem=subsystem,
            message=message
            or f"{field_a} ({ts_a}) 不在 [{ts_b}, {hi_raw}] 区间内",
        )
    return None


# ---------------------------------------------------------------------------
# 链式约束判定
# ---------------------------------------------------------------------------


def check_chain(
    events: List[Mapping[str, Any]],
    constraints: List[Mapping[str, Any]],
    *,
    case_id: str = "",
    run_id: str = "",
    subsystem: str = "",
) -> List[Dict[str, Any]]:
    """按 events × constraints 配对检查时间序约束；返回所有违反的 hit dict。

    events = [{"name": str, "ts": str|datetime}, ...]
        name 用于 constraint 中 a / b 字段引用。
    constraints = [
        {"kind": "before"|"after"|"within", "a": str, "b": str,
         "rule_id": str, "field_a": str, "field_b": str,
         "diff_type": str, "severity": str, "hi"?: Any, "message"?: str},
        ...
    ]

    Returns:
        所有违反约束的 hit dict 列表（顺序：constraints 顺序 × 各自命中状态）。
        任一约束中 a 或 b 找不到对应 name → 跳过该约束（不报）。

    Examples:
        >>> events = [
        ...     {"name": "admission", "ts": "2026-08-01"},
        ...     {"name": "order", "ts": "2026-07-30"},  # 早于 admission
        ... ]
        >>> constraints = [{
        ...     "kind": "before", "a": "order", "b": "admission",
        ...     "rule_id": "医嘱-时间序-医嘱时间",
        ...     "field_a": "order_time", "field_b": "admission_date",
        ...     "diff_type": "时间序冲突", "severity": "high",
        ... }]
        >>> hits = check_chain(events, constraints,
        ...                     case_id="DA001", run_id="r-001",
        ...                     subsystem="emr_order")
        >>> len(hits)  # 1
        >>> hits[0]["diff_type"]
        '时间序冲突'
    """
    # 索引 events by name（同一 name 后定义覆盖前定义，便于测试数据驱动）
    by_name: Dict[str, Mapping[str, Any]] = {}
    for ev in events or []:
        name = ev.get("name")
        if name is None:
            continue
        by_name[name] = ev

    hits: List[Dict[str, Any]] = []
    for cons in constraints or []:
        a_name = cons.get("a")
        b_name = cons.get("b")
        ev_a = by_name.get(a_name) if a_name else None
        ev_b = by_name.get(b_name) if b_name else None
        if ev_a is None or ev_b is None:
            # 端点缺失 → 跳过（缺项由其它规则报告）
            continue
        hit = check_pair(
            ev_a.get("ts"),
            ev_b.get("ts"),
            constraint=cons,
            case_id=case_id,
            run_id=run_id,
            subsystem=subsystem,
        )
        if hit is not None:
            hits.append(hit)
    return hits


__all__ = [
    "parse_ts",
    "time_in_range",
    "check_pair",
    "check_chain",
]