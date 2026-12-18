# 배포 이동 뒤에 받은 정정은 과거 조회에 어떻게 보이는가?

[#31](https://github.com/DDINGJOO/JJAM-TONG/issues/31)의 [카탈로그 시나리오](../features/09-catalog-mapping.feature) 중 BDD-CAT-001~003을 합성 자료로 확인했다.
[기존 예제](catalog-mapping-v1.json)에서 요금 서비스가 시각 5에 이동한다. 시각 9에 받은 정정은 5 이상 8 미만 구간에 공유 데이터베이스를 사용한다고 확인한 요금 서비스의 배포를 `primary`에서 `second`로 바꾼다.
알림 서비스의 `batch`도 같은 자원에 연결된다. 숫자는 합성 시계의 눈금이다.

| 조사할 시각 | 자료를 수집한 마감 시각 | 조회된 매핑 버전 | 공유 자원에 연결된 배포 |
| --- | --- | --- | --- |
| 4 | 10 | m1 | 이동 전 자료에 연결 근거가 없다 |
| 5 | 5 | 미확인 | 새 배포 자료가 아직 없다 |
| 5 | 6 | m3 | primary |
| 5 | 8 | m3 | primary, batch |
| 5 | 9 | m4 | second, batch |
| 7 | 10 | m4 | second, batch |
| 8 | 10 | m3 | primary, batch |

[실행 명세](../../tests/test_catalog_mapping_corrections.py)는 한 카탈로그 이력에서 원본 출처와 카탈로그·매핑 버전을 명시한 정정본 한 단계만 다룬다. 정정본은 해당 구간의 전체 자료다. 유효 구간이 올바른 정수로 주어진다고 가정한다.
같은 정정본을 반복해도 결과가 같다. 다른 정정본이 함께 보이면 충돌로 남긴다. 출처가 빠진 정정본은 미확인으로 남기고 개별 관계의 출처만 빠지면 해당 관계를 제외하고 부분 결과를 반환한다.
다른 계정의 자원은 식별 번호가 같아도 후보로 남는다. 정정 권한과 출처 우선순위는 미결이다.

저장소 루트에서 다음 명령으로 재현한다.

```sh
/usr/bin/python3 -B -m unittest discover -s tests -p 'test_catalog_mapping*.py'
```
