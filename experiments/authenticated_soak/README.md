# 인증과 복제를 켠 한 시간의 조회 기록을 어떻게 판정하는가?

[근거 조회 과제 #15](https://github.com/DDINGJOO/JJAM-TONG/issues/15)의 [2분 시험](../workspace_checks/CONTINUOUS.md)에 이어 한 시간 동안 같은 조건으로 응답을 비교한다. 첫 시도에서는 호스트가 재부팅됐고 종료 기록과 결과를 얻지 못했다. 이 시도의 판정은 미확정이다. 다시 실행할 때는 새 디렉터리에 한 번의 결과만 저장한다.

## 실행과 판정

[앞선 시험과 같은 준비](../workspace_checks/README.md#재현-방법)를 마친 뒤 저장소 루트에서 실행한다. `FIRST_INDEX`와 `SECOND_INDEX`는 같은 모듈의 서로 다른 두 빌드에 해당하는 색인 파일이다.

```sh
python3 -B -m unittest experiments.authenticated_soak.test_verify
run_dir=$(mktemp -d)
python3 -B -m experiments.workspace_checks --scenario authenticated --seconds 3600 --clients 4 \
  "$FIRST_INDEX" "$SECOND_INDEX" > "$run_dir/report.json" &&
python3 -B - "$run_dir/report.json" "$FIRST_INDEX" "$SECOND_INDEX" <<'PY'
import json
import sys
from pathlib import Path
from experiments.authenticated_soak.verify import verify

report, first, second = (json.loads(Path(p).read_bytes()) for p in sys.argv[1:])
print(verify(report, [first["indexSha256"], second["indexSha256"]]))
PY
```

[검증기](verify.py)는 입력 색인 두 개의 해시와 순서, 동시 클라이언트 4개, 측정 시간 3,600초 이상을 확인한다. 5초 구간 720개에 시작 시각과 구간 길이가 순서대로 기록돼야 한다. 각 구간에 요청이 한 건 이상 있고 모두 성공해야 한다. 12개 구간을 합한 값이 해당 분의 요청 수와 같고, 60분의 합이 전체 요청 수와 같아야 한다. 부하를 거둔 뒤에는 기준 응답 여섯 건과 대조한다.

로그인 전과 계정 비활성화 후, 교체 전 암호를 썼을 때의 응답은 각각 401이어야 한다. 읽기 권한 회수가 복제본에 반영되기 전에는 503, 반영된 뒤에는 403이어야 한다. 모든 검사를 통과하면 검증기는 성공한 요청 수를 반환한다.

[합성 시험](test_verify.py)은 구간 누락·중복과 잘못된 집계 등을 거절하는지 확인한다. 검증기는 보고서의 내용만 확인한다. 실제 실행을 판정할 때는 같은 시도의 시작 기록, 정상 종료 여부, 입력 파일과 결과 파일의 해시도 별도로 대조한다. 서로 다른 실행의 일부 기록을 합쳐 통과 처리하지 않는다.
