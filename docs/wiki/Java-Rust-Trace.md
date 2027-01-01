# Java 요청에서 어느 Rust 함수가 실행됐나

같은 Java 애플리케이션도 로드한 Rust 라이브러리에 따라 다른 결과를 낼 수 있다. [#409](https://github.com/DDINGJOO/JJAM-TONG/issues/409)에서는 로컬 HTTP 요청 두 건을 보내고, 그중 한 건의 Java 처리 시간과 Rust 함수 안에서 측정한 시간을 함께 확인한다. Java는 JNI(Java Native Interface)를 통해 같은 프로세스에서 Rust 함수를 호출한다.

## 호출 근거가 일치해도 HTTP 요청은 실패할 수 있다

보고서에서 요청 번호와 HTTP 응답 코드를 확인한다. Rust 계측 코드는 begin에서 함수 주소와 경로 검사를 마친 뒤부터 finish에 진입할 때까지 잰다. 하위 작업 시간에는 Java에서 Rust 함수를 호출하는 데 든 시간과 함수 안에서 잰 시간이 모두 들어 있다. Rust 함수의 실행 시간을 다시 더하면 같은 시간이 두 번 계산된다.

‘빌드와 실행 근거 확인’을 펼치면 Java 실행 파일(JAR)과 Rust 라이브러리의 지문(SHA-256)이 나온다. 수집기는 두 파일의 지문을 승인 명세에 적힌 값과 대조한다.

1. 수집기는 대조를 마친 JAR 복사본으로 Java를 실행한다. Java 계측 코드는 핸들러와 RequestCapture 클래스가 모두 이 파일에서 왔는지 확인하고 지문을 다시 계산한다.
2. Java가 Rust 라이브러리 복사본의 지문을 승인 명세와 대조한 뒤 로드한다.
3. Rust 계측 코드는 현재 JNI 함수의 주소로 [로드된 파일과 심벌](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man3/dladdr.3.html)을 조회한다. 심벌은 여기서 외부에 공개한 함수 이름이다. 심벌의 주소가 현재 함수의 주소와 같은지, 파일 경로가 복사본 경로와 같은지 확인한다.
4. 수집기는 실행이 끝나면 라이브러리 복사본을 처음 읽은 바이트와 다시 비교한다.

수집기는 두 요청에서 각각 세션 식별자와 요청 식별자, 승인한 함수 이름을 대조한다. Java 하위 작업은 핸들러 실행 구간 안에 있어야 한다. Rust에서 잰 시간은 Java 하위 작업 시간보다 길 수 없다. 두 언어의 시계에서 읽은 시작 시각은 서로 비교하지 않는다.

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
printf '{"format":"java-http-pair-v1","buildId":"demo-1","handler":"Lab","route":"/check","buildFingerprint":"%s","native":{"sha256":"%s","symbol":"Java_Lab_score"}}' "$(shasum -a 256 app.jar | cut -d ' ' -f1)" "$(shasum -a 256 liblab.dylib | cut -d ' ' -f1)" > approval.json
python3 -m jjamtong.collectors.trace_ingest first-request --jar app.jar --native-library liblab.dylib --approval approval.json --sha256 "$(shasum -a 256 approval.json | cut -d ' ' -f1)" --report good.html --select 2
```

명령으로 만든 임시 폴더의 good.html을 브라우저에서 열고 MATCHED와 ‘요청 2 / 2’를 확인한다. 두 번째 요청의 응답은 204이고 실행한 함수는 Java_Lab_score다. 이 기록만으로는 내부 함수 score와 adjust가 실행됐는지 알 수 없다.

## 다른 앱에 적용할 때

승인 명세와 JAR, Rust 라이브러리는 현재 작업 폴더의 일반 파일이어야 한다. 경로 대신 파일 이름만 지정한다. 보고서도 같은 폴더에 새 이름으로 만들거나 이 도구로 만든 일반 파일을 지정한다. 수집기가 응답 코드와 실행 기록을 대조하는 대상은 HTTP 204와 500뿐이다.

[Java 예제](../../experiments/first_request/Lab.java)처럼 핸들러와 계측 클래스를 같은 JAR에 넣고 RequestCapture.serve로 실행한다. 요청마다 핸들러와 같은 스레드에서 runNative를 한 번 호출하고 콜백이 받은 두 long 값을 그대로 JNI 함수에 전달한다. 이 두 정수가 요청 식별자를 나타낸다. [Rust 예제](../../experiments/first_request/lab.rs)처럼 Java에서 호출하는 Rust 함수의 주소를 begin에 넘기고 작업 직후 finish를 호출한다. Java의 일반 표준 출력은 버린다. Rust 표준 출력에는 수집 기록만 보낸다. 요청 식별자는 기록하지만 예제 함수의 계산 입력과 반환값은 기록하지 않는다. JAR과 Rust 라이브러리는 각각 32 MiB까지, 승인 명세는 8 KiB까지 받는다.

판정은 계측 코드가 실행 내용을 그대로 기록한다는 전제에 의존한다. 별도 서버 간 통신, 비동기 호출, 추가로 불러오는 의존 라이브러리와 소스까지의 연결은 확인하지 않는다. Linux용 .so 입력 경로는 있지만 여기서 실행한 환경은 macOS다. Windows용 네이티브 수집은 지원하지 않는다.
