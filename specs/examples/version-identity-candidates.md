# 같은 빌드의 분석 결과가 여러 개라면 어느 기록을 연결할까?

[#7](https://github.com/DDINGJOO/JJAM-TONG/issues/7)의 [버전 식별 시나리오](../features/02-version-identity.feature) 세 가지를 후보 목록에 적용했다.
[합성 입력](version-identity-v1.json)에서 빌드 A의 같은 메서드를 두 번 분석했다.
첫 분석(`first`)은 공개 범위만, 재분석(`repeat`)은 전체 범위를 다룬다. 가장 늦게 수집한 `latest`는 빌드 B의 기록이다.

[시험](../../tests/test_version_identity_candidates.py)은 각 후보에 같은 소스 트리 식별자 `clean`을 덧붙인다.
여기서 분석 핀은 조회자가 지정하는 분석 실행 번호, 색인 지문, 스키마 버전, 설정, 분석기 버전과 소스 트리 식별자다.
[#8의 단건 비교](../../tests/test_version_identity_counterexamples.py)를 사용해 실행 대상과 핀이 모두 일치하는 기록 하나만 연결한다.

| 조회 조건 | 합성 시험에서 확인한 결과 |
| --- | --- |
| 빌드 A에 첫 분석 또는 재분석의 핀을 지정한다. | 지정한 분석만 연결한다. 후보 순서를 바꾸거나 같은 기록을 반복해도 결과가 같다. |
| 핀을 지정하지 않는다. | 충돌 없이 대상이 일치하는 완전한 후보가 둘 이상이면 `ambiguous`, 하나면 `unpinned`로 남긴다. |
| 지정한 실행 번호에 서로 다른 기록이 있다. | 한쪽의 빌드가 다르거나 출처가 빠졌어도 `conflict`로 남긴다. 다른 실행 번호의 충돌도 목록에 표시한다. |
| 후보의 출처가 빠지거나 빌드가 다르다. | 각 후보에 누락 항목(`unknown`)과 차이(`mismatch`)를 기록한다. 빈 목록은 `no-snapshot`이다. |

같은 메서드의 분석 이력 안에서 대상·출처·분석 조건이 모두 같은 기록만 중복으로 본다.
이 예제는 실제 지문을 검증하지 않는다. 제품에서 분석을 선택하는 정책과 이력 보존 기간은 미정이다.

저장소 루트에서 다음 명령으로 재현한다.

```sh
/usr/bin/python3 -B -m unittest tests.test_version_identity_candidates
```
