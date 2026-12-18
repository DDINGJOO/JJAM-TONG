# 주 데이터베이스가 멈춰도 같은 빌드의 분석 결과를 구별할 수 있을까?

[#81](https://github.com/DDINGJOO/JJAM-TONG/issues/81)의 [동시 조회 실험](../analysis_concurrency/README.md)을 주 데이터베이스 중단 전후에 반복했다.
합성 게시판의 빌드 두 개를 각각 두 번 분석한 색인 네 개를 사용했다.
[실험 코드](probe.py)는 같은 백업을 두 번 복원한 뒤 한쪽에서만 정적 호출 후보 한 행을 삭제한다.
읽기 전환을 준비한 시점부터 두 복원본의 내용은 고정한다.

정상 복원본으로 전환한 뒤에도 빌드별로 요청 464건의 판정이 유지됐다.
각 시작점에서 네 요청을 동시에 보냈다. [원본 대조 코드](../analysis_concurrency/oracle.py)는
올바른 해시로 조회한 응답에서 분석 실행 식별자와 해시, 경로, 진단 대상과 사유를 확인했다.

| 빌드 하나의 그래프 조회 결과 | 중단 전 | 정상 복원본으로 전환 후 |
| --- | ---: | ---: |
| 정적 호출 후보 | 202 | 202 |
| 부분 결과 | 22 | 22 |
| 시작점 미해결 | 8 | 8 |
| 상대 실행의 해시를 써서 거절된 요청 | 232 | 232 |

다른 복원본에는 분석 정보 네 행이 그대로 남았지만 호출 후보는 368행 중 367행만 있었다.
이 복원본을 직접 조회하면 분석 목록은 정상이었다. 주 데이터베이스를 중단한 뒤
[읽기 전환기](../../jjamtong/tools/evidence_web/failover.py)를 거쳐 목록을 요청하자
HTTP 409와 `VERSION_MISMATCH`가 반환됐고 조회 대상은 바뀌지 않았다.
[반례 시험](test_probe.py)은 행 수가 같아도 엉뚱한 호출이 사라지거나 오류 응답에 그래프가 섞이면 실패하도록 검사한다.

## 재현 방법

저장소 루트에서 Psycopg 3과 로컬 Docker에 저장된 postgres:17.11 이미지가 필요하다.
아래 파일명은 [선행 실험의 입력 조건](../analysis_concurrency/README.md)을 만족하는 합성 색인 경로로 바꾼다.

```sh
python3 -B -m unittest experiments.analysis_failover.test_probe
python3 -B -m experiments.analysis_failover.probe a1.json a2.json b1.json b2.json
```

[일회용 시험 환경](../workspace_checks/lab.py)이 만든 세 컨테이너 중 주 데이터베이스만 중단하고 종료 시 세 개를 정리한다.
고정된 자료에 대한 HTTP 조회를 검증했다. 쓰기 중 복제, 권한 변경, 무중단 보장, 실제 메서드 실행과 브라우저 표시는 검증하지 않았다.
