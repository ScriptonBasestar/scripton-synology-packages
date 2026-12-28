# SPK 빌드와 기여

NAS에 패키지를 설치하려면 [설치 가이드](../README.md)를 참고하세요.
소스에서 SPK를 만들 때는 저장소 루트에서 작업합니다.

요구 사항: [uv](https://docs.astral.sh/uv/), `gpg`(lock 시 서명 검증), `shellcheck`(lint).

```sh
make lint                               # ruff + shellcheck
make validate                           # 매니페스트·템플릿·lock 정합성 검사 (네트워크 없음)
make build PKG=forgejo                  # 모든 채널·아키텍처 SPK → dist/
make build PKG=forgejo CHANNEL=lts ARCH=aarch64
make build PKG=postgresql
make build PKG=valkey
```

업스트림 버전이나 동봉 패키지를 변경할 때는 다음 절차로 잠금 파일을 갱신합니다. 잠금 파일을 직접 편집하지 마세요.

```sh
make lock PKG=forgejo                   # 버전 변경 후: 업스트림 다운로드·서명 검증·해시 고정
make lock PKG=postgresql REFRESH=1      # apt 방식: 동봉 패키지를 최신으로 다시 선택
```

## 구현 자료

- [빌드 구조와 검증](architecture.md) · [패키지 매니페스트와 소스 트리](package-manifest.md)
- [관리 화면 설계](package-manager-ui.md) · [설치 마법사](package-wizard.md) · [관리 화면 구현](package-manager-screen.md)
- [릴리스와 업스트림 갱신](release.md)

변경한 패키지는 해당 채널과 아키텍처로 다시 빌드하세요. 정적 검사와 실제 DSM에서 확인한 결과는 구분해서 기록하세요.

## 공개 전 점검

커밋할 파일을 스테이징하고 `make public-check`로 Git 인덱스를 검사한다. CI도 체크아웃한 스냅샷에 같은 검사를 실행한다. 공개 범위를 바꾸기 전에는 브랜치와 태그를 모두 가져온 전체 복제본에서 `make public-history`로 로컬 참조가 가리키는 커밋과 파일을 확인한다. 얕은 복제본에서는 이력 검사를 중단한다.

검사는 개인 홈 경로, 내부 URL 일부, 인증 정보가 포함된 URL, 알려진 토큰 형식, 개인 키 헤더와 민감한 파일명을 찾는다. 출력에는 일치한 값 대신 객체 ID와 검사 종류를 표시한다. 해당 객체를 비공개로 검토하고 실제 자격 증명이면 공개를 중단하고 교체한다. 현재 파일에서 지워도 과거 커밋에는 남을 수 있다.

검사 대상 밖인 미추적 파일, 원격에만 있는 참조, 압축 파일 내부, 릴리스 첨부물, 로그와 화면 캡처도 따로 확인한다. 사용자 예시에는 가상 주소와 임의의 값을 사용한다. 오류 제보에는 설정 원문 대신 재현 절차와 민감한 값을 지운 증상만 포함한다.
