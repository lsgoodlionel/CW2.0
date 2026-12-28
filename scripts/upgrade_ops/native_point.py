"""Independent native rollback capture and verification using the fixed upgrade contracts."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import socket
import tarfile

from .core import Halt, atomic, lock, sha
from .workflow import COMPOSE_OVERRIDE, JOURNAL_TARGET, Workflow

JOB = re.compile(r'upgrade-\d{8}T\d{6}Z-[a-f0-9]{8}')
COMMIT = re.compile(r'[a-f0-9]{40}')
ARCHIVE = Path('retention-journal/native.tar')
BASE = {'database.dump', 'uploads.tar', 'application.zip', '.env', 'docker-compose.yml',
        '.deployed_sha', 'VERSION', 'database-before.json', 'files-before.json'}


def private(path, *, directory=False):
    if (path.is_symlink() or (not path.is_dir() if directory else not path.is_file())
            or path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077):
        raise Halt('private_native_point_path_required')
    return path


def read(path):
    return json.loads(private(path).read_text())


def profile_at(root):
    if root.resolve() != root:
        raise Halt('real_repository_path_required')
    profile = read(root / '.cw2-upgrade.json')
    base = Path(profile['backup_root'])
    if base.resolve() != base:
        raise Halt('unsafe_backup_root')
    return profile, private(base, directory=True)


def check_point(job, owner, *, state=None):
    private(job, directory=True)
    backup = private(job / 'backup', directory=True)
    state = state if state is not None else read(job / 'checkpoint.json')
    if state.get('status') != 'completed':
        raise Halt('native_point_not_completed')
    meta = read(backup / 'complete.json')
    if meta.get('owner') != owner or meta.get('restore_verified') is not True:
        raise Halt('native_point_owner_or_restore_unverified')
    checksums = meta['checksums']
    required = BASE.copy()
    if COMPOSE_OVERRIDE in state.get('config_hashes', {}):
        required.add(COMPOSE_OVERRIDE)
    if state.get('journal'):
        required.add('journal-before.json')
    if not required <= checksums.keys() or checksums.keys() - (BASE | {COMPOSE_OVERRIDE, 'journal-before.json'}):
        raise Halt('native_point_incomplete_manifest')
    for filename, digest in checksums.items():
        if sha(private(backup / filename)) != digest:
            raise Halt('native_point_digest_mismatch')
    if state.get('kind') == 'native_rollback':
        if (not state.get('clone_runtime', {}).get('raw_restore_verified')
                or not state.get('clone_runtime', {}).get('before_first_http_guard')
                or not state.get('old_on_migrated_verified')
                or (backup / '.deployed_sha').read_text().strip() != state.get('old_sha')):
            raise Halt('native_point_missing_attestation')
        if state.get('journal'):
            private(backup / ARCHIVE.parent, directory=True)
            if (not state.get('clone_journal', {}).get('verified')
                    or sha(private(backup / ARCHIVE)) != state.get('journal_archive_sha256')):
                raise Halt('native_point_journal_digest_mismatch')
    return state


def verify_points(root, required, quarantined):
    """Read-only input gate for the external fixed-release coordinator."""
    profile, base = profile_at(root)
    owner = profile['engine_id'] + ':' + profile['project']
    if not JOB.fullmatch(required) or any(not JOB.fullmatch(name) for name in quarantined) or required in quarantined:
        raise Halt('invalid_native_point_name')
    eligible = []
    for job in sorted(base.glob('upgrade-*'), reverse=True):
        if not JOB.fullmatch(job.name) or job.is_symlink() or not (job / 'checkpoint.json').exists():
            continue
        try:
            state = read(job / 'checkpoint.json')
        except (Halt, OSError, ValueError):
            continue
        if state.get('kind') == 'native_rollback' and (state.get('source_stopped')
                or state.get('status') in {'running', 'manual_recovery_required'}):
            raise Halt('native_capture_requires_recovery')
        if job.name in quarantined:
            continue
        try:
            check_point(job, owner, state=state)
        except (Halt, OSError, ValueError, KeyError):
            continue
        eligible.append(job.name)
    if required not in eligible or len(eligible) < 3:
        raise Halt('three_verified_native_points_required')
    fresh = read(base / required / 'checkpoint.json')
    if fresh.get('kind') != 'native_rollback' or fresh.get('old_sha') != (root / '.deployed_sha').read_text().strip():
        raise Halt('required_native_point_not_for_running_release')
    return [required, *[name for name in eligible if name != required][:2]]


def retain_fixed_points(workflow, quarantined):
    """Retain three verified points without reading or rotating excluded archives."""
    owner = workflow.profile['engine_id'] + ':' + workflow.project
    current = workflow.job
    if any(not JOB.fullmatch(name) for name in quarantined) or current.name in quarantined:
        raise Halt('invalid_native_point_name')
    check_point(current, owner, state={**workflow.state, 'status': 'completed'})
    eligible = []
    for job in sorted(current.parent.glob('upgrade-*'), reverse=True):
        if job == current or job.name in quarantined or not JOB.fullmatch(job.name) or job.is_symlink():
            continue
        try:
            check_point(job, owner)
        except (Halt, OSError, ValueError, KeyError):
            continue
        eligible.append(job)
    if len(eligible) < 2:
        raise Halt('three_verified_native_points_required')
    for job in eligible[2:]:
        # This runs inside the fixed upgrade workflow's deployment lock.
        shutil.rmtree(job / 'backup')
    workflow.state['retained_backups'] = [current.name, *(job.name for job in eligible[:2])]
    workflow.state['quarantined_native_points'] = sorted(quarantined)
    workflow.save()


class NativePoint(Workflow):
    def check_build(self, value):
        if (value.get('version') != self.state['source_version']
                or value.get('build_commit') != self.state['old_sha']):
            raise Halt('native_source_build_mismatch')

    def backup_journal(self, backup):
        super().backup_journal(backup)
        archive = backup / ARCHIVE
        archive.parent.mkdir(mode=0o700)
        self.run(['docker', 'run', '--rm', '--pull', 'never', '--network', 'none',
                  '-v', self.state['journal']['volume'] + ':/source:ro',
                  self.state['old']['backend']['Image'], 'tar', '-cpf', '-', '-C', '/source', '.'],
                 'native_journal_archive', output=archive, timeout=180)
        self.state['journal_archive_sha256'] = sha(archive)
        self.save()

    def journal_probe(self, copy_to_clone=False):
        if not copy_to_clone:
            return super().journal_probe()
        archive = self.job / 'backup' / ARCHIVE
        if sha(private(archive)) != self.state.get('journal_archive_sha256'):
            raise Halt('native_point_journal_digest_mismatch')
        with tarfile.open(archive) as bundle:
            names = set()
            for member in bundle:
                name = member.name.removeprefix('./')
                if name in names or not ((name == '.' and member.isdir() and member.mode == 0o700)
                        or (member.isfile() and not member.mode & 0o077 and
                            (name == 'deployment-id' or re.fullmatch(r'[a-f0-9]{32}\.(json|hold)', name)))):
                    raise Halt('unsafe_native_journal_archive')
                names.add(name)
            if not {'.', 'deployment-id'} <= names:
                raise Halt('incomplete_native_journal_archive')
        raw = self.prefix + '_journal_raw'
        image = self.state['old']['backend']['Image']
        self.run(['docker', 'volume', 'create', '--label', 'cw2.upgrade.job=' + self.state['id'], raw],
                 'native_journal_raw_volume')
        common = ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none']
        self.run(common + ['-v', raw + ':/raw', '-v', str(archive) + ':/source.tar:ro',
                          image, 'tar', '-xpf', '/source.tar', '-C', '/raw'], 'restore_native_journal')
        return self.js(common + ['--env-file', str(self.job / 'probe.env'),
                                '-v', raw + ':' + JOURNAL_TARGET + ':ro',
                                '-v', self.prefix + '_journal:/clone-journal',
                                '-v', str(self.job / 'clone.env') + ':/clone-journal.env:ro',
                                '-v', str(self.runtime) + ':/upgrade-runtime.py:ro',
                                image, 'python', '/upgrade-runtime.py', 'journal-copy'],
                       'verify_restored_native_journal')

    def clone_cleanup(self):
        super().clone_cleanup()
        name = self.prefix + '_journal_raw'
        result = self.run(['docker', 'volume', 'inspect', name], 'inspect_native_journal', check=False)
        if result.returncode == 0:
            value = json.loads(result.stdout)[0]
            if (value.get('Labels') or {}).get('cw2.upgrade.job') != self.state['id']:
                raise Halt('foreign_clone_resource')
            self.run(['docker', 'volume', 'rm', name], 'clean_native_journal')

    def restore_source(self, expected_sha):
        if socket.gethostname() != self.profile['hostname']:
            raise Halt('host_identity_changed')
        context = self.js(['docker', 'context', 'inspect'], 'native_recovery_context')[0]
        engine = self.js(['docker', 'info', '--format', '{{json .}}'], 'native_recovery_engine')
        if not context['Endpoints']['docker']['Host'].startswith('unix://') or engine['ID'] != self.profile['engine_id']:
            raise Halt('native_recovery_engine_changed')
        if (self.state.get('old_sha') != expected_sha
                or (self.root / '.deployed_sha').read_text().strip() != expected_sha
                or self.configuration_hashes() != self.state['config_hashes']):
            raise Halt('native_resume_requires_original_configuration')
        for service in ('backend', 'frontend', 'db'):
            old = self.state['old'][service]
            current = self.inspect(old['Id'])
            if current['Id'] != old['Id'] or current['Image'] != old['Image']:
                raise Halt('native_resume_source_container_changed')
        self.restart_old()

    def capture_source(self, expected_sha):
        if self.state.get('source_stopped'):
            self.restore_source(expected_sha)
        source = self.inspect_source(require_amd64=False)
        old, _, commit, _, _ = source
        if commit != expected_sha:
            raise Halt('native_source_commit_changed')
        if self.state.get('old_sha') and self.state.get('config_hashes') != self.configuration_hashes():
            raise Halt('native_resume_requires_original_configuration')
        if self.state.get('old') and any(self.state['old'][s]['Id'] != c['Id'] for s, c in old.items()):
            raise Halt('native_resume_source_container_changed')
        self.state.update(source_version=(self.root / 'VERSION').read_text().strip(),
                          images={'backend': {'config': old['backend']['Image']}})
        self.record_source(source, 2 * 1024**3)

    def run_capture(self, expected_sha):
        # The CLI holds both upgrade locks around the entire job.
        if self.state.get('kind') not in (None, 'native_rollback'):
            raise Halt('native_point_job_type_mismatch')
        owner = self.profile['engine_id'] + ':' + self.project
        if self.state.get('status') == 'completed':
            if self.state.get('old_sha') != expected_sha:
                raise Halt('native_source_commit_changed')
            check_point(self.job, owner)
            return
        if self.state.get('failure'):
            self.state.setdefault('failure_history', []).append(
                {'phase': self.state.get('phase'), 'reason': self.state.pop('failure')})
        self.state.update(kind='native_rollback', status='running')
        self.save()
        try:
            self.capture_source(expected_sha)
            backup = self.job / 'backup'
            if backup.exists() or backup.is_symlink():
                private(backup, directory=True)
            for stage, action in [('backup', self.backup), ('clone', self.clone)]:
                info = self.state['stages'].get(stage, {})
                if info.get('status') == 'passed':
                    self.verify_backup()
                    continue
                if info.get('attempts', 0) >= 2:
                    raise Halt('phase_failed_twice_review_required')
                if stage == 'backup' and (self.job / 'backup').is_dir() and not (self.job / 'backup/complete.json').exists():
                    destination = self.job / f"failed-backup-{info.get('attempts', 0)}"
                    if not destination.exists():
                        (self.job / 'backup').rename(destination)
                self.stage(stage, action)
            self.verify_journal_point()
            self.clone_cleanup()
            if self.configuration_hashes() != self.state['config_hashes'] or not all(
                    self.container(service)['Id'] == identity['Id']
                    for service, identity in self.state['old'].items()):
                raise Halt('native_source_identity_changed')
            done = {**self.state, 'status': 'completed', 'phase': 'registration',
                    'completed_at': datetime.now(timezone.utc).isoformat()}
            check_point(self.job, owner, state=done)
            atomic(self.job / 'exit.json', {'exit': 0, 'status': 'completed'})
            self.state = done
            self.save()
        except BaseException as failure:
            reason = str(failure) if isinstance(failure, Halt) else 'native_capture_interrupted_or_failed'
            self.state.update(failure=reason, status='stopped')
            if self.state.get('source_stopped'):
                try:
                    self.restore_source(expected_sha)
                except BaseException:
                    self.state['status'] = 'manual_recovery_required'
            try:
                self.clone_cleanup()
            except BaseException:
                self.state['status'] = 'manual_recovery_required'
            if self.state.get('source_stopped') or self.state['status'] == 'manual_recovery_required':
                self.state['status'] = 'manual_recovery_required'
            self.save()
            atomic(self.job / 'exit.json', {'exit': 1, 'status': self.state['status'], 'reason': reason})
            raise


def capture(root, name, expected_sha):
    if not JOB.fullmatch(name) or not COMMIT.fullmatch(expected_sha):
        raise Halt('invalid_native_capture_identity')
    profile, base = profile_at(root)
    with lock(root / '.cw2-launch.lock'), lock(root / '.cw2-upgrade.lock'):
        active = root / '.cw2-active-job'
        if active.exists() or active.is_symlink():
            prior = Path(private(active).read_text().strip())
            if prior.parent != base or prior.is_symlink() or read(prior / 'checkpoint.json').get('status') not in {
                    'completed', 'stopped_old_service_restored', 'stopped_before_execution'}:
                raise Halt('previous_job_requires_status_or_recovery')
        job = base / name
        for sibling in base.glob('upgrade-*'):
            if not JOB.fullmatch(sibling.name) or sibling == job or sibling.is_symlink() or not (sibling / 'checkpoint.json').exists():
                continue
            state = read(sibling / 'checkpoint.json')
            if state.get('kind') == 'native_rollback' and state.get('status') in {'running', 'manual_recovery_required'}:
                raise Halt('previous_native_job_requires_status_or_recovery')
        job.mkdir(mode=0o700, exist_ok=True)
        private(job, directory=True)
        if (job / 'checkpoint.json').exists() and read(job / 'checkpoint.json').get('kind') != 'native_rollback':
            raise Halt('native_point_job_type_mismatch')
        NativePoint(root, profile, job).run_capture(expected_sha)
    return job
