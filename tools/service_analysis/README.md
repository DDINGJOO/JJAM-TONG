# 로컬 서비스 소스 탐색

외부 Java 프로젝트를 기동하지 않고 API 경로와 메서드별 정적 호출 후보를 읽는다. [#83](https://github.com/DDINGJOO/JJAM-TONG/issues/83)의 로컬 화면이며, 소스 선언을 실제 빌드·배포·요청 실행의 증거와 구분한다.

## 실행

기존 [Java 분석 도구](../java-call-analysis/README.md)의 캐시된 JavaParser 의존성과 JDK 21을 사용한다. 조회 서버는 기존 [근거 화면](../evidence_web/README.md)의 Python 환경을 재사용한다. 대상 앱이나 Gradle을 실행하지 않는다.

```sh
python3 -m tools.service_analysis.collect \
  --source /path/to/project \
  --output .local/service-page/private/snapshot.json \
  --java-home /path/to/jdk-21 \
  --label local-service

.local/storage-lab/venv/bin/python -m tools.service_analysis \
  --snapshot .local/service-page/private/snapshot.json \
  --port 28742
```

`http://127.0.0.1:28742/service-analysis`에서 읽는다. 기존 서버와 데이터를 바꾸지 않는다. 서버는 시작할 때 분석본 하나를 메모리에 올린다. Git 변경이나 파일 변경을 자동으로 재수집하지 않으므로 다른 분석본을 열려면 수집한 뒤 이 서버를 다시 실행한다. 이 경로의 저장 형태는 로컬 JSON이며 기존 PostgreSQL의 빌드 근거를 대체하지 않는다.

실제 프로젝트의 입력·결과·캡처는 Git에서 제외한 `.local/`에 보존한다. 소스 루트 `src/main/java`를 탐색하며 설정·비밀번호·요청 인수·반환 본문을 수집하지 않는다.

### 화면과 조회 서버의 버전 호환성

[#165](https://github.com/DDINGJOO/JJAM-TONG/issues/165)의 소스 조회 계약은 `jjamtong.service-query.v1`이다. 서버의 Python 코드는 시작할 때 로드되지만 화면 스크립트는 요청할 때 디스크에서 읽는다. 두 파일이 서로 다른 시점의 코드일 수 있으므로 화면은 요청마다 `X-JJAM-TONG-Query-Contract`를 보내고, 응답의 같은 헤더를 확인한 뒤 결과를 사용한다. 기존 요청이나 응답 형식과 호환되지 않는 변경에는 화면과 서버의 계약 번호를 함께 올린다. 소스 스냅샷의 스키마와 Git 리비전은 별도로 기록한다.

서버는 지원하지 않는 계약을 받은 경우와 브라우저의 `Sec-Fetch-Dest: empty` 요청에 계약 헤더가 없는 경우에 HTTP `409`를 반환한다. JSON의 `error`는 `QUERY_CONTRACT_MISMATCH`이며 `serverContract`와 `reason`으로 지원 버전과 거절 이유(`unsupported` 또는 `missing`)를 알 수 있다. 에이전트는 같은 헤더를 보내 호환성을 확인할 수 있다. 브라우저 요청 표시가 없는 기존 클라이언트의 헤더 없는 조회도 계속 지원하며, 이 경우 서버는 클라이언트의 버전을 판정할 수 없다.

현재 화면은 응답에서 계약을 확인할 수 없거나 버전이 다르면 호환성 오류를 표시하고 마지막으로 확인한 근거를 보존한다. 입력 오류는 `INVALID_QUERY`이며, 빈 검색 결과와 파싱 상태는 기존 `matchStatus`와 `snapshot.parseStatus`로 읽는다. 이전 서버와 이전 화면이 모두 이 계약을 지원하지 않으면 불일치를 판정할 수 없다. 적용 범위는 이 소스 조회 서버의 `/api/` 요청이다.

## 수집한 원본과 화면 표시

| 기능 | 의미 |
| --- | --- |
| API 탐색 | 지원하는 HTTP 매핑 선언과 진입 메서드를 연결한다. 경로·HTTP 메서드·컨트롤러·모듈로 검색한다. |
| 메서드 탐색 | 소스 선언을 보존하고 기본 목록에서 생성자·단순 접근자·고립된 비 API 선언을 숨긴다. 전체 보기로 복원한다. 호출 후보가 없는 API는 유지한다. |
| private 선언 표시 | Java `private` 선언의 화면 표시만 전환하며 플랫폼의 조회 권한은 바꾸지 않는다. [#167](https://github.com/DDINGJOO/JJAM-TONG/issues/167)에서는 숨긴 선언을 경유하는 정적 후보 관계를 짧은 점선으로 표시한다. 호출 위치 목록에서 경유 경로 하나와 각 호출의 조건을 확인한다. private 메서드 보기를 켜면 조회 범위에 포함된 원래 후보를 다시 볼 수 있다. |
| 호출 후보 | 깊이·노드·연결 수를 제한해 조회한다. 표시 상한에 따른 생략을 알린다. |
| 호출 조건 | 호출 위치마다 소스에 명시된 분기 문맥과 위치를 읽는다. 실행 사실을 뜻하지 않는다. |

기본 화면의 노이즈를 줄이는 것과 분석 데이터를 버리는 것은 다르다. 수집했지만 숨긴 선언과 분석하지 못한 선언을 구분한다. Lombok이 생성한 접근자처럼 소스에 없는 메서드는 소스 선언 수집으로 확보했다고 표현하지 않는다.

`if (allowed())`의 본문에 있는 호출과 `allowed()` 자체를 평가하는 호출도 구분한다. 전자는 참 분기의 본문에 있지만 후자는 분기를 결정하기 전에 실행된다. 조건에 포함된 문자열·문자·텍스트 블록 리터럴 값은 가린다. 이 정보는 전체 경로의 실행 가능성, 메서드 사이의 논리 조건이나 실제 요청의 분기 결과를 증명하지 않는다.

### 소스 줄 위치

줄은 1부터 센다. 선언 위치는 메서드나 생성자 이름으로, API 경로의 위치는 해당 메서드의 매핑 애너테이션으로 기록한다. 호출 위치는 호출한 메서드 이름이나 객체 생성 구문의 시작이다. 호출 조건의 `line`은 조건식의 시작을 가리킨다. `switch`에서는 해당 `case`나 `default`의 시작을, 선행 조건식이 없는 반복 본문에서는 반복문 시작을 기록한다. 과거 분석본의 줄 값 `0`과 조건의 `line` 누락은 위치 미수집을 뜻한다.

한 타입이나 메서드에서 Spring 매핑 애너테이션을 여러 개 식별하면 경로 판정을 보류하고 `ROUTE_MULTIPLE_MAPPINGS_UNSUPPORTED`를 기록한다. 매핑 하나에 선언된 여러 경로와 HTTP 메서드는 지원한다. Spring MVC에서 여러 매핑을 발견했을 때의 동작은 [Spring Framework의 요청 매핑 문서](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-controller/ann-requestmapping.html)에 설명되어 있다.

메서드 식별자는 모듈, 선언 타입, 이름, 시그니처와 저장소 기준 상대 경로에 연결한다. 같은 선언을 줄만 옮겨도 식별자가 유지된다. 호출 위치 식별자에는 줄과 열이 포함된다. 소스 위치를 읽는 파서는 토큰 범위를 보존하고 주석 연결은 끈다. 타입 조회는 이미 읽은 구문 트리를 재사용한다. 이는 직접 소스 파싱과 타입 조회의 역할을 구분한 [ADR 0009](../../docs/decisions/0009-java-parser-retention.md)의 방침을 따른다.

## 근거와 지원 경계

소스 해시, Git revision과 수정 여부, 수집 시각, 분석 정책과 비용을 기록한다. Java 수집기와 Python 실행 도구의 소스 해시도 남긴다. 이 해시는 실행에 사용한 의존성 바이너리나 대상 빌드의 출처를 인증하지 않는다. 이 식별은 소스 스냅샷이며, 기존 JAR이 이 소스와 일치하거나 배포됐다는 증거가 아니다. Spring의 빈 선택·프록시·리플렉션·동적 라우트와 실행 대상을 확정하지 않는다. 정상 추상 선언, 외부 호출 경계, 해석하지 못한 호출과 파싱 실패를 구분한다.

Repository 선언까지 해석한 관계와 실제 DB 접근은 별개다. Spring Data의 생성 구현이나 상속한 외부 메서드, Lombok 생성 코드를 소스 분석으로 완전히 확보했다고 주장하지 않는다. SDK를 필수로 도입하지 않으며 실제 등록 라우트·실행 증거·정확한 빌드와의 결합은 별도 검증 대상이다.

## 검증

```sh
.local/storage-lab/venv/bin/python -m unittest \
  tools.service_analysis.test_workspace \
  tools.service_analysis.test_collector_contract \
  tools.evidence_web.test_workspace -v
node tools/evidence_web/test_graph_view.cjs
node --test tools/evidence_web/test_method_search_view.cjs
node --check tools/evidence_web/static/service.js
node --check tools/evidence_web/static/prototype.js
```

합성 소스의 예상 API·오버로드·private·분기 조건을 수집 결과와 대조하고, 실제 브라우저에서 선택·검색·필터 복원과 데스크톱·모바일 화면을 확인한다. 분석 시간·메모리·수집량을 기록하되 정확도나 기업 환경 지원 규모의 보장으로 쓰지 않는다. 정답 집합을 정한 분석 전략 비교는 [#82](https://github.com/DDINGJOO/JJAM-TONG/issues/82)의 범위다.

[#108](https://github.com/DDINGJOO/JJAM-TONG/issues/108)에서는 Amazon Corretto 21.0.11과 JavaParser 3.28.2로 합성 Java 파일 80개, 15,200줄을 비교했다. 기준 커밋 `83d24d18`과 변경본을 각각 별도 JVM에서 `-Xmx2g`로 세 번 실행했다. JVM 실행 순서를 교차했고, 같은 입력의 메서드 ID 2,560개와 호출 연결 2,480개가 일치했다. 줄을 확보한 메서드는 0개에서 2,560개가 되었다.

| 세 번 실행의 중앙값 | 기존 설정 | 토큰 범위 보존 |
| --- | ---: | ---: |
| JVM 기동과 JSON 발행을 포함한 경과 시간 | 0.632초 | 0.625초 |
| 수집기 내부 경과 시간 | 0.506초 | 0.510초 |
| 프로세스 최대 상주 메모리 | 257.38 MiB | 266.83 MiB |
| 스냅샷 크기 | 2,695,138바이트 | 2,763,911바이트 |

이 표는 중복 매핑 처리를 포함한 변경본의 측정이다. 앞선 위치 보존 변경본에서도 같은 입력을 각각 세 번 실행했다. 당시 경과 시간 중앙값은 0.603초에서 0.605초로, 최대 상주 메모리 중앙값은 289.19 MiB에서 269.88 MiB로 변했다. 두 차례의 측정에서 메모리 변화 방향이 달랐다. 이 수치는 단일 합성 입력과 로컬 실행의 관측값이다. 보존한 토큰의 힙 사용량은 별도로 측정하지 않았다.
