#!/bin/bash
#
# stamp-version.sh - write which NodeSoftware code this is, for the
# versionOfSoftware of /tap/capabilities.
#
#   nodes/oacagliari/docker/stamp-version.sh            # writes nodes/oacagliari/NODESOFTWARE_VERSION
#   nodes/oacagliari/docker/stamp-version.sh -o FILE    # writes FILE instead
#   nodes/oacagliari/docker/stamp-version.sh -n         # only prints it
#
# Run it in a git checkout of NodeSoftware (also a submodule) before
# building the image or making a deploy bundle: the image and the deployed
# tree have no .git, so the commit cannot be read there. The line written is
#
#   NodeSoftware <branch> <commit>[-dirty]
#
# <branch> is left out when HEAD is not the tip of a branch; -dirty means
# that tracked files differ from the commit. settings_docker.py reads the
# file (NODESOFTWARE_VERSION, next to settings.py); without it the node shows
# the NodeSoftware default, the commit read with git, or 'unknown'.
# The file is generated: it is in .gitignore, and never committed.
# Exit status: 0 written, 1 not a NodeSoftware checkout or usage error.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out=$(dirname "$here")/NODESOFTWARE_VERSION
print_only=0
while getopts 'o:nh' opt; do
    case $opt in
        o) out=$OPTARG ;;
        n) print_only=1 ;;
        *) sed -n '3,21p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
    esac
done
top=$(git -C "$here" rev-parse --show-toplevel 2>/dev/null) || {
    echo "stamp-version.sh: $here is not in a git checkout" >&2; exit 1; }
# in a repository that only contains a copy of the node (e.g. the stack
# repository), git would give that repository's commit, not the node's
if [ ! -d "$top/vamdctap" ] || [ ! -f "$top/nodes/settings_default.py" ]; then
    echo "stamp-version.sh: $top is not a NodeSoftware checkout" >&2; exit 1
fi
commit=$(git -C "$top" rev-parse --short=8 HEAD)
branch=$(git -C "$top" symbolic-ref -q --short HEAD || true)
if [ -z "$branch" ]; then
    # detached HEAD (a submodule): a local branch whose tip is HEAD, else a
    # remote one, without the remote's name
    branch=$(git -C "$top" for-each-ref --points-at HEAD --count=1 \
        --format='%(refname:lstrip=2)' refs/heads)
    if [ -z "$branch" ]; then
        branch=$(git -C "$top" for-each-ref --points-at HEAD \
            --format='%(refname:lstrip=3)' refs/remotes | grep -vx HEAD | head -n 1 || true)
    fi
fi
dirty=
git -C "$top" diff --quiet HEAD -- 2>/dev/null || dirty=-dirty
line="NodeSoftware ${branch:+$branch }$commit$dirty"
if [ $print_only = 1 ]; then
    echo "$line"
else
    echo "$line" > "$out"
    echo "$line -> $out"
fi
