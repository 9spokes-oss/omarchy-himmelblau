#!/usr/bin/python3 -I
"""Explicit, experimental Omarchy/Himmelblau companion. No tenant operations."""
import argparse
import base64
import errno
import fcntl
import functools
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time

VERSION = '0.8.1'
ASSETS = Path('/usr/share/omarchy-himmelblau')
COMMAND_ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}
OMARCHY_ENV = {'OMARCHY_PATH': '/usr/share/omarchy'}
STATE = Path('/var/lib/omarchy-himmelblau/state.json')
SCHEMA = 1  # Persistent state format.
JOURNAL_FORMAT = 1
STOCK_PAM = Path('/etc/pam.d/omarchy-lock-password')
GUM = Path('/usr/bin/gum')  # Omarchy's prompts.
FLOATING_TERMINAL = '/usr/bin/omarchy-launch-floating-terminal-with-presentation'
PACMAN_LOCK = Path('/var/lib/pacman/db.lck')  # Exists while pacman runs a transaction.
HOOK_TIMEOUT = 30  # Seconds finish-upgrade's checks may hold up a pacman transaction.
SYSTEM_AUTH = Path('/etc/pam.d/system-auth')  # Owned: patched from its baseline (below).
SYSTEM_LOGIN = Path('/etc/pam.d/system-login')  # Watched: must stay pristine pambase.
# system-auth baselines: pristine pambase, or Omarchy's install-time lockout tuning of it
# (install/config/increase-lockout-limit.sh). The state's restore_kind names the one setup
# found; rollback restores it.
BASELINES = ('pambase', 'omarchy')
# Omarchy's two sed substitutions on system-auth, line by line.
OMARCHY_LOCKOUT = (
    (re.compile(rb'(auth\s+required\s+pam_faillock.so)\s+preauth.*'),
     rb'\1 preauth silent deny=10 unlock_time=120'),
    (re.compile(rb'(auth\s+\[default=die\]\s+pam_faillock.so)\s+authfail.*'),
     rb'\1 authfail deny=10 unlock_time=120'),
)
# Exactly the lines `aad-tool configure-pam` 4.0.8 adds to each pambase file.
AAD_TOOL_LINES = (
    b'auth\tsufficient\tpam_himmelblau.so ignore_unknown_user set_authtok\n',
    b'account\t[success=ok auth_err=die default=ignore]\tpam_himmelblau.so ignore_unknown_user\n',
    b'password\tsufficient\tpam_himmelblau.so ignore_unknown_user set_authtok\n',
    b'session\toptional\tpam_himmelblau.so\n',
)
PAM = Path('/etc/pam.d/omarchy-himmelblau-lock-password')
LOCK = Path('/usr/share/omarchy/shell/plugins/lock/Service.qml')
CONFIG = Path('/etc/himmelblau/himmelblau.conf')
# Omarchy 4.6's login: greetd. omarchy-system-login rewrites /etc/greetd/config.toml on a
# reset, at provisioning and on `omarchy system login`, autologin included, and refuses
# UPNs; Omarchy's greeter answers only PAM's first prompt. setup points greetd at the
# companion's own configuration instead (a unit drop-in), which runs the companion's copy
# of the login screen (login/generate.py) and signs nobody in at boot.
GREETD_CONFIG = Path('/etc/greetd/omarchy-himmelblau.toml')
GREETD_DROPIN = Path('/etc/systemd/system/greetd.service.d/90-omarchy-himmelblau.conf')
GREETD_EXEC = f'/usr/bin/greetd --config {GREETD_CONFIG}'
LOGIN = Path('/usr/lib/omarchy-himmelblau/login')
SPLASH = Path('/usr/share/omarchy/default/splash')
# Omarchy's files are pinned by hash, so either package may be the older one.
UPDATE_BOTH = 'Update Omarchy and omarchy-himmelblau'
GREETD_CONFIG_CONTENT = b'''# omarchy-himmelblau's greetd configuration, managed by omarchy-himmelblau setup.
# greetd.service.d/90-omarchy-himmelblau.conf points greetd here: config.toml, which
# omarchy-system-login writes, is not read. No initial_session: nobody is signed in at
# boot without authenticating.

[terminal]
vt = 1
text_mode = false

[general]
service = "omarchy-login"

[default_session]
command = "/usr/lib/omarchy-himmelblau/login/greeter --ask-user"
user = "greeter"
'''
GREETD_DROPIN_CONTENT = f'''# Managed by omarchy-himmelblau setup: greetd reads the companion's configuration,
# not the config.toml omarchy-system-login writes, so a reset, provisioning or
# `omarchy system login` can't bring back autologin or a login screen without Entra
# sign-in. omarchy-himmelblau rollback removes it.
[Service]
ExecStart=
ExecStart={GREETD_EXEC}
'''.encode()
# Omarchy's omarchy-settings copies its own nsswitch.conf over this one on every install
# or upgrade, dropping the himmelblau sources the himmelblau package added.
NSSWITCH = Path('/etc/nsswitch.conf')
NSS_MODULE = Path('/usr/lib/libnss_himmelblau.so.2')
NSS_DATABASES = ('passwd', 'group', 'shadow')
SERVICES = ('himmelblaud.service', 'himmelblaud-tasks.service')
SUDOERS = Path('/etc/sudoers.d/90-himmelblau-user')
RECOVERY_ACCOUNT = Path('/etc/omarchy-himmelblau/recovery-account')
PIN_PAM = Path('/etc/pam.d/omarchy-himmelblau-pin-change')
PIN_PAM_CONTENT = (b'# Dedicated current-user PIN replacement; no session unlock.\n'
                   b'account [success=ok default=die] pam_himmelblau.so\n'
                   b'password required pam_himmelblau.so\n')
LOCAL_PASSWD = Path('/etc/passwd')
CONFIG_LAYERS = (Path('/usr/lib/himmelblau/himmelblau.conf'), Path('/run/himmelblau/himmelblau.conf'))
SERVER_CONFIG = Path('/var/cache/himmelblaud/himmelblau.conf')
CACHE_ALIAS = Path('/var/cache/himmelblaud')
CACHE_TARGET = Path('/var/cache/private/himmelblaud')
SOCKET = Path('/run/himmelblaud/socket')
SELF = '/usr/bin/omarchy-himmelblau'
PACKAGED_PLUGIN = Path('/usr/share/omarchy-himmelblau/lock-plugin')
ROOT_UID = 0


class Error(RuntimeError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(argv, *, env=COMMAND_ENV, timeout=30, check=True, **kwargs):
    """Run a fixed-path command with a clean environment; output is always captured."""
    return subprocess.run(argv, check=check, capture_output=True, env=env, cwd='/',
                          timeout=timeout, **kwargs)


def safe(path):
    """Reject symlinks anywhere in a path, including existing parent directories."""
    path = Path(path)
    for part in [path, *path.parents]:
        if part.is_symlink():
            raise Error(f'Symlink refused: {part}')
    if path.exists() and not path.is_file():
        raise Error(f'Expected regular file: {path}')
    return path


def read(path):
    path = safe(path)
    return path.read_bytes() if path.exists() else None


def fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def ensure_directory(path, mode=0o700):
    missing = []
    cursor = path
    while not cursor.exists():
        missing.append(cursor)
        cursor = cursor.parent
    for directory in reversed(missing):
        safe(directory / '.guard')
        directory.mkdir(mode=mode)
        fsync_directory(directory.parent)


def unlink_durable(path, missing_ok=False):
    safe(path).unlink(missing_ok=missing_ok)
    if path.parent.exists():
        fsync_directory(path.parent)


def atomic(path, data, mode, uid=None, gid=None):
    """Replace path with data. Owner and mode are set on the temporary inode before it
    is synced and renamed, so the target is never visible with partial metadata."""
    path = safe(path)
    ensure_directory(path.parent)
    safe(path)
    fd, name = tempfile.mkstemp(prefix='.himmelblau-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as output:
            if uid is not None:
                os.fchown(output.fileno(), uid, gid)
            os.fchmod(output.fileno(), mode)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        no_extended_acl(Path(name))  # An inherited default ACL would outlive the journal.
        os.replace(name, path)
        fsync_directory(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def create_exclusive(path, data, mode):
    """Create path with data, failing if it already exists (never replaces)."""
    path = safe(path)
    fd, name = tempfile.mkstemp(prefix='.himmelblau-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as output:
            os.fchmod(output.fileno(), mode)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(name, path)
        except FileExistsError:
            raise Error(f'Another root transaction journal exists ({path}); run recover') from None
    finally:
        os.unlink(name)
    fsync_directory(path.parent)


_MANIFESTS = {}


def manifest(name):
    """Return one validated entry of patches.json, parsed once per assets directory."""
    path = ASSETS / 'patches.json'
    if path not in _MANIFESTS:
        try:
            _MANIFESTS[path] = json.loads(path.read_text())
        except ValueError:
            raise Error(f'Invalid {path}') from None
    entries = _MANIFESTS[path]
    entry = entries.get(name) if isinstance(entries, dict) else None
    if name == 'fixed-plugin':
        required = {'id': str, 'files': dict, 'upstream': dict}
    elif name == 'pambase':
        required = {}  # Supported releases by version; pambase_release() checks each.
    elif name == 'releases':
        required = {}  # Older releases by version; older_release() checks each.
    else:
        required = {'filename': str, 'before': str, 'after': str}
    if not isinstance(entry, dict) or any(not isinstance(entry.get(key), kind)
                                          for key, kind in required.items()):
        raise Error(f'Invalid {path} entry: {name}')
    return entry


def older_release(version):
    """What an older release, listed in patches.json, wrote for each output upgrade may
    rewrite; None for any other version."""
    entry = manifest('releases').get(version) if version != VERSION else None
    if entry is None:
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get('lock-pam'), str):
        raise Error(f'Invalid {ASSETS / "patches.json"} release entry: {version}')
    return entry


def patch_source(name, data):
    info = manifest(name)
    actual = digest(data)
    if actual == info['after']:
        return data  # Known patched source: adopt, never pretend it was pristine.
    if actual != info['before']:
        raise Error(f'Unsupported upstream source for {name}; refusing drift. {UPDATE_BOTH}')
    with tempfile.TemporaryDirectory(prefix='omarchy-himmelblau-') as work:
        target = Path(work) / info['filename']
        target.write_bytes(data)
        run(['/usr/bin/patch', '--batch', '--fuzz=0', '-p1', '-d', work],
            input=(ASSETS / (name + '.patch')).read_bytes())
        result = target.read_bytes()
    if digest(result) != info['after']:
        raise Error(f'Unexpected patch result: {name}')
    return result


def identity(domain, user):
    domain = domain.lower()
    label = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    if len(domain) > 253 or not re.fullmatch(rf'(?:{label}\.)+[a-z]{{2,63}}', domain):
        raise Error('Invalid DNS domain')
    local = r'[A-Za-z0-9][A-Za-z0-9._+\-]{0,127}'
    if len(user) > 256 or not re.fullmatch(local + '@' + re.escape(domain), user, re.I):
        raise Error('User must be a UPN in the selected domain')
    return domain, user.lower()


INI_SECTION = re.compile(r'^\s*\[([^]]+)\]\s*(?:[#;].*)?$')
INI_KEY = re.compile(r'^\s*([a-zA-Z_]+)\s*=\s*(.*?)\s*$')


def ini_lines(text):
    """Yield (line index, section, key, value); key and value are None on a section header."""
    section = None
    for index, line in enumerate(text.splitlines()):
        line = line.strip()
        if match := INI_SECTION.match(line):
            section = match[1].lower()
            yield index, section, None, None
        elif match := INI_KEY.match(line):
            value = re.split(r'\s+[;#]', match[2], maxsplit=1)[0].strip()
            yield index, section, match[1].lower(), value


def managed_keys(domain, user, apply_policy):
    return {'domain': domain, 'pam_allow_groups': user,
            'apply_policy': str(apply_policy).lower(), 'use_etc_skel': 'true'}


def validate_scope(data, domain, user, apply_policy=False):
    # Himmelblau unions pam_allow_groups from ALL sections, not only global.
    wanted = managed_keys(domain, user, apply_policy)
    for _, _, key, value in ini_lines((data or b'').decode()):
        if key in wanted and value.lower() != wanted[key].lower():
            raise Error(f'Himmelblau configuration sets a conflicting {key}')
        if key == 'domains' and any(item.strip() != domain for item in value.lower().split(',')):
            raise Error('Additional configured domains require manual scope review')


def read_generated_config():
    # systemd DynamicUser CacheDirectory uses a root-owned public alias pointing
    # into root:root 0700 private storage. This exception is read-only and exact.
    if not CACHE_ALIAS.is_symlink():
        return read(SERVER_CONFIG)
    if SERVER_CONFIG.parent != CACHE_ALIAS:
        raise Error('Unexpected generated configuration location')
    alias = CACHE_ALIAS.lstat()
    if (alias.st_uid, alias.st_gid) != (0, 0) or os.readlink(CACHE_ALIAS) != 'private/himmelblaud':
        raise Error('Untrusted systemd cache alias')
    if CACHE_ALIAS.resolve(strict=True) != CACHE_TARGET:
        raise Error('Unexpected systemd cache alias target')
    safe(CACHE_TARGET / '.guard')  # No alias or symlink in the canonical path.
    private = CACHE_TARGET.parent.lstat()
    target = CACHE_TARGET.lstat()
    if ((private.st_uid, private.st_gid) != (0, 0)
            or stat.S_IMODE(private.st_mode) != 0o700
            or not stat.S_ISDIR(private.st_mode)):
        raise Error('Unsafe systemd private cache directory')
    # Outside the service namespace, idmapped DynamicUser storage is nobody.
    if ((target.st_uid, target.st_gid) not in ((0, 0), (65534, 65534))
            or stat.S_IMODE(target.st_mode) & 0o022
            or not stat.S_ISDIR(target.st_mode)):
        raise Error('Unsafe systemd cache target ownership/mode')
    return read(CACHE_TARGET / SERVER_CONFIG.name)


def configuration_scope(domain, user, apply_policy=False):
    current = read(CONFIG)
    parent = CONFIG.parent
    if (not parent.is_dir() or parent.stat().st_uid != os.geteuid()
            or stat.S_IMODE(parent.stat().st_mode) != 0o755):
        raise Error(f'{parent} must be an existing root-owned 0755 directory')
    if current is not None:
        metadata = CONFIG.stat()
        if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o644:
            raise Error(f'{CONFIG} must be root-owned 0644')
    # The local main file supersedes vendor/runtime mains, but drop-ins merge.
    # Supporting arbitrary operator drop-in precedence is deliberately out of scope.
    for layer in (*CONFIG_LAYERS, CONFIG):
        directory = Path(str(layer) + '.d')
        safe(directory / '.guard')
        if directory.exists() and any(directory.glob('*.conf')):
            raise Error(f'Unsupported Himmelblau drop-in configuration: {directory}')
    server = read_generated_config()
    if server is not None:
        validate_scope(server, domain, user, apply_policy)
    validate_scope(read(CONFIG), domain, user, apply_policy)


def managed_config(data, domain, user, apply_policy=False):
    """Preserve existing text/settings; refuse conflicting explicit managed keys."""
    validate_scope(data, domain, user, apply_policy)
    text = (data or b'').decode()
    wanted = managed_keys(domain, user, apply_policy)
    lines = text.splitlines(keepends=True)
    previous = None
    global_seen = False
    found = set()
    insert = len(lines)
    for index, section, key, value in ini_lines(text):
        if key is None:
            if previous == 'global':
                insert = index
            previous = section
            if section == 'global':
                if global_seen:
                    raise Error('Duplicate global configuration section')
                global_seen = True
        elif section == 'global' and key in wanted:
            if key in found:
                raise Error(f'Duplicate managed key: {key}')
            found.add(key)
            if value.lower() != wanted[key].lower():
                raise Error(f'Conflicting existing Himmelblau key: {key}')
    extra = ''.join(f'{key} = {value}\n' for key, value in wanted.items() if key not in found)
    if not global_seen:
        return (text.rstrip() + '\n\n[global]\n' + extra).lstrip('\n').encode()
    if not extra:
        return data
    # Keep a missing final newline from joining two settings.
    if insert and not lines[insert - 1].endswith('\n'):
        lines[insert - 1] += '\n'
    lines.insert(insert, '# omarchy-himmelblau: explicit single-account scope\n' + extra)
    return ''.join(lines).encode()


def administrator(user):
    try:
        account = pwd.getpwnam(user)
    except KeyError:
        raise Error(f'{user} does not resolve through NSS; check that himmelblaud is running '
                    f'and {CONFIG} sets its domain') from None
    try:
        canonical = pwd.getpwnam(account.pw_name)
        reverse = pwd.getpwuid(account.pw_uid)
    except KeyError:
        # Before its first sign-in, Himmelblau answers a forward lookup with a computed
        # entry but not the reverse one.
        raise Error(f'{user} has not signed in on this machine yet: run '
                    f'"aad-tool auth-test --name {user}" once, then retry') from None
    name, uid = account.pw_name, account.pw_uid
    reserved = ('ALL', 'DEFAULTS', 'USER_ALIAS', 'RUNAS_ALIAS', 'HOST_ALIAS', 'CMND_ALIAS', 'ROOT')
    if (uid < 1000 or name.upper() in reserved
            or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.@-]{0,255}', name)):
        raise Error('Refusing system UID or unsafe canonical sudo principal')
    if ((canonical.pw_name, canonical.pw_uid) != (name, uid)
            or (reverse.pw_name, reverse.pw_uid) != (name, uid)):
        raise Error('NSS principal round-trip mismatch; admin authorization refused')
    for line in LOCAL_PASSWD.read_text().splitlines():
        fields = line.split(':')
        if len(fields) > 2 and (fields[2] == str(uid)
                                or fields[0].lower() in {user.lower(), name.lower()}):
            raise Error('Admin NSS identity collides with a local passwd account')
    # Lookup consistency detects current drift; it cannot prove global NSS uniqueness.
    return {'requested_upn': user, 'canonical_name': name, 'uid': uid}


def admin_rule(principal):
    return ('# Explicit canonical NSS principal; password/PIN required.\n'
            f'"{principal["canonical_name"]}" ALL=(ALL:ALL) ALL\n').encode()


def validate_sudo_rule(content):
    with tempfile.NamedTemporaryFile() as candidate:
        candidate.write(content)
        candidate.flush()
        run(['/usr/bin/visudo', '-cf', candidate.name])


def identity_file(principal):
    fields = (principal['requested_upn'], principal['canonical_name'], principal['uid'])
    return ''.join(f'{field}\n' for field in fields).encode('ascii')


def recovery_parent():
    safe(RECOVERY_ACCOUNT)
    parent = RECOVERY_ACCOUNT.parent
    if (not parent.is_dir() or parent.stat().st_uid != os.geteuid()
            or stat.S_IMODE(parent.stat().st_mode) != 0o755):
        raise Error('Recovery policy directory must already be root-owned 0755')


def saved_identity(state):
    principal = administrator(state['user'])
    if state['identity'] != principal:
        raise Error('Saved identity no longer matches NSS')
    return principal


def check_identity(state):
    principal = saved_identity(state)
    recovery_parent()
    if read(RECOVERY_ACCOUNT) != identity_file(principal):
        raise Error('Recovery principal policy missing or drifted')
    metadata = RECOVERY_ACCOUNT.stat()
    if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o644:
        raise Error('Recovery principal policy permission drift')
    return principal


def check_admin_identity(state):
    if state['admin'] and read(SUDOERS) != admin_rule(saved_identity(state)):
        raise Error('Canonical admin rule drift')


def root_required():
    if os.geteuid() != 0:
        raise Error('Run this command as root')


def user_required():
    if os.geteuid() == 0:
        raise Error('Run this command as the desktop user, not root')


def journal_path():
    return STATE.parent / 'transaction.json'


_lock_depth = 0


def exclusive(function):
    """Hold an exclusive lock on the state directory for a whole root command, so two
    commands can never plan or apply changes concurrently. Nested calls reuse it."""
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        global _lock_depth
        if _lock_depth:
            _lock_depth += 1
            try:
                return function(*args, **kwargs)
            finally:
                _lock_depth -= 1
        prepare_state_directory()
        fd = os.open(STATE.parent / '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or (metadata.st_uid, metadata.st_gid) != owner():
                raise Error('Unsafe state lock file')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Error('Another omarchy-himmelblau root command is running') from None
            _lock_depth = 1
            try:
                return function(*args, **kwargs)
            finally:
                _lock_depth = 0
        finally:
            os.close(fd)
    return wrapper


def root_command_running():
    """Whether another command holds exclusive()'s lock. Creates nothing. A command that
    starts right after this answer is setup's PACMAN_LOCK check's to refuse."""
    try:
        fd = os.open(STATE.parent / '.lock', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def owner():
    """Owner of every file and directory the companion writes (root in production)."""
    return os.geteuid(), os.getegid()


def check_state_directory(*, allow_journal=False):
    """Every root command starts here. The state directory is private and holds only
    state.json, transaction.json and atomic() temporary files; a pending journal
    blocks everything except recover."""
    directory = STATE.parent
    if directory.is_symlink():
        raise Error('Symlink state directory refused')
    if not directory.exists():
        return
    check_state_ancestors(directory)
    metadata = directory.stat()
    if (metadata.st_uid, metadata.st_gid) != owner() or stat.S_IMODE(metadata.st_mode) != 0o700:
        raise Error('Unsafe state directory ownership/mode')
    for path in directory.iterdir():
        if path.suffix == '.json' and path.name not in (STATE.name, journal_path().name):
            raise Error(f'Unexpected file in state directory: {path}')
    if not allow_journal and (journal_path().exists() or journal_path().is_symlink()):
        raise Error(f'Interrupted root transaction ({journal_path()}); run recover first')


def check_state_file():
    metadata = STATE.stat()
    if (metadata.st_uid, metadata.st_gid) != owner() or stat.S_IMODE(metadata.st_mode) != 0o600:
        raise Error('Unsafe state ownership/mode')


def load_state(any_version=False):
    """Load schema-1 state. Only rollback and upgrade accept a state from another version."""
    check_state_directory()
    data = read(STATE)
    if data is None:
        raise Error('No root setup state; run setup first')
    check_state_file()
    state = check_state(parse_json(data, STATE))
    if not any_version and state['version'] != VERSION:
        if older_release(state['version']) is not None:
            raise Error(f'State was written by companion {state["version"]}, not {VERSION}; '
                        'run upgrade')
        raise Error(f'State was written by companion {state["version"]}, not {VERSION}; '
                    'sudo omarchy-himmelblau upgrade says how to move it')
    return state


def parse_json(data, path):
    try:
        return json.loads(data)
    except ValueError:
        raise Error(f'Invalid JSON: {path}') from None


def check_state(state):
    """Raise Error unless root state is schema 1 with every field the root commands index."""
    def canonical(path):
        # Absolute, with no '.', '..', repeated or leading '//' components: one spelling per file.
        return type(path) is str and path.startswith('/') and not path.startswith('//') \
            and os.path.normpath(path) == path
    def valid_entry(entry):
        if not isinstance(entry, dict) or 'restore' not in entry or not canonical(entry.get('path')):
            return False
        fields = {'path': str, 'after': str, 'mode': int, 'restore_kind': str}
        if entry['restore'] is not None:
            fields.update(restore=str, restore_mode=int, restore_uid=int, restore_gid=int)
        if not all(type(entry.get(key)) is kind for key, kind in fields.items()):
            return False
        # system-auth alone rolls back to its baseline, never to its pre-setup bytes, and
        # never to metadata a non-root user could write.
        if Path(entry['path']) == SYSTEM_AUTH:
            return (entry['restore_kind'] in BASELINES and entry['restore'] is not None
                    and entry['mode'] == 0o644
                    and safe_pam_metadata(entry['restore_mode'], entry['restore_uid'],
                                          entry['restore_gid']))
        return entry['restore_kind'] == 'original'
    def valid_watched(entry):
        return (isinstance(entry, dict) and canonical(entry.get('path'))
                and all(type(entry.get(key)) is str for key in ('path', 'sha256', 'pambase')))
    fields = {'version': str, 'domain': str, 'user': str, 'admin': bool, 'apply_policy': bool,
              'identity': dict, 'files': list, 'pambase': str, 'watched': list}
    if not isinstance(state, dict):
        raise Error(f'Invalid state file: {STATE}')
    if 'schema' not in state:
        raise Error(f'Invalid state file: {STATE}; it predates this companion. '
                    'Roll back with the companion that wrote it, or restore a snapshot')
    if type(state['schema']) is not int:
        raise Error(f'Invalid state file: {STATE}')
    if state['schema'] != SCHEMA:
        raise Error(f'Unsupported state schema {state["schema"]}: {STATE}')
    if not (all(type(state.get(key)) is kind for key, kind in fields.items())
            and all(valid_entry(entry) for entry in state['files'])
            and sum(Path(entry['path']) == SYSTEM_AUTH for entry in state['files']) == 1
            # Exactly system-login, for the recorded release: an empty list would watch nothing.
            and len(state['watched']) == 1 and valid_watched(state['watched'][0])
            and Path(state['watched'][0]['path']) == SYSTEM_LOGIN
            and state['watched'][0]['pambase'] == state['pambase']):
        raise Error(f'Invalid state file: {STATE}')
    # One entry per managed path, and none watched: rollback writes every managed path.
    managed = [Path(entry['path']) for entry in state['files']]
    if len(set(managed)) != len(managed) or set(managed) & {Path(entry['path'])
                                                            for entry in state['watched']}:
        raise Error(f'Invalid state file: {STATE}')
    return state


def check_state_ancestors(path):
    for parent in path.parents:
        metadata = parent.stat()
        if metadata.st_uid not in (0, os.geteuid()) or stat.S_IMODE(metadata.st_mode) & 0o022:
            raise Error('Unsafe state ancestor ownership/mode')


def serialize_state(state):
    return (json.dumps(state, indent=2) + '\n').encode()


def prepare_state_directory():
    # The state directory holds rollback bytes of root configuration: root only.
    if STATE.parent.is_symlink():
        raise Error('Symlink state directory refused')
    ensure_directory(STATE.parent)
    check_state_ancestors(STATE.parent)
    metadata = STATE.parent.stat()
    if (metadata.st_uid, metadata.st_gid) != owner() or stat.S_IMODE(metadata.st_mode) != 0o700:
        raise Error('State directory must be owned by current root and mode 0700')


def save_state(state):
    prepare_state_directory()
    atomic(STATE, serialize_state(state), 0o600)


def snapshot(paths):
    """Each path's file record (bytes, owner and mode) or None, taken before a command's
    checks: transact(expected=...) refuses to start if any has changed since."""
    return {Path(path): file_record(Path(path)) for path in paths}


def refuse_changed(expected, operation):
    """Everything a change was checked against must still be as snapshot() found it."""
    for path, record in expected.items():
        if file_record(path) != record:
            raise Error(f'{path} changed while {operation} was checking it; nothing was '
                        f'written: review it, then run {operation} again')


def root_targets(state):
    """Every file repair or rollback may write or delete."""
    return [*(Path(entry['path']) for entry in state['files']), SYSTEM_LOGIN,
            *map(pacnew, (SYSTEM_AUTH, SYSTEM_LOGIN))]


def planned(path, data, mode):
    """A managed-file change: what to write, and the file's current bytes as its rollback target."""
    before = read(path)
    if before == data:
        return None
    entry = {'path': str(path), 'after': digest(data), 'mode': mode, 'restore': None,
             'restore_mode': None, 'restore_uid': None, 'restore_gid': None,
             'restore_kind': 'original', 'data': data}
    if before is not None:
        metadata = path.stat()
        entry.update(restore=base64.b64encode(before).decode(),
                     restore_mode=stat.S_IMODE(metadata.st_mode),
                     restore_uid=metadata.st_uid, restore_gid=metadata.st_gid)
    return entry


def state_entry(entry):
    return {key: value for key, value in entry.items() if key != 'data'}


@exclusive
def setup(domain, user, admin=False):
    domain, user = identity(domain, user)
    check_state_directory()
    if read(STATE) is not None:
        state = load_state()
        if (state['domain'], state['user'], state['admin']) != (domain, user, admin):
            raise Error('Existing setup uses a different domain, user or admin setting')
        doctor()
        print('Already set up; no changes')
        return
    # pacman's removal check may have passed just before this command took its lock.
    if PACMAN_LOCK.exists():
        raise Error(f'pacman is running, and may be removing this package. Run setup again when '
                    f'it has finished (if none is running, {PACMAN_LOCK} is left from a crash)')
    # Before any check: every file setup may write or delete, as it is now.
    seen = snapshot([RECOVERY_ACCOUNT, PAM, PIN_PAM, GREETD_CONFIG, GREETD_DROPIN, SYSTEM_AUTH,
                     SYSTEM_LOGIN, CONFIG, SUDOERS, *map(pacnew, (SYSTEM_AUTH, SYSTEM_LOGIN))])
    for issue in nss_issues() + service_issues() + login_issues():
        raise Error(issue)
    version = installed_pambase()
    release = pambase_release(version)
    for path in (SYSTEM_AUTH, SYSTEM_LOGIN):
        if read(pacnew(path)) is not None or pacnew(path).is_symlink():
            raise Error(f'Pending pambase update: {pacnew(path)}; merge it first')
    kind, baseline_auth, pristine_login = pambase_baseline(release)
    principal = administrator(user)
    recovery_parent()
    if read(RECOVERY_ACCOUNT) is not None:
        raise Error(f'{RECOVERY_ACCOUNT} exists but is not managed')
    configuration_scope(domain, user)
    changes = []
    def add(path, data, mode=0o644):
        entry = planned(path, data, mode)
        if entry:
            changes.append(entry)
    add(RECOVERY_ACCOUNT, identity_file(principal))
    original_pam = stock_pam()
    if read(PAM) is not None:
        raise Error(f'{PAM} exists but is not managed')
    add(PAM, patch_source('lock-pam', original_pam))
    # The configuration before the drop-in that points greetd at it (rollback: reversed).
    for path in (PIN_PAM, GREETD_CONFIG, GREETD_DROPIN):
        require_root_directory(path.parent)
        if read(path) is not None or path.is_symlink():
            raise Error(f'{path} exists but is not managed')
        add(path, generated()[path])
    # system-auth rolls back to its baseline, even when setup started from aad-tool's
    # layout, so rollback can never bring that layout back.
    auth = planned(SYSTEM_AUTH, patched_system_auth(release, kind, baseline_auth), 0o644)
    auth.update(restore=base64.b64encode(baseline_auth).decode(), restore_kind=kind)
    changes.append(auth)
    # Validate source, but never write Omarchy's packaged lock QML.
    require_lock_sources()
    add(CONFIG, managed_config(read(CONFIG), domain, user), 0o644)
    if admin:
        if read(SUDOERS) is not None:
            raise Error(f'{SUDOERS} exists but is not managed')
        content = admin_rule(principal)
        validate_sudo_rule(content)
        add(SUDOERS, content, 0o440)
    # All source/configuration preflight finished before touching guest files.
    state = {'schema': SCHEMA, 'version': VERSION, 'domain': domain, 'user': user,
             'admin': admin, 'identity': principal, 'apply_policy': False,
             'pambase': version,
             'files': [state_entry(entry) for entry in changes],
             'watched': [{'path': str(SYSTEM_LOGIN), 'sha256': digest(pristine_login),
                          'pambase': version}]}
    files = [(Path(entry['path']), entry['data'], entry['mode'], *owner()) for entry in changes]
    if read(SYSTEM_LOGIN) != pristine_login:
        # Undo aad-tool's system-login lines. Watched, not owned: rollback never writes it.
        metadata = SYSTEM_LOGIN.stat()
        files.append((SYSTEM_LOGIN, pristine_login, stat.S_IMODE(metadata.st_mode),
                      metadata.st_uid, metadata.st_gid))
    start = ('Do not reboot yet: Omarchy\'s login screen changed since this companion\'s copy was '
             'made, so it would sign in only the work account, with its PIN. Update '
             'omarchy-himmelblau first' if changed_login_files() else 'Reboot to start it')
    # A failed setup runs from a live session, so its undo skips the locker check.
    transact('setup', state, files, expected=seen)
    reload_units()
    print(f'Root setup complete. greetd now reads {GREETD_CONFIG}: the login screen asks who '
          'signs in, and nobody is signed in at boot, local accounts included (Omarchy\'s '
          f'autologin ends). {start}; rollback restores Omarchy\'s login screen.')


@exclusive
def policy(enable):
    """Explicit local configuration only; no service or tenant operations."""
    state = load_state()
    seen = snapshot([CONFIG])
    issues = root_issues(state)
    if issues:
        raise Error('\n'.join(issues))
    if state['apply_policy'] == enable:
        print(f'apply_policy is already {str(enable).lower()}; no changes')
        return
    # Generated configuration loads last. Never rewrite it or ignore conflicts.
    validate_scope(read_generated_config(), state['domain'], state['user'], enable)
    before = read(CONFIG)
    lines = before.decode().splitlines(keepends=True)
    replaced = 0
    for index, section, key, _ in ini_lines(before.decode()):
        line = lines[index]
        if (section == 'global' and key == 'apply_policy'
                and (match := re.match(r'^(\s*apply_policy\s*=\s*)(true|false)(.*)$', line, re.I))):
            lines[index] = match[1] + str(enable).lower() + match[3] + line[match.end():]
            replaced += 1
    if replaced != 1:
        raise Error('Expected exactly one managed global apply_policy key')
    after = ''.join(lines).encode()
    # Also reject scoped overrides in other sections before changing anything.
    managed_config(after, state['domain'], state['user'], enable)
    entry = next((item for item in state['files'] if Path(item['path']) == CONFIG), None)
    if entry is None:
        state['files'].append(state_entry(planned(CONFIG, after, 0o644)))
    else:
        entry['after'] = digest(after)  # Preserve the original setup rollback bytes.
    state['apply_policy'] = enable
    transact('policy', state, [(CONFIG, after, 0o644, *owner())], verify=verify_root,
             expected=seen)
    print(f'Set apply_policy = {str(enable).lower()}.')


def with_domain(data, domain):
    """himmelblau.conf with domain set in [global]; unchanged when it already is."""
    text = (data or b'').decode()
    entries = list(ini_lines(text))
    if any(section == 'global' and key == 'domain' for _, section, key, _ in entries):
        return data
    headers = [index for index, section, key, _ in entries if key is None and section == 'global']
    if len(headers) > 1:
        raise Error('Duplicate global configuration section')
    if not headers:
        return (text.rstrip() + f'\n\n[global]\ndomain = {domain}\n').lstrip('\n').encode()
    lines = text.splitlines(keepends=True)
    lines.insert(headers[0] + 1, f'domain = {domain}\n')
    return ''.join(lines).encode()


def prepare(domain, user):
    """The steps before the first sign-in: set domain and start Himmelblau's daemons."""
    domain, user = identity(domain, user)
    check_state_directory()
    if read(STATE) is not None:
        raise Error('Already set up; prepare runs only before setup')
    for issue in nss_issues():
        raise Error(issue)
    # The same configuration checks setup makes, so a conflict stops before the sign-in.
    configuration_scope(domain, user)
    before = read(CONFIG)
    after = with_domain(before, domain)
    if after != before:
        atomic(CONFIG, after, 0o644, *owner())
        print(f'Set domain = {domain} in {CONFIG}.')
    run(['/usr/bin/systemctl', 'enable', *SERVICES], timeout=60)
    run(['/usr/bin/systemctl', 'restart' if after != before else 'start', *SERVICES],
        timeout=120)
    for _ in range(30):
        if SOCKET.is_socket():
            break
        time.sleep(1)
    else:
        raise Error('himmelblaud did not open its socket in 30 s; see journalctl -u himmelblaud')
    print('himmelblaud and himmelblaud-tasks are enabled and running.')


def stock_pam():
    data = read(STOCK_PAM)
    if data is None or digest(data) != manifest('lock-pam')['before']:
        raise Error(f'{STOCK_PAM} is not the supported pristine version')
    return data


def pacnew(path):
    return path.with_name(path.name + '.pacnew')


def installed_pambase():
    """The installed pambase version, from pacman's local database."""
    try:
        result = run(['/usr/bin/pacman', '-Q', 'pambase'], text=True)
    except (OSError, subprocess.SubprocessError):
        raise Error('pambase is not installed') from None
    match = re.fullmatch(r'pambase ([0-9A-Za-z._+:-]+)', result.stdout.strip())
    if not match:
        raise Error('Unrecognised pambase package version')
    return match[1]


def pambase_release(version):
    """The running package's hashes and patches for one pambase release: system-login,
    aad-tool's system-login, and each system-auth baseline with its aad-tool output and patch."""
    entry = manifest('pambase').get(version)
    baselines = entry.get('baselines') if isinstance(entry, dict) else None
    if (not isinstance(baselines, dict) or set(baselines) != set(BASELINES)
            or any(type(entry.get(key)) is not str for key in ('system-login', 'aad-tool-system-login'))
            or any(not isinstance(baseline, dict)
                   or any(type(baseline.get(key)) is not str for key in ('system-auth', 'aad-tool', 'patch'))
                   for baseline in baselines.values())):
        raise Error(f'Unsupported pambase {version}: review and merge '
                    f'{pacnew(SYSTEM_AUTH)} by hand')
    return entry


def omarchy_tuned(data):
    """data with Omarchy's lockout substitutions applied, as its sed would."""
    lines = []
    for line in data.splitlines(keepends=True):
        body = line.rstrip(b'\n')
        end = line[len(body):]
        for pattern, replacement in OMARCHY_LOCKOUT:
            match = pattern.fullmatch(body)
            if match:
                body = match.expand(replacement)
        lines.append(body + end)
    return b''.join(lines)


def without_aad_tool(data):
    """data with each of aad-tool's four lines removed once; None unless each occurs once."""
    lines = data.splitlines(keepends=True)
    if any(lines.count(line) != 1 for line in AAD_TOOL_LINES):
        return None
    return b''.join(line for line in lines if line not in AAD_TOOL_LINES)


def safe_pam_metadata(mode, uid, gid):
    """Owner and mode a system PAM file (or its rollback target) must have: the companion's
    owner (root) for user and group, no group or other write, no special bits."""
    return (uid, gid) == owner() and not mode & 0o7022


def require_safe_pam_file(path):
    """Refuse a system PAM file, or a .pacnew about to become one, that a non-root user could
    change: its bytes alone prove nothing about who can rewrite it."""
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        raise Error(f'Missing {path}') from None
    if (not stat.S_ISREG(metadata.st_mode)
            or not safe_pam_metadata(stat.S_IMODE(metadata.st_mode), metadata.st_uid, metadata.st_gid)):
        raise Error(f'Unsafe ownership/mode on {path}: it must be a regular file owned by root, '
                    'writable only by root')
    no_extended_acl(path)
    # Whoever can write a parent directory can replace the file, and a default ACL on its
    # directory would be inherited by the replacement setup writes there.
    try:
        check_state_ancestors(path)
    except Error:
        raise Error(f'Unsafe ownership/mode on a parent directory of {path}: each must be '
                    'owned by root and writable only by root') from None
    no_extended_acl(path.parent)
    for parent in path.parents[1:]:
        no_extended_acl(parent, ('system.posix_acl_access',))


def pambase_baseline(release):
    """(baseline kind, system-auth baseline bytes, pristine system-login bytes), from the
    files as they are now. Accepts a baseline system-auth with pristine system-login, or
    aad-tool's output on them: in both files (4.0.8), or in system-auth alone (aad-tool
    once it skips a file that includes another configured one). aad-tool output is proved
    by hash, and by stripping its lines back to the baseline and pristine hashes."""
    auth, login = read(SYSTEM_AUTH), read(SYSTEM_LOGIN)
    if auth is None or login is None:
        raise Error('Missing pambase PAM files')
    # setup keeps system-auth's metadata as its rollback target and system-login's as is.
    require_safe_pam_file(SYSTEM_AUTH)
    require_safe_pam_file(SYSTEM_LOGIN)
    baselines = release['baselines']
    if digest(login) == release['system-login']:
        for kind in BASELINES:
            if digest(auth) == baselines[kind]['system-auth']:
                return kind, auth, login
            if digest(auth) == baselines[kind]['aad-tool']:
                auth = without_aad_tool(auth)
                if auth is not None and digest(auth) == baselines[kind]['system-auth']:
                    return kind, auth, login
                break
    elif digest(login) == release['aad-tool-system-login']:
        for kind in BASELINES:
            if digest(auth) == baselines[kind]['aad-tool']:
                auth, login = without_aad_tool(auth), without_aad_tool(login)
                if (auth is not None and login is not None
                        and digest(auth) == baselines[kind]['system-auth']
                        and digest(login) == release['system-login']):
                    return kind, auth, login
                break
    raise Error(f'{SYSTEM_AUTH} and {SYSTEM_LOGIN} must both be pambase as installed (with or '
                "without Omarchy's lockout tuning), or exactly aad-tool configure-pam "
                'output on it; refusing')


def patched_system_auth(release, kind, baseline):
    if digest(baseline) != release['baselines'][kind]['system-auth']:
        raise Error(f'Unsupported {SYSTEM_AUTH} baseline')
    return patch_source(release['baselines'][kind]['patch'], baseline)


def system_auth_entry(state):
    return next(entry for entry in state['files'] if Path(entry['path']) == SYSTEM_AUTH)


def pambase_upgrade(state, installed):
    """After a pambase upgrade, the installed release and the new system-auth baseline of
    the state's kind (bytes and file record). pacman leaves the new copy as a .pacnew; it
    keeps our file without one only if the package's copy didn't change. An Omarchy
    baseline is the .pacnew with Omarchy's lockout tuning. Hashes decide; the .pacnew
    name alone proves nothing."""
    release = pambase_release(installed)
    kind = system_auth_entry(state)['restore_kind']
    wanted = release['baselines'][kind]['system-auth']
    hint = f'pambase {installed}: review and merge {pacnew(SYSTEM_AUTH)} by hand'
    if digest(read(SYSTEM_LOGIN) or b'') != release['system-login']:
        raise Error(f'{SYSTEM_LOGIN} is not pristine {hint}')
    require_safe_pam_file(SYSTEM_LOGIN)
    record = file_record(pacnew(SYSTEM_AUTH))
    if record is not None:
        # Its owner and mode become system-auth's on rollback.
        require_safe_pam_file(pacnew(SYSTEM_AUTH))
        data = base64.b64decode(record['data'])
        if digest(data) != release['baselines']['pambase']['system-auth']:
            raise Error(f'{pacnew(SYSTEM_AUTH)} is not pristine {hint}')
        if kind == 'omarchy':
            data = omarchy_tuned(data)
            record = dict(record, data=b64(data))
            if digest(data) != wanted:
                raise Error(f"Omarchy's lockout tuning of {pacnew(SYSTEM_AUTH)} is not the "
                            f'supported {hint}')
    else:
        entry = system_auth_entry(state)
        record = {'data': entry['restore'], 'mode': entry['restore_mode'],
                  'uid': entry['restore_uid'], 'gid': entry['restore_gid']}
        data = base64.b64decode(record['data'])
        if digest(data) != wanted:
            raise Error(f'No {pacnew(SYSTEM_AUTH)}, and the stored {SYSTEM_AUTH} rollback '
                        f'target is not {hint}')
    return release, data, record


def pambase_issues(state):
    issues = []
    try:
        installed = installed_pambase()
        if installed != state['pambase']:
            issues.append(f'pambase {installed} is installed, but setup verified '
                          f'{state["pambase"]}; run repair')
        release = pambase_release(state['pambase'])
        entry = system_auth_entry(state)
        if (digest(base64.b64decode(entry['restore']))
                != release['baselines'][entry['restore_kind']]['system-auth']):
            issues.append(f'Stored {SYSTEM_AUTH} rollback target is not its {entry["restore_kind"]} '
                          'baseline')
        if state['watched'][0]['sha256'] != release['system-login']:
            issues.append(f'Stored {SYSTEM_LOGIN} hash is not pristine pambase {state["pambase"]}')
    except Error as error:
        issues.append(str(error))
    for path in (SYSTEM_AUTH, SYSTEM_LOGIN):
        try:
            require_safe_pam_file(path)
        except Error as error:
            issues.append(str(error))
    for entry in state['watched']:
        if digest(read(Path(entry['path'])) or b'') != entry['sha256']:
            issues.append(f'Watched file changed: {entry["path"]} (was aad-tool configure-pam run?)')
    if read(pacnew(SYSTEM_AUTH)) is not None:
        issues.append(f'Pending pambase update: {pacnew(SYSTEM_AUTH)}; run repair')
    if read(pacnew(SYSTEM_LOGIN)) is not None:
        issues.append(f'Pending pambase update: {pacnew(SYSTEM_LOGIN)}; {SYSTEM_LOGIN} must be '
                      'pristine pambase: merge it by hand, then run doctor')
    return issues


def generated():
    """Files setup writes from nothing but this release; repair puts back a deleted one."""
    return {PIN_PAM: PIN_PAM_CONTENT, GREETD_CONFIG: GREETD_CONFIG_CONTENT,
            GREETD_DROPIN: GREETD_DROPIN_CONTENT}


def require_root_directory(path):
    """A directory only root can change, so a file setup writes in it can't be replaced."""
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        raise Error(f'Missing directory {path}') from None
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) & 0o022):
        raise Error(f'{path} must be a directory owned by root, writable only by root')
    no_extended_acl(path)


def login_issues():
    """The companion's login screen, as the package installed it."""
    try:
        pinned = login_pins()
    except Error as error:
        return [str(error)]
    greeter = LOGIN / 'greeter'
    if not greeter.is_file() or not os.access(greeter, os.X_OK) or 'greeter' not in pinned:
        return [f'{LOGIN} is incomplete: reinstall omarchy-himmelblau']
    return []


def login_pins():
    """Omarchy's login screen files the companion's copy was made from: {name: sha256}."""
    pinned = {}
    for line in (read(LOGIN / 'upstream.sha256') or b'').decode('utf-8', 'replace').splitlines():
        digest_, _, name = line.partition('  ')
        if not re.fullmatch(r'[0-9a-f]{64}', digest_) or not re.fullmatch(r'[A-Za-z0-9_./-]+', name):
            raise Error(f'Unreadable {LOGIN / "upstream.sha256"}: reinstall omarchy-himmelblau')
        pinned[name] = digest_
    if not pinned:
        raise Error(f'Missing {LOGIN / "upstream.sha256"}: reinstall omarchy-himmelblau')
    return pinned


def greetd_unit():
    """greetd's effective ExecStart and running PID, as systemd has loaded them."""
    try:
        result = run(['/usr/bin/systemctl', 'show', 'greetd.service', '--property=ExecStart',
                      '--property=MainPID'], text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        raise Error('Could not ask systemd how greetd starts') from None
    return dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)


def greetd_issues():
    try:
        exec_start = greetd_unit().get('ExecStart', '')
    except Error as error:
        return [str(error)]
    if exec_start.count('argv[]=') != 1 or f'argv[]={GREETD_EXEC} ;' not in exec_start:
        return [f'greetd does not read {GREETD_CONFIG}, so Omarchy\'s own login screen and '
                'config.toml, autologin included, are in effect: another drop-in or an edited '
                f'unit overrides {GREETD_DROPIN}, or systemd has not reloaded it (sudo systemctl '
                'daemon-reload)']
    return []


def changed_login_files():
    """Omarchy login screen files that differ from those the companion's copy was made from,
    or can't be read."""
    def matches(name, expected):
        try:
            return digest(read(SPLASH / name) or b'') == expected
        except (Error, OSError):
            return False
    return [name for name, expected in login_pins().items() if not matches(name, expected)]


def login_warnings():
    """Safe but degraded login states, for doctor to report without failing."""
    warnings = []
    try:
        pid = greetd_unit().get('MainPID', '0')
        if re.fullmatch(r'[1-9][0-9]{0,9}', pid):
            command = (read(Path('/proc', pid, 'cmdline')) or b'').split(b'\0')
            if GREETD_EXEC.split()[-1].encode() not in command:
                warnings.append('The running greetd started without the companion\'s '
                                'configuration; the work login screen starts at the next boot')
    except (Error, OSError):
        warnings.append('Could not check the running greetd')
    try:
        changed = changed_login_files()
    except (Error, OSError):
        changed = []  # login_issues reports it.
    if changed:
        account = (read(RECOVERY_ACCOUNT) or b'').split(b'\n', 1)[0].decode('utf-8', 'replace')
        warnings.append(f'Omarchy\'s login screen changed since the companion\'s copy was made '
                        f'({", ".join(changed)}), so the login screen is Omarchy\'s own for '
                        f'{account or "the first account"}: PIN sign-in only, no MFA, PIN '
                        f'enrolment or other accounts. {UPDATE_BOTH}')
    return warnings


def reload_units():
    """systemd reads the drop-in only after a reload (or at boot). The change is committed
    already, so a failure is reported, not undone."""
    try:
        run(['/usr/bin/systemctl', 'daemon-reload'], timeout=90)
    except (OSError, subprocess.SubprocessError):
        print('systemctl daemon-reload failed: run it by hand, so greetd reads the change.')


def nss_issues():
    """Whether NSS asks Himmelblau for accounts; without it no Entra account resolves."""
    sources = {}
    for line in (read(NSSWITCH) or b'').decode('utf-8', errors='replace').splitlines():
        database, colon, rest = line.split('#', 1)[0].partition(':')
        if colon:
            sources[database.strip()] = rest.split()
    missing = [name for name in NSS_DATABASES if 'himmelblau' not in sources.get(name, [])]
    if not missing:
        return []
    return [f'{NSSWITCH} has no himmelblau source for {", ".join(missing)}, so Entra accounts '
            'cannot sign in. An omarchy-settings install or upgrade replaces it with Omarchy\'s '
            'own: run sudo omarchy-himmelblau restore-nss, then doctor']


def with_himmelblau_nss(data):
    """nsswitch.conf with himmelblau last on its passwd, group and shadow lines, as the
    himmelblau package adds it; unchanged when every one has it."""
    lines = data.decode().splitlines(keepends=True)
    for index, line in enumerate(lines):
        body, hash_sign, comment = line.rstrip('\n').partition('#')
        database, colon, sources = body.partition(':')
        if not colon or database.strip() not in NSS_DATABASES or 'himmelblau' in sources.split():
            continue
        lines[index] = (f'{body.rstrip()} himmelblau' + (f' {hash_sign}{comment}' if hash_sign else '')
                        + ('\n' if line.endswith('\n') else ''))
    return ''.join(lines).encode()


def restore_nss():
    """Run by pacman after omarchy-settings or the companion changes: omarchy-settings
    copies Omarchy's nsswitch.conf over /etc/nsswitch.conf, which drops the himmelblau
    sources and with them every Entra account. Puts them back while Himmelblau's NSS
    module is installed. Never fails the transaction."""
    def say(message):
        print(f'omarchy-himmelblau: {message}')
    try:
        if not NSS_MODULE.exists():
            return  # The himmelblau package is gone; nothing would answer.
        before = read(NSSWITCH)
        if before is None:
            say(f'{NSSWITCH} is missing; Entra accounts cannot sign in')
            return
        after = with_himmelblau_nss(before)
        if after == before:
            return
        metadata = NSSWITCH.stat()
        atomic(NSSWITCH, after, stat.S_IMODE(metadata.st_mode), metadata.st_uid, metadata.st_gid)
        say(f'put himmelblau back on the passwd, group and shadow lines of {NSSWITCH}')
        for issue in nss_issues():
            say(issue)
    except Exception as error:  # Never fail the package transaction.
        say(f'could not restore {NSSWITCH} ({error}); add himmelblau to its passwd, group '
            'and shadow lines by hand, then run sudo omarchy-himmelblau doctor')


def service_issues():
    """Whether Himmelblau's daemons start at boot. Only their own enablement starts them:
    greetd waits for himmelblaud when it is starting but doesn't pull it in."""
    try:
        result = run(['/usr/bin/systemctl', 'is-enabled', *SERVICES], check=False, text=True,
                     timeout=10)
        states = result.stdout.split()
    except (OSError, subprocess.SubprocessError):
        states = []
    if len(states) != len(SERVICES):
        return ['Could not ask systemd whether himmelblaud and himmelblaud-tasks are enabled']
    off = [f'{name} is {state}' for name, state in zip(SERVICES, states) if state != 'enabled']
    if not off:
        return []
    return [f'{", ".join(off)}, so Entra accounts cannot sign in after a reboot. Enable them '
            'with: sudo systemctl enable --now himmelblaud himmelblaud-tasks']


def require_complete_configuration(domain, user, apply_policy=False):
    current = read(CONFIG)
    if managed_config(current, domain, user, apply_policy) != current:
        raise Error(f'{CONFIG} is missing managed keys')


def verify_root(state):
    """Post-commit check for policy and repair; any issue undoes the operation."""
    issues = root_issues(state, in_transaction=True)
    if issues:
        raise Error('\n'.join(issues))


def root_issues(state, *, in_transaction=False):
    # Each check reports on its own: a lost NSS source also fails the identity checks.
    issues = nss_issues() + service_issues() + login_issues()
    if not in_transaction:  # systemd sees a changed drop-in only after the reload, after commit.
        issues.extend(greetd_issues())
    try:
        check_state_directory(allow_journal=in_transaction)
        check_identity(state)
        check_admin_identity(state)
        configuration_scope(state['domain'], state['user'], state['apply_policy'])
        require_complete_configuration(state['domain'], state['user'], state['apply_policy'])
        stock_pam()
    except Error as error:
        issues.append(str(error))
    for entry in state['files']:
        actual = read(Path(entry['path']))
        path = Path(entry['path'])
        if (actual is None or digest(actual) != entry['after']
                or stat.S_IMODE(path.stat().st_mode) != entry['mode']
                or (path.stat().st_uid, path.stat().st_gid) != owner()):
            issues.append(f'Managed file drift: {entry["path"]}')
    issues.extend(pambase_issues(state))
    if read(PIN_PAM) != PIN_PAM_CONTENT:
        issues.append('PIN replacement PAM service missing/drifted; explicit repair required')
    pam = read(PAM)
    if pam is None or digest(pam) != manifest('lock-pam')['after']:
        issues.append(f'Lock PAM drift: {PAM}')
    issues.extend(lock_source_issues())
    return issues


def lock_source_issues():
    return [f'Unsupported current source: {LOCK.parent / name}. {UPDATE_BOTH}'
            for name in changed_lock_files()]


def require_lock_sources():
    issues = lock_source_issues()
    if issues:
        raise Error('\n'.join(issues))


def doctor():
    state = load_state()
    issues = root_issues(state)
    for warning in login_warnings():  # First: a changed lock source must not hide them.
        print(f'Warning: {warning}')
    if issues:
        raise Error('\n'.join(issues))
    print('Managed root files and upstream sources match.')


@exclusive
def repair():
    """Rewrite managed files the companion can regenerate exactly, within one companion
    version; also move system-auth to a supported pambase upgrade."""
    state = load_state()
    seen = snapshot(root_targets(state))
    principal = saved_identity(state)
    recovery_parent()
    check_admin_identity(state)
    configuration_scope(state['domain'], state['user'], state['apply_policy'])
    require_complete_configuration(state['domain'], state['user'], state['apply_policy'])
    desired_pam = patch_source('lock-pam', stock_pam())
    installed = installed_pambase()
    if installed != state['pambase']:
        # Accept a pambase upgrade only as the installed release's exact pristine files.
        release, baseline_auth, record = pambase_upgrade(state, installed)
        upgrade = True
    else:
        release = pambase_release(installed)
        baseline_auth = base64.b64decode(system_auth_entry(state)['restore'])
        record, upgrade = None, False
        if read(pacnew(SYSTEM_AUTH)) is not None:
            raise Error(f'{pacnew(SYSTEM_AUTH)} exists but pambase is unchanged; review it by hand')
    if digest(read(SYSTEM_LOGIN) or b'') != release['system-login']:
        raise Error(f'{SYSTEM_LOGIN} is not pristine pambase {installed}; '
                    'repair never rewrites it: put the package\'s own file back')
    require_safe_pam_file(SYSTEM_LOGIN)
    if read(SYSTEM_AUTH) is not None:
        require_safe_pam_file(SYSTEM_AUTH)
    desired_auth = patched_system_auth(release, system_auth_entry(state)['restore_kind'],
                                       baseline_auth)
    repairs = []
    # Full file/source/configuration preflight precedes journal or managed writes.
    for entry in state['files']:
        path = Path(entry['path'])
        data = read(path)
        if data is not None:
            metadata = path.stat()
            allowed = [(entry['mode'], *owner())]
            if path == SYSTEM_AUTH and not upgrade and data == baseline_auth:
                # Put back as setup found it: the baseline's bytes with their own metadata.
                allowed.append((entry['restore_mode'], entry['restore_uid'], entry['restore_gid']))
            if (stat.S_IMODE(metadata.st_mode), metadata.st_uid, metadata.st_gid) not in allowed:
                raise Error(f'Repair refuses permission drift: {path}')
        if (path == RECOVERY_ACCOUNT and data is None
                and entry['after'] == digest(identity_file(principal))):
            repairs.append((path, identity_file(principal), entry['mode'], *owner()))
            continue
        if path == SYSTEM_AUTH:
            # Same release: our output, or the baseline to re-patch. Upgrade: our
            # output for the old release, replaced by the new release's patch.
            current = None if data is None else digest(data)
            allowed = (entry['after'],) if upgrade else (entry['after'], digest(baseline_auth))
            if current != digest(desired_auth):
                if current not in allowed:
                    raise Error(f'Repair refuses unsupported managed drift: {path}')
                repairs.append((path, desired_auth, entry['mode'], *owner()))
            entry['after'] = digest(desired_auth)
            continue
        if data is not None and digest(data) == entry['after']:
            continue
        if path in generated() and data is None and entry['after'] == digest(generated()[path]):
            repairs.append((path, generated()[path], entry['mode'], *owner()))
            continue
        if path == PAM and (data is None or digest(data) == manifest('lock-pam')['before']):
            if digest(desired_pam) == entry['after']:
                repairs.append((path, desired_pam, entry['mode'], *owner()))
                continue
        raise Error(f'Repair refuses unsupported managed drift: {path}')
    require_lock_sources()
    if upgrade:
        system_auth_entry(state).update(restore=record['data'], restore_mode=record['mode'],
                                        restore_uid=record['uid'], restore_gid=record['gid'])
        state['pambase'] = installed
        state['watched'] = [{'path': str(SYSTEM_LOGIN), 'sha256': release['system-login'],
                             'pambase': installed}]
        if read(pacnew(SYSTEM_AUTH)) is not None:
            repairs.append((pacnew(SYSTEM_AUTH), None, 0, 0, 0))
    transact('repair', state, repairs, verify=verify_root, expected=seen)
    reload_units()
    print('Root repair complete.')


@exclusive
def upgrade(*, sign_in_files=True, before_commit=lambda: None):
    """Move a setup written by an older companion release to this one, in place.

    Accepts state from any release listed in patches.json (each uses the current state
    format), and only while every managed file is still what that release wrote (bytes,
    owner and mode). Rewrites only the outputs that may change between releases, each
    from the hash that release records for it; every other managed file must already be
    what this release would write. Restore targets are kept, so rollback still restores
    what setup found.

    It runs from a live desktop unless it would replace the lock PAM service: a running
    locker uses the lock service on its next authentication, and root cannot tell which
    plugin code a running shell has loaded. Then, like rollback, it needs every graphical
    session ended. sign_in_files=False refuses instead of rewriting any managed file.

    With nothing to rewrite, it is one atomic write after every check: an interruption
    leaves the old state or the new one, and no journal. before_commit runs just before."""
    state = load_state(any_version=True)
    if state['version'] == VERSION:
        doctor()
        print(f'Already at companion {VERSION}; no changes')
        return
    previous = older_release(state['version'])
    if previous is None:
        accepted = ', '.join(sorted(manifest('releases'))) or 'none'
        raise Error(f'State was written by companion {state["version"]}; upgrade accepts '
                    f'{accepted}. {start_again()}')
    seen = snapshot(root_targets(state))
    issues = nss_issues()  # Without these sources the identity check below fails too.
    if issues:
        raise Error('\n'.join(issues))
    principal = check_identity(state)
    check_admin_identity(state)
    configuration_scope(state['domain'], state['user'], state['apply_policy'])
    require_complete_configuration(state['domain'], state['user'], state['apply_policy'])
    issues = pambase_issues(state)
    if issues:
        # repair cannot run on another version's state: nothing here may be fixed in place.
        issues = [issue.removesuffix('; run repair') for issue in issues]
        raise Error('\n'.join([*issues, f'Upgrade needs the {state["version"]} setup unchanged. '
                                          + start_again('run upgrade again')]))
    require_lock_sources()
    auth = system_auth_entry(state)
    # Outputs that may change between releases, and what this release writes for each.
    pinned = {PAM: ('lock-pam', patch_source('lock-pam', stock_pam()))}
    # Outputs that must not: the same inputs give the same bytes in both releases.
    fixed = {RECOVERY_ACCOUNT: identity_file(principal), **generated(),
             SYSTEM_AUTH: patched_system_auth(pambase_release(state['pambase']), auth['restore_kind'],
                                              base64.b64decode(auth['restore']))}
    if state['admin']:
        fixed[SUDOERS] = admin_rule(principal)
    recorded = [Path(entry['path']) for entry in state['files']]
    if (set(pinned) | set(fixed)) - set(recorded) or (not state['admin'] and SUDOERS in recorded):
        raise Error(f'Unsupported managed file set. {start_again()}')
    writes = []
    for entry in state['files']:
        path = Path(entry['path'])
        current = file_record(path)
        if (current is None or digest(base64.b64decode(current['data'])) != entry['after']
                or (current['mode'], current['uid'], current['gid']) != (entry['mode'], *owner())):
            raise Error(f'Upgrade refuses managed drift: {path}. Note any edit, put the file back '
                        'as setup wrote it, then run upgrade again')
        if path in pinned:
            name, data = pinned[path]
            if entry['after'] != previous[name]:
                raise Error(f'Upgrade refuses: {path} is not what companion '
                            f'{state["version"]} wrote. {start_again()}')
            if digest(data) != entry['after']:
                writes.append((path, data, entry['mode'], *owner()))
                entry['after'] = digest(data)  # Keep the restore target: absence, for both.
        elif path in fixed:
            if digest(fixed[path]) != entry['after']:
                raise Error(f'Upgrade cannot change {path}. {start_again()}')
        elif path != CONFIG:
            raise Error(f'Upgrade refuses unknown managed file: {path}')
    if writes and not sign_in_files:
        raise Error('this release changes the lock\'s sign-in service, so log out of every '
                    'graphical session and upgrade from a text console')
    if any(path == PAM for path, *_ in writes):
        try:
            require_no_live_locker()
        except Error as error:
            raise Error(f'{error}. This upgrade replaces the lock PAM service: log out of every '
                        'graphical session and run it from a text console') from None
    old_version, state['version'] = state['version'], VERSION
    if writes:
        transact('upgrade', state, writes, verify=verify_root, expected=seen)
    else:
        issues = root_issues(state)
        if issues:
            raise Error('\n'.join(issues))
        refuse_changed(seen, 'upgrade')
        refuse_acl_loss([STATE])
        refuse_inherited_acl([STATE])
        before_commit()
        save_state(state)
    print(f'Root setup upgraded from companion {old_version} to {VERSION}.')


def removal_check():
    """Run by pacman before the companion package is removed: refuse while work sign-in is
    set up or a root change is unfinished, or when that can't be told. The login screen and
    the work account's lock run from this package."""
    try:
        check_state_directory(allow_journal=True)
    except (Error, OSError) as error:
        raise Error(f'omarchy-himmelblau: cannot check the setup ({error}); run sudo '
                    'omarchy-himmelblau doctor before removing the package') from None
    if root_command_running():
        raise Error('omarchy-himmelblau: another omarchy-himmelblau root command is running. '
                    'Let it finish, then try removing the package again')
    if journal_path().exists() or journal_path().is_symlink():
        raise Error('omarchy-himmelblau: a root change was interrupted. Run sudo '
                    'omarchy-himmelblau recover, then rollback, before removing the package')
    if read(STATE) is not None:
        raise Error('omarchy-himmelblau: work sign-in is set up, and its login screen and lock '
                    'run from this package. Switch each work account to a lock that works '
                    'without it, then run sudo omarchy-himmelblau rollback before removing the '
                    'package. See the README\'s removal steps')


def present(path):
    """Whether path exists, itself and not what it links to. Unlike Path.exists(), only a
    missing file counts as absent: anything else that stops the check is raised."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def finish_upgrade():
    """Run by pacman after the companion or Omarchy changes: finish a companion upgrade that
    only has to record the new version, and say what is wrong or left. It never rewrites a
    sign-in file, never fails the transaction and never holds it up past HOOK_TIMEOUT."""
    def say(message):
        for line in str(message).splitlines():
            print(f'omarchy-himmelblau: {line}', flush=True)
    committing = threading.Lock()  # Taken for good before the state is written.
    def give_up():
        # An account lookup waits without limit on a himmelblaud that listens but is stuck.
        with committing:
            say(f'the checks did not finish in {HOOK_TIMEOUT} seconds, so himmelblaud may be stuck. '
                'Nothing was changed. Before you reboot, run sudo systemctl restart himmelblaud, then '
                'sudo omarchy-himmelblau doctor')
            os._exit(0)
    watchdog = threading.Timer(HOOK_TIMEOUT, give_up)
    watchdog.daemon = True
    watchdog.start()
    try:
        unreadable = None
        try:
            if not present(journal_path()) and not present(STATE):
                return  # Not set up.
        except OSError as error:
            unreadable = error  # Can't tell: the login screen still gets checked first.
        mismatched = changed_login_files()
        if mismatched:
            say('this release is made for a different Omarchy version. Do not log out or reboot '
                'yet: until both match, the login screen signs in only the work account, with '
                f'its PIN. {UPDATE_BOTH}')
        if unreadable:
            raise unreadable
        check_state_directory(allow_journal=True)
        journal = present(journal_path())  # Looked for before and after: a command may be ending.
        if root_command_running():
            say('another omarchy-himmelblau root command is running. Once it finishes, run sudo '
                'omarchy-himmelblau doctor before you reboot')
            return
        if journal and present(journal_path()):
            say('a root change was interrupted; run sudo omarchy-himmelblau recover')
            return
        version = load_state(any_version=True)['version']
        if version != VERSION and older_release(version) is None:
            say(f'the work sign-in setup is from {version}, which this companion cannot upgrade. '
                + start_again())
            return
        if mismatched:
            return
        if version != VERSION:
            try:
                upgrade(sign_in_files=False, before_commit=committing.acquire)
            except Exception as error:
                say(f'the work sign-in setup is still from {version}: {error}')
                say('sort that out before you reboot; sudo omarchy-himmelblau upgrade tries again')
                return
            say('as the work account, check the lock plugin with omarchy-himmelblau status. Its new '
                'version loads when you next log in, or run omarchy-restart-shell while unlocked')
            return
        issues = root_issues(load_state())
        for issue in issues:
            say(issue)
        if issues:
            say('sort that out before you reboot; sudo omarchy-himmelblau doctor checks again')
    except (Exception, KeyboardInterrupt) as error:  # Never fail the package transaction.
        say(f'could not check the setup ({str(error) or "interrupted"}); run sudo omarchy-himmelblau '
            'doctor before you reboot')
    finally:
        watchdog.cancel()


# Transactions. Every root change (setup, policy, repair, rollback) runs through
# transact(): one journal, written once before the first change, records each
# target's exact before (bytes or absence, owner, mode) and after (hash or
# absence, owner, mode), and the state file's before bytes and after hash.
# recover() and a failed operation's inline undo share restore_journal(), which
# checks every target against before or after, then puts every one back.

OPERATION_LABELS = {'setup': 'Setup', 'policy': 'Policy change', 'repair': 'Repair',
                    'upgrade': 'Upgrade', 'rollback': 'Rollback'}


def b64(data):
    return base64.b64encode(data).decode() if data is not None else None


def file_record(path):
    path = safe(path)
    data = read(path)
    if data is None:
        return None
    metadata = path.stat()
    return {'data': b64(data), 'mode': stat.S_IMODE(metadata.st_mode),
            'uid': metadata.st_uid, 'gid': metadata.st_gid}


def transact(operation, state, files, verify=None, expected=None):
    """Apply one journalled root change.

    files: (path, data or None to delete, mode, uid, gid), applied in order. Each file's
    directory must already exist (except the companion's own state directory).
    state: the new state, or None to delete the state file.
    verify: called after the commit; an exception undoes the whole operation.
    expected: snapshot() taken before the operation's checks; any change since is refused.
    """
    check_state_directory()
    prepare_state_directory()
    old_state = read(STATE)
    if old_state is not None:
        check_state_file()
    new_state = serialize_state(state) if state is not None else None
    uid, gid = owner()
    refuse_changed(expected or {}, operation)
    refuse_acls(files)
    journal = {
        'journal': JOURNAL_FORMAT, 'operation': operation,
        'state_before': b64(old_state),
        'state_after': digest(new_state) if new_state is not None else None,
        'files': [{'path': str(path), 'before': file_record(path),
                   'after': None if data is None else
                   {'sha256': digest(data), 'mode': mode, 'uid': file_uid, 'gid': file_gid}}
                  for path, data, mode, file_uid, file_gid in files],
    }
    create_exclusive(journal_path(), (json.dumps(journal, indent=2) + '\n').encode(), 0o600)
    try:
        for path, data, mode, file_uid, file_gid in files:
            if data is None:
                unlink_durable(path, missing_ok=True)
            else:
                atomic(path, data, mode, file_uid, file_gid)
        if new_state is not None:
            save_state(state)
        else:
            unlink_durable(STATE, missing_ok=True)
        if verify is not None:
            verify(state)
    except Exception:
        label = OPERATION_LABELS[operation]
        try:
            restore_journal(journal)
        except Exception:
            raise Error(f'{label} failed and could not be undone; run recover '
                        f'(journal: {journal_path()})') from None
        unlink_durable(journal_path())
        raise Error(f'{label} failed and was undone') from None
    unlink_durable(journal_path())


def matches_file(current, before, after):
    if current == before:
        return True
    if after is None or current is None:
        return current is None and after is None
    return (digest(base64.b64decode(current['data'])) == after['sha256']
            and (current['mode'], current['uid'], current['gid'])
            == (after['mode'], after['uid'], after['gid']))


def restore_journal(journal):
    """Put every journalled target back to its before value, after checking that each
    one is exactly at its before or after value. Never rolls forward."""
    current_state = read(STATE)
    if current_state is not None:
        check_state_file()
    before_state = base64.b64decode(journal['state_before']) if journal['state_before'] else None
    if not (current_state == before_state
            or (current_state is None and journal['state_after'] is None)
            or (current_state is not None and digest(current_state) == journal['state_after'])):
        raise Error('Recovery refuses unknown state drift')
    for entry in journal['files']:
        if not matches_file(file_record(Path(entry['path'])), entry['before'], entry['after']):
            raise Error(f'Recovery refuses unknown target drift: {entry["path"]}')
    refuse_acl_loss([STATE, *(Path(entry['path']) for entry in journal['files'])])
    refuse_inherited_acl([STATE, *(Path(entry['path']) for entry in journal['files']
                                   if entry['before'] is not None)])
    for entry in reversed(journal['files']):
        before, path = entry['before'], Path(entry['path'])
        if before is None:
            unlink_durable(path, missing_ok=True)
        else:
            atomic(path, base64.b64decode(before['data']), before['mode'], before['uid'], before['gid'])
    if before_state is None:
        unlink_durable(STATE, missing_ok=True)
    else:
        atomic(STATE, before_state, 0o600)


def valid_journal(journal):
    def metadata(value, *keys):
        return isinstance(value, dict) and all(type(value.get(key)) is int for key in keys)
    def valid_file(entry):
        before, after = entry.get('before'), entry.get('after')
        return (isinstance(entry, dict) and type(entry.get('path')) is str
                and (before is None or metadata(before, 'mode', 'uid', 'gid')
                     and type(before.get('data')) is str)
                and (after is None or metadata(after, 'mode', 'uid', 'gid')
                     and type(after.get('sha256')) is str))
    return (isinstance(journal, dict) and journal.get('journal') == JOURNAL_FORMAT
            and journal.get('operation') in OPERATION_LABELS
            and (journal.get('state_before') is None or type(journal['state_before']) is str)
            and (journal.get('state_after') is None or type(journal['state_after']) is str)
            and isinstance(journal.get('files'), list)
            and all(valid_file(entry) for entry in journal['files'])
            and set(journal) == {'journal', 'operation', 'state_before', 'state_after', 'files'})


@exclusive
def recover(recovery_only=False):
    """Undo an interrupted root transaction. Never loads state first: the operation may
    have created or deleted it."""
    check_state_directory(allow_journal=True)
    path = journal_path()
    data = read(path)
    if data is None:
        raise Error('No interrupted root transaction to recover')
    metadata = path.stat()
    if (metadata.st_uid, metadata.st_gid) != owner() or stat.S_IMODE(metadata.st_mode) != 0o600:
        raise Error('Unsafe recovery journal ownership/mode')
    journal = parse_json(data, path)
    if not valid_journal(journal):
        raise Error(f'Unsupported recovery journal: {path}')
    require_no_live_locker(recovery_only)
    restore_journal(journal)
    unlink_durable(path)
    reload_units()
    print('Interrupted transaction restored.')


def require_no_live_locker(recovery_only=False):
    if recovery_only:
        print('Skipping the live session check (--recovery-only).')
        return
    try:
        result = run(['/usr/bin/loginctl', 'list-sessions', '--json=short'], text=True, timeout=5)
        sessions = json.loads(result.stdout)
        if not isinstance(sessions, list):
            raise Error('Unknown session enumeration')
        greeters = set()
        for session in sessions:
            name = session.get('session') if isinstance(session, dict) else None
            if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name):
                raise Error('Unknown session identifier')
            detail = run(['/usr/bin/loginctl', 'show-session', name, '--property=Type',
                          '--property=Class', '--property=User'], text=True, timeout=5)
            properties = dict(line.split('=', 1) for line in detail.stdout.splitlines() if '=' in line)
            if (properties.get('Type') not in ('tty', 'unspecified', 'x11', 'wayland')
                    or not properties.get('Class')):
                raise Error('Unknown session state')
            if properties['Class'] == 'greeter':
                uid = properties.get('User', '')
                if not re.fullmatch(r'[1-9][0-9]{0,9}', uid):
                    raise Error('Unknown greeter owner')
                greeters.add(int(uid))
            elif properties['Type'] in ('x11', 'wayland'):
                raise Error('A graphical session remains active')
        # Omarchy's login screen runs Hyprland and Quickshell as greetd's greeter user, in
        # a greeter-class session: that is the login screen, not a session or locker. Any
        # other owner refuses.
        processes = run(['/usr/bin/pgrep', '-x', 'quickshell|qs|Hyprland'], check=False,
                        text=True, timeout=5)
        if processes.returncode == 0:
            for pid in processes.stdout.split():
                if not re.fullmatch(r'[1-9][0-9]{0,9}', pid):
                    raise Error('Unknown process identifier')
                try:
                    owner = Path('/proc', pid).stat().st_uid
                except FileNotFoundError:
                    continue
                if owner not in greeters:
                    raise Error('Locker or compositor processes are running')
        elif processes.returncode != 1:
            raise Error('Locker or compositor processes are running')
    except (OSError, ValueError, subprocess.SubprocessError, Error):
        raise Error('A graphical session or locker is running, or session state is unknown') from None


@exclusive
def rollback(recovery_only=False):
    """Restore every managed file's rollback target. Accepts a schema-1 state from any
    companion version: everything it needs is in the state."""
    state = load_state(any_version=True)
    seen = snapshot(root_targets(state))
    require_no_live_locker(recovery_only)
    transact('rollback', None, rollback_files(state), expected=seen)
    reload_units()
    print('Root managed files restored; Entra sign-in no longer works on this machine. greetd '
          'reads Omarchy\'s config.toml again from the next boot.')


def start_again(once_fixed='run sudo omarchy-himmelblau rollback, then setup'):
    """How to leave a setup that can't be upgraded in place. rollback needs every graphical
    session ended and ends work sign-in, so never recommend it while it would refuse the
    files it finds, or while setup would then refuse this Omarchy."""
    if changed_lock_files() or changed_login_files():
        return ('Do not run rollback yet: this companion does not support this Omarchy version, '
                'so work sign-in would not work after a new setup. '
                f'{UPDATE_BOTH} first; for a setup from 0.6.x, follow the README instead')
    try:
        patch_source('lock-pam', stock_pam())
        refuse_acls(rollback_files(load_state(any_version=True)))
    except (Error, OSError) as error:
        return f'{error}. Put that right first, then {once_fixed}'
    return 'Run sudo omarchy-himmelblau rollback, then setup'


def rollback_files(state):
    """What rollback writes, or an Error if anything isn't as setup or pacman left it."""
    # Validate every target first: never partly restore over unrecognized edits.
    # While pambase is unchanged, everything rollback needs is in the root-owned state;
    # the running package's supported list is consulted only after an upgrade.
    installed = installed_pambase()
    extra = []
    auth = system_auth_entry(state)
    auth_target = (base64.b64decode(auth['restore']), auth['restore_mode'],
                   auth['restore_uid'], auth['restore_gid'])
    if installed == state['pambase']:
        for entry in state['watched']:
            if digest(read(Path(entry['path'])) or b'') != entry['sha256']:
                raise Error(f'Rollback refuses: {entry["path"]} changed since setup '
                            '(was aad-tool configure-pam run?); review it by hand')
        if read(pacnew(SYSTEM_AUTH)) is not None:
            raise Error(f'Rollback refuses: {pacnew(SYSTEM_AUTH)} exists but pambase is '
                        'unchanged; review it by hand')
        try:
            require_safe_pam_file(SYSTEM_LOGIN)
        except Error as error:
            raise Error(f'Rollback refuses: {error}; fix it by hand') from None
    else:
        try:
            _, baseline, record = pambase_upgrade(state, installed)
        except Error as error:
            raise Error(f'Rollback refuses: {error}') from None
        auth_target = (baseline, record['mode'], record['uid'], record['gid'])
        if read(pacnew(SYSTEM_AUTH)) is not None:
            extra.append((pacnew(SYSTEM_AUTH), None, 0, 0, 0))
    uid, gid = owner()
    for entry in state['files']:
        current = file_record(Path(entry['path']))
        restore = None if entry['restore'] is None else {
            'data': entry['restore'], 'mode': entry['restore_mode'],
            'uid': entry['restore_uid'], 'gid': entry['restore_gid']}
        after = {'sha256': entry['after'], 'mode': entry['mode'], 'uid': uid, 'gid': gid}
        if not matches_file(current, restore, after):
            raise Error(f'Rollback refuses managed drift: {entry["path"]}')
    files = [(Path(entry['path']), *auth_target) if entry is auth else
             (Path(entry['path']),
              None if entry['restore'] is None else base64.b64decode(entry['restore']),
              entry['restore_mode'], entry['restore_uid'], entry['restore_gid'])
             for entry in reversed(state['files'])]
    return files + extra


def refuse_acls(files):
    """transact()'s ACL checks for the files it would write. Whatever the change or its undo
    may create (each file is rewritten or recreated on undo) must not inherit one either."""
    refuse_acl_loss([STATE, *(path for path, *_ in files)])
    refuse_inherited_acl([STATE, journal_path(), *(path for path, *_ in files)])


def refuse_acl_loss(paths):
    """The journal records bytes, owner and mode: replacing or deleting a file that carries
    an ACL would drop it silently, and recover could not put it back."""
    for path in paths:
        if read(path) is not None:
            no_extended_acl(path)


def refuse_inherited_acl(paths):
    """A file or directory created at each path would inherit its nearest existing
    ancestor's default ACL, which the journal can't record and rollback would refuse."""
    for path in paths:
        parent = path.parent
        while not parent.exists():
            parent = parent.parent
        no_extended_acl(parent, ('system.posix_acl_default',))


def no_extended_acl(path, attributes=('system.posix_acl_access', 'system.posix_acl_default')):
    for attribute in attributes:
        try:
            os.getxattr(path, attribute, follow_symlinks=False)
        except OSError as error:
            if error.errno in (errno.ENODATA, errno.ENOTSUP):
                continue
            raise Error('Unable to verify managed-path ACLs') from None
        raise Error(f'Extended ACL refused for authentication code path: {path}')


def user_path_guard(home, target):
    if not target.is_relative_to(home):
        raise Error('Managed user target is outside canonical home')
    paths = [*reversed(home.parents), home]
    current = home
    for component in target.relative_to(home).parts:
        current = current / component
        paths.append(current)
    for path in paths:
        if path.is_symlink():
            raise Error('Symlink in managed user ancestry')
        if not path.exists():
            continue
        metadata = path.stat()
        if metadata.st_uid not in (0, os.getuid()):
            raise Error('Foreign owner in managed user ancestry')
        shared_parent = (path != home and not path.is_relative_to(home)
                         and metadata.st_uid == 0 and metadata.st_mode & stat.S_ISVTX)
        if metadata.st_mode & 0o022 and not shared_parent:
            raise Error('Writable managed user ancestry/file refused')
        no_extended_acl(path)


def canonical_user():
    account = pwd.getpwuid(os.getuid())
    alias = Path(account.pw_dir)
    if alias.is_symlink() and alias.lstat().st_uid not in (0, os.getuid()):
        raise Error('Unsafe NSS home alias owner')
    home = alias.resolve(strict=True)
    if not home.is_dir() or home.stat().st_uid != os.getuid():
        raise Error('Resolved NSS home must belong to the current user')
    user_path_guard(home, home)
    return account, home


def user_environment():
    account, home = canonical_user()
    keys = ('DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS')
    session = {key: os.environ[key] for key in keys if key in os.environ}
    return {**COMMAND_ENV, **session, **OMARCHY_ENV, 'HOME': str(home), 'USER': account.pw_name,
            'LOGNAME': account.pw_name, 'XDG_RUNTIME_DIR': f'/run/user/{os.getuid()}'}


def native_plugins():
    result = run(['/usr/bin/omarchy', 'plugin', 'list', '--json'], text=True,
                 env=user_environment(), timeout=5)
    try:
        plugins = json.loads(result.stdout)
    except ValueError:
        raise Error('Native plugin discovery returned invalid JSON') from None
    if not isinstance(plugins, list):
        raise Error('Native plugin discovery did not return a list')
    if any(not isinstance(plugin, dict) or not isinstance(plugin.get('id'), str)
           or type(plugin.get('enabled')) is not bool for plugin in plugins):
        raise Error('Unsupported native plugin discovery entry')
    if len({plugin['id'] for plugin in plugins}) != len(plugins):
        raise Error('Duplicate native plugin discovery ID')
    return plugins


def lock_implementations(plugins):
    return [plugin for plugin in plugins if plugin.get('enabled') is True and
            (plugin['id'] == 'omarchy.lock' or plugin.get('clonedFrom') == 'omarchy.lock')]


def root_only(path, directory):
    """A packaged directory or regular file that only root can change."""
    metadata = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(metadata.st_mode) or metadata.st_uid != ROOT_UID
            or stat.S_IMODE(metadata.st_mode) & 0o022):
        raise Error(f'{path} must be a {"directory" if directory else "file"} only root can '
                    'change; reinstall omarchy-himmelblau')
    no_extended_acl(path)


def packaged_plugin_files():
    """The package's lock plugin: root's alone, and exactly this release's files."""
    info = manifest('fixed-plugin')
    root_only(PACKAGED_PLUGIN.parent, directory=True)
    root_only(PACKAGED_PLUGIN, directory=True)
    found = set()
    for path in PACKAGED_PLUGIN.rglob('*'):
        name = str(path.relative_to(PACKAGED_PLUGIN))
        root_only(path, directory=name == 'plugin')
        if name != 'plugin':
            found.add(name)
    if found != set(info['files']) or any(
            digest(read(PACKAGED_PLUGIN / name)) != wanted for name, wanted in info['files'].items()):
        raise Error(f'{PACKAGED_PLUGIN} differs from this release; reinstall omarchy-himmelblau')
    return info


def plugin_link(home):
    """Where Omarchy finds the lock plugin: a link to the packaged plugin, nothing else."""
    plugins = home / '.config/omarchy/plugins'
    user_path_guard(home, plugins)
    link = plugins / manifest('fixed-plugin')['id']
    return link


def fixed_plugin_files():
    """Check the work account's lock plugin: the link, the packaged files, and the Omarchy
    lock source they were made from."""
    _, home = canonical_user()
    link = plugin_link(home)
    if not link.is_symlink() and not link.exists():
        raise Error('The lock plugin is not installed: run omarchy-himmelblau onboard')
    if not link.is_symlink() or os.readlink(link) != str(PACKAGED_PLUGIN):
        raise Error(f'{link} must be a link to {PACKAGED_PLUGIN}. Move it out of '
                    f'{link.parent} and link the packaged plugin in its place; see '
                    '"Moving to the packaged plugin" in maintenance.md')
    info = packaged_plugin_files()
    if changed_lock_files():
        raise Error(f'Unsupported installed Omarchy lock source for fixed plugin. {UPDATE_BOTH}')
    return info


def changed_lock_files():
    """Omarchy lock files that differ from those the lock plugin was made from, or can't
    be read. doctor and status both refuse them."""
    def matches(name, wanted):
        try:
            return digest(read(LOCK.parent / name) or b'') == wanted
        except (Error, OSError):
            return False
    return [name for name, wanted in manifest('fixed-plugin')['upstream'].items()
            if not matches(name, wanted)]


def lock_prerequisites():
    # The lock uses only the dedicated service; stock PAM matters to setup/repair.
    data = read(PAM)
    if data is None or digest(data) != manifest('lock-pam')['after']:
        if data is not None and any(older_release(version)['lock-pam'] == digest(data)
                                    for version in manifest('releases')):
            raise Error('Root upgrade pending: run sudo omarchy-himmelblau upgrade')
        raise Error('Dedicated lock PAM is missing or changed')
    metadata = PAM.stat()
    if metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) != 0o644:
        raise Error('Unsafe dedicated lock PAM metadata')


def plugin_status(quiet=False):
    user_required()
    lock_prerequisites()
    info = fixed_plugin_files()
    plugins = native_plugins()
    candidates = [plugin for plugin in plugins if plugin['id'] == info['id']]
    if (len(candidates) != 1 or candidates[0].get('firstParty') is not False
            or candidates[0].get('clonedFrom') != 'omarchy.lock'):
        raise Error('Native discovery did not confirm the fixed third-party lock plugin')
    enabled = lock_implementations(plugins)
    if len(enabled) != 1 or enabled[0]['id'] != info['id']:
        raise Error('Fixed lock plugin must be the only enabled lock implementation')
    if not quiet:
        print('Fixed lock plugin source and prerequisites match.')


def locker_preflight():
    """Run by the lock plugin after it locks: a failure shows a warning on the lock screen."""
    plugin_status(quiet=True)


def terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


class Cancelled(Exception):
    """The user left a prompt. onboard exits 130, which closes Omarchy's floating terminal."""


def gum(*arguments):
    """One of Omarchy's own prompts, in its theme's colours. Its answer is on stdout."""
    style = {key: value for key, value in os.environ.items()
             if key in ('TERM', 'COLORTERM') or key.startswith('GUM_')}
    return subprocess.run([str(GUM), *arguments], env={**COMMAND_ENV, **style}, cwd='/',
                          stdout=subprocess.PIPE, text=True, check=False)


def ask(prompt, placeholder=''):
    if GUM.exists():
        result = gum('input', '--no-show-help', '--prompt', prompt, '--placeholder', placeholder)
        if result.returncode != 0:
            raise Cancelled
        return result.stdout.strip()
    try:
        return input(prompt).strip()
    except EOFError:
        raise Cancelled from None


def confirm(prompt):
    if GUM.exists():
        code = gum('confirm', '--default=false', prompt).returncode
        if code not in (0, 1):  # 1 is No; anything else is Ctrl-C or a failure.
            raise Cancelled
        return code == 0
    return ask(f'{prompt} [y/N] ').lower() in ('y', 'yes')


def heading(text):
    print(f'\n\033[1m{text}\033[0m', flush=True)


def guide(text):
    """Print onboard's text between words, not wherever its terminal's edge falls."""
    width = min(shutil.get_terminal_size().columns, 90)
    for line in text.split('\n'):
        print(textwrap.fill(line, width, break_long_words=False, break_on_hyphens=False,
                            subsequent_indent='   ' if re.match(r'\d\. ', line) else ''), flush=True)


def interactive(argv, env):
    """Run a command on this terminal, so the user answers its prompts (sudo, MFA, PIN)."""
    print(f'\n$ {" ".join(argv)}', flush=True)
    return subprocess.run(argv, env=env, cwd='/', check=False).returncode == 0


def step(argv, env, failure):
    if not interactive(argv, env):
        raise Error(f'{failure}. Nothing after it ran; run omarchy-himmelblau onboard again '
                    'to retry.')


def onboard():
    """Guide the README's setup steps; every root step goes through sudo, which asks."""
    user_required()
    if not terminal():
        raise Error('Run onboard in a terminal: it asks questions, and sudo asks for a password')
    recorded = read(RECOVERY_ACCOUNT)
    if recorded is None:
        onboard_system()
        return
    upn, _, uid = recorded.decode('ascii').splitlines()[:3]
    if int(uid) != os.getuid():
        # setup writes this record first, so only doctor can tell that the rest is there.
        heading(f'Check the setup for {upn}')
        step(['/usr/bin/sudo', SELF, 'doctor'], {**COMMAND_ENV, 'TERM': os.environ.get('TERM', 'dumb')},
             'Do not reboot yet: doctor found a problem')
        require_current_login('Setup is done, but do not reboot yet')
        guide(f'\nSetup is done for {upn}. Reboot if you have not since setup, and sign in as '
              f'{upn}. A notification there finishes the last part, the lock; or run '
              'omarchy-himmelblau onboard.')
        return
    onboard_plugin(upn)


def require_current_login(so_far):
    """onboard ends with a reboot. While Omarchy's login screen differs from the one the
    companion's copy was made from, that would leave the local administrator no graphical
    sign-in and the work account only its PIN, so stop there. setup itself allows it."""
    changed = changed_login_files()
    if changed:
        raise Error(f'{so_far}: Omarchy\'s login screen changed ({", ".join(changed)}) since this '
                    'companion\'s copy was made, so at the next boot it would sign in only the '
                    f'work account, with its PIN. {UPDATE_BOTH}, then run '
                    'omarchy-himmelblau onboard again')


def onboard_system():
    require_current_login('Nothing changed')
    local = pwd.getpwuid(os.getuid()).pw_name
    guide('This sets up Entra ID sign-in on this computer for one work account, in three '
          'steps. Each root step runs through sudo, which asks for your password.\n')
    upn = ask('Work account: ', 'alice@example.com')
    domain, upn = identity(upn.rpartition('@')[2], upn)
    admin = confirm(f'Let {upn} use sudo with its PIN or password?')
    env = {**COMMAND_ENV, 'TERM': os.environ.get('TERM', 'dumb')}
    guide(f'1. Set domain = {domain} in {CONFIG} and start himmelblaud.'
          f'\n2. Sign in as {upn} once: with its Hello PIN if this computer has one, otherwise '
          'with its password and MFA, then set a PIN. A first sign-in can register this '
          'computer as a device in your tenant.'
          f'\n3. Run setup for {upn}{" as an administrator" if admin else ""}: the login '
          'screen and lock accept the work account, and autologin ends.\n')
    if not confirm('Start?'):
        guide('Nothing changed.')
        return
    heading('Step 1 of 3: start Himmelblau')
    step(['/usr/bin/sudo', SELF, 'prepare', '--domain', domain, '--user', upn], env,
         'Step 1 failed')
    heading(f'Step 2 of 3: sign in as {upn}')
    step(['/usr/bin/aad-tool', 'auth-test', '--name', upn], env,
         'The first sign-in did not succeed')
    heading('Step 3 of 3: set up the login screen and lock')
    guide(f'Setup writes the files the README lists and points greetd at the companion\'s '
          f'login screen. After a reboot nobody is signed in at boot: {local} signs in with '
          f'its name and password, {upn} with its PIN. rollback undoes it.\n')
    if not confirm('Run setup?'):
        guide('Stopped before setup. Run omarchy-himmelblau onboard again to continue.')
        return
    require_current_login('Stopped before setup')
    step(['/usr/bin/sudo', SELF, 'setup', '--domain', domain, '--user', upn,
          *(['--admin'] if admin else [])], env, 'Setup refused or failed')
    step(['/usr/bin/sudo', SELF, 'doctor'], env,
         'Do not reboot yet: doctor found a problem')
    require_current_login('Setup is done, but do not reboot yet')
    guide(f'\nDone. Reboot and sign in as {upn}. A notification there finishes the last part, '
          'the lock; or run omarchy-himmelblau onboard.')


def onboard_plugin(upn):
    _, home = canonical_user()
    env = {**user_environment(), 'TERM': os.environ.get('TERM', 'dumb')}
    plugin = manifest('fixed-plugin')['id']
    lock_prerequisites()
    heading('Last step: set up the lock')
    link = plugin_link(home)
    if not link.is_symlink() and not link.exists():
        guide(f'Linking the lock plugin from the package: {link} -> {PACKAGED_PLUGIN}')
        link.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.symlink(PACKAGED_PLUGIN, link)
    # Enabling turns omarchy.lock off: check the link and the packaged files first.
    fixed_plugin_files()
    for attempt in range(10):  # The running shell finds a new plugin a moment later.
        ours = [entry for entry in native_plugins() if entry['id'] == plugin]
        if ours or attempt == 9:
            break
        time.sleep(1)
    if not ours:
        raise Error('Native discovery did not find the lock plugin')
    if not ours[0]['enabled']:
        step(['/usr/bin/omarchy', 'plugin', 'enable', plugin], env, 'Enabling the plugin failed')
    # The running shell records the enable (and turns omarchy.lock off) a moment later.
    for attempt in range(5):
        try:
            plugin_status()
            break
        except Error:
            if attempt == 4:
                raise
            time.sleep(1)
    guide(f'\nDone. Log out and sign back in as {upn} before relying on the lock.')


def onboard_notice():
    """Run at every desktop login (XDG autostart). While the work account's lock plugin is
    off, a notification opens onboard to finish. Read-only, and silent for anyone else."""
    recorded = read(RECOVERY_ACCOUNT)
    if recorded is None or int(recorded.decode('ascii').splitlines()[2]) != os.getuid():
        return
    env = user_environment()
    run(['/usr/bin/omarchy-notification-wait', '60'], env=env, timeout=90)
    plugin = manifest('fixed-plugin')['id']
    off = False
    for attempt in range(10):  # A starting shell lists its plugins a moment later.
        try:
            if any(entry['id'] == plugin and entry['enabled'] for entry in native_plugins()):
                return
            off = True
        except (Error, OSError, subprocess.SubprocessError):
            pass  # The shell isn't answering yet.
        time.sleep(1)
    if off:
        run(['/usr/bin/omarchy-notification-send', '--transient', '-u', 'critical', '-g', '\U000f033e',
             'Finish setting up your lock', 'One step is left before you can rely on it. '
             'Click to finish.', '--exec', FLOATING_TERMINAL, SELF, 'onboard'], env=env, timeout=10)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--development', action='store_true',
                        help='use checkout assets (unprivileged checkout runs only)')
    parser.add_argument('--version', action='version', version=VERSION)
    sub = parser.add_subparsers(dest='command', required=True)
    setup_parser = sub.add_parser('setup', help='configure one Entra account (root)')
    setup_parser.add_argument('--domain', required=True)
    setup_parser.add_argument('--user', required=True)
    setup_parser.add_argument('--admin', action='store_true',
                              help='allow the account to use sudo with its password or PIN')
    sub.add_parser('onboard', help='walk through setup and the lock plugin (desktop user)')
    sub.add_parser('onboard-notice', help='remind the work account to finish onboard '
                   '(desktop user, at login)')
    prepare_parser = sub.add_parser('prepare', help='set domain and start himmelblaud before '
                                    'the first sign-in (root)')
    prepare_parser.add_argument('--domain', required=True)
    prepare_parser.add_argument('--user', required=True)
    # status is the same check as plugin-status.
    for command in ('doctor', 'status', 'repair', 'plugin-status', 'locker-preflight'):
        sub.add_parser(command)
    sub.add_parser('upgrade', help='move an older release\'s setup to this release (root)')
    sub.add_parser('finish-upgrade', help='finish an upgrade after a package change, or say what '
                   'is left (root, pacman hook)')
    sub.add_parser('removal-check', help='refuse package removal while set up (root, pacman hook)')
    sub.add_parser('restore-nss', help='put himmelblau back in nsswitch.conf after omarchy-settings '
                   'replaces it (root, pacman hook)')
    for command in ('rollback', 'recover'):
        recovery_parser = sub.add_parser(command)
        recovery_parser.add_argument('--recovery-only', action='store_true',
                                     help='skip the live session check')
    policy_parser = sub.add_parser('policy', help='set apply_policy in himmelblau.conf (root)')
    policy_choice = policy_parser.add_mutually_exclusive_group(required=True)
    policy_choice.add_argument('--enable', dest='policy_enabled', action='store_true')
    policy_choice.add_argument('--disable', dest='policy_enabled', action='store_false')
    args = parser.parse_args(argv)
    if args.development:
        if os.geteuid() == 0:
            raise Error('--development refuses to run as root')
        if Path(__file__).resolve().parent.name != 'src':
            raise Error('--development works only as python3 src/omarchy_himmelblau.py in a checkout')
        global ASSETS
        ASSETS = Path(__file__).resolve().parents[1] / 'assets'
    if args.command in ('status', 'plugin-status'):
        plugin_status()
    elif args.command == 'locker-preflight':
        locker_preflight()
    elif args.command == 'onboard':
        try:
            onboard()
        except (Cancelled, KeyboardInterrupt):
            guide('\nStopped. Run omarchy-himmelblau onboard again to continue.')
            sys.exit(130)
    elif args.command == 'onboard-notice':
        user_required()
        onboard_notice()
    else:
        root_required()
        if args.command == 'doctor':
            doctor()
        elif args.command == 'setup':
            setup(args.domain, args.user, args.admin)
        elif args.command == 'prepare':
            prepare(args.domain, args.user)
        elif args.command == 'policy':
            policy(args.policy_enabled)
        elif args.command == 'repair':
            repair()
        elif args.command == 'upgrade':
            upgrade()
        elif args.command == 'finish-upgrade':
            finish_upgrade()
        elif args.command == 'removal-check':
            removal_check()
        elif args.command == 'restore-nss':
            restore_nss()
        elif args.command == 'rollback':
            rollback(args.recovery_only)
        elif args.command == 'recover':
            recover(args.recovery_only)


def cli(argv=None):
    try:
        main(argv)
    except subprocess.TimeoutExpired as error:
        sys.exit(f'Command timed out: {error.cmd[0]}')
    except subprocess.CalledProcessError as error:
        # Never print subprocess output: PAM and configuration text can contain secrets.
        sys.exit(f'Command failed: {error.cmd[0]}')
    except (Error, OSError, ValueError) as error:
        sys.exit(str(error))


if __name__ == '__main__':
    cli()
