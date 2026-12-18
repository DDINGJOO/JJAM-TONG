# 같은 빌드의 두 분석 결과를 동시에 조회하면 진단이 섞일까?

[이슈 #81](https://github.com/DDINGJOO/JJAM-TONG/issues/81)의 [메모리 실험](../index_replay/README.md)을 확장했다.
[실험기](probe.py)는 [일회용 PostgreSQL 환경](../workspace_checks/lab.py)에 합성 색인 네 개를 저장한다.
빌드마다 두 분석 실행의 메서드 목록을 분석기별로 합친다. 각 시작점에서 네 클라이언트가 동시에 출발한다.
두 요청은 각각 해당 실행의 해시를 쓰고 나머지는 같은 빌드의 상대 실행 해시를 쓴다.

저장소 루트에서 Psycopg 3이 있는 Python과 로컬 Docker에 캐시된 postgres:17.11을 사용한다.
아래 네 경로는 두 빌드를 각각 두 번 분석한 합성 색인 파일로 바꾼다.
각 색인은 jjamtong.method-index.v1 형식이며 두 분석기 모두 메서드가 있어야 한다.

```sh
python3 -B -m unittest experiments.analysis_concurrency.test_probe experiments.analysis_concurrency.test_oracle
python3 -B -m experiments.analysis_concurrency.probe a1.json a2.json b1.json b2.json
```

합성 게시판 두 빌드에서 각각 같은 결과를 얻었다. WALA는 두 실행 모두 시작점 70개가 일치했다.
JavaParser는 42개 중 38개만 공통이었다. 각 실행에만 있는 4개씩을 상대 실행에서 조회하자
8건 모두 해당 분석기에 시작점이 없다는 사유를 반환했다.

| 빌드당 판정 | 요청 수 |
| --- | ---: |
| 정적 호출 후보 | 202 |
| 선택 경로에 진단이 있는 부분 결과 | 22 |
| 시작점 미해결 | 8 |
| 해시 불일치로 거절한 요청(HTTP 409) | 232 |

[원본 대조 코드](oracle.py)는 요청 식별자, 도달한 메서드와 중복 호출, 분석기 집계, 진단 사유와 위치를 확인한다.
진단 분류표는 제품과 공유한다. 진단은 전체 건수와 화면에 제공하는 첫 20건, 목록이 잘렸는지를 비교한다.
깊이 12, 메서드 80개, 호출 200건 안에 전체 경로를 확인할 수 없거나 진단 범위를 모르면 검증에 실패한다.
[별도 합성 시험](test_probe.py)은 호출 관계를 유지한 채 진단 대상만 바꾼다.
[응답 반례](test_oracle.py)는 진단 개수가 같아도 대상이 다르면 실패하는지 확인한다.
동시 요청의 응답을 검증했으며 서버 내부 실행 순서, 운영 처리량, 실제 메서드 실행과 브라우저 표시는 검증하지 않았다.
