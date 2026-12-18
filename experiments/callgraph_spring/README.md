# Spring API 시작점의 호출 후보 비교

이 실험은 같은 API 메서드를 분석 시작점으로 지정한 뒤, Spring이 주입한 객체와 프록시의 관계를 모델링하지 않았을 때 생기는 누락을 비교한다. 전체 Spring 시작 과정이나 제품의 범용 Spring 지원을 검증하는 도구는 아니다. 상위 비교는 [#82](https://github.com/DDINGJOO/JJAM-TONG/issues/82), 이번 작업은 [#133](https://github.com/DDINGJOO/JJAM-TONG/issues/133)이다.

독립적으로 작성한 작은 합성 입력만 실행한다. 실제 앱의 업무 코드와 빌드는 실행하지 않는다. Spring 의존성은 이미 별도 대상에서 사용한 JAR을 명시적으로 제공하며, 이 실험을 위해 새 의존성을 내려받거나 제품 의존성에 추가하지 않는다.

CHA는 타입 계층으로 호출 후보를 확장한다. 0-1-CFA는 객체의 할당 위치를, NCFA-1은 호출 위치의 문맥을 구분하는 WALA의 서로 다른 정책이다. 자세한 설정은 [앞선 문맥 비교](../../docs/experiments/CALLGRAPH-CONTEXT-RESULTS.md)를 따른다. 이번에는 세 정책에 같은 API 시작점과 클래스패스를 제공한다.

정적 후보와 실제 실행의 양성 관계를 구분한다. 실제 Spring 실행에서 확인하지 않은 관계는 불가능하다고 판정하지 않는다. 프록시를 거친 논리적 연결과 직접 호출 쌍도 같은 지표로 합치지 않는다. 독립적으로 불가능함을 입증한 관계의 집합이 없으면 정밀도 순위를 제시하지 않는다.

실행 명령과 실제 측정값, 실패 및 지원 공백은 [결과 문서](../../docs/experiments/SPRING-CALLGRAPH-BOUNDARIES.md)에 기록한다. 제품의 기본 호출 그래프 정책과 사용자 화면은 이 실험에서 바꾸지 않는다.

## 주입 근거 입력의 형식 검사

[#137](https://github.com/DDINGJOO/JJAM-TONG/issues/137)의 작은 검사기는
[#136](https://github.com/DDINGJOO/JJAM-TONG/issues/136)의 고정된 초안 JSON을
읽는다. 이 도구는 Spring 소스를 추출하거나 컨테이너를 기동하지 않는다. 소스와
명시 설정에서 나온 선언 후보가 하나인지, 모듈·설정 매핑·프로필·팩터리 매개변수의
구조가 계약에 맞는지만 판정한다. 따라서 `resolved`는 런타임 빈 선택이나 실제 호출
사실이 아니다. 프로필 누락·복수 후보·지원하지 않는 프록시나 조건부 등록은 선택을
만들지 않는 비성공 결과로 남는다.

계약의 JSON 블록을 별도 입력 파일로 저장한 뒤 실행한다. 성공하면 표준 출력에
`valid: true`, 사례별 상태와 입력 SHA-256을 JSON으로 출력하고 종료 코드 0을 쓴다.
계약 위반이나 비성공을 성공으로 가장한 입력은 이유가 든 JSON과 종료 코드 1을 낸다.
JSON 구문 오류나 파일 읽기 오류는 오류 JSON과 종료 코드 2를 낸다.

```sh
mkdir -p .local
python3 - <<'PY'
import json
import re
from pathlib import Path

text = Path("docs/experiments/SPRING-INJECTION-EVIDENCE-CONTRACT.md").read_text(encoding="utf-8")
match = re.search(r"## 기계 확인 가능한 합성 사례.*?```json\n(.*?)\n```", text, re.S)
Path(".local/spring-injection-contract.json").write_text(match.group(1), encoding="utf-8")
PY
python3 -m experiments.callgraph_spring.injection_evidence .local/spring-injection-contract.json
python3 -m unittest tests.test_spring_injection_evidence -v
```

이는 합성 입력 계약의 회귀 검사일 뿐 범용 Spring 지원, WALA 모델, 실제 대상 앱의
빌드·실행, API 호출 누락 또는 비용 비교를 입증하지 않는다.

```sh
python3 -m experiments.callgraph_spring.run \
  --java-home /path/to/jdk21 \
  --spring-dependencies /path/to/existing-spring-jars \
  --output .local/spring-comparison/new-run \
  --repetitions 3
```

실제 Spring 실행은 메서드에 들어갈 때 `StackWalker`로 기록한 호출 쌍을 독립 정답표와 대조한다. 단순 로그 문자열의 개수로 성공을 판정하지 않는다. API의 정확한 시작 메서드가 확인된 경우에는 해결한 호출이 0건이어도 미해결 근거를 보존한다. 빈 파일·잘못된 정책·없는 시작점과는 구분한다. 프록시 입력은 API로 들어오는 JDK 프록시만 포함하며, 분석은 그 뒤의 구체 메서드에서 시작한다.
