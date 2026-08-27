"""emr_field_ops.checkers.order — 医嘱核对器

实现 3 条规则（覆盖 3 种 diff_type，每种 ≥1 用例 + 至少 1 条非 happy-path 用例）：
  1. 医嘱时间序冲突      ——  医嘱-时间序-医嘱时间（diff_type: 时间序冲突）
  2. 医嘱签字缺失        ——  医嘱-签字缺失-签字状态（diff_type: 签字缺失）
  3. 医嘱-诊断口径差     ——  医嘱-口径差-医嘱项目（diff_type: 口径差）

非 happy-path 用例（确定性算法，不依赖 LLM）：
  - 医嘱时间反向：order_time < admission_date / order_time > discharge_date
  - 签字跨日：order_signature_status = signed 但 signed_at 非 ISO（DA17）
  - 签字人缺项：order_signature_status = signed 但 doctor_id 为 null（DA13）
  - 口径别名表跨表歧义：order_items[].code = "Z0000" ↔ canonical "Z00.00"
  - 单边缺项：order_time 缺失 / admission_date 缺失 → 跳过时间序

设计要点：
  - rule_id 命名沿用 field_aliases.yaml（医嘱-* 前缀），避免另起一套；
  - 命中事件通过 base.AbstractChecker.emit_hit 构造；同 run 内 (case_id, field, rule_id) 幂等；
  - 不依赖 LLM；时间序 / 口径差 / 签字判定均走确定性规则（spec §3 ai_role: none）；
  - admission_date / discharge_date 通过 case["__admission_date__"] / case["__discharge_date__"]
    注入（订单 JSON 通常不带入院出院日期，须从 EMR 主索引或上游 import 时带入）；
    缺项时仅检查 order_time 自身格式，跳过跨字段时间序（与 spec §4 缺项已报原则一致）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .base import AbstractChecker

# 签字状态白名单（与 field_aliases.yaml 中 enum: [signed, unsigned, missing] 一致）
SIGNATURE_STATUS_VALUES = ("signed", "unsigned", "missing")

# ISO 日期时间正则（与 field_aliases.yaml pattern 对齐）
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
# ISO 日期正则
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class OrderChecker(AbstractChecker):
    """医嘱核对器（3 条规则，覆盖 3 种 diff_type）

    命中事件字段口径与 spec.md §2.2 HitEvent 一致。

    注：subsystem 属性 = CheckerFactory.CRAWLERS key（与 factory 一致），
    与 field_aliases.yaml 的 subsystem 字段（"order"）不同；
    两者用途不同——CRAWLERS key 是派发键，field_aliases 子系统名是规则键。
    """

    subsystem = "emr_order"

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------

    def run(self, case: Dict[str, Any]) -> List[Dict[str, Any]]:
        """对单条医嘱执行核对

        Args:
            case: dict 医嘱 JSON（与 data/samples/order/*.json 同构）；
                  必含 case_id；admission_date / discharge_date 可通过
                  __admission_date__ / __discharge_date__ 注入；
                  其余字段缺失即按规则触发。

        Returns:
            List[HitEvent] 本医嘱在本子系统下命中的事件列表（可能为空）
        """
        run_id = case.get("__run_id__") or case.get("run_id")
        if not run_id:
            raise ValueError("case must carry __run_id__ or run_id for OrderChecker.run()")
        case_id = case.get("case_id") or ""
        if not case_id:
            return []  # 无 case_id 不出 hit（让上游决定要不要告警）

        hits: List[Dict[str, Any]] = []

        # 规则 1：医嘱时间序冲突（医嘱-时间序-医嘱时间）
        for hit in self._check_order_time_sequence(run_id, case_id, case):
            hits.append(hit)

        # 规则 2：医嘱签字缺失（医嘱-签字缺失-签字状态）
        for hit in self._check_signature_status(run_id, case_id, case):
            hits.append(hit)

        # 规则 3：医嘱-诊断口径差（医嘱-口径差-医嘱项目）
        for hit in self._check_order_items_alias(run_id, case_id, case):
            hits.append(hit)

        # 落盘：每条 hit 追加到 runs/<run_id>/hits/emr_order.jsonl
        # 落盘失败不应阻塞 hit 返回；落盘异常由调用方另行感知
        for hit in hits:
            try:
                self._append_jsonl(hit)
            except OSError:
                # 文件系统错误（例如磁盘满）；保留 hit 在内存中供上层决策
                pass

        return hits

    # ------------------------------------------------------------------
    # 规则实现
    # ------------------------------------------------------------------

    def _check_order_time_sequence(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 1：医嘱时间序冲突（医嘱-时间序-医嘱时间）

        检查项：
          - order_time 缺失或非 ISO datetime → 缺项（diff_type 借 用 时间序 规则 id）
          - order_time < admission_date → 医嘱早于入院（医嘱开立反向）
          - order_time > discharge_date → 医嘱晚于出院（医嘱在患者已出院后开立）
          - 入院 / 出院日期任一缺项时跳过跨字段时间序（缺项已由 case_header 报告）

        非 happy-path 用例：
          - order_time 早于 admission_date（医嘱时间反向）
          - order_time 晚于 discharge_date（医嘱晚于出院）
          - admission_date 缺失时跳过（不报时间序）
          - discharge_date 缺失时跳过（不报时间序）
        """
        hits: List[Dict[str, Any]] = []
        order_time = case.get("order_time")
        # order_time 缺项 / 格式非 ISO → 用 医嘱-时间序-医嘱时间 + diff_type=缺项
        if not _is_present(order_time) or not _ISO_DATETIME_RE.match(str(order_time)):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="order_time",
                    rule_id="医嘱-时间序-医嘱时间",
                    actual=order_time,
                    expected="ISO 8601 日期时间 YYYY-MM-DDTHH:MM:SS",
                    diff_type="缺项",
                    severity="high",
                    message="医嘱缺少开立时间 order_time 或格式非 ISO 8601",
                )
            )
            return [h for h in hits if h is not None]

        # 跨字段时间序：与入院日期 / 出院日期比对
        admission_date = case.get("__admission_date__")
        discharge_date = case.get("__discharge_date__")

        # 入院日期缺失或非 ISO 时跳过比对（缺项由 case_header 报告）
        if _is_present(admission_date) and _ISO_DATE_RE.match(str(admission_date)):
            if str(order_time) < f"{admission_date}T00:00:00":
                hits.append(
                    self.emit_hit(
                        run_id=run_id,
                        case_id=case_id,
                        field="order_time",
                        rule_id="医嘱-时间序-医嘱时间",
                        actual=str(order_time),
                        expected=f">= {admission_date}T00:00:00",
                        diff_type="时间序冲突",
                        severity="high",
                        message=(
                            f"医嘱开立时间 {order_time} 早于入院日期 {admission_date}，"
                            "时序反向"
                        ),
                    )
                )

        # 出院日期缺失或非 ISO 时跳过比对（缺项由 case_header 报告）
        if _is_present(discharge_date) and _ISO_DATE_RE.match(str(discharge_date)):
            if str(order_time) > f"{discharge_date}T23:59:59":
                hits.append(
                    self.emit_hit(
                        run_id=run_id,
                        case_id=case_id,
                        field="order_time",
                        rule_id="医嘱-时间序-医嘱时间",
                        actual=str(order_time),
                        expected=f"<= {discharge_date}T23:59:59",
                        diff_type="时间序冲突",
                        severity="high",
                        message=(
                            f"医嘱开立时间 {order_time} 晚于出院日期 {discharge_date}，"
                            "时序不合"
                        ),
                    )
                )

        return [h for h in hits if h is not None]

    def _check_signature_status(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 2：医嘱签字缺失（医嘱-签字缺失-签字状态）

        检查项：
          - order_signature_status 缺失 → 签字缺失
          - order_signature_status 非白名单值 → 签字缺失（视为非法状态）
          - order_signature_status = "missing" / "unsigned" → 签字缺失
          - order_signature_status = "signed" 但 doctor_id 缺失 → 签字缺失（签字人缺项）
          - order_signature_status = "signed" 但 signed_at 非 ISO → 签字缺失（签字跨日 / 格式异常）

        非 happy-path 用例：
          - doctor_id = null 时 status = signed（DA13）
          - signed_at 格式非 ISO（DA17 签字跨日：空格分隔）
          - signed_at 字段缺失
        """
        hits: List[Dict[str, Any]] = []
        status = case.get("order_signature_status")
        if not _is_present(status):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="order_signature_status",
                    rule_id="医嘱-签字缺失-签字状态",
                    actual=status,
                    expected="signed / unsigned / missing",
                    diff_type="签字缺失",
                    severity="high",
                    message="医嘱缺少签字状态（order_signature_status）",
                )
            )
            return [h for h in hits if h is not None]
        status_str = str(status)
        if status_str not in SIGNATURE_STATUS_VALUES:
            # 非白名单值（视为非法签字状态）
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="order_signature_status",
                    rule_id="医嘱-签字缺失-签字状态",
                    actual=status_str,
                    expected="signed / unsigned / missing",
                    diff_type="签字缺失",
                    severity="high",
                    message=f"医嘱签字状态值 {status_str!r} 不在白名单内",
                )
            )
            return [h for h in hits if h is not None]
        # 状态为 missing / unsigned → 视为签字缺失（必须由人工补签）
        if status_str in ("missing", "unsigned"):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="order_signature_status",
                    rule_id="医嘱-签字缺失-签字状态",
                    actual=status_str,
                    expected="signed",
                    diff_type="签字缺失",
                    severity="high",
                    message=f"医嘱签字状态 {status_str!r}，需补签",
                )
            )
            return [h for h in hits if h is not None]
        # 状态为 signed 但医生工号（doctor_id）缺失 → 签字缺失
        if status_str == "signed":
            doctor_id = case.get("doctor_id")
            if not _is_present(doctor_id):
                hits.append(
                    self.emit_hit(
                        run_id=run_id,
                        case_id=case_id,
                        field="doctor_id",
                        rule_id="医嘱-签字缺失-签字状态",
                        actual=doctor_id,
                        expected="非空开立医师工号（^D\\d{4,8}$）",
                        diff_type="签字缺失",
                        severity="high",
                        message="医嘱签字状态为 signed 但开立医师 doctor_id 缺失",
                    )
                )
            # 签字时间 signed_at 非 ISO → 签字缺失（签字跨日 / 格式异常）
            signed_at = case.get("signed_at")
            if _is_present(signed_at) and not _ISO_DATETIME_RE.match(str(signed_at)):
                hits.append(
                    self.emit_hit(
                        run_id=run_id,
                        case_id=case_id,
                        field="signed_at",
                        rule_id="医嘱-签字缺失-签字状态",
                        actual=str(signed_at),
                        expected="ISO 8601 日期时间 YYYY-MM-DDTHH:MM:SS",
                        diff_type="签字缺失",
                        severity="mid",
                        message=f"医嘱签字时间 {signed_at!r} 格式非 ISO 8601（疑似跨日）",
                    )
                )
        return [h for h in hits if h is not None]

    def _check_order_items_alias(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 3：医嘱-诊断口径差（医嘱-口径差-医嘱项目）

        检查项：
          - order_items 缺失或为空 → 不触发（缺项语义不在本规则内）
          - order_items[].code 不符合 ICD-10 规范模式 → 口径差
          - order_items[].code 形如 "Z0000" / "Z00.0" / "z00.00" → 跨别名表歧义
            （与 case_header 的首页-口径差-出院主诊断ICD10 共享口径；不一致即跨表歧义）

        非 happy-path 用例：
          - order_items[].code = "Z0000"（去掉小数点，DA17 真实样例）
          - order_items[].code = "Z00.0"（一位小数）
          - order_items[].code = "z00.00"（小写）
          - order_items[].code = "Z99"（不含小数，缺位触发）
          - order_items[].code = ""（空字符串）
        """
        hits: List[Dict[str, Any]] = []
        order_items = case.get("order_items")
        if not _is_present(order_items):
            # 缺项语义不在本规则（项目缺项由 医嘱-缺项-医嘱编号 处理）
            return hits
        if not isinstance(order_items, list):
            return hits
        for idx, item in enumerate(order_items):
            if not isinstance(item, dict):
                continue
            code = item.get("code")
            if not _is_present(code):
                # 单条医嘱项目无编码 → 口径差视为缺失编码（不是缺项，单独报告）
                hits.append(
                    self.emit_hit(
                        run_id=run_id,
                        case_id=case_id,
                        field=f"order_items[{idx}].code",
                        rule_id="医嘱-口径差-医嘱项目",
                        actual=None,
                        expected="ICD-10 编码（字母 + 2 位数字 + 可选 .1-2 位小数）",
                        diff_type="口径差",
                        severity="high",
                        message=f"医嘱项目 [{idx}] 缺少 ICD-10 编码",
                    )
                )
                continue
            canonical = _canonicalize_icd10(str(code))
            if canonical != str(code):
                hits.append(
                    self.emit_hit(
                        run_id=run_id,
                        case_id=case_id,
                        field=f"order_items[{idx}].code",
                        rule_id="医嘱-口径差-医嘱项目",
                        actual=str(code),
                        expected=canonical,
                        diff_type="口径差",
                        severity="high",
                        message=(
                            f"医嘱项目 [{idx}] 编码 {code!r} 与口径表不一致："
                            f"规范 {canonical!r}"
                        ),
                    )
                )
        return [h for h in hits if h is not None]


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def _is_present(value: Any) -> bool:
    """字段是否非缺失：值存在且非空字符串"""
    if value is None:
        return False
    if isinstance(value, str) and value.strip() == "":
        return False
    return True


def _canonicalize_icd10(raw: str) -> str:
    """把 ICD-10 编码归一到院内口径

    院内口径（医嘱-口径差-医嘱项目；与首页-口径差-出院主诊断ICD10 对齐）：
      - 字母大写
      - 字母 + 2 位数字 + "." + 2 位数字（精度统一到 2 位小数）

    Examples:
        "Z0000"   → "Z00.00"
        "Z00.0"   → "Z00.00"
        "z00.00"  → "Z00.00"
        "Z00.00"  → "Z00.00"
        "A12"     → "A12.00"
        "A12.34"  → "A12.34"
    """
    if not raw:
        return raw
    s = raw.strip().upper()
    m = re.match(r"^([A-Z]\d{2})(?:\.(\d{1,2}))?$", s)
    if not m:
        # 不符合 ICD-10 模式（如 "Z0000" 去掉小数点），尽量"猜"一个相近规范
        m2 = re.match(r"^([A-Z])(\d{2})(\d{2})$", s)
        if m2:
            return f"{m2.group(1)}{m2.group(2)}.{m2.group(3)}"
        return s
    base = m.group(1)
    frac = m.group(2) or ""
    if not frac:
        frac = "00"
    else:
        frac = (frac + "00")[:2]
    return f"{base}.{frac}"


__all__ = [
    "OrderChecker",
    "SIGNATURE_STATUS_VALUES",
]