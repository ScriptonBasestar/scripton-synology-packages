# DSM 설치·업데이트·제거 마법사 구현

[설계 가이드](package-manager-ui.md)에 정한 관리 대상에 대해, 각 입력의 필드 키·기본값·검증 주체·소비 스크립트·저장 위치를 먼저 적는다. 예를 들어 Forgejo의 wizard_share_name은 DSM 공유 폴더 자원에 전달되고, wizard_default_backup은 설치 시 백업 위치 설정으로 저장된다. [공유 폴더 자원](../packages/forgejo/src/conf/resource) · [설치 스크립트](../packages/forgejo/src/scripts/postinst)

## 진입점별 입력

| 진입점 | 정의할 동작 |
|---|---|
| 새 설치 | 실행 파일을 둘 패키지 볼륨과 데이터 공유 폴더의 차이를 설명한다. 초기 계정, 예약 이름, 포트와 충돌을 입력 단계에서 안내하고 서버에서 최종 검증한다. |
| 기존 설치 재사용 | 기존 설정을 판별할 기준과 유지할 계정·포트·데이터를 표시한다. 새 설치용 기본값으로 기존 구성을 덮어쓰지 않는다. |
| 업데이트 | 현재 경로와 포트를 표시한다. 저장된 백업 경로, 저장값이 없을 때의 기본값, 이번 선택이 즉시 백업을 수행하는지 설명한다. [업데이트 단계 생성기](../packages/forgejo/src/wizard/upgrade_uifile.sh) |
| 제거 | 데이터 보관·백업 후 삭제·삭제 중 지원하는 동작과 보존 범위를 설명한다. 삭제 대상을 확인하고 백업 후 삭제는 사본을 검증한 뒤 진행한다. [제거 단계 생성기](../packages/forgejo/src/wizard/uninstall_uifile.sh) |

최소 지원 DSM 빌드를 정하고 기본 필드와 사용자 지정 단계를 같은 필드 키에 연결한다. Forgejo는 DSM 빌드 72806 이상에서 사용자 지정 백업 탐색을 제공하고 이전 지원 빌드에는 공유 폴더 선택과 경로 입력을 제공한다. 설치·업데이트 각각에서 제출한 값이 해당 스크립트에 도달하고 저장되는지 확인한다. [설치 단계 생성기](../packages/forgejo/src/wizard/install_uifile.sh) · [Synology 마법사 문서](https://help.synology.com/developer-guide/synology_package/wizard/WIZARD_UIFILES_v2.html)

## 폴더 선택과 작은 창

- 공유 폴더 이름, File Station의 탐색 경로, 실제 저장 경로를 구분한다. 예를 들어 화면의 `/backups/team`이 가리키는 위치는 `/volume2/backups/team`일 수 있다. 실제 경로를 선택 결과에 표시하고, 직접 입력에는 볼륨 번호를 포함한 예시를 제공한다.
- 선택지 바로 아래에 입력란이나 탐색 목록을 표시한다. 빈 폴더와 조회 실패를 구별하고 실패 시 재시도 또는 직접 입력을 제공한다. 최종 경로와 패키지 계정의 쓰기 권한은 서버에서 확인한다.
- 작은 DSM 창에서 공유 폴더 나열 → 하위 이동 → 현재 폴더 선택과 절대 경로 직접 입력을 각각 끝까지 수행한다. **뒤로·다음** 버튼이 보이는 상태에서 마지막 필드까지 스크롤할 수 있어야 한다. 창을 줄였다 다시 키운 뒤에도 확인한다. [Forgejo 백업 단계](../packages/forgejo/src/wizard/backup_browser.js)

## 내부 백업의 보존 경계

데이터 공유 폴더 안에 백업을 허용한다면 보존할 하위 경로를 하나 정해 백업과 삭제 양쪽에서 제외한다. 두 번째 백업에 첫 번째 백업 파일이 들어가지 않는지 확인한다. 폐기 가능한 데이터로 제거·재설치를 진행해 보존한 백업이 남고 다시 읽히는지도 별도로 확인한다. [Forgejo 백업·제거 구현](../packages/forgejo/src/payload/lib/lifecycle_backup.py)
