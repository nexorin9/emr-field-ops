"""生成 4 个子系统的脱敏样例（≥80 条；5 种 diff_type 各 ≥3 条触发）。

仅用于 Phase 4 数据准备；不在产品运行时调用。

样例字段口径与 data/sources/field_aliases.yaml 严格对齐。
所有姓名 / 身份证 / 电话一律占位（<EXAMPLE_NAME> / <EXAMPLE_ID_CARD> / <EXAMPLE_PHONE>）。

每子系统 20 条，分布：
  - 5 happy-path
  - 3 缺项
  - 3 口径差
  - 3 时间序冲突
  - 3 签字缺失
  - 3 其他（case_header: 版本不一致；其他子系统: 替换为 happy-path 变体或额外 缺项）
合计 80 条 ≥ 任务要求。
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEPT = ["呼吸内科", "消化内科", "心血管内科", "神经内科", "内分泌科", "普外科", "骨科", "妇产科", "儿科", "急诊科"]


def _common_case_id(n: int) -> str:
    # 10 位数字；与 id_parser 正则 ^DA\d{10,14}$ 对齐
    return f"DA2026{n:07d}"  # DA + 7位数字 → 总 10 位数字 (含 2026)


def _consent_id(n: int) -> str:
    # ^SQ\d{6,12}$ — 8 位
    return f"SQ2026{n:04d}"


def _admission_id(n: int) -> str:
    # ^ZY\d{8,12}$ — 10 位
    return f"ZY2026{n:06d}"


# ----------------------- 病案首页 -----------------------

def build_case_header_samples() -> list[tuple[str, dict]]:
    samples = []
    base = {
        "department": "呼吸内科",
        "admission_id": _admission_id(1),
        "admission_date": "2026-08-01",
        "discharge_date": "2026-08-15",
        "discharge_diagnosis_icd10": "Z00.00",
        "chief_complaint": "<EXAMPLE_CHIEF_COMPLAINT>",
        "version": "v1.0.0",
        "signature_status": "signed",
        "signed_by": "D100245",
    }

    # 5 happy-path
    for i in range(1, 6):
        cid = _common_case_id(i)
        s = dict(base)
        s["case_id"] = cid
        s["admission_id"] = _admission_id(i)
        s["department"] = DEPT[(i - 1) % len(DEPT)]
        s["admission_date"] = f"2026-08-{i:02d}"
        s["discharge_date"] = f"2026-08-{15 + i:02d}"
        samples.append((cid, s))

    # 3 缺项：出院主诊断缺失 / 主诉缺失 / 入院日期缺失
    for i, missing_field in enumerate(["discharge_diagnosis_icd10", "chief_complaint", "admission_date"], start=6):
        cid = _common_case_id(i)
        s = dict(base)
        s["case_id"] = cid
        s["admission_id"] = _admission_id(i)
        s.pop(missing_field, None)
        samples.append((cid, s))

    # 3 口径差：ICD10 精度不一致 / 主诉别名写错 / 入院日期写成 "2026/08/01"
    for i, (field, bad) in enumerate(
        [
            ("discharge_diagnosis_icd10", "Z0000"),       # 缺小数点
            ("chief_complaint", "主诉: <EXAMPLE_CHIEF_COMPLAINT>"),  # 带前缀
            ("admission_date", "2026/08/01"),              # 斜杠而非连字符
        ],
        start=9,
    ):
        cid = _common_case_id(i)
        s = dict(base)
        s["case_id"] = cid
        s["admission_id"] = _admission_id(i)
        s[field] = bad
        samples.append((cid, s))

    # 3 时间序冲突：出院日期早于入院日期 / 出院日期等于入院日期 / 出院日期远早
    for i, (adm, dch) in enumerate(
        [
            ("2026-08-15", "2026-08-01"),  # 出院 < 入院（反向）
            ("2026-08-01", "2026-08-01"),  # 同日（边界）
            ("2026-08-31", "2026-08-05"),  # 跨度异常
        ],
        start=12,
    ):
        cid = _common_case_id(i)
        s = dict(base)
        s["case_id"] = cid
        s["admission_id"] = _admission_id(i)
        s["admission_date"] = adm
        s["discharge_date"] = dch
        samples.append((cid, s))

    # 3 签字缺失：首页医师未签字 / 签字人为空 / 签字状态缺失
    for i, variant in enumerate(["missing", "unsigned", "absent"], start=15):
        cid = _common_case_id(i)
        s = dict(base)
        s["case_id"] = cid
        s["admission_id"] = _admission_id(i)
        if variant == "missing":
            s["signature_status"] = "missing"
            s["signed_by"] = None
        elif variant == "unsigned":
            s["signature_status"] = "unsigned"
        elif variant == "absent":
            s.pop("signature_status", None)
            s.pop("signed_by", None)
        samples.append((cid, s))

    # 3 版本不一致：版本号回退 / 主版本号变更 / 缺失
    for i, ver in enumerate(["v0.9.0", "v2.0.0", ""], start=18):
        cid = _common_case_id(i)
        s = dict(base)
        s["case_id"] = cid
        s["admission_id"] = _admission_id(i)
        if ver == "":
            s.pop("version", None)
        else:
            s["version"] = ver
        samples.append((cid, s))

    return samples


# ----------------------- 知情同意书 -----------------------

def build_consent_samples() -> list[tuple[str, dict]]:
    samples = []
    base = {
        "case_id": _common_case_id(1),
        "consent_type": "手术知情同意书",
        "signature_status": "signed",
        "signed_at": "2026-08-02T10:30:00",
        "signed_by": "D100245",
        "valid_until": "2026-12-31",
    }

    # 5 happy-path
    for i in range(1, 6):
        cid = _consent_id(i)
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["consent_id"] = cid
        s["consent_type"] = ["手术知情同意书", "麻醉知情同意书", "输血知情同意书", "特殊检查知情同意书", "自费知情同意书"][i - 1]
        samples.append((cid, s))

    # 3 缺项：同意书编号缺失 / 签字时间缺失 / 同意书类型缺失
    for i, missing in enumerate(["consent_id", "signed_at", "consent_type"], start=6):
        cid = _consent_id(i)
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["consent_id"] = cid
        s.pop(missing, None)
        samples.append((cid, s))

    # 3 签字缺失：签字状态缺失 / 签字人为空 / 状态未签
    for i, variant in enumerate(["missing", "no_signer", "unsigned"], start=9):
        cid = _consent_id(i)
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["consent_id"] = cid
        if variant == "missing":
            s["signature_status"] = "missing"
        elif variant == "no_signer":
            s["signed_by"] = None
        elif variant == "unsigned":
            s["signature_status"] = "unsigned"
            s["signed_at"] = None
        samples.append((cid, s))

    # 3 时间序冲突：签字时间晚于有效期 / 签字时间在入院前 / 有效期早于签字日
    for i, (sa, vu) in enumerate(
        [
            ("2027-01-01T10:30:00", "2026-12-31"),  # 签字 > 过期
            ("2026-07-30T08:00:00", "2026-12-31"),  # 签字早于入院
            ("2026-08-02T10:30:00", "2026-08-01"),  # 有效期 < 签字日（无效）
        ],
        start=12,
    ):
        cid = _consent_id(i)
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["consent_id"] = cid
        s["signed_at"] = sa
        s["valid_until"] = vu
        samples.append((cid, s))

    # 3 过期：valid_until 早于巡检当日（2026-08-27）
    for i, vu in enumerate(["2026-08-01", "2026-08-15", "2026-08-25"], start=15):
        cid = _consent_id(i)
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["consent_id"] = cid
        s["valid_until"] = vu
        samples.append((cid, s))

    # 3 口径差：consent_type 别名写错 / 签字时间格式不一致 / signed_by 写成 staff_id
    for i, mutator in enumerate(
        [
            ("consent_type", "手术知情同意"),         # 缺"书"
            ("signed_at", "2026-08-02 10:30:00"),     # 空格分隔而非 T
            ("signed_by", "D100245 医师"),            # 带后缀
        ],
        start=18,
    ):
        cid = _consent_id(i)
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["consent_id"] = cid
        field, val = mutator
        s[field] = val
        samples.append((cid, s))

    return samples


# ----------------------- 医嘱 -----------------------

def build_order_samples() -> list[tuple[str, dict]]:
    samples = []
    base = {
        "case_id": _common_case_id(1),
        "order_time": "2026-08-02T09:00:00",
        "order_items": [
            {"code": "Z00.00", "name": "体检"},
            {"code": "J11.01", "name": "流感"},
        ],
        "order_signature_status": "signed",
        "doctor_id": "D100245",
    }

    # 5 happy-path
    for i in range(1, 6):
        cid = f"O2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["order_id"] = cid
        s["order_time"] = f"2026-08-0{i}T09:00:00"
        s["order_items"] = [{"code": "Z00.00", "name": f"<EXAMPLE_ITEM_{i}>"}]
        samples.append((cid, s))

    # 3 缺项：医嘱编号缺失 / 医嘱时间缺失 / 医嘱项目缺失
    for i, missing in enumerate(["order_id", "order_time", "order_items"], start=6):
        cid = f"O2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["order_id"] = cid
        s.pop(missing, None)
        samples.append((cid, s))

    # 3 时间序冲突：医嘱时间 < 入院时间 / 医嘱时间 > 出院时间 / 医嘱时间未来
    for i, ot in enumerate(
        [
            "2026-07-31T09:00:00",   # 早于入院
            "2026-08-30T09:00:00",   # 晚于出院
            "2027-01-01T09:00:00",   # 未来
        ],
        start=9,
    ):
        cid = f"O2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["order_id"] = cid
        s["order_time"] = ot
        samples.append((cid, s))

    # 3 签字缺失：医嘱签字缺失 / 签字人为空 / 状态未签
    for i, variant in enumerate(["missing", "no_doctor", "unsigned"], start=12):
        cid = f"O2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["order_id"] = cid
        if variant == "missing":
            s["order_signature_status"] = "missing"
        elif variant == "no_doctor":
            s["doctor_id"] = None
        elif variant == "unsigned":
            s["order_signature_status"] = "unsigned"
        samples.append((cid, s))

    # 3 口径差：医嘱项目与诊断 ICD10 不一致 / 项目 name 用别名 / code 精度丢
    for i, mutator in enumerate(
        [
            ("order_items", [{"code": "I10.05", "name": "高血压"}]),  # 病案首页 ICD 是 Z00.00
            ("order_items", [{"code": "Z00.00", "name": "physical exam"}]),  # 英文别名
            ("order_items", [{"code": "Z0000", "name": "体检"}]),  # 精度丢
        ],
        start=15,
    ):
        cid = f"O2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["order_id"] = cid
        field, val = mutator
        s[field] = val
        samples.append((cid, s))

    # 3 混合：跨子系统 case_id 不一致（与首页对照）
    for i in range(18, 21):
        cid = f"O2026{i:06d}"
        s = dict(base)
        s["case_id"] = f"DA2026{i + 100:07d}"  # 故意不一致
        s["order_id"] = cid
        samples.append((cid, s))

    return samples


# ----------------------- 护理 -----------------------

def build_nursing_samples() -> list[tuple[str, dict]]:
    samples = []
    base = {
        "case_id": _common_case_id(1),
        "record_time": "2026-08-02T08:00:00",
        "temperature_value": "36.5",
        "pulse_value": "72",
        "breath_value": "18",
        "nurse_signature_status": "signed",
        "nurse_id": "D100300",
    }

    # 5 happy-path
    for i in range(1, 6):
        cid = f"N2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["record_id"] = cid
        s["record_time"] = f"2026-08-0{i}T08:00:00"
        s["temperature_value"] = f"{36.0 + i * 0.1:.1f}"
        samples.append((cid, s))

    # 3 缺项：体温缺失 / 脉搏缺失 / 记录时间缺失
    for i, missing in enumerate(["temperature_value", "pulse_value", "record_time"], start=6):
        cid = f"N2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["record_id"] = cid
        s.pop(missing, None)
        samples.append((cid, s))

    # 3 时间序冲突：生命体征逆序 / 记录时间在入院前 / 记录时间晚于出院
    for i, mutator in enumerate(
        [
            {"temperature_value": "42.0", "pulse_value": "30"},  # 体温>脉搏（异常序）
            {"record_time": "2026-07-30T08:00:00"},              # 早于入院
            {"record_time": "2026-08-30T08:00:00"},              # 晚于出院
        ],
        start=9,
    ):
        cid = f"N2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["record_id"] = cid
        s.update(mutator)
        samples.append((cid, s))

    # 3 签字缺失：护理签字缺失 / 护士工号缺失 / 状态未签
    for i, variant in enumerate(["missing", "no_nurse", "unsigned"], start=12):
        cid = f"N2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["record_id"] = cid
        if variant == "missing":
            s["nurse_signature_status"] = "missing"
        elif variant == "no_nurse":
            s["nurse_id"] = None
        elif variant == "unsigned":
            s["nurse_signature_status"] = "unsigned"
        samples.append((cid, s))

    # 3 口径差：体温别名 / 脉搏别名 / 体温超合理范围
    for i, mutator in enumerate(
        [
            ("temperature_value", "三十六点五"),       # 中文写法
            ("pulse_value", "七十二"),                  # 中文写法
            ("temperature_value", "99.9"),              # 摄氏超合理上限（37.5）
        ],
        start=15,
    ):
        cid = f"N2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["record_id"] = cid
        field, val = mutator
        s[field] = val
        samples.append((cid, s))

    # 3 happy-path 变体（不同科室 / 不同班次）
    for i in range(18, 21):
        cid = f"N2026{i:06d}"
        s = dict(base)
        s["case_id"] = _common_case_id(i)
        s["record_id"] = cid
        s["department"] = DEPT[(i - 18) % len(DEPT)]
        s["shift"] = ["白班", "夜班", "中班"][i - 18]
        samples.append((cid, s))

    return samples


# ----------------------- 主入口 -----------------------

def main() -> None:
    """所有样例按 case_id（DA 开头）命名，4 个子系统共享同一 case_id 主键。

    spec §4 closure_dimensions：case_id = 唯一主键，跨子系统共享；
    各子系统自有的 consent_id / order_id / record_id 仅在 JSON body 内出现，
    不会用作文件名（LocalSampleSource.fetch_case 以 case_id 为 key）。
    """
    bundles = {
        "case_header": build_case_header_samples(),
        "consent": build_consent_samples(),
        "order": build_order_samples(),
        "nursing": build_nursing_samples(),
    }

    total = 0
    for sub_dir, items in bundles.items():
        out_dir = ROOT / sub_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        for fname, body in items:
            # fname 在不同子系统含义不同：
            #   case_header: case_id (DA…)
            #   consent:     case_id (DA…)（与首页共享）
            #   order:       case_id (DA…)（与首页共享）
            #   nursing:     case_id (DA…)（与首页共享）
            # body 内仍保留 consent_id / order_id / record_id 等子系统自有 ID。
            if sub_dir == "case_header":
                # case_id 即 body["case_id"]
                path = out_dir / f"{body['case_id']}.json"
            else:
                path = out_dir / f"{body['case_id']}.json"
            path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            total += 1
        print(f"[{sub_dir}] wrote {len(items)} samples → {out_dir}")

    print(f"TOTAL: {total} samples")


if __name__ == "__main__":
    main()
