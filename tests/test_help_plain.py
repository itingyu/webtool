"""所有 help 必须是纯文本: 不带 ANSI 颜色, 不带 rich 面板边框/标记"""
import os
import re
import subprocess
import sys

BAD = re.compile(r'\x1b\[|[\u2500-\u257f]|\[/?(?:bold|cyan|green|yellow|red|dim|italic)\]')

CASES = [
    [], ['search'], ['site'], ['fetch'], ['crawl'], ['rank'],
    ['feed'], ['feed', 'get'], ['feed', 'sources'],
    ['proxy'], ['pkg'], ['mcp'], ['plugins'], ['config'], ['render'],
    ['upgrade'], ['uninstall'], ['intercept-log'],
]
LLM_CASES = [['ask'], ['zen'], ['zen', 'chat']]


def run(args, llm=False):
    env = dict(os.environ)
    if llm:
        env['WEBTOOL_LLM'] = 'on'
    p = subprocess.run([sys.executable, '-m', 'webtool', *args],
                       capture_output=True, text=True, timeout=60, env=env)
    return p.returncode, (p.stdout or '') + (p.stderr or '')


def check(name, text):
    m = BAD.search(text)
    assert not m, f'{name}: 发现 rich/ANSI 痕迹 {m.group(0)!r}'
    assert text.strip(), f'{name}: 没有输出'
    print('PASS', name)


def main():
    for args in CASES:
        name = ' '.join(args) or '(顶层)'
        rc, out = run(args + ['-h'])
        assert rc == 0, f'{name}: -h 退出码 {rc}'
        check(name + ' -h', out)
    # 大模型命令已移除: 帮助里不该再出现, 调用应报未知命令
    rc, out = run([])
    assert rc == 0 and 'ask' not in out and 'zen' not in out, \
        '帮助不应出现 ask/zen'
    print('PASS 顶层帮助不含已移除的 ask/zen')
    for c in ('ask', 'zen'):
        rc, out = run([c])
        assert rc != 0, f'{c}: 已移除的命令不该执行成功 (rc={rc})'
        assert 'ask' not in out.split('No such command')[0] or rc != 0
        print('PASS %s 已移除 (rc=%d)' % (c, rc))
    for args in ([], ['search']):
        name = ' '.join(args) or '(顶层)'
        rc, out = run(args)
        assert rc == 0, f'{name}: 无参数退出码 {rc}'
        check(name + ' 无参数', out)
    print('\nALL PASS')


if __name__ == '__main__':
    main()
