"""固定制品到本机Compose的有界状态机；从不自动调用业务网关。"""
import copy
import hashlib
import ipaddress
from datetime import datetime,timezone
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
import urllib.error
import zipfile
from .backup_check import describe_backup, required_members
from .core import Halt,Runner,atomic,sha,lock,release,download,fetch_json,DIGEST,bounded_read,registry_reference

COMPOSE_OVERRIDE='docker-compose.override.yml'
JOURNAL_TARGET='/data/deletion-journal'

WORKERS={'cw-transaction-sync','cw-mail-outbox','cw-alipay-from-messages','platform-backup','subscription-renewal'}


def image_identity(component,tag,commit):
    repo='lsgoodlionel/cw2-'+component
    token=fetch_json('https://ghcr.io/token?service=ghcr.io&scope=repository:'+repo+':pull')['token']
    headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json'}
    def raw(path):
        try:
            with urllib.request.urlopen(urllib.request.Request('https://ghcr.io/v2/'+repo+'/'+path,headers=headers),timeout=20) as r:return bounded_read(r)
        except Exception:raise Halt('registry_metadata_failed') from None
    index=raw('manifests/'+tag);data=json.loads(index)
    if 'manifests' in data:
        matches=[m for m in data['manifests'] if m.get('platform',{}).get('architecture')=='amd64' and m.get('platform',{}).get('os')=='linux']
        if len(matches)!=1:raise Halt('unique_amd64_child_required')
        digest=matches[0]['digest'];body=raw('manifests/'+digest)
        if 'sha256:'+__import__('hashlib').sha256(body).hexdigest()!=digest:raise Halt('registry_manifest_digest')
        data=json.loads(body)
    else:digest='sha256:'+__import__('hashlib').sha256(index).hexdigest()
    config=data['config']['digest'];body=raw('blobs/'+config)
    if 'sha256:'+__import__('hashlib').sha256(body).hexdigest()!=config:raise Halt('registry_config_digest')
    value=json.loads(body)
    if value.get('architecture')!='amd64' or value.get('os')!='linux' or value.get('config',{}).get('Labels',{}).get('org.opencontainers.image.revision')!=commit:raise Halt('registry_identity')
    return {'ref':'ghcr.io/'+repo+'@'+digest,'digest':digest,'config':config,'commit':commit,'bytes':sum(l['size'] for l in data['layers'])}


class Workflow:
    def __init__(self,root,profile,job):
        self.root=Path(root);self.profile=profile;self.job=Path(job)
        self.runner=Runner(self.root,self.job/'logs');self.state_path=self.job/'checkpoint.json'
        self.state=json.loads(self.state_path.read_text()) if self.state_path.exists() else {'format':1,'id':secrets.token_hex(8),'phase':'new','stages':{},'status':'new'}
        self.prefix='cwu'+self.state['id'];self.project=profile['project']
        self.runtime=Path(__file__).resolve().parents[1]/'upgrade-runtime.py'
    def save(self):atomic(self.state_path,self.state)
    def dc(self,*args,envfile=None,override=None):
        cmd=['docker','compose','--project-directory',str(self.root),'-p',self.project,'--env-file',str(envfile or self.root/'.env'),'-f',str(self.root/'docker-compose.yml')]
        local=self.compose_override()
        if local:cmd+=['-f',str(local)]
        if override:cmd+=['-f',str(override)]
        return cmd+list(args)
    def run(self,args,op,**kwargs):return self.runner.run(args,op=op,**kwargs)
    def js(self,args,op,**kwargs):return self.runner.json(args,op=op,**kwargs)
    def inspect(self,name):return self.js(['docker','inspect',name],'inspect')[0]
    def container(self,service):
        cid=self.run(self.dc('ps','-q',service),'compose_ps').stdout.decode().strip()
        if not cid or '\n' in cid:raise Halt('one_container_per_service_required')
        return self.inspect(cid)
    def probe(self,action,clone=False,*,output=None,rw=False,reference=None,old=False):
        source=self.state['old'];network=self.prefix+'_net' if clone else self.state['network']
        uploads=self.prefix+'_uploads' if clone else self.profile['uploads_volume']
        env=self.job/('clone.env' if clone else 'probe.env')
        image=self.state['images']['backend']['config'] if clone else source['backend']['Image']
        cmd=['docker','run','--rm','--pull','never','--network',network,'--env-file',str(env),
            '-v',uploads+':/data/uploads'+('' if rw else ':ro'),'-v',str(self.runtime)+':/upgrade-runtime.py:ro','-v',str(self.job)+':/evidence:ro',
            image,'python','/upgrade-runtime.py',*action]
        if reference:cmd+=['/evidence/'+Path(reference).name]
        if output:
            self.run(cmd,'runtime_'+action[0],timeout=180,output=output);return None
        return self.js(cmd,'runtime_'+action[0],timeout=180)
    def envfile(self,path,values):
        if any('\n' in str(v) or '\r' in str(v) for v in values.values()):raise Halt('multiline_environment_not_supported')
        atomic(path,''.join(k+'='+str(v)+'\n' for k,v in values.items()))
    def compose_override(self):
        path=self.root/COMPOSE_OVERRIDE
        if path.is_symlink():raise Halt('unsafe_compose_override')
        if not path.exists():return None
        info=path.stat()
        if not path.is_file() or info.st_uid!=os.geteuid() or info.st_mode&0o077:
            raise Halt('private_compose_override_required')
        return path

    def configuration_hashes(self):
        names=['.env','docker-compose.yml']
        if self.compose_override():names.append(COMPOSE_OVERRIDE)
        if any((self.root/name).is_symlink() for name in names):raise Halt('unsafe_deployment_path')
        return {name:sha(self.root/name) for name in names}

    def journal_binding(self,backend):
        env=dict(v.split('=',1) for v in backend['Config']['Env'])
        target,anchor=(env.get(key,'') for key in ('CW_DELETION_JOURNAL_DIR','CW_DELETION_DEPLOYMENT_ID'))
        mounts=[m for m in backend['Mounts'] if m['Destination']==JOURNAL_TARGET]
        if not (target or anchor or mounts):return None
        if target!=JOURNAL_TARGET or not anchor or not env.get('AUTH_SECRET') or len(mounts)!=1:
            raise Halt('retention_journal_binding_missing')
        mount=mounts[0]
        volume=mount.get('Name')
        if mount.get('Type')!='volume' or not volume or volume in (self.profile['uploads_volume'],self.profile['db_volume']):
            raise Halt('retention_journal_requires_separate_named_volume')
        return {'volume':volume,'target':target,'rw':bool(mount.get('RW')),
                'anchor_fingerprint':hashlib.sha256(anchor.encode()).hexdigest(),
                'auth_fingerprint':hashlib.sha256(env['AUTH_SECRET'].encode()).hexdigest()}

    def guard_journal_compose(self,backend,config,binding):
        service=config['services']['backend']
        running=dict(v.split('=',1) for v in backend['Config']['Env'])
        env=service.get('environment',{})
        mounts=[m for m in service.get('volumes',[]) if m.get('target')==JOURNAL_TARGET]
        fields=('CW_DELETION_JOURNAL_DIR','CW_DELETION_DEPLOYMENT_ID')
        if not binding:
            if mounts or any(env.get(k) for k in fields):
                raise Halt('retention_journal_not_in_running_backend')
            return
        if any(env.get(k)!=running[k] for k in (*fields,'AUTH_SECRET')) or len(mounts)!=1:
            raise Halt('retention_journal_not_in_resolved_compose')
        mount=mounts[0]
        volume=config.get('volumes',{}).get(mount.get('source'),{})
        if mount.get('type')!='volume' or volume.get('name')!=binding['volume'] or bool(not mount.get('read_only'))!=binding['rw']:
            raise Halt('retention_journal_mount_drift')

    def journal_probe(self,copy_to_clone=False):
        binding=self.state.get('journal')
        if not binding:return None
        self.run(['docker','volume','inspect',binding['volume']],'retention_volume_exists')
        args=['docker','run','--rm','--pull','never','--network','none',
              '--env-file',str(self.job/'probe.env'),'--mount',
              f"type=volume,source={binding['volume']},target={JOURNAL_TARGET},readonly,volume-nocopy",
              '-v',str(self.runtime)+':/upgrade-runtime.py:ro']
        if copy_to_clone:
            args+=['-v',self.prefix+'_journal:/clone-journal',
                   '-v',str(self.job/'clone.env')+':/clone-journal.env:ro']
        return self.js(args+[self.state['old']['backend']['Image'],'python','/upgrade-runtime.py',
                            'journal-copy' if copy_to_clone else 'journal-inspect'],'retention_journal_probe')

    def clone_journal_mount(self):
        return ['-v',self.prefix+'_journal:'+JOURNAL_TARGET+':ro'] if self.state.get('journal') else []

    def verify_journal_point(self):
        if self.state.get('journal') and self.journal_probe()!=json.loads((self.job/'backup/journal-before.json').read_text()):
            raise Halt('retention_journal_changed_since_backup')

    def clean_checkout(self):
        status=self.run(['git','status','--porcelain'],'git_status').stdout.decode().splitlines()
        owned={'.cw2-upgrade.json','.cw2-upgrade.lock','.cw2-launch.lock','.cw2-active-job','.upgrade-completed.json'}
        if self.compose_override():owned.add(COMPOSE_OVERRIDE)
        if any(not (line.startswith('?? ') and line[3:] in owned) for line in status):raise Halt('dirty_deployment_checkout')

    def inspect_source(self, *, require_amd64=True):
        if socket.gethostname()!=self.profile['hostname']:raise Halt('host_identity_changed')
        if self.root.resolve()!=self.root or any((self.root/x).is_symlink() for x in ('.env','docker-compose.yml')):raise Halt('unsafe_deployment_path')
        if (self.root/'.env').stat().st_mode&0o077:raise Halt('env_requires_0600')
        if self.run(['git','remote','get-url','origin'],'git_origin').stdout.decode().strip()!='https://github.com/lsgoodlionel/CW2.0.git':raise Halt('unregistered_repository')
        self.clean_checkout()
        context=self.js(['docker','context','inspect'],'docker_context')[0]
        if not context['Endpoints']['docker']['Host'].startswith('unix://'):raise Halt('local_docker_required')
        engine=self.js(['docker','info','--format','{{json .}}'],'docker_info')
        if engine['ID']!=self.profile['engine_id']:raise Halt('docker_engine_changed')
        if require_amd64 and engine['Architecture'] not in ('x86_64','amd64'):raise Halt('release_offline_path_requires_amd64')
        old={s:self.container(s) for s in ('backend','frontend','db')}
        if any(c['State']['Status']!='running' for c in old.values()):raise Halt('old_stack_not_running')
        for service,dest,key in [('backend','/data/uploads','uploads_volume'),('db','/var/lib/postgresql/data','db_volume')]:
            mounts=[m for m in old[service]['Mounts'] if m['Destination']==dest and m['Type']=='volume']
            if len(mounts)!=1 or mounts[0]['Name']!=self.profile[key]:raise Halt('registered_volume_mismatch')
        if old['db']['HostConfig'].get('PortBindings') or old['backend']['HostConfig'].get('PortBindings'):raise Halt('api_or_database_has_host_ports')
        networks=set(old['backend']['NetworkSettings']['Networks'])&set(old['db']['NetworkSettings']['Networks'])
        if len(networks)!=1:raise Halt('ambiguous_database_network')
        sha_old=self.run(['git','rev-parse','HEAD'],'git_head').stdout.decode().strip()
        if (self.root/'.deployed_sha').read_text().strip()!=sha_old:raise Halt('deployed_sha_drift')
        for service in ('backend','frontend'):
            meta=self.js(['docker','image','inspect',old[service]['Image']],'old_image')[0]
            if meta['Config'].get('Labels',{}).get('org.opencontainers.image.revision')!=sha_old:raise Halt('old_image_revision_drift')
        config=self.js(self.dc('config','--format','json'),'compose_config')
        binding=self.journal_binding(old['backend'])
        self.guard_journal_compose(old['backend'],config,binding)
        for service in ('backend','db'):
            running=dict(v.split('=',1) for v in old[service]['Config']['Env'])
            if any(str(v)!=running.get(k) for k,v in config['services'][service].get('environment',{}).items()):raise Halt('runtime_environment_drift')
        return old, next(iter(networks)), sha_old, config, binding

    def record_source(self, source, minimum):
        old, network, sha_old, config, binding = source
        # Persist only operational metadata; container env/config goes to dedicated private files below.
        self.state.update(old={s:{k:c[k] for k in ('Id','Image')} for s,c in old.items()},
            network=network,old_sha=sha_old,config_hashes=self.configuration_hashes(),journal=binding,
            minimum_bytes=minimum)
        for s,c in old.items():
            for suffix,values in [('env',dict(v.split('=',1) for v in c['Config']['Env']))]:
                self.envfile(self.job/(s+'.'+suffix),values)
        backend_env=dict(v.split('=',1) for v in old['backend']['Config']['Env'])
        backend_env['ERROR_REPORT_ENABLED']='false';self.envfile(self.job/'probe.env',backend_env)
        atomic(self.job/'compose-private.json',config)
        if binding:self.journal_probe()
        self.save()

    def preflight(self,tag,allow_prerelease=False):
        source = self.inspect_source()
        clone_pg = self.clone_postgres_identity(source[0]['db']['Image'])
        identity=release(tag,allow_prerelease)
        if tuple(map(int,tag[1:].split('.'))) <= tuple(map(int,(self.root/'VERSION').read_text().strip().split('.'))):raise Halt('upgrade_must_be_newer')
        images={s:image_identity(s,tag,identity['commit']) for s in ('backend','frontend')}
        minimum=max(2*1024**3,4*sum(x['bytes'] for x in images.values()))
        if shutil.disk_usage(self.root).free<minimum:raise Halt('insufficient_host_capacity')
        self.state.update(release=identity,images=images)
        self.record_source(source, minimum)
        return {'tag':tag,'commit':identity['commit'],'ci':identity['ci'],'images':images,'minimum_free_bytes':minimum,'actual_free_bytes':shutil.disk_usage(self.root).free,
                'isolated_postgres':clone_pg}
    def stage(self,name,fn):
        attempts=self.state['stages'].get(name,{}).get('attempts',0)+1
        if attempts>2:raise Halt('phase_failed_twice_review_required')
        self.state['phase']=name;self.state['stages'][name]={'status':'running','started_at':time.time(),'attempts':attempts};self.save()
        begin=time.monotonic()
        try:
            result=fn();self.state['stages'][name].update(status='passed',seconds=round(time.monotonic()-begin,3));self.state.pop('failure',None);self.save();return result
        except BaseException as exc:
            if isinstance(exc,Halt) and hasattr(exc,'diagnostic'):
                self.state['stages'][name]['diagnostic']=exc.diagnostic
            self.state['stages'][name].update(status='failed',seconds=round(time.monotonic()-begin,3));self.save();raise
    def acquire(self):
        identity=self.state['release'];commit=identity['commit'];tag=identity['tag']
        self.run(['git','fetch','--no-tags','origin','refs/tags/'+tag+':refs/tags/'+tag],'fetch_fixed_tag',timeout=90)
        if self.run(['git','rev-parse',tag+'^{commit}'],'tag_sha').stdout.decode().strip()!=commit:raise Halt('fetched_tag_mismatch')
        # Exact fixed source is archived for reviewing target Compose/version and running target runtime/offline verifier.
        archive=self.job/'target.tar'
        self.run(['git','archive',commit,'scripts','docker-compose.yml','VERSION','frontend/public/version.json'],'target_source',output=archive)
        target=self.job/'target';target.mkdir(exist_ok=True,mode=0o700)
        with tarfile.open(archive) as tar:
            for m in tar:
                if not (m.isfile() or m.isdir()) or m.name.startswith('/') or '..' in Path(m.name).parts:raise Halt('unsafe_source_archive')
            tar.extractall(target,filter='data')
        if not (target/'scripts/upgrade-runtime.py').is_file():raise Halt('target_missing_upgrade_contract')
        # Always execute the runtime contract from the verified target SHA.
        self.runtime=target/'scripts/upgrade-runtime.py'
        for component,image in self.state['images'].items():
            local=self.run(['docker','image','inspect',image['config']],'cache_lookup',check=False)
            if local.returncode==0:
                self.verify_image(image);continue
            # Bounded registry measurement compares the same immutable manifest. Mirrors are local opt-in only.
            sources=[image['ref']]
            for base in self.profile.get('registry_mirrors',[]):sources.append(registry_reference(base,image['ref']))
            scored=[]
            for ref in sources:
                start=time.monotonic();p=self.run(['docker','manifest','inspect',ref],'registry_probe',timeout=20,check=False)
                if p.returncode==0:
                    try:
                        manifest=json.loads(p.stdout)
                        if manifest.get('config',{}).get('digest')!=image['config']:continue
                        scored.append((time.monotonic()-start,ref))
                    except ValueError:pass
            ranked=sorted(scored)
            candidates=[ranked[0][1]] if ranked else []
            if image['ref'] not in candidates:candidates.append(image['ref'])
            attempts=self.state.setdefault('pull_attempts',{}).setdefault(component,[])
            for ref in candidates:
                if len(attempts)>=2 or any(entry['ref']==ref for entry in attempts):continue
                entry={'ref':ref,'status':'started'}
                attempts.append(entry)
                self.save()
                p=self.run(['docker','pull','--platform','linux/amd64',ref],'fixed_child_pull',timeout=180,check=False)
                entry.update(status='finished',exit=p.returncode)
                self.save()
                if p.returncode==0:break
            else:
                for ext in ('.json','.tar.gz'):
                    name=f'CW2-{component}-{tag}-linux-amd64'+ext
                    download(identity['assets'][name],self.job/'assets',self.profile.get('download_mirrors',[]),self.runner)
                self.run([sys.executable,str(target/'scripts/offline-images.py'),'load','--directory',str(self.job/'assets'),
                    '--version',tag,'--commit',commit,'--component',component],'official_offline_load',timeout=300)
            self.verify_image(image)
        self.save()
    def clone_postgres_identity(self, source_id):
        selected = self.state.get('requested_clone_postgres_image')
        if selected is None:
            return None
        if not DIGEST.fullmatch(selected):
            raise Halt('clone_postgres_fixed_image_id_required')

        def inspect_image(image_id):
            image = self.js(['docker','image','inspect',image_id], 'clone_postgres_image_identity')[0]
            if image['Id'] != image_id or image['Os'] != 'linux':
                raise Halt('clone_postgres_image_identity_mismatch')
            env = dict(value.split('=', 1) for value in image['Config']['Env'])
            version = re.fullmatch(r'(1[6-9]|[2-9][0-9])\.([0-9]{1,2})', env.get('PG_VERSION', ''))
            if not version or env.get('PG_MAJOR') != version[1]:
                raise Halt('clone_postgres_version_metadata_invalid')
            return image['Architecture'], int(version[1]), int(version[2])

        source = inspect_image(source_id)
        candidate = inspect_image(selected)
        if candidate[:2] != source[:2]:
            raise Halt('clone_postgres_platform_or_major_mismatch')
        if candidate[2] < source[2]:
            raise Halt('clone_postgres_minor_downgrade')
        identity = {'source_image_id': source_id, 'image_id': selected, 'architecture': candidate[0],
                    'source_version_num': source[1]*10000+source[2],
                    'server_version_num': candidate[1]*10000+candidate[2]}
        if self.state.get('clone_postgres_identity', identity) != identity:
            raise Halt('clone_postgres_identity_changed')
        self.state['clone_postgres_identity'] = identity
        self.save()
        return identity

    def verify_clone_postgres(self, dbname, image_id, identity):
        container = self.inspect(self.prefix+'_db')
        hosts = container['HostConfig']
        mounts = [(m['Type'],m.get('Name'),m['Destination']) for m in container['Mounts']]
        if (container['Image'] != image_id or container.get('RestartCount') or hosts.get('PortBindings') or hosts.get('Privileged')
                or set(container['NetworkSettings']['Networks']) != {self.prefix+'_net'}
                or mounts != [('volume',self.prefix+'_pg','/var/lib/postgresql/data')]):
            raise Halt('clone_postgres_exposure_or_image_mismatch')
        network = self.js(['docker','network','inspect',self.prefix+'_net'], 'clone_postgres_network_identity')[0]
        if not network['Internal'] or (network.get('Labels') or {}).get('cw2.upgrade.job') != self.state['id']:
            raise Halt('clone_postgres_network_not_isolated')
        version = self.run(['docker','exec',self.prefix+'_db','sh','-c',
            'export PGPASSWORD="$POSTGRES_PASSWORD" PGCONNECT_TIMEOUT=2; exec psql -h 127.0.0.1 -U cw_upgrade -d "$1" -XAt -v ON_ERROR_STOP=1 -c "SHOW server_version_num"',
            'cw-version',dbname], 'clone_postgres_server_version', timeout=6).stdout.strip()
        if not version.isdigit() or (identity and int(version) != identity['server_version_num']):
            raise Halt('clone_postgres_runtime_version_mismatch')
        self.state['clone_postgres_runtime']={'image_id':image_id, 'server_version_num':int(version),
                                              'private_volume':True,'internal_network':True}
        self.save()

    def wait_postgres(self,dbname,op,seconds=60):
        deadline=time.monotonic()+seconds;stable=0
        # Official entrypoint's temporary server only listens on a Unix socket.
        # Explicit TCP and a query against the intended DB reject that server.
        while time.monotonic()<deadline:
            p=self.run(['docker','exec',self.prefix+'_db','sh','-c',
                'export PGPASSWORD="$POSTGRES_PASSWORD" PGCONNECT_TIMEOUT=2; exec psql -h 127.0.0.1 -U cw_upgrade -d "$1" -XAt -v ON_ERROR_STOP=1 -c "SELECT 1"','cw-readiness',dbname],op,timeout=min(5,max(.1,deadline-time.monotonic())),check=False)
            stable=stable+1 if p.returncode==0 and p.stdout.strip()==b'1' else 0
            if stable>=3:return
            health = self.inspect(self.prefix+'_db')['State']
            if health['Status'] in ('dead','exited'):
                self.state['clone_postgres_start_failure'] = {'exit_code':health['ExitCode'], 'oom_killed':health['OOMKilled']}
                self.save()
                raise Halt('isolated_postgres_exited_before_ready')
            time.sleep(min(1,max(0,deadline-time.monotonic())))
        raise Halt('postgres_tcp_query_timeout')

    def restore_postgres(self,dbname,archive):
        self.run(['docker','exec','-i',self.prefix+'_db','sh','-c',
                  'export PGPASSWORD="$POSTGRES_PASSWORD"; exec pg_restore -h 127.0.0.1 -U cw_upgrade -d "$1" --exit-on-error --no-owner --no-privileges',
                  'cw-restore',dbname],'native_restore',stdin=archive,timeout=180)

    def create_clone_network(self):
        ids=self.run(['docker','network','ls','-q'],'network_inventory').stdout.decode().split()
        nets=self.js(['docker','network','inspect',*ids],'network_subnets') if ids else []
        routes=self.js(['ip','-j','-4','route','show','table','all'],'host_routes')
        occupied=[]
        try:
            for net in nets:
                for cfg in net.get('IPAM',{}).get('Config') or []:
                    if cfg.get('Subnet'):occupied.append(ipaddress.ip_network(cfg['Subnet'],strict=False))
            for route in routes:
                dest=route.get('dst')
                if dest and dest not in ('default','0.0.0.0/0'):occupied.append(ipaddress.ip_network(dest,strict=False))
            explicit=self.state.get('requested_clone_subnet',self.profile.get('clone_subnet'))
            candidates=[ipaddress.ip_network(explicit,strict=True)] if explicit else ipaddress.ip_network('172.30.0.0/16').subnets(new_prefix=28)
            chosen=None
            for candidate in candidates:
                if candidate.version!=4 or candidate.prefixlen<16 or candidate.prefixlen>28 or not any(candidate.subnet_of(block) for block in (ipaddress.ip_network('10.0.0.0/8'),ipaddress.ip_network('172.16.0.0/12'),ipaddress.ip_network('192.168.0.0/16'))):
                    raise Halt('invalid_clone_subnet')
                if not any(candidate.overlaps(other) for other in occupied if other.version==4):chosen=candidate;break
        except ValueError:raise Halt('invalid_clone_subnet') from None
        if chosen is None:raise Halt('clone_subnet_conflict' if explicit else 'clone_subnet_exhausted')
        self.state['clone_subnet']=str(chosen);self.save()
        self.run(['docker','network','create','--internal','--subnet',str(chosen),'--label','cw2.upgrade.job='+self.state['id'],self.prefix+'_net'],'internal_network')

    def fresh_rehearsal(self):
        """首次安装无历史库：新独占PG/附件卷，完整五worker启动/重启和会话守卫。"""
        self.clone_cleanup()
        pg=self.js(['docker','image','inspect','postgres:16-alpine'],'cached_postgres')[0]
        if pg['Os']!='linux' or pg['Architecture']!='amd64':raise Halt('cached_postgres_amd64_required')
        self.create_clone_network()
        for name in ('pg','uploads'):self.run(['docker','volume','create','--label','cw2.upgrade.job='+self.state['id'],self.prefix+'_'+name],'fresh_isolated_volume')
        pw=secrets.token_hex(24);dbname='cw_upgrade_'+self.state['id']
        self.envfile(self.job/'clone-db.env',{'POSTGRES_USER':'cw_upgrade','POSTGRES_PASSWORD':pw,'POSTGRES_DB':dbname})
        config=self.js(self.dc('config','--format','json'),'fresh_compose')
        values={k:str(v) for k,v in config['services']['backend']['environment'].items()}
        values.update(DATABASE_URL=f'postgresql+psycopg://cw_upgrade:{pw}@db:5432/{dbname}',CW_UPGRADE_ISOLATED='1',CW_CLONE_API=self.prefix+'_api',ERROR_REPORT_ENABLED='false',ADMIN_PASSWORD='')
        values.pop('CW_BUILD_COMMIT',None)
        values['AUTH_SECRET']=secrets.token_urlsafe(48)
        self.envfile(self.job/'clone.env',values)
        self.run(['docker','run','-d','--pull','never','--name',self.prefix+'_db','--label','cw2.upgrade.job='+self.state['id'],
            '--network',self.prefix+'_net','--network-alias','db','--env-file',str(self.job/'clone-db.env'),'-v',self.prefix+'_pg:/var/lib/postgresql/data',pg['Id']],'fresh_postgres')
        self.wait_postgres(dbname,'fresh_pg_ready')
        args=['docker','run','--rm','--pull','never','--network',self.prefix+'_net','--env-file',str(self.job/'clone.env'),'-v',self.prefix+'_uploads:/data/uploads',self.state['images']['backend']['config']]
        self.run(args+['python','-c','from app import main;from app.init_db import init_db;init_db()'],'fresh_schema')
        self.state['old']={'backend':{'Image':self.state['images']['backend']['config']}}
        self.clone_probe(['seed-session'],rw=True);self.clone_probe(['guard'],rw=True)
        baseline=self.clone_probe(['snapshot']);uploads=self.clone_probe(['files'])
        self.run(['docker','run','-d','--pull','never','--name',self.prefix+'_api','--label','cw2.upgrade.job='+self.state['id'],
            '--network',self.prefix+'_net','--env-file',str(self.job/'clone.env'),'-v',self.prefix+'_uploads:/data/uploads',
            '-v',str(self.runtime)+':/upgrade-runtime.py:ro',self.state['images']['backend']['config'],'python','/upgrade-runtime.py','serve'],'fresh_lifespan')
        try:
            self.wait_clone();time.sleep(35)
            if self.clone_probe(['snapshot'])!=baseline or self.clone_probe(['files'])!=uploads:raise Halt('fresh_worker_changed_baseline')
            self.run(['docker','restart',self.prefix+'_api'],'fresh_restart');self.wait_clone();time.sleep(35)
            if self.clone_probe(['snapshot'])!=baseline:raise Halt('fresh_restart_not_idempotent')
            self.state['session']=self.clone_probe(['session-test'],rw=True)
            self.state['tenant_matrix']=self.clone_probe(['tenant-matrix'],rw=True)
        finally:self.clone_cleanup()
        self.state['fresh_rehearsal_verified']=True;self.save()

    def verify_image(self,image):
        value=self.js(['docker','image','inspect',image['config']],'verify_image')[0]
        if value['Id']!=image['config'] or value['Os']!='linux' or value['Architecture']!='amd64' or value['Config'].get('Labels',{}).get('org.opencontainers.image.revision')!=image['commit']:raise Halt('local_image_identity_mismatch')
    def stop_old(self):
        # Intent is durable before stop; recovery always starts the exact old config if this phase is interrupted.
        self.state['source_stopped']=True;self.save()
        self.run(self.dc('stop','frontend','backend'),'stop_writers',timeout=90)
        for s in ('backend','frontend'):
            if self.inspect(self.state['old'][s]['Id'])['State']['Running']:raise Halt('writer_still_running')
    def restart_old(self):
        self.run(self.dc('start','backend','frontend'),'restore_old_service',timeout=90)
        self.state['source_stopped']=False;self.save()
    def backup(self):
        backup=self.job/'backup';backup.mkdir(exist_ok=True,mode=0o700)
        if (backup/'complete.json').exists():
            self.verify_backup();return
        capacity=self.probe(['capacity'])
        required=4*(capacity['database_bytes']+capacity['upload_bytes'])+self.state['minimum_bytes']
        if shutil.disk_usage(self.job).free<required or capacity['upload_free_bytes']<required:raise Halt('insufficient_restore_capacity')
        self.stop_old()
        try:
            self.probe(['snapshot'],output=backup/'database-before.json')
            self.probe(['files'],output=backup/'files-before.json')
            if self.state.get('journal'):self.backup_journal(backup)
            # Reject unrelated direct PG writers in a claimed maintenance window.
            query='SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type=\'client backend\''
            p=self.run(['docker','exec',self.state['old']['db']['Id'],'sh','-c','exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c '+__import__('shlex').quote(query)],'database_exclusive')
            if p.stdout.strip()!=b'0':raise Halt('unexpected_database_client')
            self.run(['docker','exec',self.state['old']['db']['Id'],'sh','-c','exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc'],'native_dump',output=backup/'database.dump',timeout=180)
            self.run(['docker','run','--rm','--pull','never','--network','none','-v',self.profile['uploads_volume']+':/data/uploads:ro',
                self.state['old']['backend']['Image'],'tar','-cf','-','-C','/data/uploads','.'],'native_uploads',output=backup/'uploads.tar',timeout=180)
            # Application ZIP is supplemental; use isolated one-off old image, never a tenant ZIP as PG substitute.
            self.run(['docker','run','--rm','--pull','never','--network',self.state['network'],'--env-file',str(self.job/'probe.env'),'-v',self.profile['uploads_volume']+':/data/uploads:ro',
                self.state['old']['backend']['Image'],'python','-m','app.backup_cli'],'application_zip',output=backup/'application.zip',timeout=180)
            with zipfile.ZipFile(backup/'application.zip') as z:
                if z.testzip():raise Halt('application_zip_corrupt')
            self.run(['docker','exec','-i',self.state['old']['db']['Id'],'pg_restore','--list'],'dump_catalog',stdin=backup/'database.dump')
            config_hashes=self.configuration_hashes()
            if config_hashes!=self.state['config_hashes']:raise Halt('backup_configuration_changed')
            for name in (*config_hashes,'.deployed_sha','VERSION'):
                atomic(backup/name,(self.root/name).read_text())
            if any(sha(backup/name)!=value for name,value in config_hashes.items()):
                raise Halt('backup_configuration_changed')
            self.probe(['snapshot'],output=self.job/'backup-after.json');self.probe(['files'],output=self.job/'backup-files-after.json')
            if json.loads((backup/'database-before.json').read_text())!=json.loads((self.job/'backup-after.json').read_text()) or json.loads((backup/'files-before.json').read_text())!=json.loads((self.job/'backup-files-after.json').read_text()):raise Halt('backup_concurrent_change')
            self.verify_journal_point()
            checksums={p.name:sha(p) for p in backup.iterdir() if p.is_file()}
            atomic(backup/'complete.json',{'owner':self.profile['engine_id']+':'+self.project,'checksums':checksums,'restore_verified':False})
            self.verify_backup()
            self.state['backup_verified']=True;self.save()
        finally:self.restart_old()
    def backup_journal(self, backup):
        atomic(backup/'journal-before.json', self.journal_probe())

    def required_backup_files(self):
        return required_members(self.state)

    def verify_backup(self, checkpoint=None):
        report, meta = describe_backup(self.job/'backup', self.required_backup_files(),
            owner=self.profile['engine_id']+':'+self.project,
            registered_checksums=self.state.get('registered_backup_checksums'))
        stamp = str(time.time_ns())
        evidence = self.job/'logs'/('backup-verification-'+stamp+'.json')
        atomic(evidence, {**report,'stage':self.state['phase'],'checkpoint':checkpoint})
        if report['status'] != 'passed':
            self.state['backup_verification_evidence'] = evidence.name
            self.save()
            raise Halt(report['reason'])
        if 'registered_backup_checksums' not in self.state:
            self.state['registered_backup_checksums'] = report['registered_checksums_sha256']
            self.save()
        return meta
    def clone_probe(self,action,**kwargs):return self.probe(action,clone=True,**kwargs)
    def clone_cleanup(self):
        for kind,names in [('container',[self.prefix+'_api',self.prefix+'_db']),('volume',[self.prefix+'_pg',self.prefix+'_uploads',self.prefix+'_journal']),('network',[self.prefix+'_net'])]:
            for name in names:
                p=self.run(['docker',kind,'inspect',name],'clone_owned_inspect',check=False)
                if p.returncode:continue
                value=json.loads(p.stdout)[0];labels=value.get('Config',{}).get('Labels',{}) if kind=='container' else value.get('Labels',{})
                if labels.get('cw2.upgrade.job')!=self.state['id']:raise Halt('foreign_clone_resource')
                args=['docker',kind,'rm']+(['-f'] if kind=='container' else [])+[name]
                self.run(args,'cleanup_owned_clone',timeout=60)
    def restore_uploads(self, backup, expected_sha):
        archive = backup/'uploads.tar'
        size = archive.stat().st_size
        reader = Path(__file__).with_name('restore_archive.py')
        result = self.js(['docker','run','--rm','-i','--pull','never','--network','none',
            '-v',self.prefix+'_uploads:/dst','-v',str(reader)+':/archive-reader.py:ro',
            self.state['old']['backend']['Image'],'python','/archive-reader.py',str(size),expected_sha],
            'restore_uploads',stdin=archive,timeout=180)
        if result != {'sha256':expected_sha,'bytes':size}:
            raise Halt('restore_uploads_receipt_mismatch')
        self.state['clone_uploads_input']=result
        self.save()

    def clone(self):
        source_image = self.state['old']['db']['Image']
        self.state.pop('clone_postgres_start_failure',None)
        identity = self.clone_postgres_identity(source_image)
        clone_image = identity['image_id'] if identity else source_image
        self.verify_backup('before_clone')
        self.verify_journal_point();self.clone_cleanup()
        self.create_clone_network()
        for name in ('pg','uploads',*(['journal'] if self.state.get('journal') else [])):
            self.run(['docker','volume','create','--label','cw2.upgrade.job='+self.state['id'],self.prefix+'_'+name],'isolated_volume')
        pw=secrets.token_hex(24);dbname='cw_upgrade_'+self.state['id']
        self.envfile(self.job/'clone-db.env',{'POSTGRES_USER':'cw_upgrade','POSTGRES_PASSWORD':pw,'POSTGRES_DB':dbname})
        values=dict(line.split('=',1) for line in (self.job/'probe.env').read_text().splitlines())
        values.update(DATABASE_URL=f'postgresql+psycopg://cw_upgrade:{pw}@db:5432/{dbname}',CW_UPGRADE_ISOLATED='1',CW_CLONE_API=self.prefix+'_api')
        values.pop('CW_BUILD_COMMIT',None)
        values['AUTH_SECRET']=secrets.token_urlsafe(48)
        if self.state.get('journal'):
            values['CW_DELETION_DEPLOYMENT_ID']='isolated-'+self.state['id']
        self.envfile(self.job/'clone.env',values)
        if self.state.get('journal'):
            copied=self.journal_probe(copy_to_clone=True)
            if copied['source']!=json.loads((self.job/'backup/journal-before.json').read_text()):raise Halt('clone_journal_source_drift')
            self.state['clone_journal']={'verified':True,'entries':copied['source']['entries']}
            self.save()
        self.run(['docker','run','-d','--pull','never','--name',self.prefix+'_db','--label','cw2.upgrade.job='+self.state['id'],
            '--network',self.prefix+'_net','--network-alias','db','--env-file',str(self.job/'clone-db.env'),'-v',self.prefix+'_pg:/var/lib/postgresql/data',clone_image],'clone_postgres')
        self.wait_postgres(dbname,'clone_pg_ready')
        self.verify_clone_postgres(dbname,clone_image,identity)
        backup=self.job/'backup'
        self.restore_postgres(dbname,backup/'database.dump')
        meta = self.verify_backup('before_uploads_restore')
        self.restore_uploads(backup, meta['checksums']['uploads.tar'])
        self.verify_backup('after_uploads_restore')
        if self.clone_probe(['snapshot'])!=json.loads((backup/'database-before.json').read_text()):raise Halt('restored_database_mismatch')
        if self.clone_probe(['files'])!=json.loads((backup/'files-before.json').read_text()):raise Halt('restored_uploads_mismatch')
        # Raw restore verified before introducing the synthetic session and clone-only guards.
        self.clone_probe(['seed-session'],rw=True)
        self.state['clone_guards']=self.clone_probe(['guard'],rw=True);self.save()
        self.clone_probe(['snapshot'],output=self.job/'guarded-before.json')
        self.clone_probe(['files'],output=self.job/'guarded-files.json')
        target_api=['docker','run','-d','--pull','never','--name',self.prefix+'_api','--label','cw2.upgrade.job='+self.state['id'],
            '--network',self.prefix+'_net','--env-file',str(self.job/'clone.env'),'-v',self.prefix+'_uploads:/data/uploads',
            *self.clone_journal_mount(),'-v',str(self.runtime)+':/upgrade-runtime.py:ro',self.state['images']['backend']['config'],'python','/upgrade-runtime.py','serve']
        self.run(target_api,'clone_full_lifespan')
        self.wait_clone();self.state['migration']=self.clone_probe(['compare'],reference='guarded-before.json')
        baseline=self.clone_probe(['snapshot'])
        time.sleep(35)
        if self.clone_probe(['snapshot'])!=baseline:raise Halt('clone_worker_changed_database')
        if self.clone_probe(['files'])!=json.loads((self.job/'guarded-files.json').read_text()):raise Halt('clone_worker_changed_files')
        self.run(['docker','restart',self.prefix+'_api'],'restart_full_lifespan')
        self.wait_clone();time.sleep(35)
        if self.clone_probe(['snapshot'])!=baseline:raise Halt('restart_not_idempotent')
        if self.clone_probe(['files'])!=json.loads((self.job/'guarded-files.json').read_text()):raise Halt('restart_changed_uploads')
        # Both streams are checked, since Uvicorn emits startup completion on stderr.
        log=self.run(['docker','logs',self.prefix+'_api'],'clone_startup_logs')
        if b'Application startup complete' not in log.stdout+log.stderr:raise Halt('startup_completion_not_observed')
        self.state['session']=self.clone_probe(['session-test'],rw=True)
        self.run(['docker','rm','-f',self.prefix+'_api'],'replace_clone_with_old_image')
        prior=self.clone_probe(['snapshot'])
        # The successful session probe deletes its own temporary sample from uploads.
        files = json.loads((backup/'files-before.json').read_text())
        if self.clone_probe(['files'])!=files:raise Halt('session_probe_changed_original_files')
        self.run(['docker','run','-d','--pull','never','--name',self.prefix+'_api','--label','cw2.upgrade.job='+self.state['id'],
            '--network',self.prefix+'_net','--env-file',str(self.job/'clone.env'),'-v',self.prefix+'_uploads:/data/uploads',
            *self.clone_journal_mount(),'-v',str(self.runtime)+':/upgrade-runtime.py:ro',self.state['old']['backend']['Image'],'python','/upgrade-runtime.py','serve'],'old_runtime_on_migrated_copy')
        self.wait_clone(old=True);time.sleep(35)
        if self.clone_probe(['snapshot'])!=prior:raise Halt('old_runtime_changes_migrated_data')
        if self.clone_probe(['files'])!=files:raise Halt('old_runtime_changes_migrated_files')
        self.run(['docker','rm','-f',self.prefix+'_api'],'replace_old_clone')
        self.run(target_api,'target_matrix_lifespan')
        self.wait_clone()
        if self.clone_probe(['snapshot'])!=prior or self.clone_probe(['files'])!=files:
            raise Halt('target_after_rollback_fingerprint_mismatch')
        self.verify_clone_postgres(dbname,clone_image,identity)
        self.verify_journal_point()
        self.state['tenant_matrix']=self.clone_probe(['tenant-matrix'],rw=True)
        self.state['old_on_migrated_verified']=True
        self.state['clone_runtime']={'workers':sorted(WORKERS),'restart':True,'raw_restore_verified':True,'before_first_http_guard':True,'host_ports':False,'internal_network':True}
        self.save()
        self.run(['docker','stop',self.prefix+'_api',self.prefix+'_db'],'stop_verified_clone')
        meta=self.verify_backup('after_clone_shutdown');meta['restore_verified']=True
        meta['isolated_postgres']=self.state['clone_postgres_runtime']
        atomic(backup/'complete.json',meta)
    def wait_clone(self,old=False):
        code="import json,urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/__upgrade_workers',timeout=3).read().decode())"
        for _ in range(45):
            p=self.run(['docker','exec',self.prefix+'_api','python','-c',code],'clone_http',timeout=6,check=False)
            if p.returncode==0:
                value=json.loads(p.stdout);container=self.inspect(self.prefix+'_api')
                expected=WORKERS-{'subscription-renewal'} if old else WORKERS
                if not expected<=set(value['threads']):raise Halt('missing_background_worker')
                if container['RestartCount'] or container['State']['OOMKilled'] or container['HostConfig'].get('PortBindings') or set(container['NetworkSettings']['Networks'])!={self.prefix+'_net'}:raise Halt('clone_runtime_exposure')
                if old:
                    if value['build'].get('build_commit')!=self.state['old_sha']:raise Halt('old_runtime_revision_mismatch')
                else:self.check_build(value['build'])
                return value
            time.sleep(1)
        raise Halt('clone_api_timeout')
    def check_build(self,value):
        version=json.loads((self.job/'target/frontend/public/version.json').read_text())
        if any(value.get(k)!=v for k,v in {'version':self.state['release']['tag'][1:],'released':version['released'],'build_commit':self.state['release']['commit']}.items()):raise Halt('version_metadata_mismatch')
    def http(self,path,expected=200):
        try:
            with urllib.request.urlopen(self.profile['public_url'].rstrip('/')+path,timeout=10) as r:
                if r.status!=expected:raise Halt('public_http_status')
                return r.read(1024*1024)
        except urllib.error.HTTPError as exc:
            if exc.code==expected:return b''
            raise Halt('public_http_status') from None
        except Halt:raise
        except Exception:raise Halt('public_http_failed') from None
    def switch(self):
        point = self.verify_backup()
        if not point['restore_verified']:raise Halt('rehearsal_required')
        if self.state.get('requested_clone_postgres_image'):
            runtime = self.state.get('clone_postgres_runtime', {})
            if (point.get('isolated_postgres') != runtime
                    or runtime.get('image_id') != self.state['requested_clone_postgres_image']
                    or not self.state.get('old_on_migrated_verified')):
                raise Halt('fixed_postgres_rehearsal_required')
        source_db = self.state['old']['db']
        current_db = self.container('db')
        if any(current_db[key] != source_db[key] for key in ('Id','Image')):
            raise Halt('precut_database_identity_changed')
        if self.configuration_hashes()!=self.state['config_hashes']:raise Halt('precut_configuration_changed')
        if self.journal_binding(self.container('backend'))!=self.state.get('journal'):
            raise Halt('precut_retention_journal_drift')
        self.stop_old()
        # Revalidate after stopping all source writers, immediately before any switch.
        if self.probe(['snapshot'])!=json.loads((self.job/'backup/database-before.json').read_text()) or self.probe(['files'])!=json.loads((self.job/'backup/files-before.json').read_text()):raise Halt('precut_data_delta_new_backup_required')
        self.verify_journal_point()
        atomic(self.job/'precut.json',{'database_equal':True,'files_equal':True,'at':time.time()})
        self.probe(['marker','set',self.state['id']],rw=True)
        self.state['cut_intent']=True;self.save()
        self.run(['git','checkout','--detach',self.state['release']['commit']],'checkout_fixed_release')
        # Compare fully resolved Compose; all non-image settings must be unchanged.
        old=json.loads((self.job/'compose-private.json').read_text());candidate=copy.deepcopy(old)
        for s in ('backend','frontend'):candidate['services'][s]['image']=self.state['images'][s]['config']
        text=(self.job/'backup/.env').read_text();lines=[l for l in text.splitlines() if not l.startswith(('BACKEND_IMAGE=','FRONTEND_IMAGE='))]
        lines += [s.upper()+'_IMAGE='+self.state['images'][s]['ref'] for s in ('backend','frontend')]
        atomic(self.job/'candidate.env','\n'.join(lines)+'\n')
        actual=self.js(self.dc('config','--format','json',envfile=self.job/'candidate.env'),'candidate_compose')
        for cfg in (old,actual):
            for s in ('backend','frontend'):cfg['services'][s].pop('image',None)
        if old!=actual:raise Halt('nonimage_compose_changed')
        atomic(self.root/'.env',(self.job/'candidate.env').read_text())
        self.run(self.dc('up','-d','--no-deps','--no-build','--pull','never','--force-recreate','backend','frontend'),'switch_containers',timeout=120)
        for _ in range(45):
            try:self.http('/api/health');break
            except Halt:time.sleep(1)
        else:raise Halt('target_health_timeout')
        self.check_build(json.loads(self.http('/build-info.json')))
        self.http('/api/health?cw_upgrade_nonce='+self.state['id'])
        target_logs=self.run(['docker','logs','--tail','500',self.container('backend')['Id']],'public_target_nonce')
        if self.state['id'].encode() not in target_logs.stdout+target_logs.stderr:raise Halt('public_request_not_observed_on_target')
        for s in ('backend','frontend'):
            c=self.container(s)
            if c['Image']!=self.state['images'][s]['config'] or c['RestartCount'] or c['State']['OOMKilled']:raise Halt('target_runtime_identity')
        if self.container('db')['Id']!=self.state['old']['db']['Id']:raise Halt('database_container_changed')
        if self.journal_binding(self.container('backend'))!=self.state.get('journal'):raise Halt('target_retention_journal_drift')
        self.verify_journal_point()
        self.http('/api/auth/me',503)
        # Fixed runtime executes in the new image for exact migrations; old probe image remains read-only for snapshots.
        atomic(self.job/'production-before.json',json.loads((self.job/'backup/database-before.json').read_text()))
        # Probe using target image against production, with original DB URL and private env.
        old_image=self.state['old']['backend']['Image']
        try:
            self.state['old']['backend']['Image']=self.state['images']['backend']['config']
            changes=self.probe(['compare'],reference='production-before.json')
        finally:self.state['old']['backend']['Image']=old_image
        if changes!=self.state['migration']:raise Halt('production_migration_differs_from_clone')
        if self.probe(['files'])!=json.loads((self.job/'backup/files-before.json').read_text()):raise Halt('production_uploads_changed')
        atomic(self.root/'.deployed_sha',self.state['release']['commit']+'\n')
        atomic(self.job/'verified-before-open.json',{'at':time.time(),'all_gates_passed':True,'commit':self.state['release']['commit']})
        # Opening may admit new business even if this client loses its response: persist that boundary first.
        self.state['opened_intent']=True;self.save()
        self.probe(['marker','clear',self.state['id']],rw=True)
        self.state['source_stopped']=False;self.save()
        self.http('/api/auth/me',401);self.http('/api/attachments/1/preview-data',401);self.http('/api/platform/backups',401)
        self.check_build(json.loads(self.http('/build-info.json')))
    def recover(self):
        if self.state.get('opened_intent'):raise Halt('business_may_be_live_manual_recovery_required')
        if self.state.get('cut_intent'):
            # Keep maintenance in place; old program cannot safely read a changed schema.
            # Automatic rollback is allowed only after proving exact permitted migration and no new business.
            self.run(self.dc('stop','frontend','backend'),'stop_failed_target',timeout=90)
            self.verify_backup()
            atomic(self.job/'rollback-before.json',json.loads((self.job/'backup/database-before.json').read_text()))
            old_image=self.state['old']['backend']['Image']
            try:
                self.state['old']['backend']['Image']=self.state['images']['backend']['config']
                changes=self.probe(['compare'],reference='rollback-before.json')
            finally:self.state['old']['backend']['Image']=old_image
            if changes!=self.state.get('migration'):raise Halt('rollback_unexpected_data_preserve_maintenance')
            if self.probe(['files'])!=json.loads((self.job/'backup/files-before.json').read_text()):raise Halt('rollback_upload_delta_preserve_maintenance')
            # No automatic DROP/schema overwrite: additive migration can remain for the old version if checked in clone.
            # Validate old-image start on migrated clone before this path is ever considered safe.
            if not self.state.get('old_on_migrated_verified'):raise Halt('old_version_migrated_schema_not_verified')
            self.verify_journal_point()
            overlay=self.compose_override()
            if (sha(overlay) if overlay else None)!=self.state['config_hashes'].get(COMPOSE_OVERRIDE):
                raise Halt('rollback_compose_override_changed')
            self.run(['git','checkout','--detach',self.state['old_sha']],'restore_old_checkout')
            atomic(self.root/'.env',(self.job/'backup/.env').read_text())
            atomic(self.root/'.deployed_sha',(self.job/'backup/.deployed_sha').read_text())
            self.probe(['marker','clear',self.state['id']],rw=True)
            override=self.job/'old-images.json';atomic(override,{'services':{s:{'image':self.state['old'][s]['Image']} for s in ('backend','frontend')}})
            self.run(self.dc('up','-d','--no-deps','--no-build','--pull','never','--force-recreate','backend','frontend',override=override),'safe_image_rollback')
            if self.journal_binding(self.container('backend'))!=self.state.get('journal'):raise Halt('rollback_retention_journal_drift')
            self.state['cut_intent']=False
        elif self.state.get('source_stopped'):self.restart_old()
        self.state['status']='stopped_old_service_restored';self.save()
    def retain(self):
        owner=self.profile['engine_id']+':'+self.project;eligible=[]
        for directory in self.job.parent.iterdir():
            marker=directory/'backup/complete.json'
            if directory.is_symlink() or not marker.is_file() or marker.is_symlink():continue
            try:
                value=json.loads(marker.read_text())
                if directory!=self.job:
                    checkpoint=directory/'checkpoint.json'
                    if checkpoint.is_symlink() or not checkpoint.is_file() or json.loads(checkpoint.read_text()).get('status')!='completed':continue
                if value.get('owner')!=owner or not value.get('restore_verified'):continue
                if all(not (marker.parent/n).is_symlink() and sha(marker.parent/n)==h for n,h in value['checksums'].items()):eligible.append(directory)
            except (ValueError,OSError):continue
        if self.job not in eligible:raise Halt('current_backup_not_eligible_for_retention')
        retained={self.job,*sorted((p for p in eligible if p!=self.job),reverse=True)[:2]}
        for directory in eligible:
            if directory not in retained:
                # Only payload backups rotate. Diagnostic logs and failed/unknown directories remain.
                shutil.rmtree(directory/'backup')
        self.state['retained_backups']=[p.name for p in retained];self.save()
    def execute(self,resume=False):
        if self.state.get('kind') == 'native_rollback':raise Halt('use_native_rollback_point_entry')
        with lock(self.root/'.cw2-upgrade.lock'):
            if socket.gethostname()!=self.profile['hostname']:raise Halt('resume_host_identity_changed')
            if self.js(['docker','info','--format','{{json .}}'],'resume_engine')['ID']!=self.profile['engine_id']:raise Halt('resume_docker_identity_changed')
            self.clean_checkout()
            if not self.state.get('cut_intent'):
                if self.run(['git','rev-parse','HEAD'],'resume_head').stdout.decode().strip()!=self.state['old_sha']:raise Halt('resume_source_head_changed')
                if self.configuration_hashes()!=self.state['config_hashes']:raise Halt('resume_configuration_changed')
                for service in ('backend','frontend','db'):
                    c=self.inspect(self.state['old'][service]['Id']) if self.state.get('source_stopped') and service!='db' else self.container(service)
                    if c['Id']!=self.state['old'][service]['Id'] or c['Image']!=self.state['old'][service]['Image']:raise Halt('resume_source_container_changed')
            self.runtime=self.job/'target/scripts/upgrade-runtime.py' if (self.job/'target/scripts/upgrade-runtime.py').exists() else self.runtime
            if resume and self.state.get('status')=='completed':return
            if resume and self.state.get('cut_intent'):
                self.recover();raise Halt('interrupted_switch_recovered_review_before_new_job')
            if resume and self.state.get('source_stopped'):self.restart_old()
            if self.state.get('failure'):
                self.state.setdefault('failure_history',[]).append({'phase':self.state.get('phase'),'failure':self.state.pop('failure'),'at':time.time()})
            if (self.job/'exit.json').exists():
                atomic(self.job/'previous-exit.json',json.loads((self.job/'exit.json').read_text()))
                (self.job/'exit.json').unlink()
            self.state['status']='running';self.state['pid']=os.getpid();self.save()
            try:
                for name,fn in [('acquire',self.acquire),('backup',self.backup),('clone',self.clone),('switch',self.switch),('retention',self.retain)]:
                    if self.state['stages'].get(name,{}).get('status')=='passed':
                        if name in ('backup','clone'):self.verify_backup()
                        continue
                    self.stage(name,fn)
                self.state['status']='completed';self.state['completed_at']=datetime.now(timezone.utc).isoformat();self.save()
                atomic(self.job/'completed.json',{'commit':self.state['release']['commit'],'at':self.state['completed_at'],'backup':str(self.job/'backup'),
                    'ci':self.state['release']['ci'],'unverified':['本人Chrome财务签收','真实网关扣款','SMTP及远程备份账号']})
                atomic(self.root/'.upgrade-completed.json',json.loads((self.job/'completed.json').read_text()))
            except BaseException as exc:
                self.state['failure']=str(exc) if isinstance(exc,Halt) else 'unexpected_error_output_suppressed';self.save()
                try:self.recover()
                except BaseException:self.state['status']='manual_recovery_required';self.save()
                raise
            finally:
                for name in (self.prefix+'_api',self.prefix+'_db'):
                    self.run(['docker','stop',name],'stop_clone_finally',check=False,timeout=45)
                atomic(self.job/'exit.json',{'exit':0 if self.state['status']=='completed' else 1,'status':self.state['status'],'phase':self.state['phase']})
