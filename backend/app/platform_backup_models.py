"""全平台备份控制面；不属于任何单一租户。"""
from datetime import datetime
from sqlalchemy import Integer, String, Text, DateTime, JSON, func
from sqlalchemy.orm import Mapped, mapped_column
from .database import Base


class PlatformBackupSettings(Base):
    __tablename__='platform_backup_settings'
    id:Mapped[int]=mapped_column(Integer,primary_key=True)
    revision:Mapped[int]=mapped_column(Integer,default=1)
    config:Mapped[dict]=mapped_column(JSON,default=dict)
    encrypted_credentials:Mapped[str]=mapped_column(Text,default='')
    updated_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now(),onupdate=func.now())


class PlatformBackupJob(Base):
    __tablename__='platform_backup_jobs'
    id:Mapped[str]=mapped_column(String(40),primary_key=True)
    schedule_key:Mapped[str|None]=mapped_column(String(100),unique=True,nullable=True)
    config_revision:Mapped[int]=mapped_column(Integer)
    state:Mapped[str]=mapped_column(String(30),default='queued')
    phase:Mapped[str]=mapped_column(String(40),default='queued')
    message:Mapped[str]=mapped_column(String(500),default='已排队')
    filename:Mapped[str]=mapped_column(String(160),default='')
    local_path:Mapped[str]=mapped_column(Text,default='')
    sha256:Mapped[str]=mapped_column(String(64),default='')
    bytes:Mapped[int]=mapped_column(Integer,default=0)
    summary:Mapped[dict]=mapped_column(JSON,default=dict)
    remote_key:Mapped[str]=mapped_column(Text,default='')
    destination_stamp:Mapped[str]=mapped_column(String(64),default='')
    actor:Mapped[str]=mapped_column(String(100),default='系统定时任务')
    created_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
    started_at:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
    finished_at:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
