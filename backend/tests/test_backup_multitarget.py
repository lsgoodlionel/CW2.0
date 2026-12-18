from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
import pytest
from fastapi import HTTPException,UploadFile
from sqlalchemy import select
from app import platform_backups as backup,platform_backup_archive as archive,payment_crypto as crypto
from app.platform_backup_models import PlatformBackupSettings,PlatformBackupJob
from tests.test_platform_backups import configured,recovery_keys,ledger,keys,run


def test_unsaved_revision_zero_is_domain_error(ledger):
 db,t,u,e=ledger
 with pytest.raises(HTTPException,match='先保存'):backup.test_saved(backup.BackupActionIn(expected_revision=0),db,u)

@pytest.mark.anyio
async def test_txt_key_recognized_and_private_or_conflicting_input_rejected(recovery_keys):
 public,private=recovery_keys
 result=await backup.parse_public_key(UploadFile(filename='key.txt',file=BytesIO(('恢复公钥\n'+public).encode())),None)
 assert archive.public_key(result['public_key_pem'])[1]==result['fingerprint']
 for content in (private,public.encode()*2,b'not-a-key'):
  with pytest.raises(HTTPException,match='唯一'):await backup.parse_public_key(UploadFile(filename='bad.txt',file=BytesIO(content)),None)

def test_multiple_destinations_keep_separate_credentials_partial_keeps_old(configured,monkeypatch):
 db,t,u,e,keys,path=configured;uploads=[];removed=[];failed=set()
 @contextmanager
 def storage(target,credentials):
  mode=target['mode'];assert credentials['username']==mode
  class Fake:
   def upload(self,file,key):
    if mode in failed:raise ValueError('synthetic failure')
    uploads.append((mode,key));self.sha=archive.file_digest(file)
   def sha256(self,key):return self.sha
   def delete(self,key):removed.append((mode,key))
  yield Fake()
 monkeypatch.setattr(backup.remote,'storage',storage);monkeypatch.setattr(backup.remote,'capabilities',lambda:dict(s3=True,sftp=True,webdav=True))
 saved=backup.save(backup.BackupSettingsIn(expected_revision=1,public_key_pem=keys[0],recovery_key_confirmed=True,max_megabytes=16,retention=1,remotes=[dict(mode='s3'),dict(mode='webdav'),dict(mode='sftp')],credentials_by_mode={m:dict(username=m,password='synthetic') for m in ('s3','webdav','sftp')}),db,u)
 assert len(backup.targets(saved['config']))==3
 assert crypto.unseal(db.get(PlatformBackupSettings,1).encrypted_credentials)['s3']['username']=='s3'
 check=backup.test_saved(backup.BackupActionIn(expected_revision=2),db,u);assert check['ok'] and len(check['settings']['config']['verification']['targets'])==3
 first=backup.run_once(backup.BackupActionIn(expected_revision=2),db,u);backup.tick(db);old=db.get(PlatformBackupJob,first['id']);assert old.state=='completed'
 failed.add('webdav');removed.clear()
 second=backup.run_once(backup.BackupActionIn(expected_revision=2),db,u);backup.tick(db);partial=db.get(PlatformBackupJob,second['id'])
 assert partial.state=='partial' and Path(old.local_path).is_file() and not removed
 assert len(partial.summary['remote_results'])==3 and partial.summary['remote_results'][1]['ok'] is False
