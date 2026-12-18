# 작업공간 검증 용량 실험

`LiveSourceWorkspace`의 로컬 발행물 검증 비용을 별도 loopback 서버의 실제 HTTP summary 요청으로 측정한다. 기존 QA 포트 `28740`~`28756`을 변경하지 않는다. 제품 수용량·SLO, worker 격리와 외부 런타임 결합은 이 실험의 완료 범위가 아니다.

```sh
.local/storage-lab/venv/bin/python -m experiments.workspace_validation_capacity.run measure \
  --output .local/catalog-20261119/capacity-r2 --port 28864
```

HTTP·계측 harness는 표준 라이브러리를 쓴다. 가져오는 제품 runtime 모듈에는 `psycopg` 등 기존 설치 의존성이 필요하므로 이 작업공간에서는 위의 기존 가상환경을 사용했다. 새 의존성을 설치하지 않는다. 다른 환경에서는 제품 실행 의존성을 갖춘 Python을 지정한다.

작은 입력의 원시 의존 파일 네 개는 각각 4 KiB다. 상한 크기 입력은 별도 current/baseline 소스 각 64 MiB, 원시 의존 파일 네 개 각 10 MiB, runtime·evidence 설정 각 1 MiB와 pointer 64 KiB로 구성한다. 원시 의존 파일은 `{}`와 공백으로 만든 해시 검증용 합성 입력이며 유효한 로그·SBOM 파싱 검증은 아니다. 동시 클라이언트 1·4·8에서 작은 입력은 클라이언트당 세 요청, 큰 입력은 한 요청이다.

`results.json`은 HTTP 상태·세대·source 이름 쌍·CURRENT/STALE·요청 지연과 배치 처리량, 읽기 바이트·해시 객체 생성·parse·구성 시도 횟수, 프로세스 CPU·RSS, 코드 해시와 서버 종료 결과를 보존한다. CPU/RSS는 기동부터 오류 시나리오까지 포함한다. lock 대기는 unavailable이다. 손상은 배치 전에 만들고, 복구·pointer 전환도 다음 배치 전에 수행하므로 동시 writer/readers 시험은 아니다.

현재 구현의 요청별 전체 재검증 기준선만 측정한다. 메타데이터 재사용·주기 검증·불변 publisher 방식은 실제 비교하지 않았다. 짧은 표본을 percentile·운영 SLO로 해석하지 않는다. [결과와 남은 검증](../../docs/experiments/WORKSPACE-VALIDATION-CAPACITY.md)을 함께 읽는다.
