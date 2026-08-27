"""tests.test_factory — CheckerFactory 字典派发测试

覆盖：
- 4 个合法 subsystem 各自派发（返回对应核对器类的实例）
- 不合法 subsystem 抛 KeyError
- available_subsystems() 返回 4 项
- CRAWLERS 为空时 create_checker 抛 NotImplementedError
- 派发的核对器实例有 .subsystem 属性且与字典 key 一致
"""

from __future__ import annotations

import pytest

from emr_field_ops.factory import CheckerFactory
from emr_field_ops.checkers import (
    AbstractChecker,
    CaseHeaderChecker,
    ConsentChecker,
    NursingChecker,
    OrderChecker,
)


def test_crawler_dict_has_four_subsystems():
    """CRAWLERS 字典含 4 个 EMR 子系统"""
    assert len(CheckerFactory.CRAWLERS) == 4
    assert set(CheckerFactory.CRAWLERS.keys()) == {
        "emr_case首页",
        "emr_consent",
        "emr_order",
        "emr_nursing",
    }


def test_create_checker_case_header():
    """派发 'emr_case首页' → CaseHeaderChecker 实例"""
    checker = CheckerFactory.create_checker("emr_case首页")
    assert isinstance(checker, AbstractChecker)
    assert isinstance(checker, CaseHeaderChecker)
    assert checker.subsystem == "emr_case首页"


def test_create_checker_consent():
    """派发 'emr_consent' → ConsentChecker 实例"""
    checker = CheckerFactory.create_checker("emr_consent")
    assert isinstance(checker, ConsentChecker)
    assert checker.subsystem == "emr_consent"


def test_create_checker_order():
    """派发 'emr_order' → OrderChecker 实例"""
    checker = CheckerFactory.create_checker("emr_order")
    assert isinstance(checker, OrderChecker)
    assert checker.subsystem == "emr_order"


def test_create_checker_nursing():
    """派发 'emr_nursing' → NursingChecker 实例"""
    checker = CheckerFactory.create_checker("emr_nursing")
    assert isinstance(checker, NursingChecker)
    assert checker.subsystem == "emr_nursing"


def test_create_checker_unknown_subsystem_raises_keyerror():
    """不合法 subsystem 抛 KeyError（不是 ValueError，与 MediaCrawler 区分；spec §4 不允许越级）"""
    with pytest.raises(KeyError):
        CheckerFactory.create_checker("emr_unknown")


def test_available_subsystems_returns_four_in_order():
    """available_subsystems() 返回 4 项，按 CRAWLERS 插入顺序"""
    subs = CheckerFactory.available_subsystems()
    assert len(subs) == 4
    assert subs == ["emr_case首页", "emr_consent", "emr_order", "emr_nursing"]


def test_empty_crawlers_raises_not_implemented(monkeypatch):
    """CRAWLERS 被清空时 create_checker 抛 NotImplementedError（防止静默返回 None）"""
    monkeypatch.setattr(CheckerFactory, "CRAWLERS", {})
    with pytest.raises(NotImplementedError, match="CRAWLERS 为空"):
        CheckerFactory.create_checker("emr_case首页")


def test_create_checker_returns_new_instance_each_time():
    """create_checker 每次返回新实例（不共享单例）"""
    a = CheckerFactory.create_checker("emr_case首页")
    b = CheckerFactory.create_checker("emr_case首页")
    assert a is not b
    assert type(a) is type(b)
