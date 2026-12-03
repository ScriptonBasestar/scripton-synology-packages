# DSM 패키지 관리 화면 설계 가이드

새 제품을 맡으면 먼저 **무엇을 관리하며, 사용자가 무엇을 보면 작업이 끝났다고 판단하는가?**를 정한다. 아래 표를 제품의 작업 명세에 채우고 해당 화면의 구현 가이드를 읽는다.

- DSM 메뉴에서 여는 화면, 서비스 제어, 인증·변경 요청은 [설치 후 매니저](package-manager-screen.md)를 따른다.
- 패키지 센터의 설치·업데이트·제거 단계와 스크립트 입력은 [DSM 마법사](package-wizard.md)를 따른다.

## 기술 스택

| 영역 | 이 저장소의 기본 선택 | 책임과 참조 구현 |
|---|---|---|
| DSM 진입점 | DSM 앱 설정과 정적 HTML | 서비스 열기와 관리자 메뉴의 URL·접근 대상을 정의한다. [앱 설정](../packages/forgejo/src/payload/app/config) |
| 매니저 표현 | 공통 HTML 템플릿과 SPK에 포함한 Tabler 1.8.0 | 페이지 헤더·인스턴스 카드·푸터와 로컬 CSS를 빌드할 때 각 SPK에 포함한다. [페이지 템플릿](../shared/manager-ui/manager.html) · [카드](../shared/manager-ui/instance-card.html) |
| 매니저 상호작용 | 프레임워크 없는 JavaScript와 같은 출처의 fetch | 폼 제출, 진행 표시, 결과 반영, 펼침 상태 복원을 담당한다. [클라이언트](../packages/forgejo/src/payload/app/manager.js) |
| 관리자 백엔드 | DSM 내장 Python 3 CGI와 표준 라이브러리 | 권한·입력 검증, 상태 조회, 설정 변경, HTML 렌더링을 담당한다. [CGI](../packages/forgejo/src/payload/app/manager.cgi) |
| 서비스 제어 | 패키지 계정으로 실행하는 제품별 명령 | 시작·중지·상태 조회의 종료값과 준비 완료 조건을 정의한다. [Forgejo 제어 스크립트](../packages/forgejo/src/scripts/instancectl) |
| DSM 마법사 | 기본 JSON 필드, 지원 빌드에서 DSM의 Vue 사용자 지정 단계 | 선택값을 패키지 수명 주기 스크립트에 전달한다. [설치 단계 생성기](../packages/forgejo/src/wizard/install_uifile.sh) |

## 공통 템플릿으로 새 화면 만들기

1. 패키지의 `src/payload/app/manager-body.html`에 알림, 목록 컨테이너, 추가 폼 등 제품 본문을 작성한다. 빌더가 채널 이름·아이콘·버전·푸터를 채운 `app/manager.html`을 생성한다. 푸터의 사용 가이드는 저장소의 `docs/<패키지명>.md`를 가리킨다.
2. 인스턴스는 공통 카드에 이름, 상태, 주소, 동작, 상세 항목을 넣는다. 브라우저에서 그리는 화면은 `#instance-card-template`를 복제해 사용자 값을 `textContent`로 넣는다. CGI에서 그리는 화면은 패키지에 포함된 `app/instance-card.html`에 HTML 이스케이프한 값을 대입한다. [PostgreSQL 예시](../packages/postgresql/src/payload/app/manager.js) · [Forgejo 예시](../packages/forgejo/src/payload/app/manager.cgi)
3. 상세 항목은 `[data-slot=sections]` 바로 아래에 `details`와 고유한 제목의 `summary`로 둔다. 카드의 펼치기·접기는 공통 스크립트가 처리한다. 목록 전체 버튼은 `data-expand-all="open"` 또는 `"close"`를 쓴다. 목록을 교체할 때 `ManagerCards.capture(container)`와 `restore(container, saved)`로 열린 항목을 복원한다.
4. 폼은 Tabler의 `form-control`, `form-select`, `btn`을 사용한다. 제품 고유의 보완 스타일은 해당 화면 범위의 `manager.css`에 둔다. 변경한 공통 파일이 들어가는 채널은 각각 패키징 리비전을 올리고 빌드한다. 각 SPK에는 Tabler와 라이선스가 동봉된다.

## 제품별 화면 정의 양식

새 제품의 기능에 해당하는 행을 채운다. 제품 고유의 포트 번호, CLI 명령과 복구 절차는 제품 문서에 둔다.

| 정의할 항목 | 새 제품에서 채울 값 | Forgejo 예시 |
|---|---|---|
| 관리 단위 | 대상 이름, 안정적인 식별자, 단일 또는 복수 | 목록·폼·제어 명령이 같은 인스턴스 이름을 사용 |
| 목록 한 줄 | 식별 정보, 상태, 주소, 즉시 실행 동작 | 이름 → 상태 → HTTP·SSH 포트 → 접속 주소 → 시작·중지 |
| 설정 위치 | 대상별 설정과 화면 전체 동작 | 인스턴스 아래에 도메인·프록시·계정·포트, 목록에는 추가·전체 펼치기 |
| 상태와 작업 | 상태별 허용 버튼, 상태 조회 실패 시 동작 | 실행 중에는 중지, 중지 상태에는 시작, 상태 불명 시 두 버튼 잠금 |
| 작업 피드백 | 진행 문구, 완료 판정에 쓰는 조회, 실패 시 복구 동작 | 대상 이름과 진행 표시 → 상태 재조회 → 배지·버튼·결과 알림 갱신 |
| 위험한 변경 | 미리보기 항목, 적용 전 재검사, 복원 대상 | 수신 포트와 공개 주소를 검토하고 충돌을 재검사한 뒤 설정·실행 상태 보존 |
| 사용자 관점의 완료 | 조작별로 관찰할 결과 | 생성 후 목록을 다시 열면 중지 상태로 남음. 시작 후 실행 배지가 갱신되고 서비스가 응답함 |

## 검증 결과 기록

정적 검사, SPK 빌드, DSM 실기기 결과를 각각 기록한다. 실기기 기록에는 SPK 버전·아키텍처·DSM 빌드·접속 방식·마지막으로 관찰한 동작을 넣는다. 운영자가 재현할 증상과 복구 절차는 제품 트러블슈팅에, 구현 판단과 미확인 사항은 날짜가 있는 데브로그에 둔다. [Forgejo 트러블슈팅](forgejo.md#트러블슈팅) · [데브로그](devlog-forgejo.md)
