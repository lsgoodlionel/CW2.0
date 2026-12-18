"""短时升级维护闸门；文件由受限主机升级进程管理，不能通过API解除。"""
from pathlib import Path
from .config import settings

MARKER = '.cw2-maintenance'

def active():
    path=Path(settings.upload_dir)/MARKER
    return path.exists() or path.is_symlink()


async def middleware(request, call_next):
    from fastapi.responses import JSONResponse
    if active() and request.url.path.startswith('/api') and request.url.path not in ('/api/health','/api/about'):
        return JSONResponse({'detail':'系统正在进行升级完整性核验，请稍后重试'},status_code=503,headers={'Retry-After':'30'})
    return await call_next(request)
