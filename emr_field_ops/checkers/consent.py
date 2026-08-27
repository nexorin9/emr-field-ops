"""emr_field_ops.checkers.consent — 知情同意书核对器

实现 5 条规则（覆盖 3 种 diff_type，每种 ≥1 用例 + 至少 1 条非 happy-path 用例）：
  1. 缺项 - 同意书不存在       ——  同意书-缺项-同意书编号（diff_type: 缺项）
  2. 缺项 - 病案号缺失         ——  同意书-缺项-病案号（diff_type: 缺项）
  3. 签字缺失 - 签字状态异常   ——  同意书-签字缺失-签字状态（diff_type: 签字缺失）
  4. 签字缺失 - 签字时间缺失   ——  同意书-签字缺失-签字时间（diff_type: 签字缺失）
  5. 签字过期                  ——  同意书-签字缺失-签字过期（diff_type: 签字缺失）

非 happy-path 用例（确定性算法，不依赖 LLM）：
  - 补签重排：signed_at 晚于 valid_until（DA12）
  - 跨日判定：signed_at 早于 as_of_date，但 valid_until < as_of_date（DA16/DA17）
  - 过期阈值边界：valid_until == as_of_date 视为当日有效（DA14 过期 / DA17 边界）
  - 签字状态别名：signature_status = "unsigned" / "missing" / null（DA09/DA11）
  - 签字人缺项：signature_status = "signed" 但 signed_by = null（DA10）

设计要点：
  - rule_id 命名沿用 field_aliases.yaml（同意书-* 前缀），避免另起一套；
  - 命中事件通过 base.AbstractChecker.emit_hit 构造；同 run 内 (case_id, field, rule_id) 幂等；
  - 不依赖 LLM；签字状态 / 时间判定均走确定性规则（spec §3 ai_role: none）；
  - 过期判定用 REFERENCE_DATE（可由 case["__as_of_date__"] 或环境变量 AS_OF_DATE 覆盖），
    便于测试 + 真实环境使用；
  - 时间序冲突（补签重排）规则借用 rule_id "同意书-缺项-同意书编号" 的缺项口径
    不合适，因此单独借用 "首页-时间序-出院日期" 类规则的命名模式
    （同字段一 rule_id，缺失场景借用同一 rule_id 但 diff_type 不同）。
    本核对器中补签重排使用 rule_id "同意书-签字缺失-签字时间" + diff_type="时间序冲突"
    以表达「签字时间存在但不合时序」的语义。
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .base import AbstractChecker

# 签字状态白名单（与 field_aliases.yaml 中 enum: [signed, unsigned, missing] 一致）
SIGNATURE_STATUS_VALUES = ("signed", "unsigned", "missing")

# ISO 日期 / 日期时间正则（与 field_aliases.yaml pattern 对齐）
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

# 过期判定的参考日期（测试替身；生产环境由 EMR 系统返回或环境变量覆盖）。
# 默认 2026-08-15 —— 与 README 验收故事「2026-08-15 在医务科抽检」对齐。
DEFAULT_AS_OF_DATE = os.environ.get("AS_OF_DATE", "2026-08-15")


class ConsentChecker(AbstractChecker):
    """知情同意书核对器（5 条规则，覆盖 3 种 diff_type）

    命中事件字段口径与 spec.md §2.2 HitEvent 一致。

    注：subsystem 属性 = CheckerFactory.CRAWLERS key（与 factory 一致），
    与 field_aliases.yaml 的 subsystem 字段（"consent"）不同；
    两者用途不同——CRAWLERS key 是派发键，field_aliases 子系统名是规则键。
    """

    subsystem = "emr_consent"

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------

    def run(self, case: Dict[str, Any]) -> List[Dict[str, Any]]:
        """对单条知情同意书执行核对

        Args:
            case: dict 知情同意书 JSON（与 data/samples/consent/*.json 同构）；
                  必含 case_id；其余字段缺失即按规则触发。
            run_id: 巡检 run_id（必传；用于落盘与幂等键）

        Returns:
            List[HitEvent] 本同意书在本子系统下命中的事件列表（可能为空）
        """
        run_id = case.get("__run_id__") or case.get("run_id")
        if not run_id:
            raise ValueError("case must carry __run_id__ or run_id for ConsentChecker.run()")
        case_id = case.get("case_id") or ""
        if not case_id:
            return []  # 无 case_id 不出 hit（让上游决定要不要告警）

        as_of = case.get("__as_of_date__") or DEFAULT_AS_OF_DATE

        hits: List[Dict[str, Any]] = []

        # 规则 1：缺项 - 同意书不存在（同意书-缺项-同意书编号）
        for hit in self._check_consent_id_missing(run_id, case_id, case):
            hits.append(hit)

        # 规则 2：缺项 - 病案号缺失（同意书-缺项-病案号）
        for hit in self._check_case_id_missing(run_id, case_id, case):
            hits.append(hit)

        # 规则 3：签字缺失 - 签字状态异常（同意书-签字缺失-签字状态）
        for hit in self._check_signature_status(run_id, case_id, case):
            hits.append(hit)

        # 规则 4：签字缺失 - 签字时间缺失（同意书-签字缺失-签字时间）
        for hit in self._check_signed_at_missing(run_id, case_id, case):
            hits.append(hit)

        # 规则 5：签字过期（同意书-签字缺失-签字过期）+ 补签重排（同 rule_id + diff_type=时间序冲突）
        for hit in self._check_validity(run_id, case_id, case, as_of):
            hits.append(hit)

        # 落盘：每条 hit 追加到 runs/<run_id>/hits/emr_consent.jsonl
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

    def _check_consent_id_missing(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 1：缺项 - 同意书不存在（同意书-缺项-同意书编号）

        非 happy-path 用例：
          - consent_id 完全缺失（DA06）
          - consent_id 存在但为空字符串
        """
        hits: List[Dict[str, Any]] = []
        consent_id = case.get("consent_id")
        if not _is_present(consent_id):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="consent_id",
                    rule_id="同意书-缺项-同意书编号",
                    actual=consent_id,
                    expected="^SQ\\d{6,12}$ 形式的同意书编号",
                    diff_type="缺项",
                    severity="high",
                    message="知情同意书缺少同意书编号（consent_id）",
                )
            )
        return [h for h in hits if h is not None]

    def _check_case_id_missing(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 2：缺项 - 病案号缺失（同意书-缺项-病案号）

        非 happy-path 用例：
          - 同意书存在但 case_id 缺失（多见于旧版同意书模板）
        """
        hits: List[Dict[str, Any]] = []
        # 这里用 case.get("case_id") 而非入口处的 case_id（入口处为空已退出）
        # 实际触发场景：case_id 在源头（EMR 系统）就没写入同意书 record
        # 但入口处的 case_id 来源于 EMR 主索引，故此处再次校验 dict 字段
        case_id_in_record = case.get("case_id")
        if not _is_present(case_id_in_record):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="case_id",
                    rule_id="同意书-缺项-病案号",
                    actual=case_id_in_record,
                    expected="^DA\\d{10,14}$ 形式的病案号",
                    diff_type="缺项",
                    severity="high",
                    message="知情同意书缺少病案号（case_id）",
                )
            )
        return [h for h in hits if h is not None]

    def _check_signature_status(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 3：签字缺失 - 签字状态异常（同意书-签字缺失-签字状态）

        非 happy-path 用例：
          - signature_status = "missing"（DA09）
          - signature_status = "unsigned"（DA11）
          - signature_status = "signed" 但 signed_by 为 null / 空字符串（DA10）
          - signature_status 字段缺失
        """
        hits: List[Dict[str, Any]] = []
        status = case.get("signature_status")
        if not _is_present(status):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="signature_status",
                    rule_id="同意书-签字缺失-签字状态",
                    actual=status,
                    expected="signed / unsigned / missing",
                    diff_type="签字缺失",
                    severity="high",
                    message="知情同意书缺少签字状态（signature_status）",
                )
            )
            return [h for h in hits if h is not None]
        status_str = str(status)
        if status_str not in SIGNATURE_STATUS_VALUES:
            # 非白名单值（口径差）
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="signature_status",
                    rule_id="同意书-签字缺失-签字状态",
                    actual=status_str,
                    expected="signed / unsigned / missing",
                    diff_type="签字缺失",
                    severity="high",
                    message=f"知情同意书签字状态值 {status_str!r} 不在白名单内",
                )
            )
            return [h for h in hits if h is not None]
        # 状态为 missing / unsigned → 视为签字缺失（必须由人工补签）
        if status_str in ("missing", "unsigned"):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="signature_status",
                    rule_id="同意书-签字缺失-签字状态",
                    actual=status_str,
                    expected="signed",
                    diff_type="签字缺失",
                    severity="high",
                    message=f"知情同意书签字状态 {status_str!r}，需补签",
                )
            )
            return [h for h in hits if h is not None]
        # 状态为 signed 但签字人（signed_by）缺失 → 签字缺失
        if status_str == "signed":
            signed_by = case.get("signed_by")
            if not _is_present(signed_by):
                hits.append(
                    self.emit_hit(
                        run_id=run_id,
                        case_id=case_id,
                        field="signed_by",
                        rule_id="同意书-签字缺失-签字状态",
                        actual=signed_by,
                        expected="非空签字人工号（^D\\d{4,8}$）",
                        diff_type="签字缺失",
                        severity="high",
                        message="知情同意书签字状态为 signed 但签字人 signed_by 缺失",
                    )
                )
        return [h for h in hits if h is not None]

    def _check_signed_at_missing(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 4：签字缺失 - 签字时间缺失（同意书-签字缺失-签字时间）

        非 happy-path 用例：
          - signature_status = signed 但 signed_at 缺失（DA07）
          - signature_status = signed 但 signed_at 格式非 ISO（DA19）
        """
        hits: List[Dict[str, Any]] = []
        status = case.get("signature_status")
        if status != "signed":
            return hits  # 仅在 signed 时校验签字时间；其它状态由规则 3 处理
        signed_at = case.get("signed_at")
        if not _is_present(signed_at):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="signed_at",
                    rule_id="同意书-签字缺失-签字时间",
                    actual=signed_at,
                    expected="ISO 8601 日期时间 YYYY-MM-DDTHH:MM:SS",
                    diff_type="签字缺失",
                    severity="mid",
                    message="知情同意书签字状态为 signed 但签字时间 signed_at 缺失",
                )
            )
            return [h for h in hits if h is not None]
        signed_at_str = str(signed_at)
        if not _ISO_DATETIME_RE.match(signed_at_str):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="signed_at",
                    rule_id="同意书-签字缺失-签字时间",
                    actual=signed_at_str,
                    expected="ISO 8601 日期时间 YYYY-MM-DDTHH:MM:SS",
                    diff_type="签字缺失",
                    severity="mid",
                    message=f"知情同意书签字时间 {signed_at_str!r} 格式非 ISO 8601",
                )
            )
        return [h for h in hits if h is not None]

    def _check_validity(
        self, run_id: str, case_id: str, case: Dict[str, Any], as_of: str
    ) -> List[Dict[str, Any]]:
        """规则 5：签字过期（同意书-签字缺失-签字过期）+ 补签重排（同 rule_id + 时间序冲突）

        非 happy-path 用例：
          - valid_until 缺失
          - valid_until < as_of_date（DA14/DA15）
          - valid_until == as_of_date（DA17 边界：当日视为有效）
          - signed_at > valid_until（DA12 补签重排：签字时间晚于有效期）
          - signed_at 早于 valid_until 但 valid_until < as_of_date（DA16/DA17 跨日判定）

        设计：补签重排借用 rule_id "同意书-签字缺失-签字时间"（同字段一 rule_id 不变量）
        但 diff_type 切换为 "时间序冲突" 以表达时序矛盾。
        """
        hits: List[Dict[str, Any]] = []
        valid_until = case.get("valid_until")
        if not _is_present(valid_until):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="valid_until",
                    rule_id="同意书-签字缺失-签字过期",
                    actual=valid_until,
                    expected="非空有效期 ISO 日期 YYYY-MM-DD",
                    diff_type="签字缺失",
                    severity="mid",
                    message="知情同意书缺少有效期 valid_until",
                )
            )
            return [h for h in hits if h is not None]
        valid_until_str = str(valid_until)
        if not _ISO_DATE_RE.match(valid_until_str):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="valid_until",
                    rule_id="同意书-签字缺失-签字过期",
                    actual=valid_until_str,
                    expected="ISO 日期 YYYY-MM-DD",
                    diff_type="签字缺失",
                    severity="mid",
                    message=f"知情同意书有效期 {valid_until_str!r} 格式非 ISO 日期",
                )
            )
            return [h for h in hits if h is not None]
        # 过期判定：valid_until < as_of_date（边界：valid_until == as_of_date 当日有效）
        try:
            vu = date.fromisoformat(valid_until_str)
            ref = date.fromisoformat(as_of)
        except ValueError:
            return [h for h in hits if h is not None]
        if vu < ref:
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="valid_until",
                    rule_id="同意书-签字缺失-签字过期",
                    actual=valid_until_str,
                    expected=f">= {as_of}",
                    diff_type="签字缺失",
                    severity="mid",
                    message=f"知情同意书有效期 {valid_until_str} 早于 {as_of}，已过期",
                )
            )
        # 补签重排：signed_at > valid_until（签字时间晚于有效期，时序不合）
        signed_at = case.get("signed_at")
        if _is_present(signed_at) and _ISO_DATETIME_RE.match(str(signed_at)):
            try:
                sa = datetime.fromisoformat(str(signed_at))
                vu_dt = datetime.fromisoformat(valid_until_str + "T23:59:59")
                if sa > vu_dt:
                    hits.append(
                        self.emit_hit(
                            run_id=run_id,
                            case_id=case_id,
                            field="signed_at",
                            rule_id="同意书-签字缺失-签字时间",
                            actual=str(signed_at),
                            expected=f"<= {valid_until_str}",
                            diff_type="时间序冲突",
                            severity="high",
                            message=(
                                f"知情同意书签字时间 {signed_at} 晚于有效期 {valid_until_str}，"
                                "疑似补签重排"
                            ),
                        )
                    )
            except ValueError:
                pass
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
    "ConsentChecker",
    "DEFAULT_AS_OF_DATE",
    "SIGNATURE_STATUS_VALUES",
]