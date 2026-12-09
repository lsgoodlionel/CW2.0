"""全站身份资料归档。邮箱证明不复用，未发邮件不因恢复被意外发送。"""
from datetime import datetime
from sqlalchemy import select,delete
from .identity_models import PlatformMailConfig,MailOutbox,EmailChallenge,PlatformAudit

TABLES={'config':PlatformMailConfig,'outbox':MailOutbox,'audit':PlatformAudit}
def export(db):
    return {key:[{c.name:(v.isoformat() if isinstance(v,datetime) else v) for c in cls.__table__.columns for v in [getattr(row,c.name)]} for row in db.scalars(select(cls))] for key,cls in TABLES.items()}

def restore(db,value,scope):
    if scope is not None:
        if value:raise ValueError('企业备份不得覆盖全局身份、邮件和平台审计')
        return
    if value is not None and (not isinstance(value,dict) or set(value)!=set(TABLES)):raise ValueError('平台邮件备份结构无效')
    # 即使旧备份没有邮件记录，也撤销当前所有待验证证明及待发身份通知。
    db.execute(delete(EmailChallenge))
    for key,cls in TABLES.items():
        db.execute(delete(cls))
        for source in (value or {}).get(key,[]):
            if not isinstance(source,dict) or set(source)-set(cls.__table__.columns.keys()):raise ValueError('平台邮件备份字段无效')
            row=dict(source)
            for c in cls.__table__.columns:
                if c.type.python_type is datetime and row.get(c.name):row[c.name]=datetime.fromisoformat(row[c.name])
            if key=='config':row.update(enabled=False,verified_fingerprint='',test_result={'ok':False,'message':'恢复后重新核验SMTP配置方可启用'})
            if key=='outbox' and row.get('state')!='sent':row.update(state='canceled',lease_until=None,last_error='备份恢复后取消待发消息，请重新发起业务操作')
            db.add(cls(**row))
