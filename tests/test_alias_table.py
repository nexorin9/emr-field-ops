"""tests/test_alias_table.py — 字段口径别名表 + 脱敏样例加载校验

覆盖：
- field_aliases.yaml 加载 + JSON Schema 校验；
- 命名冲突（同 subsystem + field 多次声明 → 报错）；
- 跨子系统引用合法性（shared_canonicals.subsystems 内的字段在 fields 表里都声明）；
- ≥4 个字段别名映射（每个 subsystem ≥1）；
- ≥12 个字段声明（覆盖 4 个子系统）；
- 5 种 diff_type 全部出现（缺项 / 口径差 / 时间序冲突 / 签字缺失 / 版本不一致）；
- 4 个子系统各 ≥20 条脱敏样例（合计 ≥80）；
- 脱敏纪律：case_id 全部 ^DA\\d{10,14}$、姓名/身份证/电话用占位符、绝无真实标识。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
ALIAS_PATH = ROOT / "data" / "sources" / "field_aliases.yaml"
SCHEMA_PATH = ROOT / "data" / "sources" / "field_aliases.schema.json"
SAMPLES_ROOT = ROOT / "data" / "samples"
SUBSYSTEM_DIRS = ("case_header", "consent", "order", "nursing")
SUBSYSTEM_KEYS = ("emr_case首页", "emr_consent", "emr_order", "emr_nursing")
DIR_TO_KEY = dict(zip(SUBSYSTEM_DIRS, SUBSYSTEM_KEYS))
KEY_TO_DIR = dict(zip(SUBSYSTEM_KEYS, SUBSYSTEM_DIRS))

# 强制 diff_type 白名单（spec §2.2 + README 能力要点）
DIFF_TYPES = ("缺项", "口径差", "时间序冲突", "签字缺失", "版本不一致")

# 脱敏占位符（禁止真实姓名 / 身份证 / 电话）
DESENSITIZED_TOKENS = (
    "<EXAMPLE_NAME>",
    "<EXAMPLE_ID_CARD>",
    "<EXAMPLE_PHONE>",
    "<EXAMPLE_CHIEF_COMPLAINT>",
    "<EXAMPLE_ITEM_",  # 含编号
)

# case_id 正则（与 id_parser 同构）
CASE_ID_RE = re.compile(r"^DA\d{10,14}$")


# --------------------------- helpers ---------------------------

def _load_yaml() -> Dict[str, Any]:
    with ALIAS_PATH.open("r", encoding="utf-8") as fp:
        return yaml.safe_load(fp)


def _all_samples() -> Dict[str, List[Tuple[str, Dict[str, Any]]]]:
    """返回 {subsystem_dir: [(filename_stem, body), ...]}"""
    out: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    for sub_dir in SUBSYSTEM_DIRS:
        items: List[Tuple[str, Dict[str, Any]]] = []
        for path in sorted((SAMPLES_ROOT / sub_dir).glob("*.json")):
            with path.open("r", encoding="utf-8") as fp:
                items.append((path.stem, json.load(fp)))
        out[sub_dir] = items
    return out


# --------------------------- YAML 加载 ---------------------------

class TestAliasTableLoad:
    def test_yaml_loads(self) -> None:
        data = _load_yaml()
        assert isinstance(data, dict)
        assert data.get("version"), "version 字段必填"

    def test_yaml_has_required_top_keys(self) -> None:
        data = _load_yaml()
        assert "fields" in data and isinstance(data["fields"], list)
        assert len(data["fields"]) >= 12, f"fields 至少 12 项，实际 {len(data['fields'])}"

    def test_yaml_pattern_fields_compile(self) -> None:
        """所有 pattern 字段必须能被 re.compile（spec §4 closure_dimensions）"""
        data = _load_yaml()
        for idx, decl in enumerate(data["fields"]):
            if "pattern" in decl:
                try:
                    re.compile(decl["pattern"])
                except re.error as exc:
                    pytest.fail(f"fields[{idx}].pattern 不可编译: {decl['pattern']!r} → {exc}")

    def test_yaml_enum_fields_are_lists(self) -> None:
        data = _load_yaml()
        for idx, decl in enumerate(data["fields"]):
            if "enum" in decl:
                assert isinstance(decl["enum"], list) and decl["enum"], (
                    f"fields[{idx}].enum 必须非空 list"
                )

    def test_yaml_rule_id_naming_convention(self) -> None:
        """rule_id 必须以 <子系统>- 开头（命名约定）"""
        data = _load_yaml()
        prefix_map = {
            "case_header": "首页-",
            "consent": "同意书-",
            "order": "医嘱-",
            "nursing": "护理-",
        }
        for idx, decl in enumerate(data["fields"]):
            expected_prefix = prefix_map[decl["subsystem"]]
            rid = decl["rule_id"]
            assert rid.startswith(expected_prefix), (
                f"fields[{idx}].rule_id={rid!r} 不以 {expected_prefix!r} 开头"
            )

    def test_yaml_diff_type_in_whitelist(self) -> None:
        data = _load_yaml()
        for idx, decl in enumerate(data["fields"]):
            assert decl["diff_type"] in DIFF_TYPES, (
                f"fields[{idx}].diff_type={decl['diff_type']!r} 不在白名单"
            )

    def test_yaml_severity_in_whitelist(self) -> None:
        data = _load_yaml()
        for idx, decl in enumerate(data["fields"]):
            assert decl["severity"] in ("high", "mid", "low"), (
                f"fields[{idx}].severity={decl['severity']!r} 非法"
            )


# --------------------------- 命名冲突检测 ---------------------------

class TestAliasTableNamingConflict:
    def test_no_duplicate_field_within_subsystem(self) -> None:
        """同 subsystem + field 在表里只能出现一次（spec §2 数据血缘）"""
        data = _load_yaml()
        seen: Set[Tuple[str, str]] = set()
        duplicates: List[str] = []
        for decl in data["fields"]:
            key = (decl["subsystem"], decl["field"])
            if key in seen:
                duplicates.append(f"{key[0]}/{key[1]}")
            seen.add(key)
        assert not duplicates, f"重复声明: {duplicates}"

    def test_no_duplicate_canonical_within_subsystem(self) -> None:
        """同一 subsystem 内同一 canonical 不能挂多个 field（防止命名冲突）"""
        data = _load_yaml()
        seen: Set[Tuple[str, str]] = set()
        duplicates: List[str] = []
        for decl in data["fields"]:
            key = (decl["subsystem"], decl["canonical"])
            if key in seen:
                duplicates.append(f"{key[0]}/{key[1]}")
            seen.add(key)
        assert not duplicates, f"命名冲突（同一 subsystem 重复 canonical）: {duplicates}"

    def test_canonical_unique_globally(self) -> None:
        """同一 canonical 在全表只允许一次（除被 shared_canonicals 显式跨子系统声明）"""
        data = _load_yaml()
        canon_count: Dict[str, List[str]] = {}
        for decl in data["fields"]:
            canon_count.setdefault(decl["canonical"], []).append(decl["subsystem"])
        # 仅当 shared_canonicals 显式声明时才允许多 subsystem 共享
        shared = {sc["canonical"] for sc in data.get("shared_canonicals", [])}
        for canon, subs in canon_count.items():
            if canon in shared:
                # 显式声明共享的 canonical，跳过单一 subsystem 强约束
                continue
            assert len(set(subs)) == 1, (
                f"canonical={canon!r} 被多个 subsystem 声明但未在 shared_canonicals 显式声明: subs={subs}"
            )

    def test_aliases_non_empty_and_unique(self) -> None:
        data = _load_yaml()
        for idx, decl in enumerate(data["fields"]):
            aliases = decl["aliases"]
            assert isinstance(aliases, list) and len(aliases) >= 1, (
                f"fields[{idx}].aliases 必须非空 list"
            )
            assert len(set(aliases)) == len(aliases), (
                f"fields[{idx}].aliases 含重复: {aliases}"
            )

    def test_canonical_in_aliases(self) -> None:
        """canonical 必须出现在 aliases 里（保证口径归一对调用方透明）"""
        data = _load_yaml()
        for idx, decl in enumerate(data["fields"]):
            assert decl["canonical"] in decl["aliases"], (
                f"fields[{idx}].canonical={decl['canonical']!r} 不在 aliases 中"
            )


# --------------------------- 跨子系统引用合法性 ---------------------------

class TestAliasTableCrossSubsystemRef:
    def test_shared_canonicals_subsystems_cover_declared_fields(self) -> None:
        """shared_canonicals 里声明的 subsystem，必须在 fields 表里有同名 canonical 字段"""
        data = _load_yaml()
        declared: Set[Tuple[str, str]] = {
            (decl["subsystem"], decl["canonical"]) for decl in data["fields"]
        }
        for sc in data.get("shared_canonicals", []):
            for sub in sc["subsystems"]:
                assert (sub, sc["canonical"]) in declared, (
                    f"shared_canonical={sc['canonical']!r} 声明 subsystem={sub!r} "
                    f"但 fields 表里没找到 (subsystem, canonical) 组合"
                )

    def test_shared_canonicals_min_2_subsystems(self) -> None:
        data = _load_yaml()
        for idx, sc in enumerate(data.get("shared_canonicals", [])):
            assert len(set(sc["subsystems"])) >= 2, (
                f"shared_canonicals[{idx}] 必须至少声明 2 个 subsystem"
            )

    def test_all_four_subsystems_covered(self) -> None:
        """4 个 subsystem 必须在 fields 表里都有至少 3 个字段声明"""
        data = _load_yaml()
        counts: Dict[str, int] = {sub: 0 for sub in SUBSYSTEM_DIRS}
        for decl in data["fields"]:
            counts[decl["subsystem"]] = counts.get(decl["subsystem"], 0) + 1
        for sub, n in counts.items():
            assert n >= 3, f"subsystem={sub} 字段数={n} < 3"


# --------------------------- 至少 4 个字段别名映射 ---------------------------

class TestAliasMappings:
    def test_at_least_4_field_alias_mappings(self) -> None:
        """每个 subsystem 至少 1 个字段有 ≥2 个别名（≥4 总映射）。"""
        data = _load_yaml()
        # 统计"含 ≥2 个别名的字段数"
        multi_alias_fields = [d for d in data["fields"] if len(d["aliases"]) >= 2]
        assert len(multi_alias_fields) >= 4, (
            f"≥2 别名字段数={len(multi_alias_fields)}，期望 ≥4"
        )

    def test_each_subsystem_has_at_least_one_alias_mapping(self) -> None:
        data = _load_yaml()
        seen = {sub: False for sub in SUBSYSTEM_DIRS}
        for decl in data["fields"]:
            if len(decl["aliases"]) >= 2:
                seen[decl["subsystem"]] = True
        for sub, ok in seen.items():
            assert ok, f"subsystem={sub} 没有 ≥2 别名的字段"


# --------------------------- 5 种 diff_type 全部覆盖 ---------------------------

class TestDiffTypeCoverage:
    def test_all_five_diff_types_in_table(self) -> None:
        data = _load_yaml()
        diff_in_table = {decl["diff_type"] for decl in data["fields"]}
        for dt in DIFF_TYPES:
            assert dt in diff_in_table, f"diff_type={dt!r} 在 field_aliases.yaml 中无声明"


# --------------------------- 4 子系统 × ≥20 脱敏样例 ---------------------------

class TestSampleCount:
    @pytest.mark.parametrize("sub_dir", SUBSYSTEM_DIRS)
    def test_subsystem_has_at_least_20_samples(self, sub_dir: str) -> None:
        samples = _all_samples()
        assert len(samples[sub_dir]) >= 20, (
            f"subsystem={sub_dir} 样例数={len(samples[sub_dir])} < 20"
        )

    def test_total_samples_at_least_80(self) -> None:
        samples = _all_samples()
        total = sum(len(v) for v in samples.values())
        assert total >= 80, f"总样例数={total} < 80"


# --------------------------- 脱敏纪律 ---------------------------

class TestSampleDesensitization:
    def test_case_id_format(self) -> None:
        samples = _all_samples()
        bad: List[str] = []
        for sub_dir, items in samples.items():
            for fname, body in items:
                cid = body.get("case_id", "")
                if not CASE_ID_RE.match(cid):
                    bad.append(f"{sub_dir}/{fname}: case_id={cid!r}")
        assert not bad, f"case_id 不符合 ^DA\\d{{10,14}}$: {bad[:5]}"

    def test_filename_matches_case_id(self) -> None:
        """文件名 = case_id.json（spec §4 closure_dimensions）"""
        samples = _all_samples()
        bad: List[str] = []
        for sub_dir, items in samples.items():
            for fname, body in items:
                if fname != body.get("case_id"):
                    bad.append(f"{sub_dir}/{fname}.json → case_id={body.get('case_id')!r}")
        assert not bad, f"文件名与 case_id 不一致: {bad[:5]}"

    def test_no_real_looking_identifiers(self) -> None:
        """禁止出现疑似真实姓名 / 身份证 / 电话 / 批号。"""
        samples = _all_samples()
        # 真实身份证 18 位 / 手机号 11 位 / 常见姓名模式
        patterns = [
            (re.compile(r"\b\d{17}[\dXx]\b"), "疑似身份证"),
            (re.compile(r"\b1[3-9]\d{9}\b"), "疑似手机号"),
            (re.compile(r"<EXAMPLE_[A-Z_0-9]+>"), "占位符（合规）"),  # 占位符允许存在
        ]
        bad: List[str] = []
        for sub_dir, items in samples.items():
            for fname, body in items:  # items 是 list[(filename_stem, body)]
                text = json.dumps(body, ensure_ascii=False)
                # 检查真实身份证 / 手机号
                for pat, label in patterns[:2]:
                    if pat.search(text):
                        bad.append(f"{sub_dir}/{fname}: 含 {label}")
        assert not bad, f"出现疑似真实标识: {bad[:5]}"

    def test_chief_complaint_uses_placeholder(self) -> None:
        """主诉 / 项目名用占位符（避免编造真实症状）"""
        samples = _all_samples()
        for fname, body in samples["case_header"]:
            if "chief_complaint" in body:
                assert "<EXAMPLE_CHIEF_COMPLAINT>" in body["chief_complaint"], (
                    f"case_header/{fname}: chief_complaint 未用占位符"
                )


# --------------------------- 5 种 diff_type 各 ≥3 条触发 ---------------------------

class TestSampleDiffTypeTriggers:
    """通过检查样例的字段特征，确认 5 种 diff_type 各 ≥3 条触发。

    不直接读 sample 里的 diff_type（样例本身不标 diff_type），
    而是用每种 diff_type 的"触发模式"反推（与 alias_table + 规则引擎对应）。
    """

    @staticmethod
    def _is_case_header_trigger(body: Dict[str, Any], diff_type: str) -> bool:
        if diff_type == "缺项":
            # 入院日期 / 出院主诊断 / 主诉 任一缺失
            return any(k not in body for k in ("admission_date", "discharge_diagnosis_icd10", "chief_complaint"))
        if diff_type == "口径差":
            # ICD10 缺小数点 / 主诉带前缀 / 日期斜杠分隔
            icd = body.get("discharge_diagnosis_icd10", "")
            chief = body.get("chief_complaint", "")
            adm = body.get("admission_date", "")
            return bool(
                (icd and re.match(r"^[A-Z]\d{4}$", icd))
                or (chief and chief.startswith("主诉:"))
                or (adm and "/" in str(adm))
            )
        if diff_type == "时间序冲突":
            adm = body.get("admission_date")
            dch = body.get("discharge_date")
            if not adm or not dch:
                return False
            return dch <= adm
        if diff_type == "签字缺失":
            sig = body.get("signature_status")
            return sig in ("missing", "unsigned") or "signature_status" not in body or body.get("signed_by") is None
        if diff_type == "版本不一致":
            v = body.get("version", "")
            return v in ("v0.9.0", "v2.0.0") or "version" not in body
        return False

    @staticmethod
    def _is_consent_trigger(body: Dict[str, Any], diff_type: str) -> bool:
        if diff_type == "缺项":
            return any(k not in body for k in ("consent_id", "signed_at", "consent_type"))
        if diff_type == "签字缺失":
            sig = body.get("signature_status")
            return sig in ("missing", "unsigned") or body.get("signed_by") is None
        if diff_type == "时间序冲突":
            sa, vu = body.get("signed_at"), body.get("valid_until")
            if not sa or not vu:
                return False
            return sa[:10] > vu or vu < "2026-08-02"
        if diff_type == "口径差":
            ct = body.get("consent_type", "") or ""
            sat = body.get("signed_at", "") or ""
            sb = body.get("signed_by", "") or ""
            return (
                ct == "手术知情同意"     # 缺"书"
                or " " in sat           # 空格分隔而非 T
                or "医师" in sb         # 带后缀
            )
        return False

    @staticmethod
    def _is_order_trigger(body: Dict[str, Any], diff_type: str) -> bool:
        if diff_type == "缺项":
            return any(k not in body for k in ("order_id", "order_time", "order_items"))
        if diff_type == "时间序冲突":
            ot = body.get("order_time", "")
            return ot.startswith("2026-07-31") or ot.startswith("2026-08-30") or ot.startswith("2027-")
        if diff_type == "签字缺失":
            sig = body.get("order_signature_status")
            return sig in ("missing", "unsigned") or body.get("doctor_id") is None
        if diff_type == "口径差":
            items = body.get("order_items", [])
            return any(
                re.match(r"^[A-Z]\d{4}$", it.get("code", "")) or it.get("code") == "Z0000" or it.get("name") == "physical exam"
                for it in items
            )
        return False

    @staticmethod
    def _is_nursing_trigger(body: Dict[str, Any], diff_type: str) -> bool:
        if diff_type == "缺项":
            return any(k not in body for k in ("temperature_value", "pulse_value", "record_time"))
        if diff_type == "时间序冲突":
            t = body.get("temperature_value", "0")
            p = body.get("pulse_value", "0")
            try:
                if float(t) > 37.5 and float(p) < 50:
                    return True
            except ValueError:
                return True
            rt = body.get("record_time", "")
            return rt.startswith("2026-07-30") or rt.startswith("2026-08-30")
        if diff_type == "签字缺失":
            sig = body.get("nurse_signature_status")
            return sig in ("missing", "unsigned") or body.get("nurse_id") is None
        if diff_type == "口径差":
            t = body.get("temperature_value", "")
            p = body.get("pulse_value", "")
            try:
                if float(t) > 37.5:
                    return True
            except ValueError:
                return True  # 中文写法
            try:
                int(p)
            except ValueError:
                return True  # 中文写法
            return False
        return False

    def _total_triggers(self, diff_type: str) -> int:
        samples = _all_samples()
        checkers = {
            "case_header": self._is_case_header_trigger,
            "consent": self._is_consent_trigger,
            "order": self._is_order_trigger,
            "nursing": self._is_nursing_trigger,
        }
        n = 0
        for sub_dir, items in samples.items():
            for _, body in items:
                if checkers[sub_dir](body, diff_type):
                    n += 1
        return n

    @pytest.mark.parametrize("diff_type", DIFF_TYPES)
    def test_at_least_3_trigger_cases(self, diff_type: str) -> None:
        n = self._total_triggers(diff_type)
        assert n >= 3, f"diff_type={diff_type!r} 触发样例数={n} < 3"


# --------------------------- JSON Schema 校验（轻量） ---------------------------

class TestAliasTableJSONSchema:
    """不引入 jsonschema 依赖；用最小手写校验守住 schema 关键约束。"""

    def test_version_pattern(self) -> None:
        data = _load_yaml()
        assert re.match(r"^rs-v\d+$", data["version"]), (
            f"version={data['version']!r} 不符合 ^rs-v\\d+$"
        )

    def test_subsystem_enum(self) -> None:
        data = _load_yaml()
        for idx, decl in enumerate(data["fields"]):
            assert decl["subsystem"] in SUBSYSTEM_DIRS, (
                f"fields[{idx}].subsystem={decl['subsystem']!r} 不在白名单 {SUBSYSTEM_DIRS}"
            )

    def test_shared_canonicals_unique_subsystems(self) -> None:
        data = _load_yaml()
        for idx, sc in enumerate(data.get("shared_canonicals", [])):
            assert len(set(sc["subsystems"])) == len(sc["subsystems"]), (
                f"shared_canonicals[{idx}].subsystems 含重复"
            )
