#!/usr/bin/env bash
# Scheduled upstream check (.github/workflows/upstream-update.yml).
# - Same-major releases (hotfixes) and changed bundled apt packages: bump the
#   manifest, verify and lock the new artifacts, lint/validate/build, then open or
#   refresh one pull request.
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
\`packages/$pkg/package.toml\`의 업스트림 버전을 변경하세요. 독립 패키지 버전을 쓰면 개정 번호를 올리고, 그 외에는 개정 번호를 1로 되돌리세요. 이후 \`make lock PKG=$pkg\`을 실행하세요.

감지한 실행: $run_url
EOF
  )"
done <<<"$majors"

# A waiting channel changes nothing and does not fail the run, so show it on the
# run page: its bundled packages stay unchecked until every arch has caught up.
jq -r '.[] | select((.pending | length) > 0) | "::warning::\(.package)/\(.channel) waiting for a partly published release: \(.pending | join(", "))"' "$report"

if git diff --quiet -- packages; then
  echo "no updates to apply"
  exit 0
fi

# A report row changes the manifest through a new release (.patch) or through
# changed bundled packages of the same release (.drift, apt upstreams only).
applied='select(.patch != null or (.drift | length) > 0 or (.runtime_patches | length) > 0)'
summary=$(jq -r "[.[] | $applied"' | "\(.package)/\(.channel) " + (if .patch then "\(.current) -> \(.patch)" else "rebuild" end)] | join(", ")' "$report")
changes=$(jq -r "[.[] | $applied"'] | .[] | "- `\(.package)` / `\(.channel)` (`\(.id)`): " + (if .patch then "\(.current) → **\(.patch)**" else "번들 패키지 갱신\n" + ([.drift[] | "  - \(.arch) `\(.package)` \(.locked) → \(.offered)"] | join("\n")) end) + (if (.runtime_patches | length) > 0 then "\n  - 새 런타임 " + (.runtime_patches | join(", ")) else "" end)' "$report")

# lock keeps existing pins, so packages with drift have to be resolved again.
drifted=$(jq -r '[.[] | select((.drift | length) > 0) | .package] | unique | .[]' "$report")
while IFS= read -r pkg; do
  [ -n "$pkg" ] || continue
  "${spkbuild[@]}" lock "$pkg" --refresh
done <<<"$drifted"
# lock downloads the new artifacts and verifies them against the pinned keys.
"${spkbuild[@]}" lock
make lint validate
changed=$(jq -r "[.[] | $applied | .package] | unique | .[]" "$report")
if [ -z "$changed" ]; then
  echo "error: package.toml changed but the report lists no update to apply" >&2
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
업스트림 같은 메이저 라인의 새 릴리스와 번들 패키지 갱신을 반영합니다.

$changes

이 실행에서 끝낸 확인 ($run_url):
- 새 산출물을 \`package.toml\`에 고정한 서명 키로 검증 (\`upstream.lock.json\`)
  - 릴리스 방식: 산출물의 GPG 서명과 업스트림 \`.sha256\` 교차 확인
  - apt 방식: 서명된 저장소 \`Release\`에서 패키지 SHA-256까지 이어지는 해시 확인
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
