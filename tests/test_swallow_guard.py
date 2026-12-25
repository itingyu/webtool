"""静默吞异常要有交代 (except → pass/continue 必须写明为什么可以吞)

`except ...: pass` 里绝大多数是合理设计 (close 关不掉就算了、gzip 解不开用
原字节、探测失败当没有)。问题不在"吞", 而在**没有一行说明**时, 后来的人
分不清"想清楚了"和"写漏了" —— 而前者正是最容易被顺手改成真 bug 的地方。

规则: 函数体只有 pass/continue 的 except, 该 except 行或上方 3 行注释里要有
`noqa: BLE001` (或 `# 吞:`)。历史遗留走基线 (`tests/swallow_baseline.txt`),
只拦**新增**的; 老代码改到哪一片就顺便清哪一片, 不在一次提交里大改 100 处。

基线键用 `相对路径::外层限定名` 而不是行号 —— 行号一改就全漂, 基线会变成
"改格式化就报错", 那样的守卫没人愿意维护。同一个函数里新增第二处也不会被
基线放过: 基线记的是"该函数里有几处没交代"。
"""
import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent / 'src'
BASELINE = pathlib.Path(__file__).resolve().parent / 'swallow_baseline.txt'

# 目录级豁免: "失败就当没有"是业务语义本身, 不是疏漏
_EXEMPT_DIRS = ('webtool/radar/', 'webtool/feeds/')


def _excused(lines, node):
    window = lines[max(0, node.lineno - 4):node.lineno]
    text = '\n'.join(window)
    return 'BLE001' in text or '# 吞:' in text


def scan():
    """返回 {基线键: 处数}"""
    found = {}
    for path in sorted(ROOT.rglob('*.py')):
        rel = str(path.relative_to(ROOT))
        if any(rel.startswith(d) for d in _EXEMPT_DIRS):
            continue
        src = path.read_text(encoding='utf-8')
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        lines = src.splitlines()

        def walk(node, scope):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                     ast.ClassDef)):
                    walk(child, child.name)
                elif isinstance(child, ast.ExceptHandler):
                    if (len(child.body) == 1
                            and isinstance(child.body[0], (ast.Pass, ast.Continue))
                            and not _excused(lines, child)):
                        key = '%s::%s' % (rel, scope or '<module>')
                        found[key] = found.get(key, 0) + 1
                    walk(child, scope)
                else:
                    walk(child, scope)

        walk(tree, '')

    # 文件名本身含 :: 时无歧义; 排序稳定便于 diff
    return dict(sorted(found.items()))


def load_baseline():
    if not BASELINE.exists():
        return {}
    out = {}
    for line in BASELINE.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, _, cnt = line.rpartition(' ')
        out[key] = int(cnt)
    return out


def main():
    found = scan()
    base = load_baseline()
    regress = []
    for key, cnt in found.items():
        allowed = base.get(key, 0)
        if cnt > allowed:
            regress.append('%s  新增 %d 处 (基线允许 %d)'
                           % (key, cnt - allowed, allowed))

    if regress:
        print('以下位置的静默吞异常没有交代, 且超出基线:')
        for r in regress:
            print('  ' + r)
        print('\n在 except 行加 `# noqa: BLE001 理由`, 或写清为什么可以吞。')
        print('确实该新增豁免, 就更新 tests/swallow_baseline.txt。')
        return 1

    total = sum(found.values())
    base_total = sum(base.values())
    print('PASS 静默吞异常未超基线 (当前 %d 处, 基线 %d 处)' % (total, base_total))
    stale = base_total - total
    if stale > 0:
        print('  提示: 基线比实际多 %d 处, 可以重新生成基线收窄它' % stale)
    return 0


if __name__ == '__main__':
    sys.exit(main())
