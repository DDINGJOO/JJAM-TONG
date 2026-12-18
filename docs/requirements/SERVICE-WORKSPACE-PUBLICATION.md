# 서비스 작업공간 v2 발행 계약

[#154](https://github.com/DDINGJOO/JJAM-TONG/issues/154)와 [#159](https://github.com/DDINGJOO/JJAM-TONG/issues/159)는 로컬 서비스 분석 화면이 소스·기준선·런타임 설정·선택한 추가 근거 입력을 **하나의 세대**로 교체하는 계약을 다룬다. 이 문서는 자동 수집기, 원격 발행, 운영 인가, 내구 이력 저장소를 정의하지 않는다.

## 포인터와 입력 manifest

v2 포인터는 정확히 아래 키를 가진 JSON이다. `evidenceInputs`는 `null`이거나 설정과 의존 입력 manifest다.

```json
{
  "schema": "jjamtong.service-workspace.v2",
  "generation": "analysis-20261119-01",
  "current": {"path": "current.json", "sha256": "<SHA-256>"},
  "baseline": null,
  "runtime": null,
  "evidenceInputs": null
}
```

`current`는 필수다. `baseline`과 `runtime`은 `null`일 수 있다. 추가 근거를 쓸 때 `evidenceInputs`는 정확히 `config`와 `dependencies`를 가지며, 각 항목은 `{ "path", "sha256" }`이다. `config`에 선언된 입력 이름은 config 파일의 부모 기준 상대 경로로 해석하고, `dependencies`는 그 정확한 집합이어야 한다. 같은 원시 입력을 여러 binding이 참조할 수 있지만 dependency 목록에 같은 경로를 반복할 수 없다.

모든 이름은 선행·후행 공백, 역슬래시, `.`·`..` 절이 없는 canonical 상대 POSIX 경로다. 포인터의 모든 파일은 발행 디렉터리 안의 일반 파일이어야 하며, 사용자 생성 심볼릭 링크와 그 상위 경로는 거부한다. macOS가 제공하는 `/tmp`, `/var` 호환 별칭만 기존 로컬 입력 규칙과 같이 예외로 둔다.

| 입력 | 상한 |
| --- | ---: |
| 포인터 | 64 KiB |
| current·baseline 소스 | 각각 64 MiB |
| 런타임 설정 | 1 MiB |
| 추가 근거 설정 | 1 MiB |
| current·baseline binding | 합계 2개 |
| 고유 추가 입력 | 최대 4개, 각각 10 MiB, 합계 40 MiB |

## 발행과 읽기

발행자는 `publish_workspace()`를 사용한다. 함수가 파일을 한 번 읽어 SHA-256과 manifest를 만들고 전체 후보를 검증한 다음 포인터를 원자적으로 교체한다. 따라서 운영자가 포인터의 해시나 dependency 목록을 수작업으로 만들지 않는다.

아래는 이미 수집한 소스 스냅샷과 선택한 설정·입력을 같은 발행 디렉터리에 단계화하는 예다. 경로는 예시이므로 실제 생성한 파일을 지정해야 한다. 이 명령은 대상 애플리케이션을 실행하지 않는다.

```sh
mkdir -p .local/service-publication/generation-a
cp .local/service-page/current.json .local/service-publication/generation-a/current.json
cp .local/service-page/baseline.json .local/service-publication/generation-a/baseline.json
cp .local/service-page/runtime-bindings.json .local/service-publication/generation-a/runtime.json
cp .local/service-page/evidence-inputs.json .local/service-publication/generation-a/evidence-inputs.json
cp .local/service-page/logs.json .local/service-publication/generation-a/logs.json
cp .local/service-page/sbom.normalized.json .local/service-publication/generation-a/sbom.normalized.json
python3 - <<'PY'
from pathlib import Path
from jjamtong.tools.service_analysis.live import SCHEMA_V2, publish_workspace

base = Path(".local/service-publication")
inputs = base / "generation-a"
publish_workspace(
    base / "workspace.json",
    schema=SCHEMA_V2,
    generation="generation-a",
    current=inputs / "current.json",
    baseline=inputs / "baseline.json",
    runtime=inputs / "runtime.json",
    evidence_inputs=inputs / "evidence-inputs.json",
)
PY
```

이 예에서 `evidence-inputs.json` 안의 `logs.json`, `sbom.normalized.json` 참조는 그 파일 기준 상대 경로여야 한다. source-only v2는 `runtime`과 `evidence_inputs`를 생략해 발행할 수 있다. v1은 기존 기본값으로 남지만 `evidence_inputs`를 함께 발행하면 명시적으로 실패한다. v1의 `--evidence-inputs-config` 입력은 서버 시작 시 읽은 바이트로 고정된다. v2에서는 포인터가 추가 근거를 소유하므로 외부 `--evidence-inputs-config`를 함께 주면 거부한다.

서버는 다음처럼 포인터만 받는다.

```sh
.local/storage-lab/venv/bin/python -m jjamtong.tools.service_analysis \
  --workspace-pointer .local/service-publication/workspace.json \
  --port 28756
```

저장된 Trace 조회에는 기존 로컬 저장소의 `JJAMTONG_EVIDENCE_DSN` 설정도 필요하다. 포인터 발행만으로 DB나 Trace 수집기가 생성되지는 않는다.

v2는 포인터 바이트가 바뀌지 않아도 매 조회 때 선언한 고유 입력을 상한 안에서 다시 읽고 해시한다. 이 비용은 입력 수와 크기에 따라 선형으로 증가한다. `generation`은 최대 128자이며, 한 프로세스는 서로 다른 내용으로 재사용하지 못하게 최근 128개 generation 식별자만 메모리에 기억한다. 이 기억은 영속 이력이나 무기한 재사용 방지가 아니다.

## 실패와 일관성

새 후보는 current·baseline·runtime 설정·추가 근거 설정·원시 입력을 모두 캡처한 바이트로 만들고 검증한다. 하나라도 잘못되면 처음 기동은 실패한다. 이미 수락한 세대가 있으면 마지막 수락 bundle을 유지하고 응답의 `workspaceStatus`를 `STALE`, 사유를 `WORKSPACE_UPDATE_REJECTED`로 반환한다. 일부만 새 세대로 섞지 않는다. 사람 화면은 긴 로그·SBOM·Trace 조사 위치에도 이전 분석 유지 경고를 표시하고, 에이전트는 `workspaceStatus`와 내부 근거 상태를 함께 읽어야 한다. 내부 `MATCHED`는 마지막 수락 바이트의 결과이며 거부된 입력의 성공이 아니다.

클라이언트는 선택 당시 받은 `workspaceGeneration`을 다음 요청의 `workspace_generation`으로 보낸다. 그 사이 세대가 바뀌면 서버는 HTTP 409으로 이전 선택을 거부한다.

캡처 대상은 포인터에 발행한 소스·설정·원시 입력 바이트다. 런타임 binding이 가리키는 외부 프로젝트, artifact, manifest, index는 런타임 조회 때 계속 다시 검증한다. 그러므로 발행 세대가 수락되었어도 외부 파일·프로젝트가 달라지면 런타임 또는 추가 근거 조회는 `UNRESOLVED`나 `MISMATCH`일 수 있다.

## 지원 경계

이 계약은 로컬 파일 발행과 읽기 전용 조회만 다룬다. 인증·권한, provenance 서명, Git 자동 발행, collector, 내구 DB, 전체 이력 UI, 운영 SLO 또는 기업 수용량은 제공하거나 검증하지 않는다.
