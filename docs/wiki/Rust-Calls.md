# 승인한 Rust 빌드에서 호출 후보 찾기

[실험 #408](https://github.com/DDINGJOO/JJAM-TONG/issues/408)에서 Rust 함수 하나를 골라 같은 크레이트의 어느 함수로 직접 이어질 수 있는지 조회한다. 크레이트는 Rust 컴파일의 단위다. 조회 결과는 컴파일러가 출력한 LLVM 중간 표현(IR)에 남은 정적 후보다. 실제 요청에서 어느 경로가 실행됐는지는 별도의 실행 기록으로 확인해야 한다.

## 승인한 파일과 시작 함수를 지정한다

저장소 루트에서 오프라인으로 실행한다. 다음 예제에서 `CRATE_ROOT`는 승인할 소스의 루트 파일, `IR`은 로컬에 저장할 산출물의 경로다. `--crate-name`은 빌드할 크레이트 이름으로 지정한다. 아래 명령은 외부에서 호출하는 함수를 내보내는 라이브러리를 `cdylib` 유형으로 컴파일한다. 라이브러리의 IR까지만 생성하며 네이티브 라이브러리를 링크하거나 로드하지 않는다.

```sh
rustc -vV
rustc "$CRATE_ROOT" --crate-name sample --crate-type cdylib \
  --edition=2021 --emit=llvm-ir -Copt-level=0 -Ccodegen-units=1 -Clto=off \
  -Cdebuginfo=1 -Csymbol-mangling-version=v0 -Cpanic=abort -Coverflow-checks=off \
  -o "$IR"
shasum -a 256 "$IR"
```

승인 담당자는 rustc 1.85.1과 위 설정으로 파일 하나를 생성했는지 확인하고, SHA-256 지문과 빌드 ID, 소스 리비전을 함께 기록한다. 조회할 때 `PIN`, `BUILD`, `REVISION`에는 승인 기록에서 받은 값을 지정한다. `REVISION`은 전체 소스 커밋의 소문자 16진수 40자리 또는 64자리다. 조회기는 읽은 IR의 지문과 컴파일러 버전을 대조하고, IR에 적힌 대상 플랫폼을 결과에 남긴다. 빌드 ID와 소스 리비전은 승인 기록에서 가져온 값이며, IR만으로 원본 커밋을 증명할 수 없다. 원본 IR에는 소스 경로와 문자열 상수가 들어갈 수 있으므로 승인 범위 안에서 보관한다.

```sh
python3 -B -m jjamtong.tools.rust_call_graph \
  --ir "$IR" --sha256 "$PIN" --build "$BUILD" --revision "$REVISION" \
  --entry-symbol "$ENTRY_SYMBOL" --max-depth 4
```

`ENTRY_SYMBOL`에는 IR의 `@`를 뺀 심벌(컴파일러가 함수를 구별하는 이름)을 넣는다. `--entry-name`으로 바꾸면 디버그 정보에 기록된 함수 이름을 정확히 비교한다. 예를 들어 `sample::arithmetic::score`처럼 모듈을 포함해 지정할 수 있다. 같은 짧은 이름으로 조회한 결과가 여럿이면 `AMBIGUOUS`와 최대 20개 후보를 돌려준다. 지정한 심벌이 있어도 같은 크레이트에 속하는지 확인할 수 없으면 UNSUPPORTED와 사유 코드 ENTRY_OWNERSHIP을 반환한다.

## 직접 호출 후보와 미해결 호출을 구분한다

- `directCandidates`는 같은 크레이트의 정의에 심벌이 정확히 일치한 직접 호출이다. [재귀 시험](../../tests/test_rust_call_graph.py)의 JNI_SOURCE는 Java에서 호출할 함수를 내보내는 합성 코드다. 이 시험에서 `Java_Lab_score → score → adjust`와 자기 자신을 호출하는 `score → score`가 확인됐다. 이 재귀는 [별도 실행 시험 #409](https://github.com/DDINGJOO/JJAM-TONG/issues/409)의 코드에는 없다. `site`는 호출자 IR에서의 호출 명령 순번이다. 함수 노드의 ID로 연결하며 소스 위치와 원문은 출력하지 않는다.
- `unresolvedCalls`는 함수 포인터(`INDIRECT_CALL`), 선언만 있는 대상(`DECLARATION_ONLY`), 다른 크레이트의 정의(`OUTSIDE_CRATE`), 소속을 확인할 수 없는 정의(`UNKNOWN_OWNERSHIP`), 그 밖에 확인하지 못한 피호출 대상을 표시한다. LLVM 내장 함수는 조회에서 제외한다. 소속 식별자가 없는 사용자 지정 심벌은 외부에 공개한 일반 함수에 한해 판별한다. 여러 타입에 쓰는 제네릭 함수는 내부 호출 후보에서 제외한다. 다른 크레이트가 같은 이름과 심벌을 지정할 수 있어 타입 인자가 있는 정의만으로는 소속을 확정할 수 없다.
- [조회 도구](../../jjamtong/tools/rust_call_graph.py)에서 조회 깊이의 기본값은 4단계이며 0~32로 지정할 수 있다. 함수 수는 기본 128개, 최대 2,048개다(`--max-nodes`). 직접 호출 후보와 미해결 호출의 합계는 기본 512개, 최대 8,192개다(`--max-calls`). 상한 때문에 결과를 생략하면 `limitsReached`에 해당 상한을 표시한다.
- `FOUND`는 조회한 범위에 미해결 호출이나 상한으로 생략한 결과가 없다는 뜻이다. 호출 후보가 없는 함수도 선택할 수 있다. `PARTIAL`은 미해결 호출이 있거나 설정한 상한에 걸려 결과 일부가 생략됐다는 뜻이다. 두 상태의 종료 코드는 0이다. 입력 지문이 다르면 `MISMATCH`, 시작 함수나 입력 파일을 찾지 못하면 `UNKNOWN`, 형식이나 컴파일러가 지원 범위를 벗어나면 `UNSUPPORTED`를 반환한다. 이 상태들과 `AMBIGUOUS`, 잘못된 인수(`INVALID`)의 종료 코드는 2다.

입력은 위 설정으로 만든 최대 16 MiB의 텍스트 IR 한 개다. 이 형식에서 확인한 같은 크레이트의 직접 호출만 탐색한다. 최적화로 인라인되어 사라진 호출, 여러 코드 생성 단위의 결합, Cargo 운영 빌드 전체, 링크 후의 호출, JNI 건너편 Java 경로와 런타임 호출에는 별도 근거가 필요하다. 별칭과 복합 피호출 값도 따라가지 않는다. `observation`은 항상 `NOT_COLLECTED`다.

## macOS에서 rustc 1.85.1로 재귀 호출을 확인했다

다음 명령으로 호출 그래프 시험 10건을 실행했다. 재귀 시험은 합성 코드를 직접 컴파일하므로 별도 소스 파일을 준비하지 않아도 된다.

```sh
python3 -B -m unittest discover -v -s tests -p test_rust_call_graph.py
```

[합성 시험](../../tests/test_rust_call_graph.py)은 지정된 rustc로 JNI 예제와 배치가 다른 크레이트를 컴파일하고 CLI로 조회한다. 다단계·재귀 호출, 동명 함수 선택, 간접 호출, 순회 상한과 지문 불일치를 확인한다. PATH에 rustc 1.85.1이 없다면 `JJAMTONG_RUSTC`에 rustc 실행 파일 경로를 지정한다. 시험이 건너뛰어졌다면 컴파일러 연동은 검증되지 않은 상태다.
