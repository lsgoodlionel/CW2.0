"""应用版本与关于信息(单一来源,供 main、关于页、用户手册引用)。"""
import json
import os
from pathlib import Path
import re

APP_NAME = "CW2.0 财务记账系统"
APP_VERSION = "2.0.11"
RELEASE_DATE = "2026-12-10"
DESCRIPTION = (
    "面向小微企业、基于《小企业会计准则》的完整财务记账系统:复式记账、"
    "官方格式财务报表与六类账簿、往来单位与人员管理、审批流程、"
    "费用申请与报销、合同与税务管理、用户与权限(RBAC)、数据备份恢复、操作日志留痕；"
    "支持私有化与多租户部署,提供 A4 报表打印、账簿凭证附件归档和诊断上传记录查询。"
)
DEVELOPER = "lsgoodlionel"
REPO_URL = "https://github.com/lsgoodlionel/CW2.0"
FEEDBACK_URL = "https://github.com/lsgoodlionel/CW2.0/issues"
CONTACT = "通过 GitHub Issues 反馈问题与建议"
MANUAL_URL = "/manual.html"          # 静态托管的用户手册(在线查看)
MANUAL_DOWNLOAD = "/manual.html"     # 同一文件可另存为下载


def build_commit() -> str:
    """镜像构建参数或原生包构建文件；无身份的本地运行不编造提交。"""
    value = os.environ.get('CW_BUILD_COMMIT', '')
    path = Path(__file__).with_name('build_info.json')
    if path.exists():
        try:
            meta = json.loads(path.read_text())
            if meta.get('version') == APP_VERSION and meta.get('released') == RELEASE_DATE:
                value = meta.get('build_commit', '')
        except (ValueError, OSError):
            pass
    return value if isinstance(value,str) and re.fullmatch('[0-9a-f]{40}',value) else ''


def about() -> dict:
    return {
        "name": APP_NAME,
        "version": APP_VERSION,
        "build_commit": build_commit(),
        "released": RELEASE_DATE,
        "description": DESCRIPTION,
        "developer": DEVELOPER,
        "repo_url": REPO_URL,
        "feedback_url": FEEDBACK_URL,
        "contact": CONTACT,
        "manual_url": MANUAL_URL,
        "manual_download": MANUAL_DOWNLOAD,
        "tech_stack": [
            "FastAPI", "SQLAlchemy 2", "PostgreSQL 16",
            "React 18", "TypeScript", "Ant Design 5", "Docker Compose", "Nginx",
        ],
    }
