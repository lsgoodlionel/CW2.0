"""只读结构化预览：不解压落盘、不执行内容，限制归档和解码大小。"""
import csv
import io
import json
import re
import stat
import zipfile
import zlib
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

MAX_ARCHIVE = 32 * 1024 * 1024
MAX_ENTRIES = 200
MAX_TOTAL = 64 * 1024 * 1024
MAX_ENTRY = 10 * 1024 * 1024
MAX_TEXT = 2 * 1024 * 1024
TEXT_EXT = {'.json', '.csv', '.txt', '.log', '.xml'}
BINARY_TYPES = {'.pdf':'application/pdf', '.png':'image/png', '.jpg':'image/jpeg',
                '.jpeg':'image/jpeg', '.gif':'image/gif', '.webp':'image/webp'}


def display_name(info):
    if not info.flag_bits & 0x800:
        try:
            return info.filename.encode('cp437').decode('gb18030')
        except UnicodeError:
            pass
    return info.filename


def blocked(info):
    name = info.filename.replace('\\', '/')
    mode = info.external_attr >> 16
    if (name.startswith('/') or re.match(r'^[A-Za-z]:', name)
            or '..' in PurePosixPath(name).parts or '\x00' in name or stat.S_ISLNK(mode)):
        return '不安全路径或符号链接，仅保留原包下载'
    if info.flag_bits & 1:
        return '加密文件不支持在线预览'
    if info.file_size > MAX_ENTRY or (info.file_size > 1024 * 1024 and info.file_size > max(1, info.compress_size) * 200):
        return '文件大小或压缩率超过预览限制'
    if info.is_dir():
        return '目录'
    if Path(name).suffix.lower() not in TEXT_EXT | BINARY_TYPES.keys():
        return '此格式请下载原包查看，不递归打开压缩包'
    return ''


def archive(path):
    if path.stat().st_size > MAX_ARCHIVE:
        raise HTTPException(413, 'ZIP超过32MB在线预览上限，请下载原文件')
    try:
        z = zipfile.ZipFile(path)
        items = z.infolist()
        if len(items) > MAX_ENTRIES or sum(i.file_size for i in items) > MAX_TOTAL:
            z.close()
            raise HTTPException(413, 'ZIP文件数超过200或展开总大小超过64MB，请下载原文件')
        return z, items
    except (zipfile.BadZipFile, OSError, UnicodeError, ValueError):
        raise HTTPException(422, 'ZIP文件损坏或格式不正确，无法预览') from None


def read_member(path, index):
    z, items = archive(path)
    with z:
        if index < 0 or index >= len(items):
            raise HTTPException(404, '压缩包内文件不存在')
        info = items[index]
        reason = blocked(info)
        if reason:
            raise HTTPException(422, reason)
        try:
            with z.open(info) as f:
                raw = f.read(MAX_ENTRY + 1)
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError, zlib.error):
            raise HTTPException(422, '压缩包内文件无法读取或校验失败') from None
        if len(raw) > MAX_ENTRY:
            raise HTTPException(413, '包内文件超过10MB预览上限')
        return display_name(info), raw


def text_view(name, raw):
    if len(raw) > MAX_TEXT:
        raise HTTPException(413, '文本超过2MB预览上限，请下载原文件')
    text = None
    encoding = ''
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeError:
            pass
    if text is None or '\x00' in text:
        raise HTTPException(422, '文本编码不受支持，请下载原文件')
    ext = Path(name).suffix.lower()
    if ext == '.json':
        try:
            # 原始数值（长交易号、小数精度）保留为字面字符串，不经过JS浮点转化。
            value = json.loads(text, parse_int=str, parse_float=str,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            stack = [(value, 0)]
            count = 0
            while stack:
                item, depth = stack.pop()
                count += 1
                if depth > 32 or count > 20000:
                    raise HTTPException(413, 'JSON层级超过32或内容项过多，请下载原文件')
                if isinstance(item, dict):
                    stack.extend((v, depth + 1) for v in item.values())
                elif isinstance(item, list):
                    stack.extend((v, depth + 1) for v in item)
            pretty = json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8', 'backslashreplace').decode('utf-8')
        except (ValueError, RecursionError):
            raise HTTPException(422, 'JSON格式不正确或层级过深，请下载原文件核对') from None
        return dict(kind='json', name=name, text=pretty, encoding=encoding,
                    notice='为保留交易号与金额精度，数值按原始字面内容展示；原始文件下载不变')
    if ext == '.csv':
        rows = []
        try:
            for row in csv.reader(io.StringIO(text)):
                if len(rows) >= 1000:
                    return dict(kind='table', name=name, rows=rows, truncated=True, encoding=encoding)
                if len(row) > 100:
                    raise HTTPException(413, 'CSV列数超过100，请下载原文件')
                rows.append(row)
        except csv.Error:
            raise HTTPException(422, 'CSV格式无法解析，请下载原文件') from None
        return dict(kind='table', name=name, rows=rows, truncated=False, encoding=encoding)
    return dict(kind='text', name=name, text=text, encoding=encoding)


def data(path, name, index=None):
    if index is None and Path(name).suffix.lower() == '.zip':
        z, items = archive(path)
        with z:
            return dict(kind='archive', name=name, entries=[dict(index=n, name=display_name(i),
                size=i.file_size, compressed_size=i.compress_size, reason=blocked(i),
                previewable=not blocked(i)) for n, i in enumerate(items)],
                notice='官方原包只读预览，不解压保存、不修改附件；同日账单可能包含多笔交易，请核对本凭证对应行')
    if index is not None:
        name, raw = read_member(path, index)
    else:
        if path.stat().st_size > MAX_TEXT:
            raise HTTPException(413, '文本超过2MB预览上限，请下载原文件')
        raw = path.read_bytes()
    if Path(name).suffix.lower() in BINARY_TYPES:
        return dict(kind='binary', name=name, mime=BINARY_TYPES[Path(name).suffix.lower()])
    if Path(name).suffix.lower() not in TEXT_EXT:
        raise HTTPException(415, '该格式不支持结构化预览，请下载原文件')
    return text_view(name, raw)


def binary_member(path, index):
    name, raw = read_member(path, index)
    ext = Path(name).suffix.lower()
    matches = {'.pdf':raw.startswith(b'%PDF-'), '.png':raw.startswith(b'\x89PNG\r\n\x1a\n'),
        '.jpg':raw.startswith(b'\xff\xd8\xff'), '.jpeg':raw.startswith(b'\xff\xd8\xff'),
        '.gif':raw.startswith((b'GIF87a', b'GIF89a')),
        '.webp':raw.startswith(b'RIFF') and raw[8:12] == b'WEBP'}
    if not matches.get(ext):
        raise HTTPException(415, '包内文件内容与支持的PDF/图片格式不符')
    return raw, BINARY_TYPES[ext]
