"""持久检查点、互斥、下载和固定发布身份。仅标准库。"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.request
import urllib.error
import secrets

REPO='lsgoodlionel/CW2.0'
DIGEST=re.compile(r'sha256:[0-9a-f]{64}')

class Halt(RuntimeError):
    """异常消息只能使用静态错误码，禁止拼接上游或配置正文。"""


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for data in iter(lambda:f.read(1024*1024),b''):h.update(data)
    return h.hexdigest()


def atomic(path,value):
    path=Path(path)
    if path.is_symlink():raise Halt('unsafe_output_link')
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.checkpoint-')
    try:
        os.fchmod(fd,0o600)
        with os.fdopen(fd,'w') as f:
            f.write(value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+'\n');f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
        fd=os.open(path.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


@contextlib.contextmanager
def lock(path):
    fd=os.open(path,os.O_CREAT|os.O_RDWR|getattr(os,'O_NOFOLLOW',0),0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise Halt('another_upgrade_is_running') from None
        yield
    finally:os.close(fd)


class Runner:
    def __init__(self,root,logs):self.root=Path(root);self.logs=Path(logs);self.logs.mkdir(parents=True,exist_ok=True,mode=0o700)
    def run(self,args,*,op,timeout=120,stdin=None,output=None,check=True,env=None):
        # Output is never printed or persisted verbatim. stderr commonly contains credentials/SQL parameters.
        begin=time.monotonic();out=open(output,'wb') if output else subprocess.PIPE
        source=open(stdin,'rb') if stdin else None
        try:
            p=subprocess.run(args,cwd=self.root,stdin=source if source else subprocess.DEVNULL,
                stdout=out,stderr=subprocess.PIPE,timeout=timeout,env=env)
        except subprocess.TimeoutExpired as exc:
            p=subprocess.CompletedProcess(args,124,exc.stdout or b'',exc.stderr or b'')
            if check:
                failure=Halt('bounded_command_timeout')
                failure.diagnostic=self.event(op,124,p.stdout,p.stderr,time.monotonic()-begin)
                raise failure from None
        finally:
            if source:source.close()
            if output:out.close();Path(output).chmod(0o600)
        stdout=p.stdout or b'';stderr=p.stderr or b''
        diagnostic=self.event(op,p.returncode,stdout,stderr,time.monotonic()-begin)
        if check and p.returncode:
            failure=Halt('command_failed_'+op)
            failure.diagnostic=diagnostic
            raise failure
        return p
    def event(self,op,code,out,err,elapsed):
        diagnostic_id=secrets.token_hex(8)
        if code and op in ('native_restore','clone_pg_ready','fresh_pg_ready','internal_network','fixed_child_pull','official_offline_load'):
            # Keep line order and causes, without credentials, object names, SQL or upstream text.
            lines=err.splitlines()[:32]
            detail={'id':diagnostic_id,'operation':op,'exit':code,'seconds':round(elapsed,3),
                    'stderr_bytes':len(err),'lines':[{'number':i,'bytes':len(line),'categories':diagnosis(line,code)}
                    for i,line in enumerate(lines,1)]}
            atomic(self.logs/'diagnostics'/(diagnostic_id+'.json'),detail)
        for stream,data in [('stdout',out),('stderr',err)]:
            path=self.logs/(stream+'.jsonl')
            fd=os.open(path,os.O_CREAT|os.O_APPEND|os.O_WRONLY,0o600)
            with os.fdopen(fd,'a') as f:
                f.write(json.dumps({'at':time.time(),'diagnostic_id':diagnostic_id,'operation':op,'exit':code,'seconds':round(elapsed,3),'bytes':len(data),
                    'sha256':hashlib.sha256(data).hexdigest(),'diagnosis':diagnosis(data,code),'content':'suppressed_sensitive_output'})+'\n');f.flush();os.fsync(f.fileno())
        return {'id':diagnostic_id,'operation':op,'exit':code,'seconds':round(elapsed,3),'categories':diagnosis(err,code)}
    def json(self,args,**kw):
        try:return json.loads(self.run(args,**kw).stdout)
        except (ValueError,TypeError):raise Halt('invalid_command_json') from None


def registry_reference(base,official_ref):
    from urllib.parse import urlsplit
    parsed=urlsplit(base)
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise Halt('https_registry_mirror_required')
    if not official_ref.startswith('ghcr.io/lsgoodlionel/cw2-') or '@sha256:' not in official_ref:
        raise Halt('official_fixed_digest_required')
    # Docker references carry host/path, not the HTTPS URL used by registration and source measurement.
    return parsed.netloc+parsed.path.rstrip('/')+'/'+official_ref.removeprefix('ghcr.io/')


def bounded_read(response,limit=8*1024*1024,seconds=20):
    start=time.monotonic();chunks=[];size=0
    while True:
        if time.monotonic()-start>seconds:raise Halt('http_total_time_budget')
        block=response.read1(min(65536,limit+1-size))
        if not block:break
        chunks.append(block);size+=len(block)
        if size>limit:raise Halt('metadata_too_large')
    return b''.join(chunks)


def fetch_json(url,headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'CW2-release-upgrade',**(headers or {})}),timeout=20) as r:
            data=bounded_read(r)
            if len(data)>8*1024*1024:raise Halt('metadata_too_large')
            return json.loads(data)
    except Halt:raise
    except Exception:raise Halt('metadata_request_failed') from None


def observed_local_v2048_macos(github, tag, commit, release_id, asset, native_run):
    """Accept only the independently executed and verified v2.0.48 ARM64 ZIP."""
    if (tag, commit, release_id) != ('v2.0.48', '777b3bd68fb102e0014536a5d550bad8daf4b0e8', 495844187):
        return None
    expected = (933845833, 126381072,
                'sha256:138deaa30437e4b9abc983b6e2e68c9f2603d60eba5a42dc41b6766cffc22dab',
                'https://github.com/lsgoodlionel/CW2.0/releases/download/v2.0.48/CWFinance-macos.zip')
    if tuple(asset.get(k) for k in ('id', 'size', 'digest', 'browser_download_url')) != expected:
        return None
    if not native_run or native_run.get('id') != 51548433884 or native_run.get('head_sha') != commit:
        return None
    if native_run.get('status') != 'completed' or native_run.get('conclusion') not in ('failure', 'cancelled'):
        return None
    attempt = native_run.get('run_attempt')
    if type(attempt) is not int or attempt < 1:
        return None
    jobs = github(f'/actions/runs/51548433884/attempts/{attempt}/jobs')['jobs']
    names = {
        'build (macos-latest, CWFinance-macos.zip)',
        'build (ubuntu-latest, CWFinance-linux)',
        'build (windows-latest, CWFinance-windows.exe)',
        '同步安装包验收状态到Release',
    }
    by_name = {job.get('name'): job for job in jobs}
    if len(jobs) != len(names) or set(by_name) != names:
        return None
    mac = by_name.pop('build (macos-latest, CWFinance-macos.zip)')
    if not all(job.get('status') == 'completed' and job.get('conclusion') == 'success'
               for job in by_name.values()):
        return None
    if (mac.get('status'), mac.get('conclusion'), mac.get('runner_id'), mac.get('steps')) != ('completed', 'cancelled', 0, []):
        return None
    job_id = mac.get('id')
    if type(job_id) is not int or job_id <= 0:
        return None
    notes = github(f'/check-runs/{job_id}/annotations')
    messages = {note.get('message') for note in notes}
    if not {'The job was not acquired by Runner of type hosted even after multiple attempts',
            'Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times.'} <= messages:
        return None
    return {'source': 'independently_executed_local_arm64', 'asset_id': expected[0],
            'size': expected[1], 'digest': expected[2], 'version': '2.0.48',
            'commit': commit, 'released': '2026-12-24',
            'hosted_run_id': native_run['id'], 'hosted_job_id': job_id, 'hosted_conclusion': 'cancelled'}


def release(tag,allow_prerelease=False):
    if not re.fullmatch(r'v\d+\.\d+\.\d+',tag):raise Halt('fixed_release_required')
    def github(path):
        headers={'Accept':'application/vnd.github+json'}
        if os.getenv('CW_GITHUB_TOKEN'):headers['Authorization']='Bearer '+os.environ['CW_GITHUB_TOKEN']
        return fetch_json('https://api.github.com/repos/'+REPO+path,headers)
    value=github('/releases/tags/'+tag);commit=value.get('target_commitish','')
    if value.get('draft') or (value.get('prerelease') and not allow_prerelease) or not re.fullmatch('[0-9a-f]{40}',commit):raise Halt('release_not_ready')
    if any(x in value.get('name','').lower() for x in ('暂停部署','不可部署','do not deploy')):raise Halt('release_suspended')
    ref=github('/git/ref/tags/'+tag)['object']
    if ref['type']=='tag':ref=github('/git/tags/'+ref['sha'])['object']
    if ref.get('type')!='commit' or ref['sha']!=commit:raise Halt('tag_commit_mismatch')
    required={'CWFinance-linux','CWFinance-macos.zip','CWFinance-windows.exe'}
    for component in ('backend','frontend'):
        prefix=f'CW2-{component}-{tag}-linux-amd64'
        required.update(prefix+x for x in ('.json','.tar.gz','.sha256'))
    assets={x['name']:x for x in value['assets'] if x['state']=='uploaded'}
    if not required<=set(assets) or any(not DIGEST.fullmatch(assets[x].get('digest','')) for x in required):raise Halt('nine_release_assets_required')
    runs=github('/actions/runs?head_sha='+commit+'&per_page=100')['workflow_runs']
    latest={}
    for r in runs:
        key=(r.get('path'),r.get('head_branch'))
        if key not in latest or r['id']>latest[key]['id']:latest[key]=r
    good=[r for r in latest.values() if r.get('head_sha')==commit and r.get('status')=='completed' and r.get('conclusion')=='success']
    for path in ('ci.yml','docker-images.yml'):
        if not any(r.get('path')=='.github/workflows/'+path for r in good):raise Halt('release_ci_not_successful')
    if not all(any(r.get('path')=='.github/workflows/docker-images.yml' and r.get('head_branch')==b for r in good) for b in ('main',tag)):raise Halt('both_image_builds_required')
    native_path = '.github/workflows/native-build.yml'
    attestation = None
    if not any(r.get('path') == native_path for r in good):
        if not value.get('prerelease') and len(value['assets']) == len(required):
            attestation = observed_local_v2048_macos(github, tag, commit, value.get('id'),
                                                     assets['CWFinance-macos.zip'], latest.get((native_path,tag)))
        if not attestation:raise Halt('release_ci_not_successful')
    result = {'tag':tag,'commit':commit,'prerelease':bool(value.get('prerelease')),'url':value['html_url'],'assets':{n:{k:assets[n][k] for k in ('name','size','digest','browser_download_url')} for n in required},
        'ci':[{'id':r['id'],'url':r['html_url'],'conclusion':r['conclusion']} for r in good]}
    if attestation:
        result['native_macos_attestation'] = attestation
    return result


def download(asset,directory,mirrors,runner):
    """对同一 Range 校验字节后测速；续传只接受206且起点精确，最终官方摘要兜底。"""
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    target=directory/asset['name'];partial=target.with_suffix(target.suffix+'.partial')
    expected=asset['digest'].split(':')[1];size=asset['size']
    if target.exists() and target.stat().st_size==size and sha(target)==expected:return target
    official=asset['browser_download_url'];urls=[official]+[base.rstrip('/')+'/'+official for base in mirrors]
    samples=[];reference=None
    for index,url in enumerate(urls):
        start=time.monotonic()
        try:
            req=urllib.request.Request(url,headers={'Range':'bytes=0-65535','User-Agent':'CW2-release-upgrade'})
            with urllib.request.urlopen(req,timeout=10) as r:
                data=bounded_read(r,limit=65536,seconds=10)
                if r.status!=206 or not r.headers.get('Content-Range','').startswith('bytes 0-'):continue
                if index==0:reference=hashlib.sha256(data).hexdigest()
                if reference and hashlib.sha256(data).hexdigest()==reference:samples.append((time.monotonic()-start,url))
        except Exception:continue
    if not samples:raise Halt('no_verified_download_source')
    atomic(directory/(asset['name']+'.sources.json'),{'official_sample_sha256':reference,'candidates':[{'seconds':round(s,3),'sample_bytes':min(65536,size),'bytes_per_second':round(min(65536,size)/max(s,.001)),'official':u==official} for s,u in sorted(samples)]})
    ranked=sorted(samples)
    attempts=list(dict.fromkeys([ranked[0][1],official]))
    for url in attempts:
        for attempt in range(1):
            offset=partial.stat().st_size if partial.exists() else 0
            if offset>size:raise Halt('partial_too_large')
            if offset==size:
                if sha(partial)==expected:os.replace(partial,target);return target
                raise Halt('download_digest_mismatch')
            headers={'User-Agent':'CW2-release-upgrade'}
            if offset:headers['Range']=f'bytes={offset}-'
            begin=time.monotonic()
            try:
                with urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=20) as r:
                    if offset and (r.status!=206 or not r.headers.get('Content-Range','').startswith(f'bytes {offset}-')):raise Halt('resume_range_not_honored')
                    with partial.open('ab') as f:
                        partial.chmod(0o600)
                        while data:=r.read1(65536):
                            if time.monotonic()-begin>300:raise Halt('download_time_budget')
                            f.write(data)
                            if f.tell()>size:raise Halt('download_size_overflow')
                        f.flush();os.fsync(f.fileno())
                if partial.stat().st_size==size and sha(partial)==expected:os.replace(partial,target);return target
            except Exception:
                runner.event('asset_resume',1,b'',b'',time.monotonic()-begin)
    raise Halt('verified_download_sources_exhausted')


def diagnosis(data,code):
    # Allowlisted categories only: never persist upstream lines, SQL, names or URIs.
    text=data[:65536].lower()
    patterns=[('authentication_failed',b'password authentication failed'),
        ('object_missing',b'does not exist'),('connection_refused',b'connection refused'),
        ('server_starting',b'the database system is starting up'),
        ('server_shutdown',b'the database system is shutting down'),
        ('archive_invalid',b'valid archive'),('archive_truncated',b'end of file'),('unsupported_archive',b'unsupported version'),('duplicate_object',b'already exists'),('connection_lost',b'closed the connection'),('constraint_violation',b'violates'),('no_subnets',b'address pools'),('network_overlap',b'overlap'),
        ('disk_full',b'no space left on device'),('permission_denied',b'permission denied'),
        ('dns_failure',b'no such host'),('tls_failure',b'certificate')]
    return [name for name,pattern in patterns if pattern in text] or [('timeout' if code==124 else 'unclassified_failure' if code else 'success')]
