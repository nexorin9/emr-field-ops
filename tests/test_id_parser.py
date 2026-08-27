"""tests/test_id_parser.py — emr_field_ops.id_parser 单元测试

覆盖：
- 4 种合法类型各 ≥1 例
- 不合法 + 空字符串 + None + 非字符串容错
- 批量解析（空白 / 换行 / 逗号 / 分号拆分）
- 字符串前后空白自动 trim
- 同字符串多类型（无重叠，回归）
"""

from __future__ import annotations

import pytest

from emr_field_ops.id_parser import (
    ID_TYPE_ADMISSION_ID,
    ID_TYPE_CASE_ID,
    ID_TYPE_CONSENT_ID,
    ID_TYPE_STAFF_ID,
    ID_TYPE_UNKNOWN,
    ParsedEmrId,
    parse_emr_id,
    parse_emr_ids,
)


class TestParseEmrIdHappyPath:
    def test_case_id_valid(self) -> None:
        r = parse_emr_id("DA1234567890")
        assert r.type == ID_TYPE_CASE_ID
        assert r.id == "DA1234567890"
        assert r.is_valid is True
        assert r.raw == "DA1234567890"
        assert isinstance(r, ParsedEmrId)

    def test_admission_id_valid(self) -> None:
        r = parse_emr_id("ZY12345678")
        assert r.type == ID_TYPE_ADMISSION_ID
        assert r.is_valid is True

    def test_consent_id_valid(self) -> None:
        r = parse_emr_id("SQ123456")
        assert r.type == ID_TYPE_CONSENT_ID
        assert r.is_valid is True

    def test_staff_id_valid(self) -> None:
        r = parse_emr_id("D1234")
        assert r.type == ID_TYPE_STAFF_ID
        assert r.is_valid is True


class TestParseEmrIdEdgeCases:
    def test_empty_string(self) -> None:
        r = parse_emr_id("")
        assert r.type == ID_TYPE_UNKNOWN
        assert r.id == ""
        assert r.is_valid is False

    def test_none_returns_unknown(self) -> None:
        r = parse_emr_id(None)  # type: ignore[arg-type]
        assert r.type == ID_TYPE_UNKNOWN
        assert r.is_valid is False

    def test_non_string_coerced(self) -> None:
        r = parse_emr_id(12345)  # type: ignore[arg-type]
        # 非字符串会被 str() 转换，但 12345 不符合任何正则 → unknown
        assert r.type == ID_TYPE_UNKNOWN
        assert r.is_valid is False

    def test_trim_whitespace(self) -> None:
        r = parse_emr_id("  DA1234567890  ")
        assert r.type == ID_TYPE_CASE_ID
        assert r.id == "DA1234567890"
        assert r.is_valid is True
        # raw 保留原样（含前后空白），便于审计
        assert r.raw == "  DA1234567890  "

    def test_invalid_lowercase(self) -> None:
        r = parse_emr_id("da1234567890")
        assert r.type == ID_TYPE_UNKNOWN
        assert r.is_valid is False
        assert r.id == "da1234567890"

    def test_invalid_too_short(self) -> None:
        r = parse_emr_id("DA123")
        assert r.type == ID_TYPE_UNKNOWN
        assert r.is_valid is False

    def test_invalid_too_long(self) -> None:
        r = parse_emr_id("DA" + "9" * 20)
        assert r.type == ID_TYPE_UNKNOWN
        assert r.is_valid is False

    def test_invalid_plain_text(self) -> None:
        r = parse_emr_id("abc")
        assert r.type == ID_TYPE_UNKNOWN
        assert r.is_valid is False
        assert r.id == "abc"


class TestParseEmrIdsBatch:
    def test_whitespace_separator(self) -> None:
        results = parse_emr_ids("DA1234567890 ZY12345678 SQ123456 D1234")
        assert len(results) == 4
        assert [r.type for r in results] == [
            ID_TYPE_CASE_ID,
            ID_TYPE_ADMISSION_ID,
            ID_TYPE_CONSENT_ID,
            ID_TYPE_STAFF_ID,
        ]
        assert all(r.is_valid for r in results)

    def test_newline_separator(self) -> None:
        results = parse_emr_ids("DA1234567890\nZY12345678\nSQ123456")
        assert len(results) == 3
        assert all(r.is_valid for r in results)

    def test_comma_separator(self) -> None:
        results = parse_emr_ids("DA1234567890,ZY12345678,SQ123456,D1234")
        assert len(results) == 4

    def test_semicolon_separator(self) -> None:
        results = parse_emr_ids("DA1234567890;ZY12345678")
        assert len(results) == 2

    def test_mixed_separators(self) -> None:
        results = parse_emr_ids("DA1234567890, ZY12345678;\nSQ123456")
        assert len(results) == 3

    def test_empty_entries_skipped(self) -> None:
        results = parse_emr_ids("DA1234567890,,, ZY12345678")
        assert len(results) == 2

    def test_empty_string(self) -> None:
        assert parse_emr_ids("") == []

    def test_none_input(self) -> None:
        assert parse_emr_ids(None) == []  # type: ignore[arg-type]

    def test_only_separators(self) -> None:
        assert parse_emr_ids(" ,;\n  ") == []

    def test_mixed_valid_invalid(self) -> None:
        results = parse_emr_ids("DA1234567890,abc,ZY12345678,xyz")
        assert len(results) == 4
        assert results[0].is_valid is True
        assert results[1].is_valid is False
        assert results[2].is_valid is True
        assert results[3].is_valid is False


class TestParseEmrIdParity:
    """回归：与前端 emrIdParser.ts 行为一致的关键场景"""

    def test_da_prefix_is_case_id_not_staff(self) -> None:
        # DA1234567890 应该匹配 case_id（特异性更高），不被识别为 staff_id
        r = parse_emr_id("DA1234567890")
        assert r.type == ID_TYPE_CASE_ID

    def test_bare_digits_unknown(self) -> None:
        r = parse_emr_id("1234567890")
        assert r.type == ID_TYPE_UNKNOWN
        assert r.is_valid is False

    def test_unicode_unknown(self) -> None:
        r = parse_emr_id("病案123")
        assert r.type == ID_TYPE_UNKNOWN
        assert r.is_valid is False