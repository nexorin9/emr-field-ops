"""emr_field_ops.checkers — 核对器包

按子系统（病案首页 / 知情同意 / 医嘱 / 护理）派发核对器，
每个核对器继承 AbstractChecker（base.py），实现 run(case) -> List[HitEvent]。

模块分布：
  - __init__.py（本文件）：包入口，re-export AbstractChecker + 4 个核对器
  - base.py：AbstractChecker 抽象基类（emit_hit / _append_jsonl / _dedup_key）
  - case_header.py：CaseHeaderChecker（T6：缺项 / ICD10 口径差 / 时间序 / 版本不一致）
  - consent.py：ConsentChecker（T15：缺项 / 签字缺失 / 过期）
  - order.py：OrderChecker（T16：时间序 / 签字缺失 / 口径差）
  - nursing.py：NursingChecker（T17：缺项 / 时间序 / 签字缺失）
"""

from __future__ import annotations

from .base import AbstractChecker
from .case_header import CaseHeaderChecker
from .consent import ConsentChecker
from .nursing import NursingChecker
from .order import OrderChecker

__all__ = [
    "AbstractChecker",
    "CaseHeaderChecker",
    "ConsentChecker",
    "OrderChecker",
    "NursingChecker",
]