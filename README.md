# Omarchy Himmelblau

**Experimental prerelease.** Releases are published on
[GitHub](https://github.com/9spokes-oss/omarchy-himmelblau/releases) with
`SHA256SUMS` and their source, and on the AUR as `omarchy-himmelblau`. They have been
tested on one tenant, in QEMU/KVM labs and on one laptop, and come with no support
guarantee.

Experimental Microsoft Entra ID login, screen unlock and PIN recovery for Omarchy
4.6, using [Himmelblau](https://himmelblau-idm.org/). The integration provides an
Omarchy lock clone, a copy of Omarchy's login screen that carries Himmelblau's whole
sign-in conversation, and an explicit system setup command that routes the greetd
login through both. Keep a local recovery account and an independent console when
changing authentication.

This release needs Omarchy 4.6.2: it checks Omarchy's lock and login screen files by hash,
and 4.6.2 changed one of each. Update Omarchy and the companion together. A
machine set up with 0.6.x on Omarchy 4.5 is not upgraded: run `sudo omarchy-himmelblau
rollback` with the 0.6.x companion on 4.5, update Omarchy, then set up again with this
release.

## Status in the lab

Version `0.7.0` on Omarchy `4.6.0`, greetd `0.10.3-2.1`, pambase `20260616-1`,
Quickshell `0.3.2.r7.g2b4501a-15` and Himmelblau `4.0.8-4`: see the
[results and limits](docs/maintenance.md#070-on-omarchy-46). These are results from
dedicated QEMU/KVM labs and one tenant, not support guarantees for every MFA method,
Conditional Access rule or future update. Offline sign-in was checked once: on the
laptop with 0.7.0, the PIN signed in at the login screen with Wi-Fi off. How long it
keeps working offline, unlocking the lock offline, and hardware-backed protection are
not established. Browser SSO worked on the laptop with 0.7.0; Intune was last checked on
Omarchy 4.5; see [Intune/SSO](docs/intune-sso.md).

Later releases, package and plugin, were upgraded in place on the labs. On one Omarchy
4.6 laptop the package went through 0.7.1, 0.7.2, 0.7.3 and 0.7.4, and the plugin went
from 0.7.0 to 0.7.3, then to the packaged one in 0.7.4. With Himmelblau 4.0.11-3 from the AUR, a Hello PIN sign-in after a
Conditional Access sign-in frequency expires asks for MFA again, at the login screen
and at the lock, and the PIN alone works afterwards.

To prefill M365 Background SSO permissions for your company, use the installed
generator with its actual SharePoint and OneDrive hostnames (they need not match your
email domain):

```sh
sudo /usr/lib/omarchy-himmelblau/m365-sso-policy.py --sharepoint-host example.sharepoint.com --onedrive-host example-my.sharepoint.com --install
```

It installs the policy for both Chromium and Chrome. Omit `sudo` and `--install` to
preview JSON first; add `--app-host app.example.com`
for other applications. Then reload `chrome://policy` and approve the extension's
pending permission request. See [configuration and validation](docs/intune-sso.md#background-sso-permissions).

## Packages and setup

Install `himmelblau` and `omarchy-himmelblau` from the AUR, or download a release's
package and check it against its `SHA256SUMS`. To build the companion yourself, use a
clean committed source export and [the release procedure](docs/releasing.md); don't
run the template PKGBUILD directly or build packages as root.

Use Himmelblau 4.0.11-3 or later from the AUR: it carries the `/etc/skel` fix
([himmelblau-idm/himmelblau#2098](https://github.com/himmelblau-idm/himmelblau/pull/2098))
and the sign-in frequency fix
([himmelblau-idm/himmelblau#2089](https://github.com/himmelblau-idm/himmelblau/pull/2089),
backport proposed in [#2158](https://github.com/himmelblau-idm/himmelblau/pull/2158)).

Himmelblau's install script adds `himmelblau` to the `passwd`, `group` and `shadow`
lines of `/etc/nsswitch.conf`, and the package supplies
browser policies, native messaging and broker services. A Himmelblau build linked
against OpenSSL 3 needs Arch's `openssl-3` compatibility package on 4.6, which ships
OpenSSL 4.

### Login and PAM

Omarchy 4.6 signs in through greetd. Its login screen runs as the `greeter` user under
the `greetd-greeter` PAM service, and sessions start under `omarchy-login`. Both
include `/etc/pam.d/greetd`, which includes `system-local-login`, `system-login` and
`system-auth`. Of these, `setup` changes only `system-auth`; it never edits `greetd`,
`greetd-greeter`, `omarchy-login` or `/etc/greetd/config.toml`.

On Omarchy, don't run `aad-tool configure-pam`: its layout lets a successful Entra
sign-in skip `pam_shells`, `pam_nologin` and `pam_faillock`. `setup` patches
`/etc/pam.d/system-auth` so Entra users get the same lockout and account checks as
local ones, and requires `/etc/pam.d/system-login` to stay pristine. Local accounts,
the `greeter` user included, keep pambase's stack and don't depend on `himmelblaud`.
Both files, and any `.pacnew` it adopts, must be owned by root, writable only by root
and free of ACLs, in a `/etc/pam.d` only root can write. It accepts pambase
`20260616-1` as installed, with or without the lockout tuning Omarchy's installer
applies to `system-auth`, or exactly `aad-tool configure-pam`'s output on either
(4.0.8's in both files, or in `system-auth` alone once aad-tool skips `system-login`),
which it undoes; anything else is refused. `rollback` restores the version setup
found, never aad-tool's layout. After a pambase upgrade, `doctor` reports the
`.pacnew` and `repair` moves to a supported release; see
[maintenance](docs/maintenance.md#system-pam-and-pambase-upgrades).

This companion's package installation does not run setup, join Entra, enroll Intune,
restart services or alter a user's home.

### Login screen

Omarchy 4.6's login screen answers only PAM's first prompt, so it can't show MFA, enrol
a Hello PIN or ask for a work account (`omarchy-system-login` refuses a UPN). Until
Omarchy's own carries the whole conversation, the package installs a copy of it with
that change in `/usr/lib/omarchy-himmelblau/login` (only the changed files are copies;
the rest link to Omarchy's), and `setup` points greetd at it:

- `/etc/systemd/system/greetd.service.d/90-omarchy-himmelblau.conf` starts greetd with
  `--config /etc/greetd/omarchy-himmelblau.toml`;
- that configuration runs the copy, which asks who signs in, under the same
  `omarchy-login` PAM service, VT and `greeter` account as Omarchy's.

greetd then no longer reads `/etc/greetd/config.toml`, so `omarchy-system-login`, a
reset or a factory reset can't bring back a login screen without Entra sign-in.
**Autologin ends**, for local accounts too: Omarchy's installer turns it on (an
`[initial_session]` in `config.toml`), and it would start a session without
authenticating anyone, with no faillock tally for that session's lock screen. The
companion's configuration has none. `setup` reloads systemd but doesn't restart
greetd, since that ends the desktop: reboot to get the new login screen. `rollback`
removes both files, and Omarchy's login screen and autologin come back at the next
boot.

`doctor` fails when greetd's effective `ExecStart` doesn't read the companion's
configuration (another drop-in or an edited unit wins), and warns when the running
greetd predates setup. The copy pins the Omarchy files it was made from
(`upstream.sha256`). When an Omarchy update changes one, the copy runs Omarchy's own
greeter instead, for the configured work account: a Hello PIN still signs in, but MFA,
PIN enrolment and other accounts don't. `doctor` warns and names the files; update
Omarchy and the companion.

At the login screen, type the account (the work UPN, or a local account's name) and
press Enter, then answer each prompt. PAM's prompt is the field's placeholder (one too
long for the field shows in full below it); secrets are masked unless PAM says otherwise,
and Microsoft's messages (the number to enter in Authenticator, for example) show below
the field until the next answer. Escape at a prompt starts over. An expired local password can't be changed here: greetd 0.10.3 never runs PAM's password
change, so change it from a text console.

The field starts with the account the last successful sign-in used: press Enter to
take it, or Backspace or Escape to type another. Only a sign-in that succeeds saves
it, in `/var/lib/omarchy-himmelblau-login/last-user` (the `greeter` account's own
directory, which the package's tmpfiles.d entry creates), so anyone at the login
screen sees that name. `rollback` leaves the file; delete the directory to forget it.

### Name service

Omarchy's `omarchy-settings` package replaces `/etc/nsswitch.conf` with its own copy
on every install or upgrade, which drops Himmelblau's entries; Entra accounts then
can't sign in or unlock. A pacman hook puts `himmelblau` back on the `passwd`, `group`
and `shadow` lines after every `omarchy-settings` or companion install or upgrade,
while Himmelblau's NSS module is installed. It changes nothing else in the file.
`setup` refuses without those entries and `doctor` reports them missing; run
`sudo omarchy-himmelblau restore-nss` to put them back by hand.

### Himmelblau daemons

No display manager starts `himmelblaud`: greetd waits for it while it starts, but only
its own enablement starts it at boot. `setup` refuses unless `himmelblaud` and
`himmelblaud-tasks` are enabled, and `doctor` reports either one disabled, masked or
missing.

### First sign-in and setup

The short way: install `himmelblau` and `omarchy-himmelblau`, then, as the local
administrator, open **Work Account Setup** from the app launcher. It's a terminal
wizard; to start it from a terminal instead:

```sh
omarchy-himmelblau onboard
```

It asks for the work account, says what it will do, and runs the steps below, each root
step through `sudo`: `sudo omarchy-himmelblau prepare` (sets `domain` in
`/etc/himmelblau/himmelblau.conf`, refusing a conflicting one, and enables and starts
the daemons), the first sign-in, `setup` after a second confirmation, and `doctor`. It
stops at the first failure; run it again to retry. It also stops, rather than
have you reboot, if an Omarchy update has changed the login screen since this companion's
copy was made: update Omarchy and the companion first. It never installs packages.

After the reboot, sign in with the work account. A notification, **Finish setting up
your lock**, opens the wizard again there (or run `omarchy-himmelblau onboard`): it links
the lock plugin the package installed into the account's plugins folder, enables the
plugin and runs `status`. The notification comes back at each sign-in while that plugin
is off. `/etc/xdg/autostart/omarchy-himmelblau.desktop` runs the
check, which changes nothing and does nothing for other accounts.

The steps by hand: before setup, the account must have signed in once through Himmelblau: until then
Himmelblau answers a name lookup with a computed entry but not the reverse lookup, and
`setup` refuses. Set `domain` in `/etc/himmelblau/himmelblau.conf` (setup adds the
rest), then:

```sh
sudo systemctl enable --now himmelblaud himmelblaud-tasks
aad-tool auth-test --name alice@example.com
```

The user completes MFA and enrols a Hello PIN. This first sign-in can create a tenant
device. Then, after reviewing the effective configuration and preparing independent
recovery access:

```sh
sudo omarchy-himmelblau setup --domain example.com --user alice@example.com
sudo omarchy-himmelblau doctor
```

Use `setup --help` for the explicit administrator option. Do not clear caches or rejoin
an existing device to work around a setup failure.

If setup or `doctor` says Omarchy's login screen changed, don't reboot: update the
companion first. Otherwise reboot, sign in with the work account at the new login screen, then
[install the plugin](#install-the-omarchy-plugin) and log out and back in before
testing the lock. Setup reloads systemd's units but does not restart daemons,
authenticate, join a tenant or reload sessions. Root `doctor` checks files and sources;
it does not test daemon negotiation, authentication or sessions. User `status`
performs the same checks as `plugin-status`; each command refuses the wrong privilege
level.

### A new account's first desktop

AUR Himmelblau 4.0.11-2 and later carry the fix for this; earlier builds need the repair
below. Himmelblau 4.0.8 creates a new account's home from `/etc/skel`, but stops at the
first dangling symbolic link, and Omarchy 4.6's `omarchy-nvim` ships one
(`.config/nvim/lua/plugins/theme.lua`). The account then gets an incomplete home:
Hyprland's generated configuration instead of Omarchy's, and Omarchy's first-run setup
never runs. If the first desktop isn't Omarchy's, copy `/etc/skel` over the home again
as the account, from a local administrator's console while the account is signed out,
then sign in again:

```sh
sudo -u alice@example.com cp -a --remove-destination /etc/skel/. "$(getent passwd alice@example.com | cut -d: -f6)/"
```

It replaces what the broken first desktop wrote over `/etc/skel`'s files, Hyprland's
generated `hyprland.lua` among them (`cp -n` would keep it, and the desktop with it), and
leaves everything else in the home. Copying as the account keeps every file its own; the
home is a symbolic link to `/home/<object id>`, which a root `chown -R` wouldn't follow. The companion doesn't
change homes; the fix belongs in Himmelblau
([himmelblau-idm/himmelblau#2097](https://github.com/himmelblau-idm/himmelblau/issues/2097)).

### Upgrading

Run `omarchy update`. **Before you log out or reboot, read any `omarchy-himmelblau:` lines
in its output**: while Omarchy and the companion don't match, the login screen would sign
in only the work account, with its PIN.

A `pacman` hook in the package finishes the companion's own upgrade, so there is normally
nothing to run by hand, whether `omarchy update`, a plain `pacman -Syu` or an AUR helper
installed it. It does so when the release changes none of the sign-in files `setup` wrote
(none from `0.7.0` to `0.8.1` does), and only while those files are as `setup` wrote them
and the checks `doctor` makes pass. It then only records the new version. Otherwise it
changes nothing and says what is wrong; `sudo omarchy-himmelblau upgrade` tries again once
that is sorted out. The hook makes the same checks when only Omarchy is upgraded.

With the companion from the AUR, `omarchy update` upgrades Omarchy first and the AUR
packages last, then offers a reboot even if those failed or you skipped them. Releases up to
`0.8.0` don't warn you then. So after such an update, run `sudo omarchy-himmelblau doctor`
and don't log out or reboot until it passes without a login screen warning.

The lock plugin comes with the package. A running shell keeps the one it loaded until you
log out or, from an unlocked desktop, run `omarchy-restart-shell`. As the work account,
`omarchy-himmelblau status` checks the installed one.

`upgrade` accepts state from an earlier release listed in `assets/patches.json`, and
only while every managed file is exactly what that release wrote. It rewrites only
what changed between the two releases and records the new version: in one journalled
transaction, or in a single write if nothing else changed. It runs from a live desktop unless it replaces the lock PAM service; then
log out of every graphical session and run it from a text console (the login screen
may stay up). `0.8.1` accepts `0.7.0` to `0.8.0`.

It refuses anything else. Roll back only once Omarchy is the version this release needs, or
you will be left without work sign-in. For an unlisted release, or an upgrade in the same update to a
pambase this companion supports, sign out of every desktop and, from a text console, run
`sudo omarchy-himmelblau rollback` with the new companion, then `setup`. If a managed file
was edited, `rollback` refuses too: note your edit, put the file back as setup wrote it,
then run `upgrade` again. It refuses an unsupported pambase as well: update the companion,
or [merge by hand](docs/maintenance.md#system-pam-and-pambase-upgrades). Until `upgrade` runs, `doctor`, `setup`, `repair` and `policy` refuse the old
state and point to it. See [maintenance](docs/maintenance.md#upgrading-between-releases).

## Install the Omarchy plugin

The package installs the lock plugin in `/usr/share/omarchy-himmelblau/lock-plugin`,
owned by root, so `pacman` updates it with the companion. Run `setup` first. Then, as
the work account, run `omarchy-himmelblau onboard`, or by hand:

```sh
ln -s /usr/share/omarchy-himmelblau/lock-plugin ~/.config/omarchy/plugins/9spokes.himmelblau-lock
omarchy plugin enable 9spokes.himmelblau-lock
omarchy-himmelblau status
```

Log out and back in before relying on the lock.

- **One lock plugin at a time.** Disable any other lock plugin first
  (`omarchy plugin disable <id>`): when two are enabled, Omarchy picks one arbitrarily.
  `status` reports a second one.
- **Before setup, it's a local-password lock.** Until `setup` has installed
  `/etc/pam.d/omarchy-himmelblau-lock-password`, the plugin locks with Omarchy's stock
  password service and says so on the lock screen. An Entra account can't unlock it
  that way, so run `setup` before relying on it.
- **Lock-time check.** After locking, a setup check runs once with a 15 s timeout; a
  failure shows a warning on the locked screen.

The plugin `9spokes.himmelblau-lock` is a clone of Omarchy 4.6.2's `omarchy.lock`. It
doesn't install packages, ask for sudo, join a tenant or overwrite user configuration.
`status` accepts only a link to the packaged plugin, holding exactly this release's
files, and refuses unreviewed Omarchy source changes. Releases up to 0.7.3 installed the
plugin as a git checkout, which `status` now refuses: see
[moving to the packaged plugin](docs/maintenance.md#moving-to-the-packaged-plugin).

To remove the plugin, first arrange a verified replacement locker for the work
account, or end the work desktop and use the local recovery account for the remaining
rollback. The unmodified stock PAM locker does **not** authenticate a Himmelblau PIN;
switching a live work desktop straight back to it can strand the next lock.

From an unlocked session, disable `9spokes.himmelblau-lock`, enable the replacement and
restart the shell. Check that the replacement locks and unlocks (with both enabled you
could be testing either one), then run `omarchy plugin remove 9spokes.himmelblau-lock`.
Do this before removing the package: the plugin goes with it, and a desktop that still
has it enabled then doesn't lock at all. Then sign out of every desktop and, from a text
console as the local administrator, run `sudo omarchy-himmelblau rollback`.
`pacman` refuses to remove the package until rollback has run (or while a root change is
unfinished), because the login screen and the lock run from it; upgrades aren't
affected. The check can't see each account's plugin settings, so switching the lock
first is still yours to do. Don't remove system packages while a session still uses
them. Removing the plugin doesn't remove credentials, undo a PIN change or delete tenant
objects.

## Lock and PIN recovery

Type the Hello PIN (or a local account's password) and press Enter: it answers PAM's
first secret prompt. Anything PAM asks after that (a new PIN, a one-time code) is asked
in the field in turn, with PAM's prompt as the placeholder, masked unless PAM says
otherwise; what it says without asking (the number to enter in Authenticator, why it
refused) shows below the field until the next answer. Once such a message has shown, the
typed PIN answers nothing after it, so it can't be sent as a new PIN. Escape cancels an
attempt without counting a failure and leaves the screen locked. Suspending drops a
sign-in left at a prompt, and any PIN reset under way, so whoever wakes the machine
can't finish it. Omarchy's idle lock timer asks for the lock in the same way, so it
drops them too, even with the screen already locked. Anything typed but not sent is
erased when the display blanks (after 5 s without input) or the machine suspends, and
the lock says so.

**Reset work PIN** (`Ctrl+R`, or click it) starts the configured account's recovery
flow; it cannot itself unlock the desktop. A failed or cancelled reset starts a 30 s
backoff, doubling up to 15 min. The locker keeps this in memory and clears it on unlock
or successful reset, and displays the remaining wait. An unanswered prompt is cancelled
after 60 s without user activity. Silent MFA/network waits use backend timeouts and are
not cancelled by this prompt timer, only by a suspend or the idle lock timer.

The conversation handling is Omarchy's own proposed change (its `pam-conversation`
branch, `assets/lock-omarchy-conversation.patch`); the clone adds the reset, its backoff,
the prompt timeout, the setup check and the companion's PAM service on top
(`assets/lock-conversation.patch`, `assets/lock-view.patch`).

The locker helper is unprivileged, accepts no alternate user/service argument, and
binds its current UID to the root-managed configured UPN. It requires successful PAM
account authorization before token change (account management is not authentication),
and rejects identity changes during that check. A cancelled operation cannot undo a
credential change already committed by the daemon.

## Security and maintenance

Privileged commands use fixed executable paths and an isolated Python interpreter.
The companion tracks exact managed files and identity mappings; unknown configuration
or source drift is refused. See [security policy](SECURITY.md),
[maintenance](docs/maintenance.md) and [release trust boundaries](docs/releasing.md).

A user-owned lock clone is a snapshot: review it after Omarchy updates. Quickshell's
normal unlock interface authenticates without PAM account management; the session
already belongs to that logged-in user. PIN recovery separately enforces account policy.
NSS remains a trusted identity authority, and shared kernel UIDs cannot be made
independent security principals by this integration.

Before root rollback, disable the clone and exit every session loading it. The command
refuses live or indeterminate graphical sessions by default; the greetd login screen
may stay up. From independent recovery access, `recover` undoes an interrupted root
change, restoring each file's exact bytes, owner and mode only if every target is still
at its journalled before or after value. Root rollback restores only the files `setup`
changed. It leaves the `domain` that `prepare` set, the daemons it enabled and the
`himmelblau` entries in `/etc/nsswitch.conf`, and does not remove user clones,
and disabling a plugin leaves loaded code alive until the shell exits. Package
removal alone does not reverse setup, PIN changes, tenant objects or Himmelblau's
package hooks.

Intune policy processing is an explicit opt-in (`policy --enable`); tenant scripts can
run with root privileges. The command does not restart services or perform tenant
operations; changing `apply_policy` does not prove compliance or undo enrollment
or previously applied policy. Enrollment does not prove compliance. The browser extension's
Online and compliance badges do not establish successful web SSO. All-site Background
SSO is a deliberate broader permission and still requires browser approval; read
[the current extension limitation](docs/intune-sso.md#background-sso-permissions).

## Development

```sh
make test
make pam-stack-test
```

`make pam-stack-test` runs the patched PAM stack, greetd's services included, on
Arch's libpam in a container. Run checkout code unprivileged with
`python3 src/omarchy_himmelblau.py --development <command>`. The installed launcher
refuses `--development`, and development mode refuses root. Use a disposable VM for
privileged integration and actual authentication acceptance.

The companion and the Omarchy adaptations use [MIT](LICENSE); see
[third-party notices](THIRD-PARTY-NOTICES.md).
