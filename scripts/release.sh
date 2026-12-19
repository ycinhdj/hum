#!/usr/bin/env bash
# Cut a release: bump the version, commit, tag, push. GitHub Actions builds, tests and publishes it.
#   scripts/release.sh 0.3.0
set -euo pipefail
cd "$(dirname "$0")/.."
v=${1:?usage: scripts/release.sh X.Y.Z}
[[ $v =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "not X.Y.Z: $v" >&2; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "commit your changes first" >&2; exit 1; }
sed -i "s/^__version__ = \".*\"/__version__ = \"$v\"/" src/hum/__init__.py
git commit -qam "release $v"
git tag -a "v$v" -m "hum $v"
git push -q --atomic origin HEAD:main "v$v"      # both or neither: a tag never goes out without its commit on main
echo "pushed v$v: watch it with  gh run watch"
