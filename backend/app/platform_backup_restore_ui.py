"""Single-archive isolated recovery, via loopback or a protected HTTPS proxy."""
import argparse
import getpass
import hmac
import json
import logging
import os
import secrets
import shutil
import sys
from time import monotonic
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import URL, create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from starlette.concurrency import run_in_threadpool

from app.platform_backup_restore import RestoreReadbackMismatch, restore
from app.platform_backup_archive import envelope, file_digest
from app.version import APP_VERSION

if __package__:
    from app.recovery_origin import proxy_origin
    from app.recovery_recipient import restore_recipient
else:
    # The same-version backend remains on PYTHONPATH when using this script with older backups.
    from recovery_origin import proxy_origin
    from recovery_recipient import restore_recipient

PORT = 18742
ORIGIN = f"http://127.0.0.1:{PORT}"
LIMIT = 3 * 1024**3
KEY_LIMIT = 64 * 1024
logger = logging.getLogger('uvicorn.error')


def restore_failure(exc):
    ref = secrets.token_hex(5)
    context = {'type': type(exc).__name__}
    if isinstance(exc, RestoreReadbackMismatch):
        context.update(table=exc.table, column=exc.column)
    if isinstance(exc, DBAPIError):
        state = getattr(exc.orig, 'sqlstate', None)
        if isinstance(state, str) and state.isascii() and state.isalnum() and len(state) == 5:
            context['sqlstate'] = state
    if isinstance(exc, OSError):
        context['errno'] = exc.errno
    logger.warning('恢复诊断 %s %s', ref, context)
    return ref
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
const privateKey = document.getElementById('private-key');
const button = document.getElementById('start');
const status = document.getElementById('result');
if (input.disabled && location.hash.startsWith('#code=')) {
  access.value = location.hash.slice(6);
  history.replaceState(null, '', location.pathname);
}
button.addEventListener('click', async () => {
  const file = input.files[0];
  if (!file && !input.disabled) { status.textContent = '请先选择加密备份文件'; return; }
  const code = access.value;
  if (!code) { status.textContent = '请输入启动时设置的本机访问口令'; return; }
  const key = privateKey?.files[0];
  if (privateKey && (!key || !key.size || key.size > 65536)) {
    status.textContent = '请选择不超过 64 KiB 的恢复私钥文件'; return;
  }
  button.disabled = true;
  status.textContent = '正在校验并恢复，请保留此页';
  try {
    const headers = {'Content-Type': 'application/octet-stream', 'X-CW-Restore-Code': code};
    if (key) headers['X-CW-Restore-Key-Bytes'] = String(key.size);
    const body = key ? new Blob(file ? [key, file] : [key]) : file;
    const response = await fetch('/restore', {method: 'POST', headers, body});
    const result = await response.json();
    if (!response.ok) {
      status.textContent = result.detail;
      button.disabled = false;
      return;
    }
    access.value = '';
    if (privateKey) privateKey.value = '';
    status.textContent = `恢复成功：${result.tables} 张表、${result.rows} 行、${result.files} 个附件。外发已暂停。`;
  } catch {
    status.textContent = '无法确认恢复结果。请先核对本机工具终端和目标目录，再重新操作。';
  }
});"""


def create_app(destination, private_key, access_code, *, public_origin=None, postgres_url=None, expected_sha256=None,
               staged_archive=None):
    if os.getenv("CW_PLATFORM_RESTORE_ISOLATED") != "1":
        raise ValueError("请先显式启用本机隔离恢复")
    origin = proxy_origin(public_origin) if public_origin is not None else ORIGIN
    remote = public_origin is not None
    host = urlsplit(origin).netloc
    expires_at = monotonic() + 1800 if remote else None
    target = Path(destination).expanduser().resolve()
    key = Path(private_key).expanduser() if private_key is not None else None
    database_url = make_url(postgres_url) if postgres_url else None
    staged = Path(staged_archive) if staged_archive is not None else None
    if expected_sha256 and (len(expected_sha256) != 64 or any(c not in '0123456789abcdef' for c in expected_sha256)):
        raise ValueError('请输入来源任务登记的完整 SHA-256')
    if staged is not None and (key is not None or not expected_sha256 or not staged.is_file()):
        raise ValueError('预置归档需要文件、固定 SHA-256 和浏览器私钥选择')
    if database_url is not None and (
        database_url.get_backend_name() != 'postgresql' or not database_url.host
        or not (database_url.database or '').startswith('cw_restore_') or database_url.query
    ):
        raise ValueError('只允许部署负责人指定 cw_restore_ 开头的隔离 PostgreSQL 空库')
    if target.exists():
        raise ValueError("请选择尚未创建的本机恢复目录")
    if key is not None and (not key.is_file() or key.stat().st_mode & 0o077):
        raise ValueError("请选择权限为 600 的本机恢复私钥文件")
    if not access_code.isascii() or len(access_code) < 16 or not all(33 <= ord(char) <= 126 for char in access_code):
        raise ValueError("本机访问口令至少 16 位，使用可见英文字符且不要含空格")

    if remote and len(access_code) < 32:
        raise ValueError("代理模式须使用本次启动生成的临时口令")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    gate = threading.Lock()

    @app.middleware("http")
    async def exact_host(request, call_next):
        if request.headers.getlist("host") != [host]:
            return HTMLResponse("请通过此工具配置的恢复地址打开", status_code=403)
        response = await call_next(request)
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index():
        page = PAGE.replace("<h1>CW2.0 本机隔离恢复</h1>", f"<h1>CW2.0 v{APP_VERSION} 本机隔离恢复</h1>")
        if database_url is not None:
            page = page.replace('生成独立的 SQLite 数据库和附件', '写入预先指定的隔离 PostgreSQL 空库和新附件目录')
        if key is None:
            page = page.replace('恢复私钥由本机工具从指定文件读取。', '工具会用归档中的公钥指纹核对私钥，再校验数据和附件。私钥仅用于本次恢复。')
            page = page.replace('<label>本机访问口令', '<label>恢复私钥 <input id="private-key" type="file" required></label>\n<label>本机访问口令')
        if staged is not None:
            page = page.replace('<label>全平台加密备份 <input id="archive" type="file" required></label>',
                                '<p>来源站归档已暂存。请选择对应的恢复私钥。<input id="archive" type="file" hidden disabled></p>')
        return page.replace("本机", "独立恢复主机") if remote else page

    @app.get("/restore.js")
    async def script():
        return HTMLResponse(SCRIPT.replace("本机", "独立恢复主机") if remote else SCRIPT, media_type="text/javascript")

    def recover(source, private_material):
        if expected_sha256 and not hmac.compare_digest(file_digest(source), expected_sha256):
            raise ValueError('上传文件与来源任务登记的 SHA-256 不一致')
        with source.open('rb') as file:
            _, header = envelope(file)
        recipient = restore_recipient(private_material, header)
        pem = recipient.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption())
        target.mkdir(mode=0o700)
        database = target / "platform.sqlite3"
        try:
            if database_url is None:
                database.touch(mode=0o600, exist_ok=False)
            engine = create_engine(database_url or URL.create("sqlite", database=str(database)))
            if database_url is None:
                @event.listens_for(engine, "connect")
                def enforce_foreign_keys(connection, _record):
                    connection.execute("PRAGMA foreign_keys=ON")
            try:
                with engine.connect() as conn:
                    if database_url is not None:
                        schema, has_tables = conn.execute(text("""
                            SELECT current_schema(), EXISTS (
                                SELECT 1 FROM pg_catalog.pg_tables
                                WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
                            )
                        """)).one()
                        if schema != 'public':
                            raise ValueError('目标数据库须使用 public 空架构')
                    else:
                        has_tables = bool(inspect(conn).get_table_names())
                if has_tables:
                    raise ValueError('目标数据库已有表，禁止覆盖')
                result = restore(engine, source, pem, target / "uploads")
            finally:
                engine.dispose()
        except Exception:
            shutil.rmtree(target)
            raise
        summary = {name: result[name] for name in ("tables", "rows", "files", "external_delivery_paused")}
        fd = os.open(target / 'restore-result.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as proof:
            json.dump({**summary, 'archive_sha256': file_digest(source), 'backup_version': APP_VERSION,
                       'recipient_fingerprint': header['key_fingerprint']}, proof)
        return summary

    @app.post("/restore")
    async def upload(request: Request):
        if request.headers.getlist("origin") != [origin] or request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(403, "请通过同一恢复页面上传")
        codes = request.headers.getlist("x-cw-restore-code")
        if len(codes) != 1 or not hmac.compare_digest(codes[0].encode(), access_code.encode()):
            raise HTTPException(403, "恢复访问口令不正确")
        if expires_at is not None and monotonic() >= expires_at:
            raise HTTPException(403, "临时口令已过期，请由部署负责人重启隔离恢复工具")
        size = request.headers.get("content-length", "")
        lengths = request.headers.getlist('x-cw-restore-key-bytes')
        key_bytes = int(lengths[0]) if len(lengths) == 1 and lengths[0].isascii() and lengths[0].isdigit() and len(lengths[0]) <= 5 else 0
        if (key is None and not 0 < key_bytes <= KEY_LIMIT) or (key is not None and lengths):
            raise HTTPException(400, '请按本页要求选择恢复私钥文件')
        if not size.isascii() or not size.isdigit() or len(size) > 12:
            raise HTTPException(413, "备份文件为空或超过 3 GiB 上限")
        archive_bytes = int(size) - key_bytes
        if (staged is None and not 0 < archive_bytes <= LIMIT) or (staged is not None and archive_bytes != 0):
            raise HTTPException(413, "备份文件为空或超过 3 GiB 上限，预置模式只接受私钥")
        if not gate.acquire(blocking=False):
            raise HTTPException(409, "已有恢复正在运行")
        try:
            if target.exists():
                raise HTTPException(409, "目标目录已存在。查看恢复结果，或重新启动工具并指定新目录")
            with TemporaryDirectory(prefix="cw-restore-upload-") as workspace:
                source = Path(workspace) / "archive.cwpb"
                received = 0
                browser_key = bytearray()
                with source.open("wb") as file:
                    async for chunk in request.stream():
                        received += len(chunk)
                        if received > int(size):
                            raise HTTPException(413, "备份文件超出声明大小")
                        take = min(key_bytes - len(browser_key), len(chunk))
                        browser_key.extend(chunk[:take])
                        file.write(chunk[take:])
                if received != int(size):
                    raise HTTPException(400, "上传不完整，请重新选择备份")
                try:
                    material = bytes(browser_key) if key is None else key.read_bytes()
                    return await run_in_threadpool(recover, staged or source, material)
                except ValueError as exc:
                    safe = {'恢复私钥与此备份的公钥指纹不匹配', '目标数据库已有表，禁止覆盖',
                            '目标数据库须使用 public 空架构',
                            '上传文件与来源任务登记的 SHA-256 不一致',
                            '请使用备份对应的同版本程序恢复，再执行升级迁移',
                            '恢复后的数据表内容不一致','恢复后的数据表行数不一致','恢复后的附件摘要不一致'}
                    detail = str(exc) if str(exc) in safe else f'恢复未完成。请联系部署负责人，诊断编号 {restore_failure(exc)}'
                    if isinstance(exc, RestoreReadbackMismatch):
                        detail += f'。诊断编号 {restore_failure(exc)}'
                    raise HTTPException(422, detail) from None
                except Exception as exc:
                    raise HTTPException(422, f'恢复未完成。请联系部署负责人，诊断编号 {restore_failure(exc)}') from None
                finally:
                    browser_key.clear()
        finally:
            gate.release()

    return app


def cli():
    parser = argparse.ArgumentParser(description="启动只监听回环地址的隔离恢复上传工具，可由独立 HTTPS 站点代理")
    parser.add_argument("--destination", required=True, help="尚未创建的本机恢复目录")
    parser.add_argument("--private-key", help="预先指定的恢复私钥文件；省略时由负责人在恢复页选择")
    parser.add_argument("--staged-archive", help="已经传到隔离主机上的加密归档，只在固定完整摘要后使用")
    parser.add_argument("--public-origin", help="独立恢复域名的 HTTPS 根地址，由受控代理转发到本机回环端口")
    args = parser.parse_args()
    import uvicorn

    if args.public_origin and not sys.stdout.isatty():
        raise SystemExit("代理模式须在受控交互终端启动，避免临时口令进入服务日志")
    try:
        code = secrets.token_urlsafe(32) if args.public_origin else getpass.getpass("设置本机恢复访问口令（至少 16 位）: ")
        app = create_app(args.destination, args.private_key, code, public_origin=args.public_origin,
                         postgres_url=os.getenv('CW_RESTORE_ISOLATED_POSTGRES_URL'),
                         expected_sha256=os.getenv('CW_RESTORE_EXPECTED_SHA256'), staged_archive=args.staged_archive)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if args.public_origin:
        print(f"请打开 {proxy_origin(args.public_origin)}。临时恢复口令（30 分钟内使用）：{code}", flush=True)
    else:
        print(f"请打开 {ORIGIN}。", flush=True)
    print("恢复结束后按 Ctrl+C 关闭工具。", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    cli()
