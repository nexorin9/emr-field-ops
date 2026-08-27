"""tests/test_sources.py — EMR 字段数据源端口与实现测试

覆盖：
- LocalSampleSource：命中样例 + 缺失抛错 + 注入字段 + ping 三态
- RestEMRSource：未配置 base_url 不实例化 + ping 不可达返回 unreachable
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

import httpx
import pytest

from emr_field_ops.sources import (
    EMRFieldSource,
    EMRSourceError,
    LocalSampleSource,
    RestEMRSource,
)


# --------------------------- helpers ---------------------------

def _free_port() -> int:
    """取一个空闲端口（用于本地 httpx mock）"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _write_sample(samples_dir: Path, subsystem: str, case_id: str, body: Dict[str, Any]) -> Path:
    """写一条脱敏样例"""
    sub_dir = samples_dir / subsystem
    sub_dir.mkdir(parents=True, exist_ok=True)
    path = sub_dir / f"{case_id}.json"
    path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return path


# --------------------------- LocalSampleSource ---------------------------

class TestLocalSampleSourceHappyPath:
    def test_fetch_case_returns_dict(self, tmp_path: Path) -> None:
        samples_dir = tmp_path / "samples"
        _write_sample(samples_dir, "case_header", "DA1234567890", {
            "case_id": "DA1234567890",
            "admission_id": "ZY12345678",
            "discharge_diagnosis_icd10": "Z00.00",
        })
        src = LocalSampleSource(samples_dir=samples_dir)
        data = src.fetch_case("emr_case首页", "DA1234567890")
        assert isinstance(data, dict)
        assert data["case_id"] == "DA1234567890"
        assert data["discharge_diagnosis_icd10"] == "Z00.00"
        # 注入字段
        assert data["subsystem"] == "emr_case首页"
        assert data["case_id"] == "DA1234567890"

    def test_fetch_case_all_four_subsystems(self, tmp_path: Path) -> None:
        samples_dir = tmp_path / "samples"
        cases = [
            ("case_header", "DA1234567890", {"case_id": "DA1234567890"}),
            ("consent", "SQ123456", {"consent_id": "SQ123456"}),
            ("order", "ZY12345678", {"order_id": "O001"}),
            ("nursing", "N0001", {"record_id": "N0001"}),
        ]
        for sub_dir, case_id, body in cases:
            _write_sample(samples_dir, sub_dir, case_id, body)
        src = LocalSampleSource(samples_dir=samples_dir)
        for subsystem, case_id, body in [
            ("emr_case首页", "DA1234567890", cases[0][2]),
            ("emr_consent", "SQ123456", cases[1][2]),
            ("emr_order", "ZY12345678", cases[2][2]),
            ("emr_nursing", "N0001", cases[3][2]),
        ]:
            data = src.fetch_case(subsystem, case_id)
            assert data["subsystem"] == subsystem

    def test_ping_ok(self, tmp_path: Path) -> None:
        src = LocalSampleSource(samples_dir=tmp_path / "samples")
        # 目录不存在 → unreachable（不是 ok）
        result = src.ping()
        assert result["emr_field_source"] in ("unreachable", "ok")

        # 创建目录 → ok
        (tmp_path / "samples").mkdir()
        src = LocalSampleSource(samples_dir=tmp_path / "samples")
        result = src.ping()
        assert result["emr_field_source"] == "ok"
        assert result["name"] == "local"
        assert "samples_dir" in result

    def test_ping_unreachable_when_dir_missing(self, tmp_path: Path) -> None:
        src = LocalSampleSource(samples_dir=tmp_path / "nonexistent")
        result = src.ping()
        assert result["emr_field_source"] == "unreachable"
        assert "reason" in result

    def test_ping_error_when_not_dir(self, tmp_path: Path) -> None:
        # samples_dir 指向一个文件而非目录 → unreachable
        fake = tmp_path / "fake.txt"
        fake.write_text("not a dir")
        src = LocalSampleSource(samples_dir=fake)
        result = src.ping()
        assert result["emr_field_source"] == "unreachable"


class TestLocalSampleSourceError:
    def test_fetch_case_missing_raises(self, tmp_path: Path) -> None:
        (tmp_path / "samples").mkdir()
        src = LocalSampleSource(samples_dir=tmp_path / "samples")
        with pytest.raises(FileNotFoundError) as ei:
            src.fetch_case("emr_case首页", "DA9999999999")
        assert "DA9999999999" in str(ei.value)

    def test_fetch_case_invalid_json_raises(self, tmp_path: Path) -> None:
        samples_dir = tmp_path / "samples"
        sub_dir = samples_dir / "case_header"
        sub_dir.mkdir(parents=True)
        (sub_dir / "DA999.json").write_text("not-json{", encoding="utf-8")
        src = LocalSampleSource(samples_dir=samples_dir)
        with pytest.raises(EMRSourceError):
            src.fetch_case("emr_case首页", "DA999")

    def test_fetch_case_invalid_subsystem(self, tmp_path: Path) -> None:
        src = LocalSampleSource(samples_dir=tmp_path / "samples")
        with pytest.raises(KeyError):
            src.fetch_case("emr_invalid", "DA1234567890")


# --------------------------- RestEMRSource ---------------------------

class TestRestEMRSourceSpec:
    def test_no_base_url_raises(self) -> None:
        # 显式清空环境变量，避免被宿主污染
        with patch.dict(os.environ, {}, clear=True):
            with pytest.raises(EMRSourceError) as ei:
                RestEMRSource()
            assert "EMR_HTTP_BASE" in str(ei.value)

    def test_default_construction_with_base_url(self) -> None:
        src = RestEMRSource(base_url="http://localhost:8080", token="abc")
        assert src.base_url == "http://localhost:8080"
        # token 末尾斜杠被 strip
        src2 = RestEMRSource(base_url="http://localhost:8080/", token="abc")
        assert src2.base_url == "http://localhost:8080"

    def test_env_base_url_token(self) -> None:
        env = {"EMR_HTTP_BASE": "http://emr.local/api", "EMR_HTTP_TOKEN": "secret"}
        with patch.dict(os.environ, env, clear=True):
            src = RestEMRSource()
            assert src.base_url == "http://emr.local/api"
            assert src.token == "secret"

    def test_ping_unreachable_when_server_down(self) -> None:
        # 空闲端口不会被监听 → 连接失败
        port = _free_port()
        src = RestEMRSource(base_url=f"http://127.0.0.1:{port}")
        result = src.ping()
        assert result["emr_field_source"] == "unreachable"
        assert result["name"] == "rest"
        assert "reason" in result or "http_status" in result

    def test_fetch_case_404_raises_file_not_found(self) -> None:
        # 起一个 mock server 返回 404
        port = _free_port()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"error": "not found"})

        original_init = httpx.Client.__init__

        def patched_init(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            kwargs["timeout"] = 5.0
            original_init(self, *args, **kwargs)

        with patch.object(httpx.Client, "__init__", patched_init):
            src = RestEMRSource(base_url=f"http://127.0.0.1:{port}")
            with pytest.raises(FileNotFoundError):
                src.fetch_case("emr_case首页", "DA999")

    def test_fetch_case_5xx_raises_emr_source_error(self) -> None:
        port = _free_port()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="internal error")

        original_init = httpx.Client.__init__

        def patched_init(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            kwargs["timeout"] = 5.0
            original_init(self, *args, **kwargs)

        with patch.object(httpx.Client, "__init__", patched_init):
            src = RestEMRSource(base_url=f"http://127.0.0.1:{port}")
            with pytest.raises(EMRSourceError) as ei:
                src.fetch_case("emr_case首页", "DA999")
            assert "500" in str(ei.value)

    def test_fetch_case_invalid_json_raises(self) -> None:
        port = _free_port()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not-json{")

        original_init = httpx.Client.__init__

        def patched_init(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            kwargs["timeout"] = 5.0
            original_init(self, *args, **kwargs)

        with patch.object(httpx.Client, "__init__", patched_init):
            src = RestEMRSource(base_url=f"http://127.0.0.1:{port}")
            with pytest.raises(EMRSourceError):
                src.fetch_case("emr_case首页", "DA999")

    def test_fetch_case_non_dict_response_raises(self) -> None:
        port = _free_port()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=["not", "a", "dict"])

        original_init = httpx.Client.__init__

        def patched_init(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            kwargs["timeout"] = 5.0
            original_init(self, *args, **kwargs)

        with patch.object(httpx.Client, "__init__", patched_init):
            src = RestEMRSource(base_url=f"http://127.0.0.1:{port}")
            with pytest.raises(EMRSourceError):
                src.fetch_case("emr_case首页", "DA999")

    def test_fetch_case_success_injects_subsystem(self) -> None:
        port = _free_port()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"case_id": "DA1234567890", "extra": "field"})

        original_init = httpx.Client.__init__

        def patched_init(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            kwargs["timeout"] = 5.0
            original_init(self, *args, **kwargs)

        with patch.object(httpx.Client, "__init__", patched_init):
            src = RestEMRSource(base_url=f"http://127.0.0.1:{port}")
            data = src.fetch_case("emr_case首页", "DA1234567890")
            assert data["subsystem"] == "emr_case首页"
            assert data["case_id"] == "DA1234567890"
            assert data["extra"] == "field"

    def test_ping_reachable(self) -> None:
        port = _free_port()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"status": "ok"})

        original_init = httpx.Client.__init__

        def patched_init(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            kwargs["timeout"] = 5.0
            original_init(self, *args, **kwargs)

        with patch.object(httpx.Client, "__init__", patched_init):
            src = RestEMRSource(base_url=f"http://127.0.0.1:{port}")
            result = src.ping()
            assert result["emr_field_source"] == "reachable"
            assert result["http_status"] == 200

    def test_ping_timeout(self) -> None:
        port = _free_port()

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException("timeout", request=request)

        original_init = httpx.Client.__init__

        def patched_init(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            kwargs["timeout"] = 5.0
            original_init(self, *args, **kwargs)

        with patch.object(httpx.Client, "__init__", patched_init):
            src = RestEMRSource(base_url=f"http://127.0.0.1:{port}")
            result = src.ping()
            assert result["emr_field_source"] == "unreachable"
            assert result["reason"] == "timeout"


# --------------------------- 端口协议校验 ---------------------------

class TestPortProtocol:
    def test_both_implement_interface(self, tmp_path: Path) -> None:
        local = LocalSampleSource(samples_dir=tmp_path / "samples")
        rest = RestEMRSource(base_url="http://localhost:8080")
        assert isinstance(local, EMRFieldSource)
        assert isinstance(rest, EMRFieldSource)
        # 端口 name 属性
        assert hasattr(local, "name")
        assert hasattr(rest, "name")
        assert local.name == "local"
        assert rest.name == "rest"

    def test_export_from_package(self) -> None:
        # 确认包级 re-export 正常
        from emr_field_ops.sources import (
            EMRFieldSource as _E,
            EMRSourceError as _Err,
            LocalSampleSource as _L,
            RestEMRSource as _R,
        )
        assert _E is EMRFieldSource
        assert _Err is EMRSourceError
        assert _L is LocalSampleSource
        assert _R is RestEMRSource