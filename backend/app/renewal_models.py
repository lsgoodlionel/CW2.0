"""全局订阅计费台账；仅本人租户管理员/计费worker按tenant_id访问，不进入企业财务账。"""
from datetime import datetime
from sqlalchemy import String,Integer,Text,JSON,DateTime,ForeignKey,UniqueConstraint,func
from sqlalchemy.orm import Mapped,mapped_column
from .database import Base

class SubscriptionRenewal(Base):
 __tablename__='subscription_renewals'
 id:Mapped[str]=mapped_column(String(32),primary_key=True)
 tenant_id:Mapped[int]=mapped_column(ForeignKey('tenants.id'),index=True)
 creator_id:Mapped[int]=mapped_column(Integer)
 config_id:Mapped[str]=mapped_column(ForeignKey('payment_configs.id'))
 state:Mapped[str]=mapped_column(String(30),default='pending')
 encrypted_agreement:Mapped[str]=mapped_column(Text,default='')
 terms:Mapped[dict]=mapped_column(JSON,default=dict)
 next_charge_date:Mapped[str]=mapped_column(String(10))
 notice_at:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)
 message:Mapped[str]=mapped_column(String(500),default='待本人在支付宝官方页面签约，未开启扣款')
 created_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
 cancelled_at:Mapped[datetime|None]=mapped_column(DateTime,nullable=True)

class RenewalCycle(Base):
 __tablename__='renewal_cycles'
 id:Mapped[str]=mapped_column(String(32),primary_key=True)
 renewal_id:Mapped[str]=mapped_column(ForeignKey('subscription_renewals.id'))
 due_date:Mapped[str]=mapped_column(String(10))
 order_no:Mapped[str]=mapped_column(ForeignKey('payment_orders.order_no'),unique=True)
 state:Mapped[str]=mapped_column(String(30),default='created')
 message:Mapped[str]=mapped_column(String(300),default='尚未请求扣款')
 __table_args__=(UniqueConstraint('renewal_id','due_date',name='uq_renewal_cycle'),)

class RegistrationAgreement(Base):
 __tablename__='registration_agreements'
 id:Mapped[str]=mapped_column(String(32),primary_key=True)
 user_id:Mapped[int]=mapped_column(Integer,index=True)
 tenant_id:Mapped[int]=mapped_column(Integer,index=True)
 documents:Mapped[dict]=mapped_column(JSON)
 accepted_at:Mapped[datetime]=mapped_column(DateTime,server_default=func.now())
