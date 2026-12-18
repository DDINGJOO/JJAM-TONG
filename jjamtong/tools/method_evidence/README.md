# 버전별 메서드 근거 연결 도구

정적 분석 결과와 실제 OTel span을 **지정한 빌드·분석 실행에만 연결하는 로컬 실험 CLI**다. Python 표준 라이브러리만 사용한다. [Java 빌드 계약](../../sdk/java/evidence-contract/README.md)의 다섯 식별 필드를 따르며, 제품 API·인증·보존 서버는 구현하지 않는다.

`span`은 한 작업의 추적 기록이다. 정적 호출 후보와 span의 부모 관계를 따로 보관한다. 부모 관계는 전달된 실행 문맥이며 동기 메서드 호출의 증명으로 바꾸지 않는다.

## 색인 생성과 정확한 이력 조회

저장소 루트에서 실행한다. 경로는 별도 대상 프로젝트에서 만든 실제 입력으로 지정한다.

```sh
python3 -m jjamtong.tools.method_evidence index \
  --analysis "$ANALYSIS_JSON" --manifest "$MANIFEST_JSON" \
  --artifact "$APP_JAR" --sources "$EFFECTIVE_SOURCES" \
  --store .local/method-indexes --run-id analysis-A

python3 -m jjamtong.tools.method_evidence query \
  --store .local/method-indexes --run-id analysis-A \
  --log "$OTLP_LOG" --trace-id "$TRACE_ID" \
  --telemetry-config "$TELEMETRY_CONFIG_SHA256"

python3 -m unittest jjamtong.tools.method_evidence.test_evidence -v
```

색인을 만들 때 실제 JAR·소스 파일 해시와 clean 상태의 빌드 manifest를 대조한다. manifest는 빌드 정보를 담은 외부 파일이다. 다섯 필드는 `repository`, `revision`, `build`, `module`, `artifactSha256`이다. 분석 실행 ID, 분석 도구·스키마·설정, 색인 해시도 함께 보관한다. 동일 ID에는 덮어쓰지 않고 완성된 파일을 원자적으로 공개한다. `latest`를 자동 선택하지 않으며, 없는 이력은 `HISTORY_NOT_COLLECTED`로 반환한다.

이 대조는 **호출자가 제공한 manifest와 로컬 파일의 일치**를 확인한다. 빌드 출처를 인증하거나 원격 프로세스가 그 JAR을 실행한다는 사실까지 입증하지 않는다.

## 소스와 바이트코드의 선언 대조

[생성 메서드와 저장소 호출 검증 #85](https://github.com/DDINGJOO/JJAM-TONG/issues/85)에서는 한 분석 실행의 모듈·클래스·메서드 이름·JVM 메서드 서술자(인수와 반환 타입)를 모두 지정한다. 색인을 만들 때 빌드 명세에서 같은 소스 경로가 두 번 나오면 해시가 같아도 거부한다. 파일별 해시와 소스 전체 해시는 같은 파일 목록에서 계산한다.

```sh
python3 -m jjamtong.tools.method_evidence declaration \
  --store .local/method-indexes --run-id analysis-A \
  --module "$MODULE" --class-name "$CLASS" --name "$METHOD" --descriptor "$DESCRIPTOR"
```

JavaParser는 소스를, WALA는 빌드한 바이트코드를 분석한다. 두 분석기가 같은 키에서 본문이 있는 선언(`WITH_BODY`), 추상 선언(`ABSTRACT`), 네이티브 선언(`NATIVE`) 중 같은 종류를 확인하면 `MATCHED`를 반환한다. 한쪽에서만 종류를 확인했거나 두 결과가 다르면 `PARTIAL`, 양쪽 모두 판정할 수 없으면 `UNRESOLVED`, 다른 모듈을 지정하면 `MISMATCH`다. 분석기별로 목록에 없음(`NOT_INDEXED`), 목록 미수집(`NOT_COLLECTED`), 선언 중복(`AMBIGUOUS`), 속성 미확인(`UNKNOWN`)을 구분한다.

선언이 일치해도 그 메서드 안의 호출은 미해결일 수 있다. `callDiagnostics`는 분석기별로 해당 메서드가 호출자인 기록을 네 목록으로 보여 준다.

| 목록 | 확인할 근거 |
| --- | --- |
| `unresolved` | 분석기가 해석하지 못한 호출의 위치와 이유. 대상이 없으면 다른 분석기에서 추정해 채우지 않는다. |
| `excluded` | 분석 범위 밖으로 분류한 호출. 대상이 확인된 경우 그 선언의 식별자를 함께 보여 준다. |
| `danglingCalls` | 분석기가 기록한 호출 중 같은 분석기의 메서드 목록에서 호출자나 대상을 찾을 수 없는 항목. 각각 `CALLER_NOT_INDEXED`, `TARGET_NOT_INDEXED`, 양쪽 모두 없으면 `CALLER_AND_TARGET_NOT_INDEXED`로 표시한다. |
| `ambiguousCalls` | 같은 분석기에서 호출자나 대상의 전체 키에 해당하는 선언이 둘 이상인 호출이다. `callerCount`와 `targetCount`는 각 키와 일치한 선언 수다. |

한쪽 선언이 없고 다른 쪽 선언이 중복되면 같은 호출이 두 목록에 모두 나온다. 두 목록의 건수를 더하면 이런 호출을 두 번 세게 된다. 선언 자체의 일치 여부는 호출 대상의 중복과 별도로 판정한다.

각 목록은 총수(`count`)와 입력 순서대로 최대 20건의 상세 기록(`sites`)을 반환한다. 같은 위치의 반복 호출도 보존한다. `truncated`는 현재 페이지에 전체 기록이 담기지 않았다는 뜻이다. 다음 페이지가 있으면 같은 명령에 `--diagnostic-offset`과 원하는 목록의 `nextOffset` 값을 추가한다. 이 위치는 모든 목록에 공통으로 적용된다. 다음 페이지가 없으면 `nextOffset`은 `null`이다. 위치가 `-1`이면 미상이다. 목록을 수집하지 않았거나 식별자나 위치가 잘못돼 집계할 수 없으면 목록 자체를 `null`로 남긴다.

### 합성 앱에서 선언과 데이터베이스 조회 비교

JDK 21에서 같은 빌드의 소스와 자바 아카이브(JAR)를 분석하고, 실행에 사용한 클래스 3개의 바이트를 JAR 안의 클래스와 대조했다. 직접 작성한 접근자와 비공개 메서드는 양쪽 분석기에서, Lombok 1.18.48이 만든 접근자는 WALA에서만 확인했다. 바이트코드에만 있는 메서드의 생성 원인은 이 결과만으로 판정할 수 없다. Spring Data의 저장소 인터페이스에 직접 선언한 조회 메서드는 두 분석기 모두 추상 선언으로 기록했다. 상속한 `findById`는 JavaParser가 외부 선언으로 분류했고 WALA는 호출 대상을 확정하지 못했다.

실행 시험에서는 Spring Data JPA 3.4.5가 만든 프록시(저장소 호출을 대신 처리하는 객체)를 사용했다. Hibernate 6.6.13.Final의 2차 캐시를 끄고 한 세션에서 시험했다. Hibernate의 SQL 문 준비 횟수와 인메모리 H2 2.2.224 드라이버의 `executeQuery`가 정상 반환한 횟수를 따로 셌다. 같은 시험을 두 번 실행해 매번 아래 결과를 확인했다.

| 한 트랜잭션에서 확인한 동작 | 동작별 조회 횟수 |
| --- | --- |
| 프록시 생성, 객체 동일성 확인, 접근자와 비공개 메서드 호출 | 각각 0회 |
| 같은 키로 `findById` 최초 호출, 같은 영속성 문맥에서 재호출, 문맥을 비운 뒤 재호출 | 차례로 1회, 0회, 1회 |
| 직접 선언한 조건 조회 | 1회 |
| 결과가 없는 키 조회와 조건 조회 | 각각 1회 |

영속성 문맥은 Hibernate가 이미 읽은 객체를 관리하는 범위다. 이 시험에서 같은 메서드를 다시 호출해도 객체가 이 범위에 남아 있으면 새 조회가 발생하지 않았다. 반대로 빈 결과를 얻을 때도 조회가 발생했다. 이 관찰은 합성 앱의 해당 실행에 한정한다. 선언 조회 명령은 실제 실행 횟수를 추정하지 않는다.

## 수집·심벌 판정

OTel Java agent 2.33.1의 `logging-otlp` 출력에서 단일 `ResourceSpans` JSON을 읽는다. 저장 허용 항목은 빌드·계측 설정 식별, trace/span/parent ID, 메서드 이름, 시각, 오류 여부와 span link의 ID다. 인수·반환 본문·SQL·URL·예외 본문은 저장하지 않는다. 독립된 실제 기능 결과와 [원문 근거](../../../docs/experiments/METHOD-OBSERVABILITY-RESULTS.md)를 함께 확인한다.

| 상황 | 반환 의미 |
| --- | --- |
| 빌드 다섯 필드 일치, 지정한 계측 설정 일치 | 수집된 실행 근거를 반환 |
| 빌드가 다름 | `MISMATCH`; 다른 빌드의 메서드로 연결하지 않음 |
| 식별·계측 설정 누락 또는 올바르지 않은 설정 해시 | `UNRESOLVED` |
| 같은 클래스·이름에 선언 후보 하나 | `unique-name-resolved`; descriptor는 이 색인의 유일한 후보에서 유도했음을 표기 |
| 같은 이름의 overload가 여러 개 | `UNRESOLVED_CODE_SYMBOL`; 후보를 남기고 선택하지 않음 |
| 부모 미수집·범위 밖, 저장 상한 초과 | `PARTIAL`; 알려진 이유를 보존 |

OTel은 JVM descriptor, 즉 인수·반환 타입 식별을 이 메서드 span에 넣지 않는다. 관측 상태 `OBSERVED`도 모든 span의 정확한 선언을 알아냈거나 수집이 완전하다는 뜻이 아니다. `symbolStatus`와 독립 기대 호출 수를 함께 확인해야 한다.

메서드에서 Trace 후보를 찾을 때는 선택한 분석기의 선언 목록과 통합 색인을 각각 확인한다. 각 목록에서 클래스와 이름이 일치하는 선언이 하나이고 그 선언의 모듈과 인수·반환 타입까지 요청과 같아야 한다. 한 목록 안에서 같은 선언이 반복되거나 같은 이름에 여러 타입이 있으면 `AMBIGUOUS_CODE_SYMBOL`로 남긴다. 정확한 키를 찾지 못하거나 목록이 없거나 불완전하면 `METHOD_NOT_INDEXED`로 남긴다. 두 경우 모두 후보 조회 상태는 `UNRESOLVED`이며 Trace 식별자를 반환하지 않는다. 두 분석기가 같은 선언을 한 번씩 보고한 경우는 중복으로 세지 않는다.

파일 입력은 10MiB, 조회에 남길 기록은 trace당 기본 100개로 제한한다. 이는 **저장 단계의 제한**이며 앱의 span 생성량·SDK 큐·프로세스 상주 메모리(RSS)를 제한하지 않는다. 기록이 없다는 사실만으로 미실행·sampling·전송 유실의 원인을 판별하지 않는다.
