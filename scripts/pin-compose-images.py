#!/usr/bin/env python3
"""Atomic .env image pin after a verified CW2.0 deployment.

Other configuration, including secrets, is preserved without printing it.
"""

import os
import re
import sys
import tempfile
from pathlib import Path


def pin(path: Path, backend: str, frontend: str) -> None:
    for service, image in (("backend", backend), ("frontend", frontend)):
        if not re.fullmatch(
            rf"ghcr\.io/lsgoodlionel/cw2-{service}(?::(?:sha-[0-9a-f]{{7}}|v[0-9]+\.[0-9]+\.[0-9]+)|@sha256:[0-9a-f]{{64}})",
            image,
        ):
            raise ValueError("镜像必须使用本仓库不可变的提交或发布标签")
    if path.is_symlink() or not path.is_file():
        raise ValueError("配置文件不存在或为符号链接")
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    retained = [line for line in lines if not line.startswith(("BACKEND_IMAGE=", "FRONTEND_IMAGE="))]
    if retained and not retained[-1].endswith("\n"):
        retained[-1] += "\n"
    retained.extend((f"BACKEND_IMAGE={backend}\n", f"FRONTEND_IMAGE={frontend}\n"))
    fd, temp_name = tempfile.mkstemp(prefix=".cw2-images-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            target.writelines(retained)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("用法：pin-compose-images.py .env BACKEND_IMAGE FRONTEND_IMAGE")
    try:
        pin(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
    except (OSError, UnicodeError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
