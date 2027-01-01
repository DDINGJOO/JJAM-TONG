# JJAM-TONG Platform 위키

이 위키는 JJAM-TONG Platform의 목표·요구사항·설계 결정·검증 결과를 정리한다. JJAM-TONG은 **가시성을 자동으로 유지하고, 그 근거로 에이전트와 SRE 담당자의 분석·운영을 돕는 플랫폼**을 목표로 한다. SRE는 서비스의 신뢰성을 관리하는 엔지니어링 활동이다.

현재는 사용자 행동을 시나리오로 정리하는 BDD 방식으로 요구사항을 작성·검토하고, 제한된 비교 실험을 수행하는 단계다. 아래에서 제품 목표, 설계 제안, 채택한 결정, 실제 검증 결과를 구분해 찾아볼 수 있다.

[기능별 작업 배정과 검토](../engineering/AGENT-ORCHESTRATION.md#작업-배정과-책임) · [제품 코드 위치](../../jjamtong/README.md) · [실험 실행과 결과 보관](../../experiments/README.md) · [구조 변경 이슈 #326](https://github.com/DDINGJOO/JJAM-TONG/issues/326)

[도입 프로젝트 버그 제보](https://github.com/DDINGJOO/JJAM-TONG/issues/new?template=adoption-bug.yml) · [제보 방법과 조사 절차](../engineering/BUG-REPORTS.md)

## 분야별 문서

- [Java 요청에서 실행된 Rust 함수 확인](Java-Rust-Trace.md)
- [Java에서 Rust로 보낸 HTTP 요청과 두 빌드 확인](Distributed-Trace.md)

| 분야 | 이 페이지에서 찾을 것 |
| --- | --- |
| [제품 비전과 전체 범위](Product-and-Scope.md) | 왜 만드는가, 누구를 위한 것인가, 코드·인프라·CMDB·SIEM의 구현 범위 |
| [요구사항과 게시판 시나리오](Requirements-and-Scenarios.md) | BDD, 버전별 호출 관계, GitHub 자동 등록, 장애·보안 분석 질문 |
| [아키텍처와 설계 결정](Architecture-and-Decisions.md) | 논리 경계, 버전·근거 계약, 주기 확인과 알림의 비교, 설계 결정 기록(ADR)과 미결 선택 |
| [OSS 조사와 비교 실험](Research-and-Experiments.md) | Backstage·Flux 등 오픈소스 소프트웨어(OSS)의 비교 자료, 재현 방법, 성공·실패·미검증 근거 |
| [로드맵과 기록 규칙](Roadmap-and-Workflow.md) | 에픽·스토리·태스크, 현재 작업, 논의→결정→구현→검증 추적 |

## 처음 읽는 순서

프로젝트를 이해하려면 **제품 비전 → 게시판 시나리오 → 아키텍처**를 읽는다. 기술 선택을 토론하려면 **OSS 조사 → 실험 결과 → 설계 결정**을 읽는다. 작업을 시작하려면 **로드맵과 기록 규칙 → 해당 이슈 → 연결된 명세·근거**를 확인한다.

## 근거를 따라가는 방법

사용자 질문을 [BDD 원본](../requirements/README.md)과 작업 이슈에 연결하고, 대안은 [설계 토론](../DISCUSSIONS.md), 선택은 [ADR](../decisions/0001-reconciliation-baseline.md), 실제 판정은 [실험 결과](../experiments/HYBRID-RESULTS.md)에서 확인한다. 예를 들어 관계 자동 갱신은 [S03 #10](https://github.com/DDINGJOO/JJAM-TONG/issues/10) → [비교 실험 S10 #34](https://github.com/DDINGJOO/JJAM-TONG/issues/34) → ADR 0001 → 결과와 [PR #39](https://github.com/DDINGJOO/JJAM-TONG/pull/39)로 이어진다. 제한된 실험이 통과했더라도 제품 BDD 전체를 검증한 것으로 판단하지 않는다.

SRE 분석 초안의 합성 예제는 요청 지연을 실행 당시 빌드의 코드와 대조하고, 업무 저장과 비동기 알림의 결과를 각각 확인한다. 구간의 중첩 시간과 CPU 미측정, 수집 공백의 표시 방법도 다룬다. [BDD-SRE-001~004](../../specs/features/05-sre-analysis.feature) · [태스크 #18](https://github.com/DDINGJOO/JJAM-TONG/issues/18)

상세 명세·결정·결과의 원본은 저장소 문서이고, 작업 상태의 기준은 [GitHub Issues](https://github.com/DDINGJOO/JJAM-TONG/issues)다. 위키는 이를 연결하는 입구다. [위키 원본과 발행 방법](README.md)에서 갱신 규칙을 확인한다.

Gradle 평가에서 확인한 Java 소스로 특정 커밋의 API와 정적 호출 후보를 조회하는 절차를 로컬에서 재현할 수 있다. [명세 생성과 조회 방법](../../jjamtong/tools/build_inventory/README.md#소유자-gradle-실행에서-java-소스-명세-생성-208) · [#208](https://github.com/DDINGJOO/JJAM-TONG/issues/208)

운영자는 승인한 모노레포 리비전에서 서비스 간 Java 직접 호출 후보와 호출 방향, 분석 출처를 터미널에서 확인할 수 있다. 조회하려면 발행본에 포함된 모든 모듈에 대한 현재 읽기 승인이 필요하다. 발행된 간선 기록이 메서드별 집계와 다르면 조회를 거절한다. 실행 중 실제로 일어난 호출은 미수집으로 표시한다. [실행 방법과 지원 범위](../../jjamtong/tools/service_analysis/README.md#승인한-서비스-간-정적-호출-후보-조회) · [상위 스토리 #6](https://github.com/DDINGJOO/JJAM-TONG/issues/6)

Playground 검증 브랜치에서 실제 GitHub Actions가 생성한 두 커밋의 Gradle 소스 명세를 가져와 API 변경과 버전별 호출 그래프를 확인했다. [정확한 실행의 수집 계약](../../jjamtong/collectors/github_evidence_sync/README.md#특정-actions-실행의-gradle-java-소스를-가져온다) · [#209](https://github.com/DDINGJOO/JJAM-TONG/issues/209)

`watch-gradle`은 지정 브랜치의 새 커밋과 Actions 실행을 발견한다. 검증된 자료를 게시하면 열려 있는 서비스 분석 화면이 갱신된다. Playground에 커밋을 추가로 푸시해 수집기가 실행 ID 입력 없이 발견했고, Actions 실행 중에는 이전 버전을 유지했다. 새 API의 추가와 이전 API의 삭제는 새로고침 없이 표시됐다. [상시 수집 실행 방법](../../jjamtong/collectors/github_evidence_sync/README.md#github-브랜치의-gradle-소스-명세를-계속-수집한다) · [#211](https://github.com/DDINGJOO/JJAM-TONG/issues/211)

로컬 개발 Mac에는 로그인할 때 수집기와 조회 서버를 함께 실행하도록 설정했다. [자동 시작과 상태 확인](../../jjamtong/collectors/github_evidence_sync/README.md#macos-로그인-시-자동-시작) · [#212](https://github.com/DDINGJOO/JJAM-TONG/issues/212)

로컬에서 서비스 이력을 조회할 때는 [서비스·저장소 카탈로그 읽기 계약](../contracts/SERVICE-REPOSITORY-CATALOG.md)을 따르는 `jjamtong.tools.service_analysis.history`를 사용한다. catalog/history/analysis의 고정 snapshot ID·digest·테넌트 범위에서 명시 관계를 읽고, 같은 commit의 다른 build/artifact·같은 build의 재분석·source-only·잘못된 Trace 상위 관계를 정확한 ID로 구분한다. 이 reader는 합성 로컬 입력만 다루며 표시명 추정·원격 수집·조직 인가·cursor·HTTP·전체 이력 화면은 포함하지 않는다. 전체 탐색 요구는 [서비스 이력 요구사항](../requirements/SERVICE-HISTORY.md)에서 이어진다.

소스 관리자는 선택한 커밋에서 허용된 Maven 설정 파일만 내보낸다. 도입 운영자는 체크아웃 없이 별도로 승인된 Git TAR에서 첫 서비스의 Maven 등록 후보와 커밋 근거를 확인할 수 있다. 로컬 명령의 입력과 부분 결과 판정, 독립 QA 재현 절차는 [Maven 모듈 발견 계약](../contracts/LOCAL-MAVEN-DISCOVERY.md)에 있다.

Java 앱 개발자는 [기동 시 빌드 확인](../contracts/LOCAL-JAVA-STARTUP-BUILD.md)에서 승인 명세와 실행 파일을 대조하고 계측 코드에 빌드 식별 정보를 전달하는 방법을 확인할 수 있다.

기존 OpenTelemetry 앱 개발자는 JDK 21과 별도 승인 목록으로 어댑터·버전 근거 계약 및 OpenTelemetry 1.66.0 JAR을 대조한다. Linux와 macOS에서 쓰기를 승인한 프로젝트 루트와 그 바로 아래 만들 새 이름을 지정한다. 설치기는 검증한 JAR을 한꺼번에 공개하며 기존 항목을 덮어쓰지 않는다. 프로젝트 내 위치를 게시까지 보장할 수 없는 별도 하위 폴더에는 설치하지 않는다. 실행 예제는 검증한 JAR의 비공개 사본으로 컴파일하고 실행해 전파 문맥 상태, 어댑터 릴리스와 승인 지문을 표시한다. 승인된 릴리스와 JAR의 릴리스가 다르면 `MISMATCH`를 반환한다. 요청 수집과 자바 가상 머신(JVM) 세션 결속은 별도 범위다. [오프라인 클래스 경로 설치](../../jjamtong/sdk/java/otel-context/README.md#오프라인-클래스-경로-설치) · [버전 근거 스토리 #6](https://github.com/DDINGJOO/JJAM-TONG/issues/6) · [승인 지문 대조 #345](https://github.com/DDINGJOO/JJAM-TONG/issues/345)

## 승인한 Java SDK JAR 연결

Linux, Windows 또는 macOS에서 앱의 프로젝트 루트로 이동한다. 프로젝트 루트와 같은 볼륨에 기존 `lib` 디렉터리가 있어야 하며, 실행 계정에 이 디렉터리의 쓰기·탐색 권한이 필요하다. 비어 있어도 된다. 실행 계정은 프로젝트 루트와 `lib`를 모두 소유해야 한다. Linux와 macOS에서는 그룹이나 다른 계정에 쓰기 권한을 주었거나 확장 접근 제어 목록(ACL)을 설정한 디렉터리에 발행하지 않는다.

쓰기를 승인하는 대상은 실행을 시작할 때 현재 프로젝트에서 연 기존 `lib` 디렉터리다. 도구는 이 디렉터리를 열어 둔 채 그 안에만 파일을 만들고 상위 경로의 권한이나 보호 설정은 바꾸지 않는다. 출력 인수는 `lib`만 허용한다. 기존 파일을 덮어쓰지 않으며, 운영체제별로 다음 조건을 확인한다.

- **Linux**의 개인 작업 공간에서는 `--private-lib`를 사용한다. 아래 셸 예제에서는 먼저 `export SDK_PUBLICATION=private`를 실행한다. 프로젝트와 `lib`를 읽을 수 있어야 한다. 도구는 이름 없는 임시 파일(`O_TMPFILE`)을 우선 사용한다. 이 기능이 없는 OverlayFS에서도 `lib` 안에 임의의 이름으로 소유자만 읽고 쓸 수 있는 임시 파일을 새로 만든다. 권한 거절은 다른 방식으로 재시도하지 않는다. 두 경우 모두 기록한 바이트를 다시 확인한 뒤 커널의 파일 참조(`/proc/self/fd`)를 통해 같은 파일에 최종 이름을 붙인다. 따라서 procfs 접근과 하드 링크 생성이 필요하다. 실패 사유 끝에 `-stage-unconfirmed`가 붙으면 최초 오류에 이어 임시 파일 정리도 확인하지 못했다는 뜻이다. 이때나 강제 종료 후 `.sdk-*.tmp`가 남았다면 실행을 멈추고 소유자와 내용을 확인한 뒤 정리한다. 이 파일은 클래스 경로에 넣지 않는다. Ubuntu의 ext4, tmpfs와 OverlayFS의 병합 마운트에서 직접 시험했다. tmpfs의 내용은 재부팅 후 유지되지 않는다.
- **Windows**의 개인 작업 공간에서는 로컬 NTFS 고정 드라이브와 `--private-lib`를 사용한다. 디렉터리 연결점과 심볼릭 링크 등 경로를 다른 곳으로 연결하는 재분석 지점은 허용하지 않는다. 실행 계정만 변경할 수 있는 작업 공간인지 먼저 확인한다.
- **macOS 로컬 APFS**에서는 `SDK_PUBLICATION`을 설정하지 않거나 `protected`로 지정한다. `--keep-lib-protected`는 도구가 `lib`에 추가 전용 플래그(`uappnd`)를 설정하고, 최종 JAR이 생성됐거나 생성 여부가 불확실하면 명령이 끝난 뒤에도 유지하도록 승인한다. 이 플래그는 파일이 들어 있는 `lib`의 이동과 교체를 막는다. 이미 추가 전용으로 설정된 `lib`에서는 이 옵션을 생략할 수 있다.

Linux와 Windows에서는 설치 이후 소유자의 파일 변경이나 삭제를 막지 않는다. 실행 계정을 공유하거나 이 계정으로 신뢰할 수 없는 프로세스가 동작하는 환경에서는 이 방식을 사용하지 않는다. 실행할 때마다 아래 Java 예제처럼 승인 지문을 다시 대조한다. 자바가 파일 식별자(`fileKey`)를 제공하지 않으면 예제는 실행 후 JAR을 다시 읽어 실행에 사용한 바이트와 비교한다. 같은 내용의 다른 파일로 바뀌었는지는 구분할 수 없다.

Linux나 Windows에서 `PARTIAL`과 `output-unconfirmed`가 표시돼도 최종 JAR이 남아 있을 수 있다. Linux에서 `published-path-unconfirmed-stage-unconfirmed`가 표시되면 경로 확인과 임시 파일 정리가 모두 실패해 최종 JAR과 임시 파일이 함께 남을 수 있다. 파일 위치와 지문을 다시 확인할 때까지 사용을 보류한다.

Linux와 macOS에서 여러 연결 명령이 잠금을 두고 경쟁하면 `output-busy`를 표시한다. 로컬 APFS의 원자적 복제를 사용할 수 없으면 `UNSUPPORTED`를 표시한다.

`SDK_RECEIPT_TOOL`에 [연결 스크립트](../../jjamtong/tools/build_inventory/sdk_artifact_receipt.py)의 위치를, `SDK_JAR`에 받은 자바 아카이브(JAR)의 위치를 지정한다. `SELECTED_RELEASE_ID`는 선택한 릴리스 ID다. `APPROVED_RELEASE_ID`와 `APPROVED_SHA256`에는 별도로 받은 승인 릴리스 ID와 SHA-256 지문을 넣는다. 특정 Python 실행 파일을 쓰려면 `SDK_RECEIPT_PYTHON`에 지정한다. 지정한 변수는 `export`로 셸 환경에 전달한다. 프로젝트 루트에서 다음을 실행한다. macOS의 기본 셸인 zsh에서도 같은 명령을 사용할 수 있다.

```sh
(
  trap ':' INT
  code=0
  "${SDK_RECEIPT_PYTHON:-python3}" -B -c '
import json
import os
import re
import signal
import subprocess
import sys

def report(code, response):
    print(json.dumps(response))
    return code

def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields

def run_cli(command, source, selected, approved, pin):
    # Both processes receive terminal Ctrl-C. Let the CLI report where it stopped.
    signal.signal(signal.SIGINT, lambda *_: None)
    result = subprocess.run(command, stdin=source, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=False)
    if result.returncode == -signal.SIGINT:
        return report(1, {"status": "PARTIAL", "reason": "interrupted"})
    answer = json.loads(result.stdout.decode("utf-8"), object_pairs_hook=unique_fields)
    code = result.returncode
    if (code == 0 and selected == approved and re.fullmatch("[0-9a-fA-F]{64}", pin or "")
            and answer == {"status": "ATTACHED", "path": "lib/evidence-contract.jar",
                           "releaseId": selected, "sha256": pin.lower()}):
        return report(code, answer)
    allowed = {1: ("UNKNOWN", "INVALID", "MISMATCH", "RESTRICTED", "UNSUPPORTED", "PARTIAL"),
               2: ("INVALID",)}
    if (isinstance(answer, dict) and answer.keys() == {"status", "reason"}
            and answer["status"] in allowed.get(code, ())
            and isinstance(answer["reason"], str)
            and re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", answer["reason"])):
        return report(code, answer)
    raise ValueError("unexpected CLI response")

def main():
    tool = os.environ.get("SDK_RECEIPT_TOOL")
    selected = os.environ.get("SELECTED_RELEASE_ID", "")
    approved = os.environ.get("APPROVED_RELEASE_ID")
    pin = os.environ.get("APPROVED_SHA256")
    if not tool:
        raise ValueError("missing CLI")
    policy = os.environ.get("SDK_PUBLICATION", "protected")
    if policy not in ("private", "protected"):
        raise ValueError("unknown publication policy")
    option = "--private-lib" if policy == "private" else "--keep-lib-protected"
    command = [sys.executable, "-B", "--", tool, "attach", "--lib-dir", "lib",
               option, "--release-id=" + selected]
    if approved is None or pin is None:
        return run_cli(command, subprocess.DEVNULL, selected, approved, pin)
    command += ["--approved-release-id=" + approved, "--approved-sha256=" + pin]
    try:
        source = open(os.environ.get("SDK_JAR", ""), "rb")
    except OSError:
        return report(1, {"status": "RESTRICTED", "reason": "input-denied"})
    with source:
        return run_cli(command, source, selected, approved, pin)

try:
    code = main()
except KeyboardInterrupt:
    code = report(1, {"status": "PARTIAL", "reason": "interrupted"})
except (OSError, ValueError, RecursionError):
    with os.fdopen(3, "w") as diagnostics:
        print(json.dumps({"status": "FAILED", "reason": "cli-failed"}), file=diagnostics)
    code = 2
raise SystemExit(code)
' 3>&2 2>/dev/null || code=$?
  case "$code" in
    126|127) printf '%s\n' '{"status":"FAILED","reason":"launcher-failed"}' >&2 ;;
  esac
  exit "$code"
)
```

Windows에서는 명령 프롬프트(`cmd.exe`)에서 아래처럼 바이너리 파일을 표준 입력으로 직접 넘긴다. 예시의 릴리스 ID 두 곳을 각각 선택한 값과 승인받은 값으로 바꾼다. `APPROVED_SHA256`에는 별도로 전달받은 승인 지문을 설정한다. 프로젝트 안의 `sdk_artifact_receipt.py`와 `input.jar`는 예시 파일 이름이다.

```bat
python -I -B sdk_artifact_receipt.py attach --private-lib --lib-dir lib --release-id sdk-v1 --approved-release-id sdk-v1 --approved-sha256 "%APPROVED_SHA256%" < input.jar
```

도구는 표준 입력에서 받은 일반 SDK JAR을 승인값과 대조한다. 입력 상한은 16 MiB이며 압축을 푼 내용의 상한은 64 MiB다. Linux와 macOS용 셸 예제는 승인 환경 변수가 빠지면 원본을 열지 않는다. Windows 예제에서 지문을 빈 문자열로 전달하면 정상 JAR을 읽은 뒤 `INVALID`와 `invalid-approved-sha256`을 표시한다. 명령을 직접 실행할 때 승인 옵션을 생략하면 Python 도구가 표준 입력을 읽기 전에 `UNKNOWN`과 `approval-missing`을 표시한다. 릴리스 ID나 지문이 다르면 `MISMATCH`, 입력이 중단되거나 상한을 넘으면 `PARTIAL`과 사유를 표시한다. 바깥 JAR의 종료 레코드를 끝까지 읽고 중앙 디렉터리의 위치나 크기가 잘못됐음을 확인하면 `UNSUPPORTED`(`jar-format`)를 표시한다. 내부 리소스의 종료 레코드만 읽었거나 손상 때문에 바깥 JAR의 끝을 확인할 수 없으면 `PARTIAL`(`read-incomplete`)로 처리한다. 기존 최종 파일이나 심볼릭 링크가 있으면 `RESTRICTED`를 표시하고 그대로 보존한다.

Windows에서는 명령 프롬프트가 먼저 입력 파일을 연다. 파일을 열 수 없으면 Python이 시작되지 않으므로 도구의 JSON 응답도 없다. 명령을 직접 실행할 때는 종료 코드와 응답을 함께 확인한다.

앞의 Linux와 macOS용 셸 예제는 종료 코드와 JSON 응답 한 건이 일치할 때 그 결과를 표시한다. 입력을 기다릴 때 Ctrl-C를 누르면 도구의 종료를 기다린 뒤 `PARTIAL`과 `read-incomplete`를 표시한다. 도구가 응답을 준비하기 전에 인터럽트로 종료하면 `PARTIAL`과 `interrupted`를 표시한다. 종료 코드가 `0`이고 응답에 승인한 릴리스 ID와 지문, 예상한 상대 경로가 들어 있으면 `ATTACHED`를 표시한다. Python의 진단 출력은 화면에 표시하지 않는다. 셸에서 Python을 실행할 수 없으면 표준 오류에 `launcher-failed`를, 도구 실행이나 응답 확인에 실패하면 `cli-failed`를 표시한다.

도구는 파일에 기록된 클래스 이름과 JAR 내 경로가 일치하는 기본 클래스가 하나 이상 있어야 연결을 허용한다. 클래스 이름과 경로가 맞지 않는 `.class` 항목이나 `.class` 확장자를 쓴 일반 리소스는 이 조건에 포함하지 않는다. 각 항목의 헤더와 데이터가 빈틈없이 이어져야 한다. Java 예제가 순서대로 읽는 로컬 헤더 또는 데이터 설명자의 크기와 체크섬(CRC)이 중앙 디렉터리 및 실제 압축 해제 결과와 일치해야 한다. 이 조건을 어기거나 표준 클래스 경로에서 기본 클래스를 찾을 수 없으면 `UNSUPPORTED`를 표시한다. 같은 이름이 중복되거나, 항목 이름·주석의 인코딩이나 ZIP64 확장 필드 형식이 지원 범위를 벗어나거나, ZIP 전체 주석 때문에 판독기가 서로 다른 종료 레코드를 선택할 수 있는 JAR도 거부한다.

암호화한 JAR과 `META-INF` 바로 아래에 `JarFile`이 서명 정보로 읽는 `.SF`, `.RSA`, `.DSA`, `.EC` 파일이 있는 JAR은 `UNSUPPORTED`로 처리한다. `BOOT-INF` 또는 `WEB-INF` 아래의 일반 리소스는 허용한다. 런타임이 의존성을 찾는 `BOOT-INF/lib`, `WEB-INF/lib`, `WEB-INF/lib-provided`에 실제 아카이브가 `.jar`로 들어 있으면 실행용 중첩 JAR로 판정해 거부한다.

Linux와 macOS에서는 파일 생성 권한 마스크(`umask`)가 소유자의 읽기와 쓰기를 허용해야 한다. APFS에서 도구는 입력을 `lib/.sdk-<지문>.verified`에 쓰고 다시 읽어 승인값과 대조한다. 이 파일에 불변 플래그를 설정한 뒤 숨겨진 발행 후보 `lib/.sdk-<지문>.candidate`로 복제한다. 후보는 생성될 때부터 불변 플래그가 설정된다. 도구는 후보를 새로 열어 권한이 `0600`이고 하드 링크가 하나인 일반 파일인지 확인하고, 승인한 바이트와 같은지 대조한다. 이 확인을 마친 후보만 `lib/evidence-contract.jar`로 원자적으로 복제한다. 다른 프로세스가 최종 이름을 먼저 만들었으면 그 항목을 보존한다.

Linux와 macOS에서 도구는 시작할 때 프로젝트의 실제 경로를 기록한다. 입력을 읽기 전과 최종 발행 직전에 프로젝트와 `lib`가 처음 연 디렉터리와 같은지 확인한다. 이때 이동이나 교체를 발견하면 `output-directory-changed`를 표시하고 최종 JAR을 만들지 않는다.

두 운영체제에서 마지막 확인과 발행 사이에 `lib` 자체나 프로젝트 또는 그 상위 폴더가 이동하면 처음 연 `lib`에 최종 파일이 생길 수 있다. 도구는 원래 경로에 새로 들어온 디렉터리에 쓰지 않는다. 처음 연 `lib`에서 최종 파일의 바이트를 검증하고 파일과 디렉터리의 동기화를 확인했지만 경로나 보호 상태를 다시 확인하지 못하면 `PARTIAL`과 `published-path-unconfirmed`를 표시한다. `ATTACHED`를 확인하기 전에 명령이 중단된 경우에도 파일 위치와 지문을 다시 확인할 때까지 사용을 보류한다. 확인 시점 이후에도 경로가 유지된다는 보장은 없다.

Windows에서는 드라이브 루트부터 기존 `lib`까지 디렉터리 핸들을 열어 둔다. 이 핸들을 유지하는 동안 디렉터리 이동을 제한하고, 검증한 임시 파일의 이름을 변경해 기존 파일을 덮어쓰지 않고 발행한다. 오류가 발생한 뒤 임시 파일을 정리하지 못하면 `PARTIAL`을 표시하고 최초 사유 뒤에 `-stage-unconfirmed`를 붙인다. 입력이나 쓰기 실패 후 디렉터리 핸들을 닫지 못하면 최초 사유 뒤에 `-cleanup-incomplete`를 붙인다. 남은 `.sdk-*.tmp` 파일은 소유자와 내용을 확인한 뒤 정리한다. 이름 변경이 성공했을 수 있지만 결과를 확인하지 못하면 `PARTIAL`과 `output-unconfirmed`를 표시한다.

파일과 경로가 모두 확인되면 `ATTACHED`와 상대 경로, 선택한 릴리스 ID, 지문을 표시한다. 이때만 [Java 예제](../../experiments/sdk_jar_attach/Consumer.java)를 프로젝트 루트에 두고 JDK 21로 컴파일하고 실행한다.

```sh
javac -cp lib/evidence-contract.jar -d classes Consumer.java &&
  java -cp classes:lib/evidence-contract.jar sample.attach.Consumer "$APPROVED_SHA256"
```

Windows 명령 프롬프트에서는 클래스 경로 항목을 세미콜론으로 구분한다.

```bat
javac -cp lib/evidence-contract.jar -d classes Consumer.java && java -cp "classes;lib/evidence-contract.jar" sample.attach.Consumer "%APPROVED_SHA256%"
```

예제는 실행 클래스 경로에서 SDK의 위치가 `lib/evidence-contract.jar`인지 확인한다. 별도 클래스 로더는 승인 지문을 확인한 JAR 바이트에서 SDK 클래스를 정의하고 예제의 SDK 호출을 실행한다. 같은 경로에서 먼저 로드된 클래스가 있어도 이 호출은 검증한 바이트에서 정의한 클래스를 사용한다. `sdkStatus`에는 호출 결과를, `loadedJar`와 `loadedSha256`에는 이 호출에 사용한 JAR의 상대 경로와 지문을 표시한다. 시작 코드와 SDK 호출 코드가 서로 다른 모듈에 있으면 실행 클래스 경로에 소비 모듈과 승인한 JAR을 모두 넣는다. 승인값이나 JAR이 없거나, SDK 클래스의 위치나 호출에 사용한 바이트를 확인할 수 없으면 `status=UNKNOWN`과 사유를 출력하고 종료 상태 `1`을 반환한다.

연결 도구는 JAR의 기본 클래스 경로 구조를 확인한다. JDK 21의 `javac`는 클래스, 리소스, 디렉터리 등 어느 항목이든 `/`로 나눈 경로에 `.` 또는 `..`가 있으면 JAR을 열지 못한다. 연결 도구는 이런 JAR을 발행 전에 `UNSUPPORTED`(`jar-format`)로 거부한다.

경로 앞뒤의 `/`를 없애고 연속된 `/`를 하나로 줄였을 때 둘 이상의 항목이 같은 `.class` 경로를 가리키면 `UNSUPPORTED`(`jar-format`)를 표시한다. 클래스와 같은 경로의 디렉터리도 이 검사에 포함한다. 클래스의 상위 경로에 항목이 없으면 디렉터리로 간주한다. 항목이 있으면 중앙 디렉터리의 기록 순서에서 마지막 항목의 유형을 사용한다. 어느 상위 경로에서든 일반 파일이 선택되면 `UNSUPPORTED`(`jar-format`)를 표시한다. 경로 충돌을 발견하면 `lib`에 파일을 쓰지 않는다.

JDK 21의 `javac`가 쓰는 ZIP 파일 시스템은 경로 앞뒤의 `/`를 정리하고 연속된 `/`를 하나로 줄인 뒤 `META-INF/MANIFEST.MF`와 대소문자까지 같은 마지막 항목을 고른다. `JarFile`은 원래 이름에서 `/`의 위치를 유지하고 ASCII 대소문자만 무시하여 같은 경로의 마지막 항목을 고른다. 두 방식 모두 중앙 디렉터리의 기록 순서를 따른다. 연결 도구는 각 방식이 고른 매니페스트의 줄바꿈, 속성 이름과 값, 이어쓰기, 항목 구역의 `Name` 헤더를 확인한다. 선택되지 않은 항목은 일반 리소스로 처리한다. 선택된 경로가 디렉터리이거나, 줄바꿈을 포함해 한 줄이 512바이트를 넘거나, 구문이 잘못되면 승인 지문이 일치해도 `UNSUPPORTED`를 표시한다.

`JarFile`이 고른 매니페스트의 주 구역에 `Class-Path`가 있으면 이어쓰기를 합친 뒤 각 경로를 검사한다. 상대 경로, 절대 로컬 경로, 호스트가 없는 `file:` 주소를 지원한다. 경로 안의 공백이나 대괄호는 `%20`, `%5B`, `%5D`처럼 인코딩한다. 주소에 호스트, 쿼리 또는 프래그먼트가 있거나 경로 구문이 잘못되면 `UNSUPPORTED`(`jar-format`)를 표시한다. 원격 주소와 `.` 또는 `..` 바로 뒤에 슬래시가 연속되는 상대 경로도 거부한다. 이 응답에는 주소나 파일의 원래 경로를 넣지 않으며 `lib`에 파일을 쓰지 않는다.

연결 시점에는 `Class-Path`가 가리키는 파일을 열거나 존재 여부를 확인하지 않는다. 개별 클래스의 바이트코드 유효성도 검사하지 않는다. Java 예제의 별도 클래스 로더는 JDK와 JAR의 기본 클래스만 사용한다. 여러 Java 버전용 클래스를 담은 JAR의 버전 선택, 애플리케이션의 다른 SDK 호출, 자바 가상 머신(JVM) 에이전트가 변경한 바이트코드는 이 지문의 검증 범위 밖이다. 연결과 Java 실행 중에는 `lib`와 JAR의 위치, 보호 플래그, 권한도 그대로 유지한다.

APFS에서 쓰기나 발행 전 검증이 중단되면 숨김 파일이 남을 수 있다. 각 파일의 논리 크기는 최대 16 MiB이며 클래스 경로에서 제외한다. 같은 이름이 이미 있으면 `receipt-exists` 또는 `candidate-exists`로 중단한다. 최종 JAR을 만들기 전에 실패하면 이번 실행이 추가한 보호 플래그를 원래대로 돌린다. 복원에 실패하면 `lib-protection-restore-failed`를 표시한다. 최종 복제 결과를 확인할 수 없으면 `PARTIAL`과 `output-unconfirmed-after-clone`을 표시한다. 이때와 프로세스가 강제 종료됐을 때는 최종 JAR이나 보호 플래그가 남을 수 있다. `ATTACHED`를 확인하기 전에는 최종 JAR의 사용을 보류한다.

APFS에서 보호를 해제하려면 연결과 Java 실행을 모두 멈춘 뒤 `ls -ldO lib`로 디렉터리 상태를 확인한다. 이번 작업에서 추가한 `uappnd`는 소유자가 `chflags nouappnd lib`로 해제할 수 있다. 남은 파일을 정리할 때는 삭제할 파일을 확인하고 해당 파일의 불변 플래그를 `chflags nouchg`로 해제한다.
