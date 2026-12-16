# Run in package mode
run: ## Run RetroFile from source
	python -m src.main
# ── Configuration ────────────────────────────────────────────────────────────
APP_NAME      := RetroFile
APP_BUNDLE    := dist/$(APP_NAME).app
APP_VERSION   = $(shell $(PYTHON) -c "from src.version import APP_VERSION; print(APP_VERSION)")
DEB_VERSION   ?= $(APP_VERSION)
WIN_VERSION   ?= $(DEB_VERSION)
VPK           ?= vpk
ifeq ($(OS),Windows_NT)
DEB_ARCH      ?= amd64
else
DEB_ARCH      := $(shell dpkg --print-architecture 2>/dev/null || echo amd64)
endif
DEB_NAME      = dist/$(APP_NAME)_$(DEB_VERSION)_$(DEB_ARCH).deb
DEB_STAGE     := dist/.deb-stage
DMG_NAME      := dist/$(APP_NAME).dmg
DMG_STAGE     := dist/.dmg-stage
ENTRY         := src/main.py
ifeq ($(OS),Windows_NT)
PYTHON_CANDIDATES := $(wildcard .venv/Scripts/python.exe .venv-*/Scripts/python.exe) python3 python
PYTHON_NULL   := NUL
PYINSTALLER_DATA_SEP := ;
HOST_OS       := Windows
else
PYTHON_CANDIDATES := $(wildcard .venv/bin/python .venv-*/bin/python) python3 python
PYTHON_NULL   := /dev/null
PYINSTALLER_DATA_SEP := :
HOST_OS       := $(shell uname -s)
endif
PYTHON        ?= $(or $(firstword $(foreach candidate,$(PYTHON_CANDIDATES),$(shell "$(candidate)" -c "import sys; assert sys.version_info >= (3, 10); from pip._internal.cli.main import main; print('$(candidate)')" 2>$(PYTHON_NULL)))),python)
PIP           := $(PYTHON) -m pip
PYINSTALLER   := $(PYTHON) -m PyInstaller

# Code-signing: fill in before running `make release`
DEV_ID        ?= Developer ID Application: Your Name (TEAMID)
PROFILE       ?= notarytool-profile
BUNDLE_ID     ?= com.yourname.explorer

.PHONY: help all build unsigned-dmg build-debug trace-debug release velo-upload velo-publish release-macos-dmg dmg notarize staple build-linux build-deb build-windows build-windows-installer build-msix clean clean-all run

help: ## List available targets and their descriptions
	@$(PYTHON) "$(dir $(abspath $(firstword $(MAKEFILE_LIST))))tools/make_help.py" $(foreach file,$(MAKEFILE_LIST),"$(file)")

all: build ## Build the application for the current platform

# ── Local unsigned build ──────────────────────────────────────────────────────
build: ## Build the application for the current platform

ifeq ($(HOST_OS),Linux)
build: build-linux
else ifeq ($(HOST_OS),Windows)
build: build-windows
else
build: ## Build the application for macOS
	$(PIP) install -q -r requirements.txt pyinstaller
	$(PYINSTALLER) --windowed \
	            --name "$(APP_NAME)" \
	            --noconfirm \
	            --icon "resources/icons/application/macos/application.icns" \
	            $(ENTRY)
	@echo
	@echo "Built: $(APP_BUNDLE)"
	@echo "Drag to /Applications or run: open $(APP_BUNDLE)"
endif

unsigned-dmg: build ## Build an unsigned macOS DMG
	$(MAKE) dmg
	@echo "✓ Unsigned DMG ready: $(DMG_NAME)"

# ── Debug build for crash tracing ───────────────────────────────────────────
build-debug: ## Build a macOS debug bundle with trace logging
	$(PIP) install -q -r requirements.txt pyinstaller
	$(PYINSTALLER) --console \
	            --debug all \
	            --log-level TRACE \
	            --name "$(APP_NAME)-debug" \
	            --noconfirm \
	            $(ENTRY)
	@echo
	@echo "Built debug executable: dist/$(APP_NAME)-debug/$(APP_NAME)-debug"

trace-debug: build-debug ## Run the macOS debug build
	./dist/$(APP_NAME)-debug/$(APP_NAME)-debug

# ── Linux build ────────────────────────────────────────────────────────────────
build-linux: ## Build a Linux onedir application
	$(PIP) install -q -r requirements.txt pyinstaller
	$(PYINSTALLER) --windowed \
	            --onedir \
	            --name "$(APP_NAME)" \
	            --noconfirm \
	            --add-data "$(CURDIR)/resources/icons/application/png/application-256.png$(PYINSTALLER_DATA_SEP)resources/icons/application/png" \
	            --specpath build \
	            $(ENTRY)
	@echo
	@echo "Built Linux executable: dist/$(APP_NAME)/$(APP_NAME)"
	@echo "Run: ./dist/$(APP_NAME)/$(APP_NAME)"

# ── Ubuntu/Debian package ────────────────────────────────────────────────────
build-deb: build-linux ## Build an Ubuntu/Debian .deb package
	@command -v dpkg-deb >/dev/null 2>&1 || (echo "dpkg-deb is required to build an Ubuntu package." && exit 1)
	@rm -rf "$(DEB_STAGE)" "$(DEB_NAME)"
	@mkdir -p "$(DEB_STAGE)/DEBIAN" "$(DEB_STAGE)/opt/$(APP_NAME)" "$(DEB_STAGE)/usr/share/applications"
	@for size in 16 20 24 32 40 48 64 128 256 512; do \
		icon_dir="$(DEB_STAGE)/usr/share/icons/hicolor/$${size}x$${size}/apps"; \
		mkdir -p "$$icon_dir"; \
		cp "resources/icons/application/png/application-$${size}.png" "$$icon_dir/retrofile.png"; \
	done
	@cp -R "dist/$(APP_NAME)/." "$(DEB_STAGE)/opt/$(APP_NAME)/"
	@chmod 755 "$(DEB_STAGE)/opt/$(APP_NAME)/$(APP_NAME)"
	@printf '%s\n' \
		'Package: retrofile' \
		'Version: $(DEB_VERSION)' \
		'Section: utils' \
		'Priority: optional' \
		'Architecture: $(DEB_ARCH)' \
		'Maintainer: RetroFile contributors' \
		'Description: Windows XP-style file explorer' \
		' A dual-pane file manager built with Python and PySide6.' \
		> "$(DEB_STAGE)/DEBIAN/control"
	@printf '%s\n' \
		'[Desktop Entry]' \
		'Name=RetroFile' \
		'Comment=Windows XP-style file explorer' \
		'Exec=/opt/$(APP_NAME)/$(APP_NAME)' \
		'Icon=retrofile' \
		'Terminal=false' \
		'Type=Application' \
		'Categories=Utility;FileManager;' \
		> "$(DEB_STAGE)/usr/share/applications/retrofile.desktop"
	@dpkg-deb --build "$(DEB_STAGE)" "$(DEB_NAME)" >/dev/null
	@rm -rf "$(DEB_STAGE)"
	@echo
	@echo "Built Ubuntu/Debian package: $(DEB_NAME)"
	@echo "Install with: sudo apt install ./$(DEB_NAME)"

# ── Windows build ──────────────────────────────────────────────────────────────
build-windows: ## Build a Windows onedir application
	$(PIP) install -q -r requirements.txt pyinstaller
	$(PYINSTALLER) --clean --windowed \
	            --onedir \
	            --name "$(APP_NAME)" \
	            --noconfirm \
	            --icon "$(CURDIR)/resources/icons/application/windows/application.ico" \
	            --manifest "$(CURDIR)/resources/msix/windows-executable.manifest" \
	            --add-data "$(CURDIR)/resources/icons/application/windows/application.ico$(PYINSTALLER_DATA_SEP)resources/icons/application/windows" \
	            --specpath build \
	            $(ENTRY)
	@echo
	@echo "Built Windows executable: dist/$(APP_NAME)/$(APP_NAME).exe"
	@echo "Run: dist/$(APP_NAME)/$(APP_NAME).exe"

ifeq ($(HOST_OS),Windows)
build-msix: build-windows ## Build an unsigned x64 Microsoft Store MSIX
	$(PYTHON) tools/build_msix.py
else
build-msix: ## Build an unsigned x64 Microsoft Store MSIX
	@echo "MSIX packaging requires Windows." && exit 1
endif

release: build ## Build release artifacts for the current platform
	$(PYTHON) tools/build_release.py --app-name "$(APP_NAME)" --version "$(APP_VERSION)" --vpk "$(VPK)"

velo-upload: release ## Build and upload a release artifact
	$(PYTHON) tools/build_release.py --app-name "$(APP_NAME)" --version "$(APP_VERSION)" --vpk "$(VPK)" --upload

velo-publish: ## Publish a previously built release
	$(PYTHON) tools/publish_release.py --confirm

# ── Signed release build ─────────────────────────────────────────────────────
# Prerequisites:
#   1. Apple Developer ID certificate in Keychain
#   2. App-specific password stored: xcrun notarytool store-credentials $(PROFILE)
#   3. brew install create-dmg  (for the dmg target)

release-macos-dmg: ## Build and optionally sign, notarize, and staple a macOS DMG
	@identities=$$(security find-identity -v -p codesigning) || exit $$?; \
	if printf '%s\n' "$$identities" | grep -F -- "\"$(DEV_ID)\"" >/dev/null; then \
		$(MAKE) build && \
		$(MAKE) sign && \
		$(MAKE) dmg && \
		$(MAKE) notarize && \
		$(MAKE) staple && \
		echo "✓ Signed, notarized and stapled: $(DMG_NAME)"; \
	else \
		echo "Signing identity not found: $(DEV_ID). Building an unsigned DMG."; \
		$(MAKE) unsigned-dmg; \
	fi

sign: ## Sign the macOS application bundle
	codesign --deep --force --options runtime \
	         --sign "$(DEV_ID)" \
	         --entitlements entitlements.plist \
	         "$(APP_BUNDLE)"

dmg: ## Create a macOS DMG from the application bundle
	@test -d "$(APP_BUNDLE)" || (echo "Missing app bundle: $(APP_BUNDLE). Run 'make build' first." && exit 1)
	@rm -rf "$(DMG_STAGE)"
	@mkdir -p "$(DMG_STAGE)"
	@cp -R "$(APP_BUNDLE)" "$(DMG_STAGE)/"
	@ln -s /Applications "$(DMG_STAGE)/Applications"
	@rm -f "$(DMG_NAME)"
	@if command -v create-dmg >/dev/null 2>&1; then \
		create-dmg \
		  --volname "$(APP_NAME)" \
		  --window-size 540 380 \
		  --icon-size 96 \
		  --app-drop-link 380 150 \
		  "$(DMG_NAME)" \
		  "$(DMG_STAGE)"; \
	else \
		echo "create-dmg not found; using hdiutil fallback."; \
		hdiutil create -volname "$(APP_NAME)" -srcfolder "$(DMG_STAGE)" -ov -format UDZO "$(DMG_NAME)"; \
	fi
	@rm -rf "$(DMG_STAGE)"
	@echo "Built DMG: $(DMG_NAME)"

notarize: ## Submit and notarize the macOS DMG
	xcrun notarytool submit "$(DMG_NAME)" \
	      --keychain-profile "$(PROFILE)" \
	      --bundle-id "$(BUNDLE_ID)" \
	      --wait

staple: ## Staple the notarization ticket to the macOS DMG
	xcrun stapler staple "$(DMG_NAME)"

# ── Cleanup ───────────────────────────────────────────────────────────────────
ifeq ($(OS),Windows_NT)
clean: ## Remove caches and Python bytecode
	powershell.exe -NoProfile -Command "$$ErrorActionPreference = 'Stop'; Get-ChildItem -LiteralPath . -Directory -Recurse -Force -Filter '__pycache__' | Remove-Item -Recurse -Force"
	powershell.exe -NoProfile -Command "$$ErrorActionPreference = 'Stop'; Get-ChildItem -LiteralPath . -File -Recurse -Force | Where-Object { $$_.Extension -in @('.pyc','.pyo') } | Remove-Item -Force"
	powershell.exe -NoProfile -Command "$$ErrorActionPreference = 'Stop'; foreach ($$path in @('.pytest_cache','.mypy_cache','.ruff_cache')) { if (Test-Path -LiteralPath $$path) { Remove-Item -LiteralPath $$path -Recurse -Force } }"

clean-all: clean ## Remove build outputs in addition to caches
	powershell.exe -NoProfile -Command "$$ErrorActionPreference = 'Stop'; foreach ($$path in @('build','dist')) { if (Test-Path -LiteralPath $$path) { Remove-Item -LiteralPath $$path -Recurse -Force } }"
else
clean: ## Remove caches and Python bytecode
	find . -type d -name "__pycache__" -prune -exec rm -rf {} +
	find . -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete
	rm -rf .pytest_cache .mypy_cache .ruff_cache

clean-all: clean ## Remove build outputs in addition to caches
	rm -rf build dist
endif
