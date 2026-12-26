# Building and verifying a release

The recipes in `packaging/` are templates and cannot build from an arbitrary
checkout. Release from a clean, reviewed commit: the exporter ships only `git
archive` content and records the commit, tree and archive hash. Never run
`makepkg` as root.

```sh
make test
make pam-stack-test
python3 tools/prepare-release.py /path/outside-checkout/release
cd /path/outside-checkout/release/companion
makepkg --noconfirm
```

`prepare-release.py` writes `source.tar.gz` (companion, patches, recipes, tests),
`release.json` (commit, tree, archive hash and version) and `companion/`, the release
recipe with the archive's checksum filled in. The same commit always exports the same
archive. It refuses a dirty worktree and an existing output directory.

Install build dependencies in a disposable Arch environment. Installing the package
starts no services and configures no PAM.

Generate package checksums after the final build. Keep `release.json`, the package
archive, `source.tar.gz` and `SHA256SUMS` together.

## When Omarchy changes its login screen

The login screen copy pins the Omarchy files it was made from
(`login/upstream.sha256`). After an Omarchy release changes one, installed copies
fall back to Omarchy's own greeter (PIN sign-in only). Update
`tests/fixtures/splash/` from the new Omarchy tag, rebase `assets/login-screen.patch`
and `assets/login-last-user.patch`,
update the hashes in `login/generate.py`, regenerate with `python3 login/generate.py`
and release. Once Omarchy's own login screen carries the whole PAM conversation, drop
the copy, the drop-in and the companion's greetd configuration instead.

## Releases upgrade accepts

`upgrade` moves a setup from any release listed under `releases` in
`assets/patches.json`. The list starts at `0.7.0`, the first release for Omarchy 4.6;
0.6.x setups on Omarchy 4.5 are rolled back there and set up again on 4.6. When
you bump `VERSION`, add the release being replaced, from its tagged
`assets/patches.json`:

```json
"X.Y.Z": {
  "lock-pam": "<its lock-pam.after>"
}
```

Keep the older entries, so skipped releases still upgrade. List only releases whose
state uses the current format (`SCHEMA`), from 0.7.0 on.

`upgrade` rewrites only the lock PAM service. If a release changes any other file
`setup` writes (the patched `system-auth`, the PIN-change service, the greetd drop-in
or configuration, the admin rule or the recovery-account policy), `upgrade` refuses with "Upgrade cannot change"; if it
adds or removes one, `upgrade` refuses the managed file set. Extend `upgrade` and its
tests for that change, or say in the release notes that the release needs
`rollback`, then `setup`.

A release that changes none of these finishes itself: the package's pacman hook runs
`upgrade`, which then only records the new version.

A release that changes `lock-pam.after` isn't finished by the hook, and makes `upgrade` refuse while a graphical
session runs, so it needs a logout. Between the package upgrade and `upgrade`, the
lock's setup check warns (`status` says "Root upgrade pending"), but the lock still
locks. Say so in its release notes.

The lock plugin ships in the package (`/usr/share/omarchy-himmelblau/lock-plugin`), so
it reaches users only with a companion release, and `status` passes only for exactly
that release's files. After `plugin/generate.py`, check that `make install` still
installs every file in `fixed-plugin.files`.

## Publishing

- Publish from the reviewed commit as an experimental prerelease, listing what was
  validated and the known limitations.
- Before publishing, review all reachable Git history and the release files for
  private data, check third-party licenses and source provenance, and record VM
  acceptance. Release nothing containing private VM files, account, tenant or
  device identifiers, credentials, or authentication traces.
- Users should verify checksums through a trusted channel before `pacman -U`.
  Without a separate signature, checksums catch mismatches but not a compromise of
  the channel that serves them.
- CI runs the unit tests and the lock conversation tests, but it does not replace
  real tenant authentication or desktop acceptance.
- An upstream PR or marketplace submission stays pending until its maintainers
  accept it.

## AUR

`packaging/aur/omarchy-himmelblau` is the AUR recipe. It builds from the tagged GitHub
release archive instead of a local export, and checks that the tag still points at the
reviewed commit. `tests/test_aur.py` checks that its version, dependencies and
`build()` match the release recipe.

- **No `omarchy` dependency.** The `omarchy` package is only in Omarchy's own
  repository, so an AUR package can't depend on it. `setup` refuses to run without
  Omarchy's lock source instead. This is the only intended difference from the
  release recipe's dependencies.
- **Himmelblau comes first.** The recipe needs `himmelblau>=4.0.8`. Update the AUR's
  `himmelblau` package through its maintainer, or adopt it if it is orphaned, rather
  than uploading a duplicate.

To publish after tagging `vX.Y.Z` and pushing the tag:

1. Replace `@RELEASE_SHA256@` with the archive checksum (`updpkgsums`),
   `@MAINTAINER@` with the AUR account holder's `Name <address at domain dot tld>`,
   and `@RELEASE_COMMIT@` with the tag's full commit hash.
2. Build it in a clean Arch environment. Never use `--nocheck`.
3. Generate `.SRCINFO` with `makepkg --printsrcinfo > .SRCINFO` and push the recipe
   with its `LICENSE` (0BSD, covering the recipe only) to its AUR repository
   (`ssh://aur@aur.archlinux.org/omarchy-himmelblau.git`). Don't commit filled-in
   checksums or `.SRCINFO` back to `packaging/aur/`; the template keeps the
   placeholders.
