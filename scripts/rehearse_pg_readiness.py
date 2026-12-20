"""显式运行的合成 PostgreSQL entrypoint/恢复验收；只使用本地缓存镜像。"""
import sys,tempfile,subprocess,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from upgrade_ops.workflow import Workflow
from upgrade_ops.core import Halt
if '--run-isolated' not in sys.argv:
    raise SystemExit('使用 --run-isolated 显式创建独占Docker测试容器；不会下载镜像')
job=Path(tempfile.mkdtemp(prefix='cw-readiness-')); w=Workflow(Path.cwd(),{'project':'synthetic'},job)
name=w.prefix+'_db'
def run(*a,**kw):return subprocess.run(['docker',*a],capture_output=True,check=True,**kw)
try:
 init=job/'init.sh';init.write_text('#!/bin/sh\nsleep 8\n');init.chmod(0o755)
 env=job/'db.env';w.envfile(env,{'POSTGRES_USER':'cw_upgrade','POSTGRES_PASSWORD':'synthetic-only','POSTGRES_DB':'cw_upgrade_rehearsal'})
 run('run','-d','--pull','never','--network','none','--name',name,'--env-file',str(env),'-v',str(init)+':/docker-entrypoint-initdb.d/hold.sh:ro','postgres:16-alpine')
 deadline=time.monotonic()+40
 while time.monotonic()<deadline:
  p=subprocess.run(['docker','exec',name,'pg_isready','-U','cw_upgrade'],capture_output=True)
  if p.returncode==0:break
  time.sleep(.2)
 else:raise AssertionError('temporary server not observed')
 begin=time.monotonic();w.wait_postgres('cw_upgrade_rehearsal','real_entrypoint');elapsed=time.monotonic()-begin
 assert elapsed>3,elapsed
 run('exec',name,'psql','-U','cw_upgrade','-d','cw_upgrade_rehearsal','-c','CREATE TABLE evidence(id int primary key, value text); INSERT INTO evidence VALUES(17,\'synthetic\')')
 dump=run('exec',name,'pg_dump','-U','cw_upgrade','-d','cw_upgrade_rehearsal','-Fc').stdout
 run('exec',name,'psql','-U','cw_upgrade','-d','cw_upgrade_rehearsal','-c','DROP TABLE evidence')
 archive=job/'synthetic.dump';archive.write_bytes(dump)
 w.restore_postgres('cw_upgrade_rehearsal',archive)
 assert run('exec',name,'psql','-U','cw_upgrade','-d','cw_upgrade_rehearsal','-Atc','SELECT * FROM evidence').stdout.strip()==b'17|synthetic'
 run('restart',name);w.wait_postgres('cw_upgrade_rehearsal','real_restart')
 run('stop',name)
 try:w.wait_postgres('cw_upgrade_rehearsal','real_stopped',seconds=3)
 except Halt:pass
 else:raise AssertionError('stopped server accepted')
 print('PASS temporary Unix server rejected; TCP stable query; dump restore exact; restart; bounded stopped failure',round(elapsed,2),job)
finally:subprocess.run(['docker','rm','-fv',name],capture_output=True)
