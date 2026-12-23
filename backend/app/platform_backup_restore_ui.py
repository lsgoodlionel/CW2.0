"""Local, one-archive browser entry point for an isolated recovery rehearsal."""
import argparse
import getpass
import hmac
import os
import shutil
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import URL, create_engine, event
from starlette.concurrency import run_in_threadpool

from app.platform_backup_restore import restore
from app.version import APP_VERSION

PORT = 18742
ORIGIN = f"http://127.0.0.1:{PORT}"
LIMIT = 3 * 1024**3
PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>CW2.0 本机隔离恢复</title>
<h1>CW2.0 本机隔离恢复</h1>
<p>选择与本程序版本一致的全平台加密备份。恢复只写入启动时指定的新本机目录，
生成独立的 SQLite 数据库和附件，不会写入运行中的平台。恢复私钥由本机工具从指定文件读取。</p>
<label>全平台加密备份 <input id="archive" type="file" required></label>
<label>本机访问口令 <input id="access" type="password" autocomplete="off" required></label>
<button id="start" type="button">恢复到新本机目录</button>
<p id="result" role="status" aria-live="polite"></p>
<script src="/restore.js"></script></html>"""

SCRIPT = """'use strict';
const input = document.getElementById('archive');
const access = document.getElementById('access');
const button = document.getElementById('start');
const status = document.getElementById('result');
button.addEventListener('click', async () => {
  const file = input.files[0];
  if (!file) { status.textContent = '请先选择加密备份文件'; return; }
  const code = access.value;
  if (!code) { status.textContent = '请输入启动时设置的本机访问口令'; return; }
  button.disabled = true;
  status.textContent = '正在上传到本机工具并校验恢复，请保留此页';
  try {
    const response = await fetch('/restore', {
      method: 'POST', headers: {'Content-Type': 'application/octet-stream', 'X-CW-Restore-Code': code}, body: file,
    });
    const result = await response.json();
    if (!response.ok) {
      status.textContent = result.detail;
      button.disabled = false;
      return;
    }
    access.value = '';
    status.textContent = `恢复成功：${result.tables} 张表、${result.rows} 行、${result.files} 个附件。外发已暂停。`;
  } catch {
    status.textContent = '无法确认恢复结果。请先核对本机工具终端和目标目录，再重新操作。';
  }
});"""


def create_app(destination, private_key, access_code):
    if os.getenv("CW_PLATFORM_RESTORE_ISOLATED") != "1":
        raise ValueError("请先显式启用本机隔离恢复")
    target = Path(destination).expanduser().resolve()
    key = Path(private_key).expanduser()
    if target.exists():
        raise ValueError("请选择尚未创建的本机恢复目录")
    if not key.is_file() or key.stat().st_mode & 0o077:
        raise ValueError("请选择权限为 600 的本机恢复私钥文件")
    if not access_code.isascii() or len(access_code) < 16 or not all(33 <= ord(char) <= 126 for char in access_code):
        raise ValueError("本机访问口令至少 16 位，使用可见英文字符且不要含空格")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    gate = threading.Lock()

    @app.middleware("http")
    async def local_only(request, call_next):
        if request.headers.get("host") != f"127.0.0.1:{PORT}":
            return HTMLResponse("仅允许从本机 127.0.0.1 打开", status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return PAGE.replace("<h1>CW2.0 本机隔离恢复</h1>", f"<h1>CW2.0 v{APP_VERSION} 本机隔离恢复</h1>")

    @app.get("/restore.js")
    async def script():
        return HTMLResponse(SCRIPT, media_type="text/javascript")

    def recover(source):
        target.mkdir(mode=0o700)
        database = target / "platform.sqlite3"
        try:
            database.touch(mode=0o600, exist_ok=False)
            engine = create_engine(URL.create("sqlite", database=str(database)))

            @event.listens_for(engine, "connect")
            def enforce_foreign_keys(connection, _record):
                connection.execute("PRAGMA foreign_keys=ON")

            try:
                result = restore(engine, source, key.read_bytes(), target / "uploads")
            finally:
                engine.dispose()
        except Exception:
            shutil.rmtree(target)
            raise
        return {name: result[name] for name in ("tables", "rows", "files", "external_delivery_paused")}

    @app.post("/restore")
    async def upload(request: Request):
        if request.headers.get("origin") != ORIGIN or request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(403, "请使用本机恢复页面上传")
        if not hmac.compare_digest(request.headers.get("x-cw-restore-code", "").encode(), access_code.encode()):
            raise HTTPException(403, "本机访问口令不正确")
        size = request.headers.get("content-length", "")
        if not size.isdecimal() or not 0 < int(size) <= LIMIT:
            raise HTTPException(413, "备份文件为空或超过 3 GiB 上限")
        if not gate.acquire(blocking=False):
            raise HTTPException(409, "已有恢复正在运行")
        try:
            if target.exists():
                raise HTTPException(409, "目标目录已存在。查看恢复结果，或重新启动工具并指定新目录")
            with TemporaryDirectory(prefix="cw-restore-upload-") as workspace:
                source = Path(workspace) / "archive.cwpb"
                received = 0
                with source.open("wb") as file:
                    async for chunk in request.stream():
                        received += len(chunk)
                        if received > int(size):
                            raise HTTPException(413, "备份文件超出声明大小")
                        file.write(chunk)
                if received != int(size):
                    raise HTTPException(400, "上传不完整，请重新选择备份")
                try:
                    return await run_in_threadpool(recover, source)
                except Exception:
                    raise HTTPException(422, "恢复未完成。请核对备份对应版本、恢复私钥、文件完整性和本机空间") from None
        finally:
            gate.release()

    return app


def cli():
    parser = argparse.ArgumentParser(description="启动仅限本机回环地址的隔离恢复上传页面")
    parser.add_argument("--destination", required=True, help="尚未创建的本机恢复目录")
    parser.add_argument("--private-key", required=True, help="由负责人保管的本机私钥文件路径")
    args = parser.parse_args()
    import uvicorn

    try:
        app = create_app(args.destination, args.private_key, getpass.getpass("设置本机恢复访问口令（至少 16 位）: "))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print(f"请打开 {ORIGIN}，结束后按 Ctrl+C 关闭本机恢复工具。", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    cli()
