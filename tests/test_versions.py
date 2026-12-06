"""Every version pin agrees with its one source.

Sources: `manifest.json` for the plugin (generate.py copies it into patches.json) and the
`VERSION` constant in src/omarchy_himmelblau.py for the companion. The installed companion
cannot read a PKGBUILD, so the copies it needs are checked here.
"""
import importlib.util
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('companion', ROOT / 'src/omarchy_himmelblau.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def pkgbuild(path, key):
    return re.search(rf'^{key}=(\S+)$', (ROOT / path).read_text(), re.M)[1]


class VersionPinTest(unittest.TestCase):
    def test_plugin_and_companion_versions_agree(self):
        plugin = json.loads((ROOT / 'manifest.json').read_text())['version']
        fixed = json.loads((ROOT / 'assets/patches.json').read_text())['fixed-plugin']['version']
        self.assertEqual(fixed, plugin)
        self.assertEqual(m.VERSION, plugin)
        self.assertEqual(pkgbuild('packaging/PKGBUILD', 'pkgver'), m.VERSION)

    def test_upgrade_releases_are_older_releases(self):
        releases = json.loads((ROOT / 'assets/patches.json').read_text())['releases']
        number = lambda version: tuple(int(part) for part in version.split('.'))
        # Empty until a release after 0.7.0: earlier releases set up Omarchy 4.5's SDDM.
        for version, entry in releases.items():
            self.assertLess(number(version), number(m.VERSION))
            self.assertGreaterEqual(number(version), (0, 7, 0))
            self.assertRegex(entry['lock-pam'], '^[0-9a-f]{64}$')
            self.assertTrue(all(isinstance(value, str) for value in entry['plugin-files'].values()))

if __name__ == '__main__':
    unittest.main()
