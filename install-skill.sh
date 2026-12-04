#!/bin/bash
# Installs this repo's skills and plugin skills into ~/.claude/skills as
# real directories of symlinks back to the repo.
#
#   ./install-skill.sh                    install everything
#   ./install-skill.sh meetings sessions  install by skill, group, or plugin name
#
# skills/<name>/SKILL.md           -> ~/.claude/skills/<name>
# skills/<group>/<name>/SKILL.md   -> ~/.claude/skills/<name>
# plugins/<plugin>/skills/<name>/  -> ~/.claude/skills/<name>
#
# Plugin skills are installed as plain skills (/<name>, not /<plugin>:<name>)
# because their scripts expect to live at ~/.claude/skills/<name>.
#
# Reinstalling keeps files that exist only in the installed copy, and any
# config.yaml there that is a regular file rather than a symlink.
# Set CLAUDE_SKILLS_DIR to install somewhere else.
set -euo pipefail
shopt -s nullglob

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)" # symlink targets must be absolute
DEST="${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}"

die() {
    echo "error: $*" >&2
    exit 1
}

# prints "<group-or-plugin> <skill-name> <source-dir>", tab separated
list_skills() {
    local md dir top
    for md in "$REPO"/skills/*/SKILL.md "$REPO"/skills/*/*/SKILL.md \
        "$REPO"/plugins/*/skills/*/SKILL.md; do
        dir="${md%/SKILL.md}"
        top="${dir#"$REPO"/*/}"
        printf '%s\t%s\t%s\n' "${top%%/*}" "${dir##*/}" "$dir"
    done
}

# plugin parts other than skills have no home in ~/.claude/skills
warn_unsupported() {
    local part
    for part in commands agents hooks output-styles .mcp.json .lsp.json; do
        if [ -e "$REPO/plugins/$1/$part" ]; then
            echo "warning: plugin '$1': $part not installed (only skills are)" >&2
        fi
    done
}

# replace a symlinked directory with a real one, so we never write through it
real_dir() {
    if [ -L "$1" ]; then
        rm "$1"
    fi
    mkdir -p "$1"
}

install_skill() {
    local name="$1" src="$2" target="$DEST/$1" path rel link
    real_dir "$target"

    # drop links to files that have since been removed from the repo
    while IFS= read -r -d '' path; do
        link="$(readlink "$path")"
        if [[ "$link" == "$REPO"/* && ! -e "$path" ]]; then
            rm "$path"
        fi
    done < <(find "$target" -type l -print0)

    # find lists a directory before its contents
    while IFS= read -r -d '' path; do
        rel="${path#"$src"/}"
        if [ -d "$path" ]; then
            real_dir "$target/$rel"
        elif [ "${rel##*/}" = config.yaml ] && [ -f "$target/$rel" ] && [ ! -L "$target/$rel" ]; then
            echo "  kept local $target/$rel"
        else
            ln -sfn "$path" "$target/$rel"
        fi
    done < <(find "$src" -mindepth 1 \
        \( -name __pycache__ -o -name .venv -o -name .pytest_cache -o -name .DS_Store \) -prune \
        -o -print0)

    echo "installed $name -> $target"
}

SKILLS="$(list_skills)"
[ -n "$SKILLS" ] || die "no skills found under $REPO"

duplicates="$(cut -f2 <<<"$SKILLS" | sort | uniq -d)"
[ -z "$duplicates" ] || die "skill name used more than once: $duplicates"

# check every argument before installing anything
for arg in "$@"; do
    arg="${arg%/}"
    awk -F'\t' -v n="${arg##*/}" '$1 == n || $2 == n { found = 1 } END { exit !found }' <<<"$SKILLS" ||
        die "no skill or plugin named '$arg'. Available: $(cut -f1,2 <<<"$SKILLS" | tr '\t' '\n' | sort -u | tr '\n' ' ')"
done

if [ "$#" -gt 0 ]; then
    wanted="$(for arg in "$@"; do
        arg="${arg%/}"
        awk -F'\t' -v n="${arg##*/}" '$1 == n || $2 == n' <<<"$SKILLS"
    done | sort -u)"
else
    wanted="$SKILLS"
fi

mkdir -p "$DEST"
while IFS=$'\t' read -r owner name src; do
    if [[ "$src" == "$REPO"/plugins/* ]]; then
        warn_unsupported "$owner"
    fi
    install_skill "$name" "$src"
done <<<"$wanted"
