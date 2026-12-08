#!/usr/bin/env python3
"""同步发布版本；prepare在成功CI之后自动递增，stamp写入不可混淆的构建身份。"""
import argparse
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
VERSION_RE = re.compile(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)')
FILES = ['VERSION', 'backend/app/version.py', 'frontend/package.json', 'frontend/package-lock.json',
         'frontend/public/version.json', 'frontend/public/manual.html', 'packaging/version_win.txt']


def parse_version(value):
    if not VERSION_RE.fullmatch(value):
        raise ValueError('版本必须是无前缀的主.次.补丁三段数字')
    result = tuple(map(int, value.split('.')))
    if any(n > 65535 for n in result):
        raise ValueError('版本分段超过Windows资源允许范围')
    return result


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, text=True).strip()


def choose_version(current, tags, head):
    """显式升级保留；同版本新提交补丁+1；已发布的同一提交重试不再递增。"""
    current_tuple = parse_version(current)
    versions = {tag: parse_version(tag[1:]) for tag in tags if tag.startswith('v') and VERSION_RE.fullmatch(tag[1:])}
    if not versions:
        return current, False
    latest = max(versions, key=versions.get)
    if current_tuple < versions[latest]:
        raise ValueError('源码版本落后于已发布版本，停止，须先同步分支')
    if current_tuple > versions[latest]:
        return current, False
    if tags.get('v'+current) == head:
        return current, True
    major, minor, patch = current_tuple
    next_version = f'{major}.{minor}.{patch+1}'
    parse_version(next_version)
    return next_version, False


def sync(root, version, released, *, write=True):
    parse_version(version); date.fromisoformat(released)
    updates = {'VERSION': version+'\n'}
    source = (root/'backend/app/version.py').read_text(encoding='utf-8')
    source, count = re.subn(r'^APP_VERSION = ".*"$', f'APP_VERSION = "{version}"', source, flags=re.M)
    source, count_date = re.subn(r'^RELEASE_DATE = ".*"$', f'RELEASE_DATE = "{released}"', source, flags=re.M)
    if count != 1 or count_date != 1:
        raise ValueError('后端版本标记缺失或不唯一')
    updates['backend/app/version.py'] = source
    for filename in ('frontend/package.json', 'frontend/package-lock.json'):
        data = json.loads((root/filename).read_text(encoding='utf-8'))
        data['version'] = version
        if 'packages' in data:
            data['packages']['']['version'] = version
        updates[filename] = json.dumps(data, ensure_ascii=False, indent=2)+'\n'
    updates['frontend/public/version.json'] = json.dumps(dict(version=version, released=released), indent=2)+'\n'
    manual, count = re.subn(r'适用系统版本 v\d+\.\d+\.\d+ · 备份格式', f'适用系统版本 v{version} · 备份格式', (root/'frontend/public/manual.html').read_text(encoding='utf-8'))
    if count != 1:
        raise ValueError('手册适用版本标记缺失或不唯一')
    updates['frontend/public/manual.html'] = manual
    win = (root/'packaging/version_win.txt').read_text(encoding='utf-8')
    numbers = ', '.join(version.split('.'))+', 0'
    for field in ('filevers', 'prodvers'):
        win, count = re.subn(field+r'=\([0-9, ]+\)', field+'=('+numbers+')', win)
        if count != 1:raise ValueError('Windows版本资源标记异常')
    for field in ('FileVersion', 'ProductVersion'):
        win, count = re.subn(r"('"+field+r"', ')[0-9.]+('\))", r'\g<1>'+version+r'.0\2', win)
        if count != 1:raise ValueError('Windows版本字符串标记异常')
    updates['packaging/version_win.txt'] = win
    changed = [name for name, text in updates.items() if not (root/name).exists() or (root/name).read_text(encoding='utf-8') != text]
    if write:
        for name in changed:(root/name).write_text(updates[name], encoding='utf-8')
    return changed


def stamp(root, commit):
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('构建提交必须是完整40位Git提交')
    meta = json.loads((root/'frontend/public/version.json').read_text(encoding='utf-8'))
    if meta['version'] != (root/'VERSION').read_text(encoding='utf-8').strip():
        raise ValueError('版本元数据不同步，拒绝生成构建身份')
    meta['build_commit'] = commit
    for name in ('backend/app/build_info.json', 'frontend/public/build-info.json'):
        (root/name).write_text(json.dumps(meta, indent=2)+'\n', encoding='utf-8')
    return meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check', 'sync', 'prepare', 'stamp'])
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--version')
    # 发布日按北京时间；Windows构建机不要求额外安装IANA tzdata。
    parser.add_argument('--date', default=datetime.now(timezone(timedelta(hours=8))).date().isoformat())
    parser.add_argument('--commit')
    parser.add_argument('--github-output', type=Path)
    args = parser.parse_args(); root = args.root.resolve()
    if args.action == 'stamp':
        print(json.dumps(stamp(root, args.commit or git(root, 'rev-parse', 'HEAD'))));return
    current = (root/'VERSION').read_text(encoding='utf-8').strip()
    if args.action == 'check':
        released = re.search(r'^RELEASE_DATE = "(.*)"$', (root/'backend/app/version.py').read_text(encoding='utf-8'), re.M)[1]
        changed = sync(root, current, released, write=False)
        spec = (root/'packaging/cw.spec').read_text(encoding='utf-8')
        if any(f'"{key}": VERSION' not in spec for key in ('CFBundleShortVersionString', 'CFBundleVersion')):
            changed.append('packaging/cw.spec')
        if changed:raise ValueError('版本/日期未同步：'+', '.join(changed))
        print('版本、日期、锁文件及Windows/macOS安装包标记一致');return
    already = False
    if args.action == 'prepare':
        head = git(root, 'rev-parse', 'HEAD')
        tags = {tag: git(root,'rev-parse',tag+'^{commit}') for tag in git(root,'tag','--list','v*').splitlines()}
        version, already = choose_version(current, tags, head)
    else:
        version = args.version or current
    changed = [] if already else sync(root, version, args.date)
    result = dict(version=version, already_released=already, changed_files=changed)
    if args.github_output:
        with args.github_output.open('a') as out:
            out.write(f'version={version}\nneeds_commit={str(bool(changed)).lower()}\nalready_released={str(already).lower()}\n')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':main()
