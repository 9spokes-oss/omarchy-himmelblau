import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import tomllib
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PAM_STACK = ROOT / 'tests/pam-stack'
# /etc/greetd/config.toml as `omarchy-system-login omarchy --autologin` writes it (4.6.0).
GREETD_AUTOLOGIN = '''# The login screen and autologin, written by omarchy-system-login: run it
# again to change them rather than editing this file.

[terminal]
vt = 1
text_mode = false

[general]
service = "omarchy-login"

[default_session]
command = "/usr/share/omarchy/default/splash/greeter omarchy"
user = "greeter"

[initial_session]
command = "/usr/share/omarchy/default/splash/login-session"
user = "omarchy"
'''
# greetd's ExecStart as `systemctl show` prints it with the companion's drop-in loaded,
# and without it (the unit's own `greetd`).
GREETD_OURS = ('{ path=/usr/bin/greetd ; argv[]=/usr/bin/greetd --config /etc/greetd/omarchy-himmelblau.toml ; '
               'ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }')
GREETD_STOCK = ('{ path=/usr/bin/greetd ; argv[]=greetd ; ignore_errors=no ; start_time=[n/a] ; '
                'stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }')
# Omarchy 4.6.0's nsswitch.conf databases, with the himmelblau package's sources.
NSSWITCH_OMARCHY = '''passwd: files systemd
group: files [SUCCESS=merge] systemd
shadow: files systemd
gshadow: files systemd
hosts: mymachines mdns_minimal [NOTFOUND=return] resolve [!UNAVAIL=return] files myhostname dns
'''
NSSWITCH_HIMMELBLAU = (NSSWITCH_OMARCHY.replace('systemd\n', 'systemd himmelblau\n', 3))
spec = importlib.util.spec_from_file_location('companion', ROOT / 'src/omarchy_himmelblau.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class CompanionTest(unittest.TestCase):
    def setUp(self):
        previous_umask = os.umask(0o022)
        self.addCleanup(os.umask, previous_umask)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.paths = {}
        for name, path in {
            'STATE': 'state/state.json', 'STOCK_PAM': 'etc/pam.d/omarchy-lock-password',
            'PAM': 'etc/pam.d/omarchy-himmelblau-lock-password',
            'RECOVERY_ACCOUNT': 'etc/omarchy-himmelblau/recovery-account',
            'PACMAN_LOCK': 'var/lib/pacman/db.lck',
            'PIN_PAM': 'etc/pam.d/omarchy-himmelblau-pin-change',
            'LOCK': 'usr/share/omarchy/shell/plugins/lock/Service.qml',
            'CONFIG': 'etc/himmelblau/himmelblau.conf',
            'GREETD_CONFIG': 'etc/greetd/omarchy-himmelblau.toml',
            'GREETD_DROPIN': 'etc/systemd/system/greetd.service.d/90-omarchy-himmelblau.conf',
            'NSSWITCH': 'etc/nsswitch.conf', 'NSS_MODULE': 'usr/lib/libnss_himmelblau.so.2',
            'SUDOERS': 'etc/sudoers.d/90-himmelblau-user', 'LOCAL_PASSWD': 'etc/passwd',
            'SERVER_CONFIG': 'cache/generated.conf', 'CACHE_ALIAS': 'cache/himmelblaud',
            'CACHE_TARGET': 'cache/private/himmelblaud',
            'SYSTEM_AUTH': 'etc/pam.d/system-auth', 'SYSTEM_LOGIN': 'etc/pam.d/system-login',
        }.items():
            self.paths[name] = self.base / path
        self.paths['ASSETS'] = ROOT / 'assets'
        self.paths['LOGIN'] = ROOT / 'login'
        self.paths['SPLASH'] = ROOT / 'tests/fixtures/splash'
        self.paths['CONFIG_LAYERS'] = (self.base / 'vendor/config.conf', self.base / 'run/config.conf')
        self.mock_paths = patch.multiple(m, **self.paths)
        self.mock_paths.start(); self.addCleanup(self.mock_paths.stop)
        # The host sandbox maps / and /tmp ownership to nobody; production guards
        # remain enabled in the CLI and are separate from isolated temporary roots.
        self.real_ancestor_guard = m.check_state_ancestors
        ancestor_guard = patch.object(m, 'check_state_ancestors')
        ancestor_guard.start(); self.addCleanup(ancestor_guard.stop)
        self.real_user_path_guard = m.user_path_guard
        user_guard = patch.object(m, 'user_path_guard')
        user_guard.start(); self.addCleanup(user_guard.stop)
        self.real_live_guard = m.require_no_live_locker
        live_guard = patch.object(m, 'require_no_live_locker')
        live_guard.start(); self.addCleanup(live_guard.stop)
        stdout = patch('sys.stdout', new_callable=io.StringIO)
        self.output = stdout.start(); self.addCleanup(stdout.stop)
        native_run = m.subprocess.run
        def native_command(argv, **kw):
            if argv == ['/usr/bin/omarchy', 'plugin', 'list', '--json']:
                return SimpleNamespace(stdout='[]')
            if argv == ['/usr/bin/pacman', '-Q', 'pambase']:
                return SimpleNamespace(stdout=f'pambase {self.pambase}\n')
            if argv == ['/usr/bin/systemctl', 'is-enabled', *m.SERVICES]:
                self.assertEqual(kw['env'], m.COMMAND_ENV)
                return SimpleNamespace(stdout=self.services)
            if argv == ['/usr/bin/systemctl', 'show', 'greetd.service', '--property=ExecStart',
                        '--property=MainPID']:
                return SimpleNamespace(stdout=f'ExecStart={self.greetd_exec}\nMainPID={self.greetd_pid}\n')
            if argv == ['/usr/bin/systemctl', 'daemon-reload']:
                self.reloads += 1
                # What systemd sees: the drop-in, once reloaded.
                self.greetd_exec = GREETD_OURS if m.GREETD_DROPIN.exists() else GREETD_STOCK
                return SimpleNamespace(stdout='')
            return native_run(argv, **kw)
        commands = patch.object(m.subprocess, 'run', native_command)
        commands.start(); self.addCleanup(commands.stop)
        m.RECOVERY_ACCOUNT.parent.mkdir(parents=True, mode=0o755)
        m.RECOVERY_ACCOUNT.parent.chmod(0o755)
        native_name = m.pwd.getpwnam; native_uid = m.pwd.getpwuid
        self.principal = SimpleNamespace(pw_uid=123456, pw_name='alice')
        names = patch.object(m.pwd, 'getpwnam', side_effect=lambda name: self.principal if name in ('alice@example.com', 'alice') else native_name(name))
        names.start(); self.addCleanup(names.stop)
        uids = patch.object(m.pwd, 'getpwuid', side_effect=lambda uid: self.principal if uid == 123456 else native_uid(uid))
        uids.start(); self.addCleanup(uids.stop)
        for path, fixture in [(m.STOCK_PAM, 'omarchy-lock-password'), (m.LOCK, 'Service.qml'),
                              (m.LOCK.parent / 'LockView.qml', 'LockView.qml'),
                              (m.LOCK.parent / 'FingerprintModel.js', 'FingerprintModel.js'),
                              (m.LOCK.parent / 'poster.sh', 'poster.sh'),
                              (m.LOCK.parent / 'manifest.json', 'lock-manifest.json')]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / 'tests/fixtures' / fixture).read_bytes())
        self.pambase = '20260616-1'
        self.services = 'enabled\nenabled\n'
        self.greetd_exec, self.greetd_pid, self.reloads = GREETD_STOCK, 0, 0
        for path in (m.SYSTEM_AUTH, m.SYSTEM_LOGIN):
            path.write_bytes((PAM_STACK / 'pristine' / path.name).read_bytes()); path.chmod(0o644)
        m.CONFIG.parent.mkdir(parents=True)
        m.CONFIG.parent.chmod(0o755)
        m.CONFIG.write_text('# operator comment\n[global]\nconnection_timeout = 17\n\n[example.com]\ncustom = untouched\n')
        m.CONFIG.chmod(0o644)
        m.LOCAL_PASSWD.write_text('recovery:x:1000:1000::/home/recovery:/bin/bash\n')
        for directory in (m.GREETD_CONFIG.parent, m.GREETD_DROPIN.parent):
            directory.mkdir(parents=True, mode=0o755)
        # Omarchy's own config.toml, autologin on as the installer leaves it: never read.
        (m.GREETD_CONFIG.parent / 'config.toml').write_text(GREETD_AUTOLOGIN)
        m.NSSWITCH.write_text(NSSWITCH_HIMMELBLAU)
        self.before = {path: path.read_bytes() for path in [m.STOCK_PAM, m.LOCK, m.CONFIG]}

    def setup(self, admin=False):
        m.setup('example.com', 'alice@example.com', admin)

    def test_installed_launcher_never_probes_development_paths(self):
        import runpy
        launcher = (ROOT / 'bin/omarchy-himmelblau').read_text()
        self.assertTrue(launcher.startswith('#!/usr/bin/python3 -I\n'))
        with patch.object(runpy, 'run_path') as execute:
            exec(compile(launcher, 'launcher', 'exec'), {'__file__':'/usr/bin/omarchy-himmelblau'})
        execute.assert_called_once_with('/usr/lib/omarchy-himmelblau/omarchy_himmelblau.py', run_name='__main__')
        with patch.dict(os.environ, {'PYTHONPATH':'/attacker', 'OMARCHY_ASSETS':'/attacker'}):
            namespace = runpy.run_path(str(ROOT / 'src/omarchy_himmelblau.py'))
        self.assertEqual(namespace['ASSETS'], Path('/usr/share/omarchy-himmelblau'))
        with patch.object(m.os, 'geteuid', return_value=0):
            with self.assertRaisesRegex(m.Error, 'refuses to run as root'):
                m.main(['--development', 'doctor'])
        installed = '/usr/lib/omarchy-himmelblau/omarchy_himmelblau.py'
        with patch.object(m, '__file__', installed), patch.object(m, 'plugin_status') as status:
            with self.assertRaisesRegex(m.Error, 'only as python3 src/omarchy_himmelblau.py'):
                m.main(['--development', 'status'])
            status.assert_not_called()

    def test_privileged_patch_ignores_hostile_path_and_environment(self):
        evil = self.base / 'evil'; evil.mkdir()
        (evil / 'patch').write_text('#!/bin/sh\nexit 99\n'); (evil / 'patch').chmod(0o755)
        run = m.subprocess.run
        observed = []
        def command(argv, **kwargs):
            observed.append((argv, kwargs))
            return run(argv, **kwargs)
        with patch.dict(os.environ, {'PATH':str(evil), 'LD_PRELOAD':'evil', 'BASH_ENV':'evil'}), patch.object(m.subprocess, 'run', command):
            m.patch_source('lock-pam', self.before[m.STOCK_PAM])
        self.assertEqual(observed[0][0][0], '/usr/bin/patch')
        self.assertEqual(observed[0][1]['env'], m.COMMAND_ENV)
        self.assertEqual(observed[0][1]['cwd'], '/')

    def test_doctor_does_not_invoke_patch_or_trust_inherited_environment(self):
        self.setup()
        run = m.subprocess.run
        def command(argv, **kwargs):
            self.assertIn(argv, (['/usr/bin/pacman', '-Q', 'pambase'],
                                 ['/usr/bin/systemctl', 'is-enabled', *m.SERVICES],
                                 ['/usr/bin/systemctl', 'show', 'greetd.service', '--property=ExecStart',
                                  '--property=MainPID']))
            self.assertEqual(kwargs['env'], m.COMMAND_ENV)
            return run(argv, **kwargs)
        with patch.dict(os.environ, {'PATH':'/attacker', 'BASH_ENV':'/attacker'}), patch.object(m.subprocess, 'run', command):
            m.doctor()

    def test_user_command_environment_drops_code_injection_variables(self):
        account = SimpleNamespace(pw_name='alice')
        with patch.object(m, 'canonical_user', return_value=(account, self.base)), \
             patch.dict(os.environ, {'LD_PRELOAD':'evil','BASH_ENV':'evil','PYTHONPATH':'evil','WAYLAND_DISPLAY':'wayland-1'}):
            environment = m.user_environment()
        for key in ('LD_PRELOAD','BASH_ENV','PYTHONPATH'): self.assertNotIn(key, environment)
        self.assertEqual(environment['WAYLAND_DISPLAY'], 'wayland-1')
        self.assertEqual(environment['PATH'], '/usr/bin:/bin')

    def test_setup_uses_one_validated_identity_for_all_outputs(self):
        resolver = m.administrator
        with patch.object(m, 'administrator', wraps=resolver) as resolve, patch.object(m, 'validate_sudo_rule'):
            self.setup(admin=True)
        resolve.assert_called_once_with('alice@example.com')
        principal = m.load_state()['identity']
        self.assertEqual(m.RECOVERY_ACCOUNT.read_bytes(), m.identity_file(principal))
        self.assertEqual(m.SUDOERS.read_bytes(), m.admin_rule(principal))

    def test_saved_principal_mapping_drift_never_rewrites_admin(self):
        with patch.object(m, 'validate_sudo_rule'): self.setup(admin=True)
        before = m.SUDOERS.read_bytes(); state = m.STATE.read_bytes()
        wrong = SimpleNamespace(pw_name='other', pw_uid=123456)
        with patch.object(m.pwd, 'getpwuid', return_value=wrong):
            for action in (m.doctor, m.repair):
                with self.assertRaises(m.Error): action()
        self.assertEqual(m.SUDOERS.read_bytes(), before); self.assertEqual(m.STATE.read_bytes(), state)
        self.assertEqual(m.load_state()['identity'], {'requested_upn':'alice@example.com','canonical_name':'alice','uid':123456})

    def test_admin_canonical_name_grammar_and_roundtrip(self):
        for name in ('#1234', '%wheel', '+netgroup', 'ALL', 'a,b', 'a:b', 'a\nb', 'a"b', '-option'):
            account = SimpleNamespace(pw_name=name, pw_uid=123456)
            with patch.object(m.pwd, 'getpwnam', return_value=account), patch.object(m.pwd, 'getpwuid', return_value=account):
                if name == 'ALL':
                    with self.assertRaises(m.Error): m.administrator('alice@example.com')
                else:
                    with self.assertRaises(m.Error): m.administrator('alice@example.com')

    def test_user_ancestry_rejects_writes_foreign_owners_and_acls(self):
        home = self.base / 'home'; home.mkdir(mode=0o700)
        config = home / '.config'; config.mkdir(mode=0o755)
        target = config / 'lock.qml'; target.write_text('synthetic'); target.chmod(0o644)
        stat = Path.stat
        def mapped(path, *args, **kwargs):
            data = stat(path, *args, **kwargs)
            if path != home and not path.is_relative_to(home):
                return SimpleNamespace(st_uid=0, st_mode=(0o41777 if path == Path('/tmp') else 0o40755))
            return data
        with patch.object(Path, 'stat', mapped):
            self.real_user_path_guard(home, target)
            config.chmod(0o777)
            with self.assertRaisesRegex(m.Error, 'Writable'): self.real_user_path_guard(home, target)
            config.chmod(0o755)
            def acl(path, name, **kwargs):
                if path == config and name == 'system.posix_acl_access': return b'fake extended ACL'
                raise OSError(m.errno.ENODATA, 'absent')
            with patch.object(m.os, 'getxattr', acl):
                with self.assertRaisesRegex(m.Error, 'Extended ACL'): self.real_user_path_guard(home, target)
            def foreign(path, *args, **kwargs):
                if path == config: return SimpleNamespace(st_uid=os.getuid()+1, st_mode=0o40755)
                return mapped(path, *args, **kwargs)
            with patch.object(Path, 'stat', foreign):
                with self.assertRaisesRegex(m.Error, 'Foreign owner'): self.real_user_path_guard(home, target)

    def test_rollback_runtime_guard_refuses_live_unknown_and_allows_recovery_override(self):
        greeter = 'Type=wayland\nClass=greeter\nUser=961\n'
        one = '[{"session":"c2"}]'
        # (listing, show-session output, pgrep status, pgrep pids, {pid: owner or None}, denied)
        cases = [('[]', None, 1, '', {}, False), ('bad', None, 1, '', {}, True),
                 ('[{"session":"7"}]','Type=wayland\nClass=user\nUser=1000\n',1,'',{},True),
                 ('[{"session":"7"}]','Type=tty\nClass=user\nUser=1000\n',0,'42\n',{'42':1000},True),
                 ('[{"session":"7"}]','Type=tty\nClass=user\nUser=1000\n',1,'',{},False),
                 ('[{"session":"7"}]','Type=tty\nClass=user\nUser=1000\n',2,'',{},True),
                 # Omarchy's greeter compositor: Hyprland owned by the greeter's user.
                 (one, greeter, 0, '42\n43\n', {'42': 961, '43': 961}, False),
                 (one, greeter, 0, '42\n', {'42': None}, False),
                 (one, greeter, 0, '42\n43\n', {'42': 961, '43': 1000}, True),
                 (one, greeter, 0, '42\n', {'42': 0}, True),
                 (one, greeter, 0, 'x\n', {}, True),
                 (one, 'Type=wayland\nClass=greeter\n', 1, '', {}, True),
                 (one, 'Type=wayland\nClass=greeter\nUser=0\n', 1, '', {}, True)]
        real_stat = Path.stat
        for listing, detail, processes, pids, owners, denied in cases:
            def command(argv, **kwargs):
                self.assertEqual(kwargs['env'], m.COMMAND_ENV)
                if argv[0] == '/usr/bin/pgrep': return SimpleNamespace(returncode=processes, stdout=pids)
                return SimpleNamespace(stdout=detail if 'show-session' in argv else listing)
            def stat(path, *args, **kwargs):
                if path.parent == Path('/proc'):
                    if owners[path.name] is None: raise FileNotFoundError(path)
                    return SimpleNamespace(st_uid=owners[path.name])
                return real_stat(path, *args, **kwargs)
            with patch.object(m.subprocess, 'run', command), patch.object(Path, 'stat', stat):
                if denied:
                    with self.assertRaises(m.Error): self.real_live_guard()
                else: self.real_live_guard()
        with patch.object(m.subprocess, 'run', side_effect=AssertionError('override must not inspect runtime')):
            self.real_live_guard(True)

    def test_setup_interruption_recovers_pending_and_applied_files(self):
        original = m.atomic; interrupted = False
        def crash(path, data, mode, *owner):
            nonlocal interrupted
            if path == m.CONFIG and not interrupted:
                interrupted = True
                raise KeyboardInterrupt
            return original(path, data, mode, *owner)
        with patch.object(m, 'atomic', crash):
            with self.assertRaises(KeyboardInterrupt): self.setup()
        # Initial setup: no state file before, and none yet when it crashed.
        self.assertFalse(m.STATE.exists())
        self.assertTrue(m.journal_path().exists())
        for action in (m.doctor, m.rollback, m.repair, self.setup):
            with self.assertRaisesRegex(m.Error, 'run recover'): action()
        m.recover()
        self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
        self.assertFalse(m.journal_path().exists())
        self.assertEqual(m.CONFIG.read_bytes(), self.before[m.CONFIG])
        self.setup(); m.doctor()

    def test_policy_interruption_recovers_with_unchanged_or_committed_state(self):
        self.setup()
        old_config = m.CONFIG.read_bytes(); old_state = m.STATE.read_bytes()
        original = m.atomic
        def crash(path, data, mode, *owner):
            if path == m.STATE: raise KeyboardInterrupt
            return original(path, data, mode, *owner)
        with patch.object(m, 'atomic', crash):
            with self.assertRaises(KeyboardInterrupt): m.policy(True)
        self.assertIn(b'apply_policy = true', m.CONFIG.read_bytes())
        m.recover()
        self.assertEqual(m.CONFIG.read_bytes(), old_config); self.assertEqual(m.STATE.read_bytes(), old_state)
        journal = m.journal_path(); unlink = Path.unlink
        def crash_unlink(path, *args, **kwargs):
            if path == journal: raise KeyboardInterrupt
            return unlink(path, *args, **kwargs)
        with patch.object(Path, 'unlink', crash_unlink):
            with self.assertRaises(KeyboardInterrupt): m.policy(True)
        m.recover()
        self.assertEqual(m.CONFIG.read_bytes(), old_config); self.assertEqual(m.STATE.read_bytes(), old_state)

    def test_recovery_refuses_drift_before_any_restoration(self):
        self.setup(); old_state = m.STATE.read_bytes(); original = m.atomic
        def crash(path, data, mode, *owner):
            if path == m.STATE: raise KeyboardInterrupt
            return original(path, data, mode, *owner)
        with patch.object(m, 'atomic', crash):
            with self.assertRaises(KeyboardInterrupt): m.policy(True)
        m.CONFIG.write_bytes(m.CONFIG.read_bytes()+b'# unknown drift\n')
        before = m.CONFIG.read_bytes()
        with self.assertRaisesRegex(m.Error, 'unknown target drift'): m.recover()
        self.assertEqual(m.CONFIG.read_bytes(), before); self.assertEqual(m.STATE.read_bytes(), old_state)

    def test_setup_crash_before_and_after_each_file_is_recoverable(self):
        self.setup(); targets = [Path(entry['path']) for entry in m.load_state()['files']]; m.rollback()
        original = m.atomic
        for target in targets:
            for after_write in (False, True):
                with self.subTest(target=target.name, after_write=after_write):
                    crashed = False
                    def crash(path, data, mode, *owner):
                        nonlocal crashed
                        if path == target and not crashed:
                            crashed = True
                            if after_write: original(path, data, mode, *owner)
                            raise KeyboardInterrupt
                        return original(path, data, mode, *owner)
                    with patch.object(m, 'atomic', crash):
                        with self.assertRaises(KeyboardInterrupt): self.setup()
                    m.recover()
                    self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
                    self.assertEqual(m.CONFIG.read_bytes(), self.before[m.CONFIG])

    def test_repair_and_rollback_crashes_can_resume_from_exact_before_after(self):
        self.setup(); original = m.atomic; old_state = m.STATE.read_bytes()
        m.PAM.unlink()
        def crash_repair(path, data, mode, *owner):
            if path == m.STATE: raise KeyboardInterrupt
            return original(path, data, mode, *owner)
        with patch.object(m, 'atomic', crash_repair):
            with self.assertRaises(KeyboardInterrupt): m.repair()
        self.assertTrue(m.PAM.exists())
        m.recover()
        self.assertFalse(m.PAM.exists()); self.assertEqual(m.STATE.read_bytes(), old_state)
        m.repair()
        m.rollback()
        self.assertFalse(m.STATE.exists()); self.assertEqual(m.CONFIG.read_bytes(), self.before[m.CONFIG])

    def crash_rollback_at_unlink(self, target):
        unlink = m.unlink_durable
        def crash(path, missing_ok=False):
            if path == target:
                if target != m.journal_path():
                    unlink(path, missing_ok)
                raise KeyboardInterrupt
            return unlink(path, missing_ok)
        with patch.object(m, 'unlink_durable', crash):
            with self.assertRaises(KeyboardInterrupt): m.rollback()

    def test_rollback_crash_after_deleting_a_managed_file(self):
        self.setup()
        pam, mode, state = m.PAM.read_bytes(), m.PAM.stat().st_mode, m.STATE.read_bytes()
        self.crash_rollback_at_unlink(m.PAM)
        self.assertFalse(m.PAM.exists())
        with self.assertRaisesRegex(m.Error, 'run recover'): m.rollback()
        m.recover()
        self.assertEqual((m.PAM.read_bytes(), m.PAM.stat().st_mode), (pam, mode))
        self.assertEqual(m.STATE.read_bytes(), state)
        m.doctor(); m.rollback()
        self.assertEqual(m.CONFIG.read_bytes(), self.before[m.CONFIG])

    def test_rollback_crash_after_deleting_state_before_its_journal(self):
        self.setup()
        state = m.STATE.read_bytes()
        self.crash_rollback_at_unlink(m.journal_path())
        # The rollback finished everything but deleting its journal.
        self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
        self.assertTrue(m.journal_path().exists())
        m.recover()  # Recovery never loads state, and always undoes.
        self.assertEqual(m.STATE.read_bytes(), state)
        m.doctor(); m.rollback()
        self.assertFalse(m.STATE.exists())

    def interrupted_policy(self):
        """A policy change that crashed at its state commit: CONFIG is at its after value."""
        self.setup()
        atomic = m.atomic
        def crash(path, data, mode, *owner):
            if path == m.STATE: raise KeyboardInterrupt
            return atomic(path, data, mode, *owner)
        with patch.object(m, 'atomic', crash):
            with self.assertRaises(KeyboardInterrupt): m.policy(True)
        return json.loads(m.journal_path().read_text())

    def assert_recover_refuses_untouched(self, message):
        files = {path: path.read_bytes() for path in (m.CONFIG, m.STATE, m.journal_path())}
        with self.assertRaisesRegex(m.Error, message): m.recover()
        for path, data in files.items():
            self.assertEqual(path.read_bytes(), data, path)

    def test_recover_refuses_after_side_file_metadata_drift(self):
        # A target with the expected bytes but another owner, group or mode is drift.
        journal = self.interrupted_policy()
        for key in ('uid', 'gid'):
            with self.subTest(key=key):
                edited = json.loads(json.dumps(journal))
                edited['files'][0]['after'][key] += 1
                m.journal_path().write_text(json.dumps(edited))
                self.assert_recover_refuses_untouched('unknown target drift')
        m.journal_path().write_text(json.dumps(journal))
        m.CONFIG.chmod(0o600)
        self.assert_recover_refuses_untouched('unknown target drift')
        m.CONFIG.chmod(0o644)
        m.recover()
        self.assertFalse(m.load_state()['apply_policy'])

    def test_recover_refuses_state_file_metadata_and_content_drift(self):
        self.interrupted_policy()
        m.STATE.chmod(0o640)
        self.assert_recover_refuses_untouched('Unsafe state ownership/mode')
        m.STATE.chmod(0o600)
        m.STATE.write_bytes(m.STATE.read_bytes() + b' ')
        self.assert_recover_refuses_untouched('unknown state drift')

    def test_recover_refuses_unsafe_or_unknown_journals(self):
        self.setup()
        with self.assertRaisesRegex(m.Error, 'No interrupted root transaction'): m.recover()
        m.rollback(); m.CONFIG.write_bytes(self.before[m.CONFIG])
        journal = self.interrupted_policy()
        m.journal_path().chmod(0o644)
        with self.assertRaisesRegex(m.Error, 'Unsafe recovery journal'): m.recover()
        m.journal_path().chmod(0o600)
        for edit in ({'journal': 2}, {'operation': 'migrate'}, {'files': {}},
                     {'directories': []}):
            with self.subTest(edit=edit):
                m.journal_path().write_text(json.dumps({**journal, **edit}))
                with self.assertRaisesRegex(m.Error, 'Unsupported recovery journal'): m.recover()
        m.journal_path().write_text(json.dumps(journal))
        m.recover()

    def test_state_from_another_version_only_rolls_back(self):
        self.setup()
        state = m.load_state(); state['version'] = '0.0.1'; m.save_state(state)
        for action in (m.doctor, m.repair, lambda: m.policy(True), self.setup):
            with self.subTest(action=action):
                with self.assertRaisesRegex(m.Error, 'upgrade says how to move it'): action()
        m.rollback()
        self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
        self.assertEqual(m.CONFIG.read_bytes(), self.before[m.CONFIG])

    def test_state_without_schema_is_refused_by_every_command(self):
        self.setup()
        state = m.load_state(); del state['schema']; m.save_state(state)
        for action in (m.doctor, m.repair, m.rollback, lambda: m.policy(True), self.setup):
            with self.subTest(action=action):
                with self.assertRaisesRegex(m.Error, 'predates this companion'): action()
        self.assertTrue(m.PAM.exists())

    def crash_at_journal_unlink(self, action):
        unlink = m.unlink_durable
        def crash(path, missing_ok=False):
            if path == m.journal_path(): raise KeyboardInterrupt
            return unlink(path, missing_ok)
        with patch.object(m, 'unlink_durable', crash):
            with self.assertRaises(KeyboardInterrupt): action()

    def test_setup_crash_after_commit_is_undone_by_recover(self):
        self.crash_at_journal_unlink(self.setup)
        self.assertTrue(m.STATE.exists()); self.assertTrue(m.PAM.exists())
        m.recover()
        self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
        self.assertEqual(m.CONFIG.read_bytes(), self.before[m.CONFIG])

    def test_repair_crash_after_commit_is_undone_by_recover(self):
        self.setup(); m.PAM.unlink(); state = m.STATE.read_bytes()
        self.crash_at_journal_unlink(m.repair)
        self.assertTrue(m.PAM.exists())
        m.recover()
        self.assertFalse(m.PAM.exists()); self.assertEqual(m.STATE.read_bytes(), state)

    def test_a_second_root_command_is_refused_while_one_holds_the_lock(self):
        self.setup()
        old = {path: path.read_bytes() for path in (m.STATE, m.CONFIG)}
        fd = os.open(m.STATE.parent / '.lock', os.O_RDWR)
        try:
            m.fcntl.flock(fd, m.fcntl.LOCK_EX | m.fcntl.LOCK_NB)  # Another process's command.
            for action in (self.setup, m.repair, m.rollback, m.recover, lambda: m.policy(True)):
                with self.subTest(action=action):
                    with self.assertRaisesRegex(m.Error, 'Another omarchy-himmelblau root command'):
                        action()
            self.assertFalse(m.journal_path().exists())
            for path, data in old.items():
                self.assertEqual(path.read_bytes(), data)
        finally:
            os.close(fd)
        m.policy(True)

    def test_journal_creation_never_replaces_an_existing_journal(self):
        self.setup()
        m.journal_path().write_text('{"other": 1}'); m.journal_path().chmod(0o600)
        with self.assertRaisesRegex(m.Error, 'journal exists'):
            m.create_exclusive(m.journal_path(), b'{}', 0o600)
        self.assertEqual(m.journal_path().read_text(), '{"other": 1}')
        self.assertEqual([p.name for p in m.STATE.parent.iterdir() if p.name.startswith('.himmelblau-')], [])

    def test_owner_is_set_on_the_temporary_inode_before_replacement(self):
        calls = []
        fchown, replace = os.fchown, os.replace
        def record_fchown(fd, uid, gid):
            calls.append('fchown'); return fchown(fd, uid, gid)
        def record_replace(source, target):
            calls.append('replace'); return replace(source, target)
        target = self.base / 'owned'
        with patch.object(m.os, 'fchown', record_fchown), patch.object(m.os, 'replace', record_replace):
            m.atomic(target, b'data', 0o640, os.geteuid(), os.getegid())
        self.assertEqual(calls, ['fchown', 'replace'])
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)

    def test_state_access_refuses_writable_or_foreign_ancestors(self):
        self.setup()
        state = m.load_state()
        stat = Path.stat
        foreign = set()
        def mapped(path, *args, **kwargs):
            # Ancestors outside the sandbox are root-owned 0755 on a real system.
            if not path.is_relative_to(self.base):
                return SimpleNamespace(st_uid=0, st_mode=0o40755)
            result = stat(path, *args, **kwargs)
            if path in foreign:
                return SimpleNamespace(st_uid=os.geteuid() + 1, st_mode=result.st_mode)
            return result
        actions = (m.load_state, lambda: m.save_state(state))
        with patch.object(m, 'check_state_ancestors', self.real_ancestor_guard), \
                patch.object(Path, 'stat', mapped):
            for action in actions:
                action()
            self.base.chmod(0o777)
            try:
                for action in actions:
                    with self.assertRaisesRegex(m.Error, 'Unsafe state ancestor'):
                        action()
            finally:
                self.base.chmod(0o700)
            foreign.add(self.base)
            for action in actions:
                with self.assertRaisesRegex(m.Error, 'Unsafe state ancestor'):
                    action()

    def test_atomic_replace_and_delete_fsync_parent_directory(self):
        target = self.base / 'durable'; calls=[]
        original = m.fsync_directory
        with patch.object(m, 'fsync_directory', side_effect=lambda path: calls.append(path) or original(path)):
            m.atomic(target, b'fixed', 0o600)
            m.unlink_durable(target)
        self.assertEqual(calls, [self.base, self.base])

    def fixed_plugin_fixture(self):
        """The package's plugin tree (owned by this test's user, standing in for root) and the
        desktop user's link to it."""
        self.setup()
        packaged = self.base / 'share/lock-plugin'
        (packaged / 'plugin').mkdir(parents=True)
        for name in m.manifest('fixed-plugin')['files']:
            shutil.copy2(ROOT / name, packaged / name)
        for path in [packaged.parent, *packaged.rglob('*'), packaged]:
            path.chmod(0o755 if path.is_dir() or path.name == 'poster.sh' else 0o644)
        for patcher in (patch.object(m, 'PACKAGED_PLUGIN', packaged),
                        patch.object(m, 'ROOT_UID', os.getuid())):
            patcher.start(); self.addCleanup(patcher.stop)
        home = self.base / 'desktop'; home.mkdir(mode=0o700)
        link = home / '.config/omarchy/plugins/9spokes.himmelblau-lock'
        link.parent.mkdir(parents=True)
        link.symlink_to(packaged)
        for name, fixture in [('FingerprintModel.js','FingerprintModel.js'), ('poster.sh','poster.sh'), ('manifest.json','lock-manifest.json')]:
            (m.LOCK.parent / name).write_bytes((ROOT / 'tests/fixtures' / fixture).read_bytes())
            (m.LOCK.parent / name).chmod(0o644)
        account = SimpleNamespace(pw_name='alice', pw_dir=str(home))
        canonical = patch.object(m, 'canonical_user', return_value=(account,home))
        canonical.start(); self.addCleanup(canonical.stop)
        listing = [{'id':'omarchy.lock','firstParty':True,'enabled':True,'clonedFrom':''},
                   {'id':'9spokes.himmelblau-lock','firstParty':False,'enabled':False,'clonedFrom':'omarchy.lock'}]
        return packaged, link, listing

    def test_fixed_plugin_status_and_prerequisites_are_fail_closed(self):
        packaged, link, listing = self.fixed_plugin_fixture()
        listing[0]['enabled'] = False; listing[1]['enabled'] = True
        with patch.object(m, 'lock_prerequisites'), patch.object(m, 'native_plugins', return_value=listing):
            status = lambda: m.main(['status'])
            m.plugin_status(); m.locker_preflight(); status()
            listing.append({'id':'other.lock','firstParty':False,'enabled':True,'clonedFrom':'omarchy.lock'})
            for action in (m.plugin_status, m.locker_preflight, status):
                with self.assertRaises(m.Error): action()
            listing.pop()
            service = packaged / 'plugin/Service.qml'; service.write_bytes(service.read_bytes()+b'// drift\n')
            for action in (m.plugin_status, m.locker_preflight):
                with self.assertRaisesRegex(m.Error, 'differs from this release'): action()
        m.PAM.unlink()
        with self.assertRaisesRegex(m.Error, 'Dedicated lock PAM is missing'): m.lock_prerequisites()

    def test_locker_preflight_ignores_stock_pam_drift(self):
        packaged, link, listing = self.fixed_plugin_fixture()
        listing[0]['enabled'] = False
        listing[1]['enabled'] = True
        m.STOCK_PAM.write_bytes(b'# updated by Omarchy\n')
        stat = Path.stat
        def root_owned_pam(path, *args, **kwargs):
            result = stat(path, *args, **kwargs)
            if path == m.PAM:
                return SimpleNamespace(st_uid=0, st_mode=result.st_mode)
            return result
        with patch.object(Path, 'stat', root_owned_pam), \
                patch.object(m, 'native_plugins', return_value=listing):
            m.locker_preflight()
            m.PAM.write_bytes(m.PAM.read_bytes() + b'# drift\n')
            with self.assertRaises(m.Error):
                m.locker_preflight()

    def test_the_plugin_must_be_a_link_to_the_packaged_plugin(self):
        packaged, link, listing = self.fixed_plugin_fixture()
        m.fixed_plugin_files()
        link.unlink()
        with self.assertRaisesRegex(m.Error, 'not installed: run omarchy-himmelblau onboard'):
            m.fixed_plugin_files()
        shutil.copytree(packaged, link)  # A git checkout or a copy, even of this release.
        with self.assertRaisesRegex(m.Error, 'must be a link to'): m.fixed_plugin_files()
        shutil.rmtree(link)
        elsewhere = self.base / 'elsewhere'; shutil.copytree(packaged, elsewhere)
        link.symlink_to(elsewhere)
        with self.assertRaisesRegex(m.Error, 'must be a link to'): m.fixed_plugin_files()
        link.unlink(); link.symlink_to(str(packaged) + '/')  # Only the exact path.
        with self.assertRaisesRegex(m.Error, 'must be a link to'): m.fixed_plugin_files()
        link.unlink(); link.symlink_to(packaged)
        m.fixed_plugin_files()

    def test_the_packaged_plugin_is_roots_alone_and_exactly_this_release(self):
        packaged, link, listing = self.fixed_plugin_fixture()
        service = packaged / 'plugin/Service.qml'
        for path in (packaged.parent, packaged, packaged / 'plugin', service):
            with self.subTest(path=path):
                mode = path.stat().st_mode & 0o777
                path.chmod(mode | 0o020)
                with self.assertRaisesRegex(m.Error, 'only root can change'): m.fixed_plugin_files()
                path.chmod(mode)
        with patch.object(m, 'ROOT_UID', os.getuid() + 1):
            with self.assertRaisesRegex(m.Error, 'only root can change'): m.fixed_plugin_files()
        extra = packaged / 'plugin/Extra.qml'; extra.write_text('unlisted'); extra.chmod(0o644)
        with self.assertRaisesRegex(m.Error, 'differs from this release'): m.fixed_plugin_files()
        extra.unlink(); extra.symlink_to(service)
        with self.assertRaisesRegex(m.Error, 'only root can change'): m.fixed_plugin_files()
        extra.unlink()
        original = service.read_bytes(); service.unlink(); service.symlink_to(packaged / 'plugin/LockView.qml')
        with self.assertRaisesRegex(m.Error, 'only root can change'): m.fixed_plugin_files()
        service.unlink(); service.write_bytes(original); service.chmod(0o644)
        m.fixed_plugin_files()

    def test_preflight_refuses_a_second_enabled_lock_clone(self):
        packaged, link, listing = self.fixed_plugin_fixture()
        listing[0]['enabled'] = False
        listing.append({'id':'alice.lock','firstParty':False,'enabled':True,'clonedFrom':'omarchy.lock'})
        with patch.object(m, 'lock_prerequisites'), patch.object(m, 'native_plugins', return_value=listing), \
             patch.object(m.subprocess, 'run') as run:
            with self.assertRaisesRegex(m.Error, 'only enabled lock'): m.locker_preflight()
            with self.assertRaisesRegex(m.Error, 'only enabled lock'): m.plugin_status()
            run.assert_not_called()

    def test_policy_toggle_and_repair_preserve_original(self):
        before = m.CONFIG.read_bytes()
        m.setup('example.com', 'alice@example.com')
        state = m.load_state()
        m.doctor()
        original = next(item.copy() for item in state['files'] if Path(item['path']) == m.CONFIG)
        original_run = m.subprocess.run
        def read_only_command(argv, **kwargs):
            self.assertIn(argv[0], ('/usr/bin/patch', '/usr/bin/pacman', '/usr/bin/systemctl'))
            self.assertNotIn('enable', argv)
            return original_run(argv, **kwargs)
        with patch.object(m.subprocess, 'run', side_effect=read_only_command):
            m.policy(True)
            m.doctor()
            m.repair()
            m.policy(False)
            m.doctor()
        changed = next(item for item in m.load_state()['files'] if Path(item['path']) == m.CONFIG)
        self.assertEqual(changed['restore'], original['restore'])
        self.assertFalse(m.load_state()['apply_policy'])
        self.assertIn(b'connection_timeout = 17', m.CONFIG.read_bytes())
        self.assertEqual(m.CONFIG.stat().st_mode & 0o777, 0o644)
        self.assertEqual(m.STATE.stat().st_mode & 0o777, 0o600)
        self.assertEqual(m.STATE.parent.stat().st_mode & 0o777, 0o700)
        m.rollback()
        self.assertEqual(m.CONFIG.read_bytes(), before)

    def test_policy_adopted_config_records_original_for_rollback(self):
        desired = m.managed_config(m.CONFIG.read_bytes(), 'example.com', 'alice@example.com')
        m.CONFIG.write_bytes(desired)
        m.setup('example.com', 'alice@example.com')
        self.assertFalse(any(Path(item['path']) == m.CONFIG for item in m.load_state()['files']))
        m.policy(True)
        m.doctor()
        m.rollback()
        self.assertEqual(m.CONFIG.read_bytes(), desired)

    def test_policy_preserves_comment_format_and_noop_writes_nothing(self):
        m.CONFIG.write_bytes(m.managed_config(m.CONFIG.read_bytes(), 'example.com', 'alice@example.com')
                             .replace(b'apply_policy = false', b'  APPLY_POLICY = FALSE  # operator note'))
        m.setup('example.com', 'alice@example.com')
        m.policy(True)
        self.assertIn(b'  APPLY_POLICY = true  # operator note\n', m.CONFIG.read_bytes())
        before = m.STATE.read_bytes()
        with patch.object(m, 'atomic', side_effect=AssertionError('Unexpected no-op write')):
            m.policy(True)
        self.assertEqual(m.STATE.read_bytes(), before)

    def test_policy_state_mode_is_strict_and_drift_is_not_adopted(self):
        m.setup('example.com', 'alice@example.com')
        old_config = m.CONFIG.read_bytes(); old_state = m.STATE.read_bytes()
        m.CONFIG.write_bytes(old_config.replace(b'apply_policy = false', b'apply_policy = true'))
        for action in (m.doctor, m.repair, lambda: m.policy(True)):
            with self.assertRaises(m.Error): action()
        self.assertEqual(m.STATE.read_bytes(), old_state)
        m.CONFIG.write_bytes(old_config)
        state = m.load_state(); state['apply_policy'] = 'false'; m.save_state(state)
        with self.assertRaises(m.Error): m.doctor()

    def test_policy_refuses_conflicting_hierarchy_before_mutation(self):
        m.setup('example.com', 'alice@example.com')
        old_config = m.CONFIG.read_bytes(); old_state = m.STATE.read_bytes()
        for content in ('[global]\napply_policy = false\n', '[example.com]\napply_policy = false\n'):
            m.SERVER_CONFIG.parent.mkdir(parents=True, exist_ok=True)
            m.SERVER_CONFIG.write_text(content)
            with self.assertRaises(m.Error): m.policy(True)
            self.assertEqual(m.CONFIG.read_bytes(), old_config)
            self.assertEqual(m.STATE.read_bytes(), old_state)
            m.SERVER_CONFIG.unlink()
        m.CONFIG.write_bytes(old_config + b'\n[other]\napply_policy = false\n')
        with self.assertRaises(m.Error): m.policy(True)
        self.assertEqual(m.STATE.read_bytes(), old_state)
        m.CONFIG.write_bytes(old_config)
        directory = Path(str(m.CONFIG) + '.d'); directory.mkdir()
        (directory / '50-operator.conf').write_text('[global]\napply_policy = true\n')
        with self.assertRaises(m.Error): m.policy(True)
        self.assertEqual(m.CONFIG.read_bytes(), old_config)

    def test_policy_transaction_restores_config_and_state_on_each_write_failure(self):
        m.setup('example.com', 'alice@example.com')
        original = m.atomic
        for target in (m.CONFIG, m.STATE):
            old_config = m.CONFIG.read_bytes(); old_state = m.STATE.read_bytes()
            failed = False
            def fail_once(path, data, mode, *owner):
                nonlocal failed
                if Path(path) == target and not failed:
                    failed = True
                    raise OSError('synthetic failure')
                return original(path, data, mode, *owner)
            with patch.object(m, 'atomic', fail_once):
                with self.assertRaises(m.Error): m.policy(True)
            self.assertTrue(failed)
            self.assertEqual(m.CONFIG.read_bytes(), old_config)
            self.assertEqual(m.STATE.read_bytes(), old_state)
            self.assertFalse(m.journal_path().exists())

    def test_policy_failed_restoration_retains_private_recovery_journal(self):
        m.setup('example.com', 'alice@example.com')
        old_config = m.CONFIG.read_bytes(); old_state = m.STATE.read_bytes()
        original = m.atomic
        def failure(path, data, mode, *owner):
            if Path(path) == m.STATE: raise OSError('synthetic persistent state failure')
            return original(path, data, mode, *owner)
        with patch.object(m, 'atomic', failure):
            with self.assertRaisesRegex(m.Error, 'could not be undone; run recover'): m.policy(True)
        journal = m.journal_path()
        saved = json.loads(journal.read_text())
        self.assertEqual(m.base64.b64decode(saved['files'][0]['before']['data']), old_config)
        self.assertEqual(m.base64.b64decode(saved['state_before']), old_state)
        self.assertEqual(journal.stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(m.Error, 'run recover'): m.policy(True)
        m.recover()
        self.assertEqual((m.CONFIG.read_bytes(), m.STATE.read_bytes()), (old_config, old_state))

    def test_pending_journal_and_stray_files_block_health_and_mutators(self):
        m.setup('example.com', 'alice@example.com')
        state = m.load_state()
        for name, message in (('transaction.json', 'Interrupted root transaction'),
                              ('repair-backup.json', 'Unexpected file in state directory')):
            journal = m.STATE.parent / name
            journal.write_text('{}'); journal.chmod(0o600)
            old_state = m.STATE.read_bytes(); old_config = m.CONFIG.read_bytes()
            def root_status():
                with patch.object(m, 'root_required'), patch.object(m, 'load_state', return_value=state):
                    m.main(['doctor'])
            actions = (m.doctor, m.repair, m.rollback, lambda: m.policy(True),
                       lambda: m.setup('example.com', 'alice@example.com'), root_status)
            for action in actions:
                with self.subTest(name=name, action=action):
                    with self.assertRaisesRegex(m.Error, message):
                        action()
                    self.assertEqual(m.STATE.read_bytes(), old_state)
                    self.assertEqual(m.CONFIG.read_bytes(), old_config)
            self.assertIn(message, '\n'.join(m.root_issues(state)))
            journal.unlink()

    def test_final_policy_journal_unlink_failure_is_not_reported_healthy(self):
        m.setup('example.com', 'alice@example.com')
        journal = m.journal_path()
        original = Path.unlink
        def fail_final_unlink(path, *args, **kwargs):
            if path == journal: raise OSError('synthetic journal unlink failure')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'unlink', fail_final_unlink):
            with self.assertRaisesRegex(OSError, 'journal unlink failure'): m.policy(True)
        self.assertTrue(json.loads(m.STATE.read_text())['apply_policy'])
        self.assertTrue(journal.exists())
        with self.assertRaisesRegex(m.Error, 'Interrupted root transaction'): m.doctor()
        with self.assertRaisesRegex(m.Error, 'Interrupted root transaction'): m.repair()
        m.recover()
        self.assertFalse(m.load_state()['apply_policy'])

    def test_doctor_is_root_only_and_status_is_user_only(self):
        with patch.object(m.os, 'geteuid', return_value=1000), patch.object(m, 'doctor') as doctor:
            with self.assertRaisesRegex(m.Error, 'as root'):
                m.main(['doctor'])
            doctor.assert_not_called()
        with patch.object(m.os, 'geteuid', return_value=0), patch.object(m, 'lock_prerequisites') as status:
            with self.assertRaisesRegex(m.Error, 'not root'):
                m.main(['status'])
            status.assert_not_called()

    def test_policy_cli_requires_explicit_choice_and_root(self):
        for args in (['policy'], ['policy', '--enable', '--disable']):
            with patch('sys.stderr', new_callable=io.StringIO):
                with self.assertRaises(SystemExit): m.main(args)
        with patch.object(m.os, 'geteuid', return_value=1000), patch.object(m, 'policy') as action:
            with self.assertRaises(m.Error): m.main(['policy', '--enable'])
            action.assert_not_called()

    def prepare_commands(self):
        """Record the systemctl calls prepare makes; the socket is up at once."""
        calls = []
        inner = m.subprocess.run
        def command(argv, **kw):
            if argv[:2] == ['/usr/bin/systemctl', 'enable'] or argv[1:2] in (['start'], ['restart']):
                self.assertEqual(kw['env'], m.COMMAND_ENV)
                calls.append(argv[1]); return SimpleNamespace(stdout='')
            return inner(argv, **kw)
        for patcher in (patch.object(m.subprocess, 'run', command),
                        patch.object(m, 'SOCKET', SimpleNamespace(is_socket=lambda: True))):
            patcher.start(); self.addCleanup(patcher.stop)
        return calls

    def test_prepare_sets_domain_starts_daemons_and_setup_follows(self):
        calls = self.prepare_commands()
        m.prepare('Example.com', 'alice@example.com')
        prepared = m.CONFIG.read_bytes()
        self.assertEqual(prepared, b'# operator comment\n[global]\ndomain = example.com\n'
                         b'connection_timeout = 17\n\n[example.com]\ncustom = untouched\n')
        self.assertEqual(stat.S_IMODE(m.CONFIG.stat().st_mode), 0o644)
        self.assertEqual(calls, ['enable', 'restart'])
        m.prepare('example.com', 'alice@example.com')
        self.assertEqual(m.CONFIG.read_bytes(), prepared)
        self.assertEqual(calls[2:], ['enable', 'start'])
        self.setup()
        self.assertEqual(m.CONFIG.read_bytes().count(b'domain = example.com'), 1)
        with self.assertRaisesRegex(m.Error, 'only before setup'):
            m.prepare('example.com', 'alice@example.com')
        m.rollback()
        # As on the manual path: rollback returns to the configuration setup found.
        self.assertEqual(m.CONFIG.read_bytes(), prepared)

    def test_prepare_adds_a_global_section_and_refuses_conflicts_untouched(self):
        calls = self.prepare_commands()
        m.CONFIG.write_text('[example.com]\ncustom = untouched\n')
        m.prepare('example.com', 'alice@example.com')
        self.assertEqual(m.CONFIG.read_text(),
                         '[example.com]\ncustom = untouched\n\n[global]\ndomain = example.com\n')
        for text, error in (('[global]\ndomain = other.com\n', 'conflicting domain'),
                            ('[global]\npam_allow_groups = bob@example.com\n', 'conflicting pam_allow_groups'),
                            ('[global]\n[global]\n', 'Duplicate global')):
            calls.clear(); m.CONFIG.write_text(text)
            with self.assertRaisesRegex(m.Error, error):
                m.prepare('example.com', 'alice@example.com')
            self.assertEqual((m.CONFIG.read_text(), calls), (text, []))
        m.CONFIG.write_text('[global]\n')
        m.NSSWITCH.write_text(NSSWITCH_OMARCHY)
        with self.assertRaisesRegex(m.Error, 'himmelblau'):
            m.prepare('example.com', 'alice@example.com')
        self.assertEqual((m.CONFIG.read_text(), calls), ('[global]\n', []))
        with self.assertRaisesRegex(m.Error, 'UPN'):
            m.prepare('example.com', 'alice@other.com')

    def onboard_run(self, answers, results=None):
        """onboard with these answers; returns the commands it ran on the terminal."""
        ran = []
        results = iter(results or [])
        def interactive(argv, env):
            ran.append(argv); return next(results, True)
        for patcher in (patch.object(m, 'terminal', return_value=True),
                        patch.object(m, 'GUM', self.base / 'no-gum'),
                        patch.object(m, 'interactive', interactive),
                        patch('builtins.input', side_effect=answers),
                        patch.object(m.os, 'geteuid', return_value=1000),
                        patch.object(m.os, 'getuid', return_value=1000),
                        patch.object(m.pwd, 'getpwuid', return_value=SimpleNamespace(pw_name='omarchy'))):
            patcher.start(); self.addCleanup(patcher.stop)
        return ran

    def test_onboard_runs_the_readme_steps_in_order(self):
        ran = self.onboard_run(['alice@Example.com', 'y', 'y', 'y'])
        m.onboard()
        self.assertEqual(ran, [
            ['/usr/bin/sudo', m.SELF, 'prepare', '--domain', 'example.com', '--user', 'alice@example.com'],
            ['/usr/bin/aad-tool', 'auth-test', '--name', 'alice@example.com'],
            ['/usr/bin/sudo', m.SELF, 'setup', '--domain', 'example.com', '--user', 'alice@example.com', '--admin'],
            ['/usr/bin/sudo', m.SELF, 'doctor']])
        self.assertIn('Reboot and sign in as alice@example.com', self.output.getvalue())

    def test_onboard_stops_before_anything_when_omarchys_login_screen_changed(self):
        ran = self.onboard_run(['alice@example.com', 'n', 'y', 'y'])
        with patch.object(m, 'SPLASH', self.base / 'changed-splash'):
            with self.assertRaisesRegex(m.Error, 'Nothing changed.*login screen changed.*Update Omarchy and omarchy-himmelblau'):
                m.onboard()
        self.assertEqual(ran, [])

    def test_onboard_never_advises_a_reboot_into_a_changed_login_screen(self):
        for change_after, ran_count, message in (('auth-test', 2, 'Stopped before setup'),
                                                 ('doctor', 4, 'Setup is done, but do not reboot')):
            with self.subTest(change_after=change_after):
                ran = self.onboard_run(['alice@example.com', 'n', 'y', 'y'])
                self.output.seek(0); self.output.truncate(0)
                splash = m.SPLASH
                def interactive(argv, env):  # An Omarchy update lands during this step.
                    ran.append(argv)
                    if change_after in argv: m.SPLASH = self.base / 'changed-splash'
                    return True
                try:
                    with patch.object(m, 'interactive', interactive):
                        with self.assertRaisesRegex(m.Error, f'{message}.*login screen changed.*Update Omarchy and omarchy-himmelblau'):
                            m.onboard()
                finally:
                    m.SPLASH = splash
                self.assertEqual(len(ran), ran_count)
                self.assertNotIn('Done. Reboot', self.output.getvalue())
        m.RECOVERY_ACCOUNT.parent.mkdir(parents=True, exist_ok=True)
        m.RECOVERY_ACCOUNT.write_bytes(b'alice@example.com\nalice\n123456\n')
        with patch.object(m, 'SPLASH', self.base / 'changed-splash'):
            with self.assertRaisesRegex(m.Error, 'Setup is done, but do not reboot'):
                m.onboard()

    def test_a_login_screen_file_that_cannot_be_read_counts_as_changed(self):
        splash = self.base / 'splash'
        shutil.copytree(ROOT / 'tests/fixtures/splash', splash)
        shutil.move(splash / 'greeter', self.base / 'elsewhere')
        (splash / 'greeter').symlink_to(self.base / 'elsewhere')  # read() refuses it.
        with patch.object(m, 'SPLASH', splash):
            self.setup()
            self.assertTrue(m.STATE.exists())
            self.assertIn('Do not reboot yet', self.output.getvalue())
            m.doctor()
            self.assertIn("login screen changed since the companion's copy was made (greeter)", self.output.getvalue())

    def test_setup_checks_the_login_screen_before_it_commits(self):
        with patch.object(m, 'changed_login_files', side_effect=m.Error('unreadable pins')):
            with self.assertRaisesRegex(m.Error, 'unreadable pins'):
                self.setup()
        self.assertFalse(m.STATE.exists() or m.PAM.exists() or m.journal_path().exists())

    def test_a_failed_reload_does_not_advise_a_reboot(self):
        native = m.run
        def run(argv, **kw):
            if argv[-1] == 'daemon-reload': raise OSError('no systemd')
            return native(argv, **kw)
        with patch.object(m, 'run', run), patch.object(m, 'SPLASH', self.base / 'changed-splash'):
            self.setup()
        self.assertIn('daemon-reload failed', self.output.getvalue())
        self.assertNotRegex(self.output.getvalue(), r'(?<!not )reboot, so')

    def test_setup_does_not_advise_a_reboot_into_a_changed_login_screen(self):
        with patch.object(m, 'SPLASH', self.base / 'changed-splash'):
            self.setup()
        self.assertIn('Do not reboot yet', self.output.getvalue())
        self.assertNotIn('Reboot to start it', self.output.getvalue())

    def test_onboard_changes_nothing_when_declined_and_stops_at_a_failure(self):
        ran = self.onboard_run(['alice@example.com', 'n', 'n'])
        m.onboard()
        self.assertEqual(ran, [])
        self.assertIn('Nothing changed', self.output.getvalue())
        with patch('builtins.input', side_effect=['alice@example.com', 'n', 'y']):
            with patch.object(m, 'interactive', side_effect=lambda argv, env: ran.append(argv) or argv[1] != 'auth-test'):
                with self.assertRaisesRegex(m.Error, 'first sign-in did not succeed'):
                    m.onboard()
        self.assertEqual([argv[1] for argv in ran], ['/usr/bin/omarchy-himmelblau', 'auth-test'])
        with patch('builtins.input', side_effect=['alice']):
            with self.assertRaisesRegex(m.Error, 'domain'):
                m.onboard()
        with patch.object(m, 'terminal', return_value=False):
            with self.assertRaisesRegex(m.Error, 'in a terminal'):
                m.onboard()

    def test_onboard_after_setup_links_the_packaged_plugin_as_the_work_account(self):
        ran = self.onboard_run([])  # It asks nothing.
        m.RECOVERY_ACCOUNT.write_bytes(b'alice@example.com\nalice\n123456\n')
        with patch.object(m, 'interactive', side_effect=lambda argv, env: ran.append(argv)):  # doctor fails.
            with self.assertRaisesRegex(m.Error, 'Do not reboot yet'):
                m.onboard()
        self.assertNotIn('Setup is done', self.output.getvalue())
        m.onboard()
        self.assertEqual(ran, [['/usr/bin/sudo', m.SELF, 'doctor']] * 2)
        self.assertIn('Setup is done for alice@example.com', self.output.getvalue())
        ran.clear()
        m.RECOVERY_ACCOUNT.write_bytes(b'alice@example.com\nalice\n1000\n')
        account = SimpleNamespace(pw_name='alice')  # Himmelblau's short name.
        listing = [{'id': '9spokes.himmelblau-lock', 'enabled': False}]
        link = self.base / '.config/omarchy/plugins/9spokes.himmelblau-lock'
        with patch.object(m, 'canonical_user', return_value=(account, self.base)), \
             patch.object(m, 'user_path_guard'), \
             patch.object(m, 'user_environment', return_value={}), \
             patch.object(m, 'native_plugins', side_effect=[[], [], listing, listing, listing]), \
             patch.object(m.time, 'sleep') as sleep, \
             patch.object(m, 'lock_prerequisites'), \
             patch.object(m, 'fixed_plugin_files') as files, \
             patch.object(m, 'plugin_status') as status:
            m.onboard()  # The shell lists the new link only after a rescan.
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual(os.readlink(link), str(m.PACKAGED_PLUGIN))
            self.assertEqual(ran, [['/usr/bin/omarchy', 'plugin', 'enable', '9spokes.himmelblau-lock']])
            status.assert_called_once_with()
            # Run again: the link stays, and an enabled plugin isn't enabled again.
            m.native_plugins.side_effect = None; m.native_plugins.return_value = listing
            listing[0]['enabled'] = True; ran.clear()
            m.onboard()
            self.assertEqual(ran, [])
            # A disabled checkout in its place is neither replaced nor enabled.
            link.unlink(); link.mkdir()
            listing[0]['enabled'] = False
            m.native_plugins.side_effect = None; m.native_plugins.return_value = listing
            files.side_effect = m.Error('must be a link to')
            with self.assertRaisesRegex(m.Error, 'must be a link to'):
                m.onboard()
            self.assertEqual(ran, [])
            self.assertTrue(link.is_dir() and not link.is_symlink())
        self.assertIn('Log out and sign back in as alice@example.com', self.output.getvalue())

    def test_onboard_asks_with_gum_and_only_yes_confirms(self):
        ran = self.onboard_run([])  # input() would raise StopIteration.
        m.GUM.write_text(''); asked = []
        codes = iter([0, 0, 0, 0])
        def answer(argv, **options):
            asked.append((argv, options['env']))
            return SimpleNamespace(returncode=next(codes), stdout='alice@example.com\n')
        with patch.object(m.subprocess, 'run', answer), \
             patch.dict(os.environ, {'GUM_CONFIRM_PROMPT_FOREGROUND': '#fff', 'LD_PRELOAD': '/evil'}):
            m.onboard()
            self.assertEqual(len(ran), 4)
            self.assertEqual([argv[:2] for argv, _ in asked],
                             [[str(m.GUM), 'input']] + [[str(m.GUM), 'confirm']] * 3)
            self.assertTrue(all('--default=false' in argv for argv, _ in asked[1:]))
            self.assertEqual(asked[0][1]['GUM_CONFIRM_PROMPT_FOREGROUND'], '#fff')
            self.assertNotIn('LD_PRELOAD', asked[0][1])
            # No at "Start?" changes nothing; leaving any prompt stops there, with 130.
            ran.clear(); codes = iter([0, 1, 1])
            m.onboard()
            self.assertEqual(ran, [])
            for sequence, steps in (([1], 0), ([130], 0), ([0, 130], 0), ([0, 0, 2], 0), ([0, 0, 0, 130], 2)):
                with self.subTest(sequence=sequence):
                    ran.clear(); codes = iter(sequence)
                    with self.assertRaises(SystemExit) as stopped: m.main(['onboard'])
                    self.assertEqual((stopped.exception.code, len(ran)), (130, steps))
        self.assertIn('Run omarchy-himmelblau onboard again', self.output.getvalue())

    def test_the_login_reminder_is_only_for_a_work_account_without_the_lock(self):
        ours = '9spokes.himmelblau-lock'
        off, on = ([{'id': ours, 'enabled': state}] for state in (False, True))
        m.RECOVERY_ACCOUNT.parent.mkdir(parents=True, exist_ok=True)
        def reminded(uid, listings):
            m.RECOVERY_ACCOUNT.write_bytes(b'alice@example.com\nalice\n%d\n' % uid)
            with patch.object(m, 'run') as run, patch.object(m.time, 'sleep'), \
                 patch.object(m.os, 'getuid', return_value=1000), \
                 patch.object(m, 'user_environment', return_value={}), \
                 patch.object(m, 'native_plugins', side_effect=listings) as plugins:
                m.onboard_notice()
            return [call.args[0] for call in run.call_args_list], plugins.call_count
        sent, _ = reminded(1000, [off] * 10)
        self.assertEqual([argv[0] for argv in sent],
                         ['/usr/bin/omarchy-notification-wait', '/usr/bin/omarchy-notification-send'])
        self.assertEqual(sent[1][sent[1].index('--exec') + 1:], [m.FLOATING_TERMINAL, m.SELF, 'onboard'])
        self.assertEqual(len(reminded(1000, [[]] * 10)[0]), 2)  # Not linked yet.
        self.assertEqual(reminded(1000, [m.Error('starting'), off, on]), (sent[:1], 3))
        self.assertEqual(reminded(1000, [m.Error('no shell')] * 10), (sent[:1], 10))
        self.assertEqual(reminded(1000, [off] * 9 + [m.Error('restarting')]), (sent, 10))
        self.assertEqual(reminded(123456, []), ([], 0))
        m.RECOVERY_ACCOUNT.unlink()
        with patch.object(m, 'run') as run:
            m.onboard_notice()
        run.assert_not_called()

    def test_desktop_entries_run_the_installed_companion(self):
        launcher, reminder = ((ROOT / 'assets' / name).read_text() for name in
                              ('onboard.desktop', 'onboard-notice.desktop'))
        self.assertIn(f'\nExec={m.FLOATING_TERMINAL} {m.SELF} onboard\n', launcher)
        self.assertIn(f'\nTryExec={m.FLOATING_TERMINAL}\n', launcher)
        self.assertIn(f'\nExec={m.SELF} onboard-notice\n', reminder)

    def test_onboard_and_prepare_refuse_the_wrong_privilege(self):
        with patch.object(m.os, 'geteuid', return_value=0), patch.object(m, 'onboard_system') as action:
            with self.assertRaisesRegex(m.Error, 'not root'):
                m.main(['onboard'])
            with self.assertRaisesRegex(m.Error, 'not root'):
                m.main(['onboard-notice'])
            action.assert_not_called()
        with patch.object(m.os, 'geteuid', return_value=1000), patch.object(m, 'prepare') as action:
            with self.assertRaisesRegex(m.Error, 'as root'):
                m.main(['prepare', '--domain', 'example.com', '--user', 'alice@example.com'])
            action.assert_not_called()

    def test_setup_preserves_unrelated_settings_and_rollback(self):
        self.setup()
        self.assertIn(b'connection_timeout = 17', m.CONFIG.read_bytes())
        self.assertIn(b'[example.com]\ncustom = untouched', m.CONFIG.read_bytes())
        self.assertEqual(m.LOCK.read_bytes(), self.before[m.LOCK])  # packaged QML untouched
        self.assertEqual(m.STOCK_PAM.read_bytes(), self.before[m.STOCK_PAM])
        self.assertIn(b'pam_himmelblau.so', m.PAM.read_bytes())
        self.assertIn(b'"omarchy-himmelblau-lock-password"', (ROOT / 'plugin/Service.qml').read_bytes())
        self.assertEqual(m.STATE.stat().st_mode & 0o777, 0o600)
        self.assertEqual(m.STATE.parent.stat().st_mode & 0o777, 0o700)
        self.assertFalse(m.SUDOERS.exists())
        state_before = m.STATE.read_bytes()
        self.setup()
        self.assertEqual(m.STATE.read_bytes(), state_before)
        m.rollback()
        for path, before in self.before.items():
            self.assertEqual(path.read_bytes(), before)
        self.assertFalse(m.PAM.exists())

    def assert_setup_wrote_nothing(self):
        self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
        self.assertEqual(m.CONFIG.read_bytes(), self.before[m.CONFIG])
        self.assertFalse(m.journal_path().exists())

    def test_setup_points_greetd_at_its_own_configuration_whatever_config_toml_says(self):
        omarchy = m.GREETD_CONFIG.parent / 'config.toml'
        self.setup()  # Omarchy's autologin is on (setUp): no refusal.
        self.assertEqual(omarchy.read_text(), GREETD_AUTOLOGIN)  # Never written.
        self.assertEqual(m.GREETD_CONFIG.read_bytes(), m.GREETD_CONFIG_CONTENT)
        self.assertEqual(m.GREETD_DROPIN.read_bytes(), m.GREETD_DROPIN_CONTENT)
        config = tomllib.loads(m.GREETD_CONFIG_CONTENT.decode())
        self.assertNotIn('initial_session', config)
        self.assertEqual(config['default_session'],
                         {'command': '/usr/lib/omarchy-himmelblau/login/greeter --ask-user', 'user': 'greeter'})
        # Everything else as Omarchy's own: the same VT, PAM service and greeter account.
        stock = tomllib.loads(GREETD_AUTOLOGIN)
        self.assertEqual({key: stock[key] for key in ('terminal', 'general')},
                         {key: config[key] for key in ('terminal', 'general')})
        self.assertEqual(stock['default_session']['user'], 'greeter')
        self.assertIn('[Service]\nExecStart=\nExecStart=/usr/bin/greetd --config /etc/greetd/omarchy-himmelblau.toml\n',
                      m.GREETD_DROPIN_CONTENT.decode())
        for path in (m.GREETD_CONFIG, m.GREETD_DROPIN):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
        self.assertEqual(self.reloads, 1)
        self.assertIn('nobody is signed in at boot', self.output.getvalue())
        m.doctor()
        m.rollback()
        self.assertFalse(m.GREETD_CONFIG.exists()); self.assertFalse(m.GREETD_DROPIN.exists())
        self.assertEqual(self.greetd_exec, GREETD_STOCK)
        self.assertEqual(self.reloads, 2)
        self.assertEqual(omarchy.read_text(), GREETD_AUTOLOGIN)

    def test_setup_refuses_unmanaged_or_unsafe_greetd_files(self):
        m.GREETD_DROPIN.write_bytes(m.GREETD_DROPIN_CONTENT)
        with self.assertRaisesRegex(m.Error, '90-omarchy-himmelblau.conf exists but is not managed'):
            self.setup()
        m.GREETD_DROPIN.unlink()
        self.assert_setup_wrote_nothing()
        m.GREETD_CONFIG.symlink_to(self.base / 'elsewhere.toml')
        with self.assertRaisesRegex(m.Error, 'Symlink refused: .*omarchy-himmelblau.toml'):
            self.setup()
        m.GREETD_CONFIG.unlink()
        m.GREETD_DROPIN.parent.chmod(0o775)
        with self.assertRaisesRegex(m.Error, 'greetd.service.d must be a directory owned by root, writable only by root'):
            self.setup()
        m.GREETD_DROPIN.parent.chmod(0o755)
        self.assert_setup_wrote_nothing()
        self.setup(); m.doctor()

    def test_doctor_fails_when_greetd_does_not_read_the_companion_configuration(self):
        self.setup(); m.doctor()
        for exec_start in (GREETD_STOCK,  # Another drop-in or an edited unit wins.
                           GREETD_OURS.replace('omarchy-himmelblau.toml', 'other.toml'),
                           GREETD_OURS + ' ; ' + GREETD_STOCK):  # Two ExecStart lines.
            self.greetd_exec = exec_start
            with self.assertRaisesRegex(m.Error, r"greetd does not read .*omarchy-himmelblau.toml, so Omarchy's "
                                        r'own login screen and config.toml, autologin included, are in effect'):
                m.doctor()
        self.greetd_exec = GREETD_OURS
        m.doctor()

    def test_doctor_fails_on_edited_greetd_files_and_repair_restores_deleted_ones(self):
        self.setup()
        m.GREETD_CONFIG.write_bytes(m.GREETD_CONFIG_CONTENT + b'\n[initial_session]\ncommand = "x"\nuser = "omarchy"\n')
        with self.assertRaisesRegex(m.Error, 'Managed file drift: .*omarchy-himmelblau.toml'): m.doctor()
        with self.assertRaisesRegex(m.Error, 'Repair refuses unsupported managed drift: .*omarchy-himmelblau.toml'):
            m.repair()
        m.GREETD_CONFIG.unlink(); m.GREETD_DROPIN.unlink()
        reloads = self.reloads
        m.repair()
        self.assertEqual(m.GREETD_CONFIG.read_bytes(), m.GREETD_CONFIG_CONTENT)
        self.assertEqual(m.GREETD_DROPIN.read_bytes(), m.GREETD_DROPIN_CONTENT)
        self.assertEqual(self.reloads, reloads + 1)
        m.doctor()

    def test_doctor_warns_about_a_running_greetd_and_a_changed_omarchy_login_screen(self):
        self.setup()
        cmdline = self.base / 'proc/4242/cmdline'
        cmdline.parent.mkdir(parents=True)
        cmdline.write_bytes(b'greetd\0')
        native_read = m.read
        def read(path):
            return native_read(cmdline) if Path(path) == Path('/proc/4242/cmdline') else native_read(path)
        with patch.object(m, 'read', side_effect=read):
            self.greetd_pid = 4242
            m.doctor()
            self.assertIn('Warning: The running greetd started without the companion', self.output.getvalue())
            cmdline.write_bytes(b'/usr/bin/greetd\0--config\0/etc/greetd/omarchy-himmelblau.toml\0')
            self.output.seek(0); self.output.truncate(0)
            m.doctor()
            self.assertNotIn('Warning', self.output.getvalue())
        splash = self.base / 'splash'
        shutil.copytree(ROOT / 'tests/fixtures/splash', splash)
        (splash / 'ui/Password.qml').write_text('changed\n')
        (splash / 'greeter').unlink()
        self.output.seek(0); self.output.truncate(0)
        with patch.object(m, 'SPLASH', splash):
            m.doctor()  # A warning, not a failure: the launcher falls back to Omarchy's greeter.
        self.assertIn("Warning: Omarchy's login screen changed since the companion's copy was made "
                      "(greeter, ui/Password.qml), so the login screen is Omarchy's own for alice@example.com: "
                      'PIN sign-in only', self.output.getvalue())
        self.assertIn('Managed root files and upstream sources match.', self.output.getvalue())

    def test_setup_and_doctor_need_the_packaged_login_screen(self):
        login = self.base / 'login'
        shutil.copytree(ROOT / 'login', login)
        (login / 'upstream.sha256').write_text('')
        with patch.object(m, 'LOGIN', login):
            with self.assertRaisesRegex(m.Error, 'Missing .*upstream.sha256: reinstall omarchy-himmelblau'):
                self.setup()
            self.assert_setup_wrote_nothing()
            (login / 'upstream.sha256').write_text('not a hash  greeter\n')
            with self.assertRaisesRegex(m.Error, 'Unreadable .*upstream.sha256'): self.setup()
            shutil.copyfile(ROOT / 'login/upstream.sha256', login / 'upstream.sha256')
            (login / 'greeter').chmod(0o644)
            with self.assertRaisesRegex(m.Error, 'login is incomplete: reinstall omarchy-himmelblau'): self.setup()
            (login / 'greeter').chmod(0o755)
            self.setup()
            (login / 'greeter').unlink()
            with self.assertRaisesRegex(m.Error, 'login is incomplete'): m.doctor()

    def test_login_screen_copy_is_generated_from_pinned_omarchy_files(self):
        result = subprocess.run(['python3', str(ROOT / 'login/generate.py'), '--check'],
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        digests = {name: m.digest((ROOT / 'login' / name).read_bytes())
                   for name in ('ui/greeter.qml', 'ui/Splash.qml')}
        # Omarchy's pam-conversation branch as lab A ran it, and in greeter.qml an error PAM
        # shows expires the password typed beforehand, then the last user's name prefilled
        # (assets/login-last-user.patch; tests/greeter-conversation.mjs).
        self.assertEqual(digests, {
            'ui/greeter.qml': '54bd7553239119f8ef70670a378971dddce40e64dd567a9188f702c06d0a0b30',
            'ui/Splash.qml': '74e1e147495c9da2053380de446b0138c6c9562206e3577792d33d45dd237908'})
        pins = dict(reversed(line.split('  ')) for line in (ROOT / 'login/upstream.sha256').read_text().splitlines())
        self.assertEqual(sorted(pins), ['greeter', 'greeter.lua', *sorted(
            f'ui/{name}.qml' for name in ('Eye', 'Keyboard', 'Layouts', 'Lock', 'Logo', 'Password', 'Splash',
                                          'SplashColors', 'greeter', 'shell'))])
        self.assertEqual(pins['greeter'], '757cc9cf9638491e10bff13a2b578fb920886bdbe6b245f1a78f35d62c5aa82d')
        self.assertEqual(pins['ui/greeter.qml'], '7efbf6ad3e183836bee11bfff9a4af5e27350fe0e1422688039e5683ae18092d')
        launcher = (ROOT / 'login/greeter').read_text()
        self.assertIn('exec systemd-cat --identifier=omarchy-greeter Hyprland --config '
                      '/usr/lib/omarchy-himmelblau/login/greeter.lua\n', launcher)
        self.assertIn('sha256sum --quiet --check /usr/lib/omarchy-himmelblau/login/upstream.sha256', launcher)
        self.assertIn('exec /usr/share/omarchy/default/splash/greeter "$user"', launcher)
        self.assertIn('quickshell --path /usr/lib/omarchy-himmelblau/login/ui/greeter.qml',
                      (ROOT / 'login/greeter.lua').read_text())

    def test_setup_refuses_nsswitch_without_himmelblau(self):
        m.NSSWITCH.write_text(NSSWITCH_OMARCHY)
        with self.assertRaisesRegex(m.Error, r'nsswitch.conf has no himmelblau source for passwd, group, shadow, '
                                    r'so Entra accounts cannot sign in\. An omarchy-settings install or upgrade'):
            self.setup()
        self.assert_setup_wrote_nothing()
        m.NSSWITCH.write_text(NSSWITCH_HIMMELBLAU.replace('shadow: files systemd himmelblau', 'shadow: files systemd'))
        with self.assertRaisesRegex(m.Error, 'no himmelblau source for shadow,'): self.setup()
        m.NSSWITCH.write_text(NSSWITCH_HIMMELBLAU.replace('passwd: files systemd himmelblau',
                                                          'passwd: files systemd # himmelblau'))
        with self.assertRaisesRegex(m.Error, 'no himmelblau source for passwd,'): self.setup()
        m.NSSWITCH.write_text(NSSWITCH_HIMMELBLAU)
        self.setup(); m.doctor()

    def test_setup_refuses_and_doctor_reports_himmelblau_daemons_not_enabled(self):
        self.services = 'disabled\nenabled\n'
        with self.assertRaisesRegex(m.Error, r'^himmelblaud.service is disabled, so Entra accounts cannot '
                                    r'sign in after a reboot\. Enable them with: sudo systemctl enable --now '
                                    r'himmelblaud himmelblaud-tasks$'):
            self.setup()
        self.assert_setup_wrote_nothing()
        self.services = 'enabled\nenabled\n'
        self.setup(); m.doctor()
        for states, message in [('enabled\nmasked\n', 'himmelblaud-tasks.service is masked,'),
                                ('static\nnot-found\n', 'himmelblaud.service is static, himmelblaud-tasks.service is not-found,'),
                                ('', 'Could not ask systemd'), ('enabled\n', 'Could not ask systemd')]:
            self.services = states
            with self.assertRaisesRegex(m.Error, message): m.doctor()
        self.services = 'enabled\nenabled\n'
        m.doctor()

    def test_doctor_names_an_nsswitch_reset_alongside_the_identity_failure(self):
        self.setup()
        m.NSSWITCH.write_text(NSSWITCH_OMARCHY)  # omarchy-settings upgrade
        with patch.object(m.pwd, 'getpwnam', side_effect=KeyError('alice@example.com')):
            with self.assertRaises(m.Error) as raised: m.doctor()
        issues = str(raised.exception).split('\n')
        self.assertTrue(issues[0].startswith(f'{m.NSSWITCH} has no himmelblau source'), issues)
        self.assertIn('does not resolve through NSS', str(raised.exception))
        m.NSSWITCH.write_text(NSSWITCH_HIMMELBLAU)
        m.doctor()

    def restore(self):
        before = m.sys.stdout.getvalue()
        m.main(['restore-nss'])  # Never raises.
        return m.sys.stdout.getvalue()[len(before):]

    def test_restore_nss_puts_back_what_an_omarchy_settings_upgrade_drops(self):
        m.NSSWITCH.parent.mkdir(parents=True, exist_ok=True)
        m.NSSWITCH.write_text(NSSWITCH_OMARCHY)
        m.NSSWITCH.chmod(0o644)
        with patch.object(m.os, 'geteuid', return_value=0):
            self.assertEqual(self.restore(), '')  # No himmelblau package: left alone.
            self.assertEqual(m.NSSWITCH.read_text(), NSSWITCH_OMARCHY)
            m.NSS_MODULE.parent.mkdir(parents=True, exist_ok=True)
            m.NSS_MODULE.write_bytes(b'')
            self.assertIn('put himmelblau back', self.restore())
            self.assertEqual(m.NSSWITCH.read_text(), NSSWITCH_HIMMELBLAU)
            self.assertEqual(m.nss_issues(), [])
            self.assertEqual(stat.S_IMODE(m.NSSWITCH.stat().st_mode), 0o644)
            self.assertEqual(self.restore(), '')  # Already there: untouched.
            # One line missing it, with a comment: only that line changes, comment kept.
            m.NSSWITCH.write_text(NSSWITCH_HIMMELBLAU.replace('shadow: files systemd himmelblau',
                                                              'shadow: files systemd # local'))
            self.restore()
            self.assertIn('shadow: files systemd himmelblau # local\n', m.NSSWITCH.read_text())
            self.assertEqual(m.nss_issues(), [])
            m.NSSWITCH.unlink()
            self.assertIn('is missing', self.restore())
            m.NSSWITCH.symlink_to(self.base / 'elsewhere')
            self.assertIn('could not restore', self.restore())
        with patch.object(m.os, 'geteuid', return_value=1000):
            with self.assertRaisesRegex(m.Error, 'Run this command as root'): m.main(['restore-nss'])

    def missing_pam_root(self):
        self.setup()
        m.PAM.unlink()
        return m.STATE.read_bytes()

    def test_repair_refuses_content_and_permission_drift_before_writes(self):
        old = self.missing_pam_root()
        managed = m.PIN_PAM
        original = managed.read_bytes()
        for data, mode in [(original + b'# drift\n', 0o644), (original, 0o600)]:
            with self.subTest(mode=mode):
                managed.write_bytes(data)
                managed.chmod(mode)
                with self.assertRaises(m.Error):
                    m.repair()
                self.assertEqual(m.STATE.read_bytes(), old)
                self.assertFalse(m.PAM.exists())
                self.assertFalse(m.journal_path().exists())

    def test_repair_rolls_back_files_and_state_on_write_failure(self):
        old = self.missing_pam_root()
        atomic = m.atomic
        for failed_path in (m.PAM, m.STATE):
            with self.subTest(path=failed_path):
                failed = False
                def injected(path, data, mode, *owner):
                    nonlocal failed
                    if path == failed_path and not failed:
                        failed = True
                        raise OSError('synthetic repair failure')
                    return atomic(path, data, mode, *owner)
                with patch.object(m, 'atomic', injected):
                    with self.assertRaisesRegex(m.Error, 'Repair failed and was undone'):
                        m.repair()
                self.assertFalse(m.PAM.exists())
                self.assertEqual(m.STATE.read_bytes(), old)
                self.assertFalse(m.journal_path().exists())

    def test_repair_failed_rollback_retains_recoverable_journal(self):
        old = self.missing_pam_root()
        atomic = m.atomic
        def injected(path, data, mode, *owner):
            if path == m.STATE:
                raise OSError('state write and restore failure')
            return atomic(path, data, mode, *owner)
        with patch.object(m, 'atomic', injected):
            with self.assertRaisesRegex(m.Error, 'could not be undone; run recover'):
                m.repair()
        journal = json.loads(m.journal_path().read_text())
        self.assertEqual(m.base64.b64decode(journal['state_before']), old)
        self.assertEqual(journal['files'], [{'path': str(m.PAM), 'before': None, 'after': {
            'sha256': m.digest(m.patch_source('lock-pam', self.before[m.STOCK_PAM])),
            'mode': 0o644, 'uid': os.geteuid(), 'gid': os.getegid()}}])
        with self.assertRaisesRegex(m.Error, 'run recover'):
            m.repair()
        m.recover()
        self.assertEqual(m.STATE.read_bytes(), old); self.assertFalse(m.PAM.exists())

    def test_repair_restores_deleted_recovery_account_and_pin_service(self):
        self.setup()
        recovery = m.RECOVERY_ACCOUNT.read_bytes()
        m.RECOVERY_ACCOUNT.unlink()
        m.PIN_PAM.unlink()
        with self.assertRaises(m.Error):
            m.doctor()
        m.repair()
        self.assertEqual(m.RECOVERY_ACCOUNT.read_bytes(), recovery)
        self.assertEqual(m.PIN_PAM.read_bytes(), m.PIN_PAM_CONTENT)
        m.doctor()

    def test_conflicting_config_prevents_all_changes(self):
        for setting in ['domain = other.example', 'pam_allow_groups = other@example.com',
                        'apply_policy = true', 'use_etc_skel = false']:
            with self.subTest(setting=setting):
                m.CONFIG.write_text('[global]\n' + setting + '\n')
                with self.assertRaises(m.Error): self.setup()
                self.assertFalse(m.PAM.exists())
                self.assertFalse(m.STATE.exists())

    def test_source_drift_and_symlinks_refused_before_changes(self):
        m.LOCK.write_bytes(self.before[m.LOCK] + b'// unexpected\n')
        with self.assertRaises(m.Error): self.setup()
        self.assertFalse(m.PAM.exists())
        m.LOCK.write_bytes(self.before[m.LOCK])
        m.CONFIG.unlink(); m.CONFIG.symlink_to(self.base / 'other')
        with self.assertRaises(m.Error): self.setup()
        self.assertFalse(m.STATE.exists())

    def test_parent_symlink_and_state_mode_refused(self):
        m.CONFIG.unlink(); m.CONFIG.parent.rmdir()
        elsewhere = self.base / 'elsewhere'; elsewhere.mkdir()
        m.CONFIG.parent.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(m.Error): self.setup()
        m.CONFIG.parent.unlink();m.CONFIG.parent.mkdir();m.CONFIG.write_bytes(self.before[m.CONFIG])
        m.STATE.parent.mkdir(exist_ok=True); m.STATE.parent.chmod(0o755)
        with self.assertRaisesRegex(m.Error, 'State directory must be'): self.setup()
        self.assertFalse(m.PAM.exists())

    def test_transaction_failure_restores_touched_files(self):
        original = m.atomic
        failed = False
        def injected(path, data, mode, *owner):
            nonlocal failed
            if path == m.CONFIG and not failed:
                failed = True
                raise OSError('synthetic write failure')
            return original(path, data, mode, *owner)
        with patch.object(m, 'atomic', injected):
            with self.assertRaises(m.Error): self.setup()
        for path, before in self.before.items(): self.assertEqual(path.read_bytes(), before)
        self.assertFalse(m.STATE.exists())

    def test_rollback_refuses_drift_before_restoring_anything(self):
        self.setup()
        pam = m.PAM.read_bytes()
        m.CONFIG.write_bytes(m.CONFIG.read_bytes() + b'# operator edit\n')
        with self.assertRaises(m.Error): m.rollback()
        self.assertEqual(m.PAM.read_bytes(), pam)
        self.assertTrue(m.STATE.exists())

    def test_patched_stock_pam_rejected_before_changes(self):
        patched = m.patch_source('lock-pam', self.before[m.STOCK_PAM])
        m.STOCK_PAM.write_bytes(patched)
        with self.assertRaisesRegex(m.Error, 'pristine'):self.setup()
        self.assertFalse(m.STATE.exists())
        self.assertFalse(m.PAM.exists())
        self.assertEqual(m.STOCK_PAM.read_bytes(), patched)

    def test_repair_known_regenerated_pam_only(self):
        self.setup()
        expected = m.PAM.read_bytes()
        m.PAM.write_bytes(self.before[m.STOCK_PAM])
        with self.assertRaises(m.Error): m.doctor()
        m.repair()
        self.assertEqual(m.PAM.read_bytes(), expected)
        m.PAM.unlink(); m.repair()
        self.assertEqual(m.PAM.read_bytes(), expected)
        m.PAM.write_bytes(self.before[m.STOCK_PAM])
        m.CONFIG.write_bytes(m.CONFIG.read_bytes() + b'# operator edit\n')
        with self.assertRaises(m.Error): m.repair()
        self.assertEqual(m.PAM.read_bytes(), self.before[m.STOCK_PAM])

    def test_admin_opt_in_resolves_actual_nss_uid_and_refuses_local_collision(self):
        account = SimpleNamespace(pw_uid=123456, pw_name='alice')
        with patch.object(m.pwd, 'getpwnam', return_value=account):
            self.assertEqual(m.administrator('alice@example.com')['uid'], 123456)
            m.LOCAL_PASSWD.write_text('alice:x:2000:2000::/home/alice:/bin/bash\n')
            with self.assertRaises(m.Error): m.administrator('alice@example.com')
            m.LOCAL_PASSWD.write_text('local:x:123456:2000::/home/local:/bin/bash\n')
            with self.assertRaises(m.Error): m.administrator('alice@example.com')
        with patch.object(m.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=0, pw_name='root')):
            with self.assertRaises(m.Error): m.administrator('alice@example.com')

    def test_admin_option_only_grants_verified_uid(self):
        run = subprocess.run
        def command(argv, **kw):
            if argv[0] == '/usr/bin/visudo': return SimpleNamespace(returncode=0)
            return run(argv, **kw)
        with patch.object(m, 'administrator', return_value={'requested_upn':'alice@example.com', 'canonical_name':'alice', 'uid':123456}), patch.object(m.subprocess, 'run', command):
            self.setup(admin=True)
        self.assertIn(b'"alice" ALL=(ALL:ALL) ALL', m.SUDOERS.read_bytes())
        self.assertNotIn(b'NOPASSWD', m.SUDOERS.read_bytes())
        self.assertEqual(m.SUDOERS.stat().st_mode & 0o777, 0o440)

    def test_legitimate_nss_home_alias_and_descendant_symlink(self):
        home = self.base / 'actual-home'; home.mkdir()
        alias = self.base / 'upn-home'; alias.symlink_to(home, target_is_directory=True)
        account = SimpleNamespace(pw_name='alice', pw_dir=str(alias))
        with patch.object(m.pwd, 'getpwuid', return_value=account):
            self.assertEqual(m.canonical_user(), (account, home))
            clone = home / '.config/omarchy/plugins/9spokes.himmelblau-lock'
            self.assertEqual(m.user_environment()['HOME'], str(home))
            self.assertEqual(m.user_environment()['USER'], 'alice')
            elsewhere = self.base / 'elsewhere'; elsewhere.mkdir()
            (home / '.config').symlink_to(elsewhere, target_is_directory=True)
            with self.assertRaises(m.Error):m.read(clone / 'Service.qml')

    def test_other_section_allowlist_and_dropins_are_rejected(self):
        m.CONFIG.write_text('[global]\n[example.com]\npam_allow_groups = bob@example.com\n')
        with self.assertRaises(m.Error): self.setup()
        self.assertFalse(m.PAM.exists())
        m.CONFIG.write_bytes(self.before[m.CONFIG])
        directory = Path(str(m.CONFIG_LAYERS[0]) + '.d'); directory.mkdir(parents=True)
        (directory / '50-policy.conf').write_text('[global]\napply_policy = true\n')
        with self.assertRaises(m.Error): self.setup()
        self.assertFalse(m.STATE.exists())

    def test_unchanged_adopted_configuration_must_retain_allowlist(self):
        m.CONFIG.write_bytes(m.managed_config(m.CONFIG.read_bytes(), 'example.com', 'alice@example.com'))
        self.setup()
        state = json.loads(m.STATE.read_text())
        self.assertNotIn(str(m.CONFIG), [entry['path'] for entry in state['files']])
        lines = [line for line in m.CONFIG.read_text().splitlines(keepends=True) if not line.startswith('pam_allow_groups')]
        m.CONFIG.write_text(''.join(lines))
        with self.assertRaises(m.Error):m.doctor()
        with self.assertRaises(m.Error):m.repair()

    def test_systemd_dynamicuser_cache_alias_is_read_only_and_verified(self):
        cache = self.base / 'var/cache'; cache.mkdir(parents=True)
        private = cache / 'private'; private.mkdir(mode=0o700)
        target = private / 'himmelblaud'; target.mkdir(mode=0o755)
        config = target / 'himmelblau.conf'; config.write_text('[example.com]\nserver_option = retained\n')
        alias = cache / 'himmelblaud'; alias.symlink_to('private/himmelblaud', target_is_directory=True)
        original_lstat = Path.lstat
        def metadata(path, *args, **kwargs):
            result = original_lstat(path, *args, **kwargs)
            if path == alias:
                return SimpleNamespace(st_uid=0, st_gid=0, st_mode=result.st_mode)
            if path == private:
                return SimpleNamespace(st_uid=0, st_gid=0, st_mode=result.st_mode)
            if path == target:
                return SimpleNamespace(st_uid=target_owner, st_gid=target_owner, st_mode=result.st_mode)
            return result
        # Ordinary CI cannot chown root/nobody; mock only the exact root-owned
        # systemd storage metadata, while exercising real symlinks and contents.
        with patch.multiple(m, CACHE_ALIAS=alias, CACHE_TARGET=target, SERVER_CONFIG=alias / 'himmelblau.conf'), patch.object(Path, 'lstat', metadata):
            for target_owner in (0, 65534):
                self.assertEqual(m.read_generated_config(), config.read_bytes())
            config.write_text('[global]\napply_policy = true\n')
            with self.assertRaises(m.Error):m.configuration_scope('example.com', 'alice@example.com')
            config.write_text('[example.com]\nserver_option = retained\n')
            target_owner = 1234
            with self.assertRaises(m.Error):m.read_generated_config()
            target_owner = 65534
            target.chmod(0o777)
            with self.assertRaises(m.Error):m.read_generated_config()
            target.chmod(0o755)
            private.chmod(0o755)
            with self.assertRaises(m.Error):m.read_generated_config()
            private.chmod(0o700)
            alias.unlink(); alias.symlink_to('../untrusted')
            with self.assertRaises(m.Error):m.read_generated_config()
            alias.unlink(); alias.symlink_to('private/himmelblaud', target_is_directory=True)
            # The general write/read path guard remains strict for this alias.
            with self.assertRaises(m.Error):m.safe(alias / 'himmelblau.conf')
            with self.assertRaises(m.Error):m.atomic(alias / 'new-file', b'data', 0o600)
            config.unlink(); config.symlink_to(target / 'unexpected-config')
            with self.assertRaises(m.Error):m.read_generated_config()
        self.assertFalse((target / 'new-file').exists())

    def test_fresh_main_config_is_public_and_protected_config_is_refused(self):
        m.CONFIG.parent.chmod(0o700)
        with self.assertRaisesRegex(m.Error, 'directory'):self.setup()
        self.assertEqual(m.CONFIG.parent.stat().st_mode & 0o777, 0o700)
        self.assertFalse(m.STATE.exists())
        m.CONFIG.parent.chmod(0o755)
        m.CONFIG.chmod(0o600)
        before = m.CONFIG.read_bytes()
        with self.assertRaisesRegex(m.Error, 'root-owned 0644'):self.setup()
        self.assertEqual(m.CONFIG.read_bytes(), before)
        self.assertEqual(m.CONFIG.stat().st_mode & 0o777, 0o600)
        self.assertFalse(m.PAM.exists())
        self.assertFalse(m.STATE.exists())
        m.CONFIG.unlink()
        previous = os.umask(0o077)
        try:
            self.setup()
        finally:
            os.umask(previous)
        self.assertEqual(m.CONFIG.stat().st_mode & 0o777, 0o644)
        self.assertEqual(m.CONFIG.parent.stat().st_mode & 0o777, 0o755)
        self.assertEqual(m.STATE.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(m.STATE.stat().st_mode & 0o777, 0o600)
        m.doctor()

    def test_lock_source_preflight_precedes_every_root_write(self):
        sources = [m.LOCK.parent / name for name in m.manifest('fixed-plugin')['upstream']]
        self.assertEqual(len(sources), 5)
        def refuses(action):
            for path in sources:
                original = path.read_bytes()
                with self.subTest(path.name), patch.object(m, 'transact', side_effect=AssertionError('wrote')):
                    path.write_bytes(original + b'\n')
                    with self.assertRaisesRegex(m.Error, f'Unsupported current source: {path}'): action()
                path.write_bytes(original)
        refuses(self.setup)
        self.setup()
        m.PIN_PAM.unlink()
        before = m.STATE.read_bytes()
        refuses(m.repair)
        self.assertEqual(m.STATE.read_bytes(), before); self.assertFalse(m.PIN_PAM.exists())

    def test_malformed_state_exits_with_one_line_error(self):
        self.setup()
        state = m.load_state()
        cases = [b'not json', b'[]', json.dumps({**state, 'files': [{}]}).encode(),
                 json.dumps({**state, 'admin': 'no'}).encode(),
                 json.dumps({**state, 'schema': '1'}).encode()]
        for data in cases:
            with self.subTest(data=data[:30]), patch.object(m, 'root_required'):
                m.STATE.write_bytes(data)
                with self.assertRaises(SystemExit) as exit:
                    m.cli(['repair'])
                self.assertRegex(exit.exception.code, f'^Invalid (JSON|state file): {m.STATE}$')

    def test_malformed_patch_manifest_exits_with_one_line_error(self):
        assets = self.base / 'assets'
        assets.mkdir()
        m.PAM.write_bytes(b'synthetic')
        for data in ('not json', '[]', '{"lock-pam": {"before": 1}}'):
            with self.subTest(data=data), patch.object(m, 'ASSETS', assets):
                (assets / 'patches.json').write_text(data)
                m._MANIFESTS.clear()
                with self.assertRaises(SystemExit) as exit:
                    m.cli(['plugin-status'])
                self.assertTrue(exit.exception.code.startswith(f'Invalid {assets}/patches.json'))
        m._MANIFESTS.clear()

    def test_identity_validation(self):
        self.assertEqual(m.identity('EXAMPLE.COM', 'Alice@EXAMPLE.COM'), ('example.com', 'alice@example.com'))
        for domain, upn in [('example.com','alice@other.com'), ('x;echo','a@x;echo'), ('example.com','a\n@EXAMPLE.COM')]:
            with self.assertRaises(m.Error):m.identity(domain, upn)


    # pambase system-auth / system-login management

    def pristine(self, name):
        return (PAM_STACK / 'pristine' / name).read_bytes()

    def aad_tool(self, name):
        return (PAM_STACK / 'aad-tool' / name).read_bytes()

    def omarchy(self, aad_tool=False):
        """system-auth after Omarchy's install-time lockout tuning (captured with its sed),
        optionally followed by aad-tool configure-pam 4.0.8."""
        return (PAM_STACK / ('omarchy-aad-tool' if aad_tool else 'omarchy') / 'system-auth').read_bytes()

    def baselines(self):
        """Each supported starting layout: (label, kind, system-auth, system-login, baseline)."""
        return [('pambase', 'pambase', self.pristine('system-auth'), self.pristine('system-login'),
                 self.pristine('system-auth')),
                ('aad-tool on pambase', 'pambase', self.aad_tool('system-auth'),
                 self.aad_tool('system-login'), self.pristine('system-auth')),
                ('omarchy', 'omarchy', self.omarchy(), self.pristine('system-login'), self.omarchy()),
                ('aad-tool on omarchy', 'omarchy', self.omarchy(aad_tool=True),
                 self.aad_tool('system-login'), self.omarchy()),
                # aad-tool with himmelblau-idm/himmelblau#1995: system-login left pristine.
                ('fixed aad-tool on pambase', 'pambase', self.aad_tool('system-auth'),
                 self.pristine('system-login'), self.pristine('system-auth')),
                ('fixed aad-tool on omarchy', 'omarchy', self.omarchy(aad_tool=True),
                 self.pristine('system-login'), self.omarchy())]

    def fake_pambase_release(self, change=b'# pambase 2027\n', version='20270101-1', omarchy=None):
        """A supported release whose pristine system-auth has one more line between
        the patches' two hunks (none if change is empty). omarchy overrides the hash
        recorded for its Omarchy baseline."""
        assets = self.base / 'assets'
        shutil.copytree(ROOT / 'assets', assets)
        lines = self.pristine('system-auth').splitlines(keepends=True)
        auth = b''.join(lines[:23]) + change + b''.join(lines[23:])
        login = self.pristine('system-login') + b'# pambase 2027\n'
        data = json.loads((assets / 'patches.json').read_text())
        baselines, results = {}, []
        for kind, suffix, source in (('pambase', '', auth), ('omarchy', '-omarchy', m.omarchy_tuned(auth))):
            work = self.base / f'patchwork{suffix}'; work.mkdir()
            (work / 'system-auth').write_bytes(source)
            subprocess.run(['patch', '--batch', '--fuzz=0', '-p1', '-d', str(work)], check=True, capture_output=True,
                           input=(assets / f'system-auth-20260616-1{suffix}.patch').read_bytes())
            results.append((work / 'system-auth').read_bytes())
            shutil.copy(assets / f'system-auth-20260616-1{suffix}.patch', assets / f'system-auth-{version}{suffix}.patch')
            data[f'system-auth-{version}{suffix}'] = {'filename': 'system-auth', 'before': m.digest(source),
                                                      'after': m.digest(results[-1])}
            baselines[kind] = {'system-auth': m.digest(source), 'aad-tool': '0' * 64,
                               'patch': f'system-auth-{version}{suffix}'}
        self.assertEqual(results[0], results[1])
        if omarchy is not None:
            baselines['omarchy']['system-auth'] = omarchy
        data['pambase'][version] = {'system-login': m.digest(login), 'aad-tool-system-login': '0' * 64,
                                    'baselines': baselines}
        (assets / 'patches.json').write_text(json.dumps(data))
        patched = results[0]
        assets_patch = patch.object(m, 'ASSETS', assets)
        assets_patch.start(); self.addCleanup(assets_patch.stop)
        return auth, login, patched

    def upgrade_pambase(self, auth, login, version='20270101-1', keep_system_auth=False):
        """What pacman does: system-auth is ours, so the new copy lands as a .pacnew
        (unless the package's copy didn't change); an unmodified system-login is replaced."""
        if not keep_system_auth:
            pacnew = m.pacnew(m.SYSTEM_AUTH); pacnew.write_bytes(auth); pacnew.chmod(0o644)
        m.SYSTEM_LOGIN.write_bytes(login)
        self.pambase = version

    def pam_files(self):
        return {path: path.read_bytes() if path.exists() else None
                for path in (m.SYSTEM_AUTH, m.SYSTEM_LOGIN, m.pacnew(m.SYSTEM_AUTH))}

    def test_patched_pam_files_equal_the_pam_stack_golden_files(self):
        release = m.pambase_release('20260616-1')
        golden = (PAM_STACK / 'stacks/system-auth').read_bytes()
        for kind, baseline in (('pambase', self.pristine('system-auth')), ('omarchy', self.omarchy())):
            self.assertEqual(m.digest(baseline), release['baselines'][kind]['system-auth'])
            self.assertEqual(m.patched_system_auth(release, kind, baseline), golden)
        self.assertEqual(self.before[m.STOCK_PAM], self.pristine('omarchy-lock-password'))
        self.assertEqual(m.patch_source('lock-pam', self.before[m.STOCK_PAM]),
                         (PAM_STACK / 'stacks/omarchy-himmelblau-lock-password').read_bytes())

    def test_omarchy_tuning_matches_its_sed_and_leaves_our_output_alone(self):
        self.assertEqual(m.omarchy_tuned(self.pristine('system-auth')), self.omarchy())
        self.assertEqual(m.omarchy_tuned(self.omarchy()), self.omarchy())
        golden = (PAM_STACK / 'stacks/system-auth').read_bytes()
        self.assertEqual(m.omarchy_tuned(golden), golden)  # Omarchy re-running its sed changes nothing.

    def test_aad_tool_fixtures_are_their_baseline_plus_exactly_four_lines(self):
        release = m.pambase_release('20260616-1')
        cases = [(release['baselines']['pambase']['aad-tool'], self.aad_tool('system-auth'), self.pristine('system-auth')),
                 (release['baselines']['omarchy']['aad-tool'], self.omarchy(aad_tool=True), self.omarchy()),
                 (release['aad-tool-system-login'], self.aad_tool('system-login'), self.pristine('system-login'))]
        for wanted, aad, baseline in cases:
            self.assertEqual(m.digest(aad), wanted)
            self.assertEqual(m.without_aad_tool(aad), baseline)
            self.assertIsNone(m.without_aad_tool(baseline))
            self.assertIsNone(m.without_aad_tool(aad + m.AAD_TOOL_LINES[0]))

    def test_setup_patches_system_auth_and_watches_system_login(self):
        self.setup()
        self.assertEqual(m.SYSTEM_AUTH.read_bytes(), (PAM_STACK / 'stacks/system-auth').read_bytes())
        self.assertEqual(m.SYSTEM_LOGIN.read_bytes(), self.pristine('system-login'))
        state = m.load_state()
        self.assertEqual(state['pambase'], '20260616-1')
        self.assertEqual(state['watched'], [{'path': str(m.SYSTEM_LOGIN), 'pambase': '20260616-1',
                                             'sha256': m.digest(self.pristine('system-login'))}])
        entry = m.system_auth_entry(state)
        self.assertEqual((entry['restore_kind'], m.base64.b64decode(entry['restore'])),
                         ('pambase', self.pristine('system-auth')))
        m.doctor(); m.rollback()
        self.assertEqual(m.SYSTEM_AUTH.read_bytes(), self.pristine('system-auth'))
        self.assertEqual(m.SYSTEM_LOGIN.read_bytes(), self.pristine('system-login'))

    def test_setup_from_each_baseline_rolls_back_to_the_baseline_never_aad_tool(self):
        golden = (PAM_STACK / 'stacks/system-auth').read_bytes()
        for label, kind, auth, login, baseline in self.baselines():
            with self.subTest(label):
                m.SYSTEM_AUTH.write_bytes(auth); m.SYSTEM_LOGIN.write_bytes(login)
                self.setup()
                self.assertEqual(m.SYSTEM_AUTH.read_bytes(), golden)
                self.assertEqual(m.SYSTEM_LOGIN.read_bytes(), self.pristine('system-login'))
                state = m.load_state()
                self.assertNotIn(str(m.SYSTEM_LOGIN), [entry['path'] for entry in state['files']])
                entry = m.system_auth_entry(state)
                self.assertEqual((entry['restore_kind'], m.base64.b64decode(entry['restore'])), (kind, baseline))
                m.doctor(); m.rollback()
                self.assertEqual(m.SYSTEM_AUTH.read_bytes(), baseline)
                self.assertEqual(m.SYSTEM_LOGIN.read_bytes(), self.pristine('system-login'))

    def test_setup_refuses_unrecognised_pam_before_any_change(self):
        golden = (PAM_STACK / 'stacks/system-auth').read_bytes()
        cases = [
            ('aad-tool on system-login only', {m.SYSTEM_LOGIN: self.aad_tool('system-login')}, 'both'),
            ('aad-tool on system-login only', {m.SYSTEM_AUTH: self.omarchy(), m.SYSTEM_LOGIN: self.aad_tool('system-login')}, 'both'),
            ('fixed aad-tool lines moved', {m.SYSTEM_AUTH: self.pristine('system-auth') + b''.join(m.AAD_TOOL_LINES)}, 'both'),
            ('fixed aad-tool twice', {m.SYSTEM_AUTH: self.aad_tool('system-auth') + m.AAD_TOOL_LINES[3]}, 'both'),
            ('patched', {m.SYSTEM_AUTH: golden}, 'both'),
            ('edited', {m.SYSTEM_AUTH: self.pristine('system-auth') + b'# local\n'}, 'both'),
            ('edited omarchy', {m.SYSTEM_AUTH: self.omarchy() + b'# local\n'}, 'both'),
            ('half omarchy', {m.SYSTEM_AUTH: self.pristine('system-auth').replace(
                b'pam_faillock.so      authfail', b'pam_faillock.so authfail deny=10 unlock_time=120')}, 'both'),
            ('aad-tool lines on omarchy moved', {m.SYSTEM_AUTH: self.omarchy() + b''.join(m.AAD_TOOL_LINES),
                                                 m.SYSTEM_LOGIN: self.aad_tool('system-login')}, 'both'),
            ('aad-tool lines moved', {m.SYSTEM_AUTH: self.pristine('system-auth') + b''.join(m.AAD_TOOL_LINES),
                                      m.SYSTEM_LOGIN: self.aad_tool('system-login')}, 'both'),
            ('aad-tool twice', {m.SYSTEM_AUTH: self.aad_tool('system-auth') + m.AAD_TOOL_LINES[3],
                                m.SYSTEM_LOGIN: self.aad_tool('system-login')}, 'both'),
            ('pacnew', {m.pacnew(m.SYSTEM_AUTH): self.pristine('system-auth')}, 'Pending pambase'),
            ('pacnew', {m.pacnew(m.SYSTEM_LOGIN): self.pristine('system-login')}, 'Pending pambase'),
        ]
        for label, files, message in cases:
            with self.subTest(label):
                for path, data in files.items(): path.write_bytes(data)
                with self.assertRaisesRegex(m.Error, message): self.setup()
                self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
                self.assertEqual({path: path.read_bytes() for path in files}, files)
                for name, path in (('system-auth', m.SYSTEM_AUTH), ('system-login', m.SYSTEM_LOGIN)):
                    path.write_bytes(self.pristine(name))
                for path in (m.pacnew(m.SYSTEM_AUTH), m.pacnew(m.SYSTEM_LOGIN)):
                    path.unlink(missing_ok=True)
        self.pambase = '20990101-1'
        with self.assertRaisesRegex(m.Error, 'Unsupported pambase 20990101-1'): self.setup()
        self.assertFalse(m.STATE.exists())

    def test_aad_tool_hash_must_strip_back_to_the_baseline_and_pristine_login(self):
        """A recorded aad-tool hash alone is not enough: stripping its lines must land on
        the recorded baseline and pristine system-login too."""
        release = m.pambase_release('20260616-1')
        for label, auth, login in [
                ('system-auth', self.aad_tool('system-auth') + b'# extra\n', self.aad_tool('system-login')),
                ('system-auth alone', self.aad_tool('system-auth') + b'# extra\n', self.pristine('system-login')),
                ('system-login', self.aad_tool('system-auth'), self.aad_tool('system-login') + b'# extra\n')]:
            with self.subTest(label):
                lying = json.loads(json.dumps(release))
                lying['baselines']['pambase']['aad-tool'] = m.digest(auth)
                lying['aad-tool-system-login'] = m.digest(login)
                m.SYSTEM_AUTH.write_bytes(auth); m.SYSTEM_LOGIN.write_bytes(login)
                with patch.object(m, 'pambase_release', return_value=lying):
                    with self.assertRaisesRegex(m.Error, 'both'): self.setup()
                self.assertFalse(m.STATE.exists())

    def test_release_needs_both_baselines(self):
        manifest = m.manifest
        for label, change in [('no omarchy', lambda r: r['baselines'].pop('omarchy')),
                              ('extra', lambda r: r['baselines'].update(stock=r['baselines']['pambase'])),
                              ('no patch', lambda r: r['baselines']['omarchy'].pop('patch')),
                              ('no aad-tool login', lambda r: r.pop('aad-tool-system-login'))]:
            with self.subTest(label):
                data = json.loads(json.dumps(manifest('pambase'))); change(data['20260616-1'])
                with patch.object(m, 'manifest', lambda name: data if name == 'pambase' else manifest(name)):
                    with self.assertRaisesRegex(m.Error, 'Unsupported pambase 20260616-1'):
                        m.pambase_release('20260616-1')

    def test_interrupted_setup_from_aad_tool_layout_recovers_its_exact_bytes(self):
        for name, path in (('system-auth', m.SYSTEM_AUTH), ('system-login', m.SYSTEM_LOGIN)):
            path.write_bytes(self.aad_tool(name)); path.chmod(0o640)
        original = m.atomic
        def crash(path, data, mode, *owner):
            if path == m.STATE: raise KeyboardInterrupt
            return original(path, data, mode, *owner)
        with patch.object(m, 'atomic', crash):
            with self.assertRaises(KeyboardInterrupt): self.setup()
        self.assertEqual(m.SYSTEM_LOGIN.read_bytes(), self.pristine('system-login'))
        m.recover()
        for name, path in (('system-auth', m.SYSTEM_AUTH), ('system-login', m.SYSTEM_LOGIN)):
            self.assertEqual((path.read_bytes(), path.stat().st_mode & 0o777), (self.aad_tool(name), 0o640))
        self.assertFalse(m.STATE.exists())

    def test_doctor_reports_aad_tool_rerun_pacnew_and_pambase_change(self):
        self.setup()
        m.SYSTEM_LOGIN.write_bytes(self.aad_tool('system-login'))
        with self.assertRaisesRegex(m.Error, 'Watched file changed.*aad-tool'): m.doctor()
        m.SYSTEM_LOGIN.write_bytes(self.pristine('system-login'))
        m.pacnew(m.SYSTEM_AUTH).write_bytes(self.pristine('system-auth'))
        with self.assertRaisesRegex(m.Error, 'Pending pambase update'): m.doctor()
        m.pacnew(m.SYSTEM_AUTH).unlink()
        m.pacnew(m.SYSTEM_LOGIN).write_bytes(self.pristine('system-login'))
        with self.assertRaisesRegex(m.Error, 'merge it by hand'): m.doctor()
        m.pacnew(m.SYSTEM_LOGIN).unlink()
        self.pambase = '20270101-1'
        with self.assertRaisesRegex(m.Error, 'pambase 20270101-1 is installed'): m.doctor()
        self.pambase = '20260616-1'
        m.doctor()
        good = m.STATE.read_bytes()
        state = json.loads(good); m.system_auth_entry(state)['restore_kind'] = 'omarchy'
        m.STATE.write_text(json.dumps(state))
        with self.assertRaisesRegex(m.Error, 'rollback target is not its omarchy baseline'): m.doctor()
        m.STATE.write_bytes(good)

    def test_repair_repatches_the_recorded_baseline_only(self):
        for kind, own, other in (('pambase', self.pristine('system-auth'), self.omarchy()),
                                 ('omarchy', self.omarchy(), self.pristine('system-auth'))):
            with self.subTest(kind):
                self.start_from(kind)
                golden = m.SYSTEM_AUTH.read_bytes(); state = m.STATE.read_bytes()
                m.SYSTEM_AUTH.write_bytes(own)
                with self.assertRaisesRegex(m.Error, 'drift'): m.doctor()
                m.repair()
                self.assertEqual(m.SYSTEM_AUTH.read_bytes(), golden); self.assertEqual(m.STATE.read_bytes(), state)
                m.SYSTEM_AUTH.write_bytes(other)
                with self.assertRaisesRegex(m.Error, 'unsupported managed drift'): m.repair()
                self.assertEqual(m.SYSTEM_AUTH.read_bytes(), other); self.assertEqual(m.STATE.read_bytes(), state)
                m.SYSTEM_AUTH.write_bytes(golden)
                m.rollback()

    def test_repair_refuses_other_system_pam_drift(self):
        self.setup()
        golden = m.SYSTEM_AUTH.read_bytes(); state = m.STATE.read_bytes()
        for label, path, data in [('aad-tool on ours', m.SYSTEM_AUTH, m.AAD_TOOL_LINES[0] + golden),
                                  ('deleted', m.SYSTEM_AUTH, None),
                                  ('aad-tool system-login', m.SYSTEM_LOGIN, self.aad_tool('system-login')),
                                  ('same-version pacnew', m.pacnew(m.SYSTEM_AUTH), self.pristine('system-auth'))]:
            with self.subTest(label):
                before = path.read_bytes() if path.exists() else None
                if data is None: path.unlink()
                else: path.write_bytes(data)
                with self.assertRaises(m.Error): m.repair()
                self.assertEqual(path.read_bytes() if path.exists() else None, data)
                self.assertEqual(m.STATE.read_bytes(), state)
                if before is None: path.unlink()
                else: path.write_bytes(before)
        m.doctor()

    def start_from(self, baseline):
        """Set up at 20260616-1 from the pambase or Omarchy baseline."""
        self.pambase = '20260616-1'
        m.SYSTEM_AUTH.write_bytes(self.omarchy() if baseline == 'omarchy' else self.pristine('system-auth'))
        m.SYSTEM_LOGIN.write_bytes(self.pristine('system-login'))
        self.setup()

    def test_repair_moves_to_a_supported_pambase_upgrade(self):
        auth, login, patched = self.fake_pambase_release()
        for kind, target in (('pambase', auth), ('omarchy', m.omarchy_tuned(auth))):
            with self.subTest(kind):
                self.start_from(kind)
                self.upgrade_pambase(auth, login)
                with self.assertRaisesRegex(m.Error, 'run repair'): m.doctor()
                m.repair()
                self.assertEqual(self.pam_files(), {m.SYSTEM_AUTH: patched, m.SYSTEM_LOGIN: login,
                                                    m.pacnew(m.SYSTEM_AUTH): None})
                state = m.load_state()
                self.assertEqual(state['pambase'], '20270101-1')
                self.assertEqual(state['watched'][0]['sha256'], m.digest(login))
                entry = m.system_auth_entry(state)
                self.assertEqual((entry['restore_kind'], m.base64.b64decode(entry['restore'])), (kind, target))
                m.doctor(); m.rollback()
                self.assertEqual(self.pam_files(), {m.SYSTEM_AUTH: target, m.SYSTEM_LOGIN: login,
                                                    m.pacnew(m.SYSTEM_AUTH): None})

    def test_repair_accepts_an_upgrade_that_kept_system_auth(self):
        auth, login, patched = self.fake_pambase_release(change=b'')
        for kind in ('pambase', 'omarchy'):
            with self.subTest(kind):
                self.start_from(kind)
                golden = m.SYSTEM_AUTH.read_bytes()
                self.assertEqual(patched, golden)
                self.upgrade_pambase(auth, login, keep_system_auth=True)
                m.repair()
                self.assertEqual(self.pam_files(), {m.SYSTEM_AUTH: golden, m.SYSTEM_LOGIN: login,
                                                    m.pacnew(m.SYSTEM_AUTH): None})
                self.assertEqual(m.load_state()['pambase'], '20270101-1')
                m.doctor(); m.rollback()

    def test_rollback_after_a_supported_pambase_upgrade_installs_the_pacnew(self):
        auth, login, _ = self.fake_pambase_release()
        for kind, target in (('pambase', auth), ('omarchy', m.omarchy_tuned(auth))):
            with self.subTest(kind):
                self.start_from(kind)
                self.upgrade_pambase(auth, login)
                m.rollback()
                self.assertEqual(self.pam_files(), {m.SYSTEM_AUTH: target, m.SYSTEM_LOGIN: login,
                                                    m.pacnew(m.SYSTEM_AUTH): None})
                self.assertFalse(m.STATE.exists())

    def test_upgrade_refuses_when_omarchy_tuning_of_the_pacnew_is_not_supported(self):
        auth, login, _ = self.fake_pambase_release(omarchy='0' * 64)
        self.start_from('omarchy')
        self.upgrade_pambase(auth, login)
        state = m.STATE.read_bytes(); files = self.pam_files()
        for action in (m.repair, m.rollback):
            with self.assertRaisesRegex(m.Error, "Omarchy's lockout tuning.*by hand"): action()
            self.assertEqual(self.pam_files(), files); self.assertEqual(m.STATE.read_bytes(), state)

    def test_upgrade_with_unrecognised_pacnew_or_release_is_refused(self):
        self.setup()
        auth, login, _ = self.fake_pambase_release()
        state = m.STATE.read_bytes()
        for label, version, pacnew, new_login in [
                ('edited pacnew', '20270101-1', auth + b'# local\n', login),
                ('edited system-login', '20270101-1', auth, login + b'# local\n'),
                ('unsupported release', '20990101-1', auth, login)]:
            with self.subTest(label):
                self.upgrade_pambase(pacnew, new_login, version)
                files = self.pam_files()
                for action in (m.repair, m.rollback):
                    with self.assertRaisesRegex(m.Error, f'pambase {version}.*by hand'): action()
                    self.assertEqual(self.pam_files(), files); self.assertEqual(m.STATE.read_bytes(), state)

    def test_upgrade_without_pacnew_needs_matching_stored_pristine(self):
        self.setup()
        auth, login, _ = self.fake_pambase_release()
        self.upgrade_pambase(auth, login, keep_system_auth=True)
        state = m.STATE.read_bytes(); files = self.pam_files()
        for action in (m.repair, m.rollback):
            with self.assertRaisesRegex(m.Error, 'No .*pacnew.*stored .*rollback target'): action()
            self.assertEqual(self.pam_files(), files); self.assertEqual(m.STATE.read_bytes(), state)

    def test_rollback_with_unchanged_pambase_needs_no_supported_list(self):
        self.setup()
        with patch.object(m, 'pambase_release', side_effect=AssertionError('list consulted')):
            m.rollback()
        self.assertEqual(m.SYSTEM_AUTH.read_bytes(), self.pristine('system-auth'))

    def test_rollback_refuses_a_changed_watched_file_or_stray_pacnew(self):
        self.setup()
        state = m.STATE.read_bytes(); golden = m.SYSTEM_AUTH.read_bytes()
        for path, data, message in [(m.SYSTEM_LOGIN, self.aad_tool('system-login'), 'aad-tool'),
                                    (m.pacnew(m.SYSTEM_AUTH), self.pristine('system-auth'), 'unchanged')]:
            with self.subTest(str(path)):
                before = path.read_bytes() if path.exists() else None
                path.write_bytes(data)
                with self.assertRaisesRegex(m.Error, message): m.rollback()
                self.assertEqual(m.SYSTEM_AUTH.read_bytes(), golden); self.assertEqual(m.STATE.read_bytes(), state)
                if before is None: path.unlink()
                else: path.write_bytes(before)

    def test_unsafe_pam_metadata_is_refused(self):
        uid, gid = m.owner()
        for mode, ids, safe in [(0o644, (uid, gid), True), (0o600, (uid, gid), True),
                                (0o666, (uid, gid), False), (0o664, (uid, gid), False),
                                (0o4644, (uid, gid), False), (0o644, (uid + 1, gid), False),
                                (0o644, (uid, gid + 1), False)]:
            with self.subTest(oct(mode), ids=ids):
                self.assertEqual(m.safe_pam_metadata(mode, *ids), safe)
        directory = self.base / 'not-a-file'; directory.mkdir(); directory.chmod(0o755)
        with self.assertRaisesRegex(m.Error, 'regular file'): m.require_safe_pam_file(directory)
        real = os.getxattr
        def acl(path, attribute, **kwargs):
            if Path(path) == m.SYSTEM_LOGIN and attribute == 'system.posix_acl_access': return b'acl'
            return real(path, attribute, **kwargs)
        with patch.object(m.os, 'getxattr', acl):
            with self.assertRaisesRegex(m.Error, 'Extended ACL'): m.require_safe_pam_file(m.SYSTEM_LOGIN)
            with self.assertRaisesRegex(m.Error, 'Extended ACL'): self.setup()
        self.assertFalse(m.STATE.exists())

    def test_setup_refuses_writable_system_pam_files(self):
        for path in (m.SYSTEM_AUTH, m.SYSTEM_LOGIN):
            for mode in (0o666, 0o664):
                with self.subTest(path.name, mode=oct(mode)):
                    path.chmod(mode)
                    with self.assertRaisesRegex(m.Error, f'Unsafe ownership/mode on {path}'): self.setup()
                    self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
                    self.assertEqual(path.stat().st_mode & 0o7777, mode)
                    path.chmod(0o644)

    def test_writable_system_login_is_reported_and_blocks_repair_and_rollback(self):
        self.setup()
        state = m.STATE.read_bytes(); files = self.pam_files()
        m.SYSTEM_LOGIN.chmod(0o666)
        with self.assertRaisesRegex(m.Error, f'Unsafe ownership/mode on {m.SYSTEM_LOGIN}'): m.doctor()
        for action in (m.repair, m.rollback):
            with self.assertRaisesRegex(m.Error, f'Unsafe ownership/mode on {m.SYSTEM_LOGIN}'): action()
            self.assertEqual(self.pam_files(), files); self.assertEqual(m.STATE.read_bytes(), state)
            self.assertEqual(m.SYSTEM_LOGIN.stat().st_mode & 0o777, 0o666)
        m.SYSTEM_LOGIN.chmod(0o644)
        m.doctor()

    def acl_on(self, *targets):
        """getxattr reporting an ACL for each (path, attribute) in targets."""
        real = os.getxattr
        def getxattr(path, attribute, **kwargs):
            if (Path(path), attribute) in targets: return b'acl'
            return real(path, attribute, **kwargs)
        return patch.object(m.os, 'getxattr', getxattr)

    def test_pam_parent_directories_must_be_root_only(self):
        # A non-root user who can write /etc/pam.d can replace a root-owned 0644 file.
        def guard(path):
            if path == m.SYSTEM_LOGIN: raise m.Error('Unsafe state ancestor ownership/mode')
        with patch.object(m, 'check_state_ancestors', guard):
            with self.assertRaisesRegex(m.Error, f'parent directory of {m.SYSTEM_LOGIN}: each must be owned by root'):
                self.setup()
        self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
        pam_d, etc = m.SYSTEM_AUTH.parent, m.SYSTEM_AUTH.parent.parent
        access, default = 'system.posix_acl_access', 'system.posix_acl_default'
        # A default ACL on /etc/pam.d is inherited by the file setup writes there.
        for target in ((pam_d, default), (pam_d, access), (etc, access)):
            with self.subTest(target), self.acl_on(target):
                with self.assertRaisesRegex(m.Error, f'Extended ACL refused .*: {target[0]}$'): self.setup()
                self.assertFalse(m.STATE.exists())
        with self.acl_on((etc, default)):
            # A replacement in /etc/pam.d inherits only that directory's default ACL ...
            m.require_safe_pam_file(m.SYSTEM_AUTH)
        self.setup()
        with patch.object(m, 'check_state_ancestors', guard):
            with self.assertRaisesRegex(m.Error, 'parent directory of'): m.doctor()
        with self.acl_on((pam_d, default)):
            with self.assertRaisesRegex(m.Error, f'Extended ACL refused .*: {pam_d}'): m.doctor()

    def test_root_changes_refuse_to_drop_an_acl(self):
        # The journal records bytes, owner and mode: an ACL on a file a root command would
        # replace or delete could never be put back.
        self.setup()
        state = m.STATE.read_bytes(); managed = m.SYSTEM_AUTH.read_bytes()
        baseline = m.base64.b64decode(m.system_auth_entry(json.loads(state))['restore'])
        for action, target, data in ((m.rollback, m.PAM, managed), (m.rollback, m.SYSTEM_AUTH, managed),
                                     (m.repair, m.SYSTEM_AUTH, baseline)):
            with self.subTest(action.__name__, target=target.name), \
                    self.acl_on((target, 'system.posix_acl_access')):
                m.SYSTEM_AUTH.write_bytes(data)
                with self.assertRaisesRegex(m.Error, f'Extended ACL refused .*: {target}$'): action()
                self.assertEqual(m.SYSTEM_AUTH.read_bytes(), data); self.assertTrue(m.PAM.exists())
                self.assertEqual(m.STATE.read_bytes(), state); self.assertFalse(m.journal_path().exists())
        m.SYSTEM_AUTH.write_bytes(managed)
        m.doctor()

    def test_repair_accepts_system_auth_restored_with_its_baseline_metadata(self):
        m.SYSTEM_AUTH.chmod(0o640)
        baseline = m.SYSTEM_AUTH.read_bytes()
        self.setup()
        managed = m.SYSTEM_AUTH.read_bytes()
        self.assertEqual(m.SYSTEM_AUTH.stat().st_mode & 0o777, 0o644)
        m.SYSTEM_AUTH.write_bytes(baseline); m.SYSTEM_AUTH.chmod(0o640)
        with self.assertRaisesRegex(m.Error, 'Managed file drift'): m.doctor()
        m.repair()
        self.assertEqual(m.SYSTEM_AUTH.read_bytes(), managed)
        self.assertEqual(m.SYSTEM_AUTH.stat().st_mode & 0o777, 0o644)
        m.doctor()
        # Only the baseline may carry the baseline's mode, and only that mode.
        for data, mode in ((baseline, 0o600), (managed, 0o640)):
            with self.subTest(oct(mode), baseline=data == baseline):
                m.SYSTEM_AUTH.write_bytes(data); m.SYSTEM_AUTH.chmod(mode)
                with self.assertRaisesRegex(m.Error, 'permission drift'): m.repair()
                self.assertEqual(m.SYSTEM_AUTH.stat().st_mode & 0o777, mode)
        m.SYSTEM_AUTH.write_bytes(managed); m.SYSTEM_AUTH.chmod(0o644)
        m.doctor()

    def test_upgrade_refuses_a_writable_pacnew_or_system_login(self):
        auth, login, _ = self.fake_pambase_release()
        self.start_from('pambase')
        self.upgrade_pambase(auth, login)
        state = m.STATE.read_bytes()
        for path in (m.pacnew(m.SYSTEM_AUTH), m.SYSTEM_LOGIN):
            with self.subTest(path.name):
                path.chmod(0o666); files = self.pam_files()
                for action in (m.repair, m.rollback):
                    with self.assertRaisesRegex(m.Error, f'Unsafe ownership/mode on {path}'): action()
                    self.assertEqual(self.pam_files(), files); self.assertEqual(m.STATE.read_bytes(), state)
                path.chmod(0o644)
        m.repair()
        self.assertEqual(m.SYSTEM_AUTH.stat().st_mode & 0o777, 0o644)

    def test_doctor_checks_system_login_against_the_release_not_only_the_watch(self):
        self.setup()
        m.SYSTEM_LOGIN.write_bytes(self.aad_tool('system-login'))
        state = json.loads(m.STATE.read_text())
        state['watched'][0]['sha256'] = m.digest(self.aad_tool('system-login'))
        m.STATE.write_text(json.dumps(state))
        with self.assertRaisesRegex(m.Error, 'Stored .*system-login hash is not pristine pambase'): m.doctor()

    def test_setup_refuses_a_destination_that_would_inherit_a_default_acl(self):
        # The recovery-account file would inherit it; rollback could then never delete it.
        parent = m.RECOVERY_ACCOUNT.parent
        with self.acl_on((parent, 'system.posix_acl_default')):
            with self.assertRaisesRegex(m.Error, f'Extended ACL refused .*: {parent}$'): self.setup()
        self.assertFalse(m.STATE.exists()); self.assertFalse(m.RECOVERY_ACCOUNT.exists())
        self.assertFalse(m.journal_path().exists())

    def test_written_inodes_are_checked_for_an_inherited_acl(self):
        # Backstop for a default ACL added after preflight: the temporary inode is checked
        # before it becomes visible, and the change is undone.
        target = self.base / 'etc/acl-check'
        real = os.getxattr
        def getxattr(path, attribute, **kwargs):
            if Path(path).name.startswith('.himmelblau-'):
                return b'acl'
            return real(path, attribute, **kwargs)
        with patch.object(m.os, 'getxattr', getxattr):
            with self.assertRaisesRegex(m.Error, 'Extended ACL refused'): m.atomic(target, b'data', 0o644)
        self.assertFalse(target.exists())
        self.assertEqual([path.name for path in target.parent.iterdir() if path.name.startswith('.himmelblau-')], [])

    def test_recover_refuses_to_drop_an_acl(self):
        original = m.atomic
        def crash(path, data, mode, *owner):
            if path == m.STATE: raise KeyboardInterrupt
            return original(path, data, mode, *owner)
        with patch.object(m, 'atomic', crash):
            with self.assertRaises(KeyboardInterrupt): self.setup()
        pam = m.PAM.read_bytes()
        for target in (m.PAM, m.SYSTEM_AUTH):
            with self.subTest(target.name), self.acl_on((target, 'system.posix_acl_access')):
                with self.assertRaisesRegex(m.Error, f'Extended ACL refused .*: {target}$'): m.recover()
                self.assertEqual(m.PAM.read_bytes(), pam); self.assertTrue(m.journal_path().exists())
        m.recover()
        self.assertFalse(m.PAM.exists()); self.assertFalse(m.journal_path().exists())

    def test_root_changes_refuse_a_state_directory_with_a_default_acl(self):
        # state.json and the journal would inherit it.
        self.setup()
        state = m.STATE.read_bytes()
        with self.acl_on((m.STATE.parent, 'system.posix_acl_default')):
            with self.assertRaisesRegex(m.Error, f'Extended ACL refused .*: {m.STATE.parent}$'): m.policy(True)
        self.assertEqual(m.STATE.read_bytes(), state); self.assertFalse(m.journal_path().exists())

    def test_recover_refuses_to_recreate_a_file_that_would_inherit_an_acl(self):
        original = m.atomic
        def crash(path, data, mode, *owner):
            if path == m.STATE: raise KeyboardInterrupt
            return original(path, data, mode, *owner)
        with patch.object(m, 'atomic', crash):
            with self.assertRaises(KeyboardInterrupt): self.setup()
        managed = m.SYSTEM_AUTH.read_bytes()
        with self.acl_on((m.SYSTEM_AUTH.parent, 'system.posix_acl_default')):
            with self.assertRaisesRegex(m.Error, f'Extended ACL refused .*: {m.SYSTEM_AUTH.parent}$'): m.recover()
        self.assertEqual(m.SYSTEM_AUTH.read_bytes(), managed); self.assertTrue(m.journal_path().exists())
        m.recover()
        self.assertNotEqual(m.SYSTEM_AUTH.read_bytes(), managed)

    def test_root_changes_refuse_to_drop_an_acl_on_the_state_file(self):
        self.setup()
        state = m.STATE.read_bytes()
        for action in (m.rollback, lambda: m.policy(True)):
            with self.subTest(action), self.acl_on((m.STATE, 'system.posix_acl_access')):
                with self.assertRaisesRegex(m.Error, f'Extended ACL refused .*: {m.STATE}$'): action()
                self.assertEqual(m.STATE.read_bytes(), state); self.assertTrue(m.PAM.exists())

    def changed_before_transaction(self, path, data):
        """transact() that first changes path, as an administrator or package might
        between a command's checks and its transaction."""
        original = m.transact
        def transact(*args, **kwargs):
            path.write_bytes(data)
            return original(*args, **kwargs)
        return patch.object(m, 'transact', transact)

    def test_setup_refuses_files_changed_after_its_checks(self):
        for path in (m.SYSTEM_AUTH, m.SYSTEM_LOGIN, m.CONFIG):
            with self.subTest(path.name):
                before = path.read_bytes()
                edited = before + b'# edited during setup\n'
                with self.changed_before_transaction(path, edited):
                    with self.assertRaisesRegex(m.Error, f'{path} changed while setup was checking it'):
                        self.setup()
                self.assertEqual(path.read_bytes(), edited)
                self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
                path.write_bytes(before)
        self.setup()

    def test_setup_refuses_changes_made_before_it_reads_a_file(self):
        # Setup computes himmelblau.conf from what it reads after the snapshot; an edit in
        # between must not become the accepted before-image. Files that appear (.pacnew)
        # count as changes too.
        for label, change, path in (
                ('config', lambda: m.CONFIG.write_bytes(m.CONFIG.read_bytes() + b'# edited\n'), m.CONFIG),
                ('new pacnew', lambda: m.pacnew(m.SYSTEM_LOGIN).write_bytes(b'new'), m.pacnew(m.SYSTEM_LOGIN))):
            with self.subTest(label):
                original = m.administrator
                def administrator(user):
                    change()
                    return original(user)
                with patch.object(m, 'administrator', administrator):
                    with self.assertRaisesRegex(m.Error, f'{path} changed while setup was checking it'):
                        self.setup()
                self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
                m.pacnew(m.SYSTEM_LOGIN).unlink(missing_ok=True)
                m.CONFIG.write_bytes(self.before[m.CONFIG])
        appeared = m.pacnew(m.SYSTEM_AUTH)
        with self.changed_before_transaction(appeared, b'appeared\n'):
            with self.assertRaisesRegex(m.Error, f'{appeared} changed while setup was checking it'): self.setup()
        appeared.unlink()
        self.setup()

    def test_rollback_refuses_an_undo_it_could_not_complete(self):
        # Deleting the recovery-account file is undone by recreating it, which a default ACL
        # on its directory would be inherited by: refuse before the journal is written.
        self.setup()
        state = m.STATE.read_bytes()
        parent = m.RECOVERY_ACCOUNT.parent
        with self.acl_on((parent, 'system.posix_acl_default')):
            with self.assertRaisesRegex(m.Error, f'Extended ACL refused .*: {parent}$'): m.rollback()
        self.assertEqual(m.STATE.read_bytes(), state); self.assertTrue(m.RECOVERY_ACCOUNT.exists())
        self.assertFalse(m.journal_path().exists())
        m.rollback()

    def test_repair_and_rollback_refuse_files_changed_after_their_checks(self):
        self.setup()
        state = m.STATE.read_bytes()
        before = m.CONFIG.read_bytes()
        with self.changed_before_transaction(m.CONFIG, before + b'# edited\n'):
            with self.assertRaisesRegex(m.Error, f'{m.CONFIG} changed while policy was checking it'):
                m.policy(True)
        self.assertEqual(m.STATE.read_bytes(), state); m.CONFIG.write_bytes(before)
        m.PAM.unlink()  # Something for repair to do.
        for action, name, path in ((m.repair, 'repair', m.SYSTEM_LOGIN), (m.repair, 'repair', m.CONFIG),
                                   (m.rollback, 'rollback', m.SYSTEM_LOGIN), (m.rollback, 'rollback', m.CONFIG)):
            with self.subTest(name, path=path.name):
                before = path.read_bytes()
                with self.changed_before_transaction(path, before + b'# edited\n'):
                    with self.assertRaisesRegex(m.Error, f'{path} changed while {name} was checking it'):
                        action()
                self.assertEqual(m.STATE.read_bytes(), state); self.assertFalse(m.PAM.exists())
                path.write_bytes(before)
        # A permission-only change counts too.
        original = m.transact
        def chmod_first(*args, **kwargs):
            m.CONFIG.chmod(0o600)
            return original(*args, **kwargs)
        for action, name in ((m.repair, 'repair'), (m.rollback, 'rollback')):
            with self.subTest(f'{name} mode'), patch.object(m, 'transact', chmod_first):
                with self.assertRaisesRegex(m.Error, f'{m.CONFIG} changed while {name} was checking it'): action()
                self.assertEqual(m.STATE.read_bytes(), state)
            m.CONFIG.chmod(0o644)
        m.repair(); m.doctor()

    def test_setup_says_when_the_account_has_not_signed_in(self):
        with patch.object(m.pwd, 'getpwuid', side_effect=KeyError(123456)):
            with self.assertRaisesRegex(m.Error, '^alice@example.com has not signed in on this machine yet: run '
                                        '"aad-tool auth-test --name alice@example.com"'):
                self.setup()
        with patch.object(m.pwd, 'getpwnam', side_effect=KeyError('alice@example.com')):
            with self.assertRaisesRegex(m.Error, 'does not resolve through NSS; check that himmelblaud'):
                self.setup()
        self.assertFalse(m.STATE.exists())

    def test_state_requires_pambase_fields_and_a_pambase_system_auth_entry(self):
        self.setup()
        good = json.loads(m.STATE.read_text())
        def broken(change):
            state = json.loads(json.dumps(good)); change(state); return state
        auth = next(i for i, entry in enumerate(good['files']) if entry['path'] == str(m.SYSTEM_AUTH))
        for label, state in [
                ('no pambase', broken(lambda s: s.pop('pambase'))),
                ('no watched', broken(lambda s: s.pop('watched'))),
                ('bad watched', broken(lambda s: s['watched'][0].pop('sha256'))),
                ('empty watched', broken(lambda s: s.update(watched=[]))),
                ('two watched', broken(lambda s: s['watched'].append(dict(s['watched'][0])))),
                ('other watched path', broken(lambda s: s['watched'][0].update(path=str(m.SYSTEM_AUTH)))),
                ('other watched release', broken(lambda s: s['watched'][0].update(pambase='20270101-1'))),
                ('writable restore', broken(lambda s: s['files'][auth].update(restore_mode=0o666))),
                ('restore owned by a user', broken(lambda s: s['files'][auth].update(
                    restore_uid=s['files'][auth]['restore_uid'] + 1))),
                ('restore group', broken(lambda s: s['files'][auth].update(
                    restore_gid=s['files'][auth]['restore_gid'] + 1))),
                ('original kind', broken(lambda s: s['files'][auth].update(restore_kind='original'))),
                ('unknown kind', broken(lambda s: s['files'][auth].update(restore_kind='stock'))),
                ('omarchy kind elsewhere', broken(lambda s: s['files'][0 if auth else 1].update(restore_kind='omarchy'))),
                ('no restore', broken(lambda s: s['files'][auth].update(
                    restore=None, restore_mode=None, restore_uid=None, restore_gid=None))),
                ('pambase kind elsewhere', broken(lambda s: s['files'][0 if auth else 1].update(restore_kind='pambase'))),
                ('no system-auth', broken(lambda s: s['files'].pop(auth))),
                ('managed twice', broken(lambda s: s['files'].append(dict(s['files'][1 if auth == 0 else 0])))),
                ('watched and managed', broken(lambda s: s['files'].append(dict(
                    s['files'][1 if auth == 0 else 0], path=str(m.SYSTEM_LOGIN))))),
                ('watched and managed, spelled differently', broken(lambda s: s['files'].append(dict(
                    s['files'][1 if auth == 0 else 0], path=str(m.SYSTEM_LOGIN.parent) + '//system-login')))),
                ('managed system-auth mode', broken(lambda s: s['files'][auth].update(mode=0o640))),
                *((f'noncanonical {spelling}', broken(lambda s, spelling=spelling: s['files'][0 if auth else 1].update(
                    path=spelling.format(s['files'][0 if auth else 1]['path']))))
                  for spelling in ('/{}', '{}/', '{}/.', '/tmp/../{}', 'relative/path')),
                *((f'noncanonical watched {spelling}', broken(lambda s, spelling=spelling: s['watched'][0].update(
                    path=spelling.format(s['watched'][0]['path']))))
                  for spelling in ('/{}', '{}/.', str(m.SYSTEM_LOGIN.parent) + '/../pam.d/system-login'))]:
            with self.subTest(label):
                with self.assertRaisesRegex(m.Error, 'Invalid state'): m.check_state(state)
        m.check_state(good)


    # In-place upgrade from the previous release.

    def previous_setup(self, pam=None, admin=False, apply_policy=False):
        """A setup as a synthetic previous release left it: its version in the state, and
        its own bytes in each output upgrade may rewrite (None: unchanged this release)."""
        with patch.object(m, 'validate_sudo_rule'): self.setup(admin)
        if apply_policy:
            m.policy(True)
        state = m.load_state()
        previous = {'version': '0.0.9'}
        for path, name, data in ((m.PAM, 'lock-pam', pam),):
            entry = next(item for item in state['files'] if Path(item['path']) == path)
            if data is not None:
                path.write_bytes(data)
                entry['after'] = m.digest(data)
            previous[name] = entry['after']
        state['version'] = previous['version']
        m.save_state(state)
        self.releases = {'0.0.9': previous}
        manifest = m.manifest
        replaced = patch.object(m, 'manifest', lambda name: self.releases if name == 'releases' else manifest(name))
        replaced.start(); self.addCleanup(replaced.stop)
        return previous

    def assert_upgrade_refused(self, message):
        paths = (m.STATE, m.PAM, m.PIN_PAM, m.CONFIG)
        before = {path: m.read(path) for path in paths}
        with self.assertRaisesRegex(m.Error, message): m.upgrade()
        self.assertEqual({path: m.read(path) for path in paths}, before)
        self.assertFalse(m.journal_path().exists())

    def test_upgrade_moves_the_previous_release_in_place(self):
        previous = self.previous_setup(pam=b'# previous release lock service\n')
        before = m.load_state(any_version=True)
        for action in (m.doctor, m.repair, lambda: m.policy(True), self.setup):
            with self.subTest(action=action):
                with self.assertRaisesRegex(m.Error, f'written by companion {previous["version"]}.*run upgrade$'):
                    action()
        m.upgrade()
        m.require_no_live_locker.assert_called_once_with()  # It replaced the lock service.
        state = m.load_state()
        self.assertEqual(state['version'], m.VERSION)
        self.assertEqual(m.digest(m.PAM.read_bytes()), m.manifest('lock-pam')['after'])
        self.assertEqual(m.PAM.stat().st_mode & 0o777, 0o644)
        # Only the lock service's hash moved: every restore target is as setup recorded it.
        self.assertEqual({key: value for key, value in state.items() if key not in ('version', 'files')},
                         {key: value for key, value in before.items() if key not in ('version', 'files')})
        self.assertEqual([new['path'] for old, new in zip(before['files'], state['files']) if old != new],
                         [str(m.PAM)])
        new_pam = next(item for item in state['files'] if item['path'] == str(m.PAM))
        self.assertIsNone(new_pam['restore'])
        m.doctor()
        m.upgrade()  # Already this release: verified, nothing written.
        self.assertIn(f'Already at companion {m.VERSION}; no changes', m.sys.stdout.getvalue())
        m.rollback()
        self.assertFalse(m.STATE.exists()); self.assertFalse(m.PAM.exists())
        self.assertEqual(m.CONFIG.read_bytes(), self.before[m.CONFIG])

    def test_upgrade_skips_releases_from_any_listed_one(self):
        previous = self.previous_setup()
        # Two releases since the one that wrote this setup: each is listed with its own outputs.
        self.releases = {'0.0.7': previous,
                         '0.0.8': dict(previous, **{'lock-pam': 'c' * 64}),
                         '0.0.9': dict(previous, **{'lock-pam': 'd' * 64})}
        state = m.load_state(any_version=True); state['version'] = '0.0.7'; m.save_state(state)
        with self.assertRaisesRegex(m.Error, r'written by companion 0\.0\.7, not .*; run upgrade$'): m.doctor()
        m.upgrade()
        self.assertEqual(m.load_state()['version'], m.VERSION)
        m.doctor()
        self.assertIn('upgraded from companion 0.0.7', m.sys.stdout.getvalue())

    def test_upgrade_with_unchanged_outputs_only_restamps_the_state(self):
        self.previous_setup()
        atomic, written = m.atomic, []
        def record(path, *args):
            written.append(path)
            return atomic(path, *args)
        with patch.object(m, 'atomic', record): m.upgrade()
        self.assertEqual(written, [m.STATE])
        self.assertEqual(m.load_state()['version'], m.VERSION)
        m.doctor()

    def test_upgrade_keeps_the_admin_rule_and_policy(self):
        self.previous_setup(admin=True, apply_policy=True)
        rule, config = m.SUDOERS.read_bytes(), m.CONFIG.read_bytes()
        m.upgrade()
        state = m.load_state()
        self.assertTrue(state['admin']); self.assertTrue(state['apply_policy'])
        self.assertEqual((m.SUDOERS.read_bytes(), m.CONFIG.read_bytes()), (rule, config))
        m.doctor()
        m.rollback()
        self.assertFalse(m.SUDOERS.exists()); self.assertEqual(m.CONFIG.read_bytes(), self.before[m.CONFIG])

    def test_upgrade_refuses_an_unknown_managed_file_set(self):
        self.previous_setup()
        state = m.load_state(any_version=True)
        for name, files in (('admin rule without admin', [*state['files'], {**state['files'][0], 'path': str(m.SUDOERS)}]),
                            ('missing lock service', [item for item in state['files'] if Path(item['path']) != m.PAM])):
            with self.subTest(name):
                m.save_state({**state, 'files': files})
                self.assert_upgrade_refused('Unsupported managed file set')
        m.save_state(state)
        m.upgrade(); m.doctor()

    def test_live_upgrade_needs_a_logout_only_to_replace_the_lock_service(self):
        live = m.Error('A graphical session or locker is running, or session state is unknown')
        for name, pam, refused in (('lock service unchanged', None, False),
                                   ('lock service too', b'# previous release lock service\n', True)):
            with self.subTest(name):
                self.previous_setup(pam=pam)
                m.require_no_live_locker.side_effect = live
                if refused:
                    self.assert_upgrade_refused('replaces the lock PAM service: log out of every '
                                                'graphical session and run it from a text console')
                    m.require_no_live_locker.side_effect = None
                m.upgrade(); m.doctor()
                m.require_no_live_locker.side_effect = None
                m.rollback()

    def test_upgrade_rewrites_a_previous_lock_service(self):
        self.previous_setup(pam=b'# previous release lock service\n')
        m.upgrade()
        m.require_no_live_locker.assert_called_once_with()
        self.assertEqual(m.digest(m.PAM.read_bytes()), m.manifest('lock-pam')['after'])
        m.doctor()
        m.rollback()
        self.assertFalse(m.PAM.exists())

    def test_upgrade_refuses_state_from_any_other_release(self):
        self.previous_setup()
        state = m.load_state(any_version=True); state['version'] = '0.0.1'; m.save_state(state)
        self.assert_upgrade_refused(r'written by companion 0\.0\.1; upgrade accepts 0\.0\.9\. '
                                    'Run sudo omarchy-himmelblau rollback, then setup')
        with self.assertRaisesRegex(m.Error, 'omarchy-himmelblau upgrade says how to move it'): m.doctor()

    def test_upgrade_refuses_anything_the_previous_release_did_not_write(self):
        previous = self.previous_setup()
        old_pam, old_pin, old_login = m.PAM.read_bytes(), m.PIN_PAM.read_bytes(), m.SYSTEM_LOGIN.read_bytes()
        cases = [
            ('lock service edited', f'managed drift: {m.PAM}',
             lambda: m.PAM.write_bytes(b'edited'), lambda: m.PAM.write_bytes(old_pam)),
            ('lock service mode', f'managed drift: {m.PAM}', lambda: m.PAM.chmod(0o600), lambda: m.PAM.chmod(0o644)),
            ('other managed file', f'managed drift: {m.PIN_PAM}',
             lambda: m.PIN_PAM.write_bytes(b'edited'), lambda: m.PIN_PAM.write_bytes(old_pin)),
            ('deleted managed file', f'managed drift: {m.PIN_PAM}',
             m.PIN_PAM.unlink, lambda: (m.PIN_PAM.write_bytes(old_pin), m.PIN_PAM.chmod(0o644))),
            ('recorded lock service from another release', f'{m.PAM} is not what companion 0.0.9 wrote',
             lambda: previous.update({'lock-pam': 'f' * 64}),
             lambda: previous.update({'lock-pam': m.digest(old_pam)})),
            # rollback refuses these as well, so it is not the way out.
            ('watched system-login', 'Watched file changed(.|\n)*Rollback refuses: .* changed since setup'
             '.*Put that right first, then run upgrade again$',
             lambda: m.SYSTEM_LOGIN.write_bytes(old_login + b'# aad-tool\n'),
             lambda: m.SYSTEM_LOGIN.write_bytes(old_login)),
            ('stray pacnew', 'Rollback refuses: .*pacnew exists but pambase is unchanged.*then run upgrade again$',
             lambda: m.pacnew(m.SYSTEM_AUTH).write_bytes(self.pristine('system-auth')),
             m.pacnew(m.SYSTEM_AUTH).unlink),
            ('pambase upgraded too', 'pambase 20990101-1 is installed(.|\n)*Rollback refuses: .*then run upgrade again$',
             lambda: setattr(self, 'pambase', '20990101-1'), lambda: setattr(self, 'pambase', '20260616-1')),
            ('output this release cannot change', f'Upgrade cannot change {m.PIN_PAM}',
             lambda: setattr(m, 'PIN_PAM_CONTENT', b'# a new service\n'),
             lambda: setattr(m, 'PIN_PAM_CONTENT', old_pin)),
        ]
        for name, message, apply, undo in cases:
            with self.subTest(name):
                apply()
                try:
                    self.assert_upgrade_refused(message)
                finally:
                    undo()
        m.upgrade(); m.doctor()

    def test_upgrade_refuses_files_changed_after_its_checks(self):
        self.previous_setup()
        before = m.CONFIG.read_bytes()
        state = m.STATE.read_bytes()
        checks = m.root_issues
        def edited_meanwhile(state):  # Between the checks and the write.
            issues = checks(state)
            m.CONFIG.write_bytes(before + b'# edited\n')
            return issues
        with patch.object(m, 'root_issues', edited_meanwhile):
            with self.assertRaisesRegex(m.Error, f'{m.CONFIG} changed while upgrade was checking it'):
                m.upgrade()
        self.assertEqual(m.STATE.read_bytes(), state)
        m.CONFIG.write_bytes(before)
        m.upgrade(); m.doctor()

    def test_failed_or_interrupted_upgrade_is_undone(self):
        self.previous_setup(pam=b'# previous release lock service\n')
        old = (m.STATE.read_bytes(), m.PAM.read_bytes())
        atomic, failed = m.atomic, []
        def fail(path, *args):
            if path == m.STATE and not failed:
                failed.append(path)
                raise OSError('synthetic upgrade failure')
            return atomic(path, *args)
        with patch.object(m, 'atomic', fail):
            with self.assertRaisesRegex(m.Error, 'Upgrade failed and was undone'): m.upgrade()
        self.assertEqual((m.STATE.read_bytes(), m.PAM.read_bytes()), old)
        self.crash_at_journal_unlink(m.upgrade)
        self.assertNotEqual(m.PAM.read_bytes(), old[1])
        with self.assertRaisesRegex(m.Error, 'run recover'): m.upgrade()
        m.recover()
        self.assertEqual((m.STATE.read_bytes(), m.PAM.read_bytes()), old)
        m.upgrade(); m.doctor()

    def test_upgrade_is_a_root_command(self):
        with patch.object(m, 'upgrade') as upgrade, patch.object(m.os, 'geteuid', return_value=1000):
            with self.assertRaisesRegex(m.Error, 'Run this command as root'): m.main(['upgrade'])
            upgrade.assert_not_called()
        with patch.object(m, 'upgrade') as upgrade, patch.object(m.os, 'geteuid', return_value=0):
            m.main(['upgrade'])
            upgrade.assert_called_once_with()

    # The pacman hooks and the plugin check.

    def test_onboard_checks_everything_before_it_enables_the_plugin(self):
        packaged, link, listing = self.fixed_plugin_fixture()
        ran = []
        def interactive(argv, env):
            ran.append(argv); return True
        def onboard_plugin():
            with patch.object(m, 'interactive', interactive), \
                 patch.object(m, 'user_environment', return_value={}), \
                 patch.object(m, 'native_plugins', return_value=listing):
                m.onboard_plugin('alice@example.com')
        with patch.object(m, 'lock_prerequisites'):
            link.unlink(); shutil.copytree(packaged, link)  # 0.7.3's omarchy plugin add
            with self.assertRaisesRegex(m.Error, 'must be a link to'): onboard_plugin()
            self.assertTrue(link.is_dir() and not link.is_symlink())
            shutil.rmtree(link)
            elsewhere = self.base / 'elsewhere'; shutil.copytree(packaged, elsewhere)
            link.symlink_to(elsewhere)
            with self.assertRaisesRegex(m.Error, 'must be a link to'): onboard_plugin()
            self.assertEqual(os.readlink(link), str(elsewhere))
            link.unlink(); link.symlink_to(packaged)
            service = packaged / 'plugin/Service.qml'; original = service.read_bytes()
            service.write_bytes(original + b'// drift\n')
            with self.assertRaisesRegex(m.Error, 'differs from this release'): onboard_plugin()
            service.write_bytes(original)
        link.unlink(); m.PAM.unlink()
        with self.assertRaisesRegex(m.Error, 'Dedicated lock PAM is missing'): onboard_plugin()
        self.assertFalse(link.is_symlink() or link.exists())  # Nothing linked before the check.
        self.assertEqual(ran, [])

    def test_removal_check_refuses_while_set_up_and_fails_closed(self):
        m.removal_check()  # Never set up.
        with patch.object(m.os, 'geteuid', return_value=1000):
            with self.assertRaisesRegex(m.Error, 'root'): m.main(['removal-check'])
        self.setup()
        with self.assertRaisesRegex(m.Error, 'work sign-in is set up.*rollback before removing'):
            m.removal_check()
        m.journal_path().write_text('{}'); m.journal_path().chmod(0o600)
        with self.assertRaisesRegex(m.Error, 'interrupted. Run sudo omarchy-himmelblau recover'):
            m.removal_check()
        m.journal_path().unlink()
        m.STATE.parent.chmod(0o755)
        with self.assertRaisesRegex(m.Error, r'cannot check the setup \(Unsafe state directory.*doctor'): m.removal_check()
        m.STATE.parent.chmod(0o700)
        m.unlink_durable(m.STATE)  # What rollback leaves.
        m.removal_check()

    def test_removal_check_refuses_while_a_root_command_runs(self):
        m.removal_check()
        self.assertFalse(m.STATE.parent.exists())  # A machine never set up is left as it was.
        seen = []
        def checking():  # What setup does before it writes a journal or state.
            self.assertFalse(m.STATE.exists() or m.journal_path().exists())
            with self.assertRaisesRegex(m.Error, 'root command is running'):
                m.removal_check()
            seen.append(True)
            return ['stop here']
        with patch.object(m, 'nss_issues', checking):
            with self.assertRaisesRegex(m.Error, 'stop here'):
                self.setup()
        self.assertEqual(seen, [True])
        m.removal_check()  # The lock file alone, once the command has ended, refuses nothing.

    def test_setup_refuses_while_pacman_runs(self):
        m.PACMAN_LOCK.parent.mkdir(parents=True)
        m.PACMAN_LOCK.touch()
        with self.assertRaisesRegex(m.Error, 'pacman is running'):
            self.setup()
        self.assertFalse(m.STATE.exists() or m.PAM.exists())
        m.PACMAN_LOCK.unlink()
        self.setup()
        self.assertTrue(m.STATE.exists())

    def test_removal_hook_runs_the_check_before_removal_only_and_aborts_on_failure(self):
        hook = (ROOT / 'hooks/omarchy-himmelblau-remove.hook').read_text()
        lines = [line.strip() for line in hook.splitlines() if line.strip() and not line.startswith('#')]
        self.assertEqual(lines, ['[Trigger]', 'Operation = Remove', 'Type = Package', 'Target = omarchy-himmelblau',
                                 '[Action]', lines[5], 'When = PreTransaction',
                                 'Exec = /usr/bin/omarchy-himmelblau removal-check', 'AbortOnFail'])

    def finish_upgrade(self):
        before = m.sys.stdout.getvalue()
        m.finish_upgrade()  # Never raises.
        return m.sys.stdout.getvalue()[len(before):]

    def test_finish_upgrade_records_the_new_version_and_rewrites_no_sign_in_file(self):
        self.assertEqual(self.finish_upgrade(), '')  # Not set up.
        self.previous_setup(admin=True)
        m.PACMAN_LOCK.parent.mkdir(parents=True); m.PACMAN_LOCK.touch()  # As in the transaction.
        before = {entry['path']: Path(entry['path']).read_bytes()
                  for entry in m.load_state(any_version=True)['files']}
        atomic, written = m.atomic, []
        def record(path, *args):
            written.append(path)
            return atomic(path, *args)
        with patch.object(m, 'atomic', record): output = self.finish_upgrade()
        self.assertIn(f'upgraded from companion 0.0.9 to {m.VERSION}', output)
        self.assertIn('omarchy-restart-shell', output)
        self.assertEqual(written, [m.STATE])
        self.assertEqual({path: Path(path).read_bytes() for path in before}, before)
        m.require_no_live_locker.assert_not_called()
        m.doctor()
        self.assertEqual(self.finish_upgrade(), '')  # Every later Omarchy upgrade: nothing to say,
        m.LOCK.write_bytes(b'changed')  # unless it changed the lock this release was made from.
        self.assertIn(f'Unsupported current source: {m.LOCK}. Update Omarchy', self.finish_upgrade())

    def test_finish_upgrade_leaves_a_lock_service_change_to_the_user(self):
        self.previous_setup(pam=b'# previous release lock service\n')
        before = (m.STATE.read_bytes(), m.PAM.read_bytes())
        output = self.finish_upgrade()  # Even with no session running.
        self.assertIn('still from 0.0.9: this release changes the lock\'s sign-in service, so log out', output)
        self.assertIn('sudo omarchy-himmelblau upgrade tries again', output)
        self.assertNotIn('omarchy-restart-shell', output)
        self.assertEqual((m.STATE.read_bytes(), m.PAM.read_bytes()), before)
        self.assertFalse(m.journal_path().exists())
        m.upgrade(); m.doctor()

    def test_finish_upgrade_never_fails_and_changes_nothing_it_cannot_finish(self):
        previous = self.previous_setup()
        pin, nsswitch = m.PIN_PAM.read_bytes(), m.NSSWITCH.read_bytes()
        state = m.STATE.read_bytes()
        def journal():
            m.journal_path().write_text('{}'); m.journal_path().chmod(0o600)
        def restore():
            m.STATE.write_bytes(state); m.PIN_PAM.write_bytes(pin); m.NSSWITCH.write_bytes(nsswitch)
            self.greetd_exec = GREETD_OURS
            m.journal_path().unlink(missing_ok=True)
        unlisted = json.dumps({**json.loads(state), 'version': '0.0.1'}).encode()
        cases = [
            ('managed file edited', lambda: m.PIN_PAM.write_bytes(b'edited'),
             f'still from 0.0.9: Upgrade refuses managed drift: {m.PIN_PAM}'),
            ('greetd overridden', lambda: setattr(self, 'greetd_exec', GREETD_STOCK),
             'still from 0.0.9: greetd does not read'),
            ('nsswitch.conf reset', lambda: m.NSSWITCH.write_bytes(b'passwd: files\n'),
             f'still from 0.0.9: {m.NSSWITCH} has no himmelblau source for passwd'),
            ('unlisted release', lambda: m.STATE.write_bytes(unlisted),
             'from 0.0.1, which this companion cannot upgrade. Run sudo omarchy-himmelblau rollback, then setup'),
            ('interrupted change', journal, 'run sudo omarchy-himmelblau recover'),
            ('unreadable state', lambda: m.STATE.write_text('not json'), 'could not check the setup'),
        ]
        for name, apply, message in cases:
            with self.subTest(name):
                apply()
                before = m.STATE.read_bytes()
                # As in production, the account doesn't resolve without its NSS source.
                lookup = (KeyError if b'himmelblau' not in m.NSSWITCH.read_bytes() else m.pwd.getpwnam.side_effect)
                with patch.object(m.pwd, 'getpwnam', side_effect=lookup): output = self.finish_upgrade()
                self.assertIn(message, output)
                self.assertNotIn('omarchy-restart-shell', output)
                if 'rollback' in output: self.assertEqual(name, 'unlisted release')  # It refuses the others too.
                self.assertEqual(m.STATE.read_bytes(), before)
                restore()
        with patch.object(m, 'upgrade', side_effect=m.Error('Another omarchy-himmelblau root command is running')):
            self.assertIn('Another omarchy-himmelblau root command is running', self.finish_upgrade())
        self.assertEqual(m.STATE.read_bytes(), state)
        self.assertIn('upgraded from companion 0.0.9', self.finish_upgrade())
        m.doctor()

    def test_finish_upgrade_reports_what_would_break_the_next_sign_in(self):
        # The per-account hook this replaced ran doctor's checks after every Omarchy update.
        issue = 'himmelblaud is disabled, so Entra accounts cannot sign in after a reboot. Enable them'
        self.previous_setup()
        for version in ('0.0.9', m.VERSION):
            with self.subTest(version):
                state = m.load_state(any_version=True); state['version'] = version; m.save_state(state)
                with patch.object(m, 'service_issues', return_value=[issue]):
                    output = self.finish_upgrade()
                self.assertIn(issue, output)
                self.assertIn('before you reboot', output)
                self.assertEqual(m.load_state(any_version=True)['version'], version)
        for name in m.manifest('fixed-plugin')['upstream']:
            with self.subTest(name):
                path = m.LOCK.parent / name; original = path.read_bytes()
                path.write_bytes(original + b'\n')
                output = self.finish_upgrade()
                with self.assertRaisesRegex(m.Error, 'Unsupported current source'): m.doctor()  # It agrees.
                path.write_bytes(original)
                self.assertIn(name, output)
                self.assertIn('Update Omarchy and omarchy-himmelblau', output)
        self.assertEqual(self.finish_upgrade(), '')

    def test_finish_upgrade_warns_of_a_changed_login_screen_before_anything_else(self):
        self.previous_setup()
        state = m.load_state(any_version=True); state['version'] = '0.0.1'
        def journal():
            m.journal_path().write_text('{}'); m.journal_path().chmod(0o600)
        for name, apply, message in (('unlisted release', lambda: m.save_state(state), 'Do not run rollback yet'),
                                     ('interrupted change', journal, 'omarchy-himmelblau recover'),
                                     ('unreadable state', lambda: (m.journal_path().unlink(), m.STATE.write_text('x')),
                                      'could not check the setup')):
            with self.subTest(name):
                apply()
                with patch.object(m, 'SPLASH', self.base / 'changed-splash'): output = self.finish_upgrade()
                self.assertIn(message, output)
                self.assertLess(output.index('Do not log out or reboot yet'), output.index(message))
        m.STATE.unlink(); m.STATE.symlink_to(self.base / 'elsewhere')  # Unreadable, not absent.
        with patch.object(m, 'SPLASH', self.base / 'changed-splash'): output = self.finish_upgrade()
        self.assertRegex(output, '(?s)Do not log out or reboot yet.*could not check the setup')

    def test_finish_upgrade_recommends_rollback_only_while_it_would_run(self):
        self.previous_setup()
        state = m.load_state(any_version=True); state['version'] = '0.0.1'; m.save_state(state)
        self.assertIn('Run sudo omarchy-himmelblau rollback, then setup', self.finish_upgrade())
        m.PIN_PAM.write_bytes(b'edited')
        output = self.finish_upgrade()
        self.assertIn(f'Rollback refuses managed drift: {m.PIN_PAM}. Put that right first', output)
        self.assertNotIn('Run sudo omarchy-himmelblau rollback', output)
        with self.assertRaisesRegex(m.Error, 'Rollback refuses managed drift'): m.rollback()
        m.PIN_PAM.write_bytes(m.PIN_PAM_CONTENT)
        with self.acl_on((m.SYSTEM_AUTH, 'system.posix_acl_access')):
            self.assertRegex(self.finish_upgrade(), f'Extended ACL refused .*: {m.SYSTEM_AUTH}. Put that right first')
        # setup would refuse these, which would leave the machine without work sign-in.
        for path in (m.LOCK, m.LOCK.parent / 'poster.sh', m.STOCK_PAM):
            with self.subTest(path.name):
                original = path.read_bytes(); path.write_bytes(original + b'\n')
                output = self.finish_upgrade()
                path.write_bytes(original)
                self.assertNotIn('Run sudo omarchy-himmelblau rollback', output)
                self.assertRegex(output, 'Do not run rollback yet: this companion|not the supported pristine version')
        self.assertIn('Run sudo omarchy-himmelblau rollback, then setup', self.finish_upgrade())
        m.rollback(); self.setup(); m.doctor()

    def test_finish_upgrade_reports_a_state_directory_it_cannot_inspect(self):
        self.previous_setup()
        lstat = os.lstat
        def fails(path, *args, **kwargs):
            if Path(path) in (m.STATE, m.journal_path()): raise OSError(5, 'Input/output error')
            return lstat(path, *args, **kwargs)
        with patch.object(m.os, 'lstat', fails), patch.object(m, 'SPLASH', self.base / 'changed-splash'):
            output = self.finish_upgrade()
        self.assertRegex(output, r'(?s)Do not log out or reboot yet.*could not check the setup \(.*Input/output error')

    def test_finish_upgrade_does_not_take_a_running_command_for_an_interrupted_one(self):
        self.previous_setup()
        seen = []
        @m.exclusive
        def running():
            m.journal_path().write_text('{}'); m.journal_path().chmod(0o600)
            output = self.finish_upgrade()
            self.assertIn('another omarchy-himmelblau root command is running', output)
            self.assertNotIn('recover', output)
            seen.append(True)
        running()
        self.assertEqual(seen, [True])
        self.assertIn('omarchy-himmelblau recover', self.finish_upgrade())  # Now it is one.

    def test_an_interrupted_finish_upgrade_leaves_no_journal(self):
        self.previous_setup()
        atomic = m.atomic
        def before(path, *args): raise KeyboardInterrupt
        def after(path, *args):
            atomic(path, *args)
            raise KeyboardInterrupt
        for name, crash, version in (('before the write', before, '0.0.9'), ('after it', after, m.VERSION)):
            with self.subTest(name):
                with patch.object(m, 'atomic', crash):
                    self.assertIn('could not check the setup (interrupted)', self.finish_upgrade())
                self.assertFalse(m.journal_path().exists())
                self.assertEqual(m.load_state(any_version=True)['version'], version)
        m.doctor()

    def test_finish_upgrade_gives_up_on_a_stuck_daemon_but_never_mid_write(self):
        self.previous_setup()
        released = threading.Event()
        def stuck(user):
            self.assertTrue(released.wait(10))
            raise KeyError(user)
        before = m.STATE.read_bytes()
        with patch.object(m, 'HOOK_TIMEOUT', 0.1), patch.object(m.pwd, 'getpwnam', stuck), \
                patch.object(m.os, '_exit', side_effect=lambda code: released.set()) as leave:
            output = self.finish_upgrade()
        leave.assert_called_once_with(0)
        self.assertIn('himmelblaud may be stuck. Nothing was changed', output)
        self.assertEqual(m.STATE.read_bytes(), before)
        save = m.save_state
        def slow(state):
            time.sleep(0.5)
            save(state)
        with patch.object(m, 'HOOK_TIMEOUT', 0.3), patch.object(m, 'save_state', slow), \
                patch.object(m.os, '_exit') as leave:
            self.assertIn('upgraded from companion 0.0.9', self.finish_upgrade())
            leave.assert_not_called()
        m.doctor()

    def test_upgrade_hook_follows_the_nsswitch_one_and_covers_omarchy(self):
        hook = (ROOT / 'hooks/omarchy-himmelblau-upgrade.hook').read_text()
        lines = [line.strip() for line in hook.splitlines() if line.strip() and not line.startswith('#')]
        self.assertEqual(lines, ['[Trigger]', 'Operation = Install', 'Operation = Upgrade', 'Type = Package',
                                 'Target = omarchy-himmelblau', 'Target = omarchy', 'Target = omarchy-settings',
                                 '[Action]', lines[8], 'When = PostTransaction',
                                 'Exec = /usr/bin/omarchy-himmelblau finish-upgrade'])
        # pacman orders hooks by name without the suffix: "a.hook" runs before "a-b.hook".
        ours = sorted(path.name.removesuffix('.hook') for path in (ROOT / 'hooks').glob('*.hook'))
        self.assertLess(ours.index('omarchy-himmelblau-nss'), ours.index('omarchy-himmelblau-upgrade'))

    def test_mismatched_omarchy_warns_against_logging_out(self):
        self.setup()
        with patch.object(m, 'SPLASH', self.base / 'changed-splash'):
            state = m.load_state()
            manifest = m.manifest
            for version in (m.VERSION, '0.0.9'):  # Finished already, and waiting for Omarchy.
                state['version'] = version; m.save_state(state)
                with patch.object(m, 'manifest', lambda name: {'0.0.9': {'lock-pam': 'b' * 64}} if name == 'releases' else manifest(name)):
                    output = self.finish_upgrade()
                self.assertIn('Do not log out or reboot yet', output)
                self.assertIn('Update Omarchy and omarchy-himmelblau', output)
                self.assertNotIn('omarchy-restart-shell', output)
                self.assertEqual(m.load_state(any_version=True)['version'], version)
            state['version'] = m.VERSION; m.save_state(state)
            # doctor reports the login screen even when the lock source changed too.
            before = len(m.sys.stdout.getvalue())
            m.LOCK.write_bytes(b'changed')
            with self.assertRaisesRegex(m.Error, 'Unsupported current source.*Update Omarchy and omarchy-himmelblau'):
                m.doctor()
            self.assertIn("Omarchy's login screen changed", m.sys.stdout.getvalue()[before:].replace("\\'", "'"))

    def test_status_says_when_the_lock_service_waits_for_a_root_upgrade(self):
        self.setup()
        old = b'# an older release lock service\n'
        releases = {'0.0.9': {'lock-pam': m.digest(old)}}
        manifest = m.manifest
        stat = Path.stat
        def root_owned(path, *args, **kwargs):
            result = stat(path, *args, **kwargs)
            return SimpleNamespace(st_uid=0, st_mode=result.st_mode) if path == m.PAM else result
        with patch.object(m, 'manifest', lambda name: releases if name == 'releases' else manifest(name)), \
                patch.object(Path, 'stat', root_owned):
            m.lock_prerequisites()
            m.PAM.write_bytes(old)
            with self.assertRaisesRegex(m.Error, 'Root upgrade pending: run sudo omarchy-himmelblau upgrade'):
                m.lock_prerequisites()
            m.PAM.write_bytes(old + b'# drift\n')
            with self.assertRaisesRegex(m.Error, 'Dedicated lock PAM is missing or changed'):
                m.lock_prerequisites()

if __name__ == '__main__': unittest.main()
