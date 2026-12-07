import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def release_repository(root):
    """A minimal clean checkout with the release exporter and a companion recipe."""
    (root / 'tools').mkdir()
    shutil.copyfile(ROOT / 'tools/prepare-release.py', root / 'tools/prepare-release.py')
    (root / 'packaging').mkdir()
    (root / 'packaging/PKGBUILD').write_text("pkgver=1.0.0\npkgrel=1\nsha256sums=('@SOURCE_SHA256@')\n")
    (root / 'README.md').write_text('readme\n')
    git = ['git', '-C', str(root), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid']
    subprocess.run([*git, 'init', '-q'], check=True)
    subprocess.run([*git, 'add', '-A'], check=True)
    subprocess.run([*git, 'commit', '-q', '-m', 'release'], check=True)
    return subprocess.check_output([*git, 'rev-parse', 'HEAD']).decode().strip()


def prepare(root, output):
    return subprocess.run(['python3', str(root / 'tools/prepare-release.py'), str(output)],
                          capture_output=True, timeout=30)


class ReleaseTest(unittest.TestCase):
    def test_export_refuses_dirty_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'tools').mkdir()
            shutil.copyfile(ROOT / 'tools/prepare-release.py', root / 'tools/prepare-release.py')
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            result = prepare(root, root / 'out')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'clean committed worktree', result.stderr)
            self.assertFalse((root / 'out').exists())

    def test_export_pins_the_archive_into_the_companion_recipe(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'checkout'
            root.mkdir()
            commit = release_repository(root)
            output = Path(temp) / 'release'
            result = prepare(root, output)
            self.assertEqual(result.returncode, 0, result.stderr)
            archive = (output / 'source.tar.gz').read_bytes()
            digest = hashlib.sha256(archive).hexdigest()
            record = json.loads((output / 'release.json').read_text())
            self.assertEqual(record['commit'], commit)
            self.assertEqual(record['source_sha256'], digest)
            self.assertEqual(record['version'], '1.0.0')
            self.assertEqual(set(record), {'commit', 'tree', 'source_sha256', 'version'})
            self.assertEqual((output / 'companion/source.tar.gz').read_bytes(), archive)
            self.assertIn(f"sha256sums=('{digest}')", (output / 'companion/PKGBUILD').read_text())
            self.assertEqual(sorted(p.name for p in output.iterdir()),
                             ['companion', 'release.json', 'source.tar.gz'])
            # Deterministic: the same commit exports the same bytes.
            again = Path(temp) / 'again'
            self.assertEqual(prepare(root, again).returncode, 0)
            self.assertEqual((again / 'source.tar.gz').read_bytes(), archive)
            self.assertIn(b'omarchy-himmelblau/README.md', gzip.decompress(archive))

    def test_export_requires_one_argument(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            release_repository(root)
            result = subprocess.run(['python3', str(root / 'tools/prepare-release.py')],
                                    capture_output=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'Usage', result.stderr)


if __name__ == '__main__':
    unittest.main()
