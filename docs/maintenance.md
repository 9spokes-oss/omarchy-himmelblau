# Maintenance and validation

## Login and lock prompts, after 0.8.1

Checked on 2026-12-30 in a lab VM with Omarchy 4.6.2 and Himmelblau 4.0.11-3, using a
package built from the branch and a local account. A lab-only PAM module played
Himmelblau's messages, and a script stood in for the PIN change helper.

- Enter held for two seconds after the account name: 0.8.1's login screen sent 31 empty
  answers over six attempts, this one none. On both screens a held Enter answers one prompt.
- Messages in a row and prompts too long for the field show in full on both screens. On the
  lock they stay clear of the Cancel line and the setup warning; of 31 messages the last 12
  show.
- On the lock, Undo brings nothing back after an erase, and a visible prompt is typed hidden
  once the display has blanked.
- A real suspend dropped a sign-in left at a prompt, and closed the PIN change helper's input
  before the machine slept. The screen stayed locked both times.
- A failed PIN reset keeps the reason PAM gave. With the real lock service back, a wrong
  password was refused and the right one unlocked.
- With what a later review found also fixed: a password typed but not sent was erased when the
  display blanked, so Enter alone no longer unlocked, and half of one was erased with a note to
  start again. A lock request dropped a sign-in at a prompt and said so. A PIN reset that had
  reported success stayed a success when a lock request came before the helper exited.
- With 640x400 logical pixels and one free line, the number to match won over a long prompt and
  over that note.
- Not covered: how the lock looks after a resume (the VM's display stayed off, with virtio-gpu
  errors in the kernel log), an Entra sign-in or PIN reset, Omarchy 4.6.3, and more than one
  screen.

## 0.8.1: upgrades that finish themselves

Checked on 2026-12-24 in the lab VM, with Himmelblau 4.0.11-3. Only the upgrade path
changed: the lock, the login screen and every PAM file are 0.8.0's.

- One `omarchy update` moved Omarchy 4.6.0 to 4.6.2 and the companion 0.8.0 to 0.8.1 in the
  same transaction. The `nsswitch.conf` hook ran first, then the upgrade hook recorded the
  new version. The PAM files kept their hashes and `doctor` passed.
- The same from a state edited to say 0.7.5, after upgrading the companion alone and after
  reinstalling only `omarchy-settings`.
- With an edited managed file, a lock service that would change, a leftover journal, an
  unlisted release, or `himmelblaud` stopped, the transaction succeeded, the state stayed as
  it was, and the output named the reason.
- With 4.6.0's `omarchy-settings` put back, the hook warned against a reboot and changed
  nothing; upgrading `omarchy-settings` again finished the pending upgrade.
- With `himmelblaud` paused and its connection queue full, the hook gave up after 30 seconds
  and changed nothing. After a restart, the next transaction finished the upgrade.
- Not covered: a companion from the AUR in the same `omarchy update`, and a sign-in or
  unlock on this release.

## 0.8.0 on Omarchy 4.6.2

Checked on 2026-12-23 in a lab VM updated from Omarchy 4.6.0 with `omarchy update`, with
Himmelblau 4.0.11-3. Of the files the companion pins, 4.6.1 changed none and 4.6.2 two:

- **The lock's `Service.qml`**, in how it blanks and wakes a fingerprint reader. Its blank
  timer now leaves blanking to the idle monitor while input isn't idle, so the clone's
  idle monitor, like its timer, also blanks a prompt that waits for the user.
- **The login screen's `greeter.lua`**, which sets `QT_QPA_PLATFORM=wayland`.

Omarchy's PAM and `nsswitch.conf` files, pambase and greetd are the same as on 4.6.0.

- With the copies still from 4.6.0, `doctor` and `upgrade` refused, and after a reboot the
  login screen was Omarchy's own, for the work account.
- With this release, `doctor`, `status` and an `upgrade` from a state edited to say 0.7.5
  passed. The companion's login screen came back, and the Hello PIN signed in.
- The lock went dark after 14 s without input, both at rest and with a PIN reset prompt
  waiting, and a key lit it again. Escape cancelled the reset; the PIN unlocked.
- Not covered: a fingerprint reader, suspend and resume, and a first sign-in with password
  and MFA.

## 0.7.0 on Omarchy 4.6

Checked on 2026-12-06 in a lab VM installed unattended from the Omarchy 4.6.0 ISO
(LUKS, as every 4.6 install is; autologin on, as the installer leaves it), with
Himmelblau 4.0.8-4 and companion source from the `claude/greetd-0.7.0` branch.

What 4.6 changed and what carried over:

- **Login.** greetd `0.10.3-2.1` replaced SDDM. `/etc/greetd/config.toml` sets
  `[general] service = "omarchy-login"`; the login screen (Hyprland and Quickshell's
  `greeter.qml`) runs as the `greeter` user (uid 963) under `greetd-greeter`. Both
  services include the greetd package's own `/etc/pam.d/greetd`, which includes
  `system-local-login`, so the chain to `system-login` and `system-auth` is pambase's.
  greetd runs `account`, `setcred` and `open_session` for the greeter without
  `authenticate`, and autologin runs `setcred` without `authenticate`.
- **PAM baselines.** pambase `20260616-1`, `system-auth` at Omarchy's lockout baseline
  and pristine `system-login`, the same hashes as on 4.5, so the `system-auth` patch
  is unchanged. Omarchy's `omarchy-lock-password` is also unchanged.
- **The greeter account** is in `/etc/passwd`, so it passes `pam_localuser` and never
  reaches Himmelblau. With `himmelblaud` and its sockets stopped, the login screen
  restarted and a local sign-in worked; the container harness proves the same.
- **Ordering.** greetd is `display-manager.service`, so Himmelblau's drop-in
  `After=himmelblaud.service` applies, and `himmelblaud` is also ordered before
  `nss-user-lookup.target` and `systemd-user-sessions`. Nothing pulls in
  `network-online.target`, so neither waits for the network. `himmelblaud` takes about
  28 s to start on these VMs, which delays the login screen.
  The drop-in orders greetd after `himmelblaud` but doesn't pull it in, so only
  `systemctl enable himmelblaud himmelblaud-tasks` starts it at boot; `setup` refuses
  and `doctor` reports otherwise.
- **Autologin and the login screen.** The installer runs `omarchy-system-login <user>
  --autologin`, which adds `[initial_session]` to `/etc/greetd/config.toml`.
  `omarchy-system-login` rewrites that whole file on a reset, at provisioning and on
  `omarchy system login`, and refuses a UPN; Omarchy's greeter answers only PAM's first
  prompt. So `setup` doesn't touch it: a drop-in starts greetd with the companion's
  own configuration (no `[initial_session]`) and its copy of the login screen, made
  from v4.6.0 (`6b6da2112e2a08afdd92313d41f02ba011beeaa1`) plus Omarchy's
  login screen changes (`login/generate.py`, `assets/login-screen.patch`; its commit
  `f1571f2e2`, with what that adds to `Password.qml` kept in `Splash.qml`, so that
  `Password.qml` stays a link to Omarchy's, and with a long prompt giving way to PAM's
  latest line where there is no room for both). `assets/login-last-user.patch`, the
  companion's own, then prefills the account the last successful sign-in used.
- **nsswitch.** Reinstalling `omarchy-settings` copies Omarchy's own
  `/etc/nsswitch.conf` over Himmelblau's entries. The `restore-nss` pacman hook puts
  them back after the transaction; `setup` refuses and `doctor` reports it if they
  are still missing.
- **The lock clone** is regenerated from v4.6.0's `shell/plugins/lock`
  (`1b37ae97a9c2f52ed8ad156182f6b6505175d10e`, the same tree as the tag): Omarchy's
  `pam-conversation` change first (its commit `b93a3b680`, without its placement for
  themes that move the field), then the clone's own features. The companion checks only
  that Omarchy's installed lock files are v4.6.0's.
- **OpenSSL.** 4.6 ships OpenSSL 4.1. A Himmelblau package linked against OpenSSL 3
  loads only with Arch's `openssl-3` compatibility package, which the lab had.

### Login screen and lock conversation (lab A, 2026-12-06)

Run in a second 4.6 lab with the same login screen and lock changes deployed by hand,
from Omarchy's `pam-conversation` branch, and the companion's `system-auth` patch:

- The account typed as its UPN reached `create_session` unchanged. A first sign-in
  completed number-matching MFA and Hello PIN enrolment through `omarchy-login`, joined
  the device, and started the session.
- Hello PIN sign-in worked, and Escape at the PIN prompt started over cleanly. Escape
  while PAM is still working is ignored: Omarchy's Quickshell build delivers the late
  replies to the next sign-in, so the screen cancels only at a prompt.
- The lock refused a wrong PIN and unlocked with the right one.
- The drop-in held: `omarchy-system-login omarchy --autologin` and a reboot, and
  `--reset`, both left greetd on the companion's configuration (`initial_session:
  None` in greetd's log).
- With `himmelblaud` stopped, the signed-in account still resolved from Himmelblau's
  cache.
- An expired local password shows PAM's message, but greetd 0.10.3 never runs
  `pam_chauthtok`, so it can't be changed at the login screen.
- New on 4.6: Himmelblau 4.0.8's `/etc/skel` copy follows symbolic links and stops at
  `omarchy-nvim`'s dangling `theme.lua` link, so a new account's first desktop isn't
  Omarchy's; see the README for the manual repair.

### Companion on lab B

- With himmelblaud and its tasks enabled, `setup` and `doctor` ran clean after the
  first Entra sign-in; `system-auth` became the expected output (`51e15516…`).
- With Omarchy's autologin turned back on, `setup` succeeded and `doctor` warned only
  that the running greetd predated it. After a reboot greetd ran with the companion's
  configuration (`initial_session: None` although `config.toml` still asked for
  autologin), the companion's login screen asked for a user name, and a local account
  signed in through it (PAM's own `Password:` prompt as the placeholder); `doctor` was
  clean. No hash-gate fallback was logged. `rollback` removed the drop-in and
  configuration and restored greetd's stock `ExecStart`; `setup` again was clean.
- The rebuilt lock clone, added from a local copy of the release commit, locked; it
  refused a wrong local password, unlocked with the right one (faillock tally empty),
  and Reset work PIN as a non-configured account failed safely and stayed locked.

### Merged 0.7.0 on lab B (2026-12-07)

The package built from `main` after #14, the lock plugin added from GitHub, and Himmelblau
4.0.8-4:

- After a reboot greetd ran the companion's login screen (no fallback) and `doctor` was
  clean. A local account's wrong password was refused and the right one signed in; at
  the lock, a wrong password showed the failure and the right one unlocked (faillock
  tally cleared).
- The work account signed in with its Hello PIN through the companion's login screen.
  It had no home yet, so Himmelblau stopped at the `/etc/skel` link: Hyprland's own
  configuration and no Omarchy shell. The repair with `cp -a -n` left Hyprland's
  generated `hyprland.lua` in place and the next desktop broken; `cp -a
  --remove-destination` made the home match `/etc/skel` and gave Omarchy's desktop (the
  README's repair).
- At the clone lock, a wrong PIN was refused and the PIN asked again; the right one
  unlocked. Reset work PIN (`Ctrl+R`) changed the PIN (`lastRecoveryResult: success`),
  and the new PIN unlocked.
- Himmelblau reports a wrong PIN as an ordinary message (not an error) and asks again,
  so the error expiry (an error PAM shows expires the typed password) didn't run live;
  `tests/greeter-conversation.mjs` and `tests/pam-conversation.mjs` cover it.

Not run with the companion's own login screen: a first Entra sign-in (MFA, PIN
enrolment); lab A ran it with the same Omarchy changes by hand.

## Validation procedure

This integration changes authentication-sensitive system configuration and a user-owned lock plugin. Keep a local recovery account and an independent console available throughout setup and testing. Backups and rollback protect only the files owned or changed by this integration; preserve other local customizations and review conflicts.

Validate the layers independently:

1. Check package versions, service status, configuration, PAM/NSS ordering and local recovery login. Confirm administrative access requires authentication when enabled.
2. Complete the work account's first authentication interactively. Himmelblau's `aad-tool auth-test --name alice@example.com` exercises its resolver authentication channel; it does not prove the system PAM account stack, home creation, greetd login, or Wayland session.
3. Confirm the Entra device object and, separately, any intended Intune enrollment and compliance state. An Entra join is not proof of Intune enrollment or compliance. Restrict tenant inspection and cleanup to the intended device.
4. Sign in at the greetd login screen, verify the work user's home and desktop, then test local recovery and work PIN lock/unlock. Treat lock-screen PIN recovery as a separate acceptance test.
5. Recheck after an Omarchy or Himmelblau update. A user-scoped lock clone is a snapshot of upstream code. The integration uses its own lock PAM service and leaves Omarchy's stock service untouched, but checks the stock source for compatibility. Compare upstream changes and use the integration's explicit repair workflow only after inspecting conflicts; unknown drift is refused.

`apply_policy = false` disables Himmelblau 4.0.8's own Intune enrollment path; it does not establish the absence of all tenant-side effects. A software HSM or emulated TPM is not evidence of physical hardware-backed protection. Offline authentication and conditional-access behavior require separate tests.

Omarchy supports menu entries in a user-owned JSONC file. The menu file may contain existing customizations and comments; add any optional entry deliberately rather than replacing it. See the [Omarchy dotfiles manual](https://omarchy.org/manual/dotfiles/).

Before privileged rollback, disable the user clone and log out of **all sessions loading it**. Disabling alone does not stop `keepLoaded` code. Keep an independent local recovery console or SSH session open, and run root rollback there before any new clone session: removing the dedicated PAM service while its locker remains loaded can strand the next lock.


## Upgrading between releases

`sudo omarchy-himmelblau upgrade` moves a setup from any release listed under `releases`
in `assets/patches.json` to the installed companion's version. Apart from `rollback`, it
is the only command that accepts state written by another release.

### The pacman hook

`/usr/share/libalpm/hooks/omarchy-himmelblau-upgrade.hook` runs `omarchy-himmelblau
finish-upgrade` after a transaction that installs or upgrades the companion, `omarchy` (which
has Omarchy's lock) or `omarchy-settings` (its login screen), whoever started it: `omarchy
update`, `pacman` or an AUR helper. That command:

1. Does nothing on a machine that isn't set up.
2. Warns against a logout or reboot while Omarchy's login screen isn't the one this release
   was made for, whatever else is wrong, and then changes nothing. Omarchy's packages are
   targets so that the warning also comes when only Omarchy moves, and so that a companion
   which got ahead of Omarchy is finished when Omarchy catches up.
3. Runs `upgrade` with all its checks, except that it refuses to rewrite a sign-in file. So
   it only ever writes the state file, to record the new version, and only while every
   managed file is what the older release wrote. A release that changes the lock PAM
   service needs `upgrade` by hand, from a text console with every graphical session
   ended.
4. Where the setup is already this release's, makes `doctor`'s checks.
5. Prints what is wrong or left: `upgrade`, `rollback` then `setup`, or `recover`.

An upgrade that only records the version is one atomic write after every check, with no
journal, so an interruption leaves nothing to recover. An account lookup can wait without
limit on a `himmelblaud` that listens but is stuck; after 30 seconds the command gives up,
never in the middle of the write.

It never fails the transaction. Its name puts it after `omarchy-himmelblau-nss.hook`:
pacman orders hooks by name, without the suffix, and the checks need the work account to
resolve, which an `omarchy-settings` upgrade breaks until that hook has run.

Up to 0.8.0 a per-user `omarchy update` hook did this, for users who had installed it, and
sent a desktop notification when it couldn't. The pacman hook only prints. A copy left in
`~/.config/omarchy/hooks/post-update.d/omarchy-himmelblau` does nothing and can be deleted.

The lock plugin needs no step of its own. The package installs it, root-owned, in
`/usr/share/omarchy-himmelblau/lock-plugin`, and each work account's
`~/.config/omarchy/plugins/9spokes.himmelblau-lock` is a link to it. `pacman` replaces
its files with the rest of the package (a signed package from a signed repository, or
your own AUR build); `status` checks the link, that only root can change the tree, and
every file against this release's hashes. The
running shell doesn't watch through the link, so it keeps the plugin it loaded until
it restarts, as it does for Omarchy's own lock. `omarchy update` restarts it only when it
has migrations to run; logging out and in always loads the new one. A plugin reload doesn't drop a held lock either: Omarchy keeps a
`keepLoaded` service, like this one, running through it.

### Moving to the packaged plugin

Releases up to 0.7.3 installed the plugin with `omarchy plugin add`, as a git checkout
in the plugins folder; `status` refuses that now. From the work account's unlocked
desktop, make a link to the packaged plugin, then swap it with the checkout. The swap is
one atomic rename, so the plugins folder is never without a lock plugin, and the shell
restarts only if everything before it worked:

```sh
test -f /usr/share/omarchy-himmelblau/lock-plugin/manifest.json &&
  ln -sT /usr/share/omarchy-himmelblau/lock-plugin ~/himmelblau-lock-checkout &&
  mv --exchange -T ~/himmelblau-lock-checkout ~/.config/omarchy/plugins/9spokes.himmelblau-lock &&
  omarchy-restart-shell &&
  omarchy-himmelblau status
```

`~/himmelblau-lock-checkout` is then the old checkout. The plugin stays enabled, under
the same ID. Delete `~/himmelblau-lock-checkout` once
`status` passes and the lock works.

### Notices

- A PreTransaction hook (`omarchy-himmelblau-remove.hook`, `AbortOnFail`) runs
  `omarchy-himmelblau removal-check` before the companion is removed. It refuses while a
  setup state or a transaction journal exists, while another companion root command
  runs, or when it can't read the state directory, and names `rollback` or `recover`:
  the login screen and the work account's lock run from the package. `setup` in turn
  refuses while pacman runs. Upgrades don't trigger it.
- A PostTransaction hook (`omarchy-himmelblau-nss.hook`) runs
  `omarchy-himmelblau restore-nss` after `omarchy-settings` or the companion is
  installed or upgraded. While `/usr/lib/libnss_himmelblau.so.2` exists, it appends
  `himmelblau` to any `passwd`, `group` or `shadow` line without it, as the himmelblau
  package's install script does, and says so. It never fails the transaction.
- `status` says "Root upgrade pending" when the lock PAM service is an older listed
  release's. The lock screen's existing setup warning then points to `status`. This
  covers only releases that change the lock service. The state is root-only, so an
  upgrade that changes nothing the user can read shows up only in the pacman hook's
  output and in `doctor`.

### What upgrade checks

Before writing anything, `upgrade` checks that:

- the state's version is a listed release. State already at this release is verified
  with `doctor` and left alone; any other version is refused;
- every managed file still has exactly the bytes, owner and mode the state records,
  with no repair: a missing or edited file is refused;
- the recorded lock PAM service is exactly what that release wrote (its `lock-pam`);
- every other generated file (recovery-account policy, PIN-change service, greetd
  drop-in and configuration, admin rule, patched `system-auth`) is what this release
  would write too;
- the Himmelblau daemons, nsswitch, the login screen, identity, configuration, upstream
  sources and pambase pass the same checks as `doctor`. A pambase upgrade in the same update
  is refused, because `repair` cannot run on another release's state.

With no output to change, it then only sets the state's version, in one atomic write.
Otherwise it writes the outputs that changed, sets the version, and checks the result with
`doctor`'s checks in one journalled transaction: a failure undoes it, and an interrupted
one needs `recover`. Each file's rollback target is unchanged, so a
later `rollback` still restores what `setup` found.

### What still needs a logout

- **Replacing the lock PAM service.** A running locker uses it on its next
  authentication, and root can't tell which plugin code a running shell has loaded
  (files on disk aren't the loaded QML). So `upgrade` then refuses while a graphical
  session, locker or compositor runs, or when it can't tell, and says to log out. The
  greetd login screen (a greeter-class session whose Hyprland and Quickshell belong to
  the `greeter` user) may stay up.
- **The plugin** needs a shell restart (no logout), after you update and review it
  yourself; the hook only tells you when.
- **An unlisted release, or an upgrade in the same update to a supported pambase**:
  `rollback` with the new companion, then `setup`. `rollback` refuses an unsupported
  pambase: see [below](#system-pam-and-pambase-upgrades). An edited managed file makes `rollback` refuse as well, so put
  it back as setup wrote it first.

## System PAM and pambase upgrades

`setup` owns `/etc/pam.d/system-auth` and watches `/etc/pam.d/system-login`; the design
is in the PAM ordering notes and the container harness (`make pam-stack-test`) checks the
patched stack on Arch's libpam.

- **Accounts.** Local accounts (in `/etc/passwd`) go through pambase's stack as before.
  Every other name goes to Himmelblau, and any result but success ends the stack: it
  never falls through to `pam_unix` or `systemd-homed`. Homed accounts aren't supported.
  `pam_faillock` locks every non-root account for 120 s after 10 failures.
- **Supported baselines.** `assets/patches.json` lists, per supported pambase release,
  the pristine `system-login` hash and two `system-auth` baselines, each with its own
  patch to the same output: pristine pambase, and pambase with Omarchy's install-time
  lockout tuning (`install/config/increase-lockout-limit.sh`: `preauth silent deny=10
  unlock_time=120`, `authfail deny=10 unlock_time=120`). It also lists the hashes of
  `aad-tool configure-pam`'s output on each. `setup` accepts that output in both files
  (aad-tool 4.0.8) or in `system-auth` alone (aad-tool once it skips `system-login`,
  which includes `system-auth`). The state's `restore_kind` records which
  baseline setup found. The installed version comes from pacman's database; a `.pacnew`
  name is never evidence on its own.
- **Ownership.** Hashes say nothing about who can rewrite a file. `setup`, `repair`,
  `rollback` and `doctor` refuse `system-auth`, `system-login` or an adopted `.pacnew`
  unless it is a regular file owned by root:root, writable only by root, with no special
  bits or POSIX ACL, and every parent directory is owned by root and writable only by
  root, with no access ACL (and no default ACL on `/etc/pam.d`, which a replacement
  would inherit). The state must hold the same for `system-auth`'s stored rollback
  owner and mode, must watch exactly `system-login` for the recorded release, and must
  list each managed path once, never a watched one. `repair` accepts `system-auth` put
  back to its baseline with the baseline's recorded mode, and rewrites it at 0644.
- **ACLs and the journal.** The journal records bytes, owner and mode, never an ACL.
  Before writing the journal, every root change (and `recover`, before its first
  write) refuses:
  - a file it would replace, chmod or remove that carries an ACL
    (`state.json` included);
  - a file that it, or its undo, would create where a default ACL would
    be inherited.

  As a backstop, `atomic()` checks each temporary file before renaming it into place.
- **Changes during a command.** `setup`, `policy`, `repair`, `upgrade` and `rollback` snapshot every
  file they may write or delete (bytes, owner and mode, or absence) before their checks.
  The transaction refuses to start if any of them changed since, including a file that
  appeared or a permission-only change. The comparison runs just before the journal is
  written: an edit landing between that comparison and the write it races is not
  detected. `/etc` offers no lock that would close that window.
- **State paths.** Every managed and watched path must be absolute and canonical (no
  `.`, `..`, repeated or leading `//`), and `system-auth`'s managed mode must be 0644.
- **Omarchy's `silent`.** The patched `preauth` line has no `silent`, by design: a
  locked-out user is told why. The dedicated lock service keeps it. Re-running
  Omarchy's lockout sed on the patched file changes nothing.
- **Don't run `aad-tool configure-pam`** after setup. `doctor` reports the changed
  `system-login`; `repair` and `rollback` refuse it. Restore `system-login` from the
  pambase package by hand, then run `doctor`.
- **pambase upgrade.** pacman leaves `system-auth.pacnew` (our file is modified) and
  replaces the pristine `system-login`. `doctor` reports the new version and the
  `.pacnew`. `repair` accepts the upgrade only if the installed release is in the
  running companion's supported list, the `.pacnew` and `system-login` match its pristine
  hashes, and our `system-auth` is unchanged. On the Omarchy baseline the new rollback
  target is the `.pacnew` with Omarchy's lockout tuning applied, which must match the
  release's recorded hash. It writes the new release's patched `system-auth`, removes
  the `.pacnew` and records the new rollback target, in one
  journalled transaction. Otherwise it names the version: review and merge the
  `.pacnew` by hand, or upgrade the companion.
- **Rollback** writes the recorded baseline `system-auth` and never touches `system-login`.
  While pambase is unchanged it uses only the stored state, so a newer companion that no
  longer lists that release can still roll back. After an upgrade it installs the
  `.pacnew` only under the same hash checks as `repair`.

## Testing recovery without ending the desktop

Record the graphical session ID, compositor PID/start time, and an existing application's PID/start time before upgrading. Keep a local recovery console or SSH session available. Use Omarchy's Stay Awake mode during activation, record its original setting, and restore it after testing.

Run the package checks and headless QML syntax checks before activation. Upgrade the clone only while unlocked, then run the supported `omarchy-restart-shell`. Do not restart greetd, log out, reboot, or kill the compositor. Confirm the new shell is ready and the recorded session and applications survived before locking.

Exercise these cases separately:

1. Normal sign-in using the current PIN.
2. Cancel a normal authentication prompt and confirm the screen stays locked.
3. Open Reset work PIN and cancel at its first prompt, before entering a replacement PIN. The real-libpam smoke test can also close helper stdin at this first prompt; Himmelblau 4.0.8 has not changed credentials at that point.
4. Complete Reset work PIN with a new PIN, confirmation, and the tenant's MFA flow. Verify that successful PIN replacement leaves the screen locked, then authenticate with the new PIN.
5. Confirm the original session, compositor, and application processes still exist, check integration status, and restore the original idle setting.

Only the user enters credentials and MFA responses. Do not capture authentication screenshots, prompt transcripts, passwords, PINs, or codes. Record user-reported results separately from nonsecret process and lock-state evidence. Synthetic conversation tests cover failure and race conditions without consuming real invalid-PIN attempts.

The helper binds the current Unix identity to the root-managed configured UPN, runs the dedicated PAM account phase, and calls `pam_chauthtok` only after account and identity checks succeed. It cannot unlock the desktop. A successful change replaces that user's Hello credential and invalidates associated cached credentials; configuration rollback does not undo it. Terminating the helper cannot reverse a daemon operation that has already committed. Keep recovery access available and use a separate normal authentication to determine which PIN is current.

## Identity, provenance and interrupted changes

Since version `0.5.0`, state stores the configured UPN, canonical NSS name and UID. Every privileged
`doctor`/repair operation checks their forward and reverse mappings. Administrative sudo rules use
the canonical name rather than a persistent numeric-UID grant. Numeric-UID sudoers rule migration is no longer supported. NSS remains trusted:
round trips cannot establish global uniqueness or prevent a provider from assigning
one kernel UID to multiple identities. Do not change identity mapping on a deployed
machine without a separate migration plan.

Both PIN recovery services bind to `/etc/omarchy-himmelblau/recovery-account` and deny
missing, malformed, unsafe or mismatched identity policy before requesting a PIN.
Only the configured principal is eligible. An account denial, `PAM_IGNORE`, expired
account requiring an automatic token change, or changed PAM user does not authorize
recovery.

Every root change (`setup`, `policy`, `repair`, `rollback`, and an `upgrade` that rewrites a
managed file) first writes one journal,
`/var/lib/omarchy-himmelblau/transaction.json` (root, `0600`), with each target's
exact before bytes, owner and mode (or absence) and its expected after hash, owner and
mode, plus the state file's before bytes and after hash. Replacements fsync file contents
and parent directories. A failed operation undoes itself; if it is interrupted, every
command except `recover` refuses while the journal exists. Preserve it and run
`sudo omarchy-himmelblau recover` from recovery access. Recovery always undoes, never
completes, the change, and accepts each target only at its before or after value,
including owner and mode; unknown edits need manual investigation. Any other `*.json`
in that directory makes every command refuse. `setup`, `policy`, `repair`, `upgrade`, `rollback` and
`recover` each hold an exclusive lock (`.lock` in the same directory) for their whole run,
so a second one is refused rather than interleaved, and the journal is created without
ever replacing an existing one. File owners are set on the temporary file before it
replaces the target, so a crash never leaves a file with new contents and an old owner. Default rollback
and recovery refuse live or indeterminate graphical/locker sessions. The explicit
`--recovery-only` override is for an operator at an independent console who has ensured
that restoring configuration cannot strand a dependent session. It does not stop sessions.
