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
