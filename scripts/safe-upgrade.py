#!/usr/bin/env python3
"""CW2 固定发布升级。先--init登记；--release vX.Y.Z --check；--start后台执行；--status查看；--resume接续。"""
import argparse
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import urllib.parse
from upgrade_ops.core import Halt,Runner,atomic,lock
from upgrade_ops.workflow import Workflow


def main():
    if sys.version_info<(3,12):raise Halt('python_3_12_or_newer_required')
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--app-dir',type=Path,default=Path.cwd());p.add_argument('--release')
    p.add_argument('--allow-prerelease',action='store_true',help='明确选择已完成全部门槛的预发布版本，仍核九资产及CI')
    modes=p.add_mutually_exclusive_group(required=True)
    for flag in ('init','check','dry-run','start','status','resume','run-job','prepare-install','diagnose-backup'):modes.add_argument('--'+flag,action='store_true')
    p.add_argument('--project');p.add_argument('--expect-host');p.add_argument('--public-url');p.add_argument('--backup-root',type=Path)
    p.add_argument('--registry-mirror',action='append',default=[]);p.add_argument('--download-mirror',action='append',default=[])
    p.add_argument('--clone-subnet',help='本任务独占私有IPv4 CIDR；创建前核全部Docker网络及宿主路由')
    p.add_argument('--clone-postgres-image', help='仅供独立恢复的本机 PostgreSQL 镜像完整 config ID (sha256:...)')
    p.add_argument('--job',type=Path)
    a=p.parse_args();root=a.app_dir.absolute()
    if a.clone_subnet and not (a.init or a.prepare_install or a.start or a.check or a.dry_run):
        raise Halt('clone_subnet_requires_new_job')
    if a.clone_postgres_image is not None:
        if not (a.start or a.check or a.dry_run):
            raise Halt('clone_postgres_image_requires_new_upgrade_job')
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', a.clone_postgres_image):
            raise Halt('clone_postgres_fixed_image_id_required')
    if root.resolve()!=root:raise Halt('real_repository_path_required')
    if a.prepare_install:
        from upgrade_ops.core import release
        from upgrade_ops.workflow import image_identity
        if (root/'.deployed_sha').exists():raise Halt('existing_deployment_requires_upgrade_workflow')
        if not a.release:raise Halt('fixed_release_required')
        job=root/'backups/upgrades'/('install-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+secrets.token_hex(4))
        workflow=Workflow(root,{'project':a.project or 'cw2','registry_mirrors':a.registry_mirror,'download_mirrors':a.download_mirror,'clone_subnet':a.clone_subnet},job)
        with lock(root/'.cw2-upgrade.lock'):
            identity=release(a.release,a.allow_prerelease)
            if workflow.run(['git','status','--porcelain'],'fresh_git_status').stdout.strip():raise Halt('fresh_checkout_not_clean')
            if workflow.run(['git','rev-parse','HEAD'],'fresh_git_head').stdout.decode().strip()!=identity['commit']:raise Halt('fresh_checkout_not_fixed_release')
            workflow.state.update(release=identity,images={s:image_identity(s,a.release,identity['commit']) for s in ('backend','frontend')});workflow.save()
            if __import__('shutil').disk_usage(root).free<max(2*1024**3,4*sum(x['bytes'] for x in workflow.state['images'].values())):raise Halt('fresh_insufficient_capacity')
            workflow.stage('acquire',workflow.acquire);workflow.stage('fresh_rehearsal',workflow.fresh_rehearsal)
            plan={'commit':identity['commit'],'tag':a.release,'images':workflow.state['images'],'isolated_five_workers_restart':True,'ci':identity['ci']}
            atomic(root/'backups/install-verified.json',plan)
        print('固定制品及首次安装隔离验证通过；尚未启动正式服务。');return
    profile_path=root/'.cw2-upgrade.json'
    if a.init:
        if a.expect_host!=socket.gethostname() or not a.project or not re.fullmatch('[a-z0-9][a-z0-9_-]{0,40}',a.project):raise Halt('explicit_host_and_project_required')
        url=urllib.parse.urlsplit(a.public_url or '')
        if url.scheme!='https' or not url.hostname or url.username or url.password or url.path not in ('','/') or url.query or url.fragment:raise Halt('public_https_origin_required')
        backups=(a.backup_root or root/'backups/upgrades').absolute()
        if backups.resolve()!=backups:raise Halt('real_backup_directory_required')
        for base in a.registry_mirror+a.download_mirror:
            u=urllib.parse.urlsplit(base)
            if u.scheme!='https' or not u.hostname or u.username or u.password or u.query or u.fragment:raise Halt('https_mirror_without_credentials_required')
        runner=Runner(root,backups/'registration-logs')
        def container(service):
            cid=runner.run(['docker','compose','-p',a.project,'ps','-q',service],op='register_container').stdout.decode().strip()
            if not cid or '\n' in cid:raise Halt('unique_running_service_required')
            return runner.json(['docker','inspect',cid],op='register_inspect')[0]
        def volume(c,dest):
            values=[x['Name'] for x in c['Mounts'] if x['Destination']==dest and x['Type']=='volume']
            if len(values)!=1:raise Halt('unique_named_volume_required')
            return values[0]
        profile={'format':1,'hostname':a.expect_host,'project':a.project,'public_url':a.public_url.rstrip('/'),'backup_root':str(backups),
            'engine_id':runner.json(['docker','info','--format','{{json .}}'],op='register_engine')['ID'],
            'uploads_volume':volume(container('backend'),'/data/uploads'),'db_volume':volume(container('db'),'/var/lib/postgresql/data'),
            'registry_mirrors':a.registry_mirror,'download_mirrors':a.download_mirror,'clone_subnet':a.clone_subnet}
        if a.clone_subnet is None:profile.pop('clone_subnet')
        if profile_path.exists() and json.loads(profile_path.read_text())!=profile:raise Halt('existing_registration_differs')
        atomic(profile_path,profile);print('已登记目标主机、Compose项目及数据卷；未部署。');return
    if profile_path.is_symlink() or not profile_path.is_file() or profile_path.stat().st_mode&0o077:raise Halt('private_registration_required')
    profile=json.loads(profile_path.read_text());base=Path(profile['backup_root'])
    if base.resolve()!=base:raise Halt('unsafe_backup_root')
    if a.status:
        if a.job:jobs=[a.job]
        else:jobs=sorted(base.glob('upgrade-*'),reverse=True)[:1]
        if not jobs:print('尚无升级任务');return
        state=json.loads((jobs[0]/'checkpoint.json').read_text())
        summary={k:state.get(k) for k in ('id','status','phase','failure','completed_at')}
        stage=state.get('stages',{}).get(state.get('phase'),{})
        if stage.get('diagnostic'):summary['diagnostic']=stage['diagnostic']
        if state.get('clone_postgres_start_failure'):
            summary['isolated_postgres_start_failure']=state['clone_postgres_start_failure']
        print(json.dumps(summary,ensure_ascii=False,indent=2));return
    if a.diagnose_backup:
        from upgrade_ops.backup_check import describe_backup, required_members
        if (not a.job or a.job.parent.resolve()!=base or a.job.is_symlink()
                or not re.fullmatch(r'upgrade-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}',a.job.name)):
            raise Halt('registered_job_required')
        checkpoint = a.job/'checkpoint.json'
        if checkpoint.is_symlink() or not checkpoint.is_file() or checkpoint.stat().st_mode&0o077:
            raise Halt('private_checkpoint_required')
        state=json.loads(checkpoint.read_text())
        report,_=describe_backup(a.job/'backup', required_members(state),
            owner=profile['engine_id']+':'+profile['project'],
            registered_checksums=state.get('registered_backup_checksums'))
        print(json.dumps(report,ensure_ascii=False,indent=2))
        return 0 if report['status']=='passed' else 1
    if a.resume or a.run_job:
        if not a.job or a.job.parent.resolve()!=base or a.job.is_symlink():raise Halt('registered_job_required')
        workflow=Workflow(root,profile,a.job)
        if a.run_job:
            try:workflow.execute(resume=True)
            except BaseException:
                if not (a.job/'exit.json').exists():
                    workflow.state['status']='stopped_before_execution';workflow.save()
                    atomic(a.job/'exit.json',{'exit':1,'status':'stopped_before_execution','phase':workflow.state['phase']})
                raise
            return
        job=a.job
    else:
        if not a.release:raise Halt('fixed_release_required')
        # Check creates only private evidence; no image pulls, checkout, service or business mutation.
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        job=base/('upgrade-'+stamp+'-'+secrets.token_hex(4));job.mkdir(parents=True,mode=0o700)
        workflow=Workflow(root,profile,job)
        if a.clone_subnet:workflow.state['requested_clone_subnet']=a.clone_subnet
        if a.clone_postgres_image:
            workflow.state['requested_clone_postgres_image']=a.clone_postgres_image
        with lock(root/'.cw2-upgrade.lock'):plan=workflow.preflight(a.release,a.allow_prerelease)
        if a.check or a.dry_run:
            workflow.state['status']='checked_no_deployment_changes';workflow.save();print(json.dumps(plan,ensure_ascii=False,indent=2));return
    # SIGHUP-independent process; durable PID/checkpoint before returning the one-line continuation command.
    with lock(root/'.cw2-launch.lock'):
        with lock(root/'.cw2-upgrade.lock'):pass
        existing=root/'.cw2-active-job'
        if existing.exists():
            previous=Path(existing.read_text().strip())
            if previous!=job and (previous/'checkpoint.json').exists():
                state=json.loads((previous/'checkpoint.json').read_text())
                if state.get('status') in ('running','new','manual_recovery_required'):raise Halt('previous_job_requires_status_or_recovery')
        atomic(existing,str(job)+'\n')
        log=job/'coordinator.log'
        with log.open('ab') as stream:
            log.chmod(0o600)
            child=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--app-dir',str(root),'--run-job','--job',str(job)],
                stdin=subprocess.DEVNULL,stdout=stream,stderr=stream,start_new_session=True,cwd=root)
        atomic(job/'launcher.json',{'pid':child.pid,'job':str(job)})
    print('后台升级已启动；SSH失联不会自动重复操作。查看：')
    print('python3 scripts/safe-upgrade.py --app-dir '+str(root)+' --status --job '+str(job))


if __name__=='__main__':
    try:sys.exit(main())
    except Halt as exc:print(json.dumps({'status':'stopped','reason':str(exc),'next':'读取checkpoint/exit；保留现场，禁止盲目重复'},ensure_ascii=False),file=sys.stderr);sys.exit(1)
    except Exception:print('{"status":"stopped","reason":"unexpected_error_output_suppressed"}',file=sys.stderr);sys.exit(1)
