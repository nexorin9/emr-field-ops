"""emr_field_ops.sources.local_sample — 本地脱敏样例数据源（测试替身）

从 data/samples/{subsystem}/{case_id}.json 读取样例。
按 spec §4 closure_dimensions：仅当真实 EMR 不可达时使用；
**不**是最终集成方式（spec §4 「测试替身也不得被定义为最终产品边界」）。

样例目录结构（与 T5 一致）：
  data/samples/
  ├── case_header/    # emr_case首页
  ├── consent/        # emr_consent
  ├── order/          # emr_order
  └── nursing/        # emr_nursing
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from .base import EMRFieldSource, EMRSourceError


# subsystem 标识 → 目录名映射（与 T5 样例目录约定一致）
_SUBSYSTEM_DIR: Dict[str, str] = {
    "emr_case首页": "case_header",
    "emr_consent": "consent",
    "emr_order": "order",
    "emr_nursing": "nursing",
}


class LocalSampleSource(EMRFieldSource):
    """本地脱敏样例数据源（仅供开发 / 演示 / 测试）"""

    name = "local"

    def __init__(self, samples_dir: Optional[str | os.PathLike[str]] = None) -> None:
        """Args:
        samples_dir: 样例根目录；默认 <package_root>/../../data/samples（即
            emr-field-ops/data/samples）。可通过环境变量 EMR_SAMPLES_DIR 覆盖。
        """
        if samples_dir is None:
            samples_dir = os.environ.get("EMR_SAMPLES_DIR")
        if samples_dir is None:
            # package_root/emr_field_ops/sources/local_sample.py → ../../data/samples
            package_root = Path(__file__).resolve().parent.parent.parent
            samples_dir = package_root / "data" / "samples"
        self.samples_dir = Path(samples_dir).resolve()

    def _path_for(self, subsystem: str, case_id: str) -> Path:
        if subsystem not in _SUBSYSTEM_DIR:
            raise KeyError(
                f"subsystem 非法：{subsystem!r}（期望 {_SUBSYSTEM_DIR.keys()!r} 之一）"
            )
        sub_dir = _SUBSYSTEM_DIR[subsystem]
        return self.samples_dir / sub_dir / f"{case_id}.json"

    def fetch_case(self, subsystem: str, case_id: str) -> Dict[str, Any]:
        """读 samples/{sub_dir}/{case_id}.json → dict

        Raises:
            FileNotFoundError: 样例缺失（spec 约定：缺失即异常，由调用方决定是否降级）
            EMRSourceError: 文件存在但 JSON 解析失败
        """
        path = self._path_for(subsystem, case_id)
        if not path.exists():
            raise FileNotFoundError(
                f"LocalSampleSource 找不到样例：subsystem={subsystem} case_id={case_id} path={path}"
            )
        try:
            with path.open("r", encoding="utf-8") as fp:
                data = json.load(fp)
        except json.JSONDecodeError as exc:
            raise EMRSourceError(
                f"LocalSampleSource 解析失败：{path}：{exc}"
            ) from exc
        if not isinstance(data, dict):
            raise EMRSourceError(f"LocalSampleSource 样例非 dict：{path}")
        # 注入字段口径，避免下游核对器误判
        data.setdefault("subsystem", subsystem)
        data.setdefault("case_id", case_id)
        return data

    def ping(self) -> Dict[str, Any]:
        """健康检查：样例根目录存在 + 可读 → ok；否则 unreachable。"""
        if not self.samples_dir.exists():
            return {
                "emr_field_source": "unreachable",
                "name": self.name,
                "samples_dir": str(self.samples_dir),
                "reason": "samples_dir 不存在",
            }
        if not self.samples_dir.is_dir():
            return {
                "emr_field_source": "unreachable",
                "name": self.name,
                "samples_dir": str(self.samples_dir),
                "reason": "samples_dir 不是目录",
            }
        try:
            # 至少确认可读
            list(self.samples_dir.iterdir())
        except OSError as exc:
            return {
                "emr_field_source": "error",
                "name": self.name,
                "samples_dir": str(self.samples_dir),
                "reason": f"iterdir 失败：{exc}",
            }
        return {
            "emr_field_source": "ok",
            "name": self.name,
            "samples_dir": str(self.samples_dir),
        }


__all__ = ["LocalSampleSource"]