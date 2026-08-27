"""emr_field_ops.rules.signature_check — 签字缺失 + 签字过期检测规则引擎（T19）

3 个核心 API（确定性算法，无 LLM；spec §3 ai_role: none）：
  - is_signature_missing(record, *, status_field="signature_status",
                          signed_by_field="signed_by",
                          signature_status_values=("signed","unsigned","missing")) -> bool
      判定记录中的签字是否缺失：
        * status 缺失 / None / 空字符串                → 缺失
        * status 不在 enum 白名单内                      → 缺失（口径异常）
        * status ∈ {"missing", "unsigned"}              → 缺失（必须补签）
        * status == "signed" 但签字人 signed_by 缺失     → 缺失（虚假签字）
        * 其余情况                                       → 未缺失
  - is_signature_expired(record, as_of_ts, *, valid_until_field="valid_until") -> bool
      判定记录中的签字是否过期：
        * valid_until 缺失 / 非 ISO 日期                 → 视为缺失（不判过期）
        * valid_until < as_of_ts                          → 过期
        * valid_until == as_of_ts                         → 当日有效（边界含端点）
        * valid_until > as_of_ts                          → 未过期
  - check_signature(record, rule, *, as_of_ts, run_id="", case_id="", subsystem="") -> Optional[dict]
      综合判定；按 rule 配置触发：
        * 缺失 → rule_id_missing + diff_type="签字缺失"
        * 过期 → rule_id_expired + diff_type="签字缺失"
        * 补签重排（signed_at > valid_until 末日 23:59:59）→ rule_id_reorder + diff_type="时间序冲突"
        * 都满足 → None
      返回字段口径与 base.AbstractChecker.emit_hit / spec §2.2 HitEvent 对齐。

非 happy-path 用例（pytest 覆盖，spec § README 验收故事）：
  - 签字缺失：status 缺失 / "missing" / "unsigned" / signed_by 缺失（虚假签字）
  - 签字过期：valid_until < as_of_date / valid_until == as_of_date 边界 / 跨日判定
  - 补签重排：signed_at 晚于 valid_until 末日 23:59:59（时序不合）
  - status 非白名单值（口径异常也判缺失）
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

# 院内 ISO 日期正则：YYYY-MM-DD
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
# 院内 ISO 日期时间正则：YYYY-MM-DDTHH:MM:SS（可选小数秒）
_ISO_DATETIME_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?$"
)
# 签字状态白名单默认（与 field_aliases.yaml 中 enum: [signed, unsigned, missing] 一致）
DEFAULT_SIGNATURE_STATUS_VALUES: Tuple[str, ...] = ("signed", "unsigned", "missing")


# ---------------------------------------------------------------------------
# 内部辅助
# ---------------------------------------------------------------------------


def _is_present(value: Any) -> bool:
    """字段是否非缺失：值存在且非空字符串。"""
    if value is None:
        return False
    if isinstance(value, str) and value.strip() == "":
        return False
    return True


def _normalize_iso_date(raw: Any) -> Optional[str]:
    """解析 ISO 日期到字符串 YYYY-MM-DD；非法或空返回 None。"""
    if not _is_present(raw):
        return None
    s = str(raw).strip()
    if not _ISO_DATE_RE.match(s):
        return None
    return s


def _parse_iso_datetime(raw: Any) -> Optional[datetime]:
    """解析 ISO 8601 日期时间；非法或空返回 None。"""
    if not _is_present(raw):
        return None
    s = str(raw).strip()
    m = _ISO_DATETIME_RE.match(s)
    if not m:
        return None
    try:
        return datetime(
            int(m.group(1)),
            int(m.group(2)),
            int(m.group(3)),
            int(m.group(4)),
            int(m.group(5)),
            int(m.group(6) or 0),
        )
    except ValueError:
        return None


def _parse_as_of_date(as_of_ts: Any) -> Optional[datetime]:
    """解析 as_of_ts 到 datetime；接受 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM:SS。

    用于过期判定；**统一归一到当日 00:00:00** 作为判定基准（边界含端点）。
    这样 valid_until=2026-08-15 与 as_of_ts=2026-08-15T10:32:11 / T23:59:59
    比对时都视为同日 → 当日有效（不报过期）。

    spec §2 「日期口径」：作判定基准时只用日期部分，不带时分秒。
    """
    if not _is_present(as_of_ts):
        return None
    s = str(as_of_ts).strip()
    m_date = _ISO_DATE_RE.match(s)
    if m_date:
        try:
            return datetime(
                int(m_date.group(1)),
                int(m_date.group(2)),
                int(m_date.group(3)),
                0, 0, 0,
            )
        except ValueError:
            return None
    m_dt = _ISO_DATETIME_RE.match(s)
    if m_dt:
        try:
            # 含时分秒 → 归一到当日 00:00:00
            return datetime(
                int(m_dt.group(1)),
                int(m_dt.group(2)),
                int(m_dt.group(3)),
                0, 0, 0,
            )
        except ValueError:
            return None
    return None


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
    message: str,
    subsystem: str = "",
) -> Dict[str, Any]:
    """构造 HitEvent-like dict（字段口径与 spec §2.2 完全对齐）。"""
    return {
        "run_id": run_id,
        "ts": datetime.utcnow().isoformat(timespec="seconds"),
        "subsystem": subsystem,
        "case_id": case_id,
        "field": field,
        "actual": actual,
        "expected": expected,
        "diff_type": diff_type,
        "rule_id": rule_id,
        "severity": severity,
        "message": message,
    }


# ---------------------------------------------------------------------------
# 缺失判定
# ---------------------------------------------------------------------------


def is_signature_missing(
    record: Mapping[str, Any],
    *,
    status_field: str = "signature_status",
    signed_by_field: str = "signed_by",
    signature_status_values: Iterable[str] = DEFAULT_SIGNATURE_STATUS_VALUES,
) -> bool:
    """判定 record 中的签字是否缺失。

    Args:
        record: dict 含签字相关字段（与 data/samples/{consent,order,nursing}/*.json 同构）。
        status_field: 签字状态字段名（默认 signature_status；order 用 order_signature_status；
                      nursing 用 nurse_signature_status）。
        signed_by_field: 签字人字段名（仅当 status == "signed" 时校验；避免虚假签字）。
        signature_status_values: 签字状态白名单；非白名单视为缺失（口径异常）。

    Returns:
        True iff 签字缺失。判定顺序：
          1) status 字段缺失 / None / 空字符串
          2) status 不在白名单内（口径异常）
          3) status ∈ {"missing", "unsigned"}
          4) status == "signed" 但 signed_by 缺失
    """
    if not isinstance(record, Mapping):
        return True  # 非 dict 视为缺失（让上层 fail-fast）

    status = record.get(status_field)
    if not _is_present(status):
        return True
    status_str = str(status).strip()

    allowed = tuple(signature_status_values)
    if status_str not in allowed:
        return True  # 口径异常（不在 enum 白名单）

    if status_str in ("missing", "unsigned"):
        return True  # 明确缺失 / 未签

    if status_str == "signed":
        # signed 必须有签字人工号（避免"状态勾上但签字人空"的虚假签字）
        signed_by = record.get(signed_by_field)
        if not _is_present(signed_by):
            return True

    return False


# ---------------------------------------------------------------------------
# 过期判定
# ---------------------------------------------------------------------------


def is_signature_expired(
    record: Mapping[str, Any],
    as_of_ts: Any,
    *,
    valid_until_field: str = "valid_until",
) -> bool:
    """判定 record 中的签字是否过期。

    Args:
        record: dict 含 valid_until 字段（与 field_aliases.yaml 中 valid_until / expiry_date 同构）。
        as_of_ts: 参考日期/时间字符串（ISO 8601：YYYY-MM-DD 或 YYYY-MM-DDTHH:MM:SS）。
        valid_until_field: 有效期字段名（默认 valid_until；order/nursing 可能不同）。

    Returns:
        True iff valid_until < as_of_ts。判定语义：
          - valid_until 缺失 / 非 ISO 日期 → 不判过期（视为未过期，由其它规则报缺项）
          - valid_until == as_of_ts        → 当日有效（边界含端点，不报过期）
          - valid_until > as_of_ts          → 未过期
          - valid_until < as_of_ts          → 已过期
    """
    if not isinstance(record, Mapping):
        return False

    valid_until_raw = record.get(valid_until_field)
    valid_until_iso = _normalize_iso_date(valid_until_raw)
    if valid_until_iso is None:
        return False  # 缺项 / 非法 → 不判过期（由其它规则报缺项）

    ref_dt = _parse_as_of_date(as_of_ts)
    if ref_dt is None:
        return False  # 参考日期缺失 / 非法 → 不判过期

    try:
        vu_dt = datetime.fromisoformat(valid_until_iso)
    except ValueError:
        return False

    # 边界：valid_until 当日 00:00:00 与 as_of_ts 当日 00:00:00 比对
    # 仅当 valid_until < ref_dt 视为过期（valid_until == ref_dt 当日有效）
    return vu_dt < ref_dt


# ---------------------------------------------------------------------------
# 综合判定
# ---------------------------------------------------------------------------


def check_signature(
    record: Mapping[str, Any],
    rule: Mapping[str, Any],
    *,
    as_of_ts: Any,
    run_id: str = "",
    case_id: str = "",
    subsystem: str = "",
) -> Optional[Dict[str, Any]]:
    """按 rule 配置综合判定签字状态；返回 HitEvent-like dict 或 None。

    rule 字段（与 field_aliases.yaml 中签字相关声明对齐）：
      - status_field:         签字状态字段名（默认 "signature_status"）
      - signed_by_field:      签字人字段名（默认 "signed_by"）
      - valid_until_field:    有效期字段名（默认 "valid_until"）
      - signed_at_field:      签字时间字段名（可选；用于补签重排检测；默认 "signed_at"）
      - rule_id_missing:      缺失命中规则 ID（如 "同意书-签字缺失-签字状态"）
      - rule_id_expired:      过期命中规则 ID（如 "同意书-签字缺失-签字过期"）
      - rule_id_reorder:      补签重排命中规则 ID（如 "同意书-签字缺失-签字时间"）
      - diff_type:            命中类型（默认 "签字缺失"）
      - severity_missing:     缺失严重度（默认 "high"）
      - severity_expired:     过期严重度（默认 "mid"）
      - severity_reorder:     补签重排严重度（默认 "high"）
      - signature_status_values: 签字状态白名单（默认 DEFAULT_SIGNATURE_STATUS_VALUES）

    返回第一条触发的命中（按缺失 → 过期 → 补签重排优先级）。
    各事件字段口径与 base.AbstractChecker.emit_hit / spec §2.2 HitEvent 完全一致：
      run_id / ts / subsystem / case_id / field / actual / expected /
      diff_type / rule_id / severity / message
    """
    if not isinstance(record, Mapping):
        return None

    # ---- 读取 rule 字段（带默认值）----
    status_field = rule.get("status_field", "signature_status")
    signed_by_field = rule.get("signed_by_field", "signed_by")
    valid_until_field = rule.get("valid_until_field", "valid_until")
    signed_at_field = rule.get("signed_at_field", "signed_at")
    rule_id_missing = rule.get("rule_id_missing", "签字缺失-签字状态")
    rule_id_expired = rule.get("rule_id_expired", "签字缺失-签字过期")
    rule_id_reorder = rule.get("rule_id_reorder", "签字缺失-签字时间")
    diff_type = rule.get("diff_type", "签字缺失")
    severity_missing = rule.get("severity_missing", "high")
    severity_expired = rule.get("severity_expired", "mid")
    severity_reorder = rule.get("severity_reorder", "high")
    signature_status_values = rule.get(
        "signature_status_values", DEFAULT_SIGNATURE_STATUS_VALUES
    )

    status = record.get(status_field)

    # ---- 1) 缺失判定 ----
    missing = is_signature_missing(
        record,
        status_field=status_field,
        signed_by_field=signed_by_field,
        signature_status_values=signature_status_values,
    )
    if missing:
        # 区分"字段缺失"vs"状态为 missing/unsigned"vs"虚假签字"
        if not _is_present(status):
            msg = f"签字状态字段 {status_field!r} 缺失"
            expected = f"非空 + 白名单 {tuple(signature_status_values)}"
            field = status_field
            actual = status
        else:
            status_str = str(status).strip()
            allowed = tuple(signature_status_values)
            if status_str not in allowed:
                msg = (
                    f"签字状态 {status_str!r} 不在白名单 {allowed} 内（口径异常）"
                )
                expected = list(allowed)
                field = status_field
                actual = status_str
            elif status_str in ("missing", "unsigned"):
                msg = f"签字状态 {status_str!r}，需补签"
                expected = "signed"
                field = status_field
                actual = status_str
            else:
                # signed 但 signed_by 缺失（虚假签字）
                signed_by = record.get(signed_by_field)
                msg = f"签字状态为 signed 但签字人 {signed_by_field!r} 缺失（虚假签字）"
                expected = "非空签字人工号（^D\\d{4,8}$）"
                field = signed_by_field
                actual = signed_by

        return _build_hit(
            run_id=run_id,
            case_id=case_id,
            subsystem=subsystem,
            field=field,
            actual=actual,
            expected=expected,
            rule_id=rule_id_missing,
            diff_type=diff_type,
            severity=severity_missing,
            message=msg,
        )

    # ---- 2) 过期判定 ----
    expired = is_signature_expired(
        record,
        as_of_ts,
        valid_until_field=valid_until_field,
    )
    if expired:
        valid_until_raw = record.get(valid_until_field)
        return _build_hit(
            run_id=run_id,
            case_id=case_id,
            subsystem=subsystem,
            field=valid_until_field,
            actual=str(valid_until_raw),
            expected=f">= {as_of_ts}",
            rule_id=rule_id_expired,
            diff_type=diff_type,
            severity=severity_expired,
            message=f"签字有效期 {valid_until_raw} 早于 {as_of_ts}，已过期",
        )

    # ---- 3) 补签重排（signed_at > valid_until 末日 23:59:59）----
    # 仅在状态为 signed 且 valid_until / signed_at 均存在时判定
    if status == "signed":
        signed_at_raw = record.get(signed_at_field)
        valid_until_raw = record.get(valid_until_field)
        signed_at_dt = _parse_iso_datetime(signed_at_raw)
        valid_until_iso = _normalize_iso_date(valid_until_raw)
        if signed_at_dt is not None and valid_until_iso is not None:
            try:
                vu_end_dt = datetime.fromisoformat(valid_until_iso + "T23:59:59")
            except ValueError:
                vu_end_dt = None
            if vu_end_dt is not None and signed_at_dt > vu_end_dt:
                return _build_hit(
                    run_id=run_id,
                    case_id=case_id,
                    subsystem=subsystem,
                    field=signed_at_field,
                    actual=str(signed_at_raw),
                    expected=f"<= {valid_until_iso}T23:59:59",
                    rule_id=rule_id_reorder,
                    diff_type="时间序冲突",
                    severity=severity_reorder,
                    message=(
                        f"签字时间 {signed_at_raw} 晚于有效期末日 "
                        f"{valid_until_iso}T23:59:59，疑似补签重排"
                    ),
                )

    return None


__all__ = [
    "is_signature_missing",
    "is_signature_expired",
    "check_signature",
    "DEFAULT_SIGNATURE_STATUS_VALUES",
]