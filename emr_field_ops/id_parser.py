"""emr_field_ops.id_parser — EMR ID 解析（Python 侧）

与 webui/src/lib/emrIdParser.ts 严格同构：
- case_id      ^DA\\d{10,14}$    病案号
- admission_id ^ZY\\d{8,12}$     住院号
- consent_id   ^SQ\\d{6,12}$     同意书号
- staff_id     ^D\\d{4,8}$       工号

变更规则时**必须**同步 TypeScript 实现。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List


# ID 类型常量（与前端 EmrIdType 字符串值一致，便于跨语言日志对齐）
ID_TYPE_CASE_ID = "case_id"
ID_TYPE_ADMISSION_ID = "admission_id"
ID_TYPE_CONSENT_ID = "consent_id"
ID_TYPE_STAFF_ID = "staff_id"
ID_TYPE_UNKNOWN = "unknown"


@dataclass(frozen=True)
class ParsedEmrId:
    """解析结果（与前端 ParsedEmrId 同构）

    Attributes:
        type: 类型标识（case_id / admission_id / consent_id / staff_id / unknown）
        id: 去除前后空白后的字符串
        is_valid: 是否符合正则
        raw: 原始输入
    """

    type: str
    id: str
    is_valid: bool
    raw: str


# 规则：按"特异性高→低"排序，确保同字符串能匹配多种类型时取第一条
_PATTERN_TABLE: List[tuple[str, re.Pattern[str]]] = [
    (ID_TYPE_CASE_ID, re.compile(r"^DA\d{10,14}$")),
    (ID_TYPE_ADMISSION_ID, re.compile(r"^ZY\d{8,12}$")),
    (ID_TYPE_CONSENT_ID, re.compile(r"^SQ\d{6,12}$")),
    (ID_TYPE_STAFF_ID, re.compile(r"^D\d{4,8}$")),
]


def parse_emr_id(raw: str) -> ParsedEmrId:
    """解析单个 EMR ID（与前端 parseEmrId 同构）

    Args:
        raw: 原始字符串（自动 trim）

    Returns:
        ParsedEmrId（type / id / is_valid / raw）

    Examples:
        >>> parse_emr_id("DA1234567890")
        ParsedEmrId(type='case_id', id='DA1234567890', is_valid=True, raw='DA1234567890')
        >>> parse_emr_id("abc")
        ParsedEmrId(type='unknown', id='abc', is_valid=False, raw='abc')
        >>> parse_emr_id("")
        ParsedEmrId(type='unknown', id='', is_valid=False, raw='')
    """
    # 容错：None / 非字符串
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raw = str(raw)
    trimmed = raw.strip()
    if not trimmed:
        return ParsedEmrId(type=ID_TYPE_UNKNOWN, id="", is_valid=False, raw=raw)
    for id_type, pattern in _PATTERN_TABLE:
        if pattern.match(trimmed):
            return ParsedEmrId(type=id_type, id=trimmed, is_valid=True, raw=raw)
    return ParsedEmrId(type=ID_TYPE_UNKNOWN, id=trimmed, is_valid=False, raw=raw)


def parse_emr_ids(raw: str) -> List[ParsedEmrId]:
    """批量解析：按空白 / 换行 / 逗号 / 分号拆分；空项跳过。

    Args:
        raw: 多 ID 拼接字符串

    Returns:
        List[ParsedEmrId]
    """
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raw = str(raw)
    items = [s.strip() for s in re.split(r"[\s,;]+", raw)]
    items = [s for s in items if s]
    return [parse_emr_id(s) for s in items]


__all__ = [
    "ParsedEmrId",
    "parse_emr_id",
    "parse_emr_ids",
    "ID_TYPE_CASE_ID",
    "ID_TYPE_ADMISSION_ID",
    "ID_TYPE_CONSENT_ID",
    "ID_TYPE_STAFF_ID",
    "ID_TYPE_UNKNOWN",
]