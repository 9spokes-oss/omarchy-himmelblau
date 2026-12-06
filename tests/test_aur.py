"""The AUR recipe stays in step with the release recipe and the version pin."""
import importlib.util
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('companion', ROOT / 'src/omarchy_himmelblau.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

AUR_COMPANION = ROOT / 'packaging/aur/omarchy-himmelblau/PKGBUILD'


def recipe(path, *names):
    """Source a PKGBUILD in bash and return the named variables."""
    script = f'source {str(path)!r} >/dev/null; ' + '; '.join(f'declare -p {name}' for name in names)
    return subprocess.run(['bash', '-c', script], capture_output=True, text=True, check=True,
                          timeout=10, env={'PATH': '/usr/bin:/bin'}).stdout


def value(path, name):
    return re.search(rf'^declare -- {name}="([^"]*)"$', recipe(path, name), re.M)[1]


@unittest.skipUnless(shutil.which('bash'), 'bash is required to read PKGBUILDs')
class AurRecipeTest(unittest.TestCase):
    def test_versions_agree(self):
        self.assertEqual(value(AUR_COMPANION, 'pkgver'), m.VERSION)

    def test_companion_dependencies_match_release_except_omarchy(self):
        def depends(path):
            script = f'source {str(path)!r} >/dev/null; printf "%s\\n" "${{depends[@]}}"'
            return subprocess.run(['bash', '-c', script], capture_output=True, text=True, check=True,
                                  timeout=10, env={'PATH': '/usr/bin:/bin'}).stdout.split()
        release = depends(ROOT / 'packaging/PKGBUILD')
        self.assertIn('omarchy', release)
        self.assertEqual(depends(AUR_COMPANION), [d for d in release if d != 'omarchy'])

    def test_aur_repository_is_publishable(self):
        self.assertTrue(AUR_COMPANION.read_text().startswith('# Maintainer: @MAINTAINER@\n'))
        self.assertIn('Permission to use, copy, modify, and/or distribute',
                      (AUR_COMPANION.parent / 'LICENSE').read_text())


if __name__ == '__main__':
    unittest.main()
