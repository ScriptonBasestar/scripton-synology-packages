# 릴리스와 업스트림 자동 업데이트

GitHub Actions 워크플로 3개가 빌드 확인, 릴리스 발행, 업스트림 추적을 맡는다.

| 워크플로 | 실행 시점 | 하는 일 |
| --- | --- | --- |
| `ci.yml` | PR, 수동 | `make lint` → `make validate` → 모든 패키지 빌드 |
| `release.yml` | `master` push, 수동 | 같은 검사 후, 아직 릴리스가 없는 채널마다 SPK를 빌드해 GitHub Release 발행 |
| `upstream-update.yml` | 매일 06:17 KST, 수동 | 업스트림 새 릴리스 감지 → 같은 메이저면 PR, 새 메이저면 이슈 |

## 릴리스 규칙

- 채널 하나 = 릴리스 하나. 태그는 `<패키지 ID>-v<SPK 버전>` (예: `scripton-forgejo-v17.0.2-1`, `scripton-forgejo-lts-v15.0.12-1`).
- 이미 발행된 태그는 다시 빌드하지 않는다. **패키징만 바꿨다면 `revision`을 올려야** 새 릴리스가 나온다.
- 릴리스 노트(`spkbuild release-notes`)에는 아키텍처 선택표, 업스트림 소스 링크(GPL 소스 제공), 서명 검증된 업스트림 바이너리 해시, SPK SHA-256이 들어간다.
- 업로드는 초안으로 먼저 하고 모든 파일이 올라간 뒤 공개한다. 중간에 실패해 남은 초안은 다음 실행이 지우고 다시 만든다.
- SPK는 해당 커밋 시각을 `SOURCE_DATE_EPOCH`로 쓰므로, 같은 커밋에서 `make build`하면 릴리스 파일과 바이트까지 같다.
- 어느 릴리스도 "Latest"로 표시하지 않는다. 패키지·채널이 여러 개라 하나만 최신으로 표시하면 오해를 부른다.

## 업스트림 자동 업데이트

채널의 `track`(`package.toml`)이 정책을 정한다.

| 상황 | `track = "latest"` (stable) | `track = "major"` (LTS) |
| --- | --- | --- |
| 같은 메이저의 새 릴리스 (핫픽스, 예: 17.0.2 → 17.0.3) | PR | PR |
| 더 높은 메이저 (예: 18.0.0) | 이슈 1회 (자동 반영 안 함) | 무시 |

PR은 `bot/upstream-update` 브랜치 하나로 모인다. 열린 PR이 있으면 갱신하고, 없으면 새로 만든다.
봇은 PR을 열기 전에 다음을 끝낸다.

1. `spkbuild update --apply` — 채널 `version` 변경, `revision = 1`, `changelog`의 버전 갱신
2. `spkbuild lock` — 새 산출물 다운로드, 고정된 릴리스 키로 GPG 서명 검증, 업스트림 `.sha256` 교차 확인
3. `make lint validate`, 변경된 패키지 빌드

`GITHUB_TOKEN`으로 연 PR에는 다른 워크플로가 자동으로 돌지 않는다. 그래서 위 검사를 봇 실행 안에서 하고, PR 본문에 그 실행 링크를 남긴다.
**PR을 머지하면** `release.yml`이 새 버전의 릴리스를 발행한다.

- 메이저 이슈는 메이저 라인(`18.x`)당 하나다. 닫혀 있어도 다시 만들지 않는다.
- 봇 브랜치는 `master`에서 다시 만들어 강제 push한다. 내용과 기준 커밋이 그대로면 push하지 않으므로, 다음 날 실행이 리뷰·승인을 지우지 않는다.
- 이 브랜치에 사람이 직접 커밋하면, 업스트림 변화가 생기는 다음 실행 때 사라진다.
- 브랜치 보호에서 `ci.yml`의 `check`를 필수 검사로 지정하면 봇 PR은 그 검사가 돌지 않아 머지할 수 없다. 이 경우 PR 페이지에서 Actions → CI → `Run workflow`를 봇 브랜치로 실행하거나, 필수 검사로 지정하지 않는다.

## 저장소 설정 (최초 1회)

- Settings → Actions → General → Workflow permissions → **Allow GitHub Actions to create and approve pull requests** 체크.
  꺼져 있으면 업데이트 PR 생성 단계가 실패한다.

## 수동 실행

```sh
uv run --frozen spkbuild update            # 새 릴리스 확인만 (네트워크)
uv run --frozen spkbuild update --apply    # 같은 메이저로 매니페스트 갱신 → 이어서 make lock
uv run --frozen spkbuild release-notes forgejo --channel stable --dist dist
```

Actions 탭에서 각 워크플로를 `Run workflow`로 바로 실행할 수도 있다.
