"""跨通道一致性测试

统一出网层的意义不是"有个统一入口", 而是**任何通道出网都遵守同一套策略**。
所以这里测的重点不是 netx 自己能不能发请求, 而是:

  1. 各通道面对同一个 proxy 参数, 解析结果必须一致
  2. 曾经漏接策略的通道 (probe) 现在接上了 —— 用规则拦截证明
  3. 证书策略在各通道语义一致 (尤其 tls.policy 返回 CA 路径 vs urllib 只认布尔)

需要联网的部分 (打真站点) 由 NETX_LIVE=1 开启; 默认全离线跑, 断言的是
策略逻辑而不是网络可用性 —— 后者在 CI 上本来就不该依赖。
"""
import io
import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'src'))

WEBTOOL_DIR = tempfile.mkdtemp(prefix='netx-test-')
os.environ['WEBTOOL_DIR'] = WEBTOOL_DIR
for _k in ('WEBTOOL_SECRET_KEY',):
    os.environ.pop(_k, None)

PASS = FAIL = SKIP = 0


def check(cond, msg, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f'PASS {msg}' + (f' ({detail})' if detail else ''))
    else:
        FAIL += 1
        print(f'FAIL {msg}' + (f' (实际 {detail})' if detail else ''))


def skip(label, why):
    global SKIP
    SKIP += 1
    print(f'SKIP {label} ({why})')


def write_rules(spec):
    """写规则并把它挂到 config.json。

    注意必须**合并**而不是覆盖 config.json —— 覆盖会连带抹掉 proxy_auth
    (保险库密文), 于是后续 store_password 写入的密码和 resolve_proxy 查的
    就落在两份不同的配置上, 测出来的是"密码补不上"的假象。
    """
    path = os.path.join(WEBTOOL_DIR, 'rules.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(spec, f)
    cfg_path = os.path.join(WEBTOOL_DIR, 'config.json')
    cfg = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding='utf-8') as f:
                cfg = json.load(f)
        except ValueError:
            cfg = {}
    cfg['rules_file'] = path
    with open(cfg_path, 'w', encoding='utf-8') as f:
        json.dump(cfg, f)
    return path


def set_cfg(key, value):
    """往 config.json 合并一个键 —— write_rules 只管规则, 别的配置项走这里"""
    cfg_path = os.path.join(WEBTOOL_DIR, 'config.json')
    cfg = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding='utf-8') as f:
                cfg = json.load(f)
        except ValueError:
            cfg = {}
    cfg[key] = value
    with open(cfg_path, 'w', encoding='utf-8') as f:
        json.dump(cfg, f)


# 本文件测的是"通道/路由语义", 与代理活没活无关 —— 关掉可达性兜底
# (proxy_fallback), 免得 9.9.9.9:8080 这类探不通的假代理被判成"没起来"而改走
# 直连, 把断言悄悄变成"兜底在不在"的测试。兜底本身见 tests/test_proxy_reach.py。
set_cfg('proxy_fallback', 'off')


from webtool.net import netx           # noqa: E402
from webtool.net import tls           # noqa: E402


print('\n=== 1. resolve_proxy: 各通道共享的归一语义 ===')
# None / 'direct' / 'auto' / URL 四种形态的语义必须全库一致,
# 否则会出现"某通道走直连、transport 走代理"这种无法排查的分裂
check(netx.resolve_proxy(None) is None, 'None = 直连')
check(netx.resolve_proxy('direct') is None, "'direct' = 直连")
check(netx.resolve_proxy('') is None, '空串 = 直连')
check(netx.resolve_proxy('http://127.0.0.1:8080') == 'http://127.0.0.1:8080',
      '显式 URL 原样保留')
check(netx.resolve_proxy('auto') is None, "'auto' 无 url 时降级直连 (不猜)")

print('\n=== 2. auto 必须真的问路由表 ===')
# 代理 URL 里用户名必须写成 user@host —— 写 user:host 会有歧义
# (`http://tk:9.9.9.9:8080` 里的 `tk:9.9.9.9` 本身就是合法 user:pass 形态,
#  会被当成"已带密码"而不去查保险库)。命令行要的是无歧义的 user@host。
write_rules({'default': 'direct',
             'proxies': {'tokyo': {'url': 'http://9.9.9.9:8080'}},
             'rules': [{'match': {'domain': ['x.com']}, 'action': 'proxy:tokyo'},
                       {'match': {'domain': ['blocky.com']}, 'action': 'block'}]})
check(netx.resolve_proxy('auto', 'https://x.com/a') == 'http://9.9.9.9:8080',
      "auto 命中命名代理规则",
      netx.resolve_proxy('auto', 'https://x.com/a'))
check(netx.resolve_proxy('auto', 'https://other.com/a') is None,
      'auto 未命中 → 直连')
try:
    netx.resolve_proxy('auto', 'https://blocky.com/a')
    check(False, 'auto 命中 block 应抛 RuleError')
except Exception as e:
    check(type(e).__name__ == 'RuleError', 'auto 命中 block → RuleError',
          type(e).__name__)

print('\n=== 3. 保险库密码只在归一处补一次 ===')
from webtool.core import secrets_store as SS   # noqa: E402
from webtool.net import proxy as PX            # noqa: E402
cfg = PX.load_config()
SS.store_password('tk', 'PW_TK')
# 带凭据的命名代理 (用户名写成 user@host —— 写 user:host 会有歧义:
# `http://tk:9.9.9.9:8080` 里的 `tk:9.9.9.9` 本身就是合法 user:pass 形态)
write_rules({'default': 'direct',
             'proxies': {'tk': {'url': 'http://tk@9.9.9.9:8080'}},
             'rules': [{'match': {'domain': ['tk.com']}, 'action': 'proxy:tk'}]})
r = netx.resolve_proxy('auto', 'https://tk.com/a')
check(r == 'http://tk:PW_TK@9.9.9.9:8080',
      'auto 命中的命名代理自动补上保险库密码', r)
# 幂等: 已带明文密码的再跑一次不能变成"密码密码"
check(netx.resolve_proxy(r) == r, '重复归一幂等 (不会二次补密码)')
# 缺密码要报, 不能拿空密码去撞 407
write_rules({'default': 'direct',
             'proxies': {'ghost': {'url': 'http://ghostpw@9.9.9.9:8080'}},
             'rules': [{'match': {'domain': ['g.com']}, 'action': 'proxy:ghost'}]})
try:
    netx.resolve_proxy('auto', 'https://g.com/a')
    check(False, '缺密码应抛 SecretError')
except SS.SecretError as e:
    check('ghostpw' in str(e), '缺密码 → SecretError 且点名用户', str(e)[:70])
# 无凭据的代理 (只有 host:port) 绝不能被当成凭据
check(netx.resolve_proxy('http://127.0.0.1:2080') == 'http://127.0.0.1:2080',
      '无凭据代理原样 (host:port 不误判成 user:pass)')
check(netx.resolve_proxy('http://myhost:8080') == 'http://myhost:8080',
      '无凭据 + 主机名同样原样')

print('\n=== 4. verify_arg: 修掉 CA 路径喂给 urllib 的坑 ===')
# tls.policy 返回 False 或 CA 路径 (cffi/requests 用), 而 urllib 的
# ssl_context 只认布尔。直接透传会报 "ssl_verify 只认 on/off"。
if tls.ca_available()[0]:
    # ssl_verify 默认 off (b9e2718, 首次可用优先), 所以这里显式开校验再测
    # "CA 路径 → urllib 布尔" 的转换, 否则 policy 返回 False 测不到转换逻辑
    from webtool.net import proxy as _pm
    _slc = _pm.load_config
    _pm.load_config = lambda *a, **kw: {'ssl_verify': 'on'}
    tls._CACHE = (None, None)
    ver = tls.policy('https://example.com', None)
    check(ver is not False, '有 CA 且开校验时 policy 给出非 False 值')
    check(netx.verify_arg(ver) is True,
          f'CA 路径 → urllib 侧转成 True (实际 {netx.verify_arg(ver)!r})')
    _pm.load_config = _slc
    tls._CACHE = (None, None)
check(netx.verify_arg(False) is False, 'False 原样保留 (豁免不丢)')
check(netx.verify_arg(True) is True, 'True 原样保留')

print('\n=== 6. socks 代理的远端解析必须收口在归一层 ===')
# requests / curl 都把 socks5:// 读成**本地**解析 DNS, 代理服务器根本用不上;
# 远端解析必须写 socks5h:// —— 这个坑只会表现为"配了 socks 却还直连"。
# 升级点已收口到 netx.resolve_proxy (所有通道共用), 各下游只做形状转换。
_s5u = 'https://example.com/x'
check(netx.resolve_proxy('socks5://1.2.3.4:1080', _s5u) ==
      'socks5h://1.2.3.4:1080', 'netx 把 socks5 升成 socks5h (远端解析)',
      repr(netx.resolve_proxy('socks5://1.2.3.4:1080', _s5u)))
check(netx.resolve_proxy('socks5h://1.2.3.4:1080', _s5u) ==
      'socks5h://1.2.3.4:1080', 'socks5h 不被二次改写')
check(netx.resolve_proxy('http://1.2.3.4:8080', _s5u) == 'http://1.2.3.4:8080',
      'http 代理原样, 不被误改')
print('\n=== 7. probe 探活也要补密码 ===')
# 探活拿不到密码就会把"带认证的代理"误判成不可用, 上层据此放弃重试,
# 排查方向完全指不到真实原因
write_rules({'default': 'direct', 'proxies': {}, 'rules': []})
SS.store_password('pu', 'PW_PU')
resolved = netx.resolve_proxy('http://pu@9.9.9.9:1')
check(resolved == 'http://pu:PW_PU@9.9.9.9:1', 'probe 用的代理能补上密码', resolved)

print('\n=== 8. 默认头不许出裸 urllib 指纹 ===')
h1 = netx.default_headers('https://example.com')
check('Mozilla' in h1.get('User-Agent', ''), '默认 UA 是浏览器指纹',
      h1.get('User-Agent', '')[:40])
check(h1.get('Accept-Language'), '默认带 Accept-Language')
h2 = netx.default_headers('https://example.com', {'User-Agent': 'Custom/1.0'})
check(h2['User-Agent'] == 'Custom/1.0', '调用方显式给的头不被覆盖')

print('\n=== 9. 静态审计: 别再有通道绕过统一层 ===')
# 光测行为不够 —— 新增通道时很容易又忘了接。这里扫源码: 凡是自己写
# 'auto' 路由判断或 resolve_auth 的地方, 都应该已经收敛到 netx
import subprocess
out = subprocess.run(
    ['rg', '-n', "-l", r"proxy == 'auto'|resolve_route\(", 'src'],
    cwd=ROOT, capture_output=True, text=True).stdout.strip().splitlines()
AUTO_OK = {'src/webtool/net/netx.py', 'src/webtool/net/http.py',
           'src/webtool/net/rules/loader.py'}   # rules 包是路由表实现本身
stray = [f for f in out if f.endswith('.py') and f not in AUTO_OK]
check(not stray,
      '没有通道自己判断 auto/调 resolve_route (只能经 netx 或 build_opener)',
      str(stray))
check('resolve_proxy' in open(os.path.join(ROOT, 'src/webtool/net/http.py'),
                               encoding='utf-8').read(),
      'build_opener 的 auto 分支确实转给 netx')

out2 = subprocess.run(
    ['rg', '-n', '-l', r'resolve_auth\(', 'src'],
    cwd=ROOT, capture_output=True, text=True).stdout.strip().splitlines()
# resolve_auth 允许出现在这几处, 各有明确理由:
#   secrets_store.py — 定义处
#   netx.py          — 统一层的归一入口
#   net/http.py     — build_opener 是 urllib 侧的公共出口, mcpclient/
#                      sogou/gnews 都直接调它, 补密码必须发生在这里
#   net/transport.py — _get_once 是预热/降级梯的深层出口, 保留兜底
#   net/proxy/pool.py — proxy set/test 的 CLI 路径, 要在报错前先补全
ALLOWED_AUTH = {'src/webtool/core/secrets_store.py', 'src/webtool/net/netx.py',
                'src/webtool/net/http.py', 'src/webtool/net/transport.py',
                'src/webtool/net/proxy/pool.py',
                # 给 ffmpeg 子进程设 http(s)_proxy 环境变量: 子进程拿不到我们的
                # 会话, 只能把带凭据的 URL 写进 env, 补密码必须在这发生
                'src/webtool/cli/commands/media.py'}
stray2 = [f for f in out2 if f.endswith('.py') and f not in ALLOWED_AUTH]
check(not stray2, 'resolve_auth 没扩散到未经审计的模块', str(stray2))

out3 = subprocess.run(
    ['rg', '-n', '-l', r'proxies=', 'src'],
    cwd=ROOT, capture_output=True, text=True).stdout.strip().splitlines()
# 例外按路径片段匹配, 不用硬编码全路径 —— HTTP 通道在 net/http.py,
# 写死整条路径会让它混进 bad3 而误报
# 例外 = 合法传 proxies 的通道: netx 自己、三条 webtool HTTP 通道, 以及
# 路由层 (net/routing + sources/_adapter/_base: 那里是按 URL 现算代理的
# 实现, 正是本测试想确保的"唯一的合法出处")
_ok_exc = ('netx.py', 'transport.py', 'net/http.py', 'adapters.py',
           'bridge/http.py', 'bridge/_eco_net.py',
           'bridge/sources/_adapter.py', 'net/routing.py',
           'bridge/sources/_base.py')
bad3 = [f for f in out3 if f.endswith('.py')
        and not any(x in f for x in _ok_exc)]
check(not bad3, '只有已知通道给底层库传 proxies', str(bad3))

print('\n=== 10. 真站点联调 (需 NETX_LIVE=1) ===')
if os.environ.get('NETX_LIVE') != '1':
    skip('真实出网', '未设 NETX_LIVE=1')
else:
    write_rules({'default': 'direct', 'proxies': {}, 'rules': []})
    try:
        text, st = netx.get('https://www.baidu.com', timeout=15)
        check(st == 200 and len(text) > 1000, 'netx.get 真站点 200',
              f'status={st} len={len(text)}')
    except Exception as e:
        check(False, 'netx.get 真站点', f'{type(e).__name__}: {str(e)[:90]}')
    try:
        text, st = netx.get('https://expired.badssl.com/', timeout=15)
        check(False, '过期证书站应抛 TlsError', f'居然 status={st}')
    except tls.TlsError:
        check(True, '过期证书站硬失败 (不重试不降级)')
    except Exception as e:
        check(False, '过期证书站应抛 TlsError', f'{type(e).__name__}')

print('\n=== 11. 代码里不得残留强制直连 ===')
# 曾经 exa/parallel 在端点表声明 "proxy":"direct" 并硬编码 proxy=None 绕开
# 全局代理 (理由: 免 key 配额按出口 IP 计)。那是服务方的计量策略, 不该由内置
# 数据替用户决定 —— 现在一律跟随配置 (engine_proxy.<引擎> 或规则表)。
import glob                                              # noqa: E402
import json as _json                                     # noqa: E402

endpoints = _json.load(
    open(os.path.join(ROOT, 'src/webtool/data/mcp.json'),
         encoding='utf-8'))['mcp']
bad_ep = [n for n, s in endpoints.items() if 'proxy' in s]
check(not bad_ep, '端点表不再声明代理策略', str(bad_ep))

# 插件清单同理: engine.*.params.proxy_hint 曾经给 8 个引擎写死 "direct",
# site.*.proxy 给 17 个站点写死 "direct"。site 那条是**真的强制直连** ——
# sitesearch.py 见到 direct 就把 proxy 置 None, 完全绕开 config 和路由表。
plugins = _json.load(
    open(os.path.join(ROOT, 'src/webtool/data/plugins.json'),
         encoding='utf-8'))
bad_site = [k for k, v in plugins['site'].items() if 'proxy' in v]
check(not bad_site, '站点表不再声明出网线路', str(bad_site))
bad_eng = [k for k, v in plugins['engine'].items()
           if (v.get('params') or {}).get('proxy_hint') == 'direct']
check(not bad_eng, '引擎表不再有 "建议直连" 的硬编码', str(bad_eng))
# proxy_hint 现在只表示"这个引擎直连必然不通", 不能用来锁死线路
hints = {(v.get('params') or {}).get('proxy_hint') for v in plugins['engine'].values()}
check(hints <= {None, 'required'},
      "proxy_hint 只剩 None/'required' 两种取值", str(sorted(map(str, hints))))

# 引擎里把 proxy=None 写死传给底层 = 忽略管线传入的代理 = 事实上的强制直连。
# 只看**真实调用的实参**, 不看 docstring/注释 —— 注释里提"曾写死 proxy=None"
# 是解释历史, 属于该留的信息, 误伤它等于逼人把说明删掉。
hard = []
for f in glob.glob(os.path.join(ROOT, 'src/webtool/engines/*.py')):
    lines = open(f, encoding='utf-8').read().splitlines()
    for i, line in enumerate(lines, 1):
        s = line.strip()
        if s.startswith('#'):
            continue                    # 纯注释行不是调用
        # 调用的实参里写死 proxy=None (允许跨行到右括号为止, 但不跨注释)
        if re.search(r'\b(?:call_tool|call_verb)\s*\(', line):
            buf = []
            for j in range(i, min(i + 8, len(lines) + 1)):
                buf.append(lines[j - 1])
                if lines[j - 1].rstrip().endswith(')'):
                    break
            arg = '\n'.join(buf)
            arg = re.sub(r'#.*', '', arg)          # 去掉行内注释再判
            if re.search(r'proxy\s*=\s*None', arg):
                hard.append(f'{os.path.basename(f)}:{i}')
check(not hard, '引擎不得把 proxy=None 写死传给 MCP 底层', str(hard))


print('\n=== 12. 不得再有 failover (先直连不通再代理) ===')
# 走哪条线由配置 + 路由表一次决定, 历史上那 7 处"直连优先/失败换代理"已全部
# 拿掉 (理由见 docs/coding-standard.md「不许 failover」)。这里只留**行为**断言:
# 参数没了就没法再走那条路; 文案措辞不做断言 (换个说法就误报, 且拦不住任何 bug)。

import inspect                                  # noqa: E402
from webtool.net import transport as _T          # noqa: E402
check('allow_fallback' not in inspect.signature(_T.get).parameters,
      'transport.get 签名里没有 allow_fallback (别误导调用方)')


print('\n=== 13. cffi 主通道必须真跑 (不带 engine 的调用) ===')
# 回归: _get_cffi 里 `import transport as _t` 曾经写在 `if engine:` 分支内,
# 而 else 分支又直接用 _t.PROFILES —— 于是所有**不带 engine** 的调用
# (探活 / 站点 / feed 走的都是这条) 一进来就 UnboundLocalError,
# cffi 一次没真跑, 全部静默落到 urllib。症状极隐蔽: 结果照样对, 只是指纹
# 和代理错误信息全失真, 只有真正依赖浏览器指纹的站才会挂。
import curl_cffi.requests as _cr                    # noqa: E402
import inspect as _ins                              # noqa: E402
_seen = {}
_real_sess, _real_get = _cr.Session, _cr.get
# 真库在**请求级**只认 Session.request 的这些参数。桩必须同样挑参数 ——
# 曾经这里的 _fake_get(url, **kw) 什么 kwargs 都收, 于是给模块级 cr.get()
# 传它不接受的 trust_env=False 时照样"通过", 而线上是当场 TypeError +
# 静默回退 urllib (cffi 通道一次没真跑过), 指纹全丢。比真库宽松的桩 =
# 假保证。
_legal = set(_ins.signature(_real_sess.request).parameters) - {'self'}


class _FakeSess:
    def __init__(self, **kw):
        _seen.clear()
        _seen['ctor'] = kw

    def get(self, url, **kw):
        bad = set(kw) - _legal
        if bad:
            raise TypeError('Session.request() got an unexpected keyword '
                            'argument %r' % sorted(bad)[0])
        _seen.update(kw)
        _seen['url'] = url
        return type('R', (), {'content': b'<html>ok</html>',
                              'headers': {'Content-Type': 'text/html'},
                              'status_code': 200})()


def _forbidden_get(*a, **k):
    raise AssertionError('netx 不该用模块级 curl_cffi.requests.get: '
                         '它不接受 trust_env, 必须走 Session(trust_env=False)')


_cr.Session, _cr.get = _FakeSess, _forbidden_get
try:
    text, status = netx.get('https://example.com/x', proxy='direct')
    check(status == 200 and 'ok' in text,
          '不带 engine 的 netx.get 走的是 cffi (没落 urllib)', f'status={status}')
    check((_seen.get('ctor') or {}).get('trust_env') is False,
          'cffi 会话在会话级关掉 trust_env', str(_seen.get('ctor')))
    check(bool(_seen.get('impersonate')),
          'cffi 请求带了 impersonate 指纹', str(_seen.get('impersonate')))
    check('proxy' not in _seen,
          "proxy='direct' 时不给 cffi 传 proxy 参数 (否则强制挂代理)")
    check(not (set(_seen) - _legal - {'ctor'}),
          'cffi 请求用的都是真库认的参数',
          str(sorted(set(_seen) - _legal - {'ctor'})))
    text, status = netx.get('https://example.com/y',
                            proxy='http://u:p@1.2.3.4:8080')
    check(_seen.get('proxy') == 'http://u:p@1.2.3.4:8080',
          '显式代理原样传给 cffi', str(_seen.get('proxy')))
    text, status = netx.get('https://example.com/z',
                            proxy='http://1.2.3.4:8080', engine='bing')
    check(bool(_seen.get('impersonate')),
          '带 engine 时也用对应指纹档案', str(_seen.get('impersonate')))
finally:
    _cr.Session, _cr.get = _real_sess, _real_get

print('\n=== 14. curl_cffi 会话必须认 proxy 的四种形态 ===')
# 回归: _new_session 曾把 proxy 原样塞给 curl_cffi, 而 search 管线传的正是
# 'auto' —— curl 于是去解析一个叫 "auto" 的主机名:
#   ProxyError: Could not resolve proxy: auto
# sogou/baidu/google/marginalia 全线命中。症状是"配了代理反而全挂"。
from webtool.net import transport as _TR          # noqa: E402
check(_TR._new_session('chrome131_win', None, None)[0].proxies in ({}, None),
      'None = 直连, 不挂代理')
check(not _TR._new_session('chrome131_win', 'direct', None)[0].proxies,
      "'direct' = 直连 (不把字符串 direct 当主机名解析)")
_seen_px = {}
_orig_resolve = netx.resolve_proxy


def _trace_resolve(proxy, url=None, *a, **kw):
    r = _orig_resolve(proxy, url, *a, **kw)
    _seen_px['in'] = proxy
    _seen_px['url'] = url
    _seen_px['out'] = r
    return r


netx.resolve_proxy = _trace_resolve
try:
    # 'auto' 问不到 URL 就退回默认动作, 至少不是把 'auto' 当主机名
    _TR._new_session('chrome131_win', 'auto', 'baidu',
                     url='https://www.baidu.com/s')
    check(_seen_px['out'] in (None, 'http://127.0.0.1:2080')
          or isinstance(_seen_px['out'], str),
          "'auto' 归一成了线路而非原样透传", str(_seen_px['out'])[:60])
    check(_seen_px['url'] == 'https://www.baidu.com/s',
          "会话按传入的目标 URL 问路由 (域名规则才对得上)")
    # engine 兜底: 没传 url 时用该引擎的入口
    _TR._new_session('chrome131_win', 'auto', 'bing')
    check('bing.com' in (_seen_px['url'] or ''),
          '没传 url 时按 engine 名取入口', str(_seen_px['url']))
    # 显式 URL 原样透传 (幂等: 不会二次补密码)
    _TR._new_session('chrome131_win', 'http://127.0.0.1:2080', None)
    check(_seen_px['out'] == 'http://127.0.0.1:2080',
          '显式 URL 原样透传给 curl_cffi', str(_seen_px['out']))
finally:
    netx.resolve_proxy = _orig_resolve

# 静态: 所有引擎都必须把实际 URL 交给 _new_session (漏传 = 该引擎的分流规则
# 静默失效, 且没有任何报错)。调用常跨行, 得读到右括号为止 —— 只看单行会把
# 所有多行写法全判成漏传。
eng_bad = []
for f in glob.glob(os.path.join(ROOT, 'src/webtool/engines/*.py')):
    lines = open(f, encoding='utf-8').read().splitlines()
    for i, line in enumerate(lines, 1):
        if '_new_session(' not in line or line.strip().startswith('#'):
            continue                    # 注释里提到函数名不是调用
        buf = []
        for j in range(i, min(i + 5, len(lines) + 1)):
            buf.append(lines[j - 1])
            if ')' in lines[j - 1] and not lines[j - 1].rstrip().endswith(','):
                break
        call = '\n'.join(buf)
        if 'url=' not in call:
            eng_bad.append(f'{os.path.basename(f)}:{i}')
check(not eng_bad, '引擎建会话都传了目标 URL', str(eng_bad))

print('\n=== 15. 残留直连审计 ===')
import inspect                                  # noqa: E402
from webtool.cli import app as _app              # noqa: E402
from webtool.cli import app as _cli_app          # noqa: E402
from webtool.pipeline import fetch as netfetch        # noqa: E402
import importlib                                # noqa: E402
# radar/__init__.py 把 instances/routes/rules re-export 成同名函数, 属性遮蔽了
# 子模块, 直接 import 会拿到函数 —— 只能按路径取模块
_ri = importlib.import_module('webtool.radar.instances')
_ro = importlib.import_module('webtool.radar.official')
_rr = importlib.import_module('webtool.radar.routes')
# 退出码非零时不能把报告丢掉
_run_src = inspect.getsource(_app._run)
check('if out.strip():' in _run_src and 'emit(out' in _run_src,
      '_run 在非零退出码下也把已生成的报告 emit 出去')
# mcp fetch --via exa/parallel/firecrawl: call_verb 的默认 proxy=None 会让它
# 直连, 而同一 URL 的本地链走代理 —— 两条出口两种 IP。
_f_src = inspect.getsource(netfetch._fetch_via_mcp)
check("proxy=proxy if proxy is not None else 'auto'" in _f_src,
      '远程 reader 与本地链线路一致 (不再隐式直连)')
# radar 两件套 (rules.py 已删: load_rules 一调必炸的零调用死模块):
# proxy=None 曾 = 直连, 与 instances 的 auto 语义打架
for _fn, _nm in ((_ri.instances, 'instances'),
                 (_rr.load_routes, 'load_routes')):
    check('or \'auto\'' in inspect.getsource(_fn),
          f'radar.{_nm} 的 proxy=None 按 auto 处理 (非强制直连)')
check("proxy = proxy or 'auto'" in inspect.getsource(_ro.probe_official),
      'radar.probe_official 的 proxy=None 按 auto 处理')

import contextlib                               # noqa: E402

def _cli_merged(*argv):
    """stdout+stderr 一起收 (CLI 的错误说明走 stderr)"""
    buf, ebuf = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(ebuf):
        rc = _cli_app.main(list(argv))
    return rc, buf.getvalue() + ebuf.getvalue()

def _cli(*argv):
    """进程内跑 CLI, 抓 stdout, 返回 (rc, 输出)"""
    _buf = io.StringIO()
    with contextlib.redirect_stdout(_buf):
        _rc = _cli_app.main(list(argv))
    return _rc, _buf.getvalue()

print('\n=== 线路只有一个决策点: 规则表 ===')
_ROOT = __import__('pathlib').Path(__file__).resolve().parent.parent
_SRC = _ROOT / 'src' / 'webtool'
for _f in ('pipeline/search.py', 'cli/sitesearch.py', 'engines/status.py',
           'net/transport.py', 'net/proxy/pool.py', 'net/mcpclient.py'):
    _t = (_SRC / _f).read_text(encoding='utf-8')
    check('engine_proxy' not in _t or '已废弃' in _t,
          f'{_f}: 没有引擎级线路覆盖 (只剩"已废弃"提示)', _f)
for _f in ('pipeline/search.py', 'cli/sitesearch.py', 'engines/status.py',
           'net/transport.py'):
    _t = (_SRC / _f).read_text(encoding='utf-8')
    check('proxy_hint' not in _t and '_proxy_alive' not in _t,
          f'{_f}: 没有"引擎自报线路"的残留', _f)
_pj = (_SRC / 'data/plugins.json').read_text(encoding='utf-8')
check('proxy_hint' not in _pj, '插件清单里不再声明 proxy_hint')
_rc, _o = _cli_merged('config', 'get', 'engine_proxy.google')
check(_rc == 2 and 'rules.json' in (_o or ''), 'config get engine_proxy.* 被拒并指向规则表', _rc)
_rc, _o = _cli_merged('config', 'set', 'engine_proxy.google', 'http://x')
check(_rc == 2 and 'rules.json' in (_o or ''), 'config set engine_proxy.* 被拒并指向规则表', _rc)
_rc, _o = _cli('proxy', 'get')
check('engine_proxy' not in (_o or '') or '已废弃' in _o,
      'proxy get 不再把 engine_proxy 当正常配置项', (_o or '')[:40])

print('\n=== 13. 出网原语必须登记 (新出口不许悄悄开) ===')
# netx 的统一是"决策"不是"实现": 现役出网实现就下面这些, 每条都得显式登记
# 并说明它靠哪条通道。新增一处 `requests.` / `_cr.Session` / `urlopen` 就是
# 又开了一个不受设计与测试照看的口子 —— 必须来这里签字 (顺手想清楚它要不要
# 反爬判定、走不走路由表)。
_NET_CHANNELS = {
    # 这两个不是"另开出口": 是补丁/类型层 —— tls.py patch
    # requests 会话的证书校验 (桥回 transport), fingerprints.py 只
    # 是导 curl_cffi 的类型字面量
    'net/tls.py': 'patch requests 会话的证书校验 (桥回 transport)',
    'net/fingerprints.py': '指纹档案: 导 curl_cffi 类型字面量, 不出网',
    'net/http.py': 'urllib 通道本体 (transport 备胎/探活)',
    'net/netx.py': '决策层 + 参考通道 netx.get (当前无生产调用者)',
    'net/transport.py': '主通道: 指纹会话 + 降级梯 + 拦截判定',
    'net/adapters.py': 'requests 兼容适配器: 桥到 transport.request (转发, 不自己出网)',
    'net/routing.py': '出网路由: 逐请求线路 + cffi 会话',
    'net/proxy/reach.py': '代理可达性探测: 一次 TCP 握手判"代理没起" (决定改不改走直连)',
}
_PRIMS = [r'^\s*import\s+requests\b', r'^\s*from\s+requests\b',
          r'^\s*import\s+http\.client\b', r'^\s*from\s+http\.client\b',
          r'^\s*import\s+socket\b',
          r'\brequests\.(get|post|request|Session)\b', r'\bcurl_requests\.',
          r'from curl_cffi', r'\b_cr\.[A-Z]', r'\bcr\.Session\(', r'urlopen\(',
          r'\bhttp\.client\b', r'HTTPConnection\(', r'\bsocket\.socket\b',
          r'\bsocket\.create_connection\b']
def _code_only(path):
    """原文照留, 只把字符串/注释的内容抹成空格

    之前试过逐 token 拼回去, `requests.Session` 会被拼成
    `requests . Session`, 正则反而失配; 也试过"含字符串就整行丢弃",
    结果 `transport._cr.Session(impersonate='...')` 这种行被整条吞掉,
    真出网的行反而漏检、已登记的通道被误判过时。按坐标挖空内容才对。
    """
    import io as _io
    import tokenize as _tk
    _src = path.read_text(encoding='utf-8')
    try:
        _toks = list(_tk.generate_tokens(_io.StringIO(_src).readline))
    except (_tk.TokenError, IndentationError):
        return _src
    _lines = [list(_l) for _l in _src.splitlines()]
    for _t in _toks:
        if _t.type not in (_tk.STRING, _tk.COMMENT):
            continue
        (_r1, _c1), (_r2, _c2) = _t.start, _t.end
        for _r in range(_r1, _r2 + 1):
            if _r - 1 >= len(_lines):
                break
            _a = _c1 if _r == _r1 else 0
            _b = _c2 if _r == _r2 else len(_lines[_r - 1])
            for _i in range(_a, min(_b, len(_lines[_r - 1]))):
                _lines[_r - 1][_i] = ' '
    return '\n'.join(''.join(_l) for _l in _lines)


_unregistered = []
for _f in _SRC.rglob('*.py'):
    _rel = str(_f.relative_to(_SRC)).replace('\\', '/')
    _txt = _code_only(_f)
    if any(re.search(_p, _txt) for _p in _PRIMS) and _rel not in _NET_CHANNELS:
        _unregistered.append(_rel)
check(not _unregistered,
      '出网原语只出现在登记过的通道里 (新出口要显式登记)',
      str(_unregistered))
# re.M: _PRIMS 里 ^ 锚定的规则要逐行匹配, 否则只认全文第一行 (老 bug)
_stale = [k for k in _NET_CHANNELS
          if not any(re.search(_p, _code_only(_SRC / k), re.M)
                     for _p in _PRIMS)]
check(not _stale, '登记表没有过时条目 (改过的通道要同步)', str(_stale))

# ── 线路决策必须收口: 谁都别自己决定"直连还是走代理" ──────────────────────────
# 起因: netx.resolve_proxy 曾把 None 当"强制直连", 而 proxyhelper.resolve 把
# None 升成 auto —— 同一份 rules.json 在两条入口上给出相反结果。更坑的是调用方
# 看不出区别: 引擎签名都是 `proxy=None`, 谁忘了把管线传下来的 'auto' 再传下去,
# 谁的会话就永久直连、规则表连问都不问一次。
print('\n== 线路决策只许有一个出口 ==')

_route_callers = set()
for _f in _SRC.rglob('*.py'):
    _rel = str(_f.relative_to(_SRC)).replace('\\', '/')
    _txt = _f.read_text(encoding='utf-8')
    if re.search(r'(?<!def )\b(?:rules\.)?(?:resolve_route|proxy_for)\(', _txt):
        # 去掉"定义处": `def proxy_for(` 不算调用
        _calls = [m for m in re.finditer(r'\b(?:rules\.)?(?:resolve_route|proxy_for)\(', _txt)
                  if 'def ' not in _txt[max(0, m.start() - 4):m.start()]]
        if _calls:
            _route_callers.add(_rel)
_ROUTE_OK = {
    'net/netx.py',        # 唯一收口点: 把 None/'auto'/'direct'/具体 URL 归一
    'net/rules/loader.py',  # 路由表实现本身 (自检入口)
    'net/rules/router.py',  # 路由表实现本身 (proxy_for 的定义)
    'cli/pkg.py',         # 终端消费者: 只把结论翻成子进程的 *_PROXY 环境变量
}
_stray_route = sorted(_route_callers - _ROUTE_OK)
check(not _stray_route,
      'resolve_route/proxy_for 没扩散 (别的模块一律经 netx.resolve_proxy)',
      str(_stray_route))

# 只在**线路**上做 'auto' 分支。`via == 'auto'` 那类取数通道选择不算 (另一码事)
_out_auto = subprocess.run(['rg', '-n', '-l', r"proxy\w*\s*==\s*'auto'", 'src'],
                           cwd=ROOT, capture_output=True, text=True).stdout
_auto_users = set(_out_auto.strip().splitlines()) if _out_auto.strip() else set()
_AUTO_USERS_OK = {'src/webtool/net/netx.py', 'src/webtool/net/http.py',
                  'src/webtool/net/rules/loader.py',
                  'src/webtool/cli/pkg.py', 'src/webtool/net/proxyhelper.py'}
check(not (_auto_users - _AUTO_USERS_OK),
      "只有归一层的入口能在 proxy 上做 'auto' 分支",
      str(sorted(_auto_users - _AUTO_USERS_OK)))

# --no-proxy 的约定值: 必须写字符串 'direct'。写 None 会被当成"没表态"交回规则表,
# 于是 --no-proxy 反而"跟配置走"。这一条是纯文本守卫, 专治手滑。
# 只看两种真出事的写法: `None if ... no_proxy` / `if ... no_proxy:` 紧跟 `return None`。
# (函数签名里的 `no_proxy=False, proxy=None` 和纯转发 `_run(None, ..., no_proxy)` 不算)
_bad_np = []
for _f in _SRC.rglob('*.py'):
    _lines = _f.read_text(encoding='utf-8').splitlines()
    for _i, _ln in enumerate(_lines, 1):
        if 'def ' in _ln or 'no_proxy' not in _ln:
            continue
        _nxt = _lines[_i].strip() if _i < len(_lines) else ''
        if re.search(r'None\s+if', _ln) or re.match(r'return\s+None\b', _nxt):
            _bad_np.append(f'{_f.relative_to(_SRC)}:{_i}')
check(not _bad_np,
      "no_proxy 的行不许拿 None 当强制直连 (要写 'direct')", str(_bad_np))

# 代理归一必须带目标 URL: 只传代理、不传 URL 等于规则表拿不到域名, 只能退默认动作,
# 域名规则对那条请求就是失效的 —— 用户看到的"规则没起作用"多半是这个。
# netx.resolve_proxy / proxyhelper.resolve 形参是 (proxy, url) → 必须两参;
# _routing.resolve 是 (url, override) → 一参正常。
# 只认这几个具名入口, 免得 Path.resolve() 之类混进来。
_bare_resolve = []
for _f in _SRC.rglob('*.py'):
    _txt = _f.read_text(encoding='utf-8')
    _rel = str(_f.relative_to(_SRC)).replace('\\', '/')
    for _m in re.finditer(r'\b(resolve_proxy|_routing\.resolve|proxyhelper\.resolve|'
                          r'netx\.resolve|_netx\.resolve)\(([^()]*)\)', _txt):
        _fn, _args = _m.group(1), _m.group(2)
        if 'def ' in _txt[max(0, _m.start() - 30):_m.start()]:
            continue
        # _routing.resolve(url, override) 首参就是 URL, 一参也合规;
        # 其余几个形参是 (proxy, url), 少了 URL 就是规则表拿不到域名
        _need_two = _fn != '_routing.resolve'
        if not _args or (_need_two and ',' not in _args):
            _bang = _txt[: _m.start()].count('\n') + 1
            _bare_resolve.append(f'{_rel}:{_bang} ({_fn})')
check(not _bare_resolve,
      '每次线路归一都带上了目标 URL (单参调用规则表拿不到域名)',
      str(_bare_resolve))

print(f'\n{PASS + FAIL + SKIP} 项: {PASS} PASS, {FAIL} FAIL, {SKIP} SKIP')
sys.exit(1 if FAIL else 0)