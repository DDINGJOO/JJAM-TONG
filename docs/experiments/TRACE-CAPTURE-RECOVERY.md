# 중단된 로컬 Trace 수집을 복구하고 재시작으로 확인하기

관련 이슈: [수집 복구 #183](https://github.com/DDINGJOO/JJAM-TONG/issues/183),
[미처리 구간 분할 #184](https://github.com/DDINGJOO/JJAM-TONG/issues/184),
[로컬 보관과 수집기 감독 #185](https://github.com/DDINGJOO/JJAM-TONG/issues/185),
[과거 Trace 무결성 #189](https://github.com/DDINGJOO/JJAM-TONG/issues/189),
[로컬 MSA 통합 #178](https://github.com/DDINGJOO/JJAM-TONG/issues/178).

## 발견한 문제와 복구 기준

2026년 11월 24일 점검에서 합성 커뮤니티 MSA와 분석 화면은 실행 중이었지만 Trace 수집기는
종료된 상태였다. 마지막 저장 시각은 11월 22일 02:27 UTC였다. 수집 파일 하나가 기존 입력
상한인 128 MiB에 도달하면서 중단됐다. 빌드 연결의 `LINKED`는 소스·빌드 식별의 일치를
뜻하며, 수집기의 생존이나 최근 요청의 저장을 보장하지 않는다.

복구는 이미 저장한 원시 파일을 지우거나 잘라내지 않는 것을 기준으로 삼았다. 기존 세 파일은
DB의 확인된 오프셋이 파일 끝과 일치하는지 먼저 검사했다. 이후 새 세그먼트로 이어 쓰고,
복구 전후의 파일 크기와 SHA-256 해시가 같은지 확인했다. 중단 기간의 로그를 모두 복원했다는
판정은 하지 않았다.

## 수집 경로와 저장 상태

`experiments/community_capture.py`는 명시적으로 구성한 로컬 Docker 앱의 `logging-otlp`
출력을 읽는 어댑터다. 직접 OTLP 네트워크 수신기는 아니다. 원시 파일을 기존 Trace 입력
어댑터에 전달하고 PostgreSQL에 저장한다. 원시 파일과 상태 파일은 `fsync`로 디스크 기록을
요청한 뒤 Docker 읽기 커서를 확정한다. 같은 출력 디렉터리에서 수집기를 중복 실행하면
파일 잠금으로 거부한다.

모듈마다 컨테이너 식별자, Docker 읽기 시각, 세그먼트와 확인 상태, 재수집 중복 제거용 해시,
입력의 부분 상태를 저장한다. 컨테이너 변경이나 첫 시작에서는 최근 120초의 로그만 읽으며,
이전 범위는 `UNVERIFIED`로 남긴다. 저장 도중 종료된 경우에는 등록한 세그먼트의 보류 상태를
읽어 복구한다. 이미 확인한 보관 파일을 다음 poll에서 다시 여는 회귀도 시험했다.

| 경계 | 현재 상한·동작 |
| --- | --- |
| Docker 읽기 | 한 번에 가장 이른 최대 1시간 구간, stdout·stderr 합계 32 MiB·20초. 출력 상한을 넘으면 같은 시작점에서 구간을 절반으로 줄인다. 최대 8회·총 45초이며, 초과한 구간의 커서를 전진시키지 않는다. |
| 세그먼트 | 활성 파일 128 MiB, 모듈별 보관 기본 512 MiB. 호출자가 `--retained-bytes`로 1바이트~8 GiB의 유한 예산을 명시할 수 있다. 예산을 늘려도 자동 삭제·덮어쓰기·보관 완료 판정은 하지 않는다. |
| 입력 메시지 | 한 메시지 1 MiB·800 spans. 이를 넘는 입력은 누락 가능 범위로 남긴다. |
| 예전 미처리 파일 | 최대 800 spans·10 MiB의 완전 레코드 앞부분만 저장하고, 저장한 바이트까지 커서를 확정한다. 남은 범위는 다음 반복에서 처리하며 원시 파일은 보존한다. 한 레코드의 상한 초과는 커서를 넘기지 않는 실패다. |
| 재시도 | 모듈별 실패를 기록하며 다음 반복에서도 다른 모듈을 처리한다. 반복 간 대기는 최대 60초다. |

#183에서는 소유한 수집 프로세스를 종료한 뒤 직접 실행했다. 분할 재생은 #184에서, 별도의
로컬 감독 프로세스와 보관 정책은 #185에서 검증한다.

## 로컬 감독과 재생 검증

[#185](https://github.com/DDINGJOO/JJAM-TONG/issues/185)의 독립 검토에서는 재시작 전에 보류한 줄만
메모리에 고정해 적재하는 경로를 확인했다. 재생 중 새로 덧붙인 13번 줄을 같은 길이의 99번 줄로
바꾸자, 이전 수집기는 바뀐 줄을 적재하고 Docker와 저장소의 읽기 위치를 모두 옮겼다. 보류한 12번
줄을 적재할 바이트로 준비한 직후 원시 파일을 바꿨을 때는 Docker 읽기 위치와 체크포인트가 남았지만
저장소의 읽기 위치는 12번 줄 끝까지 옮겨 갔다.

이제 재생 요청 전에 기존 보류분을 읽어 두고, 응답이 오면 전체 응답의 해시와 보류 줄의 순서를
대조한다. 재생 중 새로 덧붙이는 줄도 같은 검증에 포함한다. 창 하나에서 보류할 원시 파일 분량은
32 MiB와 마지막 줄바꿈 1바이트까지다. 적재 직전에 원시 파일의 식별자, 크기, 변경 시각과 실제
바이트를 다시 확인한다. `TraceIngest`에는 원래 파일의 경로와 읽기 위치를 유지하면서 검증한
바이트를 전달한다. 경로만 받는 저장소도 같은 사전 검사를 거친 뒤 기존 방식으로 파일을 읽으므로,
수집 중 다른 프로그램이 원시 파일에 쓰지 않도록 소유자가 관리해야 한다. 보류한 줄이 있는 동안
컨테이너가 바뀌면 원래 컨테이너에서 같은 시간 구간을 확인해야 재개할 수 있다.

적재 전에 재생을 거부하면 로컬 `capture-state.json`의 `lastReason`에서 원인을 확인한다.

| 실패 코드 | 판단 근거 |
| --- | --- |
| `CAPTURE_REPLAY_UNVERIFIED` | 보류 파일의 식별자·바이트·크기나 재생 체크포인트를 검증할 수 없다. |
| `CAPTURE_REPLAY_INPUT_MISSING` | Docker 응답에서 보류 줄이 빠졌거나 순서가 일치하지 않는다. |
| `CAPTURE_REPLAY_INPUT_CHANGED` | 보류 줄은 순서대로 찾았으나 Docker 응답 전체의 해시가 달라졌다. |
| `CAPTURE_SEGMENT_CHANGED` | 세그먼트의 파일 식별자나 바이트가 저장 전에 기록한 근거와 다르다. |
| `CAPTURE_SEGMENT_PROOF_MISSING` | 이미 적재한 범위를 뒷받침할 저장 전 근거가 없거나 새 바이트의 출처를 확인할 수 없다. |
| `CAPTURE_SEGMENT_PROOF_LIMIT` | 파일이 무결성 대조 상한인 8 GiB를 넘었다. |

이미 적재한 배치의 저장소 읽기 위치는 유지하고 Docker 읽기 위치는 재생 창을 모두 확인할 때까지
보류한다. 적재 중 뒤늦게 파일이 바뀌어도 재생 체크포인트와 과거 `PARTIAL` 상태는 남으며, 이미
적재한 검증 바이트는 저장소에 남는다. Docker 읽기 위치와 저장소 읽기 위치는 각각 확정된다.

저장소 읽기 위치가 파일 끝에 있으면 해당 파일의 어느 바이트 위치까지 처리했는지 알 수 있다.
그 뒤 같은 파일에서 길이가 같은 줄로 바꾸면 읽기 위치와 파일 크기는 그대로다. 실제로 마지막
배치가 확정된 직후 수집기를 종료하고 기존 파일의 마지막 줄과 활성 파일의 앞부분을 각각 바꾸자,
독립 검토에서 변경된 파일이 확인 상태로 바뀌는 결함을 발견했다.

수집기는 저장소에 배치를 넘기기 전에 파일 식별자, 바이트 수, 파일 전체의 SHA-256 해시를
`capture-state.json`에 저장한다. 새 줄을 붙인 뒤에는 앞부분을 기존 해시와 대조한 후 늘어난
범위의 해시를 기록한다. 확인이 필요한 파일은 최대 8 GiB까지 1 MiB씩 읽는다. 재시작 때는
확정한 읽기 위치, 저장 전 해시, 열려 있는 Docker 재생 구간의 원래 응답을 함께 확인한다.
모두 일치하면 이미 적재한 배치를 다시 쓰지 않고 보류 표시를 지운다. 저장 전 해시가 없는
이전 체크포인트와 바뀐 파일은 확인을 거부하고 읽기 위치를 보존한다. 원래 바이트를 같은
파일에 복구할 수 있으면 다시 대조하고, 근거를 확보할 수 없으면 기존 기록을 보존한 채
별도 출력 디렉터리와 새 수집 출처 ID를 사용한다.

읽기 위치와 함께 확정된 부분 수집 사유도 복구한다. 같은 출처와 파일에서 확인한 사유를 기존
부분 수집 사유와 합쳐 `capture-state.json`의 `partialReasons`에 남긴다. 공개 상태 조회는 `lastStatus`를
`PARTIAL`로 표시하고 `COLLECTION_INPUT_PARTIAL`을 반환한다. 이후 새 입력이 없어도 이 상태를
유지한다. 사유 목록을 확인할 수 없으면 `SEGMENT_NOT_CONFIRMED`로 중단하고 Docker 읽기 위치를
보존한다.

Docker 소켓 주소를 유지한 채 Engine ID(서버 식별자)를 바꾼 경우도 시험했다. 수집기는 소켓 주소,
Engine ID, 해석된 Compose 설정을 같은 출처로 확인한다. 감독기는 기동 전에 확인하고 실행 중인
수집기는 로그를 읽기 전후에 다시 확인한다. ID가 다르면 `CAPTURE_CONFIGURATION_CHANGED`, 확인할 수
없으면 `CAPTURE_CONFIGURATION_UNAVAILABLE`로 실패한다. 예전 체크포인트에 Engine ID 근거가 없으면
`CAPTURE_CONFIGURATION_UNVERIFIED`로 재사용을 거부한다. 이 확인은 로컬 Docker가 보고한 ID에 의존한다.

| 상태 | 로컬에서 확인할 항목과 복구 방법 |
| --- | --- |
| `NEAR_LIMIT` 또는 `AT_LIMIT` | 남은 보관 예산이 0보다 크고 32 MiB 이하이면 `NEAR_LIMIT`, 0이면 `AT_LIMIT`다. `RAW_RETENTION_LIMIT`는 다음 쓰기가 실제로 거부됐다는 뜻이다. 데이터 소유자가 디스크 여유를 확인해 `--retained-bytes`를 조정할 수 있다. |
| 적재 전 재생 거부 | `capture-state.json`과 원시 파일을 보존한다. 보관 상한을 해결하고 원래 파일의 보류 바이트와 시간 구간을 확인한 뒤 재시도한다. 원래 파일 식별자나 출처를 확인할 수 없거나 새 엔진을 사용해야 하면 별도 출력 디렉터리와 새 수집 출처 ID를 사용한다. |
| 수집기 종료 또는 상태 갱신 중단 | `capture-supervisor.json`에서 프로세스 기동과 재시도 결과를 확인한다. `GET /api/service/collection-status`에서 마지막 갱신 시각, 마지막 수집 결과, 확인한 Docker 읽기 위치와 `PARTIAL` 여부를 확인한다. |

보관 공간을 비워야 한다면 데이터 소유자가 확인된 세그먼트를 별도 보관 디렉터리에 복사한다.
아카이브 함수는 소유자가 승인한 해시와 배치 저장 전에 기록한 해시가 같은지 확인한 뒤, 원본과
사본의 바이트를 각각 대조한다. 바뀐 파일에서 다시 계산한 해시를 넘겨도 복사가 거부된다.
보류 상태이거나 이전 체크포인트에 저장 전 해시가 없으면 `SEGMENT_NOT_CONFIRMED`가 반환된다.
사본을 확인한 뒤 데이터 소유자가 쓰기가 끝난 파일의 정리 여부를 결정한다. 활성 파일과 보류
구간에서 참조하는 파일은 보존한다. 수집기와 감독기는 파일을 자동으로 삭제하지 않는다.

두 디렉터리를 미리 만들고, 확인할 모듈과 세그먼트의 상대 경로, 승인한 원본 해시와 복사할
최대 바이트 수를 설정한다. 저장소 루트에서 아래 명령을 실행하면 복사 결과를 JSON으로 확인할 수 있다.

```sh
python3 -B - "$CAPTURE_OUTPUT" "$CAPTURE_ARCHIVE" "$CAPTURE_MODULE" \
  "$CAPTURE_SEGMENT" "$CAPTURE_APPROVED_SHA256" "$CAPTURE_MAX_BYTES" <<'PY'
import json
import sys
from experiments.community_capture_archive_lab import archive_segment

capture, archive, module, segment, approved, limit = sys.argv[1:]
print(json.dumps(archive_segment(capture, archive, module=module, segment_path=segment,
                                 expected_sha256=approved, max_bytes=int(limit))))
PY
```

기존 연동 출력 디렉터리를 `CAPTURE_OUTPUT`에, 로컬 저장소 접속 정보를 `JJAMTONG_EVIDENCE_DSN`에
설정한 소유자는 아래 명령으로 수집기를 감독할 수 있다. 수집 프로세스가 실패로 종료되면 두 번까지
다시 기동한다. 재생 실패의 상세 사유는 로컬 `capture-state.json`에서 확인한다.

```sh
python3 -B -m experiments.community_capture_supervisor --output "$CAPTURE_OUTPUT" --max-restarts 2
```

다음 명령은 임시 디렉터리에서 실제 수집기·감독기 명령과 공개 HTTP 처리기를 실행한다. Docker와
저장소는 시험용으로 대체한다. Docker 응답을 기다리는 중, 적재할 바이트를 준비한 직후, 새 줄을
덧붙인 직후에 각각 같은 길이의 줄로 바꿔 거부 시점과 두 읽기 위치를 확인한다. 저장소가 검증한
바이트를 받은 뒤 바뀐 경우도 따로 확인한다. 원래 바이트를 복구하면 적재 순서와 과거 `PARTIAL`
상태를 다시 확인한다. 다른 시험은 경로 기반 저장소의 호환성, 쓰기 거부, 프로세스 종료와 재시도
소진, 오래된 상태를 다룬다. 아카이브 회귀는 기존 파일과 활성 세그먼트 각각에서 마지막 배치의
저장소 읽기 위치를 기록한 직후 수집기를 종료한다. 파일 앞부분과 마지막 줄을 같은 길이로
바꿔도 확인과 복사가 거부되고 두 읽기 위치가 그대로인지 검사한다. 원래 바이트를 복구하면
공개 상태 응답의 과거 `PARTIAL`이 유지되며, 별도 디렉터리에 만든 사본의 바이트와 해시가
원본과 일치하는지 확인한다.

부분 수집 회귀는 실제 `TraceIngest`에 정상 입력과 잘못된 입력을 각각 넣고, 임시 시험 저장소가
읽기 위치를 확정한 직후 수집기 프로세스를 종료한다. 재기동 뒤 새 입력 없이 다시 수집을 시도해도
`INVALID_RESOURCE`와 이어서 확정한 `INVALID_SPAN_ID`가 남는지 확인한다. 별도 출처와 정상 입력은
공개 상태 조회에서도 `CURRENT`여야 한다.
사유 목록을 읽을 수 없을 때는 읽기 위치를 유지하고 실패하는지도 확인한다. 이 두 시험만
실행하려면 첫 명령을 사용한다.

```sh
python3 -B -m unittest -v experiments.test_community_capture_continuity -k committed_ingest
python3 -B -m unittest -v experiments.test_community_capture \
  experiments.test_community_capture_supervisor \
  experiments.test_community_capture_continuity \
  experiments.test_community_capture_archive_lab \
  jjamtong.tools.service_analysis.test_collection_status
```

호스트 재부팅을 검증할 때는 Docker가 준비된 뒤 소유자가 기존 출력 디렉터리에 같은 감독 명령을
실행한다. 재생 전후의 읽기 위치와 부분 수집 상태는 `capture-state.json`과 공개 상태 조회에서 확인한다.
실제 Docker 로그와 PostgreSQL을 사용한 재생, 파일시스템 공간 고갈(`ENOSPC`), 감독기 자체의 강제
종료와 프로세스 그룹 밖에 남은 프로세스, 호스트 재부팅 뒤 자동 기동, 수정 후 독립 재검은 남아 있다.

## 11월 26일: Docker 미처리 구간과 바이트 경계 보완

재점검에서 command 수집 프로세스는 살아 있었지만 `DOCKER_LOG_OUTPUT_LIMIT`를 반복했고,
읽기 커서는 전날 시각에 머물러 있었다. DB를 바꾸거나 서버 사양을 늘리는 것으로 해결되는
결함이 아니었다. 기존 변경은 파일의 span 수만 나눴으며, Docker 읽기는 이전 커서부터 현재까지
한꺼번에 요청했다. 파일의 바이트 상한도 `PARTIAL_FINAL_LINE`으로 잘못 표시되어 후속 처리가 막혔다.

수정한 경로는 가장 이른 작은 시간 구간부터 읽는다. 출력 상한에 닿으면 시작점은 유지한 채
끝을 줄이고, 줄인 크기는 재시작 뒤의 읽기 설정으로 저장한다. 이 설정 저장은 입력의 확인이 아니다.
구간 전체를 읽고 원시 파일·DB 저장을 확인한 뒤에만 그 구간 끝까지 Docker 커서를 옮긴다.
현재까지 남은 구간은 `DOCKER_BACKLOG_PENDING`으로 표시한다. 같은 시각에 너무 많은 로그가 몰려
더 나눌 수 없으면 `DOCKER_TIMESTAMP_DENSITY_LIMIT`로 실패하며, 임의로 시간을 건너뛰지 않는다.

파일 입력도 바이트·span 예산 안의 완전 레코드만 처리한다. 다음 레코드가 예산을 넘으면 현재
앞부분까지만 커서를 저장하고 `BATCH_BYTE_LIMIT` 또는 `BATCH_SPAN_LIMIT`로 후속 처리를 남긴다.
레코드 하나가 상한을 넘거나 DB 저장이 실패하면 해당 입력을 확인한 것으로 바꾸지 않는다.
처리한 줄 수는 미리 읽은 줄 수와 구분해 기록한다. 과거의 `SOURCE_ROTATED`·`UNVERIFIED`는
밀린 구간을 따라잡았다는 이유로 지우지 않는다.

초기 실패를 판별하는 회귀를 먼저 실행해 Docker 상한 반복, 시계 역행, 바이트 경계 오분류,
줄 수 과대 표시를 확인했다. 초기 수정 뒤 실제 PostgreSQL을 연결한 수집·상태·입력 시험 53개를
통과했다. 별도 모듈의 DB 실패 후 재시작, 상한·시간 예산, 나눌 수 없는 시각, 중복 잠금 해제 후
재시작을 포함한다. 실제 PostgreSQL을 연결한 Trace 조회·연합 조회·선택 버전 계약 시험 35개도
통과했다. 별도 검토자는 실제 변경과 53개 시험을 확인해 `PASS`로 판정했다.

### 11월 26일 로컬 재생과 소비자 검증

소유한 수집기만 교체했다. 앱과 OpenTelemetry Collector는 재시작하지 않았다. 모듈별 보관량은
호출자 설정으로 1 GiB를 지정했으며 기본값은 512 MiB로 유지했다. 첫 재실행 뒤 602.85초의 관찰
창에서 command의 읽기 지연은 72,325초에서 19.59초로 줄었다. 같은 창에서 command 입력
104,219,616바이트를 DB에 전달했고, DB는 85,968 spans를 수락했다. 거부·재전송 중복·충돌 판정은
각 0건이었다. 이는 DB가 받은 입력의 판정이며, 상류에서 사라졌거나 수집 전에 거부한 입력의
건수가 0이라는 뜻이 아니다. 운영 수용량이나 최소 서버 사양의 측정으로도 사용하지 않는다.

새 합성 요청의 피드는 command·projection·query에 각각 13·7·7 spans로 자동 저장됐다.
수집기를 한 번 더 종료·재실행한 뒤 새 피드는 14·7·7 spans로 저장됐다. 두 요청 모두 각
서비스의 정확한 저장소·리비전·모듈·SnapshotRef로 조회하고 해당 분석본의 정적 후보 그래프에
연결했다. 잘못된 tenant·호출자 경로는 HTTP 400, 오래된 화면 세대는 409로 거부했고, 잘못된
진입 서비스와 관측하지 않은 메서드는 `UNRESOLVED`로 남겼다.

사람 경로는 API 선택 → 새 Trace 선택 → command 서비스 펼치기 → `PostCommandService.read`
선택으로 확인했다. `read → required → JdbcPostRepository.find` 후보와 실제 spans를 구분해
보였다. 1,631픽셀과 390픽셀 화면에서 가로 문서 넘침은 없었고, 확인한 브라우저 콘솔 오류는
없었다. 이는 해당 탐색의 확인이며 전체 화면 사용성 검증을 뜻하지 않는다.

첫 재실행 전 파일 8개와 두 번째 재실행 전 파일 9개는 기존 바이트 범위의 SHA-256이 일치했다.
활성 파일에 이어 쓴 부분은 이 비교에서 구분했다. 실행 근거는 Git에서 제외한
`.local/continuation-20261126/`의 `replay-before-second-restart.json`, `raw-preservation-final.json`,
`live-recovered.json`, `live-after-restart.json`, 두 `federation-http-verification.json` 기록과
브라우저 기록에 있다. 두 번째 HTTP 기록의 파일명에는 `after-restart-` 접두사가 붙는다.

더 엄격한 재조회에서는 재시작 뒤 게시글 작성 Trace에 command 2 spans만 있었고 POST SERVER
경로가 없었다. 첫 작성 요청의 26 spans·POST 경로와 다르다. 따라서 피드 연결의 성공으로
쓰기 요청 전체 수집을 통과 처리하지 않고 Docker 원본·원시 파일·DB를 비교했다.
`SOURCE_ROTATED`, `INVALID_SPAN_ATTRIBUTES`, 관측 범위 밖
부모와 과거 `UNVERIFIED`도 보존하며, 로컬 재생을 과거 입력 전체의 복원으로 해석하지 않는다.

### 긴 JSON의 표시 시각 삽입과 수정 후 재검증

원인은 Docker의 `--timestamps` 표시가 긴 로그의 조각 사이에 끼어드는 현상이었다. 동일한
출처·시간 범위를 읽어 비교하니, 표시 옵션을 켠 경우 작성 Trace는 command 2·projection 0
spans만 파싱됐고 옵션을 빼면 27·13 spans가 파싱됐다. 잘못된 JSON 한 줄이 두 출처에서 각각
0줄로 줄었다. 별도 디버거는 파싱 가능한 과거 레코드에서도 `code.namespace` 안에 시각 문자가
끼어 값이 바뀐 사례를 확인했다. 따라서 앞의 DB 수락 수치는 원본 속성의 무결성 증거가 아니다.

공통 reader는 표시 옵션만 제거하고 `--since`·`--until` 시간 제한을 유지했다.
[Docker 공식 설명](https://docs.docker.com/reference/cli/docker/container/logs/)에서도 시각 표시는
시간 범위 필터와 별도 옵션이다. JSON 안의 시각처럼 보이는 문자를 찾아 지우는 보정은 넣지 않았다.
16 KiB·32 KiB 조각과 실제 시각 문자열을 포함한 회귀는 이전 코드에서 실패했고, 수정 후 관련
54개 시험을 통과했다. 별도 검토자도 같은 54개 시험과 실제 변경을 확인해 `PASS`로 판정했다.

수정 버전으로 소유 수집기만 다시 실행한 뒤 새 요청을 보냈다. 작성 Trace의 command 26 spans와
POST SERVER 경로, projection 13 spans를 확인했고 피드는 13·7·7 spans로 연결됐다. 새 두 Trace는
원시 파일의 span ID 집합과 정확한 출처·스냅샷으로 조회한 DB 집합이 일치했다. 이 관찰 구간에는
새 수집 공백 이력이 없었다. 이는 알려진 두 요청의 원시 입력·저장 대조이며, 모든 상류 출력의
완전 수집을 증명하지 않는다. 근거는 같은 실행 디렉터리의 `live-framing-fixed.json`,
`fixed-input-audit.json`, `framing-fixed-federation-http-verification.json`, `framing-review.md`다.

기존 원시 파일이나 DB 기록을 교정·덮어쓰기하지 않았다. 과거의 누락과 파싱 가능한 의미 변경은
#189에서 영향 구간·수집기 출처 세대·재검증 방법을 다룬다. 새 요청의 성공으로 과거 `PARTIAL`이나
`UNVERIFIED`를 없애지 않는다.

## 화면과 에이전트가 읽는 상태

`--collection-status`에 `jjamtong.local-log-capture.v1` 상태 파일을 명시하면
`GET /api/service/collection-status`가 제한된 상태만 반환한다. 파일은 최대 1 MiB,
모듈은 최대 32개다. 마지막 heartbeat가 30초를 넘으면 `STALE`로 표시한다.
`RECENT`, `STALE`, `FAILED`, `UNKNOWN`, `UNAVAILABLE`, `NOT_CONFIGURED`를 구분하며,
로컬 경로·컨테이너 ID·원시 오류 메시지는 응답에 포함하지 않는다.

최근 heartbeat는 poller가 응답했다는 뜻이다. 요청 전체 수집의 증거로 쓰지 않는다.
중단 구간, 건너뛴 잘못된 입력과 파일 교체의 부분 상태는 조용한 다음 poll에서도 없어지지 않는다.
화면에서도 수집 상태와 빌드 일치를 분리해 표시한다.

## 11월 24일: 실제 요청과 재시작 검증

앱과 Collector를 재시작하지 않고 합성 게시글을 생성했다. 두 Kafka 소비자 그룹의 projection을
확인한 뒤 피드 API를 호출했다. W3C Trace Context의 `traceparent`를 전달해 요청의 Trace ID를
고정하고, 세 서비스의 정확한 tenant·sourceId·SnapshotRef로 DB를 조회했다. 수동 적재는 하지 않았다.

| 시나리오 | 작성 요청 | 피드 조회의 command / projection / query | 판정 |
| --- | ---: | ---: | --- |
| 복구한 수집기로 새 요청 | 26 spans | 13 / 7 / 7 spans | 새 요청의 자동 저장 확인 |
| 수집기를 종료·재실행한 뒤 새 요청 | 26 spans | 13 / 7 / 7 spans | 저장한 읽기 커서 이후의 자동 저장 확인 |

실행 빌드는 `community-local-b5`, 캡처한 소스 리비전은
`4c7c3a663a65ff40480096385415f1517af5d4d2`, 분석 실행은 모듈별
`community-local-b5-deps1-*`였다. 재시작 뒤 세 모듈의 Docker 읽기 시각이 모두 전진했고,
기존 원시 파일 세 개의 바이트 수와 해시는 바뀌지 않았다. 실행 근거는 Git에서 제외한
`.local/continuation-20261124/`의 `live-before-restart.json`, `restart-verification.json`,
`live-after-restart.json`에 보관했다. 이 로컬 기록은 원격 빌드 증명이 아니다.

조회 결과는 `PARTIAL`이다. 파일 교체의 `SOURCE_ROTATED`와 관측 범위 밖 부모의
`PARENT_EXTERNAL_OR_NOT_COLLECTED`를 보존했다. 알려진 요청의 일부 spans가 저장됐다는 사실과
과거·현재의 모든 spans를 빠짐없이 수집했다는 주장을 구분한다. 위 건수는 처리량이나 성능 비교도 아니다.

## 11월 24일: 회귀와 독립 검토

초기 독립 검토는 무제한 Docker 읽기, 조용한 poll에서 사라지는 부분 상태, 저장 중 종료 복구,
이전 파일 반복 적재를 차단 문제로 지적했다. 구현을 수정하고 실패 재현을 회귀 시험에 추가했다.
당시 수집·상태 시험 26개를 통과했고, 실제 PostgreSQL을 연결한 관련 입력·표시 계약 시험을
합친 51개도 통과했다. 독립 재검토에서는 추가 코드 수정 사항이 없었다.

이 환경에는 LSP·Pyright·Ruff 진단 도구가 없어 Python 컴파일과 관련 시험으로 확인했다.
독립 검토의 형식상 판정은 `COMMENT`이며, 도구 검사를 실행한 것으로 바꾸지 않는다.
이 수치와 판정은 11월 24일 기록이다. 11월 26일의 53개 회귀 시험과 코드 재검토는
앞의 보완 절에서 별도로 다룬다.
실제 장애 중 유실률, 장시간 보존, 수용량·오토스케일·HA와 운영용 수집은 앞으로 검증한다.
