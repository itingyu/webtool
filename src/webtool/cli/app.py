"""webtool CLI (typer)

约定:
- 数据命令 (search/fetch/site/rank/feed) 的 print 输出统一捕获后走 emit,
  支持 -f/-o 落盘; 管理命令 (proxy/engines/cache/blocklist/config/plugins) 也支持
  -f/-o, 由 cli/adminfmt.py 把它们吐出的 JSON 转成目标格式
- -f 大小写不敏感, md=markdown, txt=text; 非法值直接报错退出 (不静默回落);
  默认 txt (主要消费者是人; 程序/Agent 消费请显式 -f json)
- 退出码: 0 成功 / 2 用法错误 / 130 Ctrl-C
"""
import sys

import typer

# typer 0.26 起 vendor 了 click: 异常类在 typer._click.exceptions, 与顶层 click 不同源
try:
    from typer._click.exceptions import UsageError as _UsageError, ClickException as _ClickException
except ImportError:                        # typer <= 0.25: 异常来自顶层 click
    from click.exceptions import UsageError as _UsageError, ClickException as _ClickException

from webtool.core.errors import WebtoolError as _WebtoolError

from types import SimpleNamespace  # noqa: E402
from webtool.cli._ctx import _CTX  # noqa: E402
from webtool.cli import fastpath as _fp  # noqa: E402


# 这次只是看帮助: 不装 requests 补丁、不广播证书变量 —— 帮助不联网,
# 而 patch_requests() 会拖进 requests/urllib3 等 ~180 个模块 (约 0.4s)
_HELP_ONLY = False

def _top_command(argv):
    """找到第一个非选项词 (跳过 --proxy/--log-file 的值), 用于入口开关判断"""
    takes_value = {'--proxy', '--log-file'}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in takes_value:
            i += 2
            continue
        if a.startswith('--proxy=') or a.startswith('--log-file='):
            i += 1
            continue
        if a.startswith('-'):
            i += 1
            continue
        return a
    return None

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  rich_markup_mode=None, pretty_exceptions_enable=False,   # 关掉 rich 帮助面板 (不要大框框住)
                  help='网页搜索与内容获取工具',
                  context_settings={'help_option_names': ['-h', '--help']})

@app.callback()
def _main(ctx: typer.Context,
          proxy: str = typer.Option(None, '--proxy', help='临时代理, 覆盖配置文件'),
          no_cache: bool = typer.Option(False, '--no-cache', help='跳过缓存'),
          log_file: str = typer.Option(None, '--log-file',
                                       help='把 DEBUG 全量日志写进文件 (纯文本; WEBTOOL_LOG_FILE 等效)'),
          debug: int = typer.Option(0, '--debug', '-d', count=True,
                                    help='调试日志到 stderr, 可叠加: -d 本仓, -dd 连三方库 (WEBTOOL_DEBUG=1 等效)')):
    # --version / -V 不在 click 层, 由 main() 预扫 (子命令后面也能用), 见 main
    from webtool.core import logging as _log
    _log.setup(debug + _log.env_debug(), log_file=log_file)
    if not _HELP_ONLY:
        from webtool.net import tls as _tls
        _tls.broadcast_env()   # 信任根也广播给第三方库 (akshare/trafilatura/requests)
        from webtool.net import adapters as _ad
        # 第三方库自建的 requests 会话也回到统一通道。补丁挂在"首次 import
        # requests"上: 纯本地命令 (calendar/config get) 不再白付 requests 的导入
        _ad.install_patch_hook()
    _CTX.clear()
    _CTX.update(proxy=proxy, no_cache=no_cache, args=SimpleNamespace())

def main(argv=None):
    """入口: argv=None 走 sys.argv; 退出码 0/2/130

    standalone_mode=False 让 click 把用法错误抛成 UsageError 而非自退,
    这里统一转成 stderr 提示 + rc 2。
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    global _HELP_ONLY
    _HELP_ONLY = any(a in ('-h', '--help') for a in argv)
    # 优雅关闭: 首次 Ctrl-C 抛 KeyboardInterrupt 走正常收尾, 再按一次强制 exit
    # (真卡在 C 调用/线程 join 里时, 这是唯一能停下来的路)。见 core/shutdown。
    from webtool.core import shutdown as _shutdown
    _shutdown.install()
    # -v/-V/--version 在 click 解析前先扫: 放在子命令后面 (webtool search --version)
    # click 会当作未知选项报错, 而用户想看的只是版本号。
    # pkg 透传除外 —— 它后面的 -v/--version 是子命令的参数, 不能截
    if _fp.wants_version(argv):
        return _fp.print_version(argv)
    # 顶层帮助: typer 的 rich 渲染会把多行帮助折成一段 (且不认 \b),
    # 直接打自己的速查表, 别让用户看到一坨。
    if _fp.wants_help(argv):
        print(_fp.help_text())
        return 0
    _load_commands(_top_command(argv))
    try:
        # 首次启动补齐缺失的用户配置文件 (主要是 rules.json) —— 装完就有一份
        # 可编辑的默认路由规则, 不用自己去 ~/.webtool 里造。
        from webtool.core import bootstrap as _boot
        _boot.ensure_user_files()
    except Exception:                          # 配置落地绝不拦命令
        pass
    try:
        rc = app(args=argv, standalone_mode=False, prog_name='webtool')
        return rc if isinstance(rc, int) else 0
    except (typer.Exit, SystemExit) as e:      # --help / --version
        code = e.code if isinstance(e, SystemExit) else e.exit_code
        if isinstance(code, int):
            return code
        if code:                               # SystemExit('说明性文字'): 别静默吞
            print('webtool: %s' % code, file=sys.stderr)
            return 2
        return 0
    except _UsageError as e:
        msg = e.format_message()
        print(f'webtool: {msg}', file=sys.stderr)
        print('(webtool --help 看用法)', file=sys.stderr)
        return 2
    except _ClickException as e:
        e.show()
        return e.exit_code
    except BrokenPipeError:                    # 管道给 head 之类截断
        return 0
    except KeyboardInterrupt:
        print('webtool: 已中断 (再按一次 Ctrl-C 强制退出)', file=sys.stderr)
        return 130
    except _WebtoolError as e:                  # 本仓统一异常: 自带退出码
        print(f'webtool: {e}', file=sys.stderr)
        return e.exit_code
    except Exception as e:                      # 兜底: 别把裸 traceback 甩给用户
        from webtool.core import logging as _log
        if _log.is_debug():
            raise                              # -d 时保留完整堆栈, 便于定位
        print(f'webtool: 内部错误 {type(e).__name__}: {str(e)[:200]}',
              file=sys.stderr)
        print('(加 -d 看完整堆栈)', file=sys.stderr)
        return 1


_COMMANDS_LOADED = set()

# 顶层命令 → 定义它的模块。只为"这次真的要跑/要看帮助的那一个"付 import 钱:
# 全量导入约 200ms, 而 `feed -h` 用不上 data/media 那些。
_CMD_MODULE = {
    'search': 'data', 'fetch': 'data',
    'crawl': 'data',
    'rank': 'data',
    'feed': 'feedapp',
    'render': 'renderapp',
    'intercept-log': 'intercept',
    'proxy': 'maintenance', 'pkg': 'maintenance',
    'mcp': 'maintenance',
    'uninstall': 'maintenance', 'upgrade': 'maintenance',
    'config': 'maintenance', 'plugins': 'maintenance',
}


def _load_module(name):
    if name in _COMMANDS_LOADED:
        return
    _COMMANDS_LOADED.add(name)
    import importlib
    importlib.import_module('webtool.cli.commands.' + name)


def _load_commands(wanted=None):
    """注册命令模块 (靠模块里 `from ... import app` 的副作用)

    必须惰性: 顶层 `-h`/`--version` 在 main() 里就返回了, 命令模块一个都用不上。
    wanted=本次的顶层命令名: 只加载它那一个模块; 认不出 (或没给) 就全量加载。
    """
    mod = _CMD_MODULE.get(wanted) if wanted else None
    if mod:
        _load_module(mod)
        return
    for name in ('data', 'feedapp', 'intercept', 'maintenance',
                 'renderapp'):
        _load_module(name)


if __name__ == '__main__':
    # `python -m webtool.cli.app` 会让本模块以 __main__ 身份再被 import 一次,
    # 那次 import 的命令注册在**另一个** app 对象上; 故这里转调包里那份, 保证注册生效
    from webtool.cli.app import main as _pkg_main
    sys.exit(_pkg_main())

# 兼容再导出: 老代码/测试从 app 模块取这些内部名
# 注意: pip helper 从 cli.pipenv 取, 不是 cli.commands.maintenance —— 后者反向
# import 本模块, 从那里取会成环 (单独 import maintenance 直接 ImportError),
# 且会让 maintenance 每次启动都被加载, 架空下面的惰性加载。
# pipenv 本身也走 __getattr__ 懒加载: 它会拖进 logging.handlers (~160ms),
# 而绝大多数命令 (search/fetch/...) 压根不碰 pip helper。
from webtool.cli._ctx import _run, _entry_fn, _norm_fmt  # noqa: E402,F401


def __getattr__(name):
    """模块级懒加载 (PEP 562): 只在真的取到 pip helper 时才 import pipenv"""
    if name in ('_pip_proxy_env', '_pip_route_note'):
        from webtool.cli import pipenv
        return getattr(pipenv, name)
    raise AttributeError('module %r has no attribute %r' % (__name__, name))

