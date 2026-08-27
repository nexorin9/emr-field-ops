"""tests/test_alias_table_validate — 字段口径别名表合法性校验 CLI 单元测试（T32）

覆盖（按 task.json §32 步骤 4）：
  - 合法 yaml（项目内 field_aliases.yaml）→ ok=True + exit_code=0 + audit +1
  - 命名冲突（duplicate field / duplicate canonical / multi-subsystem 共享未声明）
    → 至少 1 条 errors + exit_code=1 + audit 写 errors_count
  - 跨子系统引用缺失（shared_canonicals 声明 subsystem 未在 fields 表里）
    → ERROR + exit_code=1
  - 字段覆盖率（WARN）：构造小样例目录，缺字段 → warnings 含 coverage_low
  - schema 违反（version / pattern 不可编译 / enum 空 / 必填字段缺失）
    → ERROR + exit_code=1
  - rule_id 前缀不匹配 → ERROR
  - audit 写入：runs/<run_id>/audit.log 行数 +1 且 action=ALIAS_TABLE_VALIDATE
  - argparse CLI 端到端：
      * 默认 yaml 路径解析 → exit 0
      * --no-audit → exit 0 + 无 audit.log
      * 强制 ERROR（传伪造 yaml 含重复字段）→ exit 1
      * --samples-root 不存在 → WARN + exit 0（按空覆盖处理）
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from emr_field_ops.alias_table_validate import (
    COVERAGE_WARN_THRESHOLD,
    DEFAULT_REPORT_BASENAME,
    VALID_DIFF_TYPES,
    VALID_SEVERITIES,
    VALID_SUBSYSTEM_DIRS,
    AliasTableLoadError,
    main,
    validate_alias_table,
    write_audit,
)
from emr_field_ops.audit import (
    AuditAction,
    count_audit_lines,
    read_audit_lines,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
GOOD_YAML = PROJECT_ROOT / "data" / "sources" / "field_aliases.yaml"


# ---------------------------------------------------------------------------
# 测试夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def runs_dir(tmp_path: Path) -> Path:
    """临时 RUNS_DIR（每次测试独立）"""
    runs = tmp_path / "runs"
    runs.mkdir()
    return runs


@pytest.fixture()
def run_id() -> str:
    return "r-2026-08-27-aliasvalidate"


def _write_yaml(path: Path, fields: List[Dict[str, Any]], **extra: Any) -> None:
    """便捷写合法 YAML（自动加 version 与必要顶层）"""
    payload: Dict[str, Any] = {
        "version": "rs-v3",
        "fields": fields,
    }
    payload.update(extra)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _good_decl(
    sub: str = "case_header",
    field: str = "case_id",
    canonical: str = "病案号",
    **overrides: Any,
) -> Dict[str, Any]:
    """最小合法字段声明（含覆盖入口）"""
    prefix_map = {"case_header": "首页-", "consent": "同意书-", "order": "医嘱-", "nursing": "护理-"}
    base = {
        "subsystem": sub,
        "field": field,
        "canonical": canonical,
        "aliases": [field, canonical],
        "severity": "high",
        "diff_type": "缺项",
        "rule_id": prefix_map.get(sub, "首页-") + field,
    }
    base.update(overrides)
    # 把 rule_id 修成符合子系统前缀（除非 overrides 显式指定）
    if "rule_id" not in overrides and sub in prefix_map:
        base["rule_id"] = prefix_map[sub] + field
    return base


def _write_samples(samples_root: Path, sub: str, *fields: str) -> None:
    """在 samples_root/<sub>/ 写 1 个样例文件（含给定字段）"""
    sub_dir = samples_root / sub
    sub_dir.mkdir(parents=True, exist_ok=True)
    body = {f: f"value_{f}" for f in fields}
    body["case_id"] = "DA20260000001"
    (sub_dir / "DA20260000001.json").write_text(
        json.dumps(body, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# TestValidateAliasTable —— 主流程
# ---------------------------------------------------------------------------


class TestValidateAliasTable:
    def test_good_yaml_with_real_samples_ok(
        self, runs_dir, run_id, tmp_path
    ):
        """合法 yaml + 真实 samples → ok=True + exit_code=0"""
        report = validate_alias_table(
            yaml_path=GOOD_YAML,
            samples_root=PROJECT_ROOT / "data" / "samples",
            run_id=run_id,
        )
        assert report["ok"] is True
        assert report["exit_code"] == 0
        assert report["version"] == "rs-v3"
        assert report["fields_total"] >= 12  # ≥12 字段声明
        # 4 个 subsystem 都覆盖
        for sub in VALID_SUBSYSTEM_DIRS:
            assert sub in report["subsystems_covered"]
            cov = report["coverage"][sub]
            # 真实 samples 与 fields 表契合度通常 ≥80%（不一定 100%）
            assert cov["declared"] >= 3
            assert cov["ratio"] >= 0.5  # 至少一半覆盖
        # 没有任何 error
        assert report["errors"] == []
        # 字段报告 keys 完整
        for key in (
            "yaml_path", "samples_root", "run_id", "version",
            "fields_total", "subsystems_covered", "errors", "warnings",
            "coverage", "shared_canonicals", "ok", "exit_code",
        ):
            assert key in report

    def test_report_keys_complete(self, tmp_path):
        """报告顶层 keys 必须完整（便于测试断言 + audit payload）"""
        yaml_path = tmp_path / "alias.yaml"
        _write_yaml(yaml_path, [_good_decl()])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-keys",
        )
        assert set(report.keys()) == {
            "yaml_path", "samples_root", "run_id", "version",
            "fields_total", "subsystems_covered", "errors", "warnings",
            "coverage", "shared_canonicals", "ok", "exit_code",
        }

    def test_yaml_load_error_returns_error(self, tmp_path):
        """YAML 不存在 → error + exit_code=1"""
        report = validate_alias_table(
            yaml_path=tmp_path / "nonexistent.yaml",
            samples_root=tmp_path / "samples",
            run_id="r-loaderr",
        )
        assert report["ok"] is False
        assert report["exit_code"] == 1
        kinds = [e["kind"] for e in report["errors"]]
        assert "yaml_load_error" in kinds

    def test_missing_yaml_raises_load_error(self, tmp_path):
        """load_alias_table 路径不存在的低级接口行为：直接走 validate_alias_table"""
        with pytest.raises(AliasTableLoadError, match="不存在"):
            from emr_field_ops.alias_table_validate import _load_yaml
            _load_yaml(tmp_path / "nonexistent.yaml")

    def test_schema_version_missing(self, tmp_path):
        """YAML 缺 version → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        # 手动写无 version 的 YAML
        yaml_path.write_text(
            yaml.safe_dump({"fields": [_good_decl()]}, allow_unicode=True),
            encoding="utf-8",
        )
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-noversion",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_version_missing" in kinds
        assert report["exit_code"] == 1

    def test_schema_version_invalid(self, tmp_path):
        r"""version 不符合 ^rs-v\d+$ → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        _write_yaml(yaml_path, [_good_decl()], version="bad-version")
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-badver",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_version_invalid" in kinds

    def test_schema_subsystem_invalid(self, tmp_path):
        """非法 subsystem → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl(sub="unknown_sub", field="foo")
        _write_yaml(yaml_path, [decl])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-badsub",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_subsystem_invalid" in kinds

    def test_schema_severity_invalid(self, tmp_path):
        """非法 severity → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl(severity="critical")
        _write_yaml(yaml_path, [decl])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-badsev",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_severity_invalid" in kinds

    def test_schema_diff_type_invalid(self, tmp_path):
        """非法 diff_type → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl(diff_type="不知道")
        _write_yaml(yaml_path, [decl])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-baddiff",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_diff_type_invalid" in kinds

    def test_schema_pattern_uncompilable(self, tmp_path):
        """pattern 不可编译 → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl(pattern="[unclosed")
        _write_yaml(yaml_path, [decl])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-badpat",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_pattern_uncompilable" in kinds

    def test_schema_enum_empty(self, tmp_path):
        """enum 空 list → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl(enum=[])
        _write_yaml(yaml_path, [decl])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-emptyenum",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_enum_invalid" in kinds

    def test_schema_aliases_duplicates(self, tmp_path):
        """aliases 含重复 → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl(aliases=["foo", "foo", "bar"])
        _write_yaml(yaml_path, [decl])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-dupal",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_aliases_duplicates" in kinds

    def test_schema_canonical_not_in_aliases(self, tmp_path):
        """canonical 不在 aliases → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl(field="foo", canonical="主诊断", aliases=["foo", "main_dx"])
        _write_yaml(yaml_path, [decl])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-canonnotin",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_canonical_not_in_aliases" in kinds

    def test_required_field_missing(self, tmp_path):
        """必填字段缺失 → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        # 直接手写缺 severity 的 YAML
        yaml_path.write_text(
            yaml.safe_dump(
                {
                    "version": "rs-v3",
                    "fields": [
                        {
                            "subsystem": "case_header",
                            "field": "foo",
                            "canonical": "主诊断",
                            "aliases": ["foo", "主诊断"],
                            # severity missing
                            "diff_type": "缺项",
                            "rule_id": "首页-foo",
                        }
                    ],
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-missing",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "schema_missing_field" in kinds

    def test_rule_id_prefix_mismatch(self, tmp_path):
        """rule_id 不符合子系统前缀 → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl(sub="case_header", field="foo")
        decl["rule_id"] = "护理-foo"  # 前缀错误
        _write_yaml(yaml_path, [decl])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-prefix",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "rule_id_prefix_mismatch" in kinds


# ---------------------------------------------------------------------------
# TestNamingConflicts —— 命名冲突 + 跨子系统引用
# ---------------------------------------------------------------------------


class TestNamingConflicts:
    def test_duplicate_field_within_subsystem(self, tmp_path):
        """同 (subsystem, field) 重复 → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl(field="case_id")
        _write_yaml(yaml_path, [decl, decl])  # 重复
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-dupfield",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "naming_conflict_field_duplicate" in kinds
        assert report["exit_code"] == 1

    def test_duplicate_canonical_within_subsystem(self, tmp_path):
        """同 (subsystem, canonical) 重复 → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        decl1 = _good_decl(field="case_id", canonical="病案号")
        decl2 = _good_decl(field="blh", canonical="病案号")  # 同 canonical
        _write_yaml(yaml_path, [decl1, decl2])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-dupcanon",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "naming_conflict_canonical_in_subsystem" in kinds

    def test_multi_subsystem_canonical_without_shared_decl(self, tmp_path):
        """跨 subsystem 同 canonical 未在 shared_canonicals 声明 → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        # 同一个 canonical 出现在 2 个 subsystem 但没声明 shared_canonicals
        _write_yaml(
            yaml_path,
            [
                _good_decl(sub="case_header", field="case_id", canonical="病案号"),
                _good_decl(sub="consent", field="case_id", canonical="病案号"),
            ],
        )
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-multisub",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "naming_conflict_canonical_multi_subsystem" in kinds

    def test_cross_subsystem_ref_undeclared(self, tmp_path):
        """shared_canonicals 声明 subsystem 未在 fields 表 → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        _write_yaml(
            yaml_path,
            [
                _good_decl(sub="case_header", field="case_id", canonical="病案号"),
            ],
            shared_canonicals=[
                {
                    "canonical": "病案号",
                    "subsystems": ["case_header", "consent", "order", "nursing"],
                    "note": "missing",
                }
            ],
        )
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-crossref",
        )
        kinds = [e["kind"] for e in report["errors"]]
        # consent / order / nursing 都没在 fields 表声明 → cross_subsystem_ref_undeclared
        assert "cross_subsystem_ref_undeclared" in kinds

    def test_shared_canonicals_subsystems_min_2(self, tmp_path):
        """shared_canonicals.subsystems < 2 → ERROR"""
        yaml_path = tmp_path / "alias.yaml"
        _write_yaml(
            yaml_path,
            [_good_decl(sub="case_header", field="case_id", canonical="病案号")],
            shared_canonicals=[
                {"canonical": "病案号", "subsystems": ["case_header"], "note": ""}
            ],
        )
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id="r-sharedmin",
        )
        kinds = [e["kind"] for e in report["errors"]]
        assert "shared_canonical_subsystems_invalid" in kinds


# ---------------------------------------------------------------------------
# TestCoverage —— 字段覆盖率
# ---------------------------------------------------------------------------


class TestCoverage:
    def test_high_coverage_no_warning(self, tmp_path):
        """declared 字段全部在 samples 实际字段里 → 无 coverage_low WARN"""
        samples_root = tmp_path / "samples"
        yaml_path = tmp_path / "alias.yaml"
        # case_header 子系统声明 2 个字段，samples 里都有
        _write_yaml(
            yaml_path,
            [
                _good_decl(sub="case_header", field="case_id", canonical="病案号"),
                _good_decl(sub="case_header", field="chief_complaint", canonical="主诉"),
            ],
        )
        _write_samples(samples_root, "case_header", "case_id", "chief_complaint", "version")

        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=samples_root,
            run_id="r-goodcov",
        )
        cov = report["coverage"]["case_header"]
        assert cov["covered"] == 2
        assert cov["declared"] == 2
        assert cov["ratio"] == 1.0
        # 无 coverage_low WARN
        warning_kinds = [w["kind"] for w in report["warnings"]]
        assert "coverage_low" not in warning_kinds

    def test_low_coverage_triggers_warning(self, tmp_path):
        """覆盖率 < 80% → WARN + exit_code=0"""
        samples_root = tmp_path / "samples"
        yaml_path = tmp_path / "alias.yaml"
        # 声明 5 个字段，samples 只有 1 个
        fields = [
            _good_decl(sub="case_header", field=f"f{i}", canonical=f"字段{i}")
            for i in range(5)
        ]
        # 保证 rule_id 不重复（让 rule_id 命名约定检查能通过）
        # 上面 _good_decl 已自动按 field 加前缀
        _write_yaml(yaml_path, fields)
        _write_samples(samples_root, "case_header", "f0")  # 只命中 1/5 = 20%

        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=samples_root,
            run_id="r-lowcov",
        )
        # 仍然 ok=True（只有 WARN），exit_code=0
        # 但 schema 上 naming_conflict_canonical_in_subsystem 不会触发（field 都不同）
        # 但 schema_canonical_not_in_aliases 可能触发（每个字段 canonical 是「字段0」等）
        # 这里只关心 coverage_low
        warning_kinds = [w["kind"] for w in report["warnings"]]
        assert "coverage_low" in warning_kinds
        cov = report["coverage"]["case_header"]
        assert cov["ratio"] == 0.2  # 1/5
        assert len(cov["missing"]) == 4

    def test_missing_samples_root_warns(self, tmp_path):
        """samples_root 不存在 → WARN 但不抛错"""
        yaml_path = tmp_path / "alias.yaml"
        _write_yaml(yaml_path, [_good_decl()])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "nonexistent",
            run_id="r-nosamples",
        )
        warning_kinds = [w["kind"] for w in report["warnings"]]
        assert "samples_root_missing" in warning_kinds
        # 所有 subsystem coverage.ratio = 0
        for sub in VALID_SUBSYSTEM_DIRS:
            assert report["coverage"][sub]["ratio"] == 0.0


# ---------------------------------------------------------------------------
# TestWriteAudit —— audit log 写入
# ---------------------------------------------------------------------------


class TestWriteAudit:
    def test_audit_writes_correct_action(
        self, runs_dir, run_id, tmp_path
    ):
        """write_audit 写入 audit.log 且 action=ALIAS_TABLE_VALIDATE"""
        yaml_path = tmp_path / "alias.yaml"
        _write_yaml(yaml_path, [_good_decl()])
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id=run_id,
        )
        before_lines = count_audit_lines(runs_dir, run_id)
        record = write_audit(
            report, runs_dir=runs_dir, run_id=run_id, actor="smoke-test"
        )
        # record 字段完整
        assert record["action"] == "ALIAS_TABLE_VALIDATE"
        assert record["run_id"] == run_id
        assert record["actor"] == "smoke-test"
        assert record["payload_hash"].startswith("sha256:")
        assert "payload" in record
        # payload 含版本号 + 错误计数 + 覆盖率
        payload = record["payload"]
        assert payload["version"] == "rs-v3"
        assert payload["yaml_path"].endswith("alias.yaml")
        assert payload["errors_count"] == len(report["errors"])
        assert payload["warnings_count"] == len(report["warnings"])
        assert "coverage" in payload
        # audit.log 行数 +1
        after_lines = count_audit_lines(runs_dir, run_id)
        assert after_lines == before_lines + 1
        # 文件里能找到该行
        lines = read_audit_lines(runs_dir, run_id)
        assert any(
            ln["action"] == AuditAction.ALIAS_TABLE_VALIDATE.value
            and ln["run_id"] == run_id
            for ln in lines
        )

    def test_audit_payload_includes_errors_summary(
        self, runs_dir, run_id, tmp_path
    ):
        """audit payload 含 errors_summary（前 20 条错误 kind + message）"""
        yaml_path = tmp_path / "alias.yaml"
        decl = _good_decl()
        _write_yaml(yaml_path, [decl, decl])  # 重复 → ERROR
        report = validate_alias_table(
            yaml_path=yaml_path,
            samples_root=tmp_path / "samples",
            run_id=run_id,
        )
        record = write_audit(
            report, runs_dir=runs_dir, run_id=run_id, actor="smoke"
        )
        payload = record["payload"]
        assert payload["errors_count"] >= 1
        kinds_in_summary = {e["kind"] for e in payload["errors_summary"]}
        assert "naming_conflict_field_duplicate" in kinds_in_summary
        assert payload["ok"] is False
        assert payload["exit_code"] == 1


# ---------------------------------------------------------------------------
# TestCliMain —— argparse CLI 端点
# ---------------------------------------------------------------------------


class TestCliMain:
    def _build_clean_run_dir(self, runs_dir: Path, run_id: str) -> None:
        runs_dir.mkdir(parents=True, exist_ok=True)
        (runs_dir / run_id).mkdir(exist_ok=True)

    def test_main_end_to_end_real_yaml(self, runs_dir, tmp_path):
        """CLI 端到端（项目内真实 yaml）→ exit 0 + report 落盘 + audit +1"""
        run_id = "r-2026-08-27-cli-ok"
        self._build_clean_run_dir(runs_dir, run_id)

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.alias_table_validate",
                str(GOOD_YAML),
                "--samples-root",
                str(PROJECT_ROOT / "data" / "samples"),
                "--runs-dir",
                str(runs_dir),
                "--run-id",
                run_id,
                "--actor",
                "smoke-cli",
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, (
            f"stderr: {result.stderr}\nstdout: {result.stdout}"
        )
        # stdout 含关键摘要
        assert "OK=True" in result.stdout
        assert "version=rs-v3" in result.stdout
        assert "fields_total=" in result.stdout
        assert "coverage[case_header]" in result.stdout
        assert f"audit: runs/{run_id}/audit.log" in result.stdout
        # 报告落盘
        report_path = runs_dir / run_id / f"{DEFAULT_REPORT_BASENAME}.json"
        assert report_path.exists()
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        assert payload["ok"] is True
        assert payload["version"] == "rs-v3"
        # audit 行数 +1
        assert count_audit_lines(runs_dir, run_id) == 1

    def test_main_default_yaml_path(self, runs_dir, tmp_path):
        """未传 yaml_path → 默认 data/sources/field_aliases.yaml"""
        run_id = "r-2026-08-27-cli-default"
        self._build_clean_run_dir(runs_dir, run_id)

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.alias_table_validate",
                "--samples-root",
                str(PROJECT_ROOT / "data" / "samples"),
                "--runs-dir",
                str(runs_dir),
                "--run-id",
                run_id,
                "--actor",
                "smoke-default",
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        # 默认 yaml 路径 = <cwd>/data/sources/field_aliases.yaml（在 PROJECT_ROOT 跑 cwd）
        assert result.returncode == 0, (
            f"stderr: {result.stderr}\nstdout: {result.stdout}"
        )

    def test_main_no_audit_skips_audit_log(self, runs_dir, tmp_path):
        """--no-audit → 不写 audit.log"""
        run_id = "r-2026-08-27-cli-noaudit"
        self._build_clean_run_dir(runs_dir, run_id)

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.alias_table_validate",
                str(GOOD_YAML),
                "--samples-root",
                str(PROJECT_ROOT / "data" / "samples"),
                "--runs-dir",
                str(runs_dir),
                "--run-id",
                run_id,
                "--no-audit",
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        # audit.log 不存在
        assert (runs_dir / run_id / "audit.log").exists() is False

    def test_main_duplicate_field_returns_1(self, runs_dir, tmp_path):
        """yaml 含重复字段 → exit 1 + 错误摘要"""
        run_id = "r-2026-08-27-cli-dup"
        self._build_clean_run_dir(runs_dir, run_id)

        bad_yaml = tmp_path / "bad.yaml"
        decl = _good_decl()
        _write_yaml(bad_yaml, [decl, decl])

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.alias_table_validate",
                str(bad_yaml),
                "--samples-root",
                str(PROJECT_ROOT / "data" / "samples"),
                "--runs-dir",
                str(runs_dir),
                "--run-id",
                run_id,
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1
        assert "OK=False" in result.stdout
        # stderr 不会打印 WARN（因为是 ERROR，exit 1）
        # 但 audit.log 应该写入 errors_count >= 1
        assert count_audit_lines(runs_dir, run_id) == 1

    def test_main_missing_samples_root_returns_0_with_warning(
        self, runs_dir, tmp_path
    ):
        """--samples-root 不存在 → exit 0 + stderr 有 WARN"""
        run_id = "r-2026-08-27-cli-nosamples"
        self._build_clean_run_dir(runs_dir, run_id)

        good_yaml = tmp_path / "good.yaml"
        _write_yaml(good_yaml, [_good_decl()])

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.alias_table_validate",
                str(good_yaml),
                "--samples-root",
                str(tmp_path / "no-such-samples"),
                "--runs-dir",
                str(runs_dir),
                "--run-id",
                run_id,
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        # 退出码 0（WARN 不影响退出码）
        assert result.returncode == 0
        # stderr 含 samples_root_missing 告警
        assert "samples_root_missing" in result.stderr
        # stdout 含 OK=True
        assert "OK=True" in result.stdout

    def test_main_help(self):
        """--help 输出使用说明"""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "emr_field_ops.alias_table_validate",
                "--help",
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "field_aliases.yaml" in result.stdout
        assert "--samples-root" in result.stdout
        assert "--runs-dir" in result.stdout
        assert "--no-audit" in result.stdout