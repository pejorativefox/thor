#!/usr/bin/env bash
# Install Thor for the current user. Needs no root and no network.
#
#   ./install.sh              install or update a copy of this checkout
#   ./install.sh --dev        run straight from this checkout instead
#   ./install.sh --uninstall  remove Thor; settings and unsaved edits stay
set -euo pipefail

SRC="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
PYTHON=/usr/bin/python3
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN="${XDG_BIN_HOME:-$HOME/.local/bin}"
APPS="$DATA_HOME/thor/app"
DESKTOP="$DATA_HOME/applications/dev.thor.Editor.desktop"
ICONS="$DATA_HOME/icons/hicolor"
COMMANDS=(thor thor-code thor-open)   # the last two are older names for thor

say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

# True if $1 was put there by this or an earlier Thor installer. Other
# programs are called "thor" too, such as Ruby's.
is_ours() {
    if [ -L "$1" ]; then
        case "$(readlink "$1")" in "$APPS"/*|*/thor-cli) return 0 ;; esac
        return 1
    fi
    [ -f "$1" ] && grep -qE '_THOR_BAKED_SRC|/thor-cli"' "$1"
}

remove_commands() {
    local name
    for name in "${COMMANDS[@]}" thor-cli; do
        if is_ours "$BIN/$name"; then rm -f "$BIN/$name"; fi
    done
}

# Earlier versions copied these out of the package, where they would hide
# newer ones. Files that were changed are the user's own and stay.
remove_old_assets() {
    local pair old
    for pair in styles/atom-one-dark.xml:thor/styles \
                styles/atom-one-dark.xml:gtksourceview-4/styles \
                lang/csharp.lang:gtksourceview-4/language-specs; do
        old="$DATA_HOME/${pair#*:}/$(basename "${pair%%:*}")"
        if cmp -s "$SRC/thor/data/${pair%%:*}" "$old"; then rm -f "$old"; fi
    done
}

refresh_menus() {
    if command -v update-desktop-database >/dev/null; then
        update-desktop-database -q "$(dirname "$DESKTOP")" 2>/dev/null || true
    fi
    if command -v gtk-update-icon-cache >/dev/null; then
        gtk-update-icon-cache -q -t "$ICONS" 2>/dev/null || true
    fi
}

uninstall() {
    remove_commands
    remove_old_assets
    rm -rf "$APPS"
    rm -f "$DESKTOP" "$ICONS/scalable/apps/dev.thor.Editor.svg" \
        "$ICONS/256x256/apps/dev.thor.Editor.png"
    refresh_menus
    say "Thor is removed. Kept:"
    say "  settings                  ${XDG_CONFIG_HOME:-$HOME/.config}/thor"
    say "  sessions, unsaved edits   ${XDG_STATE_HOME:-$HOME/.local/state}/thor"
}

check_system() {
    [ -x "$PYTHON" ] || die "$PYTHON is missing; install Python 3.10 or newer"
    "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))' ||
        die "Thor needs Python 3.10 or newer; $PYTHON is older"
    (cd "$SRC" && "$PYTHON" - <<'EOF'
import sys

from thor import doctor

if any(required for _label, required in doctor.missing_libraries()):
    print(doctor.missing_message().replace("thor: missing", "Thor needs"), file=sys.stderr)
    print("Install that, then run ./install.sh again. Nothing was changed.", file=sys.stderr)
    sys.exit(1)
EOF
    ) || exit 1
    local name
    for name in "${COMMANDS[@]}"; do
        if [ -e "$BIN/$name" ] || [ -L "$BIN/$name" ]; then
            is_ours "$BIN/$name" ||
                die "$BIN/$name belongs to another program; move it away first. Nothing was changed."
        fi
    done
}

# Put a copy in its own folder; open windows keep using the one they started from.
install_copy() {
    mkdir -p "$APPS"
    local target previous old
    previous="$(readlink "$APPS/current" 2>/dev/null || true)"
    target="$(mktemp -d "$APPS/$(date +%Y%m%d-%H%M%S)-XXXX")"
    chmod 755 "$target"
    tar -C "$SRC" --exclude=__pycache__ -cf - thor thor-cli LICENSE | tar -C "$target" -xf -
    git -C "$SRC" describe --always --dirty 2>/dev/null >"$target/BUILD" || rm -f "$target/BUILD"
    "$PYTHON" -m compileall -q "$target/thor"
    "$target/thor-cli" --version >/dev/null || { rm -rf "$target"; die "the new copy does not start"; }
    ln -sfn "$(basename "$target")" "$APPS/current"
    for old in "$APPS"/*/; do
        old="$(basename "$old")"
        case "$old" in current|"$(basename "$target")"|"$previous") ;; *) rm -rf "${APPS:?}/$old" ;; esac
    done
}

install_menu_entry() {
    mkdir -p "$(dirname "$DESKTOP")" "$ICONS/scalable/apps" "$ICONS/256x256/apps"
    # Desktop sessions often start without ~/.local/bin on their PATH.
    "$PYTHON" - "$SRC/thor/data/dev.thor.Editor.desktop" "$DESKTOP" "$BIN/thor" <<'EOF'
import re
import sys

source, target, command = sys.argv[1:]
if re.search(r"[^\w@/.+-]", command):
    command = '"' + re.sub(r'(["`$\\])', r"\\\1", command).replace("%", "%%") + '"'
with open(source, encoding="utf-8") as f:
    text = re.sub(r"(?m)^Exec=thor\b", lambda _match: f"Exec={command}", f.read())
with open(target, "w", encoding="utf-8") as f:
    f.write(text)
EOF
    cp "$SRC/thor/data/icons/dev.thor.Editor.svg" "$ICONS/scalable/apps/"
    cp "$SRC/thor/data/icons/dev.thor.Editor.png" "$ICONS/256x256/apps/"
    refresh_menus
}

install() {
    check_system
    local launcher name
    if [ "$1" = dev ]; then
        launcher="$SRC/thor-cli"
        rm -rf "$APPS"
    else
        install_copy
        launcher="$APPS/current/thor-cli"
    fi
    mkdir -p "$BIN"
    remove_commands
    remove_old_assets
    for name in "${COMMANDS[@]}"; do ln -s "$launcher" "$BIN/$name"; done
    install_menu_entry

    if [ "$1" = dev ]; then
        say "$("$BIN/thor" --version) now runs from $SRC; edits apply to the next window."
    else
        say "Installed $("$BIN/thor" --version). Run ./install.sh again to update."
    fi
    say "Try:  thor .      Check:  thor --doctor"
    hash -r
    if [ "$(command -v thor || true)" != "$BIN/thor" ]; then
        say
        case ":$PATH:" in
            *":$BIN:"*) say "Note: $(command -v thor) comes first on your PATH and will run instead." ;;
            *) say "Note: $BIN is not on your PATH. Add this to your shell's startup file:"
               say "  export PATH=\"$BIN:\$PATH\"" ;;
        esac
    fi
}

case "${1:-}" in
    "") install copy ;;
    --dev) install dev ;;
    --uninstall) uninstall ;;
    -h|--help) sed -n '2,6s/^# \{0,1\}//p' "${BASH_SOURCE[0]}" ;;
    *) die "unknown option $1 (see --help)" ;;
esac
