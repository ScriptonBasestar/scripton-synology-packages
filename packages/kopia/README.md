# Kopia 백업과 복원

Kopia는 파일과 디렉터리의 암호화된 증분 스냅샷을 만드는 명령줄 도구입니다.
패키지 센터에서 설치한 뒤 NAS의 대화형 터미널에서 실행합니다. 웹 화면, 수신 포트,
백그라운드 서비스와 자동 백업 일정은 없습니다. 두 아키텍처 모두 실제 NAS 설치 검증 전입니다.

## 설치와 권한

- 새 설치에는 빈 전용 공유 폴더를 선택합니다. 기본 이름은 `scripton-kopia`입니다.
  재설치 시 같은 공유 폴더를 선택하세요. 관리자와 패키지 계정만 접근할 수 있게 제한합니다.
- 원본 폴더에는 `scripton-kopia` 계정에 필요한 읽기와 디렉터리 탐색 권한만 부여합니다.
  백업 대상에 Kopia 공유 폴더나 그 상위 폴더를 포함하지 마세요. 실행 중인 DB는 일관된
  덤프나 정지 상태의 사본을 준비한 후 백업하세요.
- 설치 후 저장소와 복원 대상은 전용 공유 폴더의 `kopia/repository`와 `kopia/restore`에
  둡니다. `kopia/repository.config`는 접속 설정이며 `kopia/cache`는 캐시입니다.
  복원된 파일은 평문이므로 이 공유 폴더의 접근 권한을 유지하세요.

## 첫 백업

DSM 관리자 계정의 대화형 터미널에서 다음 명령으로 빈 저장소를 한 번만 초기화합니다.
암호를 두 번 입력한 뒤 별도로 보관하세요. 패키지 래퍼는 암호를 저장하지 않으며
매번 입력받습니다. 암호를 잃으면 백업을 복구할 수 없습니다.

```sh
sudo -u scripton-kopia /var/packages/scripton-kopia/target/bin/kopia repository create
```

기존 저장소가 있고 접속 설정만 없는 경우에는 `repository connect`를 사용하세요.
이미 접속 설정이 있다면 `repository status`로 확인합니다.
아래 명령은 백업할 원본의 절대 경로를 입력받습니다. 완료 메시지와 읽기 오류를 확인하세요.

```sh
printf '백업할 디렉터리의 절대 경로: '
IFS= read -r source_dir && sudo -u scripton-kopia /var/packages/scripton-kopia/target/bin/kopia snapshot create "$source_dir"
```

## 검증과 복원

`snapshot list`로 스냅샷의 날짜와 객체 ID를 확인합니다. `snapshot verify`는 모든 파일의
내용을 읽어서 검사하므로 저장소 크기에 따라 오래 걸릴 수 있습니다.

```sh
sudo -u scripton-kopia /var/packages/scripton-kopia/target/bin/kopia snapshot list
```

복원하려는 행에서 날짜 다음에 표시된 객체 ID를 입력합니다. 새 폴더 이름에는 영문,
숫자, 밑줄, 하이픈을 쓰고 하이픈으로 시작하지 마세요. 기존 이름은 거부합니다.

```sh
printf '스냅샷 객체 ID: '
IFS= read -r snapshot_id && printf '새 복원 폴더 이름: ' && IFS= read -r restore_name && sudo -u scripton-kopia /var/packages/scripton-kopia/target/bin/kopia snapshot restore "$snapshot_id" "$restore_name"
```

복원한 파일은 `kopia/restore` 아래의 새 경로에서 확인한 후 필요한 파일만 원본 위치로
옮기세요. 복원이 중단되면 부분 파일을 확인하고 다른 이름으로 재시도하세요.

## 저장소 보존

업그레이드나 제거 전에는 실행 중인 백업 및 복원을 모두 마치세요. 패키지 스크립트는
기존 설정과 저장소를 보존합니다. NAS 자체가 고장 나도 복구할 수 있도록 작업이
끝난 상태에서 `kopia/repository`의 일관된 사본을 다른 장치에도 보관하세요.
스토리지 경로를 옮기면 접속 설정의 경로가 달라질 수 있습니다. 기존 설정이 남아 있다면
원본과 저장소 사본을 모두 보존하고 새 공유 폴더가 패키지에 연결됐는지 확인하세요.
빈 저장소를 만드는 `create`는 사용하지 마세요.

```sh
sudo -u scripton-kopia /var/packages/scripton-kopia/target/bin/kopia repository reconnect
```

래퍼는 선택한 공유 폴더의 `kopia/repository`에 별도 설정으로 연결하고 상태를 조회합니다.
암호를 다시 요청할 수 있습니다. 표시된 경로와 저장소 정보가 일치할 때만 `YES`를 입력하세요.
연결 실패나 취소 시 기존 설정은 그대로 유지됩니다. 성공하면 출력된 경로에 이전 설정
`previous.config`가 남습니다. 실패·취소 때 남는 임시 설정도 관리자와 패키지 계정만
접근하도록 보호하세요. `snapshot list`로 이전 스냅샷을 확인하고 별도 폴더에 시험 복원하세요.

[업스트림 사용 안내](https://kopia.io/docs/getting-started/)
