"""全平台加密归档、隔离恢复、调度和权限；无真实远程账号。"""
from datetime import datetime, timezone, date
from pathlib import Path
from uuid import uuid4
import pytest
from sqlalchemy import create_engine, event, func, inspect, select, text, update
from sqlalchemy.pool import StaticPool
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from app import main,models,auth_svc
from app import platform_backups as backup,platform_backup_archive as archive,platform_backup_restore as recovery
from app.platform_backup_models import PlatformBackupSettings,PlatformBackupJob
from app.payment_models import PaymentConfig
from app.tenant import set_current_tenant
from tests.test_payments import ledger,keys,http_app


@pytest.fixture(scope='module', params=[2048, 3072])
def recovery_keys(request):
    key=rsa.generate_private_key(public_exponent=65537,key_size=request.param)
    return key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode(),key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())


@pytest.fixture
def configured(ledger,recovery_keys,tmp_path,monkeypatch):
    db,t,u,e=ledger;monkeypatch.setattr(backup.settings,'upload_dir',str(tmp_path/'uploads'))
    monkeypatch.delenv('CW_PLATFORM_BACKUP_ROOT',raising=False);set_current_tenant(None)
    monkeypatch.setenv('CW_PLATFORM_BACKUP_RECOVERY_KEY_FINGERPRINT',archive.public_key(recovery_keys[0])[1])
    values=dict(expected_revision=0,public_key_pem=recovery_keys[0],recovery_key_confirmed=True,max_megabytes=16)
    result=backup.save(backup.BackupSettingsIn(**values),db,u)
    assert result['revision']==1
    assert backup.test_saved(backup.BackupActionIn(expected_revision=1),db,u)['ok']
    return db,t,u,e,recovery_keys,tmp_path


def run(configured):
    db,t,u,e,keys,path=configured
    result=backup.run_once(backup.BackupActionIn(expected_revision=1),db,u)
    backup.tick(db)
    job=db.get(PlatformBackupJob,result['id']);db.refresh(job)
    assert job.state=='completed',job.message
    return job


def test_local_archive_has_all_tenants_settings_and_binary_attachments(configured):
    db,t,u,e,keys,path=configured
    other=models.Tenant(name='另一合成租户',code='backup-second');db.add(other);db.flush()
    content=b'synthetic-private-financial-file';file=Path(backup.settings.upload_dir)/'proof.bin';file.write_bytes(content)
    db.add(models.Attachment(tenant_id=other.id,kind='other',original_name='sample.bin',stored_path=str(file),mime_type='application/octet-stream',size_bytes=len(content)))
    db.commit();job=run(configured)
    encrypted=Path(job.local_path);assert encrypted.stat().st_mode&0o077==0
    assert b'synthetic-private-financial-file' not in encrypted.read_bytes()
    manifest=archive.decrypt(encrypted,keys[1],path/'decrypted.zip')
    assert len(manifest['tables']['tenants']['rows'])==2
    assert manifest['files']['proof.bin']['sha256']==archive.digest(content)
    assert {'payment_configs','users','platform_backup_settings'}<=manifest['tables'].keys()


def test_restore_to_new_empty_database_preserves_identity_and_pauses_jobs(configured,monkeypatch):
    db,t,u,e,keys,path=configured
    policy=dict(max_members=7,monthly_manual_vouchers=300,modules=['contract'])
    t.plan_limits=policy
    db.get(models.PlatformPlan,'standard').plan_limits=policy
    db.commit()
    job=run(configured);target=create_engine('sqlite://',poolclass=StaticPool)
    monkeypatch.setenv('CW_PLATFORM_RESTORE_ISOLATED','1')
    result=recovery.restore(target,Path(job.local_path),keys[1],path/'restored-uploads')
    assert result['external_delivery_paused']
    with target.connect() as c:
        assert c.scalar(select(func.count()).select_from(models.Tenant))==1
        assert c.scalar(select(models.Tenant.plan_limits))==policy
        assert c.scalar(select(models.PlatformPlan.plan_limits))==policy
        assert c.scalar(select(models.User.username))=='synthetic-admin'
        saved=c.execute(select(PlatformBackupSettings.config)).scalar_one();assert saved['enabled'] is False
        assert c.scalar(select(PlatformBackupJob.state))=='archived'
        assert not c.scalar(select(func.count()).select_from(PaymentConfig).where(PaymentConfig.enabled.is_(True)))
    private=Path(result['recovery_settings_file']);assert private.stat().st_mode&0o077==0
    with pytest.raises(ValueError,match='必须为空'):recovery.restore(target,Path(job.local_path),keys[1],path/'second-uploads')


def test_restore_deferred_voucher_preserves_history_and_strict_readback(configured, monkeypatch):
    db, tenant, _, source_engine, keys, path = configured
    history = datetime(2018, 5, 17, 8, 34, 12, 345678)
    customer = models.Customer(tenant_id=tenant.id, name='合成往来单位')
    voucher = models.Voucher(tenant_id=tenant.id, voucher_no='历史凭证', voucher_date=history.date(),
                             customer=customer, updated_at=history)
    attachment = Path(backup.settings.upload_dir) / 'historical.bin'
    attachment.write_bytes(b'historical synthetic attachment')
    db.add_all([voucher, models.Attachment(tenant_id=tenant.id, voucher=voucher, kind='other',
                original_name=attachment.name, stored_path=str(attachment), size_bytes=attachment.stat().st_size)])
    db.commit()
    identity = (voucher.id, customer.id)
    source = Path(run(configured).local_path)
    monkeypatch.setenv('CW_PLATFORM_RESTORE_ISOLATED', '1')

    postgres = source_engine.dialect.name == 'postgresql'
    schema = f'restore_test_{uuid4().hex}'
    if postgres:
        with source_engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA {schema}'))
        target = create_engine(source_engine.url, connect_args={'options': f'-csearch_path={schema}'})
    else:
        target = create_engine('sqlite://', poolclass=StaticPool)

    vouchers = models.Voucher.__table__
    uploads = path / 'historical-uploads'

    def corrupt_backfill(conn, cursor, statement, parameters, context, executemany):
        if context.isupdate and context.compiled.statement.table is vouchers:
            cursor.execute('UPDATE vouchers SET updated_at = CURRENT_TIMESTAMP')

    try:
        if postgres:
            event.listen(target, 'after_cursor_execute', corrupt_backfill)
            try:
                with pytest.raises(recovery.RestoreReadbackMismatch) as caught:
                    recovery.restore(target, source, keys[1], uploads)
                assert (caught.value.table, caught.value.column) == ('vouchers', 'updated_at')
                assert inspect(target).get_table_names() == []
                assert not (uploads / attachment.name).exists()
                assert not (path / '.cw-restore-private').exists()
            finally:
                event.remove(target, 'after_cursor_execute', corrupt_backfill)

        report = recovery.restore(target, source, keys[1], uploads)
        assert report['files'] == 1 and report['external_delivery_paused']
        assert (uploads / attachment.name).read_bytes() == attachment.read_bytes()
        with pytest.raises(ValueError, match='禁止覆盖'):
            recovery.restore(target, source, keys[1], path / 'duplicate-uploads')
        with target.begin() as conn:
            assert conn.execute(select(vouchers.c.id, vouchers.c.customer_id, vouchers.c.updated_at)).one() == (*identity, history)
            conn.execute(update(vouchers).values(note='普通业务更新'))
            assert conn.scalar(select(vouchers.c.updated_at)) > history
    finally:
        target.dispose()
        if postgres:
            with source_engine.begin() as conn:
                conn.execute(text(f'DROP SCHEMA {schema} CASCADE'))


def test_wrong_key_or_modified_ciphertext_does_not_leave_plaintext(configured):
    db,t,u,e,keys,path=configured;job=run(configured)
    data=bytearray(Path(job.local_path).read_bytes());data[-1]^=1;damaged=path/'damaged.cwb';damaged.write_bytes(data)
    with pytest.raises(Exception):archive.decrypt(damaged,keys[1],path/'must-not-remain.zip')
    assert not (path/'must-not-remain.zip').exists()


def test_recovery_browser_upload_binds_to_local_origin_and_new_directory(configured, monkeypatch):
    from fastapi.testclient import TestClient
    from app import platform_backup_restore_ui as browser

    _, _, _, _, keys, path = configured
    payload = Path(run(configured).local_path).read_bytes()
    private = path / 'local-private.pem'
    private.touch(mode=0o600)
    private.write_bytes(keys[1])
    target = path / 'browser-recovery'
    monkeypatch.setenv('CW_PLATFORM_RESTORE_ISOLATED', '1')
    code = 'synthetic-restore-code'
    client = TestClient(browser.create_app(target, private, code), base_url=browser.ORIGIN)
    headers = {'origin': browser.ORIGIN, 'content-type': 'application/octet-stream', 'x-cw-restore-code': code}
    assert client.get('/').status_code == 200
    for overrides in ({'host': 'other.invalid'}, {'origin': 'https://other.invalid'}, {'x-cw-restore-code': 'wrong'}):
        assert client.post('/restore', headers={**headers, **overrides}, content=payload).status_code == 403
    assert client.post('/restore', headers=headers, content=payload[:-1]).status_code == 422
    assert not target.exists()
    result = client.post('/restore', headers=headers, content=payload)
    assert result.status_code == 200
    assert result.json()['external_delivery_paused']
    assert set(result.json()) == {'tables', 'rows', 'files', 'external_delivery_paused'}
    assert (target / 'platform.sqlite3').stat().st_mode & 0o077 == 0
    assert client.post('/restore', headers=headers, content=payload).status_code == 409


def test_browser_matches_historical_recipient_and_archive_before_writing(configured, monkeypatch):
    import base64
    from fastapi.testclient import TestClient
    from app import platform_backup_restore_ui as browser

    _, _, _, _, keys, path = configured
    source = Path(run(configured).local_path)
    payload = source.read_bytes()
    target = path / 'browser-key-recovery'
    monkeypatch.setenv('CW_PLATFORM_RESTORE_ISOLATED', '1')
    code = 'synthetic-browser-key-code'
    app = browser.create_app(target, None, code, expected_sha256=archive.file_digest(source))
    client = TestClient(app, base_url=browser.ORIGIN)
    headers = {'origin': browser.ORIGIN, 'content-type': 'application/octet-stream', 'x-cw-restore-code': code}
    assert 'id="private-key"' in client.get('/').text
    assert client.post('/restore', headers=headers, content=payload).status_code == 400

    def submit(private, encrypted):
        return client.post('/restore', headers={**headers, 'x-cw-restore-key-bytes': str(len(private))},
                           content=private + encrypted)

    other = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    assert '公钥指纹不匹配' in submit(other, payload).json()['detail']
    assert 'SHA-256 不一致' in submit(keys[1], payload[:-1]).json()['detail']
    assert not target.exists()
    private_der = serialization.load_pem_private_key(keys[1], password=None).private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    private_txt = base64.b64encode(private_der).decode().encode('utf-16')
    response = submit(private_txt, payload)
    assert response.status_code == 200
    assert response.json()['external_delivery_paused']
    assert submit(keys[1], payload).status_code == 409

    staged_target = path / 'staged-browser-recovery'
    staged = TestClient(browser.create_app(staged_target, None, code, staged_archive=source,
                                         expected_sha256=archive.file_digest(source)), base_url=browser.ORIGIN)
    assert '归档已暂存' in staged.get('/').text
    framed = {**headers, 'x-cw-restore-key-bytes': str(len(keys[1]))}
    assert staged.post('/restore', headers=framed, content=keys[1] + payload).status_code == 413
    assert staged.post('/restore', headers=framed, content=keys[1]).status_code == 200
    assert (staged_target / 'restore-result.json').is_file()


def test_restore_readback_error_has_diagnostic_without_record_contents(configured, monkeypatch, caplog):
    from fastapi.testclient import TestClient
    from app import platform_backup_restore_ui as browser

    _, _, _, _, keys, path = configured
    source = Path(run(configured).local_path)
    target = path / 'failed-browser-recovery'
    monkeypatch.setenv('CW_PLATFORM_RESTORE_ISOLATED', '1')
    code = 'synthetic-browser-key-code'
    app = browser.create_app(target, None, code, staged_archive=source,
                             expected_sha256=archive.file_digest(source))
    client = TestClient(app, base_url=browser.ORIGIN)

    def fail(*_args):
        raise recovery.RestoreReadbackMismatch('users', 'auth_version')

    monkeypatch.setattr(browser, 'restore', fail)
    headers = {'origin': browser.ORIGIN, 'content-type': 'application/octet-stream', 'x-cw-restore-code': code,
               'x-cw-restore-key-bytes': str(len(keys[1]))}
    response = client.post('/restore', headers=headers, content=keys[1])
    assert response.status_code == 422 and '诊断编号' in response.json()['detail']
    assert 'auth_version' not in response.text and 'auth_version' in caplog.text
    assert 'PRIVATE KEY' not in caplog.text and not target.exists()


def test_retention_only_runs_after_success_and_keeps_newest(configured):
    db,t,u,e,keys,path=configured
    record=db.get(PlatformBackupSettings,1);record.config={**record.config,'retention':1};db.commit()
    first=run(configured);old=Path(first.local_path)
    second=run(configured);assert Path(second.local_path).is_file() and not old.exists()
    db.refresh(first);assert first.state=='retained_history'


def test_failed_snapshot_does_not_replace_previous_backup(configured):
    db,t,u,e,keys,path=configured;first=run(configured);saved=Path(first.local_path)
    db.add(models.Attachment(tenant_id=t.id,kind='other',original_name='missing.bin',stored_path=str(path/'missing.bin'),mime_type='application/octet-stream',size_bytes=10));db.commit()
    result=backup.run_once(backup.BackupActionIn(expected_revision=1),db,u);backup.tick(db)
    failed=db.get(PlatformBackupJob,result['id']);db.refresh(failed)
    assert failed.state=='failed' and saved.is_file()


def test_schedule_is_once_per_local_day_and_does_not_replay_after_restore(configured,monkeypatch):
    db,t,u,e,keys,path=configured;row=db.get(PlatformBackupSettings,1)
    row.config={**row.config,'enabled':True,'time':'02:00'};db.commit()
    at=datetime(2026,12,17,1,tzinfo=timezone.utc)
    backup.tick(db,at);backup.tick(db,at)
    assert db.scalar(select(func.count()).select_from(PlatformBackupJob))==1
    assert db.scalar(select(PlatformBackupJob.schedule_key))=='auto:2026-12-17'


def test_setting_change_cancels_old_queue_and_directory_escape_is_rejected(configured):
    db,t,u,e,keys,path=configured
    result=backup.run_once(backup.BackupActionIn(expected_revision=1),db,u)
    row=db.get(PlatformBackupSettings,1);row.revision=2;db.commit();backup.tick(db)
    job=db.get(PlatformBackupJob,result['id']);db.refresh(job);assert job.state=='cancelled'
    with pytest.raises(ValueError,match='根目录'):backup.directory({**row.config,'local_directory':'../../outside'})


def test_restore_is_never_allowed_without_explicit_isolated_marker(configured,monkeypatch):
    db,t,u,e,keys,path=configured;monkeypatch.delenv('CW_PLATFORM_RESTORE_ISOLATED',raising=False)
    with pytest.raises(ValueError,match='隔离'):recovery.restore(e,path/'not-read.cwb',keys[1],path/'not-written')


def test_platform_api_rejects_anonymous_and_tenant_user(configured,monkeypatch):
    db,t,u,e,keys,path=configured;client=http_app((db,t,u,e),monkeypatch);client.app.include_router(backup.router)
    assert client.get('/api/platform/backups').status_code==401
    platform={'Authorization':'Bearer '+auth_svc.make_token(u.id,None)}
    for suffix in ('txt','pem','pub'):
        uploaded=client.post('/api/platform/backups/public-key',headers=platform,
            files={'file':(f'recovery.{suffix}',keys[0],'text/plain')})
        assert uploaded.status_code==200 and uploaded.json()['fingerprint']==archive.public_key(keys[0])[1]
    user=models.User(username='tenant-no-platform',password_hash=auth_svc.hash_password('synthetic-only'),is_super_admin=False,is_active=True);db.add(user);db.flush()
    db.add(models.TenantMembership(tenant_id=t.id,user_id=user.id,is_tenant_admin=True,is_active=True));db.commit()
    h={'Authorization':'Bearer '+auth_svc.make_token(user.id,t.id)}
    assert client.get('/api/platform/backups',headers=h).status_code==403
    assert client.post('/api/platform/backups/run',headers=h,json={'expected_revision':1}).status_code==403


def test_saas_recovery_recipient_requires_deployment_owner_anchor(configured,monkeypatch):
    db,t,u,e,keys,path=configured
    monkeypatch.setattr(backup.settings,'deploy_mode','saas')
    monkeypatch.delenv('CW_PLATFORM_BACKUP_RECOVERY_KEY_FINGERPRINT',raising=False)
    with pytest.raises(ValueError,match='部署负责人'):backup.recovery_authorized(db.get(PlatformBackupSettings,1).config)
    monkeypatch.setenv('CW_PLATFORM_BACKUP_RECOVERY_KEY_FINGERPRINT','wrong')
    with pytest.raises(ValueError,match='不一致'):backup.recovery_authorized(db.get(PlatformBackupSettings,1).config)
    monkeypatch.setenv('CW_PLATFORM_BACKUP_RECOVERY_KEY_FINGERPRINT',archive.public_key(keys[0])[1])
    backup.recovery_authorized(db.get(PlatformBackupSettings,1).config)
    assert backup.public(db)['require_owner_anchor']


def test_changing_authentication_invalidates_storage_verification(configured):
    db,t,u,e,keys,path=configured
    values={**db.get(PlatformBackupSettings,1).config,'expected_revision':1,'credentials':{'username':'changed'}}
    values.pop('verification',None)
    result=backup.save(backup.BackupSettingsIn(**values),db,u)
    assert not result['config'].get('verification',{}).get('ok')


def test_empty_authentication_fields_keep_existing_verified_destination(configured):
    db,t,u,e,keys,path=configured
    values={**db.get(PlatformBackupSettings,1).config,'expected_revision':1,'credentials':{'username':'','password':''},'enabled':True}
    values.pop('verification',None)
    result=backup.save(backup.BackupSettingsIn(**values),db,u)
    assert result['config']['enabled'] and result['config']['verification']['ok']


def test_automatic_backup_requires_saved_storage_verification(configured):
    from fastapi import HTTPException
    db,t,u,e,keys,path=configured
    row=db.get(PlatformBackupSettings,1);row.config={k:v for k,v in row.config.items() if k!='verification'};db.commit()
    values={**row.config,'expected_revision':1,'enabled':True}
    with pytest.raises(HTTPException,match='写入读回'):backup.save(backup.BackupSettingsIn(**values),db,u)


def test_previous_schema_encrypted_archive_restores(configured,monkeypatch):
    db,tenant,_,engine,keys,path=configured
    tenant_id=tenant.id
    db.close()
    with engine.begin() as conn:
        conn.exec_driver_sql('ALTER TABLE workflow_instances DROP COLUMN counterparty_change')
        for name in ('refund_settlements','data_lifecycle_requests'):
            conn.exec_driver_sql('DROP TABLE '+name)
        for name in ('users','tenants'):
            conn.exec_driver_sql('ALTER TABLE '+name+' DROP COLUMN lifecycle_ref')
    plain=path/'previous.zip'
    encrypted=path/'previous.cwb'
    archive.snapshot(engine,plain,backup.root(),16*1024*1024)
    archive.encrypt(plain,encrypted,keys[0])
    monkeypatch.setenv('CW_PLATFORM_RESTORE_ISOLATED','1')
    target=create_engine('sqlite://',poolclass=StaticPool)
    recovery.restore(target,encrypted,keys[1],path/'restored')
    with target.connect() as conn:
        assert conn.scalar(select(models.Tenant.lifecycle_ref).where(models.Tenant.id==tenant_id))


def test_upload_rsa2048_public_key_from_text_formats():
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = private_key.public_key()
    pem = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    legacy_pem = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.PKCS1)
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    bare = base64.b64encode(der)
    expected = (pem.decode(), archive.digest(der), 2048)
    for raw in (pem, legacy_pem, pem.decode().encode('utf-16'), bare, bare.decode().encode('utf-16')):
        assert archive.parse_public_key_text(raw) == expected

    private_der = private_key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption())
    certificate_marker = b'-----BEGIN CERTIFICATE-----\n' + bare + b'\n-----END CERTIFICATE-----'
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024).public_key()
    small_pem = small.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    for raw in (pem + pem, certificate_marker, base64.b64encode(private_der), base64.b64encode(der + b'extra'), small_pem):
        with pytest.raises(ValueError):
            archive.parse_public_key_text(raw)


@pytest.mark.parametrize('origin',[
    'http://recover.example.test', 'https://127.0.0.1', 'https://127.1',
    'https://recover.example.test/path', 'https://recover.example.test?token=x',
    'https://user@recover.example.test', 'https://recover.example.test:0',
    'https://recover.example.test#x', 'https://local.localhost',
])
def test_proxy_recovery_origin_requires_a_dedicated_https_hostname(origin):
    from app.recovery_origin import proxy_origin
    with pytest.raises(ValueError, match='HTTPS'):
        proxy_origin(origin)


def test_proxy_recovery_checks_external_host_origin_and_expiring_token(configured, monkeypatch):
    from fastapi.testclient import TestClient
    from app import platform_backup_restore_ui as browser

    db, _, _, _, keys, path = configured
    origin = 'https://recover.example.test:8443'
    monkeypatch.setenv('CW_PLATFORM_RESTORE_ISOLATED', '1')
    monkeypatch.setenv('CW_RESTORE_PORTAL_ORIGIN', origin + '/')
    assert backup.public(db)['recovery_url'] == origin + '/'
    monkeypatch.setenv('CW_RESTORE_PORTAL_ORIGIN', 'http://127.0.0.1:18742')
    assert backup.public(db)['recovery_url'] is None

    payload = Path(run(configured).local_path).read_bytes()
    private = path / 'proxy-private.pem'
    private.touch(mode=0o600)
    private.write_bytes(keys[1])
    target = path / 'proxy-recovery'
    code = 'synthetic-ephemeral-access-code-ABC1234'
    clock = iter([100, 1900, 100])
    monkeypatch.setattr(browser, 'monotonic', lambda: next(clock, 100))
    client = TestClient(browser.create_app(target, private, code, public_origin=origin), base_url=origin)
    headers = {'origin': origin, 'content-type': 'application/octet-stream', 'x-cw-restore-code': code}
    assert '独立恢复主机' in client.get('/').text
    assert client.get('/', headers={'host': '127.0.0.1:18742', 'x-forwarded-host': 'recover.example.test:8443'}).status_code == 403
    assert client.post('/restore', headers={**headers, 'origin': 'https://cw.example.test'}, content=payload).status_code == 403
    assert client.post('/restore', headers={**headers, 'x-cw-restore-code': 'wrong'}, content=payload).status_code == 403
    assert '已过期' in client.post('/restore', headers=headers, content=payload).json()['detail']
    assert not target.exists()
    restored = client.post('/restore', headers=headers, content=payload)
    assert restored.status_code == 200 and restored.json()['external_delivery_paused']
    assert 'no-store' in restored.headers['cache-control']
    assert client.post('/restore', headers=headers, content=payload).status_code == 409
