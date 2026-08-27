"""emr_field_ops.sources — EMR 字段数据源端口与实现

按端口协议（`EMRFieldSource`）分离"数据来源"与"核对器"：
- `LocalSampleSource`（测试替身）：从 data/samples/{subsystem}/{case_id}.json 读取脱敏样例
- `RestEMRSource`（生产形态规范）：通过 HTTP 只读调 EMR 系统取数（本轮不实连真实端点）

由环境变量 EMR_SOURCE=local|rest 切换；默认 local。
"""

from __future__ import annotations

from .base import EMRFieldSource, EMRSourceError
from .local_sample import LocalSampleSource
from .rest_emr import RestEMRSource

__all__ = [
    "EMRFieldSource",
    "EMRSourceError",
    "LocalSampleSource",
    "RestEMRSource",
]