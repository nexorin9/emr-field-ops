"""emr_field_ops.sources.rest_emr — REST EMR 字段数据源（生产形态规范）

通过 HTTP **只读** 调真实 EMR 系统的字段快照接口。

**本轮不实连真实端点**——只交付：
- HTTP 协议形态规范（GET {base_url}/api/emr/{subsystem}/{case_id}）
- 鉴权头（Authorization: Bearer {token}）
- 超时与错误语义（5s 超时抛 EMRSourceError）
- ping 端口（轻探 GET {base_url}/api/emr/health）

由 EMR_SOURCE=rest 切换；EMR_HTTP_BASE 与 EMR_HTTP_TOKEN 走环境变量，**禁止**硬编码。
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

import httpx

from .base import EMRFieldSource, EMRSourceError


class RestEMRSource(EMRFieldSource):
    """REST EMR 字段数据源（生产形态规范）"""

    name = "rest"

    def __init__(
        self,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        """Args:
        base_url: EMR HTTP 服务根地址（来自 EMR_HTTP_BASE 环境变量）；
        token: 鉴权 token（来自 EMR_HTTP_TOKEN 环境变量）；
        timeout_seconds: 请求超时（默认 5s）。
        """
        self.base_url = (base_url if base_url is not None else os.environ.get("EMR_HTTP_BASE", "")).rstrip("/")
        self.token = token if token is not None else os.environ.get("EMR_HTTP_TOKEN", "")
        self.timeout_seconds = float(
            timeout_seconds if timeout_seconds is not None else os.environ.get("EMR_HTTP_TIMEOUT", "5")
        )
        if not self.base_url:
            raise EMRSourceError(
                "RestEMRSource 未配置 base_url：请设置 EMR_HTTP_BASE 环境变量后再实例化"
            )

    def _url_for(self, subsystem: str, case_id: str) -> str:
        return f"{self.base_url}/api/emr/{subsystem}/{case_id}"

    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def fetch_case(self, subsystem: str, case_id: str) -> Dict[str, Any]:
        """HTTP GET 拉取病例字段快照

        Raises:
            EMRSourceError: 网络 / 超时 / 4xx / 5xx / 非 dict 响应
        """
        url = self._url_for(subsystem, case_id)
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.get(url, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise EMRSourceError(
                f"RestEMRSource 超时（>{self.timeout_seconds}s）：{url}"
            ) from exc
        except httpx.HTTPError as exc:
            raise EMRSourceError(f"RestEMRSource HTTP 错误：{url}：{exc}") from exc

        if resp.status_code == 404:
            raise FileNotFoundError(
                f"RestEMRSource 404：subsystem={subsystem} case_id={case_id}"
            )
        if resp.status_code >= 400:
            raise EMRSourceError(
                f"RestEMRSource HTTP {resp.status_code}：{url}"
            )

        try:
            data = resp.json()
        except ValueError as exc:
            raise EMRSourceError(f"RestEMRSource 解析失败：{url}：{exc}") from exc
        if not isinstance(data, dict):
            raise EMRSourceError(f"RestEMRSource 响应非 dict：{url}")
        # 注入字段口径，避免下游核对器误判
        data.setdefault("subsystem", subsystem)
        data.setdefault("case_id", case_id)
        return data

    def ping(self) -> Dict[str, Any]:
        """轻探 EMR 服务可达性（GET /api/emr/health）"""
        url = f"{self.base_url}/api/emr/health"
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.get(url, headers=self._headers())
            if resp.status_code < 400:
                return {
                    "emr_field_source": "reachable",
                    "name": self.name,
                    "base_url": self.base_url,
                    "http_status": resp.status_code,
                }
            return {
                "emr_field_source": "unreachable",
                "name": self.name,
                "base_url": self.base_url,
                "http_status": resp.status_code,
            }
        except httpx.TimeoutException:
            return {
                "emr_field_source": "unreachable",
                "name": self.name,
                "base_url": self.base_url,
                "reason": "timeout",
            }
        except httpx.HTTPError as exc:
            return {
                "emr_field_source": "unreachable",
                "name": self.name,
                "base_url": self.base_url,
                "reason": str(exc),
            }


__all__ = ["RestEMRSource"]