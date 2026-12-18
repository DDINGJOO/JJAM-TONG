# 여러 페이지를 읽는 동안 권한이 줄면 어떤 근거가 남는가

[#15](https://github.com/DDINGJOO/JJAM-TONG/issues/15)의 [BDD-AGT-002·003](../features/04-agent-evidence.feature)을 확인하는 합성 예제다.
운영자가 배포 전후의 지연을 비교하려고 [기존 조회 예제](agent-evidence-v1.json)의 요청 실행 기록 두 건을 에이전트로 읽는다.
기본 한도는 페이지 조회 두 번과 반환 항목 네 건이다.

첫 페이지에서 배포 전 기록을 읽었지만 두 번째 페이지를 받는 시점에는 배포 후 기록만 읽을 수 있다.
다음 페이지가 남았고 조회 기회도 모두 썼다. 에이전트가 받는 응답은 다음과 같다.

```json
{"refs":["traces/52"],"scan":"partial","unverified":["read-access","query-budget"],"cause":"unknown"}
```

이제 배포 전 기록을 비교에 쓸 수 없고 남은 페이지도 확인하지 못했다. 배포 후 기록 하나로 지연 증가나 원인을 단정할 수 없다.

[실행 예제](../../tests/test_agent_evidence_pagination.py)는 각 페이지를 받을 때 처음 허용한 범위와 현재 권한의 교집합으로 이전 결과까지 다시 거른다.
권한이 줄거나 범위 밖의 참조가 오면 조회를 멈춘다. 조회한 페이지 이름은 시험에서만 대조한다.
빈 중간 페이지도 한 번으로 세며, 다음 페이지를 찾지 못하면 `missing-page`를 남긴다.
반환 상한 때문에 항목이나 다음 페이지를 생략하면 `record-limit`을 남긴다.
마지막 항목까지 한도에 딱 맞게 읽으면 `scan`은 `complete`다. 이는 주어진 표본을 끝까지 읽었다는 뜻이다. 실제 요청 전체의 수집 여부는 알 수 없다.

저장소 루트에서 `/usr/bin/python3 -B -m unittest tests.test_agent_evidence_pagination`으로 재현한다.
실제 공급원의 권한 확인 방식과 조회 중단 정책, 운영 한도는 미정이다.
