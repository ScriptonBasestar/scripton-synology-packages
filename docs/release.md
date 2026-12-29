# 릴리스와 업스트림 자동 업데이트

GitHub Actions 워크플로 3개가 빌드 확인, 릴리스 발행, 업스트림 추적을 맡는다.

| 워크플로 | 실행 시점 | 하는 일 |
| --- | --- | --- |
| `ci.yml` | PR, 수동 | `make lint` → `make validate` → 모든 패키지 빌드 |
| `release.yml` | `master` push, 수동 | 같은 검사 후, 아직 릴리스가 없는 채널마다 SPK를 빌드해 GitHub Release 발행 → 패키지 센터 소스(Pages) 재배포 |
| `upstream-update.yml` | 매일 06:17 KST, 수동 | 업스트림 새 릴리스 감지 → 같은 메이저면 PR, 새 메이저면 이슈 |

## 릴리스 규칙

- 채널 하나 = 릴리스 하나. 태그는 `<패키지 ID>-v<SPK 버전>` (예: `scripton-forgejo-lts-v15.0.14-8`, `scripton-forgejo-stable-v17.0.4-8`).
- 이미 발행된 태그는 다시 빌드하지 않는다. **패키징만 바꿨다면 `revision`을 올려야** 새 릴리스가 나온다.
- 릴리스 본문에는 아키텍처 선택표, 실장비 미검증 아키텍처(`unverified_arches`), SPK SHA-256과 업스트림 자료의 파일명·SHA-256이 들어간다. 릴리스에 첨부한 `<태그>-provenance.md`를 내려받아 본문에 적힌 해시와 대조하면 아래 정보를 확인할 수 있다.
  - `release` 방식: 업스트림 파일·해시와 A 서명 또는 릴리스 증명, B 승인 해시 여부.
  - `apt` 방식: 아키텍처별 동봉 `.deb`의 버전·저장소·해시·서명 키, 동봉 라이선스 위치, 대응 소스 패키지 링크(GPL·LGPL 포함).
- 업로드는 초안으로 먼저 하고 모든 파일이 올라간 뒤 공개한다. 중간에 실패해 남은 초안은 다음 실행이 지우고 다시 만든다.
- SPK는 해당 커밋 시각을 `SOURCE_DATE_EPOCH`로 쓰므로, 같은 커밋에서 `make build`하면 릴리스 파일과 바이트까지 같다.
- GitHub의 **"Latest" 표시는 권장 버전이나 최신 버전을 뜻하지 않는다.** GitHub는 초안·프리릴리스가 아닌 릴리스 중
  [가장 최근 커밋에서 만든 것](https://docs.github.com/en/rest/releases/releases#get-the-latest-release)(발행 시각이 아니라
  커밋 시각)을 Latest로 정하므로, 이 표시는 패키지·채널 사이를 옮겨 다닌다. 받을 파일은 태그의 패키지 ID와 버전으로 고른다.
  - 발행 때 넘기는 `--latest=false`는 그 릴리스를 Latest로 강제 지정하지 않을 뿐, 표시를 없애지 못한다.
  - 표시를 없애려면 모든 릴리스를 프리릴리스로 바꿔야 한다. 정식 릴리스를 시험판으로 알리게 되므로 하지 않는다.

## 채널과 이전 파일 선택

릴리스 노트는 채널명과 전체 태그, 같은 ID의 과거 태그를 찾는 접두사, DSM 필수 패키지 ID를 표시한다. 필수 패키지가 없으면 해당 항목은 생략한다. 선택 연동은 제품별 설치 안내에서 확인한다.

예를 들어 Forgejo LTS의 이전 파일은 `scripton-forgejo-lts-v`로 시작하는 태그에서 찾는다. `scripton-forgejo-stable-v`는 별도 패키지다. GitHub Releases의 Pre-release 표시는 시험 배포 여부를 나타내며, LTS·Stable은 앱 채널을 구분한다. 실장비 검증 여부도 별도로 확인한다.

이전 파일로 복구할 때는 해당 릴리스의 SHA-256 및 아키텍처를 대조하고 제품별 복원 경로를 확인한다. 과거 릴리스를 현재 패키지 센터 목록에 자동으로 다시 올리지 않는다.

## 업스트림 자동 업데이트

채널의 `track`(`package.toml`)이 정책을 정한다.

| 상황 | `track = "latest"` (Forgejo stable) | `track = "major"` (Forgejo LTS, PostgreSQL) |
| --- | --- | --- |
| 같은 메이저의 새 릴리스 (핫픽스, 예: 17.0.2 → 17.0.3, 18.7 → 18.8) | PR | PR |
| 같은 버전에서 동봉 `.deb`가 바뀜 (`apt` 방식: 라이브러리, Debian revision) | PR (`revision` + 1) | PR (`revision` + 1) |
| 더 높은 메이저 (예: 18.0.0) | 이슈 1회 (자동 반영 안 함) | 무시 |

PostgreSQL 통합 SPK의 `stable` 채널의 `version`은 루트 런타임 18을 선택한다. DSM 버전과 태그에는 `package_version`과 `revision`을 사용한다. 신규 생성에는 `PG_NEW_MAJOR`(19)를 사용하고 각 인스턴스의 메이저는 런타임 선택 기록으로 관리한다. 새 메이저를 번들에 추가해도 신규 기본값은 자동으로 바뀌지 않는다. 업데이트 도구는 이미 동봉한 각 메이저의 새 마이너를 서명된 색인에서 확인하고, 기존 고정 버전을 보존하면서 카탈로그에 추가한다. 정확한 동봉 목록은 [PostgreSQL 매니페스트](../packages/postgresql/package.toml)의 `runtime_versions`에 있다.

NAS에서는 인스턴스별 정책이 적용된다. 최신 추적 인스턴스는 패키지가 제공하는 같은 메이저의 최신 마이너로 시작하고, 고정 인스턴스는 지정한 버전으로 시작한다. 예를 들어 19가 포함된 SPK를 설치해도 16 인스턴스는 16 계열을 유지한다. 16에서 19로 옮길 때는 관리자가 이관을 시작하고 검증 후 전환을 승인한다. [운영 가이드](postgresql.md#업그레이드)

[검증 B](package-manifest.md#배포물-검증과-dsm-지원)는 같은 메이저라도 `review_candidate`로만 보고한다.
새 파일별 승인을 받은 뒤 버전과 승인 해시를 함께 변경하고 잠금을 다시 생성한다.
패키지 센터 설명과 릴리스 안내는 DSM 지원 주체와 검증 등급을 구분한다.

감지 위치는 방식에 따라 다르다. `release`는 `releases_api`의 릴리스 목록, `apt`는 서명 검증한 저장소 색인이다.
`apt`의 새 버전은 `versioned` 패키지 전부가 모든 아키텍처에 올라온 뒤에 제안한다.
저장소는 최신판만 남기므로, 일부만 올라온 동안에는 현재 버전을 다시 고를 수 없는 아키텍처가 생긴다.
이때는 `waiting`으로 출력하고 실패하지 않으며(워크플로 실행 화면에 경고 표시), 그 채널의 동봉 패키지 변경 확인
(라이브러리 보안 갱신 포함)도 나머지가 올라올 때까지 미룬다. 경고만으로는 알림이 가지 않으므로, 여러 날 이어지면
PGDG 상태를 직접 확인한다. 어느 아키텍처에서든 현재 버전이 더 새 버전 없이 사라졌다면 오류다.
저장소가 lock보다 낮은 버전을 제공하면 감지가 오류로 멈춘다.

PR은 `bot/upstream-update` 브랜치 하나로 모인다. 열린 PR이 있으면 갱신하고, 없으면 새로 만든다.
봇은 PR을 열기 전에 다음을 끝낸다.

1. `spkbuild update --apply` — 새 릴리스는 채널 `version` 변경, 독립 `package_version`이 있으면 `revision` 증가, 없으면 `revision = 1`, `changelog`의 버전 갱신.
   동봉 패키지만 바뀌면 `revision` + 1, `changelog`에 바뀐 패키지 이름
2. `spkbuild lock` — 새 산출물을 내려받아 고정 키로 검증 ([package-manifest.md](package-manifest.md#검증과-upstreamlockjson-schema-2)).
   동봉 패키지가 바뀐 패키지는 먼저 `lock <name> --refresh`로 다시 고른다
3. `make lint validate`, 변경된 패키지 빌드

`GITHUB_TOKEN`으로 연 PR에는 다른 워크플로가 자동으로 돌지 않는다. 그래서 위 검사를 봇 실행 안에서 하고, PR 본문에 그 실행 링크를 남긴다.
**PR을 머지하면** `release.yml`이 새 버전의 릴리스를 발행한다.

- 메이저 이슈는 메이저 라인(`18.x`)당 하나다. 닫혀 있어도 다시 만들지 않는다.
- 봇 브랜치는 `master`에서 다시 만들어 강제 push한다. 내용과 기준 커밋이 그대로면 push하지 않으므로, 다음 날 실행이 리뷰·승인을 지우지 않는다.
- 이 브랜치에 사람이 직접 커밋하면, 업스트림 변화가 생기는 다음 실행 때 사라진다.
- 브랜치 보호에서 `ci.yml`의 `check`를 필수 검사로 지정하면 봇 PR은 그 검사가 돌지 않아 머지할 수 없다. 이 경우 PR 페이지에서 Actions → CI → `Run workflow`를 봇 브랜치로 실행하거나, 필수 검사로 지정하지 않는다.

## 패키지 센터 소스 (GitHub Pages)

`release.yml`의 `package-source` 작업이 릴리스 발행 뒤 정적 패키지 소스를 다시 배포한다.
안내 페이지는 별도 `pages-site` 브랜치의 루트 `index.html`에서 가져온다. 이 브랜치를 수정한 뒤에는
다음 `master` 릴리스에서 반영되며, 즉시 반영하려면 `master`를 대상으로 `Release`를 수동 실행한다.

| 경로 | 내용 |
| --- | --- |
| `https://synology.scripton.cloud/x86_64/index.json` | `x86_64` NAS용 색인 `{"packages": [...]}` |
| `https://synology.scripton.cloud/aarch64/index.json` | `aarch64` NAS용 색인 |
| `/icons/<패키지 ID>-64.png`, `-256.png` | 패키지 센터 썸네일 (릴리스 SPK의 아이콘) |
| `/` | 등록 방법 안내 페이지 (`pages-site` 브랜치의 `index.html`) |

- 색인 항목 형식은 SynoCommunity spkrepo가 내려주는 형식을 따른다(`spkbuild catalog`, `src/spkbuild/catalog.py`).
- 정적 호스팅은 DSM이 요청에 담아 보내는 아키텍처로 걸러 줄 수 없어서 아키텍처마다 색인을 따로 둔다.
- SPK 파일은 GitHub Release에서 받는다. 색인의 `md5`·`size`·설명·의존성·아이콘은 **발행된 릴리스 파일을 내려받아** 그 바이트와 `INFO`에서 얻는다.
  다시 빌드하면 HEAD 커밋 시각이 달라 바이트가 바뀌고, HEAD 매니페스트에는 아직 릴리스되지 않은 변경이 있을 수 있기 때문이다.
- 색인에는 각 채널의 현재 `spk_version` 릴리스만 들어간다. 릴리스가 없으면 작업이 실패한다.
- 모든 패키지에 라이선스와 설치 마법사가 있으므로 빠른 설치(`qinst`)는 끈다.

미검증(테스트 미실행): DSM이 소스 색인을 GET으로 요청하는지(GitHub Pages는 GET만 응답),
GitHub Release 다운로드의 리다이렉트를 따라가는지, `install_dep_packages` 자동 설치가 이 소스에서 동작하는지.
첫 NAS 등록이 이 검증이다. POST로 요청한다면 앞단에 Worker 같은 동적 응답이 필요하다.

## 저장소 설정 (최초 1회)

- Settings → Actions → General → Workflow permissions → **Allow GitHub Actions to create and approve pull requests** 체크.
  꺼져 있으면 업데이트 PR 생성 단계가 실패한다.
- Settings → Pages → Build and deployment → Source를 **GitHub Actions**로 바꾼다.
  꺼져 있으면 `package-source` 작업이 실패한다(릴리스 발행은 그 앞 작업이라 영향이 없다).
- DNS에 `CNAME synology.scripton.cloud → scriptonbasestar.github.io`를 추가하고,
  Settings → Pages → Custom domain에 `synology.scripton.cloud`를 입력한 뒤 **Enforce HTTPS**를 켠다.
  Actions로 배포할 때는 `CNAME` 파일을 쓰지 않으므로 이 설정이 정본이다. 바꾸면 `release.yml`의 `SITE_URL`도 같이 바꾼다.

## 수동 실행

```sh
uv run --frozen spkbuild update            # 새 릴리스·동봉 패키지 변경 확인만 (네트워크)
uv run --frozen spkbuild update --apply    # 매니페스트 갱신 → 이어서 make lock (동봉 패키지 변경은 REFRESH=1)
uv run --frozen spkbuild release-notes forgejo --channel stable --dist dist
```

Actions 탭에서 각 워크플로를 `Run workflow`로 바로 실행할 수도 있다.

`spkbuild release-notes`는 기본적으로 업스트림 표까지 표준 출력에 쓴다. 발행 워크플로의
`--split-provenance` 옵션은 `--dist`에 새 `<태그>-provenance.md`를 만들고 본문만 표준 출력에 쓴다.
같은 이름의 파일이 있으면 생성을 중단한다. 워크플로는 본문 파일을 `gh release create --notes-file`로
전달하고 SPK와 업스트림 자료를 함께 첨부한다.
