# 중간 호출을 볼 수 없을 때 어떤 연결을 표시할 수 있는가

[#5](https://github.com/DDINGJOO/JJAM-TONG/issues/5)의 [전송 순서 예제](relationship-delivery.md)에 이어 [행동 명세 BDD-REL-003](../features/01-code-relations.feature)의 미관측 사례를 살펴본다. [합성 단위시험](../../tests/test_trace_visibility.py)은 요청 이름, 모듈 이름, 호출 번호를 묶어 호출을 식별한다.

빨간 요청(`red`)에서 `submit`이 `process`를 호출하고, `process`가 `save`를 호출한다. 파란 요청(`blue`)에도 모듈과 호출 번호가 같은 `process`가 있지만 이 호출은 최상위로 기록됐다.

- 빨간 요청의 `process`를 볼 수 없으면 `save`의 부모는 미해결(`unresolved`)로 표시한다. 가려진 호출과 그 식별자는 결과에서 제외한다. `save`를 `submit`이나 파란 요청의 `process`에 연결하지 않는다.
- 부모 기록이 아예 없어도 같은 결과를 돌려준다. 이 결과만으로 수집 누락과 조회 제한을 구별하거나 미실행을 단정할 수 없다.
- `submit`만 가려지면 빨간 요청의 `process`와 `save` 사이의 직접 연결은 남는다. 최상위(`root`)라고 명시되고 부모 참조가 없는 호출만 최상위로 표시한다.

저장소 루트에서 `python3 -B -m unittest tests.test_trace_visibility`로 확인한다. 이 예제는 호출별 조회 허용 목록을 입력으로 받는다. 실제 권한 판정이나 운영 환경의 수집 동작은 검증하지 않는다.
