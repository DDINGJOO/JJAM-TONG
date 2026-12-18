# 재시작 뒤에도 어느 조회가 실패했는지 알 수 있는가

[#11](https://github.com/DDINGJOO/JJAM-TONG/issues/11)의 [원본 재확인 시나리오 BDD-ONB-006·007](../../specs/features/10-automated-onboarding.feature)을 [페이지 복구 시험](PAGED-RECOVERY.md)에 이어 확인했다. 기존 시험에서 실패 목록은 프로세스가 끝나면 사라졌다. 이번 [재시작 시험](test_restart_history.py)은 조회 시각, 직전 또는 이번 성공 시각, 오류를 별도의 임시 SQLite 파일에 매번 기록한다.

첫 프로세스는 10초에 파일 목록을 게시했다. 15초에는 두 번째 페이지가 빠졌고 20초에는 같은 위치에서 연결이 끊겼다. 프로세스가 종료된 뒤에도 마지막 성공 시각은 10초였고 게시한 파일은 그대로였다. 새 프로세스가 25초에 조회를 마치자 저장소의 오류는 사라졌다. 두 프로세스가 각각 종료된 뒤 기록을 다시 읽었을 때 15초와 20초의 실패 원인은 모두 남았다. 두 시점의 실제 파일 변경 내용은 알 수 없다.

[이력 대조 함수](restart_history.py)는 미리 정한 시도 시각, 별도 기록, 저장소가 관측한 게시 시각을 비교한다. `last_success`는 마지막으로 관측한 게시 시각이다. `gaps`는 실패 근거가 남은 시점이고 `invalid`는 기록을 신뢰할 수 없는 시점이다. [반례 시험](test_restart_history_faults.py)에서는 기록이 빠지거나 중복되거나 서로 모순될 때 해당 시각을 `invalid`에 남겼다. 다른 시각의 실패와 확인한 게시 결과는 유지했다.

저장소 루트에서 다음 명령으로 재현한다.

```sh
python3 -B -m unittest experiments.reconciliation_lab.test_restart_history experiments.reconciliation_lab.test_restart_history_faults experiments.reconciliation_lab.test_paged_recovery
```

한 합성 원본에서 시도 시각이 서로 다르고 성공할 때마다 파일 버전이 바뀌는 경우만 다뤘다. 기존 저장소는 같은 버전을 다시 확인할 때 관측 행을 추가하지 않으므로 이 비교로 모든 성공을 판별할 수 없다. 두 파일에 동시에 기록하는 보장이나 강제 종료 시 복구, 실제 공급원과 메서드 호출 관계, 제품 화면은 검증하지 않았다.
