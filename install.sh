#!/bin/sh
# Installs bb on macOS and Linux:
#   curl -fsSL https://raw.githubusercontent.com/davidmaniliuc/bb/main/install.sh | sh
#
# BB_VERSION      the version to install, such as 0.1.0 (default: the latest)
# BB_INSTALL_DIR  where to put it (default: ~/.local/bin)
# BB_SKILL=1      also install the skill that teaches AI agents to use bb
set -eu

fail() {
    echo "bb: $*" >&2
    exit 1
}

# Everything is in a function, so that a download cut short runs nothing.
main() {
    for tool in curl tar; do
        command -v "$tool" >/dev/null || fail "this needs $tool; install it and try again"
    done

    os=$(uname -s)
    arch=$(uname -m)
    # A shell running under Rosetta says x86_64 on Apple silicon.
    if [ "$os" = Darwin ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null || true)" = 1 ]; then arch=arm64; fi
    case "$os $arch" in
        "Darwin arm64") name=bb-macos-arm64 ;;
        "Darwin x86_64") name=bb-macos-x86_64 ;;
        "Linux x86_64") name=bb-linux-x86_64 ;;
        "Linux aarch64" | "Linux arm64") name=bb-linux-arm64 ;;
        *) fail "there is no build for $os on $arch" ;;
    esac

    releases=https://github.com/davidmaniliuc/bb/releases
    version=${BB_VERSION:-latest}
    if [ "$version" = latest ]; then from=$releases/latest/download; else from=$releases/download/v${version#v}; fi
    # For testing the script.
    from=${BB_DOWNLOAD_URL:-$from}

    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    echo "Downloading $name from $from"
    curl -fsSL --retry 3 "$from/$name.tar.gz" -o "$tmp/$name.tar.gz" || fail "couldn't download $from/$name.tar.gz"
    curl -fsSL --retry 3 "$from/SHA256SUMS" -o "$tmp/SHA256SUMS" || fail "couldn't download $from/SHA256SUMS"

    wanted=$(awk -v name="$name.tar.gz" '$2 == name { print $1 }' "$tmp/SHA256SUMS")
    if command -v sha256sum >/dev/null; then
        got=$(sha256sum "$tmp/$name.tar.gz")
    else
        got=$(shasum -a 256 "$tmp/$name.tar.gz")
    fi
    [ -n "$wanted" ] && [ "${got%% *}" = "$wanted" ] || fail "the download is damaged: its checksum doesn't match"

    tar -xzf "$tmp/$name.tar.gz" -C "$tmp"
    "$tmp/$name/bb" --version >/dev/null || fail "this build doesn't run on your system"
    dir=${BB_INSTALL_DIR:-$HOME/.local/bin}
    mkdir -p "$dir"
    # Renaming replaces a bb that is running; writing over it wouldn't.
    cp "$tmp/$name/bb" "$dir/.bb.new"
    chmod 755 "$dir/.bb.new"
    mv -f "$dir/.bb.new" "$dir/bb"
    echo "Installed $("$dir/bb" --version) in $dir"

    if [ "${BB_SKILL:-}" = 1 ]; then
        # Claude Code reads the first folder, and most other agents the second.
        for skills in "$HOME/.claude/skills" "$HOME/.agents/skills"; do
            mkdir -p "$skills/bb"
            cp "$tmp/$name/skills/bb/SKILL.md" "$skills/bb/SKILL.md"
            echo "Installed the skill in $skills/bb"
        done
    fi

    # `bb update` runs this too, and needs no advice.
    if [ "${BB_UPDATING:-}" = 1 ]; then return; fi
    command -v git >/dev/null || echo "bb also needs git, which isn't installed."
    case ":$PATH:" in
        *":$dir:"*) echo "Next, log in: bb auth login" ;;
        *) printf '%s isn'\''t on your PATH. Add this line to your shell'\''s profile:\n  export PATH="%s:$PATH"\nThen log in: bb auth login\n' "$dir" "$dir" ;;
    esac
    [ "${BB_SKILL:-}" = 1 ] || echo "To teach your AI agents to use bb: bb skill install"
}

main
