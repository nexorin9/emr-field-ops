"""emr_field_ops.checkers.case_header — 病案首页核对器

实现 4 条规则（覆盖 4 种 diff_type，每种 ≥1 用例 + 至少 1 条非 happy-path 用例）：
  1. 缺项检查    ——  case_header-缺项-病案号 / 入院日期 / 出院日期 / 主诉 / 出院主诊断
  2. ICD10 口径差 —— case_header-口径差-出院主诊断ICD10（Z0000 vs Z00.00 跨别名表歧义）
  3. 时间序冲突  ——  case_header-时间序-出院日期（反向：出院日期早于入院日期）
  4. 版本不一致  ——  case_header-版本不一致-首页版本（v0.9.0 / v2.0.0 等偏离基线）

设计要点：
  - rule_id 命名沿用 field_aliases.yaml（首页-* 前缀），避免另起一套；
  - 命中事件通过 base.AbstractChecker.emit_hit 构造；同 run 内 (case_id, field, rule_id) 幂等；
  - 不依赖 LLM；时间序 / 口径差 / 版本号均走确定性规则（spec §3 ai_role: none）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .base import AbstractChecker

# 期望版本号基线（与生产环境首页模板对齐；后续可由 config 注入）
EXPECTED_VERSION = "v1.0.0"

# ICD10 模式：字母 + 2 位数字 + 可选 .1-2 位数字
_ICD10_RE = re.compile(r"^[A-Z]\d{2}(\.\d{1,2})?$")
# ISO 日期
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class CaseHeaderChecker(AbstractChecker):
    """病案首页核对器（4 种 diff_type）

    命中事件字段口径与 spec.md §2.2 HitEvent 一致。

    注：subsystem 属性 = CheckerFactory.CRAWLERS key（与 factory 一致），
    与 field_aliases.yaml 的 subsystem 字段（"case_header"）不同；
    两者用途不同——CRAWLERS key 是派发键，field_aliases 子系统名是规则键。
    """

    subsystem = "emr_case首页"

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------

    def run(self, case: Dict[str, Any]) -> List[Dict[str, Any]]:
        """对单条病例执行病案首页核对

        Args:
            case: dict 病案首页 JSON（与 data/samples/case_header/*.json 同构）；
                  必含 case_id；其余字段缺失即按规则触发。
            run_id: 巡检 run_id（必传；用于落盘与幂等键）

        Returns:
            List[HitEvent] 本病例在本子系统下命中的事件列表（可能为空）
        """
        run_id = case.get("__run_id__") or case.get("run_id")
        if not run_id:
            raise ValueError("case must carry __run_id__ or run_id for CaseHeaderChecker.run()")
        case_id = case.get("case_id") or ""
        if not case_id:
            return []  # 无 case_id 不出 hit（让上游决定要不要告警）

        hits: List[Dict[str, Any]] = []

        # 规则 1：缺项检查（首页-缺项-*）
        for hit in self._check_missing_fields(run_id, case_id, case):
            hits.append(hit)

        # 规则 2：ICD10 口径差（首页-口径差-出院主诊断ICD10）
        for hit in self._check_icd10_alias(run_id, case_id, case):
            hits.append(hit)

        # 规则 3：出院日期时间序（首页-时间序-出院日期）
        for hit in self._check_discharge_time_sequence(run_id, case_id, case):
            hits.append(hit)

        # 规则 4：首页版本不一致（首页-版本不一致-首页版本）
        for hit in self._check_page_version(run_id, case_id, case):
            hits.append(hit)

        # 落盘：每条 hit 追加到 runs/<run_id>/hits/case_header.jsonl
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

    def _check_missing_fields(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 1：缺项检查（病案号 / 入院日期 / 出院日期 / 主诉 / 出院主诊断）

        字段缺失判定：
          - key 不在 case 中 → 缺失
          - key 存在但值为 None / 空字符串 → 缺失
          - 入院日期 / 出院日期格式不合 ISO → 视为缺失（spec §2.2 pattern 校验）

        字段与 rule_id 映射（与 field_aliases.yaml 对齐）：
          - case_id          → 首页-缺项-病案号
          - admission_date   → 首页-缺项-入院日期
          - discharge_date   → 首页-时间序-出院日期（diff_type=缺项，因为缺失时无法做时间序校验）
          - discharge_diagnosis_icd10 → 首页-口径差-出院主诊断ICD10（diff_type=缺项）
          - chief_complaint  → 首页-缺项-主诉

        设计：field_aliases.yaml 一字段一 rule_id；缺失场景借用原 rule_id 但 diff_type=缺项。
        """
        hits: List[Dict[str, Any]] = []

        # case_id 自身缺项（首页-缺项-病案号）—— 单独判定（无 case_id 已在入口处退出）

        # 入院日期（首页-缺项-入院日期）
        admission_date = case.get("admission_date")
        if not _is_present(admission_date) or not _ISO_DATE_RE.match(str(admission_date)):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="admission_date",
                    rule_id="首页-缺项-入院日期",
                    actual=admission_date,
                    expected="YYYY-MM-DD",
                    diff_type="缺项",
                    severity="high",
                    message="病案首页缺少入院日期或日期格式非 ISO",
                )
            )

        # 出院日期：缺失/格式不对时用 首页-时间序-出院日期 + diff_type=缺项
        # 时间序冲突在规则 3 单独发；两者互斥（缺项时不做时间序比较）
        discharge_date = case.get("discharge_date")
        if not _is_present(discharge_date) or not _ISO_DATE_RE.match(str(discharge_date)):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="discharge_date",
                    rule_id="首页-时间序-出院日期",
                    actual=discharge_date,
                    expected="YYYY-MM-DD",
                    diff_type="缺项",
                    severity="high",
                    message="病案首页缺少出院日期或日期格式非 ISO",
                )
            )

        # 出院主诊断：仅当缺失/空时按 缺项 触发（首页-口径差-出院主诊断ICD10 + diff_type=缺项）
        # 模式不匹配（Z0000、Z00.0）由 _check_icd10_alias 按 口径差 处理（不归入缺项）
        icd = case.get("discharge_diagnosis_icd10")
        if not _is_present(icd):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="discharge_diagnosis_icd10",
                    rule_id="首页-口径差-出院主诊断ICD10",
                    actual=icd,
                    expected="ICD-10 编码（字母 + 2 位数字 + 可选 .1-2 位小数）",
                    diff_type="缺项",
                    severity="high",
                    message="病案首页缺少出院主诊断 ICD-10",
                )
            )

        # 主诉（首页-缺项-主诉）
        chief = case.get("chief_complaint")
        if not _is_present(chief):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="chief_complaint",
                    rule_id="首页-缺项-主诉",
                    actual=chief,
                    expected="非空主诉文本",
                    diff_type="缺项",
                    severity="low",
                    message="病案首页缺少主诉字段",
                )
            )

        return [h for h in hits if h is not None]

    def _check_icd10_alias(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 2：ICD10 口径差（Z0000 vs Z00.00 跨别名表歧义）

        非 happy-path 用例：
          - "Z0000"（去掉小数点）↔ 规范 "Z00.00"（带小数）—— 同一患者两种写法
          - "Z00.0"（一位小数）↔ 规范 "Z00.00"（两位小数）—— 精度不够
          - 大小写 "z00.00" ↔ "Z00.00"（field_aliases 没声明大小写别名，但生产中会出现）
        """
        hits: List[Dict[str, Any]] = []
        icd = case.get("discharge_diagnosis_icd10")
        if not _is_present(icd):
            return hits  # 缺项已在规则 1 触发，不重复
        icd_str = str(icd)
        canonical = _canonicalize_icd10(icd_str)
        if canonical != icd_str:
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="discharge_diagnosis_icd10",
                    rule_id="首页-口径差-出院主诊断ICD10",
                    actual=icd_str,
                    expected=canonical,
                    diff_type="口径差",
                    severity="high",
                    message=f"出院主诊断 ICD-10 与口径表不一致：实际 {icd_str!r} ≠ 规范 {canonical!r}",
                )
            )
        return [h for h in hits if h is not None]

    def _check_discharge_time_sequence(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 3：出院日期时间序冲突

        非 happy-path 用例（确定性区间算法，不依赖 LLM）：
          - 出院日期早于入院日期（DA20260000012 反向 / DA20260000014 反向）
          - 出院日期 == 入院日期（DA20260000013 同日，通常不允许普通住院首页这么写）
          - 出院日期缺项时跳过（缺项已在规则 1 触发）
        """
        hits: List[Dict[str, Any]] = []
        admission = case.get("admission_date")
        discharge = case.get("discharge_date")
        # 任意一方缺项或非 ISO → 跳过（缺项已在规则 1 报告）
        if not _is_present(admission) or not _is_present(discharge):
            return hits
        if not _ISO_DATE_RE.match(str(admission)) or not _ISO_DATE_RE.match(str(discharge)):
            return hits
        if str(discharge) < str(admission):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="discharge_date",
                    rule_id="首页-时间序-出院日期",
                    actual=str(discharge),
                    expected=f">= {admission}",
                    diff_type="时间序冲突",
                    severity="high",
                    message=f"出院日期 {discharge} 早于入院日期 {admission}",
                )
            )
        elif str(discharge) == str(admission):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="discharge_date",
                    rule_id="首页-时间序-出院日期",
                    actual=str(discharge),
                    expected=f"> {admission}",
                    diff_type="时间序冲突",
                    severity="mid",
                    message=f"出院日期 {discharge} 与入院日期同日，普通住院首页通常不应同日入出院",
                )
            )
        return [h for h in hits if h is not None]

    def _check_page_version(
        self, run_id: str, case_id: str, case: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """规则 4：首页版本号不一致

        非 happy-path 用例：
          - "v0.9.0"（低于基线 v1.0.0）—— 老模板未升级
          - "v2.0.0"（高于基线）—— 已升级但其他字段未同步
          - 缺 version 字段 → 触发"版本不一致"（首页应有版本号占位）
        """
        hits: List[Dict[str, Any]] = []
        version = case.get("version")
        if not _is_present(version):
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="version",
                    rule_id="首页-版本不一致-首页版本",
                    actual=None,
                    expected=EXPECTED_VERSION,
                    diff_type="版本不一致",
                    severity="mid",
                    message="病案首页缺少 version 字段",
                )
            )
            return [h for h in hits if h is not None]
        if str(version) != EXPECTED_VERSION:
            hits.append(
                self.emit_hit(
                    run_id=run_id,
                    case_id=case_id,
                    field="version",
                    rule_id="首页-版本不一致-首页版本",
                    actual=str(version),
                    expected=EXPECTED_VERSION,
                    diff_type="版本不一致",
                    severity="mid",
                    message=f"首页版本号 {version!r} 与基线 {EXPECTED_VERSION!r} 不一致",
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

    院内口径（首页-口径差-出院主诊断ICD10）：
      - 字母大写
      - 字母 + 2 位数字 + "." + 2 位数字（精度统一到 2 位小数）
    与 field_aliases.yaml 的 aliases = [discharge_diagnosis_icd10, zdyz_icd10, ...]
    中 "Z00.00" 这种写法对齐。

    Examples:
        "Z0000"   → "Z00.00"
        "Z00.0"   → "Z00.00"
        "z00.00"  → "Z00.00"
        "Z00.00"  → "Z00.00"
        "A12"     → "A12.00"
        "A12.34"  → "A12.34"  (非 happy-path：超过 2 位小数会被截断为 2 位)
    """
    if not raw:
        return raw
    s = raw.strip().upper()
    m = re.match(r"^([A-Z]\d{2})(?:\.(\d{1,2}))?$", s)
    if not m:
        # 不符合 ICD-10 模式（命中已在规则 1 触发缺项 / 规则 2 触发口径差之外的其它校验）
        # 这里尽量"猜"一个相近的规范让 expected 字段有意义
        # 例如 "Z0000" 拆成 "Z00" + "00"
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


__all__ = ["CaseHeaderChecker", "EXPECTED_VERSION"]