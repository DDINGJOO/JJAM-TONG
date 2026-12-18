# 공급원을 바꿔도 같은 근거를 읽을 수 있는가?

[#14](https://github.com/DDINGJOO/JJAM-TONG/issues/14)의 [BDD-AGT-004](../features/04-agent-evidence.feature)는 공급원 연결을 교체해도 원본과 접근 제한을 추적할 수 있는지 묻는다.
[기존 예제](agent-evidence-v1.json)에서 배포 전후 지연을 조사한 결과를 기준으로 삼았다.

[합성 시험](../../tests/test_agent_evidence_conversion.py)의 `grouped()`는 출처별로 기록을 묶고 세계 협정시(UTC)와의 시차를 적는다.
`stream()`은 각 기록에 출처를 넣고 1970년 1월 1일 0시 UTC부터 지난 초를 정수로 적는다.
각 입력의 기록 순서를 바꾼 뒤 변환해도 다음 결과를 얻었다.

- 요청 실행 두 건, 구성 관리 데이터베이스(CMDB)의 자산 한 건, 보안 정보 및 이벤트 관리 시스템(SIEM)의 합성 사건 한 건이 기존 예제와 일치했다. 출처, 원본 참조, 버전, 관계, 유효 시각, 수집 시각과 읽기 권한을 대조했다.
- 자산의 수집 시각이 명시적으로 비어 있어 신선도는 미확인으로, 전체 결과는 부분 수집으로 표시했다.
- 이 예제에서는 두 형식의 `a-reader`와 `scope-a`만 각각 `team-a:read`에 대응한다. 권한을 해석할 수 없으면 `authorization-restricted`, 시각이나 원본 정보를 변환할 수 없으면 `unsupported`를 반환했다. 두 경우 모두 앞서 읽은 기록까지 제외했다.

저장소 루트에서 다음 명령으로 재현한다.

```sh
/usr/bin/python3 -B -m unittest discover -s tests -p 'test_agent_evidence*.py'
```

이 시험은 정해진 두 합성 형식과 한 팀의 읽기 범위만 다룬다. 실제 공급원 연동, 권한 집행, 여러 오류가 겹칠 때의 우선순위와 부분 응답 정책은 미결이다.
