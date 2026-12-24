"""仅新空隔离环境的离线恢复；没有生产HTTP覆盖入口。"""
import argparse
import base64
import json
import os
import tempfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath
from zipfile import ZipFile
from sqlalchemy import select, insert, update, func, text, inspect
from .database import Base
from .version import APP_VERSION
from . import platform_backup_archive as archive


def value_for(column, value):
    if value is None:return None
    kind=column.type.python_type
    if kind is bytes:return base64.b64decode(value['$bytes'],validate=True)
    if kind is datetime:return datetime.fromisoformat(value)
    if kind is date:return date.fromisoformat(value)
    if kind is Decimal:return Decimal(value)
    return value


def order_tables(tables):
    pending=dict(tables);out=[]
    while pending:
        ready=[name for name,table in pending.items() if all(fk.column.table.name not in pending
            for column in table.columns if not column.nullable for fk in column.foreign_keys)]
        if not ready:raise ValueError('存在不可延迟的外键环，请使用同版本原生数据库恢复流程')
        for name in sorted(ready):out.append(pending.pop(name))
    return out


class RestoreReadbackMismatch(ValueError):
    def __init__(self, table, column):
        super().__init__('恢复后的数据表内容不一致')
        self.table = table
        self.column = column


def restore(engine, source, private_pem, upload_root):
    if os.getenv('CW_PLATFORM_RESTORE_ISOLATED')!='1':raise ValueError('恢复仅允许显式标记的新空隔离环境')
    # 只注册模型和路由，不进入lifespan，不启动外发或其他worker。
    from . import main
    root=Path(upload_root).resolve()
    if root.exists() and any(p.is_file() or p.is_symlink() for p in root.rglob('*')):raise ValueError('恢复目标上传目录必须为空')
    root.mkdir(parents=True,exist_ok=True,mode=0o700);root.chmod(0o700)
    created=[]
    with tempfile.TemporaryDirectory(prefix='cw-platform-restore-') as tmp:
        os.chmod(tmp,0o700);plain=Path(tmp)/'verified.zip'
        manifest=archive.decrypt(source,private_pem,plain)
        if manifest['version']!=APP_VERSION:raise ValueError('请使用备份对应的同版本程序恢复，再执行升级迁移')
        tables=Base.metadata.tables
        archived=manifest['tables']
        legacy=(set(tables)-set(archived)=={'refund_settlements','data_lifecycle_requests'} and
                all('lifecycle_ref' not in archived.get(name,{}).get('columns',[]) for name in ('users','tenants')))
        if set(archived)-set(tables) or (not legacy and set(tables)!=set(archived)):raise ValueError('备份与当前程序的数据表不完全相同，请核对版本及注册模型')
        for name,table in tables.items():
            if legacy and name not in archived:continue
            expected=set(table.columns.keys())
            if legacy and name in ('users','tenants'):expected.remove('lifecycle_ref')
            stored=set(archived[name]['columns'])
            # Earlier archives have no counterparty approval payload.
            if name=='workflow_instances' and 'counterparty_change' not in stored:
                expected.remove('counterparty_change')
            if expected!=stored:raise ValueError('备份与当前程序数据列不同，未开始恢复')
        sequence=order_tables(tables)
        try:
            with engine.begin() as conn,ZipFile(plain) as z:
                Base.metadata.create_all(conn)
                if any(conn.scalar(select(func.count()).select_from(table)) for table in tables.values()):raise ValueError('目标数据库必须为空，禁止覆盖现有平台或租户')
                deferred=[]
                expected_rows={}
                for table in sequence:
                    if legacy and table.name not in archived:continue
                    primary_keys=tuple(table.primary_key.columns.keys())
                    onupdate_columns=tuple(column for column in table.columns if column.onupdate is not None)
                    expected_rows[table.name]={}
                    for raw in archived[table.name]['rows']:
                        values={column.name:value_for(column,raw[column.name]) for column in table.columns if column.name in archived[table.name]['columns']}
                        for key in ('stored_path',):
                            if values.get(key):
                                try:relative=Path(values[key]).relative_to(manifest['upload_root'])
                                except ValueError:raise ValueError('归档存储引用越界，未恢复') from None
                                values[key]=str(root/relative)
                        if table.name=='users' and 'auth_version' in values:values['auth_version']+=1
                        if table.name=='email_challenges' and values.get('used_at') is None:values['used_at']=datetime.now()
                        if table.name=='subscription_renewals':values.update(state='restored',message='恢复副本已暂停自动扣款；不得复用原授权发起扣款，请在独立环境核验')
                        if table.name=='platform_business_config' and values.get('key')=='alipay_renewal':values['value']={**values['value'],'enabled':False}
                        if table.name=='platform_backup_settings':values['config']={**values['config'],'enabled':False,'verification':{}}
                        if table.name=='platform_backup_jobs':values.update(state='archived',local_path='',message='恢复前备份任务历史；未恢复旧备份文件，不会重试或外发')
                        # 恢复默认暂停一切外发；原配置值只在原加密归档中保留。
                        if table.name in ('payment_configs','platform_mail_config','alipay_merchant_application','llm_settings') and 'enabled' in values:values['enabled']=False
                        if table.name=='transaction_connections':
                            values.update(enabled=False,auto_sync=False,auto_draft=False)
                            if 'lease_until' in values:values['lease_until']=None
                        if table.name=='mail_outbox' and values.get('state') in ('queued','retry','sending','pending'):values['state']='cancelled'
                        if table.name=='provider_messages' and values.get('state') in ('pending','processing','queued'):values['state']='cancelled'
                        later={c.name:values[c.name] for c in table.columns if c.nullable and c.foreign_keys and values.get(c.name) is not None}
                        identity={c.name:values[c.name] for c in table.primary_key.columns}
                        expected_rows[table.name][tuple(identity[k] for k in primary_keys)]=values
                        conn.execute(insert(table).values(**{**values,**{key:None for key in later}}))
                        if later:
                            # 显式赋值阻止 SQLAlchemy onupdate 覆盖历史值。
                            # 已兼容的旧归档若缺列，则自赋值保留插入后的值。
                            for column in onupdate_columns:
                                later[column.name]=values.get(column.name,column)
                            deferred.append((table,identity,later))
                for table,identity,values in deferred:
                    stmt=update(table)
                    for key,value in identity.items():stmt=stmt.where(table.c[key]==value)
                    conn.execute(stmt.values(**values))
                for name in manifest['files']:
                    path=root/PurePosixPath(name);path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                    path.write_bytes(z.read('files/'+name));path.chmod(0o600);created.append(path)
                    if archive.file_digest(path)!=manifest['files'][name]['sha256']:
                        raise ValueError('恢复后的附件摘要不一致')
                for name,expected in expected_rows.items():
                    table=tables[name]
                    primary_keys=tuple(table.primary_key.columns.keys())
                    seen=0
                    for restored in conn.execute(select(table)).mappings():
                        value=expected.get(tuple(restored[k] for k in primary_keys))
                        if value is None:
                            raise RestoreReadbackMismatch(name, 'primary_key')
                        for k,v in value.items():
                            if restored[k]!=v:
                                raise RestoreReadbackMismatch(name, k)
                        seen+=1
                    if seen!=len(expected):
                        raise ValueError('恢复后的数据表行数不一致')
                if engine.dialect.name=='postgresql':
                    for table in tables.values():
                        for col in table.primary_key.columns:
                            if col.type.python_type is not int:continue
                            seq=conn.scalar(text('SELECT pg_get_serial_sequence(:table,:col)'),{'table':table.name,'col':col.name})
                            if seq:
                                maximum=conn.scalar(select(func.max(col)))
                                conn.execute(text('SELECT setval(CAST(:seq AS regclass),:value,:called)'),{'seq':seq,'value':maximum or 1,'called':maximum is not None})
                if engine.dialect.name=='sqlite':
                    violations=conn.execute(text('PRAGMA foreign_key_check')).all()
                    if violations:raise ValueError('恢复外键一致性检查未通过')
            private=root.parent/'.cw-restore-private';private.mkdir(exist_ok=True,mode=0o700);private.chmod(0o700)
            recovery=private/(root.name+'-settings.json')
            recovery.write_text(json.dumps(manifest['recovery_settings'],ensure_ascii=False),encoding='utf-8');recovery.chmod(0o600)
        except Exception:
            for path in created:path.unlink(missing_ok=True)
            raise
    return dict(tables=len(tables),rows=sum(len(t['rows']) for t in manifest['tables'].values()),files=len(manifest['files']),
        external_delivery_paused=True,recovery_settings_file=str(recovery))


def cli():
    parser=argparse.ArgumentParser(description='同版CW全平台备份，仅新空隔离环境恢复；不会覆盖运行站点')
    parser.add_argument('archive');parser.add_argument('--private-key',required=True);parser.add_argument('--upload-dir',required=True)
    args=parser.parse_args();key=Path(args.private_key)
    if key.stat().st_mode & 0o077:raise SystemExit('请先将恢复私钥文件权限设为600')
    from .database import engine
    result=restore(engine,Path(args.archive),key.read_bytes(),args.upload_dir)
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':cli()
