# Java 요청에서 어느 Rust 함수가 실행됐나

같은 Java 애플리케이션도 로드한 Rust 라이브러리에 따라 다른 결과를 낼 수 있다. Java는 JNI(Java Native Interface)를 통해 같은 프로세스에서 Rust 함수를 호출한다. 합성 앱에 로컬 HTTP 요청 두 건을 보내고, 선택한 한 건의 Java 처리 시간과 Rust 호출 시간을 함께 확인한다. 승인 명세에 `native.functions`를 넣으면 Rust 내부에서 직접 계측한 호출도 순서대로 볼 수 있다. [JNI 수집 #409](https://github.com/DDINGJOO/JJAM-TONG/issues/409) · [내부 함수 수집 #412](https://github.com/DDINGJOO/JJAM-TONG/issues/412)

## 호출 근거가 일치해도 HTTP 요청은 실패할 수 있다

보고서에서 요청 번호와 HTTP 응답 코드를 확인한다. Rust 계측 코드는 begin에서 함수 주소와 경로 검사를 마친 뒤부터 finish에 진입할 때까지 잰다. 하위 작업 시간에는 Java에서 Rust 함수를 호출하는 데 든 시간과 함수 안에서 잰 시간이 모두 들어 있다. Rust 함수의 실행 시간을 다시 더하면 같은 시간이 두 번 계산된다.

‘빌드와 실행 근거 확인’을 펼치면 Java 실행 파일(JAR)과 Rust 라이브러리의 지문(SHA-256)이 나온다. 수집기는 두 파일의 지문을 승인 명세에 적힌 값과 대조한다.

1. 수집기는 대조를 마친 JAR 복사본으로 Java를 실행한다. Java 계측 코드는 핸들러와 RequestCapture 클래스가 모두 이 파일에서 왔는지 확인하고 지문을 다시 계산한다.
2. Java가 Rust 라이브러리 복사본의 지문을 승인 명세와 대조한 뒤 로드한다.
3. Rust 계측 코드는 현재 JNI 함수의 주소로 [로드된 파일과 심벌](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man3/dladdr.3.html)을 조회한다. 심벌은 여기서 외부에 공개한 함수 이름이다. 심벌의 주소가 현재 함수의 주소와 같은지, 파일 경로가 복사본 경로와 같은지 확인한다.
4. 수집기는 실행이 끝나면 라이브러리 복사본을 처음 읽은 바이트와 다시 비교한다.

수집기는 두 요청에서 각각 세션 식별자와 요청 식별자, 승인한 함수 이름을 대조한다. Java 하위 작업은 핸들러 실행 구간 안에 있어야 한다. Rust에서 잰 시간은 Java 하위 작업 시간보다 길 수 없다. 두 언어의 시계에서 읽은 시작 시각은 서로 비교하지 않는다. Rust 내부 호출은 JNI 진입부에서 계측을 시작한 시점을 기준으로 비교한다. 하위 호출은 상위 호출의 시간 범위에 들어가야 하며, 같은 상위 호출을 둔 두 호출은 겹치지 않아야 한다.

- MATCHED는 호출 근거가 일치했다는 뜻이다. 요청 처리 결과는 HTTP 응답 코드로 확인한다. 처리에 실패해 500이 돌아와도 호출 근거는 일치할 수 있다.
- 승인 명세의 지문이 지정한 값과 다르거나 JAR 또는 Rust 라이브러리의 지문이 명세와 다르면 MISMATCH가 나온다. 기록이 누락되거나 중복돼도 일치로 판정하지 않는다. 이때 ‘판정 사유 확인’을 펼치면 수집기가 남긴 사유 코드를 볼 수 있다.

[JNI 회귀 시험](../../tests/test_jni_trace.py)에서는 같은 JAR에 계산 결과가 다른 두 라이브러리를 연결했다. 파일만 바꾸면 실행 전에 거부됐다. 두 번째 파일의 지문을 승인하고 다시 실행하자 호출 근거가 일치했지만, 계산값이 앱의 기대와 달라 HTTP 500이 돌아왔다.

## 합성 앱에서 두 번째 요청 확인하기

macOS에서 Python 3, Rust 1.85.1과 Java 개발 도구(JDK) 17 또는 21을 사용한다. 신뢰하는 JDK의 절대 경로를 환경 변수 JAVA_HOME으로 내보낸 뒤 저장소 루트에서 시작한다. 앱은 실행 계정의 권한을 가지므로 다른 프로그램이 파일을 바꾸지 않는 개인 작업 공간에서 신뢰하는 앱만 실행한다. 아래 명령은 직접 만든 합성 파일에 한해 지문을 바로 계산한다. 다른 앱은 신뢰할 수 있는 경로로 받은 승인 명세의 지문을 사용한다.

```sh
export PYTHONPATH="$PWD"
out=$(mktemp -d)
"$JAVA_HOME/bin/javac" -d "$out/classes" jjamtong/sdk/java/request-capture/src/main/java/io/jjamtong/requestcapture/RequestCapture.java experiments/first_request/Lab.java
rustc --edition=2021 --crate-type=rlib jjamtong/sdk/rust/request_capture.rs --out-dir "$out"
rustc --edition=2021 --crate-type=cdylib --extern request_capture="$out/librequest_capture.rlib" experiments/first_request/lab.rs --out-dir "$out"
cd "$out"
"$JAVA_HOME/bin/jar" --create --file app.jar --main-class Lab -C classes .
printf '{"format":"java-http-pair-v1","buildId":"demo-1","handler":"Lab","route":"/check","buildFingerprint":"%s","native":{"sha256":"%s","symbol":"Java_Lab_score","functions":["score","adjust","fallback"]}}' "$(shasum -a 256 app.jar | cut -d ' ' -f1)" "$(shasum -a 256 liblab.dylib | cut -d ' ' -f1)" > approval.json
python3 -m jjamtong.collectors.trace_ingest first-request --jar app.jar --native-library liblab.dylib --approval approval.json --sha256 "$(shasum -a 256 approval.json | cut -d ' ' -f1)" --report good.html --select 2
```

임시 폴더의 `good.html`을 브라우저에서 열고 `MATCHED`와 ‘요청 2 / 2’를 확인한다. 예제에서 두 번째 요청의 응답은 204다. 호출 표에는 JNI 진입점 `Java_Lab_score` 아래 `score`가 한 번, 그 아래 `adjust`가 두 번 표시된다. `fallback`은 승인 명세에 있지만 예제 입력으로는 실행하지 않아 표에 나오지 않는다. 각 행의 소요 시간에는 해당 호출 안에서 실행한 하위 호출의 시간이 포함된다.

명령의 JSON 출력에서 `native.spans`를 읽으면 실행을 시작한 순서대로 같은 호출을 확인할 수 있다. `spanId`는 요청 안에서 1부터 매긴 순서다. `parentSpanId`가 0이면 상위 호출은 JNI 진입점이다. `offsetNs`는 Rust 계측 시작부터 해당 함수가 시작되기까지 걸린 시간이며, `durationNs`는 함수 안에서 잰 시간이다. 두 출력 모두 선택한 한 요청의 호출만 담는다.

## 다른 앱에 적용할 때

승인 명세와 JAR, Rust 라이브러리는 현재 작업 폴더의 일반 파일이어야 한다. 경로 대신 파일 이름만 지정한다. 보고서도 같은 폴더에 새 이름으로 만들거나 이 도구로 만든 일반 파일을 지정한다. 수집기가 응답 코드와 실행 기록을 대조하는 대상은 HTTP 204와 500뿐이다.

[Java 예제](../../experiments/first_request/Lab.java)처럼 핸들러와 계측 클래스를 같은 JAR에 넣고 `RequestCapture.serve`로 실행한다. 요청마다 핸들러와 같은 스레드에서 `runNative`를 한 번 호출하고 콜백이 받은 두 `long` 값을 그대로 JNI 함수에 전달한다. 이 두 정수가 요청 식별자다.

[Rust 예제](../../experiments/first_request/lab.rs)처럼 Java에서 호출하는 Rust 함수의 주소를 `begin`에 넘기고 작업 직후 `finish`를 호출한다. 수집기가 Java의 일반 표준 출력을 버리므로 Rust 표준 출력에는 수집 기록만 남겨야 한다. 파일 크기 상한은 JAR과 Rust 라이브러리가 각각 32 MiB, 승인 명세가 8 KiB다.

내부 호출을 수집하려면 각 대상 함수의 시작부에서 상위 호출의 `function` 메서드를 호출한다. 이 메서드가 돌려준 가드는 함수가 반환할 때까지 유지한다. `native.functions`에 서로 다른 계측 이름을 1개에서 8개까지 등록한다.

이름 하나의 길이는 최대 64자다. 여러 부분을 `::`로 연결할 수 있다. 각 부분의 첫 글자에는 영문자나 밑줄을 쓰고 이후에는 숫자도 쓸 수 있다.

각 요청에서 같은 이름의 반복 호출을 포함해 1건에서 8건까지 받는다. 승인하지 않은 이름을 계측하면 수집이 미완료로 끝난다. 한도를 넘겼거나 기록이 누락되거나 섞이면 보고서에 판정 사유가 표시된다. 함수 입력, 반환값, 로컬 파일 경로는 내부 호출 기록에 담지 않는다.

`native.functions`를 생략한 기존 승인 명세는 JNI 진입점만 수집한다. Java 전용 앱은 `native` 없이 실행한다. 내부 호출을 요청했는데 해당 기록이 없으면 수집에 실패한다.

판정은 신뢰하는 앱이 직접 계측한 호출에 한정한다. 정적 분석 단계에서 발견한 호출 후보는 이 보고서에 포함되지 않는다. 자동 전수 계측, 비동기 스레드로의 문맥 전달, 다른 서버나 의존 라이브러리의 실행과 소스 연결은 범위 밖이다. 예제의 빌드와 파일 이름은 macOS 기준이다. 수집기는 Linux의 `.so` 입력도 받는다. Windows용 네이티브 수집은 지원하지 않는다.

## 예제 결과 읽기

macOS에서 JDK 17·21과 Rust 1.85.1로 [실행 시험](../../tests/test_jni_trace.py)을 진행했다. 선택한 요청에서 `score`가 `adjust`를 두 번 호출한 기록을 확인할 수 있다. 표에 없는 함수는 실행되지 않았을 수도, 계측에서 빠졌을 수도 있다. 두 요청의 검증이 모두 끝나야 선택한 한 건의 결과가 표시된다.
