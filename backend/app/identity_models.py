"""全局身份/运营邮件，不属于企业账务；正文及SMTP材料加密。"""
import uuid
from datetime import datetime
from sqlalchemy import String,Integer,Text,Boolean,DateTime,JSON,func
from sqlalchemy.orm import Mapped,mapped_column
from .database import Base

def ident():return uuid.uuid4().hex

class PlatformMailConfig(Base):
    __tablename__='platform_mail_config'
    id:Mapped[int]=mapped_column(Integer,primary_key=True,default=1)
    revision:Mapped[int]=mapped_column(Integer,default=1)
    settings_json:Mapped[dict]=mapped_column(JSON,default=dict)
    encrypted_secret:Mapped[str]=mapped_column(Text,default='')
    verified_fingerprint:Mapped[str]=mapped_column(String(64),default='')
    test_result:Mapped[dict]=mapped_column(JSON,default=dict)
    enabled:Mapped[bool]=mapped_column(Boolean,default=False)
    templates:Mapped[dict]=mapped_column(JSON,default=dict)

class EmailChallenge(Base):
    __tablename__='email_challenges'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=ident)
    email:Mapped[str]=mapped_column(String(254),index=True)
    purpose:Mapped[str]=mapped_column(String(30))
    token_digest:Mapped[str]=mapped_column(String(64),unique=True)
    code_digest:Mapped[str]=mapped_column(String(64))
    ip_digest:Mapped[str]=mapped_column(String(64),index=True)
    context:Mapped[dict]=mapped_column(JSON,default=dict)
    attempts:Mapped[int]=mapped_column(Integer,default=0)
    expires_at:Mapped[datetime]=mapped_column(DateTime)
    used_at:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())

class MailOutbox(Base):
    __tablename__='mail_outbox'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=ident)
    event_key:Mapped[str]=mapped_column(String(100),unique=True)
    event_type:Mapped[str]=mapped_column(String(40))
    tenant_id:Mapped[int|None]=mapped_column(Integer,nullable=True,index=True)
    recipient:Mapped[str]=mapped_column(String(254))
    encrypted_message:Mapped[str]=mapped_column(Text)
    state:Mapped[str]=mapped_column(String(20),default='queued')
    attempts:Mapped[int]=mapped_column(Integer,default=0)
    next_attempt_at:Mapped[datetime]=mapped_column(DateTime)
    lease_until:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
    last_error:Mapped[str]=mapped_column(String(200),default='')
    sent_at:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())

class PlatformAudit(Base):
    __tablename__='platform_audit'
    id:Mapped[int]=mapped_column(Integer,primary_key=True)
    actor_id:Mapped[int|None]=mapped_column(Integer,nullable=True)
    actor:Mapped[str]=mapped_column(String(100),default='')
    action:Mapped[str]=mapped_column(String(100))
    reason:Mapped[str]=mapped_column(String(500),default='',server_default='')
    target_user_id:Mapped[int|None]=mapped_column(Integer,nullable=True)
    tenant_id:Mapped[int|None]=mapped_column(Integer,nullable=True)
    method:Mapped[str]=mapped_column(String(10))
    path:Mapped[str]=mapped_column(String(300))
    status_code:Mapped[int]=mapped_column(Integer)
    duration_ms:Mapped[int]=mapped_column(Integer,default=0)
    created_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
