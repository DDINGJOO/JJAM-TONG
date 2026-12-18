# 호출 그래프 전략의 동일 입력 비교

같은 합성 Java 프로그램에서 WALA 1.9.0의 **CHA, 0-CFA, 0-1-CFA**가 반환하는 호출 후보와 분석 비용을 비교한다. [상위 비교 과제 #82](https://github.com/DDINGJOO/JJAM-TONG/issues/82)의 첫 실행은 [#131](https://github.com/DDINGJOO/JJAM-TONG/issues/131)에서 관리한다. 기존 제품 분석기의 기본 설정은 바꾸지 않는다.

CHA는 클래스 계층을 바탕으로 호출 후보를 계산한다. 0-CFA는 객체 참조가 가리킬 수 있는 대상을 함께 분석하며, WALA의 0-1-CFA는 객체를 생성한 위치를 구분하는 정책을 사용한다. 이때 0-1-CFA를 호출 이력을 한 단계 구분하는 1-CFA로 해석하지 않는다. WALA의 기본 최적화는 일부 객체를 묶어서 다룬다. [공식 정책 설명](https://github.com/wala/WALA/wiki/Pointer-Analysis)과 설치된 1.9.0 바이너리의 API를 함께 확인한다.

## 먼저 고정하는 조건

- test-engineer가 분석 결과를 읽기 전에 작은 합성 소스와 정답표를 작성한다. 실제 업무 애플리케이션은 사용하지 않는다.
- 입력 배치와 타입 구성이 다른 `flat`, `split` 두 경우를 비교한다. 각 경우의 세 전략은 같은 JAR, 클래스패스, `main` 진입점, 포함 패키지와 리플렉션 추론 제외 정책을 사용한다.
- 알고리즘마다 새 JVM에서 세 번 실행한다. 힙은 1 GiB, 한 번의 실행은 60초로 제한한다. 이 힙 설정은 프로세스 전체 메모리 제한이 아니다.
- 소스 생성·컴파일·실험 도구 빌드는 분석 시간에서 분리한다. 실행 순서, 벽시계 시간, CPU 시간, 최대 상주 메모리(RSS), 원시 그래프와 입력·도구 해시를 보관한다.
- 운영체제 캐시와 다른 작업의 부하는 통제하지 않는다. 이 실험의 짧은 시간 차이로 운영 환경의 속도 순위를 확정하지 않는다.

## 관계와 지표의 의미

평가 대상은 정답표에서 지정한 호출자의 **애플리케이션 메서드 쌍**이다. 생성자와 클래스 초기화는 이 정확도 평가에서 제외하고, 원시 결과에는 보존한다. 여러 호출 위치가 같은 메서드 쌍으로 합쳐질 수 있으므로 호출 위치별 정확도나 실행 순서를 입증하지 않는다.

| 항목 | 판정 |
| --- | --- |
| 맞게 찾은 필수 관계(TP) | 독립 정답표의 필수 관계를 반환했다. |
| 놓친 필수 관계(FN) | 정답표의 필수 관계를 반환하지 않았다. |
| 불가능한 후보(FP) | 합성 입력의 조건에서 불가능하다고 입증한 관계를 반환했다. |
| 미분류 후보 | 필수·불가능 관계 어느 쪽에도 분류하지 못했다. 원본과 부분 판정을 보존한다. |
| 판정 범위 내 정밀도 | `TP / (TP + FP)`다. 분모가 없으면 값을 정하지 않는다. 미분류 후보가 있으면 전체 후보의 정밀도로 해석하지 않는다. |
| 재현율 | `TP / 필수 관계 수`다. 정답표에 없는 구조 전체의 누락률을 뜻하지 않는다. |

관측하지 않은 호출은 불가능한 호출의 증거가 아니다. JavaParser의 인터페이스 선언 해석도 구현체 실행 후보와 다른 근거다. 따라서 선언 관계나 Trace를 이 평가의 TP·FP에 섞지 않는다. 실패·시간 초과·누락된 입력에는 성공한 그래프의 지표를 부여하지 않는다.

## 실행과 검증

이미 설치된 JDK와 `tools/java-call-analysis/target/dependency`의 고정 의존성을 사용한다. 새 패키지를 설치하지 않는다.

```sh
python3 -m unittest discover -s experiments/callgraph_strategy -t . -v
python3 -m experiments.callgraph_strategy.run \
  --java-home /path/to/jdk21 \
  --output .local/callgraph-comparison/run-1 \
  --repetitions 3
```

동일 출력 디렉터리의 과거 결과를 새 실행의 성공으로 사용하지 않는다. 실제 명령·결과와 지원 경계는 [비교 기록](../../docs/experiments/CALLGRAPH-STRATEGY-RESULTS.md)에 남긴다. Spring DI·프록시·프레임워크 콜백·리플렉션, 누락된 빌드 입력, 실제 기업 코드의 수용량은 별도 검증이 필요하다. 이 실험에는 UI 변경과 새 Trace 수집이 없다.

## 호출 문맥 깊이의 후속 비교

[#132](https://github.com/DDINGJOO/JJAM-TONG/issues/132)는 기존 입력·정답표를 유지하고 `NCFA-0`과 `NCFA-1`을 비교한다. 두 정책은 같은 `Util.makeNCFABuilder`의 깊이 인수를 0과 1로 달리한다. 깊이 0은 기본 문맥을 유지하고, 깊이 1은 최근 호출 위치 한 개를 구분한다. 같은 객체 구분 플래그를 사용하더라도 메서드 문맥이 나뉘면 객체 생성 위치의 식별에도 영향이 전파된다.

```sh
python3 -m experiments.callgraph_strategy.run \
  --java-home /path/to/jdk21 \
  --output .local/callgraph-context/run-1 \
  --repetitions 3 \
  --algorithm 0-1-CFA --algorithm NCFA-0 --algorithm NCFA-1
```

`--algorithm`은 순서대로 정책을 선택하며, 지정하지 않으면 기존 `CHA`, `0-CFA`, `0-1-CFA` 세 정책을 실행한다. 중복·알 수 없는 정책은 실행 전에 거부한다. 원시 `analysisPolicy`에는 builder API·런타임 구성 클래스·호출 위치 이력의 깊이·객체 구분 플래그를 기록한다. 적용하지 않는 값은 명시적인 null로 남긴다. 정책과 모순되거나 누락된 메타데이터는 실패로 처리한다. 이 검사는 생산자의 진위나 악의적인 입력 전체를 보증하지 않는다.

[후속 결과](../../docs/experiments/CALLGRAPH-CONTEXT-RESULTS.md)와 [합성 원시 근거](../../docs/experiments/callgraph-context-results.json)는 앞선 결과와 별도로 보존한다. 작은 합성 입력의 판정으로 제품 기본 정책을 확정하지 않는다.
