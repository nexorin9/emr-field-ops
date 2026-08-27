"""emr_field_ops.factory — CheckerFactory 字典派发

参考 MediaCrawler/main.py:137-154 的 CrawlerFactory 字典派发模式，
把"按 platform 派发爬虫类"重构为"按 subsystem 派发核对器类"。

源产品主能力（参见 GITHUB_CODE_REF.md → `main.py`）：
- `CrawlerFactory.CRAWLERS = {"xhs": XiaoHongShuCrawler, ...}` 字典派发
- `CrawlerFactory.create_crawler(platform) -> AbstractCrawler` 静态工厂
- 不在字典里抛 `ValueError`，并附 supported 列表

融合后产品行为：
- `CheckerFactory.CRAWLERS` 映射 4 个 EMR 子系统 → 对应核对器类
- `create_checker(subsystem) -> AbstractChecker` 类方法派发
- 不在字典抛 `KeyError`（spec §4 状态生命周期要求"不允许越级"）
- 空字典抛 `NotImplementedError`（占位符，防止部署时 CRAWLERS 被清空后静默返回 None）
"""

from __future__ import annotations

from typing import Dict, List, Type

from .checkers import (
    AbstractChecker,
    CaseHeaderChecker,
    ConsentChecker,
    NursingChecker,
    OrderChecker,
)


class CheckerFactory:
    """核对器工厂：按 subsystem 名字派发到对应核对器类"""

    #: 字典派发表（子系统 → 核对器类）
    CRAWLERS: Dict[str, Type[AbstractChecker]] = {
        "emr_case首页": CaseHeaderChecker,
        "emr_consent": ConsentChecker,
        "emr_order": OrderChecker,
        "emr_nursing": NursingChecker,
    }

    @classmethod
    def create_checker(cls, subsystem: str) -> AbstractChecker:
        """按 subsystem 派发核对器实例

        Args:
            subsystem: 子系统标识（"emr_case首页" / "emr_consent" / "emr_order" / "emr_nursing"）

        Returns:
            AbstractChecker 子类实例

        Raises:
            NotImplementedError: CRAWLERS 字典为空（部署时配置被清空等异常）
            KeyError: subsystem 不在 CRAWLERS 字典中
        """
        if not cls.CRAWLERS:
            raise NotImplementedError(
                "CheckerFactory.CRAWLERS 为空，请检查核对器注册是否被异常清空"
            )
        checker_cls = cls.CRAWLERS[subsystem]  # 字典缺失自然抛 KeyError
        return checker_cls()

    @classmethod
    def available_subsystems(cls) -> List[str]:
        """返回所有可用 subsystem 标识（按 CRAWLERS 插入顺序）"""
        return list(cls.CRAWLERS.keys())


__all__ = ["CheckerFactory"]
