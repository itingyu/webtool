"""用户目录路径: 一律现算, 尊重 WEBTOOL_DIR (测试/多实例隔离)

**唯一来源**: 全仓不再各自展开 `~/.webtool` —— 那样各模块各写一遍, 于是
"改了 WEBTOOL_DIR 却还有模块往真实 HOME 里写" (测试污染用户家目录、
多实例并行互踩) 成了常态。

`UserDir` 是**代理**而不是常量: 每次属性访问都现算, 所以运行中改
`os.environ['WEBTOOL_DIR']` 立刻生效 (测试正是这么隔离的)。写成模块级
常量的话, import 时求值一次就固定住了, 之后改环境变量等于没改。
"""
import os
from pathlib import Path


def user_dir() -> Path:
    return Path(os.environ.get('WEBTOOL_DIR') or '~/.webtool').expanduser()


def user_path(*parts) -> Path:
    return user_dir().joinpath(*parts)


class UserDir:
    """用户目录代理: 属性访问时现算 (见模块 docstring)

    支持 `USER_DIR / 'x'`、`str(USER_DIR)`、`os.fspath(USER_DIR)`、
    `USER_DIR.mkdir(...)` 等 —— 委托给当下的真实 Path。
    """

    __slots__ = ()

    def _real(self) -> Path:
        return user_dir()

    def __truediv__(self, other):
        return self._real() / other

    def __str__(self):
        return str(self._real())

    def __fspath__(self):
        return str(self._real())

    def __getattr__(self, name):
        return getattr(self._real(), name)

    def __repr__(self):
        return repr(self._real())

    def __eq__(self, other):
        return self._real() == other

    def __hash__(self):
        return hash(self._real())

    def __bool__(self):
        return True
