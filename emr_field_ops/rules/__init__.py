"""emr_field_ops.rules — 规则引擎包（emr-field-ops）

按字段口径差 / 时间序冲突 / 签字缺失 三类划分规则实现：
  - alias_table.py    字段口径别名表加载 + 归一 + 口径差检测（T7）
  - time_sequence.py  确定性时间序区间算法（T18）
  - signature_check.py 签字缺失 + 过期检测（T19）

设计要点（spec §3 ai_role: none）：
  - 所有规则均为确定性算法（正则 / 字典 / 区间比较），不依赖 LLM；
  - 命中事件字段口径与 base.AbstractChecker.emit_hit 对齐；
  - 跨子系统口径别名表共享由 shared_canonicals 守门，跨别名表歧义
    在 normalize_field 中通过 ambiguous_subsystems 标记，便于后续核对器
    决定是否要派发多份命中。

各规则模块可独立 import；测试在 tests/test_alias_table_module.py（T7）、
tests/test_time_sequence.py（T18）、tests/test_signature_check.py（T19）。
"""

from __future__ import annotations

from .alias_table import (
    check_alias_diff,
    load_alias_table,
    normalize_field,
)
from .signature_check import (
    DEFAULT_SIGNATURE_STATUS_VALUES,
    check_signature,
    is_signature_expired,
    is_signature_missing,
)
from .time_sequence import (
    check_chain,
    check_pair,
    parse_ts,
    time_in_range,
)

__all__ = [
    "load_alias_table",
    "normalize_field",
    "check_alias_diff",
    "parse_ts",
    "time_in_range",
    "check_pair",
    "check_chain",
    "is_signature_missing",
    "is_signature_expired",
    "check_signature",
    "DEFAULT_SIGNATURE_STATUS_VALUES",
]
