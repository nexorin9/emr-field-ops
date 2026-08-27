"""emr_field_ops.sources.base — EMR 字段数据源端口协议

按"端口 + 实现"模式（Hexagonal Architecture 简化版）分离：
- 核对器（CheckerFactory / CaseHeaderChecker / ...）只依赖 **EMRFieldSource** 抽象接口；
- 具体实现（LocalSampleSource / RestEMRSource）由 EMR_SOURCE 环境变量选择。

这样：
- 本地开发：用脱敏样例跑通核对器逻辑；
- 真实集成：把 EMR_SOURCE=rest 配上 EMR_HTTP_BASE + EMR_HTTP_TOKEN 即可，无需改核对器。

`ping()` 用于 `/api/env/check`：返回端口是否可达，决定是否允许用户跳过检测。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict


class EMRSourceError(RuntimeError):
    """数据源调用失败（含超时 / 4xx / 5xx / 解析失败）"""


class EMRFieldSource(ABC):
    """EMR 字段数据源端口协议

    任何实现都应：
    - `fetch_case(subsystem, case_id)` 返回与 spec.md §2.2 HitEvent 字段口径兼容的 dict；
    - `ping()` 返回 `{"emr_field_source": "ok" | "unreachable" | "error", ...}`，
      用于 `/api/env/check` 端点的环境门检测（spec §4 closure_dimensions）。
    """

    #: 端口名（便于日志 / 调试）
    name: str = "abstract"

    @abstractmethod
    def fetch_case(self, subsystem: str, case_id: str) -> Dict[str, Any]:
        """按子系统与主键拉取一条病例的字段快照

        Args:
            subsystem: 子系统标识（"emr_case首页" / "emr_consent" / "emr_order" / "emr_nursing"）
            case_id: 主键（病案号等；可由 parse_emr_id 预校验）

        Returns:
            与 spec.md §2.2 一致的病例 dict（至少包含 subsystem / case_id 字段）

        Raises:
            EMRSourceError: 网络 / 协议 / 字段缺失
            FileNotFoundError: 找不到样例文件（local 实现语义）
            KeyError: subsystem 非法（工厂层应先拦截，本层兜底）
        """
        raise NotImplementedError

    @abstractmethod
    def ping(self) -> Dict[str, Any]:
        """健康检查：返回端口可达性 + 诊断字段

        Returns:
            dict: 至少包含 `emr_field_source` 键（"ok" / "unreachable" / "error"）
        """
        raise NotImplementedError


__all__ = ["EMRFieldSource", "EMRSourceError"]