#!/usr/bin/env bash
# Scheduled upstream check (.github/workflows/upstream-update.yml).
# - Same-major releases (hotfixes): bump the manifest, GPG-verify and lock the new
#   artifacts, lint/validate/build, then open or refresh one pull request.
# - Newer majors (track = "latest"): open an issue once; never applied automatically.
# Pull requests opened with GITHUB_TOKEN do not trigger other workflows, so every
# check a merge needs runs here and the run link goes into the PR body.
set -euo pipefail

: "${RUNNER_TEMP:?RUNNER_TEMP is required}"
: "${GITHUB_RUN_ID:?GITHUB_RUN_ID is required}"

branch=bot/upstream-update
base=master
report="$RUNNER_TEMP/upstream-report.json"
run_url="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:?}/actions/runs/${GITHUB_RUN_ID}"
spkbuild=(uv run --frozen spkbuild)

"${spkbuild[@]}" update --apply --report "$report"

# jq output is captured in variables first: a failure inside $(...) assignment
# stops the script, whereas one inside a process substitution would be ignored.
majors=$(jq -c '.[] | select(.major != null)' "$report")
while IFS= read -r row; do
  [ -n "$row" ] || continue
  pkg=$(jq -r .package <<<"$row")
  channel=$(jq -r .channel <<<"$row")
  current=$(jq -r .current <<<"$row")
  major=$(jq -r .major <<<"$row")
  # Keyed on the major line, so 18.0.1, 18.1.0 ... do not reopen the question.
  title="Upstream major release: $pkg $channel ${major%%.*}.x"
  # Any state: a closed issue means a human already decided.
  seen=$(gh issue list --state all --search "\"$title\" in:title" --json title \
    --jq "map(select(.title == \"$title\")) | length")
  if [ "$seen" != 0 ]; then
    echo "issue exists: $title"
    continue
  fi
  gh issue create --title "$title" --body "$(
    cat <<EOF
\`$pkg\` 채널 \`$channel\`이 따르는 업스트림에 새 메이저 라인 **${major%%.*}.x**가 나왔습니다 (감지 시점 최신 $major, 현재 $current).
이 라인의 이후 릴리스로는 이슈를 다시 열지 않습니다.

메이저 버전은 자동으로 반영하지 않습니다. 업스트림 릴리스 노트에서 호환성·마이그레이션을 확인한 뒤
\`packages/$pkg/package.toml\`의 \`version\`을 올리고 \`revision = 1\`로 되돌린 다음 \`make lock PKG=$pkg\`을 실행하세요.

감지한 실행: $run_url
EOF
  )"
done <<<"$majors"

if git diff --quiet -- packages; then
  echo "no same-major updates"
  exit 0
fi

summary=$(jq -r '[.[] | select(.patch != null) | "\(.package)/\(.channel) \(.current) -> \(.patch)"] | join(", ")' "$report")
changes=$(jq -r '.[] | select(.patch != null) | "- `\(.package)` / `\(.channel)` (`\(.id)`): \(.current) → **\(.patch)**"' "$report")

# lock downloads the new artifacts and verifies them against the pinned key.
"${spkbuild[@]}" lock
make lint validate
changed=$(jq -r '[.[] | select(.patch != null) | .package] | unique | .[]' "$report")
if [ -z "$changed" ]; then
  echo "error: package.toml changed but the report lists no same-major update" >&2
  exit 1
fi
while IFS= read -r pkg; do
  "${spkbuild[@]}" build "$pkg" --out "$RUNNER_TEMP/dist"
done <<<"$changed"

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git switch -C "$branch"
git add packages
git commit -m "chore(upstream): update $summary"

# Same base and same content as the open bot branch: keep its head so reviews
# and approvals survive the daily run.
pr=$(gh pr list --head "$branch" --base "$base" --state open --json number --jq '.[0].number // empty')
if [ -n "$pr" ] && git fetch --quiet origin "refs/heads/$branch" &&
  [ "$(git rev-parse 'FETCH_HEAD^{tree}')" = "$(git rev-parse 'HEAD^{tree}')" ] &&
  [ "$(git rev-parse 'FETCH_HEAD~1')" = "$(git rev-parse 'HEAD~1')" ]; then
  echo "PR #$pr already proposes exactly this update"
  exit 0
fi
# The bot branch is owned by this workflow and rebuilt from master on every run.
git push --force origin "HEAD:refs/heads/$branch"

body=$(
  cat <<EOF
업스트림 같은 메이저 라인의 새 릴리스를 반영합니다.

$changes

이 실행에서 끝낸 확인 ($run_url):
- 새 산출물을 고정된 Forgejo 릴리스 키로 GPG 서명 검증하고 업스트림 \`.sha256\`과 교차 확인 (\`upstream.lock.json\`)
- \`make lint\`, \`make validate\`, 변경된 패키지 SPK 빌드

봇이 연 PR에는 다른 워크플로가 자동 실행되지 않습니다. 머지하면 Release 워크플로가 새 SPK를 GitHub Release로 발행합니다.
실제 DSM 장비 설치는 검증하지 않았습니다.
EOF
)

if [ -n "$pr" ]; then
  gh pr edit "$pr" --title "chore(upstream): update $summary" --body "$body"
  echo "updated PR #$pr"
else
  gh pr create --base "$base" --head "$branch" --title "chore(upstream): update $summary" --body "$body"
fi
