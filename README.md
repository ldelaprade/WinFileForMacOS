# RetroFile
## A retro-inspired, cross-platform file manager

### On MacOS
![MacOS](macOS.png)

### On Windows
![Windows](windows.png)

### On Linux
![Linux](linux.png)

## Overview

A classic Windows-inspired file manager for macOS, Windows, and Linux, built with Python and PySide6.

## Included in this starter

- Dual-pane layout (folder tree on left, details list on right)
- Sidebar sections: Favorites, File System, Network
- Navigation toolbar (Back, Forward, Up, address bar)
- Status bar (item count and selected size)
- **Help > Github** opens the project repository in your default web browser.
- Context menu operations (Open, Rename, Delete/Move to Trash, New Folder..., New File..., Refresh)
- On Windows, opening an executable that requires elevation offers **Run as admin**.
  Windows handles the confirmation or administrator credentials through its UAC prompt.
- Global system Trash mode toggle beside Refresh; when enabled, selected items go to the OS Trash/Recycle Bin
- On macOS, right-click an `.app` bundle in Details or Thumbnails and choose
  **Move Application to Trash...**. This always uses Trash, even when global
  Trash mode is off. Confirmation explains that preferences, support files and
  user data remain; quit the app first and use a vendor uninstaller for apps with
  services or drivers. Protected system apps are disabled for this action.
- Drag-and-drop move between folders
- Drag selected files out to external apps and web upload drop zones
- Browse SMB / Samba / NFS network shares via a permanent **Network** node in the left panel
- Live network traffic uses blue for download and green for upload, with matching
  tooltip label colors.
- Shortcuts: `F2` rename, `Delete` remove, `F5` refresh, `Alt+Left/Right` back/forward, `Alt+Up` or `Backspace` parent, `Ctrl+A` select all, `Enter` open, `Ctrl+C/X/V` copy-cut-paste, `Alt+D` or `Ctrl+L` focus path
- Right pane supports multi-selection for bulk move/delete
- Thumbnail view uses consistently sized native icons, labels unrecognized
  file types by extension, and previews the first page of PDF documents.
- Favorites are persisted across launches (bookmarks are restored on startup)
- Add **Recycle Bin** to Favorites to open the OS Trash/Recycle Bin and restore items
- Favorites context menu can add the current folder, Desktop, Downloads, or Recycle Bin
- Favorites can be re-ordered by drag-and-drop
- Right-click a folder in Favorites or Local Machine and choose **Search Files...**
  to search its subfolders. Names are case-insensitive; use `*` and `?` wildcards,
  or enter part of a name. Double-click a result to open it, or select one and
  choose **Open Containing Folder**. Symbolic-link folders are not traversed.
- Right-click an item in the right pane and choose **Copy file path** to copy its path as text.
- **Edit** asks you to choose an application for each file extension. Afterwards,
  its submenu offers the three most recently used applications for that extension,
  plus **Other...** to choose another. Files without extensions always prompt.
  Choose an app bundle on macOS, or an executable on Linux. On Windows, a
  resizable thumbnail chooser has **Installed applications** (the default) and
  **From PATH** tabs, with native icons when available. Installed applications
  come from user/machine App Paths registry entries (32-bit and 64-bit views)
  and conventional Start Menu shortcuts; Store-only activation entries are not
  included. Discovery runs in the background without scanning Program Files.
  Search filters both tabs; **Browse...** selects an executable not listed.
  Select an app and click **Open**, or double-click it. Hover to see its path.
  Start Menu choices retain shortcut arguments and working directories, including
  when selected again from recent applications. Discovery errors are available
  through **Details...** without preventing selection from other sources.
- Git context menu: repository cloning and status, stage/unstage and restore selected items, staged diffs, commits, and repository initialization
- SVN context menu: working-copy status, diffs, add selected items, commit selected items, and update
- Custom tools under **More...** in the right-pane context menu, with persistent name/command configuration
- Windows subst drives appear under Local Machine and Drives with their target paths. Right-click a mapped drive and choose **Unsubst...** to remove it. Answering **Yes** to **Drop content as well?** permanently deletes the original target folder's contents before unmapping; **No** preserves them, and **Cancel** makes no changes.
- Removable Windows drives appear even when their capacity is unavailable. Press **F5** after inserting a USB drive, then right-click it under Local Machine or Drives and choose **Eject Drive** for safe removal. Close files or applications using the drive if Windows refuses to eject it. Ejecting removes the physical device, including its other partitions. On macOS, the corresponding action is **Unmount Drive**.

## Requirements

- Python 3.10+
- Git installed and available on `PATH` for Git operations (also required for packaged applications)
- Subversion's `svn` command installed and available on `PATH` for SVN operations (also required for packaged applications)

## Run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m src.main
```

## Notes

- This is an MVP starter aimed at classic explorer behavior.
- System Trash mode is off by default, so Delete permanently removes selected items as before. Turn it on with the trash-can toolbar button beside Refresh to move items to the OS Trash/Recycle Bin instead.
- Drag-and-drop move now asks for confirmation with item count and destination preview.
- Delete confirmation now shows selected item names/count.
- To browse a network share: right-click the **Network** node in the left panel → *Connect Network Share…* and enter a network path. Use SMB URL on macOS/Linux (e.g. `smb://server/share` or `smb://server/share/folder`) and UNC path on Windows (e.g. `\\server\share` or `\\server\share\folder`). Alternatively, type it directly in the address bar and press Enter. On macOS, login prompts may appear and the share then appears under *Network*.
- Already-mounted shares (Windows/Samba/NFS/AFP) appear automatically under *Network* when the app starts.
- Right-click a mounted share under *Network* to **Browse**, **Disconnect**, or connect another share.
- Right-click the *Network* panel and choose **Add Remote Control Target...** to save a Mac Screen Sharing, VNC, Microsoft Remote Desktop, or RustDesk target. Saved machines appear under **Remote Control Targets** and can be launched, edited, or removed from their context menu.
- Add a bookmark by dragging a folder from *File System* or *Network* into *Favorites*.
- Right-click a folder in *File System* or *Network* and choose **Add to Favorites**.
- On first launch, *Favorites* is pre-populated with Home, Desktop, and Downloads (if they exist).

## Custom Tools

Right-click the right pane and choose **More... > Configure...**. Add, edit, or
remove rows in the **Name** and **Command** columns, then choose **OK** to save.
Saved tools appear above **Configure...** and remain available across launches.

Commands contain an executable and optional arguments, such as `code --reuse-window`
or `open -a "TextEdit"` on macOS. Quote executable paths or arguments containing
spaces. The full path of the right-clicked file or folder is appended as one
argument. Right-clicking blank space passes the current folder instead, even if
an item is selected. The working directory is the folder displayed in the right
pane. Commands run directly, without shell expansion, pipes, or redirection.

## Git Integration

Right-click in the file pane and open **Git**. Less-used **Clone Repository...**
and **Initialize Repository Here...** actions are under **More**. Clone accepts
an HTTPS, SSH, `git://`, or local repository URL and checks it out into a chosen
parent folder. The destination name is suggested from the URL and can be edited;
the destination must be new or empty. Use a configured Git credential helper or
SSH agent for private repositories; terminal prompts are disabled.

Other repository actions use the repository containing the current folder,
including when browsing a subfolder. **Staging...**
and **Unstaging...** are available without selecting files in the explorer.
**Staging...** lists repository-wide **Modified Files** and **Untracked Files** in
separate sections: check files and click **Stage**; each section has **Check All**
and **Uncheck All** controls. **Unstaging...** lists staged files unchecked: check
the files to remove from staging, or use **Check All** to select every staged file.
**Uncheck All** clears the selection. **Close** leaves the index unchanged.
Unstaging preserves working files, including before the first commit. **View Staged
Changes** shows the changes that **Commit Staged Changes** will commit; other
working changes are not included.

**Restore...** lists repository-wide changed files with checkboxes. Restore
unstaged changes from the index while keeping staged changes, or restore both
staged and unstaged changes from HEAD. The latter is unavailable before the
first commit and removes selected staged additions. Unmerged files can only be
restored from HEAD. Untracked and ignored files are not selected for restoration;
Git restore is refused if they would be overwritten. Both modes require confirmation
because discarded changes may not be recoverable.

**Repository Status** shows local changes and the current branch. Switch between
local branches, select a remote branch and create a tracking branch (the local
name is editable), or create and switch to a local branch without an upstream.
Branches without an upstream can be published to a selected remote, which also
sets the upstream (equivalent to `git push -u origin <branch>`). Switches that
would overwrite local changes are refused by Git. **Fetch** updates and prunes
remote branch references; **Push** and **Pull** use the configured remote and
upstream. Pull is fast-forward-only and refuses divergent history.
Commands use existing Git authentication without terminal credential prompts,
and display their output or errors in a dialog.

**Initialize Repository Here** creates a repository in the current folder after
confirmation, but refuses folders already inside a repository. Git commands run
in a background worker. Missing Git, repository errors, hook failures, and missing
commit identity are reported in a dialog. Configure identity with `git config
--global user.name "Your Name"` and `git config --global user.email "you@example.com"`.

File and folder icons have Tortoise-style status badges for the repository
containing the current folder, including its entries in Favorites and the machine
tree. Badges also appear over thumbnail previews without replacing them:

- Green check: clean tracked item.
- Red exclamation mark: modified (staged or unstaged), including renames.
- Blue plus: newly added to the index.
- Gray minus: deleted item (visible on its parent folder).
- Orange cross: merge conflict.
- Blue-gray question mark: untracked.
- Light-gray slash: ignored.

Folder badges summarize their descendants, with conflicts taking priority over
deletions, modifications, additions, and untracked items. Ignored files do not
make their parent folders dirty. Hover over an item to see its Git status.
Status is read in the background when navigating, refreshing, or completing a Git
operation, and every three seconds to pick up external changes. Network paths
are excluded from automatic scans. Outside repositories, or if Git is unavailable,
normal icons are shown.

Inside a detected repository, the **Git** context submenu is bold and has a green
branch icon. A permanent status-bar indicator shows **Git: branch-name** (or
**Git: detached HEAD**); its tooltip includes the full branch name and repository
path. Both cues clear when leaving the repository. **Clone** and **Initialize**
remain available outside repositories.

Integration uses GitPython and standard Git, without hosting-service APIs.
No discard, hard-reset, or force-push actions are exposed.

## SVN Integration

Browse an existing SVN working copy, right-click in the file pane, and open
**SVN**. **Working Copy Status** and **Update** operate on the current folder
and its descendants. The status dialog also offers **Update** and **Close**.
**Diff** shows local changes for the selected items, or the current folder if
nothing is selected.

Use **Add from Status...**, **Delete from Status...**, or **Commit from Status...**
to open a checklist of working-copy items; explorer selection is not required.
Add lists unversioned files and folders for scheduling. Delete lists only
versioned items, asks for confirmation, removes checked items from the working
copy, and schedules their deletion on the next commit. Commit asks for a message and
sends only checked versioned changes directly to the SVN server. Selecting a
folder includes its descendants. SVN has no Git-style staging or Push.

Commands run in a background worker with a 120-second timeout per command and
use existing SVN configuration and cached credentials. If cached authentication
fails, the app prompts for a username and masked password, then retries once.
Credentials supplied in the prompt are not saved to the SVN authentication
cache. The SVN client receives the password as a command-line argument for that
retry, so use this only on a trusted machine. Failures and Update conflict
reports are displayed in a dialog; conflicts must be resolved outside this app.
**Checkout...** opens a dialog for an SVN URL and local parent folder. The local
checkout folder name is suggested from the URL and can be changed. The checkout
destination must be new or empty; after checkout, the app opens the working copy.
Authentication uses the SVN prompt described above. Revert and conflict
resolution are not included in this initial integration.

## Pack a folder or drive

Right-click a drive or folder in the left filesystem tree or right panel and
select **Pack Folder...**. Right-clicking blank space in a folder packs the
current folder. The dialog offers a format selector and output file picker:

- **ZIP** (`.zip`): compressed archive.
- **GZIP** (`.tar.gz`): a TAR archive compressed with gzip; gzip alone cannot
  contain a folder tree.
- **TAR** (`.tar`): uncompressed archive.
- **ISO** (`.iso`): non-bootable data disc image, with Rock Ridge and Joliet
  filename extensions.

The source folder's contents are placed at the archive root. ZIP and TAR
include hidden files and empty folders, preserve symbolic links without
following them, and report unreadable entries rather than silently skipping
them. ZIP metadata preservation depends on the extracting tool; TAR is
preferable when Unix filesystem metadata matters.

ZIP, TAR and GZIP use Python's built-in libraries. **ISO only** requires
**cdrtools / mkisofs**:

- macOS: `brew install cdrtools` (standard Intel and Apple Silicon Homebrew
  locations are detected even when launching the app from Finder).
- Linux: install a cdrtools/mkisofs package for your distribution.
- Windows: install a trusted Windows build of cdrtools and put `mkisofs.exe`
  on `PATH`, or select it when prompted.

If mkisofs is not detected, the app offers an executable picker and remembers
the selected path.

Choose an output location **outside the source folder or drive**. Packing runs
in the background with a busy dialog; keep the source connected and its files
unchanged until it finishes. The source is only read. Existing output files
require confirmation before replacement. On failure, partial output is removed
and any existing destination file is preserved.

There is deliberately **no bootable option or OS-specific remastering**. A data
ISO is not a bootable installer or a sector-by-sector drive backup. Use an
operating system's original installer ISO when creating a VM.

## Build

### Local unsigned app (for personal use)

```bash
make build
```

Outputs `dist/RetroFile.app`. Drag to `/Applications` or `open dist/RetroFile.app`.

To package an unsigned DMG without an Apple Developer certific
```bash
make unsigned-dmg
```

This creates `dist/RetroFile.dmg` using `hdiutil` (or `create-dmg` if installed).

### Trace packaged crashes (recommended when app exits immediately)

Build a console/debug variant and run it from Terminal to see the full traceback:

```bash
make trace-debug
```

This creates `dist/RetroFile-debug/RetroFile-debug` with PyInstaller debug logging.
If it still exits, check:

- `build/RetroFile-debug/warn-RetroFile-debug.txt`
- `build/RetroFile-debug/xref-RetroFile-debug.html`

Builds automatically check `.venv`, `.venv-*`, then `python3` and `python`, skipping
candidates that fail the Python 3.10+ and pip-import checks. An older environment
is not deleted or upgraded. To select an interpreter explicitly, use:

```bash
make build PYTHON=python3
```

You can also set `PYTHON` to a supported virtual environment's interpreter path.

### Cross-platform releases (Velopack)

For published downloads by operating system and architecture, see
[RELEASE.md](RELEASE.md).

Install the [.NET SDK](https://dotnet.microsoft.com/download) on each build
machine. If `vpk` is not already on `PATH`, `make release` installs the pinned
CLI version into the ignored `.velopack/` directory:

```bash
make release
```

Build on each target OS and CPU architecture. This is one packaging workflow,
not one binary that runs on every OS. Python is bundled; users do not need
Python or .NET installed. Git and SVN remain external tools for those features.

Velopack artifacts are under `dist/releases/<runtime>/`:

- Windows: `win-x64` or `win-arm64`, including `RetroFile-win-x64-Setup.exe`.
- macOS: `osx-x64` or `osx-arm64`, including a `.pkg` installer.
- Linux: `linux-x64` or `linux-arm64`, including an `.AppImage`, not a system installer.

The runtime is also the release channel, preventing architectures from sharing
an update index. Keep the package ID `RetroFile` stable. Set `APP_VERSION` in
`src/version.py` before building a release; packaging rejects a different
`WIN_VERSION` to avoid disagreement with the running application's version.
`VPK` can select an explicit CLI path. `make build-windows-installer` remains a
Windows alias; Inno Setup is no longer used.

Windows/Linux local builds now use PyInstaller directory output. Run
`dist/RetroFile/RetroFile.exe` on Windows or `dist/RetroFile/RetroFile` on Linux.
Distribute the whole directory for an unpackaged build, not just its executable.

Signing is not enabled by default. Windows may show SmartScreen warnings and
macOS may block unsigned applications. Configure Velopack's signing options
before public distribution, for example `VPK_SIGN_PARAMS` on Windows, or
`VPK_SIGN_APP_IDENTITY`, `VPK_SIGN_INSTALL_IDENTITY`,
`VPK_SIGN_ENTITLEMENTS` and `VPK_NOTARY_PROFILE` on macOS. See the
[Velopack signing guide](https://docs.velopack.io/packaging/signing).
The legacy DMG signing variables do not configure Velopack signing.

### Microsoft Store MSIX (Windows x64)

The Store build is separate from the Velopack EXE and uses the Partner Center
identity `LDLSolutions.RetroFile`. Install Python dependencies, PyInstaller,
and the Windows SDK (including MakeAppx.exe), then run on Windows:

```powershell
make build-msix
```

This builds the PyInstaller onedir app and writes an unsigned package to
`dist\releases\win-x64\RetroFile-<version>-Store.msix`. It refuses to overwrite
an existing package. Alternatively, package an existing x64 onedir build with
`python tools\build_msix.py`; use `--app-dir`, `--output`, or `--makeappx` to
override paths. The executable's architecture is checked and the package version
comes from `src\version.py` with a fourth `.0` component for the Store.

The package declares `runFullTrust` because RetroFile is a desktop file manager.
The Windows executable declares per-monitor DPI awareness for high-resolution
displays. Test moving the app between monitors with different scaling settings.
For local installation and testing, sign a **separate copy** with a development
certificate whose subject exactly matches the manifest publisher, and trust its
public certificate only on a test device. Do not distribute that test-signed
copy. Run the Windows App Certification Kit and test file operations, shares,
external applications, shortcuts and network features in a clean Windows VM.
Remove the test package and test certificate afterward using the test machine's
normal Windows tools.

Upload the unsigned package in Partner Center; Microsoft signs the
Store-distributed package. Complete the privacy policy, listing and restricted
capability explanations as required. The Store build skips Velopack initialization
and GitHub update notifications; the Store manages its updates. GitHub/Velopack
builds keep their existing behavior. Each Store update needs an increased app version.
See Microsoft's [Store readiness checklist](https://learn.microsoft.com/en-us/windows/apps/publish/store-readiness-checklist).

Existing Inno Setup installations are not automatically migrated or removed.
Uninstall the old application manually before installing the Velopack build;
application preferences remain in their existing location. Install and uninstall
the new package in a disposable account or VM before distributing it.

### Publishing and release alerts

Follow these steps to publish **4.0.0**. For a future release, substitute the
new version and its exact `v`-prefixed tag.

1. **Prepare the release commit on `main`.** Set `APP_VERSION = "4.0.0"` in
   `src/version.py`. Commit all intended release changes, including the version
   change, and push them to `origin/main`. Check `git status` first and review
   what you stage; the release tag must identify the code used for the builds.
   The working tree must be clean when a new tag is created, and no unrelated
   changes should be staged when publishing.

2. **Check the prerequisites.** Use an `origin` SSH URL beginning with
   `git@github.com:` and ensure SSH push access works. On each build machine,
   install the .NET SDK and provide a GitHub token with permission to write
   repository contents and releases. Velopack and the publisher read
   `VPK_TOKEN`, then `GITHUB_TOKEN`, or the ignored `GITHUB_TOKEN.txt` file.
   Never commit the token. See the signing guidance above before distributing
   public builds.

3. **Build and upload each desired platform.** On each target OS and CPU
   architecture, use the same release commit and run:

   ```bash
   make velo-upload
   ```

   This builds the application and Velopack package, then uploads the current
   runtime's files to the GitHub release for `v4.0.0`. Repeat on the other
   build machines. Alternatively, `make release` builds only; manually upload
   all files from each `dist/releases/<runtime>/` directory to the same draft,
   including the installer/AppImage, `.nupkg` files, and both
   `releases.<channel>.json` and `assets.<channel>.json`.

4. **Review the draft before publishing.** On the
   [GitHub releases page](https://github.com/ldelaprade/WinFileForMacOS/releases),
   check the release notes and confirm that all intended runtime assets are
   present in the draft for `v4.0.0`. If GitHub shows an untagged draft, make
   sure it is the intended release and there are no unrelated untagged drafts:
   the publisher may select an untagged draft. If `v4.0.0` already exists as a
   Git tag, verify it points to the release commit; the publisher will not move
   an existing tag. Do not publish the draft manually before the next step.

5. **Publish and enable alerts.** On the clean, pushed `main` release commit,
   with no unrelated staged changes, run:

   ```bash
   make velo-publish
   ```

   This creates and pushes an annotated `v4.0.0` tag if needed, writes
   `{"enabled": true, "tag": "v4.0.0"}` to `updates.json`, commits and pushes
   that policy, then publishes the existing draft as a stable release.
   The Make target passes the required `--confirm` flag; it does not prompt.
   The policy commit happens **before** publication, and the script's Git
   commit includes anything already staged. If the command fails, inspect the
   tag, `origin/main`, `updates.json`, and the GitHub release before retrying;
   some steps may already have succeeded.

6. **Verify.** Confirm that the release is published, stable, tagged `v4.0.0`,
   and contains the intended downloads. Confirm that `updates.json` on the
   default branch is enabled and names `v4.0.0`. Start an older packaged
   version that includes release alerts, with startup checks enabled, to verify
   the alert; version 4.0.0 itself will not alert for the same version.

To stop future alerts, set `enabled` to `false` in `updates.json` and commit
and push it to the default branch. The policy is fetched remotely, so changing
it does not require rebuilding clients.

Packaged applications check once at startup, in the background. A notification
requires a newer, published stable GitHub release; binary installer assets are
not required. Users can open the release page and build from its source archive.
Drafts, prereleases, invalid JSON, timeouts and offline failures produce no
alert. Source runs do not check.
The user can choose **Check...**, **Later**, or disable startup checks with
the dialog checkbox. To re-enable, set `updates/check_on_startup` to `true` in
the existing `WinFileXP/WinFileXP` Qt settings.

This initial feature is an availability alert opening the trusted GitHub release
page after confirmation. It does not download, install, or restart automatically.
Velopack update packages and startup hooks are in place for a future in-app
download/apply workflow.

### Ubuntu/Debian package (optional)

On Ubuntu or another Debian-based Linux distribution, `make build-deb` builds a
minimal native `.deb` installer. It includes the self-contained application,
desktop launcher, and application icons:

```bash
make build-deb
sudo apt install ./dist/RetroFile_3.0.0_amd64.deb
```

The package installs the application under `/opt/RetroFile` and adds **RetroFile** to the desktop application menu. Set a different package version when needed:

```bash
make build-deb DEB_VERSION=3.0.1
```

`make build-deb` remains available to build the package directly.

To remove it later:

```bash
sudo apt remove retrofile
```

### macOS signed + notarized DMG (optional)

For a signed and notarized release:
1. Apple Developer ID certificate in Keychain
2. Store your App-specific password: `xcrun notarytool store-credentials notarytool-profile`
3. `brew install create-dmg`
4. Edit the top of `Makefile` to set `DEV_ID`, `PROFILE`, `BUNDLE_ID`

```bash
make release-macos-dmg
```

When the configured `DEV_ID` matches a valid code-signing identity in Keychain,
this runs: build → sign → dmg → notarize → staple. Outputs
`dist/RetroFile.dmg` ready to share.

If that signing identity is missing (including when `DEV_ID` still has its
placeholder value), `make release-macos-dmg` automatically runs `make unsigned-dmg`
instead, without prompting. It prints a notice that the DMG is unsigned.
This does not bypass Gatekeeper: macOS may still block or warn about the
unsigned application. Keychain access errors and failures during signing or
notarization remain errors; they do not silently produce an unsigned release.

## Cleanup

```bash
make clean      # remove Python caches
make clean-all  # also remove build/ and dist/
```

Cleanup supports Windows PowerShell and macOS/Linux. PyInstaller `.spec` files,
source files, and icon resources are preserved by both targets.