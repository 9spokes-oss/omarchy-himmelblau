#!/usr/bin/python3 -I
"""Generate/check the distributable lock from pinned upstream fixtures + patches.

Two layers: Omarchy's own pam-conversation change (assets/lock-omarchy-conversation.patch,
from Omarchy's pam-conversation branch, until Omarchy merges it), then the clone's own
features (assets/lock-conversation.patch, assets/lock-view.patch): PIN reset, its backoff,
the prompt timeout, the setup check and the companion's PAM service."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = 'ce72105dcd52e2708d291c824a55683700d11928'  # v4.6.2
ORIGINAL = {
    'Service.qml': '2b17d5bd3dc248d1a52c9477a529142ac6833227b942f8d215e83e9d0d3c53ce',
    'LockView.qml': '24b0833d34db9e6b21dc83460c31ddd011f7ac7ae2ddf8257d03e641bfb929bd',
    'FingerprintModel.js': '6684762de3e3b88445a165344a9093e8faedb0647137199f16ffd1861db6f87c',
    'poster.sh': '4941c8ae143a0ed0b226a6c54e1f94cbdd5937907cc01d0d0866c0cf34d916df',
    'lock-manifest.json': '58af8610a79045dfc09b541a5c2fdfd2e8886624549a49114ba424b4833cc546',
}
# After Omarchy's pam-conversation change (its commit 86340095b, moved to v4.6.2).
CONVERSATION = {
    'Service.qml': 'ca9b40846f4ae0daf109806b17496bf09a4ed707e6d3800d362113d97b9d4e5a',
    'LockView.qml': '7f6401d1dbbe85d2d5ecdd87cf7dc9e55516d709ea43c032baeb930801271f0d',
}
PATCH_ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'}


def apply(work, patch):
    subprocess.run(['/usr/bin/patch', '--batch', '--fuzz=0', '-p1', '-d', work],
                   input=(ROOT / 'assets' / patch).read_bytes(), check=True,
                   capture_output=True, timeout=5, env=PATCH_ENV)


def generated():
    manifest = json.loads((ROOT / 'assets/patches.json').read_text())
    output = {}
    sources = {}
    for filename, expected in ORIGINAL.items():
        source = (ROOT / 'tests/fixtures' / filename).read_bytes()
        if hashlib.sha256(source).hexdigest() != expected:
            raise SystemExit('Upstream fixture hash mismatch')
        sources[filename] = source
    with tempfile.TemporaryDirectory() as work:
        for filename in CONVERSATION:
            (Path(work) / filename).write_bytes(sources[filename])
        apply(work, 'lock-omarchy-conversation.patch')
        for filename, expected in CONVERSATION.items():
            sources[filename] = (Path(work) / filename).read_bytes()
            if hashlib.sha256(sources[filename]).hexdigest() != expected:
                raise SystemExit('Omarchy conversation patch hash mismatch')
        for filename, key in (('Service.qml', 'lock-conversation'), ('LockView.qml', 'lock-view')):
            apply(work, key + '.patch')
            sources[filename] = (Path(work) / filename).read_bytes()
            if hashlib.sha256(sources[filename]).hexdigest() != manifest[key]['after']:
                raise SystemExit('Generated patched source hash mismatch')
    for filename, source in sources.items():
        if filename != 'lock-manifest.json':
            output['plugin/' + filename] = source
    output['plugin/LICENSE'] = (ROOT / 'LICENSE').read_bytes()
    provenance = {'upstream_repository':'https://github.com/omacom/omarchy', 'upstream_commit':UPSTREAM,
                  'upstream_path':'shell/plugins/lock', 'upstream_sha256':ORIGINAL,
                  'patches': {name: hashlib.sha256((ROOT / 'assets' / name).read_bytes()).hexdigest()
                              for name in ('lock-omarchy-conversation.patch', 'lock-conversation.patch',
                                           'lock-view.patch')},
                  'omarchy_conversation_sha256': CONVERSATION,
                  'generated_sha256':{name:hashlib.sha256(data).hexdigest() for name,data in output.items()}}
    output['plugin/provenance.json'] = (json.dumps(provenance, indent=2) + '\n').encode()
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    output = generated()
    for name, data in output.items():
        path = ROOT / name
        if args.check:
            if not path.is_file() or path.read_bytes() != data:
                raise SystemExit('Generated plugin drift; run plugin/generate.py explicitly')
        else:
            path.write_bytes(data)
            path.chmod(0o644 if path.suffix != '.sh' else 0o755)
    fixed_files = ['manifest.json', 'plugin/UPSTREAM-LICENSE', 'plugin/generate.py', *output]
    manifest_path = ROOT / 'assets/patches.json'
    manifest = json.loads(manifest_path.read_text())
    plugin = json.loads((ROOT / 'manifest.json').read_text())
    fixed = {'id':plugin['id'], 'version':plugin['version'],
             'upstream':{('manifest.json' if name == 'lock-manifest.json' else name): value for name,value in ORIGINAL.items()},
             'files':{name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in fixed_files}}
    if args.check:
        if manifest.get('fixed-plugin') != fixed:
            raise SystemExit('Companion fixed-plugin hash map differs')
    else:
        manifest['fixed-plugin'] = fixed
        manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    main()
