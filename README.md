# Thor — lightweight GtkSourceView editor

A standalone `GtkSourceView` editor that bakes modern comforts in-process (no libpeas). Thor is a fast, native Linux editor with project browser, fuzzy finder, git gutter, C# support, terminal, and more — all via `thor/host.py`.

## What you get

**Project folder browser**
- Open any folder and browse its files in the side panel.
- Files are colored by git state, like in VS Code: green means new,
  tan means changed, red means deleted.
- Open a folder with `Ctrl+Shift+O`, or straight from the terminal:
  `thor [folder]` works like `code .` (focuses the live window when
  the folder is already open; `--new-window` forces a duplicate).

**Quick file opener**
- Press `Ctrl+P`, start typing any part of a file name, and jump to it.
  It understands capitals (`mc` finds `MyClass.cs`) and multiple words.

**Git change markers**
- The left edge of the editor shows what changed compared to git:
  green for added lines, tan for changed lines, red where lines were
  deleted. Untracked new files show all green. Marks refresh every
  time you save.

**C# support**
- Solution explorer, build / run / test per project, a test list with
  pass/fail marks, clickable error list, code completions, hover help,
   go-to-definition (`F12`), find references (`Shift+F12`), formatting
   (`Shift+Alt+F`) and quick fixes (`Alt+Enter`).

**Built-in terminal**
- A terminal in the bottom panel, with tabs: `Ctrl+Alt+T` opens a
  new terminal tab, `Ctrl+Shift+W` closes one, `` Ctrl+` `` jumps focus
  to the terminal and back.

**Find, replace and search**
- `Ctrl+F` finds, `Ctrl+H` also replaces (Replace All is one undo step),
  `Ctrl+Shift+F` searches the whole project, unsaved edits included.
- `Ctrl+L` goes to a line (`120` or `120:8`).

**Your files are safe**
- Closing a tab or window with unsaved changes asks first. A failed save
  says why and keeps the tab open.
- Unsaved edits are backed up every few seconds and come back after a crash.
- Encoding, line endings, permissions and symlinks are kept as they were.
  Binary files and files over 20 MB are not opened for editing.

**Status bar**
- Position, git branch, indentation, encoding, line endings and language.
  Turn it off with `Toggle Status Bar` in the command palette.

**Reopen closed tabs**
- `Ctrl+Shift+T` reopens the last closed document (repeat to restore
  older ones), keeping its cursor position.

**Less clutter**
- `Ctrl+B` hides side and bottom panes for distraction-free editing,
  `Ctrl+J` / `Ctrl+E` toggle bottom / side pane alone.

**Tab switching**
- `Ctrl+PageDown` jumps to the next tab, `Ctrl+PageUp` to the previous
  one, wrapping around at either end.

**Auto-reload**
- Files changed by another program (a build, a git checkout) reload on
  their own — but only when you have no unsaved edits, so your work is
  never overwritten.

**Word highlighting**
- Every occurrence of the word under your cursor lights up in the
  editor, with matching ticks in the ruler for quick scanning.

**Small helpers**
- `thor 'file.cs:line:col'` opens a file at an exact position —
  handy for terminal links (`thor` understands `file:line` and `file(line)`).
- A dark and a light color scheme are included; pick any installed
  GtkSourceView scheme with `Theme: …` in the command palette.

## Install

GTK comes from your distribution:

```bash
# Debian / Ubuntu
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gtksource-4 gir1.2-vte-2.91
# Fedora
sudo dnf install python3-gobject gtk3 gtksourceview4 vte291
# Arch
sudo pacman -S python-gobject python-cairo gtk3 gtksourceview4 vte3
```

Then, from a checkout:

```bash
./install.sh              # install, or update, a copy for your user; no root needed
./install.sh --dev        # or run straight from the checkout, to work on Thor itself
./install.sh --uninstall  # remove it; settings and unsaved edits stay
```

The installed copy doesn't depend on the checkout. It uses the system's
`/usr/bin/python3`, because GTK's Python bindings belong to that one, not to a
Python from pyenv or a virtual environment. `./thor-cli` runs the checkout
without installing, and `thor --doctor` reports anything missing.

For C#, install the .NET SDK and
`dotnet tool install --global --prerelease roslyn-language-server`.

Launch:

```bash
thor                             # the current folder
thor src/app.py:12:5             # a file, at a line and column
thor --new-window .              # a second window on an open folder
thor --wait notes.txt            # return when closed: git config core.editor 'thor --wait'
THOR_DEBUG=1 thor                # verbose [thor:*] traces + marker log
```

### XDG Directory Layout

- **Desktop Entry**: `~/.local/share/applications/dev.thor.Editor.desktop` (`$XDG_DATA_HOME/applications/`)
- **Icons**: `~/.local/share/icons/hicolor/{scalable,256x256}/apps/dev.thor.Editor.{svg,png}`
- **Your own color schemes**: `~/.local/share/thor/styles/`
- **Settings**: `~/.config/thor/settings.toml`; window state in `state.toml` next to it
- **Sessions and unsaved edits**: `~/.local/state/thor/sessions/`
- **Logs**: `~/.local/state/thor/logs/`
- **Command**: `~/.local/bin/thor` (`$XDG_BIN_HOME`); `thor-code` and `thor-open` are older names for it
- **Installed copy**: `~/.local/share/thor/app/`

## Settings

`Edit Settings file` in the command palette opens
`~/.config/thor/settings.toml`, created with every option explained. Changes
apply when you save it.

```toml
[editor]
tab_width = 4
insert_spaces = true

[appearance]
theme = "atom-one-light"
statusbar = true

[languages.go]            # per language
insert_spaces = false
```

`.editorconfig` files are honoured and win over these settings.

## Everyday shortcuts

`Ctrl+Shift+P` lists every command with its shortcut.

| Keys | What it does |
| ---- | ------------ |
| `Ctrl+Shift+O` | Open a project folder in a new window |
| `Ctrl+Shift+P` | Command palette |
| `Ctrl+P` | Go to file |
| `Ctrl+S` / `Ctrl+Shift+S` / `Ctrl+W` | Save / save as / close tab |
| `Ctrl+B` | Hide/show all panes (focus mode) |
| `Ctrl+J` / `Ctrl+E` | Toggle bottom / side pane |
| `Ctrl+PageUp` / `Ctrl+PageDown` | Previous / next tab |
| `Ctrl+Shift+T` | Reopen last closed document |
| `Ctrl+Alt+T` / `Ctrl+Shift+W` | New / close terminal tab |
| `` Ctrl+` `` | Jump focus to the terminal and back |
| `Ctrl+Space` | Code completions (C#) |
| `F12` / `Shift+F12` | Go to definition / find references (C#) |
| `Alt+Enter` | Quick fix for the error at the cursor (C#) |
| `Shift+Alt+F` | Format the file (C#) |
| `Ctrl+F` / `F3` / `Shift+F3` | Find bar / next / previous |
| `Ctrl+H` | Find and replace |
| `Ctrl+Shift+F` | Find in files |
| `Ctrl+L` | Go to line (in the terminal: clear) |
| `Ctrl+R` | Toggle word wrap (not in the terminal — that's reverse-search) |

## Something not working?

Run the self-check first:

```bash
thor --doctor              # or, from a checkout: python3 doctor.py
```

The usual culprits:

1. **One editor per process, one window per folder.** Every window is its own
   process (`NON_UNIQUE` application, one window each). A second
   `thor <path>` for an already-open folder focuses the live window
   via the per-root IPC socket (no duplicate); `thor file:line` inside
   a live root forwards into it. `thor --new-window <folder>` forces a
   duplicate. `Ctrl+Q` and the window-manager close run the same per-window
   exit path, so one quit can never take down a sibling window. Global
   `~/.config/thor/state.toml` is last-writer-wins by design.
2. **Panes are hidden.** New panels live in the side/bottom panes; turn
   them on with `Ctrl+E` (side), `Ctrl+J` (bottom) or `Ctrl+B` (all).
3. **C# completions missing.** Make sure the dotnet SDK and
   `roslyn-language-server` are installed (see above). The C# Output
   panel at the bottom shows what the language server is doing.

If you report a problem, run with debug and include traces:
`THOR_DEBUG=1 thor` (`[thor:*]`). Marker log: `~/.local/state/thor/logs/thor-csharp.log`,
server stderr: `~/.local/state/thor/logs/roslyn-stderr.log`.

## For developers

```bash
pip install -e '.[dev]'
python3 -m pytest -q      # pytest-xvfb provides a virtual display
ruff check .
```

Without GtkSourceView the window tests are skipped; set `THOR_REQUIRE_GUI=1`
to make that an error, as CI does.

Where things live: `thor/fileio.py` reads and writes files (no GTK),
`thor/document.py` is the buffer, view and tab, `thor/window*.py` the window,
`thor/commands.py` the command list, `thor/keys.py` documents which feature owns
which shortcut, and `thor/host.py` attaches the features.
