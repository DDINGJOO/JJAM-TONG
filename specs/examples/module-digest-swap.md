# 두 모듈의 색인 지문이 뒤바뀌면 어떻게 알 수 있을까?

[버전 식별 시나리오 BDD-VER-003](../features/02-version-identity.feature)의
[반례 #8](https://github.com/DDINGJOO/JJAM-TONG/issues/8)을 위한 합성 예제다.
색인 지문은 색인 내용을 구별하는 값이다. 두 값이 모두 있어도 어느 모듈의 값인지 확인해야 한다.

저장소 `orchard`의 커밋 `c1`과 빌드 `b1`을 대상으로 분석 실행 `first`를 고정했다.
분석기는 `a1`, 스키마는 `s1`, 설정은 `default`다. 조회 결과와 별개로
`api`의 기대 지문을 `index-a`, `jobs`의 기대 지문을 `index-j`로 정했다.

[단위시험](../../tests/test_module_digest_swap.py)에서 모듈별로 한 행씩 대조한 결과는 다음과 같다.

| 조회한 행 순서와 지문 | api 판정 | jobs 판정 | 두 모듈을 함께 연결했는가? |
| --- | --- | --- | --- |
| jobs에 index-j, api에 index-a | 일치 | 일치 | 예 |
| api에 index-j, jobs에 index-a | 불일치 | 불일치 | 아니요 |
| api에 index-a, jobs에 지문 없음 | 일치 | 미확인 | 아니요 |

지문이 빠지면 해당 모듈의 일치 여부를 판단할 수 없다. 이 초안에서는 두 모듈이 모두 일치할 때만 함께 연결한다.
여러 행이 같은 모듈을 가리키는 경우와 실제 색인 생성, 제품의 연결 동작은 검증하지 않았다.

이 작업 폴더에서 해당 계획이 활성화된 동안 저장소 루트에서 다음 명령으로 확인한다.

```sh
python3 -B -m unittest tests.test_module_digest_swap
```
