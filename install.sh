#!/bin/sh
# hum installer: YouTube music in your terminal.
#
#   curl -fsSL https://raw.githubusercontent.com/ycinhdj/hum/main/install.sh | sh
#
# Options (after `sh -s --`, or as environment variables):
#   --version X.Y.Z   install that release instead of the latest     (HUM_VERSION)
#   --no-app          skip the Android companion app (Termux only)    (HUM_NO_APP=1)
#   --uninstall       remove hum (keeps ~/.config/hum and history)    (HUM_UNINSTALL=1)
#   HUM_DIST=<dir>    install from local release files (CI, offline)
# Re-running it updates hum, and always refreshes yt-dlp (YouTube changes often).
set -eu

REPO=ycinhdj/hum

usage() {                    # (not read from $0: under `curl … | sh` that is the shell, not this file)
    cat <<'USAGE'
hum installer: YouTube music in your terminal.
  curl -fsSL https://raw.githubusercontent.com/ycinhdj/hum/main/install.sh | sh -s -- [options]
  --version X.Y.Z   install that release instead of the latest     (HUM_VERSION)
  --no-app          skip the Android companion app (Termux only)    (HUM_NO_APP=1)
  --uninstall       remove hum (keeps ~/.config/hum and history)    (HUM_UNINSTALL=1)
  HUM_DIST=<dir>    install from local release files (CI, offline)
Re-running it updates hum, and always refreshes yt-dlp.
USAGE
}
APP_ID=com.ycinhdj.hum

say() { printf '\033[1;35m::\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

fetch() { # url dest
    if have curl; then curl -fsSL --retry 3 -o "$2" "$1"
    elif have wget; then wget -q -O "$2" "$1"
    else die "need curl or wget"; fi
}

sha256() {
    if have sha256sum; then sha256sum "$1" | cut -d' ' -f1
    else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

main() {
    version=${HUM_VERSION:-}
    no_app=${HUM_NO_APP:-0}
    uninstall=${HUM_UNINSTALL:-0}
    while [ $# -gt 0 ]; do
        case $1 in
            --version) version=${2:?--version needs X.Y.Z}; shift ;;
            --version=*) version=${1#*=} ;;
            --no-app) no_app=1 ;;
            --uninstall) uninstall=1 ;;
            -h|--help) usage; exit 0 ;;
            *) die "unknown option: $1" ;;
        esac
        shift
    done
    version=${version#v}

    termux=0
    case "${TERMUX_VERSION:-}:${PREFIX:-}" in ?*:* | *:*/com.termux/*) termux=1 ;; esac
    home=${HUM_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/hum}
    if [ $termux = 1 ]; then bindir=${HUM_BIN_DIR:-$PREFIX/bin}; else bindir=${HUM_BIN_DIR:-$HOME/.local/bin}; fi
    venv=$home/venv

    if [ "$uninstall" = 1 ]; then
        [ -x "$bindir/hum" ] && "$bindir/hum" quit >/dev/null 2>&1 || true
        # only what the installer put there: HUM_HOME may be a folder that holds other things too
        [ "$(readlink "$bindir/hum" 2>/dev/null)" = "$venv/bin/hum" ] && rm -f "$bindir/hum"   # (our link only)
        [ -x "$venv/bin/python" ] && [ -f "$venv/pyvenv.cfg" ] && rm -rf "$venv"
        rm -f "$home/hum-companion.apk"
        rmdir "$home" 2>/dev/null || true
        say "hum removed. Your settings and history stay in ~/.config/hum and ~/.local/state/hum."
        [ $termux = 1 ] && say "The companion app stays installed: remove it in Android settings if you like."
        return 0
    fi

    # ---------------------------------------------------------------- system packages
    if [ $termux = 1 ]; then
        missing=
        for p in python python-pillow mpv nodejs termux-api; do
            dpkg -s "$p" >/dev/null 2>&1 || missing="$missing $p"
        done
        if [ -n "$missing" ]; then
            say "installing:$missing"
            # shellcheck disable=SC2086  # one word per package
            pkg install -y $missing </dev/null
        fi
        py=python
    else
        py=python3
        need=
        have python3 || need="$need python3"
        have mpv || need="$need mpv"
        if [ -n "$need" ]; then
            die "first install:$need  (e.g. sudo apt install$need python3-venv, or your distro's equivalent)"
        fi
        $py -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "hum needs Python 3.11 or newer"
        $py -c 'import venv, ensurepip' 2>/dev/null || die "Python venv is missing (e.g. sudo apt install python3-venv)"
    fi

    # ---------------------------------------------------------------- release files
    dist=${HUM_DIST:-}
    if [ -n "$version" ]; then base=https://github.com/$REPO/releases/download/v$version
    else base=https://github.com/$REPO/releases/latest/download; fi
    [ -n "$dist" ] && base=$dist
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/hum.XXXXXX")
    trap 'rm -rf "$tmp"' EXIT INT TERM
    release_file() { # name dest
        if [ -n "$dist" ]; then cp "$dist/$1" "$2"; else fetch "$base/$1" "$2"; fi
    }
    release_file SHA256SUMS "$tmp/SHA256SUMS" || die "no hum release at $base"
    wheel=$(grep -o 'hum-[^ ]*-py3-none-any\.whl' "$tmp/SHA256SUMS" | head -n1)
    [ -n "$wheel" ] || die "the release has no wheel"
    rel=$(echo "$wheel" | cut -d- -f2)
    say "hum $rel"
    get() { # name: download and check against SHA256SUMS
        release_file "$1" "$tmp/$1"
        want=$(grep " \*\{0,1\}$1\$" "$tmp/SHA256SUMS" | cut -d' ' -f1)
        got=$(sha256 "$tmp/$1")
        [ "$want" = "$got" ] || die "checksum mismatch for $1"
    }
    get "$wheel"

    # ---------------------------------------------------------------- python side, in its own venv
    mkdir -p "$home" "$bindir"
    if [ ! -x "$venv/bin/python" ]; then
        say "creating $venv"
        if [ $termux = 1 ]; then
            $py -m venv --system-site-packages "$venv"     # sees pkg's Pillow: nothing to compile
        else
            $py -m venv "$venv"
        fi
    fi
    say "installing hum and the latest yt-dlp"
    pip() { "$venv/bin/python" -m pip --quiet --disable-pip-version-check "$@"; }
    pip install --upgrade "$tmp/$wheel"
    pip install --upgrade --ignore-installed --no-deps yt-dlp yt-dlp-ejs     # the venv's own, always the newest
    # yt-dlp solves YouTube's challenges with a JavaScript engine, in a version it supports (node 22+, deno 2.3+,
    # QuickJS-ng 0.12+); distros often ship an older node (Debian 13: 20, Ubuntu 24.04: 18), which it ignores.
    # Without one it still finds streams today, but calls that deprecated, with formats missing: so, when none
    # is here, deno from PyPI, in hum's own folder (yt-dlp looks there first)
    # (Termux's node is new; a hum from before this check has no js_supported: then leave it be)
    if [ $termux = 0 ] && ! "$venv/bin/python" -c 'import sys; from hum import yt
f = getattr(yt, "js_supported", None); sys.exit(0 if f is None or f() else 1)' 2>/dev/null; then
        say "no JavaScript engine yt-dlp supports (node 22+ or deno 2.3+): adding deno to hum's folder"
        pip install --upgrade "deno>=2.3" \
            || warn "could not install deno: install node 22+ or deno yourself, or songs may stop playing"
    fi
    ln -sf "$venv/bin/hum" "$bindir/hum"

    # ---------------------------------------------------------------- Android companion app
    if [ $termux = 1 ] && [ "$no_app" != 1 ] && grep -q ' \*\{0,1\}hum-companion\.apk$' "$tmp/SHA256SUMS"; then
        have_app=$(cmd package dump "$APP_ID" 2>/dev/null | sed -n 's/.*versionName=\([^ ]*\).*/\1/p' | head -n1 || true)
        if [ "$have_app" = "$rel" ]; then
            say "companion app $rel already installed"
        else
            get hum-companion.apk
            cp "$tmp/hum-companion.apk" "$home/hum-companion.apk"
            say "opening the Android installer for the companion app (media card, lock screen, headset and watch controls)"
            say "tap Install; if asked, allow Termux to install apps"
            termux-open "$home/hum-companion.apk" || warn "could not open it: install $home/hum-companion.apk yourself"
        fi
    fi

    case ":$PATH:" in *":$bindir:"*) ;; *) warn "$bindir is not on your PATH: add it to use hum" ;; esac
    if [ -S "${XDG_STATE_HOME:-$HOME/.local/state}/hum/mpv.sock" ]; then
        say "hum is running: \`hum quit\` then \`hum\` to restart it on $rel"
    fi
    say "done. Run: hum"
}

main "$@"
