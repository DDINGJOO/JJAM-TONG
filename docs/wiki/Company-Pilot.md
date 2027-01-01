# 회사에서 Java SDK를 시험하기 전에

**격리된 개발 환경에서 합성 앱으로 시작한다.** 첫 질문은 “승인한 소프트웨어 개발 도구 모음(SDK)을 받았고, 앱이 실제로 그 파일을 사용했는가?”다. 반입한 파일과 실행한 파일을 따로 확인한다. 실제 회사 서비스에 연결하거나 운영 장애 대응에 쓰는 결정은 보류한다.

## 반입 담당자가 확인할 것

[반입 검증기](../../jjamtong/sdk/java/evidence-contract/release.py)는 배포 폴더 밖에 별도로 설치하고 먼저 신뢰할 수 있는 버전인지 확인한다. Python 3.9 이상을 사용한다. 배포 담당자는 승인할 소스에서 [Java 라이브러리를 빌드](../../jjamtong/sdk/java/evidence-contract/README.md)하고 새 폴더에 다음 두 파일만 복사한다.

- 빌드한 자바 아카이브(JAR)인 `evidence-contract.jar`
- 같은 리비전의 [설치 도구](../../jjamtong/tools/build_inventory/sdk_artifact_receipt.py)인 `sdk_artifact_receipt.py`

이 폴더에서 아래 명령을 실행한다. `CHECKER`는 검증기의 절대 경로다. `REVISION`에는 직접 확인한 소스 커밋 전체를 소문자 16진수 40자리 또는 64자리로 지정한다. `RELEASE`는 영문자나 숫자로 시작하는 128자 이내의 릴리스 ID다. 영문자와 숫자 외에는 `._:/+@-`만 쓸 수 있다.

```sh
python3 -I -S "$CHECKER" describe --release-id "$RELEASE" --revision "$REVISION" > release.json &&
  shasum -a 256 release.json
```

담당자는 명세의 출처, 지원하는 자바 개발 키트(JDK) 버전과 두 파일의 지문을 검토한다. 승인한 명세의 SHA-256 지문과 릴리스 ID는 세 파일과 **다른 신뢰 경로**로 전달한다. 검증기는 입력한 커밋에서 파일을 빌드했는지 증명하지 않는다.

수신자는 세 파일을 변경할 수 없는 전용 폴더에 고정하고 그 안에서 실행한다. 승인 경로로 받은 두 값을 각각 `PIN`과 `RELEASE`에 지정한다. 수신 폴더에서 다시 계산한 지문으로 승인을 대신하지 않는다.

```sh
python3 -I -S "$CHECKER" verify --sha256 "$PIN" --release-id "$RELEASE" --jdk 21
```

종료 코드 0과 `MATCHED`를 모두 확인한다. 표준 출력의 `files`에서 두 지문을 구분한다. `--jdk`는 예정된 실행 버전(17 또는 21)이며 설치된 버전을 검사하지 않는다. 검증기는 명세 원본 바이트와 두 파일만 대조한다. 다른 파일, 도구의 동작, 검사 이후의 변경은 보증하지 않는다.

실패 시 표준 오류의 `reason`을 확인하고 설치를 중단한다. `UNKNOWN`이면 빠진 승인이나 파일을 확인하고, `MISMATCH`이면 전달본과 승인 기록을 대조한다. `INVALID`는 입력을 바로잡고 `UNSUPPORTED`는 형식과 JDK 지원 범위를 확인한다. 원본을 덮어쓰지 않고 새 폴더에서 다시 확인한다.

## 앱 실행부터 장애 조사까지

저장소 루트에서 `JDK17_HOME`과 `JDK21_HOME`을 각각 설정하고 다음 시험을 실행한다. 마지막 소비자 시험이 건너뛰어지면 실행 확인은 미완료다.

```sh
python3 -B -m unittest discover -v -s tests -p test_sdk_release_manifest.py
```

합성 앱 시험은 확인한 JAR을 직접 복사한다. 두 JDK에서 실제 로드한 지문을 비교하며, 앱의 분석 근거가 없으므로 SDK의 연결 판정은 `UNRESOLVED`로 남아야 한다. [설치 도구 실행](Home.md#승인한-java-sdk-jar-연결)은 별도 절차다.

| 단계 | 현재 확인할 수 있는 범위 | 실제 도입 전에 필요한 확인 |
| --- | --- | --- |
| 반입과 복구 | [명세 대조](https://github.com/DDINGJOO/JJAM-TONG/issues/402)와 합성 앱의 로드 지문 | [같은 버전 재설치와 설치 중단 후 기존 버전 보존](https://github.com/DDINGJOO/JJAM-TONG/issues/331) |
| 서비스 식별 | [승인된 Maven 모듈을 등록하고 별도 세션에서 출처 확인](Service-Registration.md) | 원격 저장소 변경의 지속 반영과 권한 회수 검증 |
| 첫 요청 조사 | [직접 계측한 Java 앱에서 두 요청 중 하나를 골라 빌드와 대조](../../jjamtong/collectors/trace_ingest/README.md#로컬-요청-두-건에서-하나를-골라-조사하기) | 기존 수집기의 Psycopg 설치, [저장소 초기화와 읽기 권한 분리](https://github.com/DDINGJOO/JJAM-TONG/issues/332), 상시 수집 검증 |
| 배포와 자산 | [합성 자료로 배포 시점별 Pod와 노드 대조](Deployment-Assets.md) | 실제 클러스터의 읽기 권한과 수집 누락 확인 |
| 운영 | [기업 환경의 요구사항](../requirements/ENTERPRISE.md)을 정리한 단계 | 조직 간 조회 차단, 권한 회수와 감사 기록, 수집 중단 후 복구를 검증하고 계측 전후의 지연과 자원 사용량을 비교 |

같은 요청을 앱에서 실행한 뒤 읽기 전용 계정으로 빌드와 배포까지 추적할 수 있어야 한다. 다른 조직의 자료가 보이거나 누락된 구간을 성공으로 표시하면 시험을 중단한다. 실서비스 적용 전에 담당자와 허용할 지연·유실 범위 및 복구 시간을 합의한다.

## 백엔드의 일부를 Rust로 만들 때

[Cargo 워크스페이스 발견](../requirements/BUILD-INVENTORY.md#rust-코어와-실행-프로그램-구분하기)으로 코어 라이브러리를 참조하는 패키지와 실행 프로그램 후보를 확인한다. 한 패키지에 두 종류가 함께 있을 수 있다. [#406](https://github.com/DDINGJOO/JJAM-TONG/issues/406)에서 확인하는 범위는 선언 관계까지다.

[승인한 Rust 빌드에서 호출 후보 찾기](Rust-Calls.md)에서는 로컬 컴파일러의 산출물에서 시작 함수를 골라 같은 크레이트 안의 직접 호출 후보와 미해결 호출을 구분한다.

- Java와 같은 프로세스에서 코어를 사용한다면 실제로 로드한 네이티브 라이브러리의 지문과 언어 간 호출 경계를 따로 확인해야 한다.
- 별도 프로세스로 운영한다면 실행 파일과 배포를 식별하고, 양쪽에서 관측한 같은 요청을 대조해야 한다.

위의 Java 요청 시험은 Rust 실행을 계측하지 않는다.
