"""全站身份资料归档。邮箱证明不复用，未发邮件不因恢复被意外发送。"""
from datetime import datetime
from sqlalchemy import select,delete
from .renewal_models import RegistrationAgreement
from .identity_models import PlatformMailConfig,MailOutbox,EmailChallenge,PlatformAudit

TABLES={'config':PlatformMailConfig,'outbox':MailOutbox,'audit':PlatformAudit,'agreements':RegistrationAgreement}
def export(db):
    from .models import User
    names={u.id:u.username for u in db.scalars(select(User))}
    result={}
    for key,cls in TABLES.items():
        rows=[]
        for item in db.scalars(select(cls)):
            row={c.name:(value.isoformat() if isinstance(value,datetime) else value) for c in cls.__table__.columns for value in [getattr(item,c.name)]}
            if key=='agreements':row['actor_username']=names.get(item.user_id,'')
            rows.append(row)
        result[key]=rows
    return result

def restore(db,value,scope):
    if scope is not None:
        if value:raise ValueError('企业备份不得覆盖全局身份、邮件和平台审计')
        return
    if value is not None and (not isinstance(value,dict) or set(value)-set(TABLES) or not {'config','outbox','audit'}.issubset(value)):raise ValueError('平台邮件备份结构无效')
    # 即使旧备份没有邮件记录，也撤销当前所有待验证证明及待发身份通知。
    db.execute(delete(EmailChallenge))
    for key,cls in TABLES.items():
        db.execute(delete(cls))
        for source in (value or {}).get(key,[]):
            allowed=set(cls.__table__.columns.keys())|({'actor_username'} if key=='agreements' else set())
            if not isinstance(source,dict) or set(source)-allowed:raise ValueError('平台邮件备份字段无效')
            row=dict(source)
            if key=='agreements':
                from .models import User
                username=row.pop('actor_username','')
                # 缺失历史账号保留为不可分配的历史ID0，不错误挂到碰巧重用旧ID的新账号。
                row['user_id']=db.scalar(select(User.id).where(User.username==username)) or 0
            for c in cls.__table__.columns:
                if c.type.python_type is datetime and row.get(c.name):row[c.name]=datetime.fromisoformat(row[c.name])
            if key=='config':row.update(enabled=False,verified_fingerprint='',test_result={'ok':False,'message':'恢复后重新核验SMTP配置方可启用'})
            if key=='outbox' and row.get('state')!='sent':row.update(state='canceled',lease_until=None,last_error='备份恢复后取消待发消息，请重新发起业务操作')
            db.add(cls(**row))
