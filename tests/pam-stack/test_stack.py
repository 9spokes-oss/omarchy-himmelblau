"""PAM stack harness: the proposed system-auth and lock-screen service, on Arch's real
libpam and service files and Omarchy 4.6's greetd services, with stub Himmelblau PAM and
NSS modules.

greetd signs a user in through omarchy-login (authenticate, account, setcred, session);
its autologin (initial_session) and its login screen (greetd-greeter, as `greeter`) skip
authenticate. Both services include greetd's own, which includes system-local-login.

Runs as root inside the image built by run.sh. Accounts:
  alice                local, password alice-pw
  root                 local, password root-pw
  greeter              local system account greetd runs its login screen as
  carol@example.test   Entra (resolved by the stub NSS module, shadow password "x")
  dave@example.test    Entra, shell not in /etc/shells
  homer                non-local, resolvable, unknown to Himmelblau; a systemd-homed
                       account (the homed stub accepts it when told to)
  ghost                resolvable by nothing
"""
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

CONTROL = Path('/etc/pamstub/control')
CALLS = Path('/run/pamstub/calls')
HOMED_CALLS = Path('/run/pamstub/homed-calls')
ENTRA = 'carol@example.test'
GREETER = 'greeter'
LOGIN = 'omarchy-login'
NOSHELL = 'dave@example.test'
HOMED = 'homer'
GHOST = 'ghost'
LOCK = 'omarchy-himmelblau-lock-password'
FAILURES = ('AUTH_ERR', 'IGNORE', 'USER_UNKNOWN', 'SERVICE_ERR', 'PERM_DENIED',
            'AUTHINFO_UNAVAIL', 'CRED_INSUFFICIENT')

# Services and the PAM stages each one defines.
SERVICES = {
    'login': ('auth', 'account', 'session'),
    LOGIN: ('auth', 'account', 'setcred', 'session'),
    'sshd': ('auth', 'account', 'session'),
    'sudo': ('auth', 'account', 'session'),
    'polkit-1': ('auth', 'account', 'session'),
    'passwd': ('auth', 'account'),
    LOCK: ('auth', 'account'),
}


class Run:
    def __init__(self, out):
        self.out = out
        self.results = dict(re.findall(r'^result (\S+) (\S+)$', out, re.M))
        self.prompts = re.findall(r'^prompt (.*)$', out, re.M)
        self.calls = CALLS.read_text().split('\n')[:-1] if CALLS.exists() else []

    def __getitem__(self, op):
        return self.results[op]

    def stub(self, stage=None):
        return [c for c in self.calls if stage is None or c.endswith(' ' + stage)]


def drive(service, user, *ops, answers='wrong-pw', uid=None, suid=False, tty=''):
    CALLS.write_text('')
    HOMED_CALLS.write_text('')
    command = ['/usr/local/bin/pamdrive-suid' if suid else '/usr/local/bin/pamdrive',
               service, user, *ops]
    if uid is not None:
        command = ['setpriv', f'--reuid={uid}', f'--regid={uid}', '--clear-groups'] + command
    out = subprocess.run(command, capture_output=True, text=True, timeout=60,
                         env={'PATH': '/usr/bin', 'PAMDRIVE_ANSWERS': answers,
                              'PAMDRIVE_TTY': tty}).stdout
    return Run(out)


def stub(**stages):
    """stub(carol='auth=SUCCESS account=SUCCESS') style control lines."""
    lines = []
    for key, spec in stages.items():
        user = {'carol': ENTRA, 'dave': NOSHELL, 'homer': HOMED, 'greeter': GREETER}[key]
        for item in spec.split():
            stage, result = item.split('=')
            lines.append(f'{user} {stage} {result}')
    CONTROL.write_text('\n'.join(lines) + '\n')


ALL_OK = 'auth=SUCCESS account=SUCCESS prelim=SUCCESS update=SUCCESS session=SUCCESS'
HOMED_OK = ' '.join('homed-' + item for item in ALL_OK.split())


def tally(user):
    # Check first: `faillock --user` creates a missing tally file as a side effect.
    if not (Path('/run/faillock') / user).exists():
        return 0
    out = subprocess.run(['faillock', '--user', user], capture_output=True, text=True).stdout
    return len(re.findall(r'^\d{4}-\d\d-\d\d ', out, re.M))


class StackTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        CALLS.parent.mkdir(mode=0o1777, exist_ok=True)
        CALLS.parent.chmod(0o1777)
        for log in (CALLS, HOMED_CALLS):
            log.write_text('')
            log.chmod(0o666)
        CONTROL.write_text('')
        shutil.rmtree('/run/faillock', ignore_errors=True)
        Path('/etc/nologin').unlink(missing_ok=True)
        subprocess.run(['chpasswd'], input='alice:alice-pw\nroot:root-pw\n', text=True, check=True)

    def assertRefused(self, run, op, msg=None):
        self.assertIn(op, run.results, run.out)
        self.assertNotEqual(run[op], 'SUCCESS', msg or run.out)


class LocalAccounts(StackTest):
    def test_local_accounts_never_reach_himmelblau(self):
        stub(carol=ALL_OK)
        for service, stages in SERVICES.items():
            for user, password in (('alice', 'alice-pw'), ('root', 'root-pw')):
                with self.subTest(service=service, user=user):
                    run = drive(service, user, *stages, answers=password, tty='tty1')
                    for stage in stages:
                        self.assertEqual(run[stage], 'SUCCESS', run.out)
                    self.assertEqual(run.calls, [])

    def test_local_wrong_password_is_refused_without_himmelblau(self):
        run = drive('sudo', 'alice', 'auth')
        self.assertRefused(run, 'auth')
        self.assertEqual(run.calls, [])

    def test_local_password_change_never_reaches_himmelblau(self):
        run = drive('passwd', 'alice', 'chauthtok', answers='new-alice-pw')
        self.assertEqual(run['chauthtok'], 'SUCCESS', run.out)
        self.assertEqual(run.calls, [])


class EntraAccounts(StackTest):
    def test_success_in_every_service_and_stage(self):
        stub(carol=ALL_OK)
        for service, stages in SERVICES.items():
            with self.subTest(service=service):
                run = drive(service, ENTRA, *stages)
                for stage in stages:
                    self.assertEqual(run[stage], 'SUCCESS', run.out)
                # Entra success never falls through to pam_unix's password prompt.
                self.assertEqual(run.prompts, [], run.out)
                self.assertEqual(len(run.stub('auth')), 1, run.calls)

    def test_every_auth_failure_is_refused_and_counted(self):
        for result in FAILURES:
            for service in SERVICES:
                with self.subTest(service=service, result=result):
                    shutil.rmtree('/run/faillock', ignore_errors=True)
                    stub(carol=f'auth={result} account=SUCCESS')
                    run = drive(service, ENTRA, 'auth')
                    self.assertRefused(run, 'auth')
                    self.assertEqual(tally(ENTRA), 1)

    def test_every_account_failure_is_refused_after_successful_auth(self):
        for result in FAILURES + ('ACCT_EXPIRED',):
            for service, stages in SERVICES.items():
                with self.subTest(service=service, result=result):
                    stub(carol=f'auth=SUCCESS account={result}')
                    run = drive(service, ENTRA, 'auth', 'account')
                    self.assertEqual(run['auth'], 'SUCCESS', run.out)
                    self.assertRefused(run, 'account')

    def test_account_new_authtok_required_is_passed_to_the_application(self):
        stub(carol='auth=SUCCESS account=NEW_AUTHTOK_REQD')
        run = drive(LOGIN, ENTRA, 'auth', 'account')
        self.assertEqual(run['account'], 'NEW_AUTHTOK_REQD', run.out)

    def test_success_resets_the_failure_tally(self):
        stub(carol='auth=AUTH_ERR')
        for _ in range(3):
            drive('sudo', ENTRA, 'auth')
        self.assertEqual(tally(ENTRA), 3)
        stub(carol='auth=SUCCESS')
        self.assertEqual(drive('sudo', ENTRA, 'auth')['auth'], 'SUCCESS')
        self.assertEqual(tally(ENTRA), 0)

    def test_session_failure_does_not_block_the_session(self):
        for result in FAILURES:
            for service in ('login', LOGIN, 'sshd', 'sudo', 'polkit-1'):
                with self.subTest(service=service, result=result):
                    stub(carol=f'auth=SUCCESS account=SUCCESS session={result}')
                    run = drive(service, ENTRA, 'auth', 'account', 'session')
                    self.assertEqual(run['session'], 'SUCCESS', run.out)
                    self.assertEqual(len(run.stub('session')), 1, run.calls)


class PasswordChange(StackTest):
    RESULTS = ('SUCCESS',) + FAILURES + ('NEW_AUTHTOK_REQD',)

    def test_both_passes_must_succeed(self):
        for prelim in self.RESULTS:
            for update in self.RESULTS:
                with self.subTest(prelim=prelim, update=update):
                    stub(carol=f'prelim={prelim} update={update}')
                    run = drive('passwd', ENTRA, 'chauthtok', answers='new-pw')
                    if (prelim, update) == ('SUCCESS', 'SUCCESS'):
                        self.assertEqual(run['chauthtok'], 'SUCCESS', run.out)
                    else:
                        self.assertRefused(run, 'chauthtok')
                    # No pam_unix "New password" prompt in the update pass. (pam_unix's
                    # preliminary check as root doesn't prompt, so this alone doesn't
                    # prove pam_unix never ran; the homed test below covers bypasses.)
                    self.assertEqual(run.prompts, [], run.out)
                    expected = ['passwd carol@example.test prelim']
                    if prelim == 'SUCCESS':
                        expected.append('passwd carol@example.test update')
                    self.assertEqual(run.calls, expected)

    def test_non_entra_non_local_accounts_are_refused(self):
        stub(homer=HOMED_OK)
        for user in (HOMED, GHOST):
            with self.subTest(user=user):
                run = drive('passwd', user, 'chauthtok', answers='new-pw')
                self.assertRefused(run, 'chauthtok')
                self.assertEqual(run.prompts, [], run.out)


class NonLocalUnknown(StackTest):
    def test_homed_shaped_and_unknown_names_are_refused(self):
        stub(homer=HOMED_OK)  # Even when systemd-homed would accept the account.
        for user in (HOMED, GHOST):
            for service in SERVICES:
                with self.subTest(service=service, user=user):
                    run = drive(service, user, 'auth')
                    self.assertRefused(run, 'auth')
                    run = drive(service, user, 'account')
                    self.assertRefused(run, 'account')

    def test_unresolvable_names_get_no_tally(self):
        for _ in range(3):
            drive('sudo', GHOST, 'auth')
        self.assertEqual(tally(GHOST), 0)
        for _ in range(3):
            drive('sudo', HOMED, 'auth')
        self.assertEqual(tally(HOMED), 3)


class Lockout(StackTest):
    def lock_out(self, user, service='sudo'):
        stub(carol='auth=AUTH_ERR')
        for _ in range(10):
            self.assertRefused(drive(service, user, 'auth'), 'auth')
        self.assertEqual(tally(user), 10)

    def test_locked_entra_account_never_reaches_himmelblau(self):
        self.lock_out(ENTRA)
        stub(carol='auth=SUCCESS account=SUCCESS')
        for service in SERVICES:
            with self.subTest(service=service):
                run = drive(service, ENTRA, 'auth')
                self.assertRefused(run, 'auth')
                self.assertEqual(run.stub('auth'), [])
                self.assertEqual(run.prompts, [], run.out)

    def test_reset_unlocks(self):
        self.lock_out(ENTRA)
        subprocess.run(['faillock', '--user', ENTRA, '--reset'], check=True)
        stub(carol='auth=SUCCESS')
        self.assertEqual(drive('sudo', ENTRA, 'auth')['auth'], 'SUCCESS')

    def test_local_account_locks_too(self):
        for _ in range(10):
            drive('sudo', 'alice', 'auth')
        run = drive('sudo', 'alice', 'auth', answers='alice-pw')
        self.assertRefused(run, 'auth')

    def test_root_never_locks(self):
        for _ in range(12):
            drive('sudo', 'root', 'auth')
        self.assertEqual(drive('sudo', 'root', 'auth', answers='root-pw')['auth'], 'SUCCESS')

    @unittest.skipIf(os.environ.get('PAM_STACK_FAST'), 'PAM_STACK_FAST set')
    def test_lock_expires_after_120_seconds(self):
        self.lock_out(ENTRA)
        stub(carol='auth=SUCCESS')
        self.assertRefused(drive('sudo', ENTRA, 'auth'), 'auth')
        time.sleep(121)
        self.assertEqual(drive('sudo', ENTRA, 'auth')['auth'], 'SUCCESS')


class LoginChecks(StackTest):
    def test_nologin_refuses_entra_before_himmelblau(self):
        stub(carol=ALL_OK)
        Path('/etc/nologin').write_text('maintenance\n')
        for service in ('login', LOGIN, 'sshd'):
            with self.subTest(service=service):
                run = drive(service, ENTRA, 'auth')
                self.assertRefused(run, 'auth')
                self.assertEqual(run.calls, [])
                run = drive(service, 'root', 'auth', answers='root-pw', tty='tty1')
                self.assertEqual(run['auth'], 'SUCCESS', run.out)

    def test_shell_check_refuses_entra_that_himmelblau_accepts(self):
        stub(dave=ALL_OK)
        for service in ('login', LOGIN, 'sshd'):
            with self.subTest(service=service):
                self.assertRefused(drive(service, NOSHELL, 'auth'), 'auth')


class Su(StackTest):
    """Arch's su authenticates with pam_unix directly and has no system-auth account or
    session stage, so Himmelblau is never involved in either direction."""

    def test_su_to_entra_account_fails_without_himmelblau(self):
        stub(carol=ALL_OK)
        run = drive('su', ENTRA, 'auth', uid=1000, suid=True)
        self.assertRefused(run, 'auth')
        self.assertEqual(run.calls, [])

    def test_root_su_to_entra_account_skips_himmelblau_account_and_session(self):
        stub(carol='auth=AUTH_ERR account=PERM_DENIED session=SERVICE_ERR')
        run = drive('su', ENTRA, 'auth', 'account', 'session')
        self.assertEqual((run['auth'], run['account'], run['session']),
                         ('SUCCESS', 'SUCCESS', 'SUCCESS'), run.out)
        self.assertEqual(run.calls, [])


class GuardErrors(StackTest):
    """pam_localuser can't read /etc/passwd: every stage dies before Himmelblau."""

    def setUp(self):
        super().setUp()
        stub(carol=ALL_OK)
        os.rename('/etc/passwd', '/etc/passwd.moved')

    def tearDown(self):
        os.rename('/etc/passwd.moved', '/etc/passwd')

    def test_every_stage_dies_and_himmelblau_is_never_called(self):
        cases = [(service, stage) for service, stages in SERVICES.items() for stage in stages]
        cases.append(('passwd', 'chauthtok'))
        for service, stage in cases:
            with self.subTest(service=service, stage=stage):
                run = drive(service, ENTRA, stage)
                # pam_localuser's setcred always succeeds; setcred grants nothing.
                if stage != 'setcred':
                    self.assertRefused(run, stage)
                self.assertEqual(run.calls, [])


class AsCallingUser(StackTest):
    """The lock screen runs as the locked user; sudo is setuid root."""

    def test_lock_screen_as_local_user(self):
        run = drive(LOCK, 'alice', 'auth', answers='alice-pw', uid=1000)
        self.assertEqual(run['auth'], 'SUCCESS', run.out)
        self.assertEqual(run.calls, [])

    def test_lock_screen_as_entra_user(self):
        stub(carol='auth=SUCCESS')
        run = drive(LOCK, ENTRA, 'auth', uid=50001)
        self.assertEqual(run['auth'], 'SUCCESS', run.out)
        stub(carol='auth=AUTH_ERR')
        self.assertRefused(drive(LOCK, ENTRA, 'auth', uid=50001), 'auth')

    def test_lock_screen_locks_out_after_a_normal_login(self):
        # A successful login runs `faillock authsucc` as root, which leaves a tally
        # file owned by the user (0660), so the lock screen, running as that user,
        # can count failures and `requisite` preauth stops further attempts.
        for user, uid, password in (('alice', 1000, 'alice-pw'), (ENTRA, 50001, 'x')):
            with self.subTest(user=user):
                stub(carol='auth=SUCCESS account=SUCCESS session=SUCCESS')
                login = drive(LOGIN, user, 'auth', 'account', 'setcred', 'session', answers=password)
                self.assertEqual(login['auth'], 'SUCCESS', login.out)
                self.assertEqual((Path('/run/faillock') / user).stat().st_uid, uid)
                stub(carol='auth=AUTH_ERR')
                for _ in range(10):
                    self.assertRefused(drive(LOCK, user, 'auth', uid=uid), 'auth')
                self.assertEqual(tally(user), 10)
                stub(carol='auth=SUCCESS')
                run = drive(LOCK, user, 'auth', answers=password, uid=uid)
                self.assertRefused(run, 'auth')
                self.assertEqual(run.stub('auth'), [])

    def test_autologin_leaves_the_lock_screen_without_lockout(self):
        # Why the companion refuses greetd autologin: initial_session never runs
        # pam_authenticate, so no `authsucc` creates the tally file and the lock screen
        # can't record failures for that session (and an Entra user would get no token).
        login = drive(LOGIN, 'alice', 'account', 'setcred', 'session')
        self.assertEqual(login['account'], 'SUCCESS', login.out)
        self.assertEqual(login.prompts, [], login.out)
        self.assertEqual((login['setcred'], login['session']), ('SUCCESS', 'SUCCESS'), login.out)
        for _ in range(12):
            self.assertRefused(drive(LOCK, 'alice', 'auth', uid=1000), 'auth')
        self.assertEqual(tally('alice'), 0)

    def test_setuid_sudo(self):
        stub(carol='auth=SUCCESS account=SUCCESS')
        run = drive('sudo', 'alice', 'auth', 'account', answers='alice-pw', uid=1000, suid=True)
        self.assertEqual((run['auth'], run['account']), ('SUCCESS', 'SUCCESS'), run.out)
        run = drive('sudo', ENTRA, 'auth', 'account', uid=50001, suid=True)
        self.assertEqual((run['auth'], run['account']), ('SUCCESS', 'SUCCESS'), run.out)


class GreetdLoginScreen(StackTest):
    """greetd runs its login screen as `greeter` under greetd-greeter: account, setcred and
    session, never authenticate. It must never reach Himmelblau, so the login screen
    still starts when himmelblaud is down (every stub stage fails here)."""

    DOWN = ' '.join(f'{stage}=AUTHINFO_UNAVAIL' for stage in ('auth', 'setcred', 'account', 'session'))

    def test_greeter_session_never_reaches_himmelblau(self):
        stub(carol=self.DOWN, homer=self.DOWN, greeter=self.DOWN)
        run = drive('greetd-greeter', GREETER, 'account', 'setcred', 'session')
        self.assertEqual((run['account'], run['setcred'], run['session']),
                         ('SUCCESS', 'SUCCESS', 'SUCCESS'), run.out)
        self.assertEqual(run.calls, [])
        self.assertEqual(run.prompts, [], run.out)

    def test_local_sign_in_works_while_himmelblau_is_down(self):
        stub(carol=self.DOWN)
        run = drive(LOGIN, 'alice', 'auth', 'account', 'setcred', 'session', answers='alice-pw')
        self.assertEqual([run[op] for op in ('auth', 'account', 'setcred', 'session')], ['SUCCESS'] * 4, run.out)
        self.assertEqual(run.calls, [])

    def test_entra_sign_in_fails_closed_while_himmelblau_is_down(self):
        stub(carol=self.DOWN)
        run = drive(LOGIN, ENTRA, 'auth')
        self.assertRefused(run, 'auth')
        self.assertEqual(run.stub('auth'), ['omarchy-login carol@example.test auth'])
        self.assertEqual(tally(ENTRA), 1)


SYSTEM_AUTH = Path('/etc/pam.d/system-auth')
SYSTEM_LOGIN = Path('/etc/pam.d/system-login')
LOCK_FILE = Path('/etc/pam.d') / LOCK
GREETD_GREETER = Path('/etc/pam.d/greetd-greeter')
AAD_TOOL_AUTH = 'auth       sufficient   pam_himmelblau.so ignore_unknown_user set_authtok\n'

# Each mutant is a known-bad stack the suite must reject: (file, old, new, tests that must fail).
MUTANTS = {
    'aad-tool-layout': [
        (SYSTEM_AUTH, None, 'pristine/system-auth',
         ['Lockout.test_locked_entra_account_never_reaches_himmelblau']),
        (SYSTEM_LOGIN, '#%PAM-1.0\n', '#%PAM-1.0\n' + AAD_TOOL_AUTH,
         ['LoginChecks.test_nologin_refuses_entra_before_himmelblau']),
    ],
    'preauth-required': [
        (SYSTEM_AUTH, 'requisite                   pam_faillock.so      preauth',
         'required                    pam_faillock.so      preauth',
         ['Lockout.test_locked_entra_account_never_reaches_himmelblau']),
    ],
    'auth-guard-ignores-errors': [
        (SYSTEM_AUTH, 'auth       [success=1 perm_denied=ignore default=die]',
         'auth       [success=1 default=ignore]',
         ['GuardErrors.test_every_stage_dies_and_himmelblau_is_never_called']),
    ],
    'account-ignore-passes': [
        (SYSTEM_AUTH, '[success=ok default=die]', '[success=ok ignore=ignore default=die]',
         ['EntraAccounts.test_every_account_failure_is_refused_after_successful_auth']),
    ],
    'password-sufficient': [
        (SYSTEM_AUTH, '[success=done new_authtok_reqd=done default=die] pam_himmelblau.so',
         'sufficient pam_himmelblau.so',
         ['PasswordChange.test_non_entra_non_local_accounts_are_refused']),
    ],
    'session-guard-ignores-errors': [
        (SYSTEM_AUTH, 'session    [success=1 perm_denied=ignore default=die]',
         'session    [success=1 default=ignore]',
         ['GuardErrors.test_every_stage_dies_and_himmelblau_is_never_called']),
    ],
    'lock-passes-ignore-to-homed': [
        (LOCK_FILE, '[success=3 default=bad]     pam_himmelblau.so',
         '[success=3 ignore=ignore default=bad] pam_himmelblau.so',
         ['NonLocalUnknown.test_homed_shaped_and_unknown_names_are_refused']),
    ],
    # The login screen's auth stack is reached only through setcred (greetd never
    # authenticates the greeter), which the stub logs like every other stage.
    'greeter-setcred-reaches-himmelblau': [
        (GREETD_GREETER, 'auth      include   greetd\n',
         'auth      optional  pam_himmelblau.so\nauth      include   greetd\n',
         ['GreetdLoginScreen.test_greeter_session_never_reaches_himmelblau']),
    ],
    'lock-guard-0.5.3': [
        (LOCK_FILE, '[success=1 perm_denied=ignore default=die] pam_localuser.so',
         '[success=1 default=ignore] pam_localuser.so',
         ['GuardErrors.test_every_stage_dies_and_himmelblau_is_never_called']),
    ],
}


def run_mutants():
    """Apply each mutant and require its named tests to fail."""
    here = Path(__file__).parent
    survivors = []
    for name, edits in MUTANTS.items():
        saved = {path: path.read_text() for path, *_ in edits}
        tests = []
        try:
            for path, old, new, expect in edits:
                text = path.read_text()
                if old is None:
                    text = (here / new).read_text()
                    text = text.replace('#%PAM-1.0\n', '#%PAM-1.0\n' + AAD_TOOL_AUTH, 1)
                else:
                    assert text.count(old) == 1, (name, old)
                    text = text.replace(old, new)
                path.write_text(text)
                tests += expect or []
            result = subprocess.run([sys.executable, __file__, *tests],
                                    capture_output=True, text=True, timeout=1800)
            caught = result.returncode != 0
            print(f'mutant {name}: {"caught" if caught else "SURVIVED"}', flush=True)
            if not caught:
                survivors.append(name)
        finally:
            for path, text in saved.items():
                path.write_text(text)
    return survivors


if __name__ == '__main__':
    if sys.argv[1:] == ['--mutants']:
        sys.exit(1 if run_mutants() else 0)
    unittest.main()
