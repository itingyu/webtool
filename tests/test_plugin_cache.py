"""plugins.Registry.items 的缓存语义 (性能优化带来的两个坑)

一次 search 里这张表要被问几十次, 所以 ResultSet 带缓存。缓存引入过两个
真实 bug, 这里各钉一条:

1. `enabled_only=False` 必须给出 `enabled: false` 的条目 —— 它是"哪些被
   显式停用"的唯一信息来源。把两种模式都过滤掉的话, 内置拦截器停不掉。
2. 缓存里必须存**全表**。若把 enabled_only=True 过滤后的结果存进缓存,
   之后 enabled_only=False 的调用就永远看不到停用条目 (谁先调谁决定结果)。
"""
import json
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix='webtool-pcache-')
os.environ['WEBTOOL_DIR'] = TMP
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from webtool.core import config_data, plugins          # noqa: E402

FAIL = []
N = [0]


def check(cond, msg, detail=''):
    N[0] += 1
    if cond:
        print('PASS %s' % msg)
    else:
        FAIL.append(msg)
        print('FAIL %s  %s' % (msg, detail))


def write_user(entry):
    with open(os.path.join(TMP, 'plugins.json'), 'w', encoding='utf-8') as f:
        json.dump({'interceptor': entry}, f)
    config_data.invalidate()


write_user({'captcha': {'module': 'webtool.net.captcha:CaptchaInterceptor',
                        'enabled': False}})

# 关键顺序: 先问一次 enabled_only=True (会写缓存), 再问 False
only_on = plugins.table('interceptor')                       # 默认 enabled_only=True
check('captcha' not in only_on, 'enabled_only=True 不含停用条目', str(sorted(only_on)))

all_ = plugins.table('interceptor', enabled_only=False)
check('captcha' in all_, 'enabled_only=False 保留停用条目', str(sorted(all_)))
check(all_.get('captcha', {}).get('enabled') is False,
      'enabled_only=False 的条目带 enabled=False 标记',
      str(all_.get('captcha')))

# 反向顺序也要成立 (先 False 再 True)
write_user({'captcha': {'module': 'webtool.net.captcha:CaptchaInterceptor',
                        'enabled': False}})
all2 = plugins.table('interceptor', enabled_only=False)
only2 = plugins.table('interceptor')
check('captcha' in all2 and 'captcha' not in only2,
      '两种查询顺序结果一致 (缓存不串味)',
      '%s / %s' % (sorted(all2), sorted(only2)))

# 返回的字典不能被调用方就地改坏缓存
all2['__probe__'] = {'fn': None}
all3 = plugins.table('interceptor', enabled_only=False)
check('__probe__' not in all3, 'table() 返回副本, 改了不污染缓存', str(sorted(all3)))

# 改配置后缓存要失效
write_user({'captcha': {'module': 'webtool.net.captcha:CaptchaInterceptor'}})
check('captcha' in plugins.table('interceptor'), 'invalidate 后重新读到启用状态')

print()
if FAIL:
    print('%d PASS, %d FAIL' % (N[0] - len(FAIL), len(FAIL)))
    for f in FAIL:
        print('  FAIL:', f)
    sys.exit(1)
print('%d PASS, 0 FAIL' % N[0])
