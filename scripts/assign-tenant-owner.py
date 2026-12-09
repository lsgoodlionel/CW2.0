#!/usr/bin/env python3
"""先取一致性备份并核对企业授权，默认只做资格预览；不显示企业账务或邮箱。"""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from app.database import SessionLocal
from app.owner_migration import assign
from app.tenant import set_current_tenant
from fastapi import HTTPException
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--tenant-id',type=int,required=True);p.add_argument('--user-id',type=int,required=True);p.add_argument('--membership-id',type=int,required=True)
p.add_argument('--apply',action='store_true',help='经企业授权核对及一致性备份后才可执行')
a=p.parse_args();set_current_tenant(None)
try:
 with SessionLocal() as db:print(json.dumps(assign(db,a.tenant_id,a.user_id,a.membership_id,apply=a.apply),ensure_ascii=False))
except HTTPException as exc:print(exc.detail,file=sys.stderr);raise SystemExit(1)
