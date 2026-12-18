# 작업공간 발행물 검증의 제한된 HTTP 용량 실험

날짜: 2026-11-19. 상태: **로컬 합성 입력의 제한된 실측 / #164 전체 완료·제품 수용량·SLO 미판정**.

서비스 작업공간 v2의 현재 검증 비용과 실패 시 이전 분석 유지 동작을 측정했다. 별도 loopback 서버의 실제 `GET /api/service/summary` 응답을 사용했다. 기존 사용자 QA 서버, DB, 외부 런타임과 공개 발행물은 변경하지 않았다. 실행 소스는 `experiments/workspace_validation_capacity/`, 최종 원시 결과는 `.local/catalog-20261119/capacity-r2/results.json`이다.

## 고정한 입력과 방법

별도 포트 `127.0.0.1:28864`에 새 Python 하위 프로세스를 띄웠다. source-only summary 조회이므로 DB 연결이나 외부 runtime binding은 없다. 작은 입력과 상한 크기 입력 모두 current와 baseline 소스 경로를 분리하고, 로그·SBOM의 current/baseline 원시 의존 입력 네 개를 선언한다.

상한 크기 입력은 소스 두 개가 각각 64 MiB, 원시 의존 입력 네 개가 각각 10 MiB, runtime 설정과 evidence-input 설정이 각각 1 MiB, pointer가 64 KiB다. 서로 다른 파일 아홉 개를 합하면 **170 MiB+64 KiB(178,323,456 bytes)**다. 원시 입력은 `{}`와 공백으로 크기를 채운 해시 검증용 합성 파일이다. 유효한 로그·SBOM 내용을 파싱하거나 외부 런타임과 결합한 검증은 아니다. 작은 입력의 원시 의존 파일은 각각 4 KiB다.

동시 클라이언트는 1·4·8로 고정했다. 작은 입력은 클라이언트당 세 요청, 상한 크기 입력은 한 요청을 보냈다. 짧은 표본이며 지속 부하나 percentile·SLO 판정을 위한 설계가 아니다. 서버의 읽기, SHA-256 객체 생성, JSON parse, workspace 구성 **시도**를 계측했다. 해시 객체 생성 수에는 파일 외의 manifest 정규화 해시도 포함된다. 구성 시도에는 실패 후보도 포함되므로 성공 수락 횟수로 해석하지 않는다.

CPU와 RSS는 서버 프로세스의 기동·초기화·정상 및 오류 요청 전체를 포함한다. 요청 구간별 증가량이나 요청별 메모리 할당량이 아니다. 내부 lock 대기는 기존 reader가 따로 노출하지 않아 `null`과 unavailable로 남겼다.

```sh
.local/storage-lab/venv/bin/python -m experiments.workspace_validation_capacity.run measure \
  --output .local/catalog-20261119/capacity-r2 --port 28864
```

시스템 Python의 `psycopg` import 실패는 기존 `.local/storage-lab/venv`를 사용해 해결했다. 새 패키지는 설치하지 않았다. harness의 HTTP·계측 코드는 표준 라이브러리를 쓰지만, 가져오는 제품 runtime 모듈은 기존 설치 의존성을 필요로 한다.

## 측정 결과

최종 실행 전체 시간은 **7.876초**다. 아래는 정상 요청 배치별 결과다. 모두 HTTP 200, 해당 `*-a` 세대와 `CURRENT`를 반환했다.

| 입력 | 동시 클라이언트 | 요청 수 | 배치 wall time(초) | 배치 requests/s |
| --- | ---: | ---: | ---: | ---: |
| 작은 입력 | 1 | 3 | 0.013527 | 221.78 |
| 작은 입력 | 4 | 12 | 0.034675 | 346.07 |
| 작은 입력 | 8 | 24 | 0.104522 | 229.62 |
| 상한 크기 입력 | 1 | 1 | 0.445741 | 2.24 |
| 상한 크기 입력 | 4 | 4 | 1.826842 | 2.19 |
| 상한 크기 입력 | 8 | 8 | 3.710402 | 2.16 |

상한 크기 입력의 13개 요청에서 읽기 117회·2,318,204,928 bytes, 해시 객체 생성 130회, JSON parse 52회, 구성 시도 13회를 기록했다. 성공 요청당 파일 아홉 개와 178,323,456 bytes를 다시 읽고, 해시 객체 열 개를 만들며, JSON 네 개를 파싱했다. 서버 프로세스 전체 CPU는 6.516155초, 최고 RSS는 `getrusage` 321,060,864 bytes, `ps` 표본 최고 320,815,104 bytes였다. 후자는 관측한 표본의 최댓값이므로 OS 고수위 기록과 구분한다.

작은 입력은 정상·오류·복구·전환을 합쳐 HTTP 요청 195개, 읽기 1,275회·2,336,847 bytes, 해시 객체 생성 1,470회, JSON parse 636회, 구성 시도 195회를 기록했다. 프로세스 전체 CPU는 0.647510초, `getrusage` 최고 RSS는 34,308,096 bytes였다. 요청별 지연 원시 표본과 상태별 분모는 최종 `results.json`에 있다.

약 2.16~2.24 requests/s라는 상한 크기 배치 결과는 이 macOS 단일 프로세스와 합성 파일을 읽은 결과다. 엔터프라이즈 수용량이나 운영 처리량 목표가 아니다. 동시 요청의 지연 증가만으로 내부 lock 대기 시간을 산출하지 않는다.

## 세대와 실패 복구 판정

작은 입력의 current source 손상, runtime 설정 교체, evidence-input 설정 삭제, 원시 의존 입력 손상을 각각 **배치 시작 전에** 만들었다. 각 고장 배치의 동시 8 클라이언트·24개 요청은 모두 `small-a`, `STALE`, HTTP 200을 유지했다. 파일 복구 후에는 각 세 요청이 `CURRENT`로 돌아왔다. 이 경우 source 세대와 서비스 이름 쌍도 모두 기존 `small-a|small-current`였다.

그 뒤 완전한 `small-b` pointer를 원자적으로 발행한 다음 새 배치를 시작했다. 24개 요청 모두 `small-b|small-current-b`, `CURRENT`, HTTP 200이었고, 이전 `workspace_generation=small-a`를 고정한 24개 요청은 모두 HTTP 409이었다. 세대와 소스 이름의 잘못된 결합은 이 응답에서 관찰되지 않았다.

이 시험은 쓰기가 진행되는 동안 요청을 겹쳐 보낸 시험이 아니다. baseline·원시 입력 전체의 동시 변경도 수행하지 않았다. summary의 source 식별자 쌍을 확인했으며 실제 runtime·로그·SBOM 소비 응답까지 같은 묶음인지 입증하지는 않았다.

## 독립 검토와 재측정

첫 실행의 원시 결과는 `.local/catalog-20261119/capacity/`, 독립 검토는 `capacity-review.md`에 보존했다. 검토에서 측정 결과에 기록된 harness 해시와 검토 시점 코드 해시가 다르고, 서버가 같은 스레드에서 shutdown을 기다리다 강제 종료된 문제를 발견했다. 첫 결과는 최종 재현 근거로 사용하지 않는다.

shutdown을 다른 스레드로 넘기고 종료 코드 0과 빈 stderr를 확인하도록 고쳤다. 결과 기록도 잠금 안에서 임시 파일을 원자적으로 교체하도록 바꿨다. 상한 크기 fixture에는 원시 파일 네 개와 설정·pointer 상한을 모두 적용한 뒤 다시 측정했다. 최종 결과의 `sourceSha256`은 현재 harness SHA-256 `fa14f057f1d2a71a0a7731e6f95f3f9b1419112ca0dac4cbe1003246e9deea87`와 일치한다. 두 서버 모두 정상 종료했다. root의 바이트·횟수·식별자·종료 검산은 `.local/catalog-20261119/capacity-r2-validation.json`에 남겼으며 독립 검토와 구분한다.

## 기준선과 다음 비교

이번에 측정한 기준선은 pointer가 같아도 source·baseline·runtime·설정·원시 의존 입력 전체를 요청마다 다시 확인하는 현재 구현이다. 메타데이터 cache, 주기 검증, immutable publisher의 보관 증명은 아직 구현·실측한 대안이 아니다. 파일 시간이나 pointer digest만 확인하면 그 아래 원시 입력의 변경을 놓칠 수 있으므로, 동등한 안전성을 가진 개선으로 부르지 않는다.

[#164](https://github.com/DDINGJOO/JJAM-TONG/issues/164)에 남은 검증은 동시 writer/readers와 여러 파일 교체·삭제, runtime·로그·SBOM 소비 응답까지 포함한 묶음 일치, 요청 구간 CPU/RSS·lock 계측, 충분한 표본과 사전 목표를 둔 지연 분포, 같은 변경 감지 계약을 만족하는 실제 대안 비교다. worker process tree 격리는 별도 [#130](https://github.com/DDINGJOO/JJAM-TONG/issues/130) 범위다. 이 결과로 DB·다중 호스트·전원 장애·운영 수집의 지원을 주장하지 않는다.
