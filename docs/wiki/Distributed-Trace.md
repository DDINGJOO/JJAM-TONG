# Java에서 Rust로 보낸 HTTP 요청과 두 빌드 확인

로컬 Java 서버에 HTTP 요청 두 건을 보내면 Java는 각 요청을 처리하며 별도 Rust 서버를 한 번 호출한다. 수집기는 두 요청의 실행 구간을 모두 검증한 뒤, 선택한 요청의 구간 세 개와 두 실행 파일의 빌드 정보를 JSON과 HTML에 담는다. 이 실험은 [#413](https://github.com/DDINGJOO/JJAM-TONG/issues/413)에서 다룬다. [같은 프로세스에서 Rust 함수를 호출하는 실험](Java-Rust-Trace.md)과 별도로 재현할 수 있다.

## 합성 예제 실행

macOS 또는 Linux에서 Python 3.9 이상, Rust 컴파일러, JDK(Java 개발 도구) 17 또는 21을 사용한다. 신뢰하는 JDK의 절대 경로를 환경 변수 `JAVA_HOME`으로 내보내고 저장소 루트에서 실행한다. rustc가 PATH에 있어야 한다. 이 문서의 명령은 macOS와 rustc 1.85.1에서 검증했다.

```sh
sh experiments/distributed/demo.sh 1
sh experiments/distributed/demo.sh 2
```

스크립트는 실행마다 개인 임시 디렉터리를 만들고, 합성 앱을 빌드한 뒤 생성한 파일의 지문으로 승인 명세를 만든다. 터미널에 출력된 `result.html`을 브라우저에서 열고 `result.json`과 함께 확인한다. 선택 1의 응답은 HTTP 204, 선택 2의 응답은 HTTP 503이다. 두 실행 모두 근거가 일치하면 JSON에는 `MATCHED`, 화면에는 ‘실행 근거 일치’가 표시된다. 스크립트가 남긴 디렉터리에는 승인 명세와 빌드도 들어 있다.

- 보고서에서 Java 서버, Java HTTP 클라이언트, Rust 서버 순으로 상태 코드와 경과 시간을 읽는다. 각 구간의 식별자를 펼쳐 하위 구간의 부모 ID가 바로 위 구간의 ID와 같은지 확인한다. Java 서버의 부모 ID는 선택한 요청에서 수집기가 Java로 보낸 `traceparent` 헤더의 부모 구간 ID다.
- ‘승인 명세와 두 실행 파일의 지문 확인’을 펼쳐 Java 실행 파일(JAR)과 Rust 실행 파일의 SHA-256 지문을 확인한다. HTTP 오류 응답은 페이지 상단과 각 구간에서 상태 코드로 확인할 수 있다.
- 키보드로 요약 줄에 초점을 옮겨 구간과 빌드 정보를 펼칠 수 있다. 좁은 화면에서는 긴 지문이 줄바꿈된다.

## 다른 앱에서 같은 연결을 확인하려면

Java가 Rust로 동기 GET 요청을 한 번 보내는 구조가 필요하다. 두 프로세스의 표준 출력은 수집 전용이므로 일반 로그를 섞으면 안 된다. 수집기는 표준 오류를 버린다. 두 프로세스 모두 요청 두 건을 처리한 뒤 정상 종료해야 한다.

[Java 계측 코드](../../jjamtong/sdk/java/http-trace/src/main/java/io/jjamtong/httptrace/HttpTrace.java)와 [Rust 계측 코드](../../jjamtong/sdk/rust/http_trace.rs)는 앱과 함께 빌드한다. [합성 앱](../../experiments/distributed/)에서 Java 핸들러와 Rust HTTP 서버에 연결하는 방법을 확인할 수 있다. 수집기는 현재 계정이 소유하고 다른 계정에 권한이 없는 디렉터리에서 파일명만 받는다. 앱은 실행 계정의 권한으로 실행되므로 신뢰하는 앱과 승인 명세만 넣는다.

승인 명세에는 `format` 값 `distributed-http-v1`과 `java`, `rust` 항목이 필요하다. 두 항목에는 각각 `buildId`, 실행 파일의 `sha256`, 요청 경로인 `route`를 넣는다. `--sha256`에는 별도의 신뢰할 수 있는 경로에서 받은 승인 명세 지문을 지정한다. Java JAR은 필요한 앱 클래스가 자체에 들어 있는 실행 JAR이어야 한다.

아래 예에서 `repo`는 저장소의 절대 경로이고, `approval_sha256`은 승인 명세의 지문이다. 입력 세 파일이 들어 있는 개인 디렉터리에서 실행한다.

```sh
PYTHONPATH="$repo" python3 -m jjamtong.collectors.trace_ingest.distributed \
  --approval approved.json --sha256 "$approval_sha256" \
  --jar front.jar --rust edge --select 2 --report result.html
```

`--select 2`를 지정해도 수집기는 두 요청을 모두 검증하고 두 번째 결과만 표시한다. 수집기의 표준 출력은 JSON 형식이다. 이전 실행에서 만든 HTML은 검증을 시작할 때 미완료 상태로 바뀌고, 최종 결과가 나오면 같은 경로에 발행된다. 실행이 중단되거나 근거가 맞지 않으면 해당 상태와 판정 사유를 표시한다. 다른 프로그램이 작성한 HTML은 보존한다.

## 수집기가 확인하는 근거

수집기는 승인 명세와 두 파일의 바이트에서 각각 SHA-256 지문을 계산한다. 승인한 바이트의 사본은 개인 디렉터리에 쓰기 권한 없이 두고 실행이 끝나면 파일 식별 정보와 바이트를 다시 확인한다.

Java는 핸들러와 계측 클래스가 같은 JAR에서 로드됐는지 확인하고 JAR 지문을 보낸다. Rust가 보내는 값은 현재 실행 파일의 장치 번호와 파일 번호다. 수집기는 두 번호를 승인 지문을 확인한 Rust 사본과 대조한다.

Java와 Rust는 각각 운영체제가 고른 IPv4 루프백 포트를 사용한다. 수집기는 요청마다 새 추적 ID를 만들고, Java는 클라이언트 구간의 ID를 `traceparent` 헤더에 넣어 Rust에 전달한다. 이 구현이 받는 [W3C 추적 문맥](https://www.w3.org/TR/trace-context/)은 버전 `00`, 소문자 16진수로 표현한 0이 아닌 추적·부모 ID, 샘플링 플래그 `01`이다. 두 요청에는 실행마다 새로 발급하는 별도의 수집 세션 ID도 함께 전달한다.

수집기는 두 응답의 추적 문맥과 HTTP 상태 코드를 관측 기록과 대조한다. 다른 요청·세션·부모·빌드가 기록됐거나 구간이 빠지거나 중복되면 연결을 거절한다. 각 구간의 시간은 해당 프로세스의 단조 시계에서 잰 경과 시간이다. Java 서버 구간에 Java 클라이언트 구간이 포함된다. 그 클라이언트 구간에는 Rust가 응답을 보내기 직전까지 잰 서버 구간이 포함된다. 두 프로세스의 시각을 동기화하거나 세 구간의 시간을 합산하지 않는다.

지원 범위는 개인 작업 공간에서 직접 계측한 두 프로세스 사이의 동기 HTTP 한 홉이다. 요청·응답 본문은 수집하지 않는다. 운영 수집기, 여러 호스트, 비동기 전파와 기존 프레임워크 자동 계측은 범위 밖이다.

## 응답 오류와 근거 불일치를 구별하는 법

macOS에서 JDK 17·21과 Rust 1.85.1로 실행한 예제의 결과다.

| 조건 | 화면 | JSON 판정 |
| --- | --- | --- |
| 첫 번째 요청 | HTTP 204 | `MATCHED` |
| 두 번째 요청 | HTTP 오류 응답 503 | `MATCHED` |
| [별도 반례 시험](../../tests/test_distributed_trace.py#L183)에서 승인 명세 지문 불일치 | 실행 근거 불일치 | `MISMATCH` · `approval-digest` |

503은 서비스의 오류 응답이다. 해당 응답을 돌려준 구간과 빌드의 근거가 일치하면 추적 결과는 `MATCHED`로 남는다.

## 회귀 시험

```sh
python3 -m unittest discover -s tests -p 'test_distributed_trace.py' -v
REQUIRE_DISTRIBUTED_HTTP=1 python3 -m unittest discover -s tests -p 'test_distributed_trace.py' -v
```

[회귀 시험](../../tests/test_distributed_trace.py)은 승인 지문과 두 파일의 불일치, 채널의 누락·중복·오연결, 보고서 교체를 검사한다. 루프백을 열 수 있는 환경에서는 합성 앱 두 개를 실행해 204와 503을 확인하고, 같은 파일에 다른 승인 경로를 지정해 다시 실행한다. 루프백을 열 수 없을 때 기본 명령은 실제 HTTP 시험을 건너뛴다. 두 번째 명령은 해당 시험을 반드시 실행해 판정할 때 사용한다.
