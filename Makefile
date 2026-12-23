PREFIX ?= /usr
DESTDIR ?=

.PHONY: test pam-stack-test install

CC ?= cc
CFLAGS ?= -O2 -Wall -Wextra -Werror

build/pin-change: src/pin-change.c src/recovery-account.h
	mkdir -p build
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -o $@ $< -lpam


test:
	python3 -m unittest discover -s tests -v
	node tests/pam-conversation.mjs
	node tests/greeter-conversation.mjs

# PAM stack harness (podman): the proposed system-auth and lock service on Arch's libpam.
pam-stack-test:
	tests/pam-stack/run.sh

install: build/pin-change
	install -dm755 $(DESTDIR)/etc/omarchy-himmelblau
	install -Dm755 build/pin-change $(DESTDIR)$(PREFIX)/lib/omarchy-himmelblau/pin-change
	install -Dm755 bin/omarchy-himmelblau $(DESTDIR)$(PREFIX)/bin/omarchy-himmelblau
	install -Dm755 tools/m365-sso-policy.py $(DESTDIR)$(PREFIX)/lib/omarchy-himmelblau/m365-sso-policy.py
	install -Dm644 examples/chromium-m365-sso.json $(DESTDIR)$(PREFIX)/share/omarchy-himmelblau/chromium-m365-sso.json
	install -Dm644 src/omarchy_himmelblau.py $(DESTDIR)$(PREFIX)/lib/omarchy-himmelblau/omarchy_himmelblau.py
	install -Dm755 hooks/post-update $(DESTDIR)$(PREFIX)/lib/omarchy-himmelblau/post-update
	install -Dm755 hooks/omarchy-himmelblau $(DESTDIR)$(PREFIX)/share/omarchy-himmelblau/post-update/omarchy-himmelblau
	install -Dm644 hooks/omarchy-himmelblau.hook $(DESTDIR)$(PREFIX)/share/libalpm/hooks/omarchy-himmelblau.hook
	install -Dm644 hooks/omarchy-himmelblau-nss.hook $(DESTDIR)$(PREFIX)/share/libalpm/hooks/omarchy-himmelblau-nss.hook
	install -Dm644 hooks/omarchy-himmelblau-remove.hook $(DESTDIR)$(PREFIX)/share/libalpm/hooks/omarchy-himmelblau-remove.hook
	install -dm755 $(DESTDIR)$(PREFIX)/share/omarchy-himmelblau
	# The lock plugin: onboard links each work account's plugin folder here.
	install -Dm644 manifest.json $(DESTDIR)$(PREFIX)/share/omarchy-himmelblau/lock-plugin/manifest.json
	install -Dm644 plugin/FingerprintModel.js plugin/LICENSE plugin/LockView.qml plugin/Service.qml \
	  plugin/UPSTREAM-LICENSE plugin/generate.py plugin/provenance.json \
	  -t $(DESTDIR)$(PREFIX)/share/omarchy-himmelblau/lock-plugin/plugin/
	install -Dm755 plugin/poster.sh $(DESTDIR)$(PREFIX)/share/omarchy-himmelblau/lock-plugin/plugin/poster.sh
	install -m644 assets/*.patch assets/patches.json $(DESTDIR)$(PREFIX)/share/omarchy-himmelblau/
	install -Dm644 LICENSE $(DESTDIR)$(PREFIX)/share/licenses/omarchy-himmelblau/LICENSE
	install -Dm644 THIRD-PARTY-NOTICES.md $(DESTDIR)$(PREFIX)/share/licenses/omarchy-himmelblau/THIRD-PARTY-NOTICES.md
	install -Dm644 README.md $(DESTDIR)$(PREFIX)/share/doc/omarchy-himmelblau/README.md
	install -Dm644 docs/maintenance.md $(DESTDIR)$(PREFIX)/share/doc/omarchy-himmelblau/maintenance.md
	install -Dm644 docs/intune-sso.md $(DESTDIR)$(PREFIX)/share/doc/omarchy-himmelblau/intune-sso.md
	install -Dm644 docs/releasing.md $(DESTDIR)$(PREFIX)/share/doc/omarchy-himmelblau/releasing.md
	install -Dm755 examples/sso-test $(DESTDIR)$(PREFIX)/share/doc/omarchy-himmelblau/examples/sso-test
	# The login screen copy (login/generate.py): its own files, and links to Omarchy's for the rest.
	install -Dm755 login/greeter $(DESTDIR)$(PREFIX)/lib/omarchy-himmelblau/login/greeter
	install -Dm644 login/greeter.lua login/upstream.sha256 -t $(DESTDIR)$(PREFIX)/lib/omarchy-himmelblau/login/
	install -Dm644 login/ui/greeter.qml login/ui/Splash.qml -t $(DESTDIR)$(PREFIX)/lib/omarchy-himmelblau/login/ui/
	install -Dm644 login/tmpfiles.conf $(DESTDIR)$(PREFIX)/lib/tmpfiles.d/omarchy-himmelblau.conf
	for name in $$(awk '$$2 ~ /^ui\// { print $$2 }' login/upstream.sha256); do \
	  [ -e login/$$name ] || ln -s /usr/share/omarchy/default/splash/$$name $(DESTDIR)$(PREFIX)/lib/omarchy-himmelblau/login/$$name || exit 1; \
	done
	# setup's greetd drop-in goes here; omarchy-settings owns the directory too.
	install -dm755 $(DESTDIR)/etc/systemd/system/greetd.service.d
	# The launcher entry for onboard, and the login reminder to finish it.
	install -Dm644 assets/onboard.desktop $(DESTDIR)$(PREFIX)/share/applications/omarchy-himmelblau.desktop
	install -Dm644 assets/onboard-notice.desktop $(DESTDIR)/etc/xdg/autostart/omarchy-himmelblau.desktop
	install -Dm644 assets/menu-extension.jsonc $(DESTDIR)$(PREFIX)/share/doc/omarchy-himmelblau/menu-extension.jsonc
