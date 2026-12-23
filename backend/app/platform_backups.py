"""平台整站加密备份：排队、定时、可核验保留策略及只读下载。"""
import json
import os
import shutil
import tempfile
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from . import payment_crypto as crypto
from .config import settings, is_saas
from .database import SessionLocal, get_db
from .routers.platform import require_super_admin
from .recovery_origin import proxy_origin
from .identity_models import PlatformAudit
from .platform_backup_models import PlatformBackupSettings, PlatformBackupJob
from . import platform_backup_archive as archive, platform_backup_remote as remote
from .tenant import set_current_tenant

router=APIRouter(prefix='/api/platform/backups',tags=['platform-backups'])
DEFAULTS={'enabled':False,'time':'02:00','timezone':'Asia/Shanghai','weekdays':[0,1,2,3,4,5,6],
    'local_directory':'.','keep_local':True,'retention':3,'max_megabytes':512,
    'public_key_pem':'','recovery_key_confirmed':False,'remote':{'mode':'none'}}
guard=threading.Lock()


def now():return datetime.now(timezone.utc).replace(tzinfo=None)
def root():return Path(os.getenv('CW_PLATFORM_BACKUP_ROOT') or str(Path(settings.upload_dir)/'.platform-backups')).resolve()


def directory(config):
    base=root();path=(base/config['local_directory']).resolve()
    if path!=base and base not in path.parents:raise ValueError('备份位置须位于已授权的服务器备份根目录内')
    if any(part.is_symlink() for part in [base,*path.parents,path] if part.exists()):raise ValueError('备份目录不能使用符号链接')
    path.mkdir(parents=True,exist_ok=True,mode=0o700);path.chmod(0o700)
    return path


def public(db):
    row=db.get(PlatformBackupSettings,1);config={**DEFAULTS,**(row.config if row else {})}
    pem=config.get('public_key_pem');fingerprint=archive.public_key(pem)[1] if pem else ''
    try:
        recovery_url = proxy_origin(os.getenv('CW_RESTORE_PORTAL_ORIGIN', '')) + '/'
    except ValueError:
        recovery_url = None
    return dict(recovery_url=recovery_url,revision=row.revision if row else 0,config=config,key_fingerprint=fingerprint,
        owner_key_fingerprint=os.getenv('CW_PLATFORM_BACKUP_RECOVERY_KEY_FINGERPRINT',''),require_owner_anchor=is_saas(),
        has_credentials=bool(row and row.encrypted_credentials),storage_root=str(root()),capabilities=remote.capabilities(),
        scope='整个平台所有租户、账号、财务数据、平台业务配置、附件及加密配置恢复材料；不展示备份内租户数据，不能用企业ZIP代替')


def targets(config):
    values=config.get('remotes')
    if values is None:values=[config.get('remote',{'mode':'none'})]
    return [value for value in values if value.get('mode')!='none']


def destination(config):return archive.digest(archive.canonical(dict(remotes=targets(config),local_directory=config.get('local_directory'),keep_local=config.get('keep_local'))))


class RemoteSettings(BaseModel):
    model_config=ConfigDict(extra='forbid')
    mode:str='none'
    endpoint:str=Field(default='',max_length=500)
    directory:str=Field(default='cw2',max_length=300)
    region:str=Field(default='us-east-1',max_length=80)
    bucket:str=Field(default='',max_length=100)
    host:str=Field(default='',max_length=200)
    port:int=Field(default=22,ge=1,le=65535)
    host_key_sha256:str=Field(default='',max_length=100)
    ca_pem:str=Field(default='',max_length=30000)
    allow_private:bool=Field(default=False,strict=True)


class BackupSettingsIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:int=Field(ge=0)
    enabled:bool=Field(default=False,strict=True)
    time:str=Field(default='02:00',pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    timezone:str=Field(default='Asia/Shanghai',max_length=100)
    weekdays:list[int]=Field(default_factory=lambda:list(range(7)),min_length=1,max_length=7)
    local_directory:str=Field(default='.',max_length=300)
    keep_local:bool=Field(default=True,strict=True)
    retention:int=Field(default=3,ge=1,le=30)
    max_megabytes:int=Field(default=512,ge=16,le=2048)
    public_key_pem:str=Field(default='',max_length=20000)
    recovery_key_confirmed:bool=Field(default=False,strict=True)
    remote:RemoteSettings=Field(default_factory=RemoteSettings)
    remotes:list[RemoteSettings]|None=Field(default=None,max_length=3)
    credentials_by_mode:dict[str,dict[str,str]]=Field(default_factory=dict)
    credentials:dict[str,str]=Field(default_factory=dict)
    clear_credentials:bool=Field(default=False,strict=True)


class BackupActionIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:int=Field(ge=0)


def audit(db,user,action,reason):
    db.add(PlatformAudit(actor_id=user.id,actor=user.username,action=action,reason=reason,method='POST',path='/api/platform/backups',status_code=200))


def recovery_authorized(config):
    if not is_saas():return
    expected=os.getenv('CW_PLATFORM_BACKUP_RECOVERY_KEY_FINGERPRINT','')
    if not expected:raise ValueError('请由部署负责人先独立登记备份恢复公钥指纹，平台管理员不能指定自己的解密接收方')
    if archive.public_key(config['public_key_pem'])[1]!=expected:raise ValueError('恢复公钥与部署负责人登记指纹不一致，未生成全平台备份')


def checked(db,revision):
    row=db.scalar(select(PlatformBackupSettings).where(PlatformBackupSettings.id==1).with_for_update())
    if not row:raise HTTPException(409,'请先保存备份设置，再测试存储或建立备份任务')
    if row.revision!=revision:raise HTTPException(409,'备份设置已变化，请刷新并核对后操作')
    return row


def credentials(row,mode=None):
    try:return crypto.unseal(row.encrypted_credentials).get(mode or row.config['remote']['mode'],{})
    except HTTPException:raise ValueError('备份凭据无法解密，请重新维护配置') from None


@router.get('')
def settings_view(db=Depends(get_db),_=Depends(require_super_admin)):return public(db)



@router.post('/public-key')
async def parse_public_key(file:UploadFile=File(...),_=Depends(require_super_admin)):
    try:
        pem, fingerprint, key_size = archive.parse_public_key_text(await file.read(20001))
    except (ValueError, TypeError):
        raise HTTPException(422, '未能识别唯一有效的 RSA 2048 位以上恢复公钥。支持 PEM 或仅含 Base64 公钥正文的 TXT，不能上传私钥或支付证书') from None
    return dict(public_key_pem=pem, fingerprint=fingerprint,
                message=f'已识别 RSA {key_size} 位恢复公钥；保存后仍须核对部署负责人指纹')


@router.put('')
def save(payload:BackupSettingsIn,db=Depends(get_db),user=Depends(require_super_admin)):
    row=db.scalar(select(PlatformBackupSettings).where(PlatformBackupSettings.id==1).with_for_update())
    if (row.revision if row else 0)!=payload.expected_revision:raise HTTPException(409,'备份设置已变化，请刷新')
    try:
        ZoneInfo(payload.timezone)
        if any(day not in range(7) for day in payload.weekdays):raise ValueError('星期选择无效')
        if payload.remote.mode not in ('none','s3','webdav','sftp'):raise ValueError('未知备份存储方式')
        if payload.remotes is None and payload.remote.mode=='none' and not payload.keep_local:raise ValueError('本地与远程备份不能同时关闭')
        config=payload.model_dump(exclude={'expected_revision','credentials','credentials_by_mode','clear_credentials'},exclude_none=True)
        selected=targets(config);modes=[value['mode'] for value in selected]
        if len(set(modes))!=len(modes) or any(mode not in ('s3','webdav','sftp') for mode in modes):raise ValueError('每种远程存储只能配置一个目标，允许同时选择S3、WebDAV和SFTP')
        if not selected and not payload.keep_local:raise ValueError('本地与远程备份不能同时关闭')
        directory(config)
        if payload.public_key_pem:archive.public_key(payload.public_key_pem)
        if payload.enabled:recovery_authorized(config)
        if payload.enabled and any(not remote.capabilities().get(value['mode']) for value in selected):raise ValueError('当前远程组件尚未就绪，先完成组件及实际连接验证')
        if payload.enabled and (not payload.public_key_pem or not payload.recovery_key_confirmed):raise ValueError('启用自动备份前请维护恢复公钥并确认已独立保管恢复私钥')
        allowed={'username','password','private_key','key_passphrase','access_key_id','secret_access_key'}
        if set(payload.credentials)-allowed or any(len(v)>40000 for v in payload.credentials.values()):raise ValueError('备份认证字段或长度无效')
        previous=crypto.unseal(row.encrypted_credentials) if row and row.encrypted_credentials else {}
        updates=dict(payload.credentials_by_mode)
        if payload.credentials:updates[payload.remote.mode]=payload.credentials
        if set(updates)-{'none','s3','webdav','sftp'}:raise ValueError('未知备份认证方式')
        if payload.clear_credentials:
            for mode in {payload.remote.mode,*modes}:previous[mode]={}
        for mode,values in updates.items():
            if set(values)-allowed or any(len(v)>40000 for v in values.values()):raise ValueError('备份认证字段或长度无效')
            current={} if payload.clear_credentials else previous.get(mode,{})
            previous[mode]={**current,**{k:v for k,v in values.items() if v}}
        cipher=crypto.seal(previous) if any(previous.values()) else ''
        if row and destination(row.config)==destination(config) and not any(v for values in updates.values() for v in values.values()) and not payload.clear_credentials:config['verification']=row.config.get('verification',{})
        if payload.enabled and not config.get('verification',{}).get('ok'):raise ValueError('启用自动备份前请先保存并完成当前存储位置的写入读回校验')
    except (ValueError,KeyError) as exc:raise HTTPException(422,str(exc)) from None
    if not row:row=PlatformBackupSettings(id=1,revision=0);db.add(row)
    row.revision+=1;row.config=config;row.encrypted_credentials=cipher
    audit(db,user,'维护平台备份设置','更新存储、调度或恢复公钥；认证值不回显')
    db.commit();return public(db)


@router.post('/test')
def test_saved(payload:BackupActionIn,db=Depends(get_db),user=Depends(require_super_admin)):
    row=checked(db,payload.expected_revision);config=row.config;probe=None;ok=False;message=''
    try:
        folder=directory(config);probe=folder/('cw-probe-'+uuid.uuid4().hex+'.bin');probe.write_bytes(os.urandom(128));probe.chmod(0o600)
        sha=archive.file_digest(probe)
        results=[]
        for selected in targets(config):
            mode=selected['mode']
            try:
                if not remote.capabilities().get(mode):raise ValueError('当前运行环境缺少该远程备份组件')
                key=remote.prefix(selected)+'/'+probe.name
                with remote.storage(selected,credentials(row,mode)) as storage:
                    try:
                        storage.upload(probe,key)
                        if storage.sha256(key)!=sha:raise ValueError('远程写入与读回摘要不一致')
                    finally:storage.delete(key)
                results.append(dict(mode=mode,ok=True,message='写入、读回和探针清理通过'))
            except Exception as exc:results.append(dict(mode=mode,ok=False,message='校验未完成，请核对地址、认证和权限（'+type(exc).__name__+'）'))
        if any(not result['ok'] for result in results):raise ValueError('部分远程目标未通过，请查看各目标校验结果；自动备份尚不可启用')
        ok=True;message='备份位置写入、读回与清理探针成功；不含任何租户或认证资料'
    except ValueError as exc:message=str(exc)
    except Exception as exc:message='存储校验未完成（'+type(exc).__name__+'），请核目标地址、证书/主机指纹、认证和读写权限；未输出上游正文'
    finally:
        if probe:probe.unlink(missing_ok=True)
    row.config={**config,'verification':{'ok':ok,'at':now().isoformat(),'destination':destination(config),'message':message,'targets':locals().get('results',[])}}
    audit(db,user,'校验平台备份存储',message);db.commit()
    return dict(ok=ok,message=message,settings=public(db))


def enqueue(db,row,actor='系统定时任务',schedule_key=None):
    config=row.config;verification=config.get('verification',{})
    recovery_authorized(config)
    if any(not remote.capabilities().get(value['mode']) for value in targets(config)):raise ValueError('当前远程备份组件未就绪，不能将未验证配置用于真实备份')
    if not config.get('public_key_pem') or not config.get('recovery_key_confirmed'):raise ValueError('请先保存恢复公钥并确认私钥已独立保管')
    if not verification.get('ok') or verification.get('destination')!=destination(config):raise ValueError('请先完成当前存储位置的写入读回校验')
    active=db.scalar(select(PlatformBackupJob).where(PlatformBackupJob.state.in_(('queued','running'))).limit(1))
    if active:return active
    job=PlatformBackupJob(id=uuid.uuid4().hex,config_revision=row.revision,actor=actor,schedule_key=schedule_key,created_at=now())
    db.add(job);db.flush();return job


def job_out(job):
    return {key:getattr(job,key) for key in ('id','state','phase','message','filename','sha256','bytes','remote_key','actor','created_at','started_at','finished_at')}|{'summary':{k:v for k,v in job.summary.items() if k!='cleanup_target'},'local_available':bool(job.local_path and Path(job.local_path).is_file())}


@router.post('/run',status_code=202)
def run_once(payload:BackupActionIn,db=Depends(get_db),user=Depends(require_super_admin)):
    row=checked(db,payload.expected_revision)
    try:job=enqueue(db,row,user.username)
    except ValueError as exc:raise HTTPException(409,str(exc)) from None
    audit(db,user,'申请整平台加密备份','任务编号'+job.id);db.commit();return job_out(job)


@router.get('/jobs')
def jobs(db=Depends(get_db),_=Depends(require_super_admin)):
    return [job_out(j) for j in db.scalars(select(PlatformBackupJob).order_by(PlatformBackupJob.created_at.desc()).limit(100))]


@router.get('/jobs/{job_id}/download')
def download(job_id:str,db=Depends(get_db),user=Depends(require_super_admin)):
    job=db.get(PlatformBackupJob,job_id)
    if not job or not job.local_path or job.state not in ('completed','partial'):raise HTTPException(404,'没有可下载的已核验加密备份')
    path=Path(job.local_path).resolve()
    if root() not in path.parents or path.is_symlink() or not path.is_file():raise HTTPException(404,'备份已按保留策略移除或目录已调整')
    if archive.file_digest(path)!=job.sha256:raise HTTPException(409,'加密备份摘要变化，停止下载并保留原记录')
    audit(db,user,'下载整平台加密备份','任务编号'+job.id);db.commit()
    return FileResponse(path,media_type='application/octet-stream',filename=job.filename)


def execute(db,job):
    row=db.scalar(select(PlatformBackupSettings).where(PlatformBackupSettings.id==1).execution_options(populate_existing=True))
    if not row or row.revision!=job.config_revision:
        job.state='cancelled';job.message='设置已变化，取消旧任务，请按当前设置重新备份';db.commit();return
    config=dict(row.config);folder=directory(config);tmp=None;target=None;local_verified=False
    try:
        recovery_authorized(config)
        maximum=config['max_megabytes']*1024*1024
        if shutil.disk_usage(folder).free<maximum*2:raise ValueError('备份暂存空间不足，请调整大小上限或清理备份存储空间')
        job.phase='snapshot';db.commit()
        with tempfile.TemporaryDirectory(prefix='.cw-backup-',dir=folder) as tmp:
            os.chmod(tmp,0o700);plain=Path(tmp)/'platform.zip'
            summary=archive.snapshot(db.get_bind(),plain,root(),maximum)
            job.phase='encrypt';db.commit()
            name='CW-platform-'+now().strftime('%Y%m%dT%H%M%SZ')+'-'+job.id[:12]+'.cwb'
            candidate=Path(tmp)/name;archive.encrypt(plain,candidate,config['public_key_pem'])
            target=folder/name;os.replace(candidate,target)
            job.filename=name;job.local_path=str(target);job.sha256=archive.file_digest(target);job.bytes=target.stat().st_size
            job.summary={**summary,'cleanup_target':crypto.seal(dict(targets=targets(config),credentials={t['mode']:credentials(row,t['mode']) for t in targets(config)}))};job.destination_stamp=destination(config);local_verified=True;db.commit()
        remote_results=[]
        for selected in targets(config):
            mode=selected['mode'];key=remote.prefix(selected)+'/'+job.filename
            try:
                job.phase='remote';db.commit()
                with remote.storage(selected,credentials(row,mode)) as storage:
                    storage.upload(target,key)
                    if storage.sha256(key)!=job.sha256:raise ValueError('远程备份读回摘要不一致')
                remote_results.append(dict(mode=mode,key=key,ok=True))
            except Exception as exc:remote_results.append(dict(mode=mode,key=key,ok=False,error=type(exc).__name__))
            job.summary={**job.summary,'remote_results':remote_results};db.commit()
        if any(not result['ok'] for result in remote_results):raise ValueError('部分远程目标未核验，不轮换任何旧备份')
        if len(remote_results)==1:job.remote_key=remote_results[0]['key']
        job.state='completed';job.phase='verified';job.finished_at=now();job.message='整平台数据及附件已加密、写后核验通过'+('，全部远程目标读回摘要一致' if remote_results else '')
        db.commit()
        # 当前成功后才轮换同一目标已验证任务；失败备份不替换任何回退点。
        old=list(db.scalars(select(PlatformBackupJob).where(PlatformBackupJob.state=='completed',PlatformBackupJob.destination_stamp==job.destination_stamp).order_by(PlatformBackupJob.finished_at.desc(),PlatformBackupJob.created_at.desc(),PlatformBackupJob.id.desc())))[config['retention']:]
        from .data_lifecycle import DataRequest
        if db.scalar(select(DataRequest.id).where(DataRequest.state=='held').limit(1)):old=[]
        for previous in old:
            saved=previous.summary.get('remote_results') or ([dict(mode=config['remote']['mode'],key=previous.remote_key)] if previous.remote_key else [])
            for result in saved:
                selected=next((value for value in targets(config) if value['mode']==result['mode']),None)
                if selected is None:raise ValueError('历史目标与当前配置不一致，保留备份等待核对')
                with remote.storage(selected,credentials(row,selected['mode'])) as storage:storage.delete(result['key'])
            if previous.local_path:
                path=Path(previous.local_path).resolve()
                if root() in path.parents and path.name==previous.filename:path.unlink(missing_ok=True)
            previous.state='retained_history';previous.local_path='';previous.message='超过本目标保留份数，保留任务和摘要，不保留备份文件'
        if not config['keep_local'] and remote_results:target.unlink(missing_ok=True);job.local_path=''
        db.commit()
    except Exception as exc:
        db.rollback();job=db.get(PlatformBackupJob,job.id)
        job.state='partial' if local_verified else 'failed';job.finished_at=now()
        job.message=('本地加密备份已验证，远程或轮换未完成；旧备份保留。' if local_verified else '本次备份未完成，未轮换旧备份。')+'错误类别：'+type(exc).__name__
        db.commit()


def tick(db,at=None):
    from .upgrade_guard import active
    if active():return
    from .data_lifecycle import tick as lifecycle_tick
    lifecycle_tick(db)
    at=at or datetime.now(timezone.utc)
    stale=now()-timedelta(minutes=60)
    db.execute(update(PlatformBackupJob).where(PlatformBackupJob.state=='running',PlatformBackupJob.started_at<stale).values(state='failed',message='运行中断或超时，旧备份保持，请人工核对后重试',finished_at=now()));db.commit()
    row=db.get(PlatformBackupSettings,1)
    if row and row.config.get('enabled'):
        local=at.astimezone(ZoneInfo(row.config['timezone']));key='auto:'+local.strftime('%Y-%m-%d')
        if local.weekday() in row.config['weekdays'] and local.strftime('%H:%M')>=row.config['time'] and not db.scalar(select(PlatformBackupJob.id).where(PlatformBackupJob.schedule_key==key)):
            try:
                db.scalar(select(PlatformBackupSettings).where(PlatformBackupSettings.id==1).with_for_update())
                if not db.scalar(select(PlatformBackupJob.id).where(PlatformBackupJob.schedule_key==key)):enqueue(db,row,schedule_key=key)
                db.commit()
            except ValueError:db.rollback()
    job=db.scalar(select(PlatformBackupJob).where(PlatformBackupJob.state=='queued').order_by(PlatformBackupJob.created_at).with_for_update(skip_locked=True).limit(1))
    if not job:return
    changed=db.execute(update(PlatformBackupJob).where(PlatformBackupJob.id==job.id,PlatformBackupJob.state=='queued').values(state='running',started_at=now())).rowcount
    db.commit()
    if changed:execute(db,job)


def start():
    stop=threading.Event()
    def loop():
        while not stop.wait(15):
            set_current_tenant(None)
            try:
                with guard,SessionLocal() as db:tick(db)
            except Exception:pass  # 仅任务状态保存安全错误类别，不把认证或数据库内容传诊断服务。
            finally:set_current_tenant(None)
    worker=threading.Thread(target=loop,name='platform-backup',daemon=True);worker.start();return stop,worker


def expire_by_age(db,at,days=90,*,policy_revision=None):
    """Age bound applies even if automatic backups are disabled; failures remain visible."""
    from .data_lifecycle import DataRequest,PlatformBusinessConfig
    if db.scalar(select(DataRequest.id).where(DataRequest.state=='held').limit(1)):return
    cutoff=at-timedelta(days=days)
    current=db.get(PlatformBackupSettings,1)
    for job in db.scalars(select(PlatformBackupJob).where(PlatformBackupJob.created_at<cutoff,PlatformBackupJob.state.in_(('completed','partial','failed'))).with_for_update(skip_locked=True)):
        if policy_revision is not None:
            rules=db.get(PlatformBusinessConfig,'data_retention',populate_existing=True,with_for_update=True)
            if rules is None or rules.revision!=policy_revision or not rules.value.get('enabled'):return
            if db.scalar(select(DataRequest.id).where(DataRequest.state=='held').limit(1)):return
        try:
            records=job.summary.get('remote_results',[])
            if job.summary.get('cleanup_target'):
                target=crypto.unseal(job.summary['cleanup_target'])
            elif current and destination(current.config)==job.destination_stamp:
                target=dict(targets=targets(current.config),credentials={t['mode']:credentials(current,t['mode']) for t in targets(current.config)})
            elif records or job.remote_key:raise ValueError('历史远程目标缺少可核凭据，须人工核对，不假称已清除')
            else:target=dict(targets=[],credentials={})
            if job.remote_key and not records:
                if len(target['targets'])!=1:raise ValueError('旧备份的远程目标无法核实')
                records=[dict(mode=target['targets'][0]['mode'],key=job.remote_key)]
            if job.summary.get('cleanup_target') and job.filename:
                expected={t['mode']:remote.prefix(t)+'/'+job.filename for t in target['targets']}
                if any(expected.get(r['mode'])!=r['key'] for r in records):raise ValueError('历史目标与保存的备份目的地不符')
                records=[dict(mode=mode,key=key) for mode,key in expected.items()]
            for record in records:
                selected=next((t for t in target['targets'] if t['mode']==record['mode']),None)
                if not selected or record['key']!=remote.prefix(selected)+'/'+job.filename:raise ValueError('历史目标不一致')
                with remote.storage(selected,target['credentials'][selected['mode']]) as storage:storage.delete(record['key'])
            if job.local_path:
                path=Path(job.local_path)
                if path.is_symlink() or root() not in path.resolve().parents or path.name!=job.filename:raise ValueError('历史本地备份路径越界')
                path.unlink(missing_ok=True)
            job.local_path='';job.remote_key='';job.state='retained_history';job.message=f'超过{days}天，已清除受管本地与远程备份，保留最小任务证明'
            job.summary={k:v for k,v in job.summary.items() if k!='cleanup_target'}
        except Exception as exc:job.message=f'备份清除未完成，须处理{days}天留存期限；错误类别：'+type(exc).__name__
        db.commit()
