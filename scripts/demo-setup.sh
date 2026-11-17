#!/usr/bin/env bash
# Prepare a throwaway GitHub repository and a Loopn home for a first real autonomous run.
#
#   GITHUB_TOKEN=... scripts/demo-setup.sh OWNER/REPO [AUTHOR NAME]
#
# The repository must already exist on GitHub and be empty. The token needs
# Contents and Pull requests read/write on that one repository. It is used from
# the environment only and is never written to disk by this script.
#
# LOOPN_AGENTS=claude (default) or claude,codex or codex,claude chooses the agents, in routing order.
# Each one must be installed and signed in for the user that runs Loopn.
# LOOPN_PARALLEL=2 lets up to two tasks of the project run at once (1 to 8; default 1).
# LOOPN_AUTONOMY=supervised makes the pull request wait for you to merge it (default autonomous; or assisted).
# LOOPN_REVIEWERS=login[,login] lets those GitHub logins send a pull request back: a review that requests
# changes, or a comment with a line starting `/loopn fix`. Loopn looks once CI is green.
set -euo pipefail
repo=${1:?usage: GITHUB_TOKEN=... scripts/demo-setup.sh OWNER/REPO [AUTHOR NAME]}
author=${2:-Loopn}
: "${GITHUB_TOKEN:?set GITHUB_TOKEN in the environment}"
agents=${LOOPN_AGENTS:-claude}
IFS=, read -r -a names <<< "$agents"
for name in "${names[@]}"; do
  case "$name" in claude|codex) ;; *) echo "LOOPN_AGENTS: unknown agent '$name' (use claude, codex)" >&2; exit 2 ;; esac
done
list=$(printf '"%s", ' "${names[@]}"); list="[${list%, }]"
parallel=${LOOPN_PARALLEL:-1}
case "$parallel" in [1-8]) ;; *) echo "LOOPN_PARALLEL: use a whole number from 1 to 8" >&2; exit 2 ;; esac
autonomy=${LOOPN_AUTONOMY:-autonomous}
case "$autonomy" in autonomous|assisted|supervised) ;; *) echo "LOOPN_AUTONOMY: use autonomous, assisted or supervised" >&2; exit 2 ;; esac
reviewers=${LOOPN_REVIEWERS:-}
if [ -n "$reviewers" ]; then
  IFS=, read -r -a logins <<< "$reviewers"
  for login in "${logins[@]}"; do
    case "$login" in ""|*[!A-Za-z0-9-]*) echo "LOOPN_REVIEWERS: '$login' is not a GitHub login" >&2; exit 2 ;; esac
  done
  rlist=$(printf '"%s", ' "${logins[@]}"); rlist="[${rlist%, }]"
fi
here=$(cd "$(dirname "$0")/.." && pwd)
demo=${LOOPN_DEMO_DIR:-$HOME/loopn-demo}
remote="https://github.com/$repo.git"
auth="Authorization: Basic $(printf 'x-access-token:%s' "$GITHUB_TOKEN" | base64 -w0)"
git_auth() { GIT_TERMINAL_PROMPT=0 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_COUNT=1 \
  GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" GIT_CONFIG_VALUE_0="$auth" timeout 180 git "$@"; }

mkdir -p "$demo"
if [ -z "$(git_auth ls-remote "$remote" refs/heads/main)" ]; then
  seed=$(mktemp -d)
  cp -r "$here/examples/calc/." "$seed/"
  git -C "$seed" init -q -b main
  git -C "$seed" add -A
  git -C "$seed" -c user.name="$author" -c user.email="" commit -q -m "Seed the calc example"
  git_auth -C "$seed" push -q "$remote" main:refs/heads/main
  echo "SEEDED: $repo main"
else
  echo "ALREADY SEEDED: $repo has a main branch"
fi

cat > "$demo/loopn.toml" <<TOML
poll_seconds = 20
parallel = $parallel

[project]
name = "Loopn demo"
repository = "$repo"

[policy]
remote = "$remote"
base = "main"
test_command = ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"]
protected = [".github/**", "tests/**"]
required_checks = ["tests"]

[policy.author]
name = "$author"
email = ""

[policy.autonomy]
level = "$autonomy"
paths = ["src/**"]
max_tasks = 3
max_attempts = 2

[policy.acceptance]
hidden_tests = true
TOML
{
  if [ -n "$reviewers" ]; then printf '\n[policy.review]\nreviewers = %s\n' "$rlist"; fi
  for name in "${names[@]}"; do printf '\n[agents.%s]\n' "$name"; done
  printf '\n[routing]\norder = %s\n\n[planner]\nagents = %s\n\n[tester]\nagents = %s\n' "$list" "$list" "$list"
} >> "$demo/loopn.toml"
echo "CONFIG: $demo/loopn.toml"
cd "$here"
python3 -m loopn.cli --config "$demo/loopn.toml" project add 2>&1 | tail -1 | sed 's/^/PROJECT: /' || true
echo "READY"
