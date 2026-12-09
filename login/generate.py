#!/usr/bin/python3 -I
"""Generate/check the companion's login screen from pinned Omarchy 4.6 fixtures + a patch.

Omarchy 4.6's greeter answers only PAM's first prompt. Until Omarchy's own login screen
carries PAM's whole conversation, the companion ships a copy with that change
(assets/login-screen.patch), plus its own prefill of the last user's name
(assets/login-last-user.patch), and greetd runs it (setup's drop-in and configuration).
Only the files that differ are copies; the package links every other ui/*.qml to
Omarchy's own. upstream.sha256 pins every Omarchy file the copy was made from or links
to: when one changes, the launcher runs Omarchy's own greeter instead.
"""
import argparse
import hashlib
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/splash'
UPSTREAM = '6b6da2112e2a08afdd92313d41f02ba011beeaa1'  # v4.6.0
STOCK = '/usr/share/omarchy/default/splash'
TREE = '/usr/lib/omarchy-himmelblau/login'
RECOVERY_ACCOUNT = '/etc/omarchy-himmelblau/recovery-account'
COPIED = ('greeter', 'greeter.lua', 'ui/greeter.qml', 'ui/Splash.qml')
PATCHES = ('login-screen.patch', 'login-last-user.patch')
PATCHED = {  # What the patches must produce, before the companion's own path changes.
    'greeter': '0b43c0b43ab021070cefa62574e3cff43a0fd182adcc0f7951ecc50cac7df676',
    'ui/greeter.qml': '54bd7553239119f8ef70670a378971dddce40e64dd567a9188f702c06d0a0b30',
    'ui/Splash.qml': '74e1e147495c9da2053380de446b0138c6c9562206e3577792d33d45dd237908',
}
GATE = f'''# omarchy-himmelblau's login screen until Omarchy's carries PAM's whole conversation:
# Omarchy 4.6's greeter with the conversation patch. When Omarchy's own login screen
# has changed since this copy was made, its greeter instead, for the configured work
# account: it answers PAM's first prompt (the Hello PIN) but no more, so PIN sign-in
# works and MFA, PIN enrolment and other accounts don't. doctor reports it.
if ! (cd {STOCK} && sha256sum --quiet --check {TREE}/upstream.sha256) >/dev/null 2>&1; then
  user=$(head -n 1 {RECOVERY_ACCOUNT} 2>/dev/null || true)
  echo "omarchy-himmelblau: Omarchy's login screen changed since this copy; using its own greeter for ${{user:-the first account}}" |
    systemd-cat --identifier=omarchy-himmelblau-greeter --priority=warning
  exec {STOCK}/greeter "$user"
fi
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def replace_once(data, old, new):
    if data.count(old) != 1:
        raise SystemExit(f'Expected one {old!r}')
    return data.replace(old, new)


def generated():
    pinned = {}
    for line in (FIXTURES / 'upstream.sha256').read_text().splitlines():
        digest, name = line.split('  ', 1)
        pinned[name] = digest
    files = {}
    for name in COPIED:
        data = (FIXTURES / name).read_bytes()
        if sha(data) != pinned.get(name):
            raise SystemExit(f'Upstream fixture hash mismatch: {name}')
        files[name] = data
    with tempfile.TemporaryDirectory() as work:
        for name in PATCHED:
            (Path(work) / name).parent.mkdir(parents=True, exist_ok=True)
            (Path(work) / name).write_bytes(files[name])
        for patch in PATCHES:
            subprocess.run(['/usr/bin/patch', '--batch', '--fuzz=0', '-p1', '-d', work],
                           input=(ROOT / 'assets' / patch).read_bytes(), check=True,
                           capture_output=True, timeout=5,
                           env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'})
        for name, expected in PATCHED.items():
            files[name] = (Path(work) / name).read_bytes()
            if sha(files[name]) != expected:
                raise SystemExit(f'Patched hash mismatch: {name}')
    launcher = files['greeter'].decode()
    shebang, rest = launcher.split('\n', 1)
    rest = replace_once(rest, f'Hyprland --config {STOCK}/greeter.lua',
                        f'Hyprland --config {TREE}/greeter.lua')
    files['greeter'] = f'{shebang}\n{GATE}{rest}'.encode()
    files['greeter.lua'] = replace_once(files['greeter.lua'].decode(),
                                        f'quickshell --path {STOCK}/ui/greeter.qml',
                                        f'quickshell --path {TREE}/ui/greeter.qml').encode()
    output = {f'login/{name}': data for name, data in files.items()}
    output['login/upstream.sha256'] = (FIXTURES / 'upstream.sha256').read_bytes()
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    for name, data in generated().items():
        path = ROOT / name
        if args.check:
            if path.read_bytes() != data:
                raise SystemExit(f'Generated file differs: {name}')
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o755 if name == 'login/greeter' else 0o644)


if __name__ == '__main__':
    main()
