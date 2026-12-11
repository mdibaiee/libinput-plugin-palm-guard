NAME     := palm-guard
REPO     := libinput-plugin-palm-guard
VERSION  := $(shell sed -n 's/^__version__ = "\(.*\)"/\1/p' palm_guard/__init__.py)
APP_ID   := dev.palmguard.Configurator
PREFIX   ?= /usr
DESTDIR  ?=
DATADIR  := $(PREFIX)/share/$(NAME)
PYTHON   ?= python3
LUA      ?= $(shell command -v lua5.4 || command -v lua)

SOURCES  := palm_guard plugin udev data tests palm-guard Makefile README.md LICENSE

.PHONY: all check install dist clean

all:

check:
	$(LUA) tests/test_plugin.lua
	$(PYTHON) -m tests.test_engine

install:
	install -Dm644 -t "$(DESTDIR)$(DATADIR)/palm_guard" palm_guard/*.py
	install -Dm644 plugin/palm-guard.lua "$(DESTDIR)$(DATADIR)/plugin/palm-guard.lua"
	# default plugin, active right away; a tuned copy in /etc/libinput/plugins overrides it
	install -Dm644 plugin/palm-guard.lua \
	  "$(DESTDIR)$(PREFIX)/lib/libinput/plugins/50-palm-guard.lua"
	$(PYTHON) -m compileall -q -d "$(DATADIR)/palm_guard" "$(DESTDIR)$(DATADIR)/palm_guard"
	install -dm755 "$(DESTDIR)$(PREFIX)/bin"
	printf '%s\n' '#!/usr/bin/env python3' 'import sys' \
	  'sys.path.insert(0, "$(DATADIR)")' \
	  'from palm_guard.app import main' 'sys.exit(main())' \
	  > "$(DESTDIR)$(PREFIX)/bin/$(NAME)"
	chmod 755 "$(DESTDIR)$(PREFIX)/bin/$(NAME)"
	install -Dm644 udev/70-palm-guard-touchpad.rules \
	  "$(DESTDIR)$(PREFIX)/lib/udev/rules.d/70-palm-guard-touchpad.rules"
	install -Dm644 data/$(APP_ID).desktop \
	  "$(DESTDIR)$(PREFIX)/share/applications/$(APP_ID).desktop"
	install -Dm644 data/$(APP_ID).svg \
	  "$(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/apps/$(APP_ID).svg"
	install -Dm644 README.md "$(DESTDIR)$(PREFIX)/share/doc/$(NAME)/README.md"
	install -Dm644 LICENSE "$(DESTDIR)$(PREFIX)/share/licenses/$(NAME)/LICENSE"

# source tarball laid out like a GitHub tag archive: $(REPO)-$(VERSION)/...
dist:
	tar --sort=name --mtime=2026-01-01 --owner=0 --group=0 --numeric-owner \
	  --exclude=__pycache__ --exclude='*.pyc' \
	  --transform 's,^,$(REPO)-$(VERSION)/,' \
	  -czf packaging/aur/$(NAME)-$(VERSION).tar.gz $(SOURCES)
	@echo packaging/aur/$(NAME)-$(VERSION).tar.gz

clean:
	rm -rf packaging/aur/src packaging/aur/pkg packaging/aur/*.tar.gz packaging/aur/*.pkg.tar.* \
	  packaging/aur-git/src packaging/aur-git/pkg packaging/aur-git/$(REPO) packaging/aur-git/*.pkg.tar.*
	find . -name __pycache__ -prune -exec rm -rf {} +
