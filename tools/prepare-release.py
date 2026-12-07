#!/usr/bin/python3
"""Export a clean committed tree and the checksum-pinned companion makepkg input.

Nothing installs packages, changes services, or reads private lab files.
"""
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

root = Path(__file__).resolve().parents[1]

def git(*args):
    return subprocess.check_output(['/usr/bin/git', '-C', str(root), *args])
if git('status', '--porcelain', '--untracked-files=all'):
    raise SystemExit('Release export requires a clean committed worktree, including untracked files')
if len(sys.argv) != 2:
    raise SystemExit('Usage: prepare-release.py RELEASE_DIRECTORY')
commit = git('rev-parse', 'HEAD').decode().strip()
tree = git('rev-parse', commit + '^{tree}').decode().strip()
def committed(path):
    return git('show', commit + ':' + path)
output = Path(sys.argv[1]).resolve()
output.mkdir(parents=True, exist_ok=False)
archive = gzip.compress(git('archive', '--format=tar', '--prefix=omarchy-himmelblau/', commit), mtime=0)
digest = hashlib.sha256(archive).hexdigest()
(output / 'source.tar.gz').write_bytes(archive)
version = re.search(r'^pkgver=(\S+)$', committed('packaging/PKGBUILD').decode(), re.M)[1]
record = {'commit': commit, 'tree': tree, 'source_sha256': digest, 'version': version}
(output / 'release.json').write_text(json.dumps(record, indent=2) + '\n')
directory = output / 'companion'
directory.mkdir()
(directory / 'source.tar.gz').write_bytes(archive)
recipe = committed('packaging/PKGBUILD').decode().replace('@SOURCE_SHA256@', digest)
(directory / 'PKGBUILD').write_text(recipe)
print('Clean source export:', commit)
print('Build companion/ with makepkg.')
