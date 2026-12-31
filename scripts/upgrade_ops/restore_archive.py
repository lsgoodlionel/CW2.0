"""Receive a registered archive in an isolated container and verify before extracting."""
import hashlib
import json
from pathlib import Path
import sys
import tarfile
import tempfile


class RejectedArchive(ValueError):
    """A static reason safe to include in diagnostics."""


def restore(source, destination, expected_size, expected_sha256):
    chunk_size = 1024 * 1024
    # This scratch file is private to the disposable container. The source backup is never mounted.
    with tempfile.TemporaryFile() as archive:
        digest = hashlib.sha256()
        count = 0
        for chunk in iter(lambda: source.read(chunk_size), b''):
            count += len(chunk)
            if count > expected_size:
                raise RejectedArchive('uploads_archive_size_mismatch')
            digest.update(chunk)
            archive.write(chunk)
        if count != expected_size or digest.hexdigest() != expected_sha256:
            raise RejectedArchive('uploads_archive_input_mismatch')
        archive.seek(0)
        if hashlib.file_digest(archive, 'sha256').hexdigest() != expected_sha256:
            raise RejectedArchive('uploads_archive_staged_mismatch')
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode='r:') as bundle:
            members = bundle.getmembers()
            if any(not (member.isfile() or member.isdir()) or member.name.startswith('/')
                   or '..' in Path(member.name).parts for member in members):
                raise RejectedArchive('unsafe_backup_tar')
            bundle.extractall(destination, members=members, filter='data')
    return {'sha256':expected_sha256,'bytes':count}


def main():
    try:
        result = restore(sys.stdin.buffer, '/dst', int(sys.argv[1]), sys.argv[2])
    except RejectedArchive as error:
        print(error.args[0], file=sys.stderr)
        return 1
    except (tarfile.TarError, OSError, ValueError):
        print('uploads_archive_unreadable_or_extract_failed', file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__=='__main__':
    sys.exit(main())
