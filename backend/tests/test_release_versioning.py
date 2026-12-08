import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('release_version',ROOT/'scripts/release-version.py')
release=importlib.util.module_from_spec(spec);spec.loader.exec_module(release)


@pytest.fixture
def repo(tmp_path):
    for name in [*release.FILES,'packaging/cw.spec','scripts/release-version.py']:
        target=tmp_path/name;target.parent.mkdir(parents=True,exist_ok=True)
        if (ROOT/name).exists():shutil.copyfile(ROOT/name,target)
    release.sync(tmp_path,'2.0.0','2026-12-02')
    return tmp_path


def test_patch_minor_and_same_release_retry_are_distinct():
    assert release.choose_version('2.0.0',{'v2.0.0':'a'},'b')==('2.0.1',False)
    assert release.choose_version('2.1.0',{'v2.0.9':'a'},'b')==('2.1.0',False)
    assert release.choose_version('2.0.1',{'v2.0.1':'b'},'b')==('2.0.1',True)
    with pytest.raises(ValueError):release.choose_version('2.0.0',{'v2.0.1':'a'},'b')


def test_sync_covers_nested_lock_windows_manual_frontend_date_and_is_idempotent(repo):
    changed=release.sync(repo,'2.0.1','2026-12-08')
    assert set(changed)==set(release.FILES)
    lock=json.loads((repo/'frontend/package-lock.json').read_text())
    assert lock['version']==lock['packages']['']['version']=='2.0.1'
    assert 'APP_VERSION = "2.0.1"' in (repo/'backend/app/version.py').read_text()
    assert 'RELEASE_DATE = "2026-12-08"' in (repo/'backend/app/version.py').read_text()
    assert "'ProductVersion', '2.0.1.0'" in (repo/'packaging/version_win.txt').read_text()
    assert 'prodvers=(2, 0, 1, 0)' in (repo/'packaging/version_win.txt').read_text()
    assert '适用系统版本 v2.0.1 ·' in (repo/'frontend/public/manual.html').read_text()
    assert not release.sync(repo,'2.0.1','2026-12-08')


def test_build_stamp_and_about_reject_invalid_or_stale_identity(repo,monkeypatch):
    from app import version
    commit='a'*40
    release.sync(repo,version.APP_VERSION,version.RELEASE_DATE)
    data=release.stamp(repo,commit)
    assert json.loads((repo/'frontend/public/build-info.json').read_text())==data
    monkeypatch.setattr(version,'__file__',str(repo/'backend/app/version.py'))
    monkeypatch.delenv('CW_BUILD_COMMIT',raising=False)
    assert version.about()['build_commit']==commit
    data['version']='0.0.0';(repo/'backend/app/build_info.json').write_text(json.dumps(data))
    assert version.build_commit()==''
    monkeypatch.setenv('CW_BUILD_COMMIT','b'*40)
    assert version.build_commit()=='b'*40
    with pytest.raises(ValueError):release.stamp(repo,'short-sha')


@pytest.mark.parametrize('value',['2.00.1','v2.0.1','2.0','2.0.65536','2.0.1;bad'])
def test_invalid_versions_do_not_modify_files(repo,value):
    before=(repo/'VERSION').read_bytes()
    with pytest.raises(ValueError):release.sync(repo,value,'2026-12-08')
    assert (repo/'VERSION').read_bytes()==before


def test_real_git_prepare_from_two_zero_zero_then_next_release_and_retry(repo):
    def git(*args):return subprocess.check_output(['git',*args],cwd=repo,text=True).strip()
    def prepare():return json.loads(subprocess.check_output([sys.executable,'scripts/release-version.py','prepare','--date','2026-12-08'],cwd=repo,text=True))
    git('init','-b','main');git('config','user.email','synthetic@example.invalid');git('config','user.name','Synthetic')
    git('add','.');git('commit','-m','base');git('tag','v2.0.0')
    (repo/'feature.txt').write_text('feature');git('add','.');git('commit','-m','feature')
    assert prepare()['version']=='2.0.1'
    assert not prepare()['changed_files']
    git('add','.');git('commit','-m','chore(release): v2.0.1');git('tag','v2.0.1')
    assert prepare()['already_released']
    (repo/'feature.txt').write_text('next');git('add','.');git('commit','-m','next')
    assert prepare()['version']=='2.0.2'


def test_native_metadata_command_does_not_initialize_database_or_user_directory(repo,monkeypatch):
    from app import standalone,version
    target=repo/'native.json'
    monkeypatch.setattr(sys,'argv',['CWFinance','--build-info-json',str(target)])
    monkeypatch.setattr(standalone,'_data_dir',lambda:pytest.fail('metadata command must not create user data'))
    standalone.main()
    assert json.loads(target.read_text())['version']==version.APP_VERSION


def test_version_check_overrides_legacy_windows_stdout_encoding():
    output=subprocess.check_output(['bash',str(ROOT/'scripts/check-version.sh')],cwd=ROOT,
        env={**os.environ,'PYTHONIOENCODING':'cp1252','PYTHONUTF8':'0'},text=True,encoding='utf-8')
    assert '版本号一致' in output and '标记一致' in output
