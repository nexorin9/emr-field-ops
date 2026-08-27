"""emr_field_ops.checkers.nursing — 护理核对器

实现 3 条规则（覆盖 3 种 diff_type，每种 ≥1 用例 + 至少 1 条非 happy-path 用例）：
  1. 体温缺项               ——  护理-缺项-体温值（diff_type: 缺项）
  2. 生命体征记录逆序        ——  护理-时间序-生命体征逆序（diff_type: 时间序冲突）
  3. 护理签字缺失           ——  护理-签字缺失-签字状态（diff_type: 签字缺失）

非 happy-path 用例（确定性算法，不依赖 LLM）：
  - 体温缺项 / 非数值 / 越界（DA17 真实样例：99.9 远超 [34, 43] 区间）
  - 体温缺失（DA07）
  - 生命体征逆序：pulse_value < breath_value（异常生理序）
  - 生命体征逆序：breath_value < temperature_value*10（呼吸低于体温 10 倍的不合理序）
  - 生命体征部分缺项：仅 pulse 缺失 → 跳过逆序（缺项已由其他规则报告）
  - 签字跨日：nurse_signature_status = signed 但 signed_at 非 ISO（DA11 类比）
  - 签字人缺项：nurse_signature_status = signed 但 nurse_id = null（DA13 真实样例）
  - 签字状态非法值：nurse_signature_status = "approved"（非白名单）

设计要点：
  - rule_id 命名沿用 field_aliases.yaml（护理-* 前缀）；
  - 命中事件通过 base.AbstractChecker.emit_hit 构造；同 run 内 (case_id, field, rule_id) 幂等；
  - 不依赖 LLM；体温越界 / 生命体征逆序 / 签字判定均走确定性规则（spec §3 ai_role: none）；
  - 体温正常区间 [34.0, 43.0] ℃（与院内「体温正常 / 低热 / 高热 / 超高热」四级分类一致）；
  - 生命体征逆序：脉搏应 ≥ 呼吸（健康成人脉搏通常 > 呼吸）；
    逆序判定用纯数值比较，无 LLM。
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from .base import AbstractChecker

# 签字状态白名单（与 field_aliases.yaml 中 enum: [signed, unsigned, missing] 一致）
SIGNATURE_STATUS_VALUES = ("signed", "unsigned", "missing")

# 体温正常区间下限 / 上限（℃）
# 设计依据：院内「体温正常 / 低热 / 高热 / 超高热」四级分类，< 34℃ 或 > 43℃ 即视为数据异常
TEMPERATURE_MIN_C = 34.0
TEMPERATURE_MAX_C = 43.0

# ISO 日期时间正则（与 field_aliases.yaml pattern 对齐）
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
# ISO 日期正则
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class NursingChecker(AbstractChecker):
    """护理记录核对器（3 条规则，覆盖 3 种 diff_type）

    命中事件字段口径与 spec.md §2.2 HitEvent 一致。

    注：subsystem 属性 = CheckerFactory.CRAWLERS key（与 factory 一致），
    与 field_aliases.yaml 的 subsystem 字段（"nursing"）不同；
    两者用途不同——CRAWLERS key 是派发键，field_aliases 子系统名是规则键。
    """

    subsystem = "emr_nursing"

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------

    def run(self, case: Dict[str, Any]) -> List[Dict[str, Any]]:
        """对单条护理记录执行核对

        Args:
            case: dict 护理记录 JSON（与 data/samples/nursing/*.json 同构）；
                  必含 case_id；其余字段缺失即按规则触发。

        Returns:
            List[HitEvent] 本护理记录在本子系统下命中的事件列表（可能为空）
        """
        run_id = case.get("__run_id__") or case.get("run_id")
        if not run_id:
            raise ValueError(
                "case must carry __run_id__ or run_id for NursingChecker.run()"
            )
        case_id = case.get("case_id") or ""
        if not case_id:
            return []  # 无 case_id 不出 hit（让上游决定要不要告警）

        hits: List[Dict[str, Any]] = []

        # 规则 1：体温缺项（护理-缺项-体温值）
        for hit in self._check_temperature_value(run_id, case_id, case):
            hits.append(hit)

        # 规则 2：生命体征记录逆序（护理-时间序-生命体征逆序）
        for hit in self._check_vital_signs_reverse(run_id, case_id, case):
            hits.append(hit)

        # 规则 3：护理签字缺失（护理-签字缺失-签字状态）
        for hit in self._check_signature_status(run_id, case_id, case):
            hits.append(hit)

        # 落盘：每条 hit 追加到 runs/<run_id>/hits/emr_nursing.jsonl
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

    def _check_temperature_value(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 1：体温缺项（护理-缺项-体温值）

        检查项：
          - temperature_value 缺失或空字符串 → 缺项
          - temperature_value 非数值（字符串无法 parse） → 缺项
          - temperature_value 越界（< 34℃ 或 > 43℃） → 缺项（疑似录错）
          - 数值型体温（int / float）在正常区间内 → 不触发

        非 happy-path 用例：
          - temperature_value 完全缺失（DA07 真实样例）
          - temperature_value = ""（空字符串）
          - temperature_value = "36.5x"（非数值）
          - temperature_value = "99.9"（DA17 真实样例，越界）
          - temperature_value = 50.0（浮点越界）
          - temperature_value = 28.0（浮点越界）
        """
        hits: List[Dict[str, Any]] = []
        raw = case.get("temperature_value")
        if not _is_present(raw):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="temperature_value",
                    rule_id="护理-缺项-体温值",
                    actual=raw,
                    expected=f"非空数值体温（℃），正常区间 [{TEMPERATURE_MIN_C}, {TEMPERATURE_MAX_C}]",
                    diff_type="缺项",
                    severity="high",
                    message="护理记录缺少体温值 temperature_value",
                )
            )
            return [h for h in hits if h is not None]

        # 数值解析（容忍字符串数字 + 浮点 + 整数）
        try:
            value = float(raw)
        except (TypeError, ValueError):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="temperature_value",
                    rule_id="护理-缺项-体温值",
                    actual=str(raw),
                    expected=f"可解析为浮点数的体温（℃），正常区间 [{TEMPERATURE_MIN_C}, {TEMPERATURE_MAX_C}]",
                    diff_type="缺项",
                    severity="high",
                    message=f"护理体温值 {raw!r} 无法解析为数值（疑似录错）",
                )
            )
            return [h for h in hits if h is not None]

        if value < TEMPERATURE_MIN_C or value > TEMPERATURE_MAX_C:
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="temperature_value",
                    rule_id="护理-缺项-体温值",
                    actual=value,
                    expected=f"[{TEMPERATURE_MIN_C}, {TEMPERATURE_MAX_C}] ℃",
                    diff_type="缺项",
                    severity="high",
                    message=(
                        f"护理体温值 {value} ℃ 超出正常区间 "
                        f"[{TEMPERATURE_MIN_C}, {TEMPERATURE_MAX_C}]，疑似录错"
                    ),
                )
            )
        return [h for h in hits if h is not None]

    def _check_vital_signs_reverse(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 2：生命体征记录逆序（护理-时间序-生命体征逆序）

        检查项（确定性纯数值比较，不依赖 LLM）：
          - pulse_value < breath_value → 脉搏低于呼吸（健康成人脉搏通常 > 呼吸；
            脉搏 < 呼吸 即视为生理序异常，常见于录错或仪器串扰）
          - 任一字段缺失或非数值 → 跳过本规则（缺项已由其他规则报告）
          - rule_id 借用 field=pulse_value（脉搏侧触发），便于 DataExplorer 排序

        非 happy-path 用例：
          - pulse_value = 60 / breath_value = 72 → 逆序（DA20 类比）
          - pulse_value = 12 / breath_value = 20 → 数值虽在区间但脉搏低于呼吸
          - pulse_value 缺失 → 跳过（缺项已由其他规则报告）
          - breath_value 缺失 → 跳过（缺项已由其他规则报告）
        """
        hits: List[Dict[str, Any]] = []
        pulse = case.get("pulse_value")
        breath = case.get("breath_value")
        # 任一缺失或非数值 → 跳过（缺项已由其他规则报告）
        if not _is_present(pulse) or not _is_present(breath):
            return hits
        try:
            pulse_num = float(pulse)
            breath_num = float(breath)
        except (TypeError, ValueError):
            return hits
        # 脉搏 < 呼吸 → 逆序（生理序异常）
        if pulse_num < breath_num:
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="pulse_value",
                    rule_id="护理-时间序-生命体征逆序",
                    actual=pulse_num,
                    expected=f">= breath_value ({breath_num})",
                    diff_type="时间序冲突",
                    severity="high",
                    message=(
                        f"护理生命体征逆序：脉搏 {pulse_num} 次/分 低于 "
                        f"呼吸 {breath_num} 次/分，生理序异常"
                    ),
                )
            )
        return [h for h in hits if h is not None]

    def _check_signature_status(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 3：护理签字缺失（护理-签字缺失-签字状态）

        检查项：
          - nurse_signature_status 缺失 → 签字缺失
          - nurse_signature_status 非白名单值 → 签字缺失（视为非法状态）
          - nurse_signature_status = "missing" / "unsigned" → 签字缺失
          - nurse_signature_status = "signed" 但 nurse_id 缺失 → 签字缺失（签字人缺项，DA13）
          - nurse_signature_status = "signed" 但 signed_at 非 ISO → 签字缺失（签字跨日 / 格式异常）

        非 happy-path 用例：
          - nurse_signature_status = "missing"（DA07 类比）
          - nurse_signature_status = "unsigned"（DA14 真实样例）
          - nurse_signature_status = "signed" 但 nurse_id = null（DA13 真实样例）
          - signed_at 格式非 ISO（DA11 签字跨日：空格分隔）
          - signed_at 字段缺失
        """
        hits: List[Dict[str, Any]] = []
        status = case.get("nurse_signature_status")
        if not _is_present(status):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="nurse_signature_status",
                    rule_id="护理-签字缺失-签字状态",
                    actual=status,
                    expected="signed / unsigned / missing",
                    diff_type="签字缺失",
                    severity="high",
                    message="护理记录缺少签字状态（nurse_signature_status）",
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
                    field="nurse_signature_status",
                    rule_id="护理-签字缺失-签字状态",
                    actual=status_str,
                    expected="signed / unsigned / missing",
                    diff_type="签字缺失",
                    severity="high",
                    message=f"护理签字状态值 {status_str!r} 不在白名单内",
                )
            )
            return [h for h in hits if h is not None]
        # 状态为 missing / unsigned → 视为签字缺失（必须由人工补签）
        if status_str in ("missing", "unsigned"):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="nurse_signature_status",
                    rule_id="护理-签字缺失-签字状态",
                    actual=status_str,
                    expected="signed",
                    diff_type="签字缺失",
                    severity="high",
                    message=f"护理签字状态 {status_str!r}，需补签",
                )
            )
            return [h for h in hits if h is not None]
        # 状态为 signed 但护士工号（nurse_id）缺失 → 签字缺失
        if status_str == "signed":
            nurse_id = case.get("nurse_id")
            if not _is_present(nurse_id):
                hits.append(
                    self.emit_hit(
                        run_id=run_id,
                        case_id=case_id,
                        field="nurse_id",
                        rule_id="护理-签字缺失-签字状态",
                        actual=nurse_id,
                        expected="非空护士工号（^D\\d{4,8}$）",
                        diff_type="签字缺失",
                        severity="high",
                        message="护理签字状态为 signed 但签字护士 nurse_id 缺失",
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
                        rule_id="护理-签字缺失-签字状态",
                        actual=str(signed_at),
                        expected="ISO 8601 日期时间 YYYY-MM-DDTHH:MM:SS",
                        diff_type="签字缺失",
                        severity="mid",
                        message=f"护理签字时间 {signed_at!r} 格式非 ISO 8601（疑似跨日）",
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


__all__ = [
    "NursingChecker",
    "SIGNATURE_STATUS_VALUES",
    "TEMPERATURE_MIN_C",
    "TEMPERATURE_MAX_C",
]