# 복제 중에 같은 빌드의 두 분석 결과를 조회하면 진단이 섞일까?

[이슈 #81](https://github.com/DDINGJOO/JJAM-TONG/issues/81)의 [고정 복원본 실험](../analysis_failover/README.md)에 이어
[실험기](probe.py)로 PostgreSQL이 변경 기록을 수신한 시점과 실제로 적용한 시점을 구분했다.

두 빌드의 첫 분석을 저장하고 [일회용 복제본](../workspace_checks/streaming.py)을 만들었다.
복제본에서 변경 기록 적용을 멈추고 주 데이터베이스에 두 번째 분석을 빌드별로 게시했다.
주 데이터베이스의 로컬 동기 커밋을 사용했다. 복제본이 기록을 받았으나 새 색인을 아직 조회할 수 없음을 확인했다.

이때 각 빌드에서 시작점 하나를 골라 이전 실행과 새 실행에 두 해시를 각각 대입했다.
[복제본 조회기](../../jjamtong/platform/evidence/streaming.py)를 거친 그래프 요청 8건은 모두
HTTP 503과 `REPLICA_NOT_READY`를 반환했다. 이전 실행을 요청해도 그래프를 제공하지 않았다.

변경 기록을 적용한 뒤에는 각 분석기의 두 실행 중 한쪽에만 있는 시작점도 포함했다.
시작점마다 네 요청을 동시에 보내고 [원본 대조 코드](../analysis_concurrency/oracle.py)로 실행 식별자와 해시, 경로, 진단 대상과 사유를 확인했다.
두 빌드 모두 시작점 116개에서 아래 결과를 얻었다.

| 적용 후 판정 | 빌드당 요청 수 |
| --- | ---: |
| 정적 호출 후보 | 202 |
| 부분 결과 | 22 |
| 해당 분석기에 시작점 없음 | 8 |
| 같은 빌드의 다른 실행 해시로 인한 거절(HTTP 409) | 232 |

[반례 시험](test_probe.py)은 다른 종류의 오류나 그래프가 섞인 응답을 보류로 인정하지 않는다.
한 실행에만 매개변수가 다른 동명 메서드를 추가해 요청 누락과 거절 건수 오류도 확인한다.

## 재현 방법

저장소 루트에서 Psycopg 3이 있는 Python과 로컬 Docker에 저장된 postgres:17.11 이미지를 사용한다.
파일명은 [입력 조건](../analysis_concurrency/README.md)에 맞는 합성 색인 네 개로 바꾼다.
각 빌드에서 먼저 입력한 색인이 최초 게시 대상이다.

```sh
python3 -B -m unittest experiments.analysis_streaming.test_probe
python3 -B -m experiments.analysis_streaming.probe a1.json a2.json b1.json b2.json
```

복제 적용을 제어한 두 시점에 로컬 HTTP 응답을 확인했다.
커밋 도중의 요청 순서, 운영 지연 시간, 실제 메서드 실행과 브라우저 표시는 검증하지 않았다.
