"""只读检查原生备份；报告仅含成员名、摘要及文件身份，不输出正文。"""
import hashlib
import json
import os
import re
import stat


BASE_MEMBERS = frozenset({
    'database.dump', 'uploads.tar', 'application.zip', '.env', 'docker-compose.yml',
    '.deployed_sha', 'VERSION', 'database-before.json', 'files-before.json',
})
HEX = re.compile(r'[0-9a-f]{64}')


def required_members(state):
    required = set(BASE_MEMBERS)
    if 'docker-compose.override.yml' in state.get('config_hashes', {}):
        required.add('docker-compose.override.yml')
    if state.get('journal'):
        required.add('journal-before.json')
    return required


def fingerprint(info):
    return {'device': info.st_dev, 'inode': info.st_ino, 'size': info.st_size,
            'mtime_ns': info.st_mtime_ns, 'ctime_ns': info.st_ctime_ns}


def inspect_member(directory_fd, name, *, read_marker=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    # Diagnostic reads do not update atime on Linux. They never rewrite registered files.
    flags |= getattr(os, 'O_NOATIME', 0)
    result = {'name': name}
    body = None
    try:
        with os.fdopen(os.open(name, flags, dir_fd=directory_fd), 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                return dict(result, status='not_regular'), body
            result['before'] = fingerprint(before)
            digest = hashlib.sha256()
            if read_marker:
                body = stream.read(131073)
                if len(body) > 131072:
                    return dict(result, status='marker_too_large'), None
                digest.update(body)
            else:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            result['actual_sha256'] = digest.hexdigest()
            after = fingerprint(os.fstat(stream.fileno()))
        current = fingerprint(os.stat(name, dir_fd=directory_fd, follow_symlinks=False))
        result['after'] = current
        result['status'] = 'read' if result['before'] == after == current else 'changed_during_check'
    except FileNotFoundError:
        result['status'] = 'disappeared_during_check' if 'before' in result else 'missing'
    except OSError:
        result['status'] = 'unreadable_or_unsafe'
    return result, body


def describe_backup(directory, required, *, owner, registered_checksums=None):
    report = {'status': 'failed', 'reason': 'backup_manifest_incomplete', 'members': []}
    meta = None
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        report['reason'] = 'backup_directory_unreadable_or_unsafe'
        return report, meta
    try:
        first, body = inspect_member(directory_fd, 'complete.json', read_marker=True)
        report['registration'] = first
        if first['status'] != 'read':
            return report, meta
        try:
            meta = json.loads(body)
            checksums = meta['checksums']
            if (meta['owner'] != owner or not isinstance(checksums, dict) or set(checksums) != required
                    or any(not isinstance(value, str) or not HEX.fullmatch(value) for value in checksums.values())):
                return report, meta
        except (ValueError, KeyError, TypeError):
            return report, meta
        digest = hashlib.sha256(json.dumps(checksums, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        report['registered_checksums_sha256'] = digest
        for name in sorted(required):
            row, _ = inspect_member(directory_fd, name)
            row['expected_sha256'] = checksums[name]
            if row['status'] == 'read':
                row['status'] = 'match' if row['actual_sha256'] == checksums[name] else 'checksum_mismatch'
            report['members'].append(row)
        last, _ = inspect_member(directory_fd, 'complete.json', read_marker=True)
        report['registration_after'] = last
        if first != last or (registered_checksums and registered_checksums != digest):
            report['reason'] = 'backup_registration_changed'
        elif any(row['status'] != 'match' for row in report['members']):
            report['reason'] = 'backup_checksum_mismatch'
        else:
            report.update(status='passed', reason=None)
        return report, meta
    finally:
        os.close(directory_fd)
