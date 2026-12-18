# 로컬 메서드 근거 화면

파일이나 PostgreSQL에 보관한 분석본을 브라우저에서 선택하고, 메서드의 호출 후보와 실제 요청의 저장된 실행 기록(Trace)을 확인한다. Trace는 요청 처리 중 기록한 실행 구간의 묶음이다. 대상 앱의 소스 본문을 브라우저로 보내지 않으며 기존 `EvidenceReader`의 버전 대조·부분 수집 판정을 사용한다.

## 한 화면에서 서비스 분석과 저장된 빌드 보기

저장소 루트에서 다음 명령을 실행한다. 58843은 실행 중인 로컬 소스 분석 서버의 포트로 바꾸고, 파일 경로는 보관한 자료에 맞춘다. 소스 서버에 연결할 수 없어도 빌드와 Trace는 따로 열 수 있다.

```sh
python3 -B -m jjamtong.tools.evidence_web.unified --source-port 58843 --workflow \
  --index /path/to/first-index.json --index /path/to/second-index.json \
  --capture /path/to/results.json /path/to/request.log
```

[통합 화면](http://127.0.0.1:28743/)은 이 컴퓨터에서만 열린다. 전사 현황에 표시하는 수치는 연결한 로컬 분석본의 범위로 한정한다. [서비스 분석](http://127.0.0.1:28743/#source)에서 API 경로나 메서드를 검색하고 행을 선택하면 해당 버전의 정적 호출 후보와 실행 기록의 연결 상태가 나타난다. 이전 분석본이 있으면 삭제한 API도 현재 변경 목록에 함께 표시하며, 해당 행의 상세 정보는 이전 분석본에서 읽는다. 새로 조회할 때 분석본이 바뀌었으면 선택을 해제한다.

서비스 분석에서 API나 메서드를 선택한 뒤 ‘정적 호출 후보’의 화살표 오른쪽 이름을 클릭하거나 키보드로 초점을 옮겨 Enter 또는 Space를 누르세요. 해당 줄 아래에 클래스와 메서드 서명, 모듈이 나타납니다. 다시 누르면 접힙니다. 삭제된 API는 이전 분석본에서 확인합니다. 조회 서버는 대상 식별자가 누락되거나 중복된 그래프를 거부합니다. 화면에서도 대상을 하나로 정할 수 없으면 ‘대상 미확인’으로 표시합니다. 행이나 버전을 바꾸면 상세가 닫힙니다. 이 동작은 이미 받은 후보만 보여 주며 실제 호출 여부는 실행 기록에서 따로 확인해야 합니다.

서비스 분석에서 검색한 뒤 다음 목록으로 이동하거나 행을 선택해 보세요. 브라우저의 뒤로 가기와 앞으로 가기를 누르면 검색 조건과 목록 위치, 선택한 행을 다시 조회합니다. ‘현재·변경’에서 삭제된 API를 선택했다면 목록은 현재 버전으로, 상세는 이전 버전으로 돌아갑니다. 검색어와 식별자는 주소에 넣지 않고 브라우저 방문 기록에 저장하므로 주소만 공유하면 선택은 전달되지 않습니다. 분석본이 바뀌거나 화면의 새로고침 버튼을 누르면 현재 목록의 첫 페이지부터 다시 시작합니다. 접근이 거부되면 상세를 지웁니다.

목록은 한 번에 20건, 호출 관계는 최대 3단계와 메서드 32개, 관계 56개까지 표시한다. 서비스 분석에서 선택한 항목의 실행 기록은 최대 5건이다. 소스 서버가 응답하지 않거나 버전을 고정할 수 없으면 그 이유를 표시한다.

[빌드·Trace](http://127.0.0.1:28743/#services)에서 연결한 Trace 건수가 표시된 빌드를 고른다. 같은 빌드를 여러 번 분석하면 실행 기록 건수는 같고 메서드 후보는 선택한 분석본에서 조회한다. Trace 탭에서 요청을 선택하면 실행 구간과 소요 시간을 볼 수 있다. 부모 구간이 빠지면 부분 수집(`PARTIAL`)으로 표시한다. 같은 요청을 다른 빌드에서 열었을 때 빌드 정보가 맞지 않으면 불일치(`MISMATCH`)로 표시하고 실행 구간을 연결하지 않는다. `--source-link`를 생략하면 서비스 분석과 빌드 자료는 서로 독립적이다.

Trace 탭의 **불러온 요청에서 검색**에 요청 식별자(Trace ID)의 전체 또는 일부를 입력한다. 대소문자는 구분하지 않는다. Tab으로 결과에 이동한 뒤 Enter로 요청을 연다. **검색어 지우기**를 누르면 검색창으로 돌아간다. 검색으로 선택한 요청이 가려지면 **선택한 요청으로 돌아가기**를 누른다. 검색어가 지워지고 해당 목록 버튼으로 초점이 이동한다. 상세와 부분 수집 경고는 다시 조회하지 않고 유지한다. 같은 분석본과 빌드에서 상세를 확인했고 불러온 목록에 같은 식별자가 한 번만 있을 때 이 버튼이 나타난다. 일치하는 요청이 없으면 **실행 기록 더 보기**가 표시되는지 확인한다. 검색은 불러온 목록에만 적용되며 다음 목록을 추가하거나 실시간 갱신으로 첫 목록을 다시 불러와도 검색어가 유지된다. 선택한 요청이 목록에서 사라져도 상세 화면은 같은 요청을 보여 준다. 소스 분석이나 메서드에서 특정 요청을 열면 검색어가 지워진다.

첫 목록을 불러오지 못하면 **첫 실행 기록 목록 다시 불러오기**에 초점을 두고 Enter를 누른다. 같은 분석본과 빌드에서 목록의 처음부터 다시 조회한다. 검색어와 이미 열어 둔 요청의 상세, 부분 수집 경고는 유지된다. 마지막 쪽까지 불러오면 초점이 검색창으로 돌아간다.

추가 조회 중에는 버튼에 **다음 실행 기록을 불러오는 중…**이 표시되고 다시 눌러도 요청을 보내지 않는다. **실행 기록 더 보기**가 실패하면 같은 버튼에서 **다음 실행 기록 다시 불러오기**를 누른다. Enter로 다시 시도해도 검색어와 선택한 요청의 상세는 유지된다. 첫 목록이 갱신되면 새 목록에서 이어서 탐색한다. 출처나 목록 순서가 달라졌다는 안내가 나오면 분석본을 다시 연다.

서비스 분석에서 API나 메서드를 선택하고 Trace 버튼에 초점을 둔다. 실시간 갱신으로 순서가 바뀌어도 같은 분석본과 색인에서 같은 요청을 하나만 찾으면 초점이 그 버튼에 남는다. 검색창으로 옮긴 초점은 그대로 유지된다.

서비스 분석의 실행 후보 버튼에서 일치한 구간 중 오류가 몇 개인지 확인할 수 있다. 오류 수가 없거나 일치 구간 수를 벗어나면 미확인으로 표시한다. 후보의 요청 식별자가 비어 있거나 문자열이 아니거나 중복되면 조회를 거부한다. 일치 구간 수는 양의 정수여야 하며 빌드에 연결되지 않은 조회에서만 생략할 수 있다.

빌드에 연결된 실행 후보 조회 응답의 `errorCountsByTrace`는 요청 식별자별로 같은 빌드와 계측 설정에서 선택한 메서드와 일치하는 오류 구간을 센다. 같은 구간은 한 번만 센다. 수집 누락이나 오류 값의 이상을 확인하면 `null`(미확인)을 반환한다. 0은 해당 구간에 기록된 오류가 없다는 뜻이다. 수집 단계에서 상태 누락을 이미 정상으로 변환한 경우는 구별할 수 없다. 이 값은 요청 전체의 성공 여부를 나타내지 않는다.

선택한 요청의 상세 화면에서 **다음 오류**를 누르면 첫 오류 구간으로, **이전 오류**를 누르면 마지막 오류 구간으로 이동한다. 오류 구간에 초점이 있을 때 ← 또는 → 키로 표시 순서에 따라 순환한다. 오류 수는 화면에 표시된 구간만 센다. 부분 수집 경고를 함께 확인하고, 오류가 0개여도 요청이 성공했다고 단정하지 않는다. 요청이나 빌드가 일치하지 않으면 이동 버튼이 나타나지 않는다.

자식 구간의 **메서드 식별·문맥 상세**를 열고 **부모 구간으로 이동**을 누르면 같은 요청과 빌드에서 수집된 직계 부모 구간으로 초점이 옮겨진다. 키보드로는 Tab 키로 버튼에 초점을 맞추고 Enter 키를 누른다. 부모가 수집되지 않았거나 식별자가 중복되거나 관계가 순환하면 버튼이 나타나지 않는다. 부분 수집 경고는 이동 후에도 남는다. 부모 관계만으로 동기 호출 여부를 판단할 수는 없다.

부모 관계가 두 단계 이상 이어지면 **메서드 식별·문맥 상세**에서 **확인된 최상위 구간으로 이동**을 선택할 수 있다. Tab 키로 버튼을 선택하고 Enter 키를 누르면 같은 요청과 빌드에서 부모 관계를 따라 확인할 수 있는 가장 위쪽 행으로 초점이 옮겨진다. 중간에 부모가 누락되면 그 아래에서 멈춘다. 따라서 도착한 구간이 요청의 시작점이라고 단정할 수 없다.

부모나 확인된 최상위 구간으로 이동한 뒤에는 도착한 행에서 Tab 키를 한 번 누르고 Enter 키로 **출발 구간으로 돌아가기**를 선택한다. 방금 떠난 행으로 초점이 돌아가고 버튼은 사라진다. 다른 구간으로 이동하면 이전 출발점은 지워진다. 요청을 바꾸거나 같은 요청을 다시 조회해도 출발점은 남지 않는다.

부모 구간의 **메서드 식별·문맥 상세**를 열면 같은 요청과 빌드에서 확인한 직계 자식만 화면 순서대로 나열한다. **자식으로 이동** 버튼에서 구간 식별자와 메서드 표시를 확인하고 원하는 버튼을 누른다. 키보드로는 Tab 키로 고른 뒤 Enter 키를 누르면 해당 구간으로 초점이 옮겨진다. 손자와 다른 분기의 구간은 목록에서 제외한다. 식별자가 중복되거나 관계가 순환해 연결을 확인할 수 없는 구간도 제외한다. 버튼이 없어도 자식 구간이 실행되지 않았다고 단정할 수 없다.

같은 메서드가 여러 번 실행됐다면 **자식으로 이동** 버튼에서 구간별 소요 시간을 비교한다. 버튼에는 밀리초(ms) 단위로 소수점 아래 최대 여섯 자리까지 표시한다. 예를 들어 구간 행에서 모두 0.00 ms로 보이는 0.000002 ms와 0.000003 ms도 구별할 수 있다. 시작과 종료 시각이 같으면 **0 ms**로 표시한다. 시각이 누락되거나 순서가 뒤바뀌는 등 시간을 확인할 수 없으면 **시간 확인 불가**로 표시한다.

검색과 필터를 적용한 뒤 직계 자식이 10개를 넘으면 **다음 자식 목록**과 **이전 자식 목록**으로 이동 버튼을 10개씩 넘긴다. 쪽을 넘기면 새 목록의 첫 이동 버튼에 초점이 놓인다. Enter 키를 누르면 해당 구간으로 이동한다. 검색어, 오류 필터, 시간 필터, 정렬 순서를 바꾸면 첫 쪽으로 돌아간다. 요청 전체의 구간 행은 그대로 유지하며 추가 조회는 하지 않는다.

**오류가 기록된 자식만 보기**를 누르면 이 부모의 직계 자식 목록에 오류가 기록된 구간만 남는다. 전체 개수와 오류가 기록된 개수를 함께 확인한다. 오류 기록이 0개여도 요청이 성공했다고 단정할 수 없다. 필터를 바꿔도 초점은 버튼에 남는다. Tab 키로 자식을 고르고 Enter 키로 이동하거나, **직계 자식 전체 보기**로 목록을 복원한다. 검색어나 시간 필터가 적용된 경우에는 **오류 필터 해제**로 오류 조건만 푼다. 다른 부모의 목록, 요청 전체의 오류 이동, 최장 시간 비교 범위는 바뀌지 않는다. 다른 요청을 열면 필터가 초기화된다. 추가 조회나 오류 원인 추론은 하지 않는다.

시간을 확인할 수 없는 구간이 있으면 **시간을 확인할 수 없는 자식만 보기**를 누른다. 시작·종료 시각이 빠졌거나 순서가 뒤바뀐 구간 등이 남고, 소요 시간이 0인 구간은 빠진다. 검색어와 오류 조건도 함께 적용된다. Tab 키로 이동 버튼을 고르고 Enter 키를 누른다. **시간 필터 해제**를 누르면 다른 조건과 정렬은 유지된다. 다른 요청을 열면 시간 필터가 초기화된다. 추가 조회는 하지 않으며 시각 정보만으로 수집 누락의 원인을 알 수 없다.

직계 자식이 둘 이상이면 **직계 자식 구간 식별자 검색**에 식별자의 일부를 입력한다. 대소문자를 구분하며 앞뒤 공백은 무시한다. Tab 키로 일치하는 이동 버튼을 고르고 Enter 키를 누른다. **검색 해제**를 누르면 입력란으로 초점이 돌아가고 오류 필터와 정렬은 유지된다. 요청을 바꾸면 검색어가 지워진다. 추가 조회 없이 이 부모의 이동 버튼만 좁히므로 결과가 없어도 수집되지 않은 구간의 존재 여부는 알 수 없다.

구간 식별자를 모르면 검색 기준을 **메서드 이름**으로 바꾸고 기록된 이름의 일부를 입력한다. 이름이 없는 구간은 검색어가 있을 때 제외한다. 같은 이름이 여러 번 나오면 각 버튼의 구간 식별자를 보고 고른다. 클래스나 메서드 서명은 검색에 쓰지 않는다. 기준을 바꾸면 검색어와 오류 필터, 정렬은 유지되고 첫 쪽으로 돌아간다.

직계 자식이 둘 이상이고 하나라도 시간이 확인되면 **소요 시간이 긴 순으로 보기**를 누른다. 이 부모의 이동 버튼만 나노초 단위로 정렬한다. 동률이면 원래 순서를 유지하고 시간을 확인할 수 없는 구간은 맨 뒤에 둔다. 오류 필터를 바꿔도 정렬은 유지된다. **원래 순서로 보기**를 누르면 현재 필터에서 화면 순서로 돌아간다. 두 버튼 모두 Enter 키로 조작할 수 있고 초점은 버튼에 남는다. 다른 요청을 열면 정렬이 초기화된다.

표시된 직계 자식 중 소요 시간을 확인할 수 있는 구간이 둘 이상이면 **가장 오래 걸린 자식으로 이동**을 누른다. Tab 키로 버튼을 선택하고 Enter 키를 눌러도 된다. 화면에 표시한 밀리초 값이 같아도 나노초 단위로 비교한다. 최장 시간이 같으면 동률인 구간 수를 표시하고 그중 화면에서 첫 번째 구간으로 초점을 옮긴다. 시작·종료 시각이 빠졌거나 순서가 뒤바뀌는 등 시간을 확인할 수 없는 구간은 비교에서 제외하고 그 수를 표시한다. 추가 조회는 하지 않는다. 부분 수집 시 누락된 구간은 비교할 수 없으며, 가장 오래 걸린 구간이 지연의 원인이라고 단정할 수 없다.

같은 부모 아래의 구간을 비교하려면 현재 구간의 **메서드 식별·문맥 상세**에서 **같은 부모의 이전 구간으로 이동** 또는 **같은 부모의 다음 구간으로 이동**을 선택한다. Tab 키로 버튼을 고르고 Enter 키를 누르면 하위 분기를 건너뛰어 해당 행으로 초점이 옮겨진다. 화면에 표시된 순서를 따르며 실제 실행 순서는 알 수 없다. 같은 직계 부모를 확인한 구간이 해당 방향에 있을 때만 버튼이 나타난다.

실행 구간에서 **정적 호출 후보 보기**를 누르면 같은 분석본의 코드·빌드 탭으로 이동한다. 키보드로는 Enter나 스페이스바를 누르면 그래프 제목으로 초점이 옮겨진다. 클래스와 메서드 이름이 일치하는 후보가 하나일 때만 색인에서 서명을 추론한다. 그래프는 정적 분석 결과이므로 해당 요청에서 호출이 실제로 일어났다고 단정할 수 없다. 후보가 여러 개이거나 식별 정보가 부족하면 이동 버튼을 표시하지 않는다. 선택한 분석기에서 메서드를 찾지 못하면 다른 분석기를 고른 뒤 Trace 탭에서 같은 구간을 다시 연다.

`--index`에는 메서드 색인(`jjamtong.method-index.v1`)을 한 건씩 지정한다. `--capture`에는 [로컬 요청 검증 도구](../../../experiments/boot_evidence_smoke.py)가 만든 보고서(`jjamtong.boot-evidence-smoke.v1`)와 그때 저장한 OpenTelemetry 실행 로그를 한 쌍씩 지정한다. 같은 수집 설정을 쓴 서로 다른 요청을 여러 쌍 지정할 수 있다. 서버는 시작할 때 색인과 보고서, 보고서에 딸린 로그를 한 번 읽는다. 세 종류의 파일을 합쳐 10 MiB까지 받는다. 보고서에 지정된 Trace만 읽기 화면에 제공한다. 색인이나 로그 지문이 다르거나 선택한 빌드와 일치하는 실행 구간이 없으면 시작을 중단한다. 원본 로그는 비공개로 보관한다. 입력 파일을 생략한 경우 연결한 자료가 없는 상태로 표시한다.

### 같은 빌드의 소스와 새 실행 기록 연결하기

다음 명령은 한 모듈의 소스 분석본을 고정하고, OpenTelemetry가 파일 끝에 추가하는 실행 구간을 읽는다. 아래 경로는 예시다. 원본 로그와 연결 설정은 공개 저장소 밖에 둔다.

```sh
python3 -B -m jjamtong.tools.evidence_web.unified --source-port 58843 \
  --index /path/to/index.json --source-link /path/to/binding.json \
  --capture /path/to/results.json /path/to/recorded.log \
  --follow-log /path/to/incoming.log
```

- `binding.json`에 소스 분석본(`jjamtong.service-source.v1`)의 경로 `snapshot`, 파일의 SHA-256 지문 `snapshotSha256`, 로컬 저장소 경로 `root`를 적는다. `sourceRoots`에는 분석에 사용한 모든 Java 소스 디렉터리를 저장소 기준 상대 경로 배열로 적고, 그중 빌드한 모듈의 경로 하나를 `moduleRoot`로 지정한다.
- 같은 파일의 `run`, `indexSha256`, `buildIdentity`에는 색인의 `analysisRunId`, `indexSha256`, `buildIdentity` 값을 그대로 넣는다. 시작 시 저장소 지문, 커밋, 소스 파일 전체와 모듈별 지문, 빌드 식별 정보를 대조한다. 커밋하지 않은 변경이 표시된 분석본이나 지문이 다른 자료는 거부한다. 소스가 바뀌면 새 분석본과 색인을 지정해 다시 시작한다.
- 저장된 요청 없이 시작할 때는 `--capture` 대신 `--telemetry-config`에 수집 설정의 SHA-256 지문을 지정한다. `--follow-log`에는 이미 존재하는 일반 파일을 지정한다. 수집기가 한 줄에 하나씩 기록하는 logging-OTLP 형식의 `ResourceSpans`를 읽는다. 실행 구간의 빌드와 수집 설정이 일치해야 한다. 이 대조만으로 기록을 보낸 앱의 신원을 인증할 수는 없다.

**서비스 분석**에서 연결한 모듈의 API나 메서드를 선택한다. 전체 소스 통계에는 다른 모듈도 포함한다. 소스와 빌드 색인에서 클래스와 메서드 이름이 각각 한 후보로 좁혀지고 WALA 정적 분석 결과에서도 확인될 때만 실행 기록을 연결한다. API의 처리 메서드가 실행됐다는 사실만으로 실제 요청 경로를 확정할 수는 없다. ‘일치 구간’은 선택한 메서드에 해당하는 구간 수다. Trace를 열면 같은 빌드의 다른 실행 구간도 볼 수 있다. ‘다른 서비스 분석 보기’에서 별도 서버의 현재·이전 분석본을 조회할 수 있다.

**실시간 갱신 중 구간을 계속 살펴보기** — Trace 탭에서 요청을 선택하고 부모 구간의 상세를 펼친 뒤 자식 구간을 검색한다. 다른 요청이 들어와도 같은 분석본과 빌드에서 선택한 요청의 상세 응답이 그대로면 펼친 구간과 검색어, 필터, 키보드 초점이 유지된다. 목록과 열어 둔 메서드별 요청 후보는 따로 갱신된다. 구간이나 수집 사유가 바뀌면 상세를 새로 그린다. 요청이나 분석본을 바꾸거나 기록이 철회된 경우, 빌드가 맞지 않거나 조회에 실패한 경우에는 이전 상세가 사라진다.

상세 조회에 실패하면 오류 안내 아래의 **선택한 요청 다시 조회**로 이동해 Enter를 누른다. 검색 결과에 없는 요청도 검색어를 유지한 채 같은 분석본과 빌드에서 다시 확인할 수 있다. 조회 상태로 초점이 이동한다. 다시 실패하면 이전 구간과 원본 응답은 표시하지 않는다. 접근이 중단되거나 데이터 출처가 바뀌면 이전 요청을 다시 조회할 수 없다.

화면이 보이는 동안 전사 현황, 서비스 분석, 빌드·Trace, 연동 화면에서 4초마다 새 기록을 확인한다. 조회할 때마다 최대 512 KiB를 읽고 줄바꿈까지 기록된 메시지만 반영한다. 같은 구간의 재전송은 한 번만 세며 내용이 충돌하면 해당 실시간 Trace를 제외한다. 저장된 요청에는 새 구간을 덧붙이지 않는다. 파일이 교체되거나 읽은 위치보다 짧아지면 재연결이 필요하다. 파일이 10 MiB를 넘거나 한 줄이 512 KiB를 넘으면 읽기를 중단한다. 파일이 연결돼 있어도 앱에서 새 요청을 보내고 있는지는 알 수 없다.

선택 사항인 `--workflow`를 넣으면 [자동화](http://127.0.0.1:28743/#automation)에서 이 작업 폴더의 마지막 인계 단계와 이슈 번호, 기록 시각을 볼 수 있다. 새로고침을 누르면 기록을 다시 읽는다. 인계 기록만으로 현재 실행 여부나 성공 여부를 판단할 수 없다. 관련 작업은 [#117](https://github.com/DDINGJOO/JJAM-TONG/issues/117)에서 추적한다.

## 합성 예제로 빌드 비교하기

저장소 루트에서 Python 3.9 이상으로 실행한다. 예제 서버는 두 빌드의 분석본과 Trace 한 건을 메모리에 만든다. 데이터베이스에 접속하거나 외부 파일에서 실행 기록을 읽지 않는다.

```sh
python3 -m experiments.web_preview
```

1. [로컬 화면](http://127.0.0.1:28741/)에서 **합성 예제** 표시를 확인하고 `build-b`(`preview-b`)를 선택한다. 포트가 사용 중이면 명령 끝에 `--port 0`을 붙이고 터미널에 표시된 주소를 연다.
2. **코드·빌드**에서 `create`의 호출 후보를 살펴본다. **Trace** 탭에서 기록을 고르면 `create → reserve → save` 세 구간이 연결된다(`OBSERVED`). 호출 후보인 `release`는 이 기록에서 관측되지 않았다.
3. **분석할 빌드**를 열어 `build-a`(`preview-a`)로 바꾼다. 선택한 기록의 빌드가 달라 메서드를 연결하지 않는다(`MISMATCH`). `build-b`로 돌아오면 세 구간이 다시 연결된다. 종료하려면 터미널에서 Ctrl+C를 누른다.

예제는 기존 조회 서버와 화면을 사용한다. `/api/context`의 `mode`는 `synthetic-preview`이고 실행 기록의 출처는 `synthetic-sample`이다. 화면은 응답의 `X-JJAM-TONG-Evidence-Mode` 헤더가 처음 확인한 모드와 다르거나 누락되면 새 데이터를 표시하지 않는다. 예제 실행으로 실제 분석기나 수집기의 동작을 입증할 수는 없다. 전체 제품의 화면 구성을 둘러보는 `/demo`는 별도 시안이다.

## 실행

Python 3.9 이상과 기존 Psycopg(PostgreSQL용 Python 드라이버) 환경을 사용한다. 새 패키지나 JavaScript 빌드 도구는 필요하지 않다. DB 준비 방법은 [저장 공통부](../../platform/evidence/README.md)를 따른다.

```sh
export JJAMTONG_EVIDENCE_DSN='postgresql://evidence:synthetic-local-only@127.0.0.1:29632/evidence'
.local/storage-lab/venv/bin/python -m jjamtong.apps.web --tenant "$TENANT"
```

`http://127.0.0.1:28740`을 연 뒤 분석본을 직접 선택한다. `--port`로 포트를 바꿀 수 있다. 서버는 로컬 루프백 주소에만 연결한다. DB 연결 문자열은 서버 환경 변수에서 읽으며 브라우저에 전달하지 않는다.

실행 기록을 함께 보려면 기존 OTel(OpenTelemetry) 로깅 파일과 당시 계측 설정의 SHA-256 해시를 지정한다. 선택한 Trace만 공개하려면 `--trace-id`도 지정한다.

```sh
.local/storage-lab/venv/bin/python -m jjamtong.apps.web \
  --tenant "$TENANT" --trace-log "$OTLP_LOG" \
  --telemetry-config "$TELEMETRY_CONFIG_SHA256" --trace-id "$TRACE_ID"
```

파일은 **서버가 시작할 때 한 번** 읽고 허용 항목만 메모리에 보관한다. 파일이 바뀌어도 자동으로 다시 읽지 않는다. Trace는 이 단계에서 DB에 저장하지 않는다. `Ctrl+C`로 서버를 종료하며 DB나 다른 컨테이너를 정리하지 않는다.

이미 [Trace 수집 도구](../../collectors/trace_ingest/README.md)로 PostgreSQL에 저장한 실행 기록은 수집 경로 식별자 `source_id`로 선택한다. 이 방식에서는 Trace 목록과 상세를 조회할 때마다 DB를 읽는다.

```sh
.local/storage-lab/venv/bin/python -m jjamtong.apps.web \
  --tenant "$TENANT" --trace-source-id "$SOURCE_ID" --port 28744
```

브라우저에서 해당 분석본을 고르고 `Trace` 탭을 연다. `실행 기록 새로고침`은 선택한 분석 ID와 해시에 연결된 저장 기록을 다시 조회한다. DB에 새 기록을 넣는 작업은 별도로 실행해야 한다. 마지막 수집 시각과 부분 수집 상태를 함께 표시하며 앱의 지속 수집이나 화면 자동 갱신을 뜻하지 않는다. `--trace-source-id`와 시작 파일 옵션은 함께 사용하지 않는다.

## 기존 제품 화면 재사용

실제 조회 화면은 기존 JJAM-TONG 프로토타입 HTML의 밝은 화면과 왼쪽 메뉴를 재사용한다. 빌드를 선택하면 선택 영역이 접히며 `변경`에서 다시 열 수 있다. 다른 메뉴를 보고 서비스 분석으로 돌아와도 선택한 빌드·메서드·조회 결과를 유지한다.

`/demo`에서는 기존 전사 제품 시안을 그대로 체험한다. 전사 현황, 서비스 분석, 인프라·네트워크·구성 관리 데이터베이스(CMDB), 운영·보안, 자동화, 플랫폼 관리와 확대 수준별 그래프를 확인할 수 있다. 상단의 `제품 데모 · 합성 데이터` 표시는 화면을 이동해도 유지된다. 실제 조회 화면의 연결 전 메뉴에는 수치 대신 연결 상태와 해당 데모로 가는 링크를 표시한다.

| 주소 | 데이터와 코드 |
| --- | --- |
| `/` | 실제 조회 API를 사용하는 `app.js`와 플랫폼 메뉴 `platform.js`를 읽는다. 합성 데이터를 정의한 스크립트는 읽지 않는다. |
| `/demo` | 기존 시안의 `prototype.js`를 읽으며 실제 조회 API를 사용하는 스크립트는 읽지 않는다. 브라우저 정책으로 네트워크 연결도 막는다. |

기존 스타일은 `prototype.css`로 공유한다. 데모의 카드 위치·막대 표현을 유지하기 위해 `/demo` 문서에만 인라인 스타일을 허용하며 인라인 JavaScript는 허용하지 않는다. 실제 조회 화면과 API의 브라우저 보안 정책은 그대로 유지한다.

## 화면과 조회 계약

| 흐름 | 조회와 해석 |
| --- | --- |
| 분석본 선택 | 서버에 설정한 조직 라벨의 목록만 조회한다. run ID의 문자열 역순이며 생성 시간순이 아니다. 최신 빌드를 자동 선택하지 않는다. |
| 메서드 검색 | 선택한 분석본·분석기의 모듈·클래스·메서드·JVM descriptor를 검색한다. descriptor는 매개변수와 반환 타입을 포함한 식별자다. |
| 정적 그래프 | 나가는 호출 후보를 조회한다. 실제 실행을 뜻하지 않으며 JavaParser와 WALA를 합치지 않는다. |
| 메서드에서 Trace 찾기 | 그래프 노드를 선택하고 **이 메서드의 Trace 찾기**를 누른다. 선택한 빌드와 계측 설정에 일치하는 실행 구간이 있는 Trace를 열 수 있다. |
| Trace 상세 | 선택한 분석 ID·해시의 빌드와 수집 기록을 대조한다. 다른 빌드면 `MISMATCH`로 표시하고 메서드를 연결하지 않는다. |
| 불확실성 | 부분 수집·미수집 부모·미해결 overload를 그대로 표시한다. 이름 후보가 하나여도 실행 시 descriptor를 직접 관측했다는 뜻은 아니다. |

목록·그래프·Trace의 기본 표시는 `BoardController.create`처럼 클래스명부터 시작한다. 전체 패키지·모듈·descriptor는 상세에서 확인하며 검색·메서드 식별에는 원래 값을 사용한다. 같은 짧은 클래스명이 겹치면 패키지를 덧붙여 구분한다. 그래프는 시작점 주변을 읽기 좋은 배율로 열고, `전체`·`시작점`·확대/축소·드래그로 탐색한다. 작은 배율에서는 메서드 이름을 줄여 표시한다.

`GET /api/context`, `/api/snapshots`, `/api/snapshot`, `/api/methods`, `/api/graph`, `/api/method-traces`, `/api/traces`, `/api/trace`를 제공한다. 분석본을 사용하는 요청에는 `run_id`와 `index_sha256`이 모두 필요하다. 조직 라벨·파일 경로·DB 주소를 요청에서 바꾸는 기능은 없다. 저장·분석 실행·대상 앱 변경 API도 제공하지 않는다.

그래프 위에서 선택 경로의 진단, 경로 밖 진단, 영향 미확인 건수를 구분한다. 노드를 눌러 상세 정보를 살펴봐도 기준 메서드는 유지된다. **이 메서드를 루트로** 버튼을 누르면 해당 메서드를 시작점으로 다시 조회한다. 그래프 아래에서 진단을 펼치면 원인 유형과 확인 방법을 읽을 수 있다. [조회 정책과 기존 색인 해석](../../platform/evidence/README.md) · [#81](https://github.com/DDINGJOO/JJAM-TONG/issues/81)

`/api/graph`의 `diagnostics.items`는 선택 경로, 영향 미확인, 경로 밖, 정상 선언 순으로 최대 20건을 제공한다. 건수는 전체를 집계하며, 생략한 상세 항목이 있으면 `truncated`가 참이다. 진단 원문이나 소스 경로는 이 목록에 포함하지 않는다. 목록을 수집하지 못했거나 집계가 일치하지 않으면 화면은 해당 사유를 우선 표시한다.

`/api/method-traces`는 `analyzer`, `module`, `class`, `name`, `descriptor`를 함께 받는다. 고정 캡처의 허용 항목을 조회하고 Trace ID 문자열 순서로 페이지를 반환한다. 페이지당 기본값은 50개, 상한은 100개다. 전체 후보가 10,000개를 넘으면 `PARTIAL`로 반환하며 첫 10,000개까지만 열 수 있다.

일치하는 후보가 있으면 `MATCHED`, 후보가 있고 수집 한계나 제외된 기록이 있으면 `PARTIAL`이다. `EMPTY`는 조회한 캡처에서 일치하는 실행 구간을 찾지 못했다는 뜻이다. 후보가 없고 식별이나 수집 범위를 확인하기 어려우면 `UNRESOLVED`, 같은 실행 이름의 기록이 빌드나 계측 설정의 불일치로만 제외되면 `MISMATCH`다. 조회 결과에 원본 실행 구간이나 다른 빌드의 Trace ID를 포함하지 않는다. 서버 운영자가 해당 조직 라벨에 배정한 파일을 읽으며, 실행 이름과 빌드 메타데이터는 수집기가 제공한 값이다.

후보 조회 상태는 메서드와 실행 구간의 연결을 설명한다. Trace 상세에는 수집 범위 밖 부모, 유효하지 않은 시각 등 Trace 전체에서 확인된 수집 한계가 추가로 표시될 수 있다. 상세 응답이 4 MiB 한도를 넘으면 `RESPONSE_BUDGET`을 반환한다.

기본 그래프 상한은 깊이 4·노드 80·호출 근거 200개이며 HTTP 최대값은 12·200·500이다. 원본 저장 계약의 최대값보다 화면 범위를 좁혔다. 목록은 페이지 단위로 읽고 DB 쿼리 예산을 재사용한다. HTTP 요청은 기본 16건까지 동시에 처리한다. `--max-concurrent-requests`로 1~16건 사이에서 조정할 수 있다. JSON 응답 상한은 4 MiB다. 이는 자원 사용 제한이며 검증된 엔터프라이즈 수용량을 뜻하지 않는다.

## 검증과 범위

서버가 동시 처리 한도에 도달하면 새 요청에 HTTP 503과 `WORKSPACE_BUSY`를 반환한다. 잠시 후 다시 조회한다. 같은 상태 코드에서 `DATABASE_UNAVAILABLE`이면 DB 연결 상태를 확인한다. [부하·권한·복구 시험](../../../experiments/workspace_checks/README.md)에서 두 응답과 정상 조회로 돌아오는 과정을 확인했다.

```sh
JJAMTONG_EVIDENCE_DSN="$JJAMTONG_EVIDENCE_DSN" \
  .local/storage-lab/venv/bin/python -m unittest jjamtong.tools.evidence_web.test_workspace -v
node --check jjamtong/tools/evidence_web/static/app.js
```

실제 PostgreSQL 시험은 DSN을 명시해야 실행한다. 브라우저 QA(Quality Assurance, 품질 검증)와 실제 Boot 근거의 연결은 [로컬 화면 검증](../../../docs/experiments/LOCAL-EVIDENCE-WORKSPACE.md)에 기록한다. 저장된 자유 형식의 진단·출처 설명은 브라우저에 그대로 보내지 않고 정해진 설명과 원본 한계 항목 수만 전달한다. 시작·종료 시간이 없거나 역전된 실행 구간은 시간값을 제거하고 부분 결과로 표시한다.

조직 라벨은 조회 범위이며 사용자 인증·인가가 아니다. HTTP 서버는 개발용이며 운영 인터넷 공개·프록시 배포·기업용 접근 통제를 지원하지 않는다. 정적 분석본은 목록을 새로고침해 확인한다. Trace는 서버 설정에 따라 시작 파일의 고정 캡처 또는 지정한 수집 경로의 DB 기록을 읽는다. 저장된 Trace를 읽는 `--trace-source-id`는 주 DB 단독 조회에서만 사용할 수 있다. 전체 MSA 타임라인의 수집·조합은 별도 검증 대상이다.

[조직별 읽기 역할](../../platform/evidence/README.md#조직별-읽기-역할)을 쓸 때 PostgreSQL이 권한 거절을 명시하면 HTTP 403과 `ACCESS_DENIED`를 반환한다. 연결 실패의 원인을 구분할 수 없으면 503을 유지한다.

## 고정된 분석본을 복원본에서 이어 읽기

분석본을 추가하거나 수정하지 않는 로컬 환경에서만 `--pinned-standby`를 선택한다. 주 DB의 접속 정보는 `JJAMTONG_EVIDENCE_DSN`, 별도로 복원한 대기 DB의 접속 정보는 `JJAMTONG_EVIDENCE_STANDBY_DSN`으로 지정한다. 두 계정은 같은 조직에 대해 같은 읽기 권한이 있어야 한다. DB별로 계정과 권한을 따로 준비한다. 이 옵션을 생략하면 주 DB만 사용한다.

서버가 시작할 때 주 DB에서 해당 조직의 분석본 목록 1~100건과 세 테이블의 행을 순서대로 읽어 테이블별 해시를 메모리에 보관한다. 주 DB 연결이 끊기면 대기 DB의 목록과 테이블별 해시가 모두 일치할 때만 같은 요청을 다시 시도한다. 전환에 성공하면 주 DB가 복구된 뒤에도 대기 DB를 계속 읽는다. 주 DB로 돌아가려면 데이터를 확인하고 서버를 다시 시작한다.

`/api/context`의 `pinnedReadSource`는 주 DB(`primary`), 대기 DB(`standby`), 변경 감지로 조회 중단(`disarmed`), 권한 거절로 조회 중단(`denied`)을 구별한다. 요청한 해시가 틀리거나 복원본이 불완전하면 HTTP 409를 반환한다. 조회 도중 확인한 권한 거절을 다른 DB로 우회하지 않는다. 두 DB 사이에 데이터나 권한 변경을 전파하지 않으므로 확인하지 못한 변경은 감지할 수 없다. 이 기능은 쓰기 전환이나 실시간 복제를 지원하지 않는다.

## 로컬 사용자로 로그인하기

한 조직의 개발용 화면과 API에 이름이 있는 사용자 계정을 설정할 수 있다. 서버를 시작할 때 계정 파일과 HTTPS 인증서, 개인 키를 **모두** 지정해야 인증이 켜진다. 일부만 지정하면 시작을 중단한다. 세 옵션을 모두 생략하면 기존 로컬 서버처럼 로그인 없이 열린다. 인증을 켠 서버도 루프백 주소에서만 실행한다.

계정은 저장소 밖에 둔다. 아래 예시는 현재 사용자만 접근할 수 있는 새 디렉터리를 만든다. `JJAMTONG_EVIDENCE_DSN`은 [해당 조직의 읽기 계정](../../platform/evidence/README.md#조직별-읽기-역할)으로 설정한다. 인증서에는 접속할 주소가 포함돼야 하며 브라우저가 발급자를 신뢰해야 한다.

```sh
umask 077
mkdir -m 700 "$HOME/.jjamtong-local"
users="$HOME/.jjamtong-local/users.json"
python3 -m jjamtong.tools.evidence_web.accounts "$users" --tenant "$TENANT" --user analyst
python3 -m jjamtong.apps.web --tenant "$TENANT" --accounts "$users" \
  --tls-cert "$TLS_CERT" --tls-key "$TLS_KEY"
```

사용자 이름은 영문 소문자로 시작하며 영문 소문자, 숫자, 점, 밑줄, 붙임표를 포함해 최대 64자까지 쓴다. 암호는 터미널에서 두 번 입력한다. 15자 이상, UTF-8 기준 1,024바이트 이하로 설정한다. 계정 파일에는 사용자마다 다른 난수와 암호 검증값을 저장한다. 디렉터리 권한은 0700, 파일 권한은 0600이다. 현재 구현은 POSIX 환경용이다.

1. `https://127.0.0.1:28740/`을 열어 브라우저의 기본 인증(HTTP Basic) 창에서 로그인한다. 상단에 사용자 이름이 표시된다. API에서는 `/api/context`의 `authenticatedUser`로 확인한다.
2. 암호를 바꾸거나 계정을 다시 활성화할 때는 등록 명령을 다시 실행한다. 계정을 비활성화할 때는 같은 명령 끝에 `--disable`을 붙인다. 서버는 매 요청마다 계정 파일을 다시 확인한다.
3. 인증할 수 없으면 HTTP 401, DB가 조회 권한을 거절하면 403을 반환한다. 브라우저가 로그인을 다시 요구하면 취소한 뒤 거절 안내를 확인한다. 화면은 거절 응답을 받으면 이전 선택과 원본 데이터를 지운다. 이미 전달된 자료를 회수하거나 요청이 없는 탭을 즉시 갱신하지는 않는다.

한 서버에 로그인한 사용자는 모두 같은 조직의 DB 읽기 역할과 같은 실행 기록 파일을 사용한다. 브라우저가 기본 인증 정보를 기억할 수 있다. 공유 단말기나 인터넷 공개용으로 쓰지 않는다. 기업 통합 로그인과 사용자별 자원 권한, 별도 세션 관리는 지원하지 않는다.

## 실시간 복제본으로 조회하기

주 DB와 물리 복제본을 미리 구성한 뒤 위 실행 명령에 `--streaming-replica`를 추가한다. `JJAMTONG_EVIDENCE_REPLICA_DSN`은 같은 조직의 동일한 DB 로그인으로 복제본에 연결하도록 설정한다. [복제 상태 확인 방식](../../platform/evidence/README.md#복제본의-조회-시점)과 [통합 시험](../../../experiments/workspace_checks/CONTINUOUS.md)을 먼저 확인한다.

화면에는 ‘스트리밍 복제본’, API의 `/api/context`에는 `readSource`가 `streaming-replica`로 표시된다. 이 표시는 선택한 조회 경로를 뜻한다. 복제본의 식별 정보가 다르거나 제한 시간 안에 목표 위치까지 적용되지 않으면 HTTP 503과 `REPLICA_NOT_READY`를 반환한다. DB에 연결하지 못하면 HTTP 503과 `DATABASE_UNAVAILABLE`을 반환하고 조회를 중단한다. 고정된 복원본으로 전환하는 `--pinned-standby` 옵션과 함께 사용할 수 없다.

## 합성 자산과 보안 이벤트 조회

두 함수는 로컬 Python에서 호출한다. 화면과 운영 수집기에는 연결하지 않았다. 같은 조직과 환경, 서비스에서 시각 10에 유효했고 시각 15까지 알게 된 근거를 다음처럼 대조할 수 있다.

```python
from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, query_assets
from jjamtong.tools.evidence_web.security_events import Scope, query_security_events

scope = Scope("lab", "qa", "audio")
claim = AssetClaim(*scope, "d1", ("site/a", "db", "9"), "media",
                   "declared", "registry", 2, 12, 3)
assets = query_assets([claim], organization=scope.organization,
                      environment=scope.environment, service=scope.service,
                      valid_at=10, known_at=15)
grant = dict(original=True, current=True, mapped=True, references={"archive/a"})
origin = dict(source="archive", reference="archive/a", occurredAt=10, knownAt=14)
events = query_security_events([dict(scope=scope, origin=origin)], {scope: grant},
                               scope, 10, 12, 15, coverage="complete")
```

자산 조회에는 함께 확인해도 되는 합성 자료만 넣는다. 공급원 범위와 자원 종류, 원본 ID가 같은 자산에 대해 서비스별 선언과 관측을 함께 반환한다. 소유자 주장이 충돌하면 `conflict`로 표시하고 소유자를 확정하지 않는다. 일치하는 근거가 없으면 `unknown`이다. 자원 생성 세대는 별도로 판별하지 않는다.

보안 정보 및 이벤트 관리(SIEM) 조회에는 허용된 합성 목록을 넣는다. 발생 구간은 시작을 포함하고 끝을 제외한다. 시각은 UTC 기준 초 단위다. 호출자가 원본과 현재 권한, 허용된 참조, 해당 구간의 수집 상태를 제공한다. 단일 공급원에서 원본 참조를 다시 열 때는 최신 권한으로 `reference="archive/a"`를 지정한다. 권한 제한이나 매핑 미확인, 수집 지연은 0건과 구별한다. 실제 권한 집행이나 자산과 이벤트 사이의 인과관계 판정은 지원하지 않는다.

## 같은 빌드의 배포, 원본 참조와 분석본 대조하기

아래 세 함수는 서로 독립된 로컬 조회 예다. 호출자가 읽을 수 있는 합성 자료만 사용한다. 실제 수집, 운영 권한 집행, 화면과 서버 연동은 포함하지 않는다.

```python
from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload
from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_evidence
from jjamtong.tools.evidence_web.observation_evidence import compare_observation

scope = Scope("lab", "east", "audio", "b1", 5)
run = Execution(*scope[:4], "d1", ("kubernetes", "site-a/cluster", "uid-1"))
link = Link(run, "observed", "inventory", 2, 8, 6)
deployment = query_workload([link], run, valid_at=scope.tick, known_at=7)

row = dict(scope=scope, source="archive", originalRef="traces/8", version="2", collectedAt=7)
refs = query_agent_evidence([row], {scope: True}, scope, coverage="complete", limit=1)

identity = dict(org=scope.organization, environment=scope.environment, service=scope.service,
                repository="media", commit="abc", build=scope.build, module="lib/decoder",
                method="Decoder.read(int)", run="r1", index_digest="i1",
                analyzer_version="v2", schema_version="v1", config="full")
trace = dict(identity, source=row["originalRef"], target_at="5", collected_at="7")
analysis = dict(identity, source="index/1", target_at="3", collected_at="4")
candidate = compare_observation(trace, analysis)
```

- 배포 조회는 시각 5에 유효하고 시각 7까지 확보한 관측이 일치할 때 `match`를 반환한다. 유효 구간은 시작을 포함하고 끝을 제외한다. 선언만 있으면 `unknown`이며 같은 서비스 범위에 불완전한 근거가 있으면 `partial`이다. Kubernetes와 Amazon EKS에서는 각각 `kubernetes`와 `eks` 뒤에 클러스터 고유 식별자와 Pod 고유 식별자(UID)를 넣는다. Amazon ECS에서는 `("ecs", 계정, 리전, 작업 ARN)`을 쓴다. AWS 자원 이름(ARN)의 작업 경로와 계정·리전 일치 여부만 확인한다.
- 에이전트 조회는 사건 시점과 빌드를 포함한 범위 전체의 현재 읽기 허용 여부와 수집 상태를 입력받는다. 상한을 넘으면 `truncated`를 반환하며 누락 사유는 `gaps`에 남는다. 수집이 완료된 빈 결과는 `no-data`다. 수집 시각은 반환 정보이며 과거 시점의 접근 권한을 재구성하지 않는다.
- 실행 기록(Trace)에 대조할 분석본의 식별자를 명시한다. 두 자료의 출처와 시각은 각각 비어 있지 않은 문자열로 보존하며 시각 형식은 검사하지 않는다. 식별자가 다르면 `mismatch`, 충돌 없이 필수 정보가 빠지면 `unknown`이다. `candidate`는 정적 분석 후보를 뜻하며 실제 호출을 입증하지 않는다.

## 과거 근거를 다시 조회하기

다음 예시는 위 두 예시의 합성 입력을 사용한다. 자산과 이벤트에는 첫 예시의 서비스 범위를 다시 지정한다.

```python
from jjamtong.tools.evidence_web.catalog_assets import RevisedAssetClaim
from jjamtong.tools.evidence_web.security_events import Scope as EventScope
from jjamtong.tools.evidence_web.observation_evidence import lookup_observation

area = EventScope("lab", "qa", "audio")
revision = RevisedAssetClaim(*area, "d1", ("site/a", "db", "9"), "media",
                             "declared", "registry", 2, 12, 3, "c1", "m3")
history = query_assets([revision], organization=area.organization, environment=area.environment,
                       service=area.service, valid_at=10, known_at=15, require_revisions=True)

access = dict(grant, references={("archive", "archive/a")})
reopened = query_security_events([dict(scope=area, origin=origin)], {area: access},
                                 area, 10, 12, 15, coverage="complete",
                                 source="archive", reference="archive/a")
comparison = lookup_observation(trace, [analysis, dict(analysis, run="r2")])
```

- 자산 이력은 시각 10에 유효하고 시각 15까지 수집된 관계를 조회한다. 마지막 두 값은 카탈로그 버전과 자원 매핑 버전이다. 둘 중 하나라도 없으면 `partial`로 표시한다. 동일 자산의 같은 서비스·배포에 서로 다른 버전 쌍이 있거나 소유자가 충돌하면 `conflict`로 표시하고 모든 주장을 남긴다. 정정 기록으로 과거 주장을 자동 교체하거나 실제 카탈로그와 동기화하지 않는다.
- 공급원을 교체할 때는 출처와 참조를 한 쌍으로 허용하고 두 값을 함께 지정한다. 조회 구간에서 같은 참조가 여러 허용 출처에 있으면 참조만으로 다시 열 때 `ambiguous_source`가 반환된다. 허용되지 않은 쌍을 요청하면 `restricted`만 반환한다.
- 한 메서드의 분석 이력에서 `checks`는 입력 순서대로 각 비교 결과를, `candidates`는 일치한 후보를 보존한다. 요청한 실행 번호에 출처나 시각을 포함해 서로 다른 기록이 있으면 `conflict`로 표시한다. 분석 목록이 비어 있고 요청 정보가 온전하면 `no-snapshot`을 반환한다. 최신 분석본을 자동으로 선택하지 않는다.

## 배포 후보를 이어 보고 수집 시각과 빌드를 대조하기

앞 예시의 합성 자료로 세 조회를 각각 호출할 수 있다.

```python
from dataclasses import replace
from jjamtong.tools.evidence_web.workload_evidence import query_workload_page
from jjamtong.tools.evidence_web.observation_evidence import lookup_observations

links = [replace(link, execution=replace(run, deployment=d)) for d in ("d1", "d2", "d3")]
options = dict(organization="lab", environment="east", service="audio",
               valid_at=5, known_at=7, grant_revision="grant-1", limit=2)
first = query_workload_page(links, **options)
if first["cursor"] is not None:
    rest = query_workload_page(links, cursor=first["cursor"], **options)

dated = query_agent_evidence([row], {scope: True}, scope, coverage="complete",
                             as_of=10, max_age=3)
pairs = lookup_observations([trace, dict(trace, build="b2")], [analysis], organization="lab")
```

- 호출자는 매번 현재 권한으로 걸러 낸 고정 목록과 권한 버전(`grant_revision`)을 제공한다. 배포 관계가 두 건이면 `match`, 세 건이면 첫 두 건과 `partial`, `query_limit`을 반환한다. 다음 페이지를 가리키는 `cursor`는 목록이나 순서, 조회 조건, 권한 버전이 바뀌면 사용할 수 없다. 이 검사는 로컬 입력의 일관성만 확인한다. 선언도 후보에 포함되므로 실제 실행과의 일치는 `query_workload`로 따로 확인한다.
- 조회 기준 시각(`as_of`)과 허용 경과 시간(`max_age`)을 함께 지정하면 시각 7에 수집한 자료는 시각 10까지 `fresh`, 이후에는 `stale`이다. 수집 시각을 모르면 `unknown`으로 남기고 기준 시각 이후에 수집한 자료는 제외한다. 두 값을 생략하면 신선도를 판정하지 않는다.
- 허용된 조직 안에서 실행 기록마다 분석 후보를 찾는다. 위 예시에서는 첫 실행만 일치하고 두 번째는 빌드가 달라 `mismatch`다. 같은 분석 실행 번호를 다른 빌드나 메서드에서 재사용해도 충돌로 처리하지 않는다. 다른 조직의 실행에는 `restricted`만 반환한다. 실제 권한 집행과 운영 자료 수집은 검증 범위에서 제외했다.

## 자산 수집 공백과 이벤트 복제본, 재분석 차이 확인하기

앞 예시의 합성 자료를 사용한다. 호출자가 현재 읽을 수 있는 자료만 제공하며 실제 공급원 연결과 권한 집행은 다루지 않는다.

```python
from jjamtong.tools.evidence_web.catalog_assets import CatalogSnapshot, query_catalog_coverage
from jjamtong.tools.evidence_web.observation_evidence import compare_analysis_runs

inventory = CatalogSnapshot("lab", "qa", 10, 11,
                            (revision.resource, ("site/b", "db", "9")),
                            (revision.resource,), ("audio", "video"))
catalog = query_catalog_coverage([revision], inventory, organization="lab",
                                 environment="qa", valid_at=10, known_at=15,
                                 coverage="complete")
event = dict(scope=area, origin=origin)
unique = query_security_events([event, event], {area: access}, area, 10, 12, 15,
                               coverage="complete", deduplicate=True)
second = dict(analysis, run="r2", config="compact")
delta = compare_analysis_runs(identity, [analysis, second], organization="lab",
                              before="r1", after="r2")
```

- 시각 10의 발견 자원, 등록 자원, 서비스 목록을 차례로 넣고 시각 15까지 알려진 관계와 대조한다. 미등록 자원은 `site/b`의 데이터베이스이고 미매핑 서비스는 `video`다. 세 목록과 관계 수집이 모두 온전할 때만 `complete`를 지정한다. 공급원이 중단되면 마지막으로 확인한 목록과 `coverage="outage"`를 넘긴다. `historical_links`는 목록 시점의 근거다. 태그 누락이나 수집 실패 때도 삭제 여부와 현재 상태는 미확인으로 남는다. 조회가 거절되면 `denied`를 지정하며 응답에는 `restricted`만 남는다.
- 보안 이벤트는 기본적으로 두 건이다. 중복 제거를 켜면 허용된 출처와 참조, 발생 시각과 인지 시각이 모두 같아 한 건으로 집계된다. 같은 출처와 참조에서 시각이 충돌하면 건수를 보류하고 `replica_conflict`를 반환한다.
- 같은 빌드와 메서드에서 지정한 두 분석 실행의 색인 지문, 분석기 버전, 스키마 버전, 설정을 비교한다. 예시에서는 `changes`에 설정 변경만 남는다. 먼저 `status`가 `compared`인지 확인한다. 근거가 부족하거나 충돌하면 변경 목록이 비어 있어도 두 실행이 같다고 판단할 수 없다.

### 요청별 배포와 공급원별 수집 상태, 산출물 지문 확인하기

앞의 합성 예제에서 만든 변수를 사용한다. 호출자가 한 조직·환경·서비스에서 조회를 허용한 요청과 관계만 넘긴다.

```python
from jjamtong.tools.evidence_web.workload_evidence import Request, query_workload_requests
from jjamtong.tools.evidence_web.agent_evidence import query_agent_sources

requests = [Request("one", 5, run.resource, "trace", 5), Request("two", 5)]
for cutoff in (5, 7):
    decisions = query_workload_requests(requests, [link], organization="lab",
                                        environment="east", service="audio", known_at=cutoff)
sources = query_agent_sources([row], {scope: True}, scope, limit=1,
                              source_coverage={"archive": "complete", "catalog": "complete",
                                               "metrics": "missing"})
checked = compare_observation(dict(trace, artifact_digest="a"),
                              dict(analysis, artifact_digest="b"), require_artifact_digest=True)
```

- 첫 요청은 시각 5에 실행 위치를 확인했고 시각 6에 배포 관계를 확보했다. 따라서 조회 기준 시각이 7일 때만 빌드가 연결된다. 두 번째 요청은 실행 위치가 없어 두 번 모두 미확인이다. 요청별 관측은 한 건까지 받는다. 같은 자원에 서로 다른 실행을 가리키는 관측 관계가 겹치면 `conflict`로 표시한다.
- 공급원 1~16개를 지정하고 각각에 반환 한도를 적용한다. `sources["sources"]`에서 archive는 참조 한 건, catalog는 확인된 빈 결과(`no-data`), metrics는 미수집(`partial`, `missing`)으로 구분된다. 입력 전체를 메모리에서 분류한다.
- 산출물 지문 대조를 켜면 예시처럼 같은 빌드 식별자에 다른 지문이 있으면 `mismatch`가 된다. 나머지 조건이 같아도 지문이 빠지면 `unknown`으로 남는다. 기본 조회는 이 필드를 비교하지 않는다. 실제 수집, 지문 계산·형식 검사와 운영 권한 집행은 포함하지 않는다.

### 공급원 중단 전의 목록과 당시 조회할 수 있던 근거 확인하기

앞의 합성 예제를 이어서 사용한다. 호출자가 읽을 수 있는 마지막 목록을 고르고, 당시 목록과 관계를 모두 수집했을 때만 `historical_coverage="complete"`를 지정한다.

```python
past = query_catalog_coverage([revision], inventory, organization="lab", environment="qa",
                              valid_at=14, known_at=15, coverage="outage",
                              historical_coverage="complete")
limited = dict(access, fields={"knownAt"})
opened = query_security_events([event], {area: limited}, area, 10, 12, 15,
                               coverage="complete", source="archive", reference="archive/a")
history_rows = [dict(analysis, known_at=4), dict(analysis, known_at=6, index_digest="i2")]
as_of = lookup_observations([trace], history_rows, organization="lab", known_at=5)
```

- 시각 10의 목록과 시각 11까지 수집한 관계를 대조한다. 당시 미등록 자원은 `historical_unregistered`에, 미매핑 서비스는 `historical_unmapped`에 담긴다. 관계가 불확실하면 두 목록을 보류한다. 현재 상태는 계속 `partial`이다.
- 이벤트를 다시 열면 `events`의 각 항목에는 인지 시각만 남는다. 건수 조회가 허용된 범위에서 사용한다. `fields`를 생략하면 기존 네 필드를 모두 허용하며 빈 집합이나 본문 필드를 지정하면 조회를 거절한다.
- 분석 이력의 정수 `known_at`은 플랫폼이 해당 분석을 알게 된 시각이다. 시각 5에는 첫 분석만 후보가 되고 시각 6부터 같은 분석 실행의 색인 지문 충돌이 드러난다. 해당 실행의 인지 시각이 빠지면 판정을 보류한다. 요청으로 넘긴 실행 기록 자체에는 이 시간 조건을 적용하지 않는다.

세 함수는 로컬 합성 입력만 사용한다. 실제 공급원 수집, 운영 권한 집행과 시스템 시계 연동은 검증하지 않았다.

### 가상 머신의 요청과 근거 유형, 재분석 결과 확인하기

앞의 합성 예제를 이어서 사용한다. 온프레미스 가상 머신(VM)은 공급원 범위, 인스턴스 식별자, 생성 세대를 차례로 지정한다. 같은 이름을 다시 써도 생성 세대가 다르면 연결하지 않는다.

```python
vm = Execution(*scope[:4], "d2", ("vm", "site-a", "node", "gen-2"))
vm_link = Link(vm, "observed", "inventory", 2, 8, 6)
request = Request("three", 5, vm.resource, "trace", 5)
decision, = query_workload_requests([request], [vm_link, link], organization="lab",
                                    environment="east", service="audio", known_at=7)
typed = query_agent_evidence([dict(row, kind="observed")], {scope: True}, scope,
                             coverage="complete", include_kind=True)
runs = [dict(analysis, artifact_digest="a"), dict(second, artifact_digest="b")]
comparison = compare_analysis_runs(identity, runs, organization="lab", before="r1",
                                   after="r2", require_artifact_digest=True)
```

- 요청을 처리한 VM을 확인하면 `pod_relation`은 `not_applicable`이다. Kubernetes와 EKS에서 Pod를 확인하면 `observed`이고, 실행 근거가 부족하거나 충돌하는 경우와 ECS에서는 `unknown`이다.
- 단일 조회와 `query_agent_sources`에서 `include_kind=True`를 지정하면 입력에 표시된 관측 사실(`observed`), 정적 후보(`candidate`), 가설(`hypothesis`)을 구분한다. 분류가 없거나 유효하지 않으면 `unknown`으로 표시하고 `gaps`에 `kind-unknown`을 남긴다. 공급원 이름으로 유형이나 원인을 추론하지 않는다.
- 두 분석 실행의 산출물 지문 대조를 켜면 예시처럼 지문이 다를 때 `mismatch`를 반환한다. 지문이 빠지면 `unknown`, 한 실행의 기록끼리 상충하면 `conflict`다. 세 경우 모두 변경 목록을 비워 둔다. 실제 수집과 지문 계산은 호출자의 몫이다.
### 매핑 후보와 조회 범위 확인하기

앞의 합성 예제에서 만든 이벤트와 분석 기록을 사용한다. 다음 세 조회는 각각 로컬에서 실행한다.

```python
from jjamtong.tools.evidence_web.catalog_assets import MappingProposal, query_mapping_candidates

proposal = MappingProposal("lab", "qa", "audio", "d1", "primary",
                           ("site/a", "db", "9"), "tags", 2, 12, 3)
suggestions = query_mapping_candidates([proposal], organization="lab", environment="qa",
                                       service="audio", deployment="d1", valid_at=10, known_at=15)
page = query_security_events([event, event], {area: access}, area, 10, 12, 15,
                             coverage="complete", limit=1)
history_rows = [dict(analysis, known_at=4), dict(second, known_at=8)]
past = compare_analysis_runs(identity, history_rows, organization="lab",
                             before="r1", after="r2", known_at=7)
```

- 호출자가 조회를 허용한 제안만 전달한다. 한 배포에서 자원 하나만 맡을 수 있는 역할을 `slot`으로 지정한다. 같은 역할에 공급원 범위·종류·원본 식별자 중 하나라도 다른 자원이 제안되면 `conflict`로 표시한다. 같은 자원을 가리키는 제안은 출처별로 보존한다. 식별 정보가 부족하면 `incomplete`가 참이다. 이름이나 태그에서 후보를 만들거나 관계를 자동으로 확정하지 않는다. `query_assets`는 제안을 자산이나 소유권 근거로 쓰지 않는다.
- 보안 이벤트의 `limit`은 양의 정수다. 전체 조회 범위의 권한을 확인한다. 중복 제거를 켜면 복제본의 시각이 서로 충돌하는지도 확인한다. 정렬을 마친 뒤 반환 건수를 제한한다. 예시에서는 두 행 중 하나만 반환하므로 `status`는 `truncated`, `count`는 1이다. 다음 쪽을 조회하는 기능은 없다.
- 분석 실행을 비교할 때 `known_at`을 지정하면 그 시점까지 알려진 기록만 사용한다. 예시에서 두 번째 실행은 시점 8에 알려지므로 시점 7에는 `no-snapshot`이다. 관련 기록의 인지 시점이 불명확하면 차이를 제시하지 않는다. 실제 수집 시각이나 운영 환경의 권한은 검증하지 않는다.

### 요청별 이미지와 조회 범위를 확인하는 방법

- Amazon ECS에서 요청을 처리한 컨테이너 이름을 `Request.container`에 넣고 `query_workload_requests(..., ecs_images=[image])`로 조회한다. 예를 들어 `image = EcsImage(execution, "observed", "manifest", 0, 10, 5, "app", "rev1", "hash1")`은 시각 5에 확보한 합성 근거다. 실행 위치가 확인되면 최상위 `status`와 별도로 `image.status`에서 해당 작업과 컨테이너의 이미지 지문 및 빌드 일치 여부를 확인한다. 지문은 불투명한 문자열로 비교한다. 작업 정의 리비전만으로는 빌드를 확정하지 않는다. 컨테이너가 불분명하거나 지문이 빠지면 판단을 보류하며 서로 다른 지문이나 빌드는 충돌로 표시한다. 호스트 자료가 없어도 호스트나 Pod를 추정하지 않는다.
- `query_agent_sources`에 `source_grants={"frames": True}`를 추가하면 현재 조회 범위의 읽기 권한에 더해 명시적으로 허용한 공급원만 조회한다. 일부가 제한되면 `gaps`에 `authorization-restricted`를 남기고 허용된 결과가 잘리면 `truncated`로 표시한다. 전체가 제한되면 공급원 목록을 반환하지 않는다. 인수를 생략하거나 `None`을 주면 기존 범위 권한만 적용하므로 허용 목록이 비었을 때는 빈 사전을 전달한다.
- `lookup_observations(..., known_at=5, check_trace_time=True)`는 분석 이력과 요청 추적 기록(Trace)을 모두 시각 5까지 파악한 경우에만 대조한다. 이후에 파악한 Trace는 `no-snapshot`, 인지 시각이 불명확한 Trace는 `unknown`으로 반환하며 둘 다 본문을 제외한다. 기본값에서는 Trace를 조회 조건으로 취급한다.

세 예시는 호출자가 제공한 합성 근거를 로컬에서 읽는다. 실제 수집이나 운영 권한 집행은 검증하지 않았다.

### 자산과 관측 기록의 조회 범위 좁히기

- `query_assets`에 `asset_grants={("lab", "east", ("site", "db", "7"))}`을 주면 해당 조직과 환경에서 지정한 자원과 그 자원의 모든 공유 관계를 읽을 수 있다고 가정한다. 일부 자원만 허용되면 `partial`, 모두 제한되면 `restricted`로 표시한다. 두 경우 모두 `reason`은 `restricted`다. 현재 연결 자체가 없으면 `unknown`이다. 권한을 철회하면 빈 집합을 전달한다. 인수를 생략할 때는 미리 허용한 자료만 전달한다.
- `query_security_events`에서 공급원과 참조를 함께 지정해 원본을 다시 열 때 `source_coverage={"archive": "complete"}`처럼 공급원별 수집 상태를 전달할 수 있다. 전체 구간과 선택한 공급원 모두 수집을 마쳐야 결과를 반환한다. 전체 수집이 끝나도 해당 공급원이 목록에 없으면 `partial`과 사유 `gap`을 반환한다.
- `lookup_observations`에 `environment="east"`를 주면 같은 조직 안에서도 해당 환경의 추적 기록과 분석 이력만 비교한다. 다른 환경이거나 환경이 빠진 추적 기록에는 `restricted`를 반환한다. 환경 조건을 생략하면 조직 전체를 조회한다.

이 예시는 합성 입력을 사용한다. 실제 권한 집행과 공급원 수집은 검증하지 않았다.

### 배포 후보와 재분석 이력의 읽기 범위, 공급원별 신선도

- 위 배포 예시에서 `query_workload_page(links, execution_grants=[item.execution for item in links[:2]], **options)`는 허용한 두 실행의 관계만 반환한다. 허용하지 않은 관계는 결과 수와 다음 페이지 판정에 영향을 주지 않는다. 조회 범위에 허용한 실행이 없으면 `restricted`다. 허용 목록이 달라지면 이전 `cursor`를 사용할 수 없다.
- `compare_analysis_runs`의 `run_grants`에는 `(org, environment, service, repository, commit, build, module, method, run)` 튜플의 집합을 전달한다. 같은 빌드와 메서드에서 비교할 두 실행을 모두 허용해야 한다. 하나라도 빠지면 이력을 읽지 않고 `restricted`만 반환한다.
- `query_agent_sources`에 `as_of=10, source_max_age={"archive": 3, "catalog": 2, "metrics": 1}`을 주면 시각 7에 수집한 자료는 archive에서는 신선하고 catalog에서는 오래된 것으로 표시된다. 조회할 수 있는 공급원별로 0 이상의 정수를 지정한다. 기준이 빠지거나 공통 기준인 `max_age`를 함께 주면 `ValueError`가 발생한다.

두 허용 목록은 호출자가 매번 제공한다. 생략할 때는 미리 허용한 자료만 전달한다. 이 예시는 합성 자료를 사용하며 운영 환경의 권한 집행과 실제 수집 주기는 검증하지 않았다.

### 매핑 후보와 분석 이력의 조회 범위, 보안 이벤트의 정렬 순서

- `query_mapping_candidates`에 `query_assets`와 같은 형식의 `asset_grants`를 전달하면 허용한 자원끼리만 같은 배포 슬롯에서 충돌하는지 판정한다. 일부 후보가 제한되면 전체 상태는 `partial`이고, 모두 제한되면 `restricted`다. 허용된 슬롯별로 `candidate`와 `conflict`를 구분하며 후보를 확정하지 않는다.
- `lookup_observations`에 위와 같은 `run_grants`를 전달하면 허용되지 않은 추적 기록에는 `restricted`만 반환한다. 허용하지 않은 분석 실행은 비교 목록과 충돌 판정에서 제외한다.
- `query_security_events`는 발생 시각과 참조가 같으면 원본 공급원 이름순으로, 공급원도 같으면 인지 시각이 이른 순으로 정렬한 뒤 `limit`을 적용한다. 따라서 합성 입력을 거꾸로 읽어도 같은 행이 남는다.

두 허용 목록은 미리 조회를 허용한 자료에 한해 생략할 수 있다. 실제 권한 집행과 외부 공급원 연동은 검증하지 않았다.

### 요청별 빌드와 조회 시점, 공급원별 한도 확인하기

- 배포가 겹칠 때 `query_workload_requests`는 다른 실행 자원의 관계에 출처가 빠져도 현재 요청의 빌드를 판정한다. 같은 자원의 관계가 불완전하거나 어느 자원인지 알 수 없으면 단일 빌드가 관측돼도 `partial`로 남긴다.
- `lookup_observation(trace, [dict(analysis, known_at=10)], known_at=10)`은 시각 10까지 알려진 같은 빌드와 메서드의 분석을 대조한다. 이후에 알려진 충돌은 제외한다. 해당 실행의 분석 인지 시각이 빠지면 `unknown`으로 표시한다. Trace는 조회 조건으로 사용하며 그 자체의 인지 시각은 검사하지 않는다.
- 위의 `query_agent_sources` 예제에서 `limit=2`와 `source_limits={"archive": 1, "catalog": 3, "metrics": 2}`를 함께 지정하면 각각 최대 1건, 2건, 2건을 반환한다. 공급원별 한도를 지정할 때는 읽을 수 있는 각 공급원에 양의 정수를 입력한다. 한도를 넘긴 뒤 발견한 누락도 `gaps`에 남긴다.

세 함수는 호출자가 제공한 합성 자료로 확인한다. 실제 수집과 운영 권한 집행은 검증 범위에서 제외한다.

### 개정 번호와 인지 시점, 실행별 조회 범위 확인하기

- `query_catalog_coverage`에 `require_revisions=True`를 지정하면 서비스 목록을 조회할 때도 카탈로그와 매핑의 개정 번호를 검사한다. 번호가 빠지거나 같은 자산의 동일 서비스·배포 관계에서 번호가 상충하면 확인한 관계는 남기고 미연결 서비스와 미등록 자산의 판정을 보류한다.
- `query_security_events`에서 발생 기간을 그대로 두고 `known_since=10, known_at=15`로 조회하면 시각 10을 지나 15까지 새로 알려진 이벤트만 반환한다. 두 시각은 정수이며 시작 시각이 더 빨라야 한다. 시작 시각을 생략하면 15까지 알려진 이벤트를 모두 조회 대상으로 삼는다.
- `lookup_observation`에 일괄 조회와 같은 `run_grants`를 전달하면 요청한 실행의 권한이 철회됐을 때 이력을 읽지 않고 `restricted`만 반환한다. 다른 실행의 권한이 철회되면 해당 분석은 후보와 충돌 판정에서 빠진다. 미리 조회를 허용한 자료에 한해 목록을 생략한다.

합성 자료를 사용한 로컬 조회만 확인했다. 실제 카탈로그 동기화와 실시간 수집, 운영 환경의 권한 집행은 검증하지 않았다.

### 단건 조회에서 목록과 같은 조건 적용하기

- 배포 목록에서 고른 실행을 다시 확인할 때는 `query_workload([link], run, valid_at=5, known_at=7, execution_grants=[run])`처럼 현재 허용 목록을 전달한다. 선택한 실행이 목록에서 빠졌으면 관계를 읽기 전에 `restricted`를 반환한다. 허용하지 않은 자원 세대의 관계는 불일치나 부분 수집 판정에서 제외한다. 호출자가 이미 접근 범위를 확인한 입력에만 목록을 생략한다.
- 위 원본 참조 예시에서 `query_agent_evidence`에 `expected_version="2"`를 추가하면 버전이 다른 참조는 반환 한도에 포함하지 않고 `version-mismatch`를 누락 사유에 남긴다. 버전이 빠진 참조에는 `missing-origin`을 표시한다. 조건을 생략하면 여러 버전을 입력 순서대로 조회한다.
- 단건 조회에서도 `lookup_observation(dict(trace, known_at=6), [dict(analysis, known_at=5)], known_at=5, check_trace_time=True)`처럼 추적 기록을 언제 파악했는지 확인할 수 있다. 이 예에서는 시각 5에 아직 추적 기록을 알 수 없어 `no-snapshot`을 반환한다. 인지 시각이 빠지면 `unknown`으로 남긴다. 기본값에서는 분석 이력에만 시각 조건을 적용한다.

### 목록을 조회할 때 현재 허용 범위와 대조하기

- `query_catalog_coverage`에 `asset_grants={(organization, environment, resource)}`처럼 현재 허용된 자원 집합을 전달한다. 장애 당시의 기록을 다시 볼 때도 같은 조건을 적용한다. 발견·등록 목록이나 서비스 관계에서 일부 자원이 제외되면 허용된 관계만 보여 주고 미연결 서비스와 미등록 자산 목록은 보류한다. 빈 집합을 주면 `restricted`를 반환한다. 이미 접근 범위를 확인한 자료에만 이 조건을 생략한다.
- `query_security_events`에서 `list_source="archive", coverage="complete", source_coverage={"archive": "complete"}`로 원본 하나의 이벤트를 조회한다. 현재 허용 목록에 원본과 참조의 쌍이 있어야 한다. `source`나 `reference`는 함께 쓰지 않는다. 수집이 지연되면 0건으로 확정하지 않고 `partial`로 표시한다.
- `lookup_observations`에 `service="mix"`를 추가하면 해당 서비스의 추적 기록과 분석 이력만 대조한다. 같은 빌드를 사용하는 다른 서비스의 추적 기록에는 `restricted`를 반환한다. 서비스 조건을 생략하면 기존 조회 범위를 유지한다.

세 예시는 합성 자료로 로컬 조회 함수를 호출한다. 실제 수집과 운영 환경의 권한 집행은 확인하지 않았다.

### 요청별 실행, 공급원 버전, 모듈을 좁혀 조회하기

- `query_workload_requests`에는 이미 읽기가 허용된 요청을 넣는다. 조회할 때마다 `execution_grants=[execution]`으로 현재 허용된 실행을 지정한다. 같은 자원에 허용 범위 밖의 실행 관계나 컨테이너 이미지가 겹치면 해당 근거를 숨기고 빌드 판정을 보류한다. 일부만 확인하면 `partial`, 해당 자원에 허용된 실행이 없으면 `restricted`를 반환한다. 목록을 생략할 때는 실행과 이미지도 미리 읽기가 허용된 자료만 넣는다.
- `query_agent_sources`에 `source_versions={"archive": "v2", "catalog": "v1"}`처럼 읽을 수 있는 각 공급원의 원본 버전을 지정한다. 정확히 일치하는 기록만 한도에 포함한다. 다른 버전은 `version-mismatch`로 표시한다. 허용된 공급원의 버전 조건이 빠지거나 비어 있으면 입력 오류로 처리한다.
- `lookup_observations(..., module="core")`는 해당 모듈의 추적 기록과 분석 이력만 비교한다. 다른 모듈이거나 모듈을 알 수 없는 추적 기록에는 `restricted`만 반환한다. 조건을 생략하면 모듈로 조회 범위를 제한하지 않는다.

이 예시는 합성 자료에 대한 로컬 조회만 다룬다. 운영 환경의 권한 집행과 실제 배포 자료 수집은 검증하지 않았다.

### 자산 후보의 유효 기간과 조회 범위 확인하기

- `query_mapping_candidates`에서 조회 권한이 없는 제안의 유효 기간이 누락됐거나 종료 시각이 시작 시각보다 이르거나 같으면 해당 제안을 숨긴다. 허용된 후보가 남으면 `partial`, 없으면 `restricted`를 반환한다. 조회 시점에 유효하지 않은 것으로 확인된 제안과 조회 기준 시각 이후에 수집된 제안은 판정에서 제외한다.
- `query_security_events(..., source="archive", reference="r1")`로 허용된 이벤트를 다시 열면 원본이나 참조가 명확히 다른 이벤트의 시각 오류는 결과에 영향을 주지 않는다. 조회 대상일 수 있는 이벤트의 시각이 잘못됐으면 `partial`을 반환한다.
- `lookup_observations(..., repository="atlas/tiles")`는 지정한 저장소의 추적 기록과 분석 이력만 대조한다. 저장소가 다르거나 누락된 추적 기록에는 `restricted`만 반환한다. 조건을 생략하면 기존 조회 범위를 유지한다.

세 함수는 로컬 합성 자료로 검증했다. 실제 공급원 연동과 운영 환경의 권한 집행은 검증 범위에서 제외했다.

### 요청의 수집 시각을 확인하고 근거 유형과 빌드로 조회하기

- `query_workload_requests`는 자원과 출처를 식별할 수 있는 허용된 요청에서 수집 시각이 발생 시각보다 이르면 `collection_before_event`, 정수가 아니면 `invalid_collection_time`을 반환한다. 두 경우 모두 상태는 `unknown`이며 관측 자료와 실행 정보를 반환하지 않는다. 수집 시각이 없거나 조회 기준 시각보다 늦으면 기존의 `no_observation`을 유지한다.
- `query_agent_evidence`와 `query_agent_sources`에 `expected_kind="observed"`를 지정하면 관측 근거만 결과 한도에 포함한다. 후보(`candidate`)나 가설(`hypothesis`)도 따로 선택할 수 있다. 유형을 확인할 수 없는 항목은 제외하고 `kind-unknown`을 누락 사유에 기록한다.
- `lookup_observations(..., build="b2")`는 같은 커밋을 여러 번 빌드했을 때 지정한 빌드의 추적 기록과 분석 이력만 대조한다. 빌드가 다르거나 누락된 추적 기록에는 `restricted`만 반환한다. 빌드 조건을 생략하면 기존 조회 범위를 유지한다.

이 동작은 로컬 합성 자료로 확인했다. 실제 수집과 운영 환경의 권한 집행은 검증하지 않았다.

### 공유 자산의 소유자와 조회 범위 확인하기

- `query_assets`는 다른 서비스가 잘못된 유효 기간을 기록한 경우, 그 서비스와 공유하는 자산의 소유자 판정을 보류한다. 공급원 범위·자원 종류·원본 식별자로 구별되는 다른 자산은 별도로 판정한다. 미리 허용한 자료에서 자원을 식별할 수 없으면 공유 여부도 알 수 없어 결과를 `partial`로 표시한다.
- `query_security_events`에 `list_sources={"archive", "stream"}`을 지정하면 두 원본의 이벤트를 합쳐 정렬한 뒤 건수 제한을 적용한다. 각 원본과 참조의 쌍에 대한 권한이 필요하다. 전체 수집 상태(`coverage`)와 원본별 수집 상태(`source_coverage`)를 함께 전달한다. 어느 한 곳이라도 수집이 불완전하면 `partial`을 반환한다.
- `lookup_observations(..., commit="rev2")`는 빌드 이름이 같아도 지정한 커밋의 추적 기록과 분석 이력만 비교한다. 커밋이 다르거나 누락된 추적 기록에는 `restricted`만 반환한다.

세 함수는 로컬 합성 자료로 확인했다. 실제 수집과 운영 환경의 권한 집행은 검증하지 않았다.

### 로컬 조회에서 필요한 근거만 선택하기

- `query_workload_page(links, kind="observed", **options)`는 관측한 배포 관계만 페이지 한도에 포함한다. 선언한 관계는 `kind="declared"`로 조회한다. 유형을 바꾸면 첫 페이지부터 다시 조회한다. 유형을 알 수 없는 관계가 있으면 결과를 `partial`로 표시한다.
- `query_agent_sources`에 `source_kinds={"ledger": "observed", "cache": "candidate"}`를 전달하면 ledger에서는 관측 근거만, cache에서는 정적 후보만 한도에 포함한다. 읽을 수 있는 모든 공급원의 유형을 지정하고 공통 조건인 `expected_kind`는 생략한다.
- `lookup_observations(..., method="Tile.load(int)")`는 메서드 식별자가 정확히 일치하는 추적 기록과 분석 이력만 대조한다. 다른 메서드이거나 식별자가 빠진 추적 기록에는 `restricted`만 반환한다.

각 조건을 생략하면 기존 조회 범위를 유지한다. 합성 자료로 조회 동작을 확인했으며 실제 수집과 외부 연동, 운영 환경의 권한 집행은 검증하지 않았다.

### 공유 자산과 재분석 이력 구분하기

- `query_assets(..., resource_kind="queue")`는 조회 권한과 시점을 확인한 뒤 큐만 선택한다. 원본 식별자가 같은 디스크는 제외한다. 여러 서비스가 그 큐의 소유자를 서로 다르게 기록했다면 `conflict`를 반환한다. 자원을 식별할 수 없으면 조회가 완전하다고 판정하지 않는다.
- `query_security_events(..., latest_first=True, limit=5)`는 발생 시각이 늦은 이벤트부터 최대 5건을 반환한다. 발생 시각이 같으면 참조, 원본 공급원, 인지 시각 순으로 오름차순 정렬한다. 한도 밖 이벤트도 권한을 확인한다.
- `lookup_observations(..., run="R1")`는 분석 실행 식별자가 R1인 추적 기록과 분석본만 대조한다. 실행 식별자가 다르거나 없는 추적 기록에는 `restricted`만 반환한다. 실행을 지정해도 현재 조회 권한이 필요하다.

세 옵션을 생략하면 기존 조회 범위와 정렬 순서를 유지한다. 합성 입력으로 로컬 함수만 검증했다. 실제 자료 수집과 외부 공급원 연동, 운영 권한 집행은 확인하지 않았다.

### 빌드와 원본 참조, 분석기 버전으로 조회 범위 좁히기

- `query_workload_page(links, build="b2", kind="observed", **options)`는 허용된 실행 중 빌드가 b2인 관측 관계만 페이지 한도에 포함한다. 빌드나 근거 유형을 바꾸거나 생략하면 이전 커서가 거부되므로 커서 없이 첫 페이지를 요청한다. 빌드를 식별할 수 없는 관계가 조회 범위에 남으면 결과는 `partial`이다.
- `query_agent_evidence(rows, permissions, scope, expected_ref="ref/A", coverage="complete")`는 원본 참조가 정확히 일치하는 기록만 한도에 포함한다. 원본 정보가 빠진 기록이 있으면 `missing-origin`을 표시한다. 참조가 같은 여러 공급원을 구별하려면 결과의 `source`도 확인한다.
- `lookup_observations(..., analyzer_version="v2")`는 분석기 버전이 v2인 추적 기록과 분석 이력만 대조한다. 버전이 다르거나 빠진 추적 기록에는 `restricted`만 반환한다. 조건을 생략하면 다른 버전과의 충돌도 확인할 수 있다.

합성 입력으로 로컬 조회 함수만 확인했다. 실제 수집, 원본 접근, 분석기 실행과 운영 환경의 권한 집행은 검증하지 않았다.

### 자원과 이벤트, 산출물을 구별해 조회하기

- `query_assets(..., resource_id=("site-a", "volume", "17"))`는 공급자 범위와 자원 유형, 원본 식별자가 모두 일치하는 자원을 찾는다. 해당 시점에 자원을 공유한 서비스들의 소유자 기록이 다르면 출처를 함께 반환하고 소유자 판정을 보류한다. 세 값 중 하나라도 비어 있으면 `ValueError`가 발생한다.
- `query_security_events(..., list_pairs={("a", "y"), ("b", "x")}, source_coverage={"a": "complete", "b": "complete"}, coverage="complete")`는 지정한 두 쌍만 조회한다. 다른 원본·참조 선택자는 함께 쓰지 않는다. 한 쌍이라도 권한이 없으면 `restricted`를 반환한다. 허용된 공급원의 수집 상태가 빠지면 0건으로 단정하지 않고 `partial`을 반환한다.
- `lookup_observations(..., artifact_digest="ab")`는 같은 빌드에서도 산출물 지문이 정확히 일치하는 추적 기록과 분석 이력만 대조한다. 지문이 없거나 다른 추적 기록에는 `restricted`를 반환한다. 지문 누락과 불일치를 구분하려면 필터를 생략하고 `require_artifact_digest=True`로 비교한다.

세 예제는 합성 자료를 사용한다. 실제 자산이나 보안 이벤트를 수집하지 않으며 산출물 파일의 지문도 직접 계산하지 않는다.

## 배포와 원본 참조, 분석 스키마로 조회 범위 좁히기

- 앞의 배포 예제에서 `query_workload_page(links, build=run.build, deployment="d2", **options)`는 같은 빌드의 여러 배포 중 d2에 해당하는 관계만 페이지 한도에 포함한다. 조회가 허용된 관계에서 배포 식별자가 빠져 해당 배포인지 판정할 수 없으면 `partial`을 반환한다. 배포 조건을 바꾸거나 생략할 때는 커서 없이 다시 조회한다.
- `query_agent_sources(..., source_refs={"probe": "R/a", "archive": "R/A"})`는 허용된 공급원마다 원본 참조가 정확히 일치하는 기록을 골라 버전 조건과 한도를 적용한다. `source_refs`를 지정한 경우, 허용된 공급원의 참조를 생략하거나 공백으로 지정하면 `ValueError`가 발생한다.
- `lookup_observations(..., schema_version="s1", analyzer_version="a3")`는 기록 형식의 버전과 분석기 버전이 모두 일치하는 추적 기록과 분석 이력을 대조한다. 조건을 충족하지 않는 추적 기록에는 `restricted`를 반환한다. 일치하는 추적 기록에 대응할 분석본이 없으면 `no-snapshot`을 반환한다.

세 조회는 로컬 합성 자료로 검증했다. 실제 인프라나 외부 공급원에서 자료를 수집하지 않으며 운영 환경의 권한 집행은 검증하지 않았다.

## 배포별 공유 자산, 늦게 수집된 이벤트와 분석 설정 확인하기

- `query_assets(..., service="writer", deployment="east")`는 하나의 관계에 서비스와 배포가 모두 일치하는 자산을 찾는다. 선택한 자산을 함께 쓰는 다른 배포와 서비스의 허용된 기록도 반환한다. 소유자가 서로 다르면 `conflict`로 표시하고 소유자 판정을 보류한다. 해당 서비스의 배포 식별자가 빠진 기록만 있으면 `partial`을 반환한다.
- `query_security_events(..., order_by="knownAt", latest_first=True, limit=5)`는 플랫폼이 가장 최근에 인지한 이벤트부터 최대 5건을 반환한다. 인지 시각이 같으면 참조, 원본 공급원, 발생 시각 순으로 오름차순 정렬한다. 인지 시각을 읽을 권한이 없으면 `restricted`를 반환한다. 기본 정렬 기준은 발생 시각이다.
- `lookup_observations(..., schema_version="s1", config="base")`는 추적 기록과 분석 이력 양쪽에서 스키마 버전과 분석 설정이 모두 일치하는 자료만 대조한다. 조건을 벗어난 추적 기록에는 `restricted`를, 조건에 맞는 추적 기록에 대응하는 분석본이 없으면 `no-snapshot`을 반환한다.

세 예제는 로컬 합성 자료를 사용한다. 실제 카탈로그나 보안 정보 및 이벤트 관리(SIEM) 시스템에 연결하지 않으며 추적 기록과 분석 이력을 직접 수집하지 않는다.

## 실행 자원, 원본 출처, 분석 인덱스로 조회 범위 좁히기

- `query_workload_page(..., resource=("kubernetes", "cluster-a", "uid"))`는 클러스터와 파드의 고유 식별자(UID)가 모두 일치하는 관계만 페이지에 담는다. 사전 승인된 자료에서 자원을 식별할 수 없는 관계가 남으면 결과는 `partial`이다. 자원 조건을 바꾸거나 빼면 커서 없이 첫 페이지부터 조회한다.
- `query_agent_evidence(..., expected_source="probe", expected_ref="R/a")`는 다른 출처의 같은 참조를 제외한 뒤 결과 한도를 적용한다. 출처가 불분명한 기록은 반환하지 않고 누락 사유를 남긴다. 이 조건은 조회 권한을 부여하지 않는다.
- `lookup_observations(..., config="base", index_digest="idx1")`는 분석 설정과 인덱스 지문이 모두 일치하는 추적 기록과 분석 이력을 대조한다. 조건에서 벗어난 추적 기록에는 `restricted`를, 조건에 맞는 분석 이력이 없으면 `no-snapshot`을 반환한다.

세 함수는 호출자가 제공한 로컬 자료를 읽는다. 합성 입력으로 확인했으며 실제 인프라나 외부 공급원에서 자료를 수집하지 않는다.

## 자산 관계와 기록 시각으로 근거 고르기

- `query_assets(..., service="map", deployment="blue", claim_kind="observed")`는 해당 서비스의 지정한 배포에서 관측한 자산을 찾는다. 선언한 관계만 찾으려면 `"declared"`를 쓴다. 다른 서비스의 관측으로 조건을 채우지 않는다. 선택한 자산의 공유 관계는 함께 반환하므로 소유자 기록이 서로 다르면 충돌을 확인할 수 있다. 대상 관계의 유형을 알 수 없으면 결과가 불완전할 수 있어 `partial`로 표시한다.
- 담당자가 두 서비스의 공유 자산을 찾을 때는 `query_assets(..., service="map", shared_with="tiles")`를 쓴다. 같은 조직과 환경에서 조회 시점에 두 서비스의 관계가 모두 유효하고 인지 시점까지 확인된 자산만 고른다. 배포와 관계 유형 조건은 첫 서비스에만 적용한다. 선택한 자산에 제3자가 다른 소유자를 기록했다면 그 근거도 함께 보여 준다.
- `query_security_events(..., min_delay=60)`는 발생 후 60초 이상 지나서 알게 된 이벤트를 고른 뒤 결과 수를 제한한다. 발생 시각과 인지 시각을 모두 읽을 권한이 필요하다. 이 조건으로 수집 공백이나 중복 제거 중 발견한 복제본 간 충돌을 숨기지 않는다.
- `query_security_events(..., min_delay=10, max_delay=60)`은 발생 후 10초 이상 60초 이내에 알게 된 이벤트를 고른다. 상한만 지정할 수도 있다. 두 시각을 읽을 권한과 결과 수 제한은 위와 같이 적용한다.
- `lookup_observations(..., trace_known_since=4, known_at=7)`는 시각 4를 지나 7까지 새로 파악한 요청 추적 기록을 분석 이력과 대조한다. 시각 4 이전의 분석도 비교에 쓴다. 범위 밖의 추적 기록에는 `no-snapshot`을, 인지 시각이 없는 기록에는 `unknown`을 반환한다.

세 함수는 호출자가 제공한 로컬 자료를 읽는다. 합성 자료로 검증했으며 실제 수집이나 운영 환경의 권한 집행은 확인하지 않았다.

## 출처와 신선도로 근거 고르기

- `query_workload_page(..., source="watch")`는 지정한 출처의 관계만 페이지에 담는다. 조회 범위 안에 출처가 빠진 관계가 있으면 결과를 `partial`로 표시한다. 출처를 바꾸거나 조건을 빼면 커서 없이 첫 페이지부터 조회한다.
- `query_agent_evidence(..., fresh_only=True, as_of=10, max_age=3)`는 시각 7부터 10까지 수집한 근거를 고른 뒤 결과 수를 제한한다. 오래된 기록이나 수집 시각을 알 수 없는 기록을 제외해도 그 사유는 `gaps`에 남긴다.
- `lookup_observations(..., trace_source="probe")`는 지정한 출처의 요청 추적 기록을 다른 출처의 분석 이력과도 대조한다. 추적 기록의 출처가 없거나 다르면 해당 항목에 `restricted`를 반환한다.
- `lookup_observations(..., trace_target_at="3")`은 대상 시각이 문자열 `"3"`과 정확히 일치하는 요청 추적 기록을 고른다. 대상 시각이 없거나 다르면 `restricted`를 반환한다. 분석 이력에는 이 조건을 적용하지 않으므로 다른 시각에 분석한 빌드와도 대조할 수 있다. 이 예시와 공유 자산, 이벤트 지연 조회는 모두 합성 입력을 사용하며 실제 추적 기록이나 자산, 보안 이벤트를 수집하지 않는다.

세 함수는 호출자가 제공한 로컬 자료를 읽는다. 합성 자료로 확인했으며 외부 공급원의 실제 수집과 운영 환경의 권한 집행은 검증하지 않았다.

### 실행 플랫폼과 근거 수집 시각으로 좁혀 보기

- 개별 자원 식별자를 모르면 `query_workload_page(..., platform="eks")`로 실행 플랫폼을 지정한다. `eks`, `kubernetes`, `ecs`, `vm`을 구분한 뒤 페이지 한도를 적용한다. 사전 승인된 자료에 식별할 수 없는 자원이 남으면 결과는 `partial`이다. 플랫폼을 바꾸거나 조건을 빼면 커서 없이 첫 페이지부터 조회한다.
- `query_agent_sources(..., fresh_only=True, as_of=10, source_max_age={"archive": 3, "metrics": 1})`는 archive에서는 시각 7부터 10까지, metrics에서는 9부터 10까지 수집한 기록만 공급원별 한도에 포함한다. 두 공급원에 같은 기준을 쓰려면 `source_max_age` 대신 `max_age`를 지정한다. 오래됐거나 수집 시각이 빠진 기록을 제외해도 그 사유는 각 공급원의 `gaps`에 남는다.
- `lookup_observations(..., trace_target_at="04", trace_collected_at="09")`는 대상 시각과 수집 시각이 각각 지정한 문자열과 일치하는 요청 추적 기록을 고른다. 수집 시각이 없거나 다르면 해당 기록에 `restricted`를 반환한다. 이 조건은 정적 분석 이력에 적용하지 않는다. `known_at=6`만 지정하면 플랫폼이 시각 6까지 인지한 분석 이력으로 대조 범위를 제한한다. 요청 추적 기록에도 같은 시각 기준을 적용하려면 `known_at=6, check_trace_time=True`를 함께 지정한다.

이 예제는 합성 입력을 사용한다. 실제 환경에서 자료를 수집하거나 운영 권한을 집행하는 동작은 확인하지 않았다.

### 출처와 인지 시각을 기준으로 근거 조회하기

- `query_assets(..., deployment="east", claim_kind="observed", claim_source="scan")`은 지정한 서비스의 east 배포에서 scan이 관측한 자산을 찾는다. 한 관계가 모든 조건을 충족해야 한다. 선택한 자산에 대해서는 다른 출처가 기록한 공유 관계와 소유권 충돌도 함께 보여 준다. 출처가 빠져 일치 여부를 판단할 수 없으면 결과가 `partial`일 수 있다.
- `query_security_events(..., order_by="delay", latest_first=True, limit=3)`은 사건 발생부터 플랫폼이 사건을 인지할 때까지 걸린 시간이 긴 순서로 최대 세 건을 반환한다. 두 시각 중 하나라도 조회 권한이 없으면 `restricted`를 반환한다.
- `lookup_observations(..., analysis_known_since=4, known_at=8)`은 플랫폼이 시각 4 이후부터 8까지 인지한 분석 이력만 기존 요청 추적 기록과 대조한다. 시각 4는 제외하고 8은 포함한다. 요청 추적 기록의 인지 시각도 제한하려면 `trace_known_since`로 별도의 하한을 지정한다. 두 구간의 상한은 `known_at`으로 같다.

세 예제는 합성 자료를 사용하는 로컬 조회다. 실제 공급원에서 자료를 수집하거나 운영 환경에서 권한을 집행하는 동작은 검증하지 않았다.

### 클러스터와 분석 출처를 좁히고 최근 근거부터 읽기

- `query_workload_page(..., platform="eks", cluster_id="blue")`로 개별 Pod의 식별자를 몰라도 blue 클러스터의 워크로드를 페이지별로 읽을 수 있다. 클러스터를 지정할 때는 `eks` 또는 `kubernetes`를 함께 지정한다. 조건을 바꾸면 기존 커서를 버리고 첫 페이지부터 조회한다.
- `query_agent_evidence(..., newest_first=True, limit=3)`는 수집 시각이 가장 최근인 근거부터 최대 세 건을 반환한다. 시각이 같으면 입력 순서를 유지한다. 시각을 확인할 수 없는 기록은 제외하고 `gaps`에 `freshness-unknown`을 남긴다.
- `lookup_observations(..., trace_source="span", analysis_source="index")`는 span에서 받은 요청 추적 기록과 index에서 받은 정적 분석 이력만 대조한다. 출처가 없거나 지정한 출처와 다른 분석은 후보에서 제외한다.

이 예제에서는 합성 자료를 로컬에서 조회했다. 실제 클러스터와 분석 시스템에서 자료를 수집하거나 운영 권한을 집행하는 동작은 확인하지 않았다.

### 공급자 범위와 분석 대상 시각으로 조회하고 공급원별 건수 제한하기

- `query_assets(..., provider_scope="east")`는 자원 식별자를 몰라도 east 범위에서 서비스가 사용하는 큐와 디스크를 함께 찾는다. `resource_kind="queue"`를 추가하면 큐만 남는다. 공유 큐의 소유권 기록이 서로 다르면 `conflict`를 반환하고 소유자 판정을 보류한다.
- `query_security_events(..., per_source_limit=2, limit=5)`는 정렬된 목록에서 원본 공급원별로 최대 두 건씩 남긴 뒤 전체에서 앞의 다섯 건까지만 반환한다. 어느 한도에서든 결과가 줄면 `truncated`를 표시한다. 공급원 필드를 읽을 권한이 없으면 `restricted`를 반환한다.
- `lookup_observations(..., analysis_target_at="2026-01-02T10:00:00Z")`는 정적 분석의 대상 시각이 지정한 문자열과 정확히 일치하는 이력만 대조한다. 요청 추적 기록의 대상 시각은 달라도 된다. 플랫폼이 해당 이력을 언제까지 알았는지는 `known_at`으로 따로 제한한다.

세 예제는 합성 자료를 사용하는 로컬 조회다. 실제 자산 공급원이나 보안 이벤트 시스템에 연결하지 않았으며 운영 환경에서의 추적 기록 수집도 검증하지 않았다.

### ECS 계정으로 범위를 좁히고 수집 시각으로 근거 고르기

- `query_workload_page(..., platform="ecs", ecs_account="a")`는 계정 a의 여러 리전에서 실행한 태스크를 페이지별로 반환한다. 다른 계정의 동명 태스크는 제외한다. 계정 조건을 바꾸거나 빼면 첫 페이지부터 다시 조회한다.
- `query_agent_sources(..., newest_first=True, limit=2)`는 읽을 수 있는 공급원마다 최근에 수집한 근거를 최대 두 건씩 반환한다. 수집 시각이 같으면 입력 순서를 유지한다. 시각을 알 수 없는 기록은 제외하고 해당 공급원의 `gaps`에 `freshness-unknown`을 남긴다.
- `lookup_observations(..., analysis_collected_at="12")`는 정적 분석 자료의 수집 시각이 문자열 `"12"`와 정확히 일치하는 이력만 대조한다. 요청 추적 기록의 수집 시각은 달라도 된다. 플랫폼이 이력을 인지한 시점은 `known_at`으로 따로 제한한다.

세 예제는 로컬에서 합성 자료를 조회한다. 실제 AWS 연동과 외부 자료 수집, 운영 환경의 권한 집행은 검증하지 않았다.

### 공유 자산 찾기, 공급원별 이벤트 정렬, 단일 요청의 분석 이력 조회

- `query_assets(..., service="reader", shared_only=True)`는 조사 시점에 다른 서비스도 함께 쓰는 자산만 반환한다. 같은 서비스의 배포가 여러 개여도 공유로 보지 않는다. `shared_with="writer"`를 함께 지정하면 두 서비스가 모두 쓰는 자산으로 좁힌다. 공유 상대의 유효 기간이 불분명하면 그 기록만으로 공유를 확정하지 않고 결과에 `partial`을 표시한다. 소유권이 충돌하면 관련 근거를 함께 반환하고 `conflict`를 표시한다.
- `query_security_events(..., order_by="source")`는 보안 이벤트를 공급원 이름순으로 묶고 각 묶음 안에서는 발생 시각이 이른 순서로 보여 준다. `latest_first=True`는 공급원 순서만 뒤집는다. 정렬한 뒤 공급원별 한도와 전체 한도를 차례로 적용한다. 공급원 필드를 읽을 권한이 없으면 `restricted`를 반환한다.
- `lookup_observation(trace, analyses, analysis_known_since=4, known_at=8)`은 요청 추적 기록 한 건을 플랫폼이 시각 4 이후부터 8까지 인지한 분석본과 대조한다. 시각 4는 제외하고 8은 포함한다. 이 조건은 요청 자체의 발생 시각을 제한하지 않는다.

세 예제는 합성 자료로 로컬 조회 함수를 검증했다. 실제 자산 동기화, 외부 보안 이벤트 연동, 운영 환경의 추적 기록 수집은 확인하지 않았다.

### ECS 리전, 근거 수집 구간, 분석 출처로 조회 범위 좁히기

- `query_workload_page(..., platform="ecs", ecs_region="south", ecs_account="a")`는 계정 a의 south 리전에 있는 태스크만 페이지별로 반환한다. 계정을 생략하면 읽을 수 있는 모든 계정에서 해당 리전을 조회한다. 리전 조건을 바꾸거나 빼면 첫 페이지부터 다시 조회한다.
- `query_agent_evidence(..., collected_since=4, as_of=8, max_age=2)`는 시각 4 이후부터 8까지 수집한 근거에 결과 한도를 적용한다. 시각 6보다 이른 근거에는 `stale`을 표시한다. 수집 시각이 불분명한 근거는 제외하고 `gaps`에 `freshness-unknown`을 남긴다. `query_agent_sources`에서도 같은 구간을 각 공급원에 적용할 수 있다.
- `lookup_observation(trace, analyses, analysis_source="index")`은 요청 추적 기록 한 건을 출처가 `index`인 분석본과만 대조한다. 다른 출처의 분석본으로 빈 결과를 채우지 않는다. 출처가 일치해도 빌드가 다르면 `mismatch`를 반환한다.

세 예제는 로컬 합성 자료를 사용한다. 실제 AWS 연동, 실시간 수집과 운영 환경의 권한 집행은 확인하지 않았다.

### 충돌 자산, 보안 이벤트의 참조값, 분석 대상 시점으로 조사하기

- `query_assets(..., conflicts_only=True)`는 소유자 주장이 서로 다른 자산의 근거를 출처별로 돌려준다. `require_revisions=True`도 지정하면 같은 서비스와 배포에 대해 카탈로그나 매핑 버전이 다른 자산도 포함한다. 충돌이 확인된 자산이 없어도 근거가 불완전하면 `partial`을 유지한다.
- `query_security_events(..., order_by="referenceThenTime")`은 원본 참조값 순으로 이벤트를 묶는다. 같은 참조값 안에서는 발생 시각이 이른 순서로 정렬한다. `latest_first=True`는 참조값 순서만 뒤집는다. 참조값을 읽을 권한이 없으면 `restricted`를 반환한다.
- `lookup_observation(trace, analyses, analysis_target_at="10", analysis_source="index")`은 요청 추적 기록 한 건을 출처가 `index`이고 분석 대상 시점이 `"10"`인 분석본과만 대조한다. 요청 발생 시각과 플랫폼이 분석본을 인지한 시각은 별도로 다룬다.

세 예제는 합성 자료로 로컬 조회를 검증했다. 실제 자산 동기화, 외부 보안 이벤트 공급원 연동과 운영 환경의 추적 기록 수집은 확인하지 않았다.

### 가상 머신과 수집 근거의 조회 범위 좁히기

- `query_workload_page(..., platform="vm", vm_scope="pool")`은 공급 범위가 `pool`인 가상 머신만 조회한다. 인스턴스 식별자가 같아도 생성 세대별 근거는 따로 표시한다. 공급 범위를 바꾸거나 생략하면 첫 페이지부터 다시 조회한다.
- `query_agent_sources(..., as_of=5, max_age=3, collected_since=3, source_collected_since={"stream": 4})`는 공통 시작 시각과 공급원별 시작 시각 중 늦은 시각을 기준으로 삼는다. 시작 시각은 제외하고 종료 시각은 포함한다. 정수 시각을 쓰는 이 예에서 `stream`은 시각 5에 수집한 근거만, 나머지 공급원은 시각 4와 5에 수집한 근거를 반환한다.
- `compare_analysis_runs(..., before="r1", after="r2", analysis_source="index")`는 두 분석 실행 모두 출처가 `index`인 기록만 비교한다. 한쪽이 없으면 `no-snapshot`을 반환한다. 다른 출처에 같은 실행 번호가 있어도 비교에 쓰지 않는다.

세 예제는 로컬 합성 자료로 확인했다. 실제 가상 머신 연동, 외부 공급원에서의 수집과 운영 환경의 권한 집행은 검증하지 않았다.

### 자산 소유자와 근거의 출처로 조회 범위 좁히기

- `query_assets(..., deployment="blue", claim_source="inventory", claim_owner="storage")`는 대상 서비스의 같은 기록에서 배포와 출처가 일치하고 소유자가 `storage`로 기재된 자산을 찾는다. 선택한 자산의 다른 소유권 주장도 함께 보여 준다. 주장이 충돌하면 `conflict`를 반환하고 소유자 판정을 보류한다.
- `query_security_events(..., per_pair_limit=1, per_source_limit=2, limit=5)`는 정렬한 이벤트에서 출처와 원본 참조값이 같은 기록을 한 건씩 남긴다. 이어서 출처별로 최대 두 건, 전체에서 최대 다섯 건을 반환한다. 두 필드 중 하나라도 읽을 수 없으면 `restricted`를, 한도 때문에 기록을 생략하면 `truncated`를 반환한다.
- `compare_analysis_runs(..., before="left", after="right", before_source="archive", after_source="live")`는 보관소의 이전 실행과 새 공급원의 이후 실행을 비교한다. 공통 출처 조건인 `analysis_source`도 지정하면 각 실행이 두 조건을 모두 만족해야 한다. 한쪽에 일치하는 기록이 없으면 해당 실행에 `no-snapshot`을 표시한다.

로컬 합성 자료로 조회 결과를 확인했다. 실제 자산 동기화, 외부 보안 이벤트 연동과 분석기 실행은 검증하지 않았다.

- `query_workload_page(..., platform="vm", vm_scope="west", vm_instance_id="node")`는 지정한 공급 범위에서 같은 가상 머신 식별자를 쓰는 연결을 찾는다. 조회 시점(`valid_at`)에 유효하고 `known_at`까지 수집된 연결만 보여 주며 생성 세대가 다른 연결을 구분한다. 사전 승인된 입력에서 세대가 빠진 연결은 불완전한 근거로 남긴다. 식별자 조건을 바꾸면 첫 페이지부터 다시 조회한다.
- `query_agent_sources(..., as_of=10, max_age=2, source_fresh_only={"events": True})`는 `events`에서 수집 시각이 8부터 10까지인 참조만 반환한다. 다른 출처에서는 오래됐거나 시각을 모르는 참조도 한계와 함께 보여 준다. 공통 조건인 `fresh_only=True`는 개별 출처에서 해제할 수 없다.
- `compare_analysis_runs(..., before_known_at=3, after_known_at=7)`는 이전 실행은 시각 3까지, 이후 실행은 시각 7까지 알려진 자료로 비교한다. 공통 상한인 `known_at`도 지정하면 실행마다 두 상한 중 이른 시각까지 포함한다. 상한이 있는 실행에서 인지 시각이 빠지면 차이를 확정하지 않는다.

세 함수는 합성 자료로 검증했다. 실제 가상 머신 연결, 외부 자료 수집과 분석기 실행은 확인하지 않았다.

- `query_assets(..., claim_source="inventory", claim_mapping_revision="m5")`는 요청한 서비스의 같은 연결 기록에서 출처와 매핑 버전이 모두 일치하는 자산을 찾는다. 선택한 자산의 다른 버전과 소유권 주장도 함께 보여 준다. 버전 충돌까지 판정하려면 `require_revisions=True`를 지정한다. 버전이 빠져 일치 여부를 판단할 수 없으면 결과가 비어도 부분 조회로 표시한다.
- `query_security_events(..., per_reference_limit=2)`는 공급원이 달라도 원본 참조값이 같으면 정렬 순서대로 두 건까지만 남긴다. 참조값을 읽을 권한이 필요하다. 한도를 함께 지정하면 공급원과 참조값의 쌍별로 먼저 제한하고, 이어서 참조값별, 공급원별, 전체 순으로 제한한다.
- `lookup_observation(trace, analyses, analysis_collected_at="12")`는 요청 추적 기록 한 건을 수집 시각이 정확히 `"12"`인 분석본과 대조한다. 출처와 분석 대상 시각도 지정하면 세 조건을 모두 만족해야 한다. 수집 시각이 없는 분석본은 이 조건에 맞지 않는다.

세 조회는 합성 입력으로 확인했다. 실제 카탈로그 동기화, 보안 이벤트 수집과 분석기 실행은 검증하지 않았다.

- `query_workload_page(..., valid_at=3, collected_since=6, known_at=9)`는 시각 3에 유효했던 연결 중 시각 6을 지나 9까지 수집한 것만 보여 준다. 수집 시각을 모르는 연결이 있으면 결과가 불완전할 수 있다. 수집 하한을 바꾸면 첫 페이지부터 다시 조회한다.
- `query_agent_sources(..., source_newest_first={"events": True})`는 `events`에서 수집 시각이 가장 최근인 기록부터 한도만큼 고른다. 시각을 모르는 기록은 제외하고 누락 사유를 남긴다. 다른 출처는 입력 순서를 유지한다. 공통 옵션인 `newest_first=True`를 지정하면 모든 출처에 최신순을 적용한다.
- `compare_analysis_runs(..., before_target_at="12", after_target_at="14")`는 이전 실행과 이후 실행에서 분석 대상 시각이 각각 지정한 문자열과 일치하는 기록을 비교한다. 해당 시각에 기록이 여럿이고 내용이 충돌하면 차이를 확정하지 않는다. 플랫폼이 기록을 언제 알았는지는 `known_at`으로 따로 제한한다.

세 함수는 합성 입력으로 확인했다. 실제 인프라와 외부 출처에서의 자료 수집, 분석기 실행은 검증하지 않았다.

- `query_mapping_candidates(..., expected_slot="cache")`는 배포에서 한 자원이 맡을 역할(슬롯)을 골라 후보를 조회한다. 같은 슬롯에 서로 다른 자원이 제안되면 각 자원과 출처를 함께 보여 준다. 슬롯을 생략하면 전체를 조회한다. 슬롯이 누락된 제안은 불완전한 근거로 표시한다. 권한은 슬롯을 고르기 전에 확인한다.
- `query_security_events(..., per_occurrence_limit=2)`는 발생 시각을 읽을 수 있을 때 같은 초에 발생한 이벤트를 정렬된 순서대로 최대 두 건씩 남긴다. 출처별 한도를 먼저 적용하고 전체 한도는 마지막에 적용한다. 이 과정에서 행이 빠지면 상태는 `truncated`다.
- `compare_analysis_runs(..., before_collected_at="15", after_collected_at="21")`는 이전 실행에서 수집 시각이 `"15"`인 분석본과 이후 실행에서 수집 시각이 `"21"`인 분석본을 비교한다. 분석 대상 시각과 플랫폼이 근거를 알게 된 시각은 별도로 지정할 수 있다.

합성 자료로 세 조회를 검증했다. 실제 자원 매핑 확정과 외부 동기화, 보안 정보 및 이벤트 관리(SIEM) 시스템의 자료 수집, 분석기 실행은 검증하지 않았다.

### 조회 시점을 나눠서 비교하기

- 배포가 겹치면 `query_workload_requests(..., occurred_from=4, occurred_until=6, known_at=9)`로 시각 4 이상 6 미만에 발생한 요청을 고른다. 같은 구간에서 `known_at`만 바꾸면 그때까지 수집한 근거로 각 요청의 빌드를 비교할 수 있다. 관측 근거가 없는 요청도 `unknown`으로 남는다.
- `query_agent_sources(..., as_of=6, max_age=2, source_as_of={"audit": 4})`는 audit 출처의 자료를 시각 4까지 조회하고 그 시점을 기준으로 신선도를 판단한다. 나머지 출처에는 공통 시각 6을 적용한다. 개별 시각이 공통 시각보다 늦으면 공통 시각을 쓴다.
- `compare_analysis_runs(..., known_at=5, before_known_since=0, after_known_since=4)`는 플랫폼이 이전 실행에 대해 시각 0 이후에 알게 된 분석본과 이후 실행에 대해 시각 4 이후에 알게 된 분석본을 비교한다. 두 실행 모두 시각 5까지의 근거를 포함한다. 실행별 상한을 더 이르게 설정하면 해당 상한까지만 조회한다.

세 예시는 정수 시각을 쓰는 합성 자료로 확인했다. 실제 인프라와 외부 출처에서 자료를 수집하거나 분석기를 다시 실행하지 않았다.

### 후보와 이벤트, 분석본을 구분해 조회하기

- `query_mapping_candidates(..., summarize_sources=True)`를 호출하면 각 후보의 `latest_by_source`에서 출처별 마지막 수집 시각을 확인할 수 있다. 같은 출처가 반복해서 제안해도 조회 시점까지 허용된 제안 중 가장 늦은 시각만 요약에 남는다. 원래 제안 목록과 충돌 판정은 그대로 유지한다.
- `query_security_events(..., per_known_limit=1)`은 플랫폼이 같은 초에 알게 된 이벤트 중 정렬 순서상 첫 건만 남긴다. 인지 시각을 읽을 권한이 필요하다. 발생 시각별 한도, 인지 시각별 한도, 전체 한도 순으로 적용하며 한도 때문에 행이 빠지면 상태는 `truncated`가 된다.
- `compare_analysis_runs(..., before_index_digest="A", after_index_digest="B")`는 이전 실행에서 색인 지문이 A인 분석본과 이후 실행에서 지문이 B인 분석본을 비교한다. 한쪽만 지정하면 그쪽만 좁힌다. 지정한 지문과 일치하는 분석본이 없으면 해당 실행에 `no-snapshot`을 표시한다.

세 조회는 합성 자료로 검증했다. 자원 매핑 자동 확정, 외부 자료 수집, 분석기 실행은 검증 범위에서 제외했다.

### 조사할 요청과 근거 유형, 분석기 버전 선택하기

- `query_workload_requests(..., request_ids={"x", "y"}, occurred_from=5, occurred_until=8)`은 읽기가 허용된 입력에서 시각 5 이상 8 미만에 발생한 요청 x와 y를 찾는다. 같은 식별자가 반복돼도 입력 순서대로 각각 반환한다. 식별자 조건을 생략하면 구간 전체를 조회한다. 빈 집합이나 공백뿐인 식별자는 오류로 처리하고, 일치하는 요청이 없으면 빈 목록을 반환한다.
- `query_agent_sources(..., source_include_kind={"journal": True})`는 journal의 근거에만 관측 사실인지 정적 후보인지 등 유형을 표시한다. 유형을 알 수 없으면 해당 기록에 `unknown`을 표시하고 누락 사유에 `kind-unknown`을 남긴다. 전역 옵션 `include_kind=True`를 함께 쓰면 허용된 모든 공급원의 유형을 표시한다.
- `compare_analysis_runs(..., before_analyzer_version="v1", after_analyzer_version="v2")`는 이전 실행에서 분석기 v1을 쓴 기록과 이후 실행에서 v2를 쓴 기록을 비교한다. 색인 지문도 지정하면 같은 기록에서 두 조건을 모두 충족해야 한다. 일치하는 기록이 없으면 해당 실행에 `no-snapshot`을 표시한다.

세 함수는 로컬 합성 자료로 검증했다. 실제 인프라 수집과 운영 권한 집행, 외부 공급원 연결, 분석기 실행은 확인하지 않았다.

### 매핑 충돌의 출처, 수집 지연별 상한과 분석 스키마 비교

- `query_mapping_candidates(..., report_source_conflicts=True)`는 한 배포에서 자원 하나를 선택해야 하는 자리(슬롯)마다 서로 다른 자원을 둘 이상 제안한 출처를 `conflicting_sources`에 이름순으로 나열한다. 조회 시점에 유효하고 읽을 수 있는 제안만 센다. 출처마다 자원을 하나씩 제안했지만 서로 의견이 다르면 슬롯은 `conflict`이고 목록은 비어 있다. 자원을 자동으로 확정하지 않는다.
- `query_security_events(..., per_delay_limit=2)`는 발생 시각과 인지 시각을 모두 읽을 수 있을 때 두 시각의 차이가 같은 사건을 지연 시간(초)별로 최대 두 건씩 남긴다. 정렬과 인지 시각별 상한을 적용한 뒤 이 조건을 적용하고 마지막에 전체 건수를 제한한다.
- `compare_analysis_runs(..., before_schema_version="v1", after_schema_version="v2")`는 이전 실행의 스키마 v1 기록과 이후 실행의 v2 기록을 비교한다. 분석기 버전과 색인 지문도 지정하면 한 기록이 모든 조건을 충족해야 한다. 해당 기록이 없으면 `no-snapshot`으로 표시한다.

로컬 합성 입력에서 세 조회 함수를 각각 확인했다. 실제 공급원 수집, 운영 권한 집행과 분석기 실행은 검증하지 않았다.

### 요청 시각과 원본 참조, 분석 설정으로 조회 범위 좁히기

- `query_workload_requests(..., request_pairs={("x", 5), ("y", 6)})`는 시각 5의 요청 x와 시각 6의 요청 y를 찾는다. 시각이 뒤바뀐 요청은 제외한다. 같은 쌍이 여러 번 관측되면 입력 순서대로 각각의 실행 근거를 반환한다. 식별자와 시간 구간도 지정하면 모든 조건을 적용한다.
- `query_agent_evidence(..., expected_source="archive", expected_refs={"A", "B"}, newest_first=True, limit=2)`는 archive에서 두 원본 참조에 해당하는 기록을 합쳐 수집 시각이 가장 늦은 두 건까지 반환한다. 단일 참조 `expected_ref`도 지정하면 두 조건에 모두 맞는 기록만 남는다.
- `compare_analysis_runs(..., before="a", after="a", before_config="base", after_config="expanded")`는 실행 번호가 같아도 서로 다른 두 설정을 명시하면 각 설정의 분석본을 비교한다. 한쪽에서 여러 분석본이 충돌하면 차이를 확정하지 않는다.

요청 쌍과 원본 참조 목록은 비어 있지 않은 집합으로 지정한다. 합성 자료로 로컬 조회를 확인했으며 실제 인프라 수집, 외부 원본 조회와 분석기 실행은 검증하지 않았다.

### 새로 들어온 근거와 같은 시각에 발생한 사건 조회하기

- `query_mapping_candidates(..., valid_at=4, collected_since=6, known_at=8)`는 시각 4에 유효한 매핑 제안 중 시각 6을 지나 8까지 수집한 제안만 비교한다. 출처별 요약과 충돌 판정도 이 구간에 한정된다. 구간 안에 후보가 하나뿐이어도 전체 이력에서 매핑이 확정됐다는 뜻은 아니다.
- `query_security_events(..., per_source_occurrence_limit=2)`는 같은 초에 발생한 사건을 공급원마다 최대 두 건씩 남긴다. 공급원과 발생 시각을 모두 읽을 수 있어야 한다. 지연 시간별 한도 다음에 이 한도를 적용하고 마지막에 전체 건수를 제한한다. 한도를 넘어 사건을 생략하면 `truncated`를 반환한다.
- `lookup_observation(..., trace_known_since=3, known_at=6)`는 시각 3을 지나 6까지 플랫폼이 알게 된 요청 실행 기록(Trace) 한 건을 분석본과 대조한다. 시각 3 이전의 분석본도 비교 대상이다. 실행 기록의 인지 시각이 없으면 `unknown`을 반환한다.

세 함수는 합성 입력으로 각각 확인했다. 실제 수집과 운영 환경의 권한 집행은 검증하지 않았다.

### 관측 출처와 원본 참조로 조회 범위 좁히기

- `query_workload_requests(..., request_sources={"meter"})`는 같은 시각에 같은 요청 번호가 기록돼도 요청을 관측한 출처가 `meter`인 기록만 고른다. 배포 연결의 출처는 따로 유지한다. 관측을 확인할 수 없거나 실행 위치를 볼 권한이 없으면 출처 조건과 관계없이 기존의 미확인·제한 결과를 남긴다.
- `query_agent_sources(..., source_ref_sets={"log": {"a", "b"}, "trace": {"c"}})`는 읽을 수 있는 공급원마다 원본 참조를 하나 이상 지정해 조회한다. 같은 공급원에 `source_refs`로 단일 참조도 지정하면 두 조건을 모두 만족하는 근거만 건수 한도에 포함한다.
- `lookup_observations(..., trace_sources={"east", "west"})`는 요청 실행 기록(Trace)의 출처를 두 곳으로 한정한다. `trace_source`도 지정하면 두 조건을 모두 적용한다. 선택 범위 밖의 기록은 `restricted`로 표시하며 빈 집합이나 잘못된 집합을 주면 모든 기록을 제한한다. 분석본의 출처는 `analysis_source`로 따로 지정한다.

세 조회는 로컬 합성 자료에 한정한다. 실제 수집과 운영 권한 집행은 확인하지 않았다.

### 출처별로 매핑 후보와 분석본을 비교하고 사건 수를 제한하기

- `query_mapping_candidates(..., proposal_sources={"inventory", "audit"}, summarize_sources=True, report_source_conflicts=True)`는 미리 조회 권한을 확인한 제안 중에서 두 수집원이 제안한 후보만 비교한다. 출처별 최신 수집 시각과 충돌도 이 범위에서 집계한다. 출처가 빠진 제안은 결과가 불완전하다는 표시로 남긴다. 후보가 하나여도 연결을 확정하지 않는다. 출처를 지정할 때는 비어 있지 않은 문자열을 하나 이상 집합에 담는다.
- `query_security_events(..., per_source_known_limit=2)`는 같은 공급원에서 플랫폼이 같은 시각에 인지한 사건을 최대 두 건까지 보여 준다. 공급원과 인지 시각을 모두 읽을 수 있어야 한다. 공급원별 발생 시각 한도를 먼저 적용하고 전체 한도를 마지막에 적용한다.
- `lookup_observations(..., analysis_sources={"index", "mirror"})`는 두 출처의 분석본만 요청 실행 기록과 대조한다. `analysis_source`도 지정하면 두 조건을 모두 만족해야 한다. 빈 집합이나 잘못된 값을 주면 비교할 분석본이 남지 않는다. 요청 기록의 출처는 `trace_sources`로 따로 고른다.

세 예시는 합성 자료를 사용하는 로컬 조회에 한정한다. 실제 공급원 연동과 운영 환경의 권한 집행은 검증하지 않았다.

### 요청과 분석본의 출처를 구분하고 공급원별로 버전 고르기

- `query_workload_requests(..., request_triples={("x", 5, "edge"), ("y", 6, "worker")})`는 요청 번호와 발생 시각으로 조회 범위를 정한다. 이 범위에서 관측을 볼 수 있으면 지정한 출처와 일치하는 기록만 남긴다. 두 요청의 출처가 서로 바뀌면 둘 다 제외한다. 관측을 확인할 수 없거나 실행 위치를 볼 권한이 없으면 미확인·제한 상태를 유지한다.
- `query_agent_sources(..., source_version_sets={"log": {"v1", "v2"}, "trace": {"v3"}})`는 읽을 수 있는 공급원마다 원본 버전을 하나 이상 지정한다. `source_versions`로 단일 버전도 지정하면 두 조건을 모두 만족하는 근거만 건수 한도에 포함한다. 버전 불일치는 `version-mismatch`로 남긴다.
- `lookup_observations(..., analysis_source_targets={("index", "first"), ("archive", "second")})`는 분석본의 출처와 분석 대상 시점이 지정한 쌍과 일치할 때만 요청 실행 기록과 대조한다. 빈 집합이나 잘못된 값을 주면 비교할 분석본이 남지 않는다.

세 조건은 기존 조회 조건과 함께 적용한다. 예시는 로컬 합성 자료로 검증했으며 실제 수집과 운영 환경의 권한 집행은 확인하지 않았다.

### 자원 역할과 요청 시점에 따라 출처 고르기

- `query_mapping_candidates(..., proposal_pairs={("writer", "inventory"), ("reader", "scan")})`은 자산 조회 권한을 확인한 뒤 쓰기 역할에는 자산 목록의 제안만, 읽기 역할에는 스캔 결과만 반영한다. 역할과 출처가 뒤바뀐 제안은 충돌 집계에서도 제외한다. 역할이나 출처가 빠지면 불완전한 결과로 표시한다. 후보를 실제 연결로 확정하지 않는다.
- 쓰기는 시각 5, 읽기는 시각 8에 같은 출처가 수집한 제안만 비교하려면 `query_mapping_candidates(..., proposal_triples={("writer", "inventory", 5), ("reader", "inventory", 8)})`을 사용한다. 자산 권한을 확인한 뒤 기존 조건도 만족하는 제안만 출처 요약과 충돌 판정에 반영한다. 역할·출처·수집 시각이 누락되면 결과가 불완전하다고 표시한다. 실제 수집과 매핑 확정은 수행하지 않는다.
- `query_security_events(..., per_source_delay_limit=1)`은 공급원마다 사건 발생부터 시스템이 인지하기까지 걸린 시간이 같은 사건을 정렬 순서대로 한 건씩 남긴다. 지연 시간은 초 단위다. 공급원과 두 시각을 모두 읽을 수 있어야 한다. 한도 때문에 사건이 빠지면 `truncated`로 표시한다.
- `lookup_observations(..., trace_source_targets={("pier", "1"), ("bay", "2")})`는 요청 기록의 출처와 조사 대상 시점이 지정한 쌍과 일치할 때만 분석본과 대조한다. 쌍이 맞지 않거나 선택 조건이 잘못되면 해당 기록에 `restricted`를 반환한다. 분석본의 출처와 시점은 `analysis_source_targets`로 따로 지정한다.

세 예시는 기존 조건과 함께 적용한다. 로컬 합성 자료로 조회 함수만 검증했으며 실제 수집과 운영 환경의 권한 집행은 확인하지 않았다.

### 늦게 도착한 요청과 원본 근거 대조하기

- `query_workload_requests(..., request_collected_since=8, known_at=10)`은 시각 8을 넘고 10 이하인 구간에 수집한 요청 관측을 고른다. 시각 4에 발생한 요청이 10에 도착하면 4에 유효했던 워크로드와 빌드를 찾는다. 8 이전에 수집한 배포 기록도 대조에 쓴다. 수집 시각이나 권한을 확인할 수 없는 요청은 기존의 미확인 또는 제한 상태로 남긴다.
- `query_agent_evidence(..., expected_version_refs={("v1", "a"), ("v2", "b")})`는 지정한 버전과 원본 참조가 짝을 이룬 근거만 반환한다. 참조가 `a`인데 버전이 `v2`이면 `version-mismatch`로 표시하고 반환 건수에 넣지 않는다.
- `lookup_observations(..., trace_source_collections={("pier", "9"), ("bay", "10")})`는 같은 요청을 여러 번 수집했을 때 출처별로 지정한 수집 시점의 기록만 분석본과 대조한다. 출처와 수집 시점이 맞지 않으면 `restricted`를 반환한다. 요청의 조사 대상 시점은 `trace_source_targets`로 따로 지정한다.

각 조건은 기존 조회 조건과 함께 적용한다. 세 함수는 로컬 합성 자료로 각각 검증했다. 실제 수집과 운영 환경의 권한 집행은 확인하지 않았다.

### 출처별로 새 기록을 구분하는 방법

- 자산 목록을 시각 8까지, 탐색 기록을 시각 3까지 확인했다면 `query_mapping_candidates(..., proposal_source_since={"inventory": 8, "scan": 3}, collected_since=6, known_at=10)`으로 새 제안을 조회한다. 자산 목록에서는 8을 넘고 탐색 기록과 그 밖의 출처에서는 6을 넘는 제안만 남는다. 시각 10에 수집한 제안도 포함한다. 출처별 요약과 충돌 판정에는 남은 제안만 쓴다.
- `query_security_events(..., per_pair_known_limit=1)`은 출처와 원본 참조, 플랫폼이 이벤트를 인지한 시각이 모두 같으면 정렬 순서상 첫 건만 남긴다. 세 항목을 모두 읽을 권한이 필요하다. 기존 그룹별 상한을 적용한 뒤 전체 건수를 제한하기 전에 처리하며, 결과가 줄면 `truncated`로 표시한다.
- `lookup_observations(..., analysis_source_collections={("north", "2"), ("south", "4")})`는 북쪽 출처에서 시각 2에 수집한 분석본과 남쪽 출처에서 시각 4에 수집한 분석본만 요청과 대조한다. 북쪽에서 시각 4에 다시 수집한 분석본은 제외한다. 빈 집합이나 잘못된 쌍을 넘기면 분석본을 선택하지 않는다.

세 예시는 로컬 합성 자료를 사용한다. 실제 수집, 운영 권한 집행과 자산 매핑 자동 확정은 검증 범위에서 제외했다.

### 수집이 늦거나 같은 기록을 다시 수집했을 때

- 발생 시각이 각각 4와 8인 요청을 시각 10에 함께 수집했다면 `query_workload_requests(..., min_request_delay=6)`은 시각 4의 요청을 골라 당시 자원 세대와 연결한다. 하한에는 0 이상의 정수를 쓴다. 수집 시각을 확인할 수 없거나 실행 근거에 접근이 제한된 경우에는 해당 상태를 유지한다. 발생 시각이 빠지면 입력 오류로 처리한다.
- `query_agent_sources(..., source_version_refs={"east": {("1", "A")}, "west": {("2", "A")}})`는 같은 원본 참조 A에 대해 동쪽 출처에서는 버전 1을, 서쪽 출처에서는 버전 2를 찾는다. 조회 권한이 있는 각 출처에 버전과 참조의 쌍을 하나 이상 지정한다. 참조는 같지만 버전이 다르면 `version-mismatch`로 표시한다.
- `query_agent_sources(..., source_excluded_version_refs={"east": {("1", "A")}}, limit=1)`은 east에서 이미 확인한 원본 A의 버전 1을 빼고 나서 출처별 한도를 적용한다. A의 새 버전과 다른 출처의 같은 버전은 조회 대상에 남는다. 확인한 목록은 호출자가 관리한다.
- `query_agent_sources(..., source_excluded_kind_version_refs={"east": {("observed", "1", "A")}})`는 결과 개수를 제한하기 전에 east에서 관측한 원본 A의 버전 1만 제외한다. 같은 참조와 버전을 쓰는 정적 후보와 다른 출처의 관측 기록은 남는다. 제외 조건을 지정한 출처에서 근거 종류를 확인할 수 없으면 해당 기록을 빼고 누락 사유에 `kind-unknown`을 표시한다.
- `query_agent_sources(..., source_excluded_kind_refs={"east": {("observed", "A")}})`는 결과 개수를 제한하기 전에 east에서 관측한 원본 A의 모든 버전을 제외한다. 같은 참조를 쓰는 정적 후보와 다른 출처의 기록은 남긴다. 원본 버전이나 근거 종류를 확인할 수 없으면 누락 사유를 표시한다.
- `query_agent_sources(..., source_excluded_kind_versions={"east": {("observed", "v1")}})`는 결과 개수를 제한하기 전에 east의 관측 기록 중 버전이 v1인 항목을 원본 참조에 관계없이 제외한다. 다른 출처에는 적용하지 않는다. 참조가 비어 있으면 누락으로 보고한다.
- `query_agent_sources(..., source_collection_ticks={"east": {1, 5}, "west": {3}})`는 조회가 허용된 각 출처에 지정한 수집 시각과 기존 조회 구간을 모두 만족하는 기록만 정렬한 뒤 개수를 제한한다. 각 출처에는 정수를 하나 이상 지정한다. 수집 시각이 없는 기록은 제외하고 `freshness-unknown`으로 알린다. 단일 조회에서는 `expected_collection_ticks={1, 5}`를 쓴다.
- `lookup_observations(..., analysis_run_collections={("one", "2"), ("two", "4")})`는 분석 실행 one의 시각 2 수집본과 two의 시각 4 수집본만 요청과 대조한다. 같은 출처에서 시각 4에 다시 수집한 one의 분석본은 제외한다. 빈 집합이나 잘못된 쌍을 넘기면 분석본을 선택하지 않는다.

각 조건은 기존 조회 조건과 함께 적용한다. 로컬 합성 자료로 세 함수를 각각 검증했다. 실제 수집 지연과 처리 성능, 운영 환경의 권한 집행은 확인하지 않았다.

### 출처와 시각을 함께 지정하는 조회

- 자산 목록은 시각 7까지, 탐색 기록은 시각 8까지 동기화를 마쳤다고 하자. `query_mapping_candidates(..., known_at=10, proposal_source_until={"inventory": 7, "scan": 8})`은 시각 8에 수집한 두 출처의 제안 중 탐색 기록만 후보 요약과 충돌 판정에 반영한다. 출처별 상한과 `known_at` 중 이른 시각까지 포함한다. 상한을 생략한 출처에는 기존 조건이 적용된다. 하한을 넘고 상한 이하인 시각이 없으면 해당 출처의 수집 시각이 확인된 제안은 모두 빠진다.
- `query_security_events(..., per_pair_occurrence_limit=1)`은 출처와 원본 참조, 발생 시각이 초 단위까지 같은 이벤트 중 정렬 순서상 첫 건만 남긴다. 같은 참조라도 다른 초에 발생한 이벤트는 따로 센다. 세 필드 중 하나라도 읽을 수 없으면 `restricted`를 반환한다. 이 조건은 기존 그룹별 상한을 적용한 뒤 전체 건수를 제한하기 전에 적용한다.
- `query_security_events(..., per_pair_delay_limit=1)`은 출처와 원본 참조가 같은 이벤트를 발생부터 인지까지 걸린 초 단위 시간으로 묶어 각 그룹의 첫 건만 남긴다. 기존 그룹별 제한을 거친 뒤 전체 상한을 적용하기 전에 처리한다. 출처·참조·두 시각을 모두 읽을 권한이 있어야 한다.
- `lookup_observations(..., analysis_run_targets={("one", "a"), ("two", "b")})`는 한 번에 수집한 분석본 중 실행 one의 대상 시각 a와 실행 two의 대상 시각 b에 해당하는 분석본을 고른다. 수집 시각은 `analysis_run_collections`로 따로 지정한다. 두 조건을 함께 쓰면 같은 분석본이 둘 다 충족해야 한다. 빈 집합이나 잘못된 쌍을 넘기면 분석본을 선택하지 않는다.

로컬 합성 자료로 각 조회 함수를 확인했다. 실제 동기화와 수집, 매핑 자동 확정, 운영 환경의 권한 집행은 확인하지 않았다.

### 늦게 도착한 관측과 출처가 다른 근거 구분하기

- 시각 6에 발생한 요청을 시각 9와 12에 수집했다면 `query_workload_requests(..., max_request_delay=3)`은 시각 9의 관측만 당시 자원에 연결한다. 수집 시각에서 발생 시각을 뺀 값에 하한과 상한을 모두 포함한다. 상한은 0 이상의 정수여야 하며 하한보다 작을 수 없다. 시각을 확인할 수 없거나 접근이 제한된 경우에는 그 상태를 유지한다.
- `query_agent_sources(..., source_kind_sets={"journal": {"observed", "candidate"}, "index": {"hypothesis"}})`는 journal의 관측과 후보, index의 가설을 고른 뒤 출처별 건수를 제한한다. 읽을 수 있는 각 출처에 유형을 하나 이상 지정한다. 기존 단일 유형 조건도 충족해야 한다. 한 출처를 직접 조회하는 `query_agent_evidence`에서는 `expected_kinds`로 유형을 고른다.
- `lookup_observations(..., analysis_run_sources={("north", "archive"), ("south", "live")})`는 분석 실행과 출처가 같은 행에서 지정한 쌍과 일치할 때만 대조한다. live에서 가져온 north 실행은 제외한다. 빈 집합이나 잘못된 쌍을 넘기면 분석본을 선택하지 않는다.
- `lookup_observations(..., analysis_run_builds={("one", "blue"), ("two", "red")})`는 분석 실행과 빌드가 지정한 쌍과 일치하고 기존 조건도 만족하는 분석본만 대조한다. 실행 이름이 one이어도 빌드가 red이면 제외한다. 빈 집합이나 잘못된 쌍을 넘기면 분석본을 선택하지 않는다.

- `query_workload_requests(..., request_source_max_delay={"live": 0, "batch": 4})`는 같은 요청이라도 실시간 출처에서는 발생과 동시에 수집한 관측만, 일괄 출처에서는 수집 시각과 발생 시각의 차이가 4 이하인 관측을 선택한다. 출처별 상한은 0 이상의 정수로 지정한다. 공통 지연 조건은 모든 출처에 적용하며, 시각 누락과 권한 제한은 결과에 남긴다.
- `query_agent_sources(..., source_kind_refs={"east": {("observed", "A"), ("candidate", "B")}})`는 동쪽 출처에서 관측 근거 A와 후보 근거 B만 고른 뒤 결과 수를 제한한다. 조회 권한이 있는 출처마다 한 쌍 이상 지정한다. 단일 조회에서는 `expected_kind_refs`에 쌍의 집합을 넘긴다.
- `lookup_observations(..., analysis_run_modules={("one", "api"), ("two", "jobs")})`는 같은 빌드에서도 분석 실행 one의 api 모듈과 실행 two의 jobs 모듈만 기존 조건과 함께 대조한다. 빈 집합이나 잘못된 쌍을 넘기면 분석본을 선택하지 않는다.

각 함수는 합성 입력으로 따로 검증했다. 실제 수집 지연과 운영 환경의 접근 권한, 세 조회를 연결한 동작은 확인하지 않았다.

### 자산 후보의 출처와 수집 지연, 분석 설정을 확인하는 예

- `query_mapping_candidates(..., report_candidate_support=True)`는 같은 슬롯에서 해당 자산만 제안한 출처를 후보별로 `exclusive_sources`에, 다른 자산도 제안한 출처를 `shared_sources`에 담는다. 조회 권한과 시점 등 모든 조건을 통과한 제안만 비교한다. 같은 출처가 같은 자산을 여러 번 제안해도 목록에는 한 번만 표시한다. 이 구분으로 매핑을 확정하지 않는다.
- `query_security_events(..., source_max_delay={"stream": 2})`는 stream에서 발생 후 2초 이내에 인지한 이벤트만 고른다. 다른 출처에는 공통 지연 조건만 적용한다. 출처와 발생 시각, 인지 시각을 모두 읽을 권한이 필요하다.
- `lookup_observations(..., analysis_run_configs={("one", "local"), ("two", "full")})`는 분석 실행 one의 local 설정과 실행 two의 full 설정을 기존 조건과 함께 확인한다. 설정이 서로 바뀐 분석본은 제외한다. 빈 집합이나 잘못된 쌍을 넘기면 분석본을 선택하지 않는다.

각 예는 합성 입력으로 개별 조회 함수를 검증한 범위에 한정한다. 실제 수집과 분석 실행, 운영 환경의 권한 집행은 확인하지 않았다.

### 출처와 분석 실행에 따라 조회 조건을 달리하는 예

- `query_workload_requests(..., known_at=10, request_source_since={"edge": 8, "mirror": 7})`에서 시각 8에 수집한 같은 요청은 mirror에서만 조회된다. 각 출처의 기준 시각은 제외하고 조회 시각 10은 포함한다. 공통 수집 조건은 모든 출처에 적용한다. 요청이 발생했을 때 유효한 실행 관계는 더 일찍 수집했어도 대조한다.
- `query_agent_sources(..., source_kind_versions={"first": {("observed", "v1"), ("candidate", "v2")}})`는 first에서 원본 버전이 v1인 관측 근거와 v2인 후보만 고른 뒤 정렬하고 결과 수를 제한한다. 조회가 허용된 출처마다 한 쌍 이상 지정한다.
- `lookup_observations(..., analysis_run_analyzers={("east", "v1"), ("west", "v2")})`는 분석 실행 east에 분석기 v1을, west에 v2를 사용한 분석본만 대조한다. 실행별 설정 조건도 지정하면 두 조건을 모두 만족해야 한다. 빈 집합이나 잘못된 쌍을 넘기면 분석본을 선택하지 않는다.
- `query_mapping_candidates(..., report_simultaneous_conflicts=True)`는 같은 출처가 같은 수집 시각에 한 슬롯에 서로 다른 자산을 둘 이상 제안한 경우를 찾는다. 슬롯별 `simultaneous_conflicts`에 조회가 허용된 제안의 (출처, 수집 시각) 쌍을 중복 없이 출처순, 시각순으로 담는다. 서로 다른 시각에 제안한 자산끼리만 충돌하면 이 목록은 비어 있어도 슬롯의 상태는 `conflict`다.
- `query_security_events(..., source_min_delay={"batch": 3})`는 `batch` 출처에만 발생부터 인지까지 3초 이상 걸려야 한다는 조건을 추가한다. 다른 출처에는 기존 조건을 적용한다. 공통 지연 조건과 출처별 상한도 함께 적용한 뒤 결과 수를 제한한다. 출처와 발생 시각, 인지 시각을 모두 읽을 권한이 필요하다.
- `lookup_observations(..., analysis_run_schemas={("east", "s1"), ("west", "s2")})`는 분석 실행 east의 스키마 버전이 s1이거나 west의 버전이 s2인 분석본만 대조한다. 두 버전을 서로 바꾼 분석본은 제외한다. 분석기 버전 조건도 지정하면 같은 분석본이 두 조건을 모두 만족해야 한다.
- `query_workload_requests(..., known_at=10, request_source_until={"edge": 7, "mirror": 8})`는 시각 8에 두 출처가 수집한 같은 요청 중 mirror의 기록만 고른다. 상한은 포함하며 다른 출처에는 기존 조건을 적용한다. 어떤 출처도 조사 시각 10을 넘길 수 없다. 실행 관계는 시각 10까지 수집한 근거로 대조한다. 수집이 끝났는지는 자동으로 판단하지 않는다.
- `query_agent_sources(..., source_kind_version_refs={"first": {("observed", "v1", "A")}})`는 first에서 관측한 근거 중 버전이 v1이고 원본 참조가 A인 기록만 고른다. 조회가 허용된 출처마다 조합을 하나 이상 지정한다. 세 항목이 같은 기록에서 모두 일치해야 결과 수를 제한하기 전의 후보에 포함된다.
- `lookup_observations(..., analysis_run_indexes={("east", "i1"), ("west", "i2")})`는 분석 실행 east의 인덱스 지문이 i1이거나 west의 지문이 i2인 분석본만 대조한다. 같은 빌드라도 두 지문이 뒤바뀐 분석본은 제외한다. 공통 지문 조건도 지정하면 두 조건을 모두 적용한다.
- `query_mapping_candidates(..., report_latest_conflicts=True)`는 매핑 위치별로 각 출처가 마지막으로 제안한 자산 집합을 비교한다. 출처마다 조회가 허용된 마지막 수집 시각이 다를 수 있다. 그 시각에 제안한 자산을 모두 포함하고, 집합이 다른 출처 쌍을 이름순으로 정렬해 `latest_conflicts`에 담는다. 지금 일치해도 과거 제안과 기존 충돌 판정은 유지한다. 자산을 자동으로 확정하지 않는다.
- `query_security_events(..., source_known_since={"east": 7})`는 east에서 인지 시각이 7 이상인 이벤트를 고른다. 다른 출처에는 공통 조건만 적용한다. 공통 하한인 `known_since`는 해당 시각을 제외한다. 출처와 인지 시각을 모두 읽을 수 있어야 한다.
- `lookup_observations(..., analysis_run_artifacts={("east", "A"), ("west", "B")})`는 분석 실행 east의 산출물 지문이 A이거나 west의 지문이 B인 분석본만 고른다. 실행 기록과 분석본의 산출물 지문까지 대조하려면 `require_artifact_digest=True`도 지정한다.
- `query_workload_requests(..., request_source_min_delay={"queue": 4})`는 queue에서 요청 발생 후 4단위 이상 지나 수집한 관측을 고른다. 출처별 하한은 0 이상의 정수로 지정한다. 공통 하한과 상한, 출처별 상한도 함께 적용한다. 지정하지 않은 출처에는 기존 조건을 유지한다. 시각 누락과 권한 제한은 그대로 표시하며 지연 원인을 추정하지 않는다.
- `query_agent_evidence(..., stale_only=True, as_of=10, max_age=3)`는 시각 7보다 앞서 수집한 근거만 결과 한도에 포함한다. 수집 시각을 모르면 참조를 제외하고 그 사유를 `gaps`에 남긴다. `query_agent_sources`에서도 출처별 기준으로 같은 조건을 적용한다. 조회가 허용된 출처에 최신 근거만 고르는 `fresh_only` 조건을 함께 적용하면 오류가 발생한다.
- `lookup_observations(..., analysis_run_commits={("east", "revA"), ("west", "revB")})`는 분석 실행 east와 커밋 revA, 또는 west와 revB가 한 분석본에 함께 기록된 경우만 대조한다. 커밋이 서로 뒤바뀐 분석본은 제외한다. 빌드 등 다른 조건도 모두 충족해야 한다.

합성 입력으로 각 조회 함수를 따로 확인했다. 마지막 조회 시각을 저장하지 않으며 실제 수집과 분석, 운영 환경의 권한 집행은 검증하지 않았다.

### 출처별 제안 변화와 조회 범위 확인하기

- `query_mapping_candidates(..., report_latest_changes=True)`는 매핑 위치와 출처별로 조회가 허용된 최근 두 수집 시각의 자산 목록을 비교한다. 각 위치의 `latest_changes`에서 출처별로 직전 시각(`previous_at`)과 최근 시각(`latest_at`), 새로 제안된 자산(`added`)과 제안에서 빠진 자산(`removed`)을 확인할 수 있다. 같은 시각의 제안은 중복을 제거해 합친다. 변화가 없으면 두 목록이 비고, 수집 시각이 하나뿐이면 직전 시각과 두 목록이 모두 `None`이다. 제안에서 빠졌다는 사실만으로 실제 자원이 삭제됐다고 판단하지 않는다.
- `query_security_events(..., known_at=12, source_known_until={"audit": 8})`는 audit 출처에서 시각 8까지 파악한 이벤트만 결과 한도에 포함한다. 다른 출처에는 공통 조건을 유지한다. 출처와 인지 시각을 모두 조회할 권한이 필요하다. 상한은 공통 인지 시각 이하의 정수로 지정하며, 기존 하한과 겹치는 구간이 없으면 해당 출처의 결과가 비어 있다.
- `lookup_observations(..., analysis_run_repositories={("east", "alpha"), ("west", "beta")})`는 같은 분석본에 실행 east와 저장소 alpha 또는 실행 west와 저장소 beta가 함께 기록된 경우만 대조한다. 저장소가 바뀐 조합은 제외하며 기존 커밋과 빌드 조건도 함께 적용한다.

세 조회 함수는 합성 입력으로 각각 검증했다. 실제 자원 변경, 외부 이벤트 수집, 빌드 실행과 운영 권한 집행은 확인하지 않았다.

### 요청 발생 시각, 근거의 신선도와 분석 대상 좁히기

- `query_workload_requests(..., request_source_occurred_from={"west": 5})`는 west에서 시각 5부터 발생한 요청을 공통 발생 구간 안에서 고른다. 시각 4에 발생해 9에 수집된 요청은 제외한다. 다른 출처에는 공통 조건을 유지한다. 관측 시작 시각은 호출자가 지정한다.
- `query_workload_requests(..., request_source_occurred_from={"west": 4}, request_source_occurred_until={"west": 5})`는 공통 조회 구간 안에서 west의 요청 중 시각 4부터 5 직전까지 발생한 요청을 고른다. 시각 4에 발생해 9에 수집된 요청도 수집 조건을 충족하면 포함한다. 실제 배포 교체 시각은 호출자가 확인해 지정한다.
- `query_workload_requests(..., request_source_resources={("west", ("kubernetes", "c", "uid1")), ("east", ("kubernetes", "c", "uid2"))})`는 출처와 자원 식별자가 지정한 쌍과 일치하는 요청을 고른다. 같은 클러스터에서 같은 이름의 Pod를 다시 만들어도 고유 식별자(UID)가 다르면 구분한다. 관측이 누락된 요청은 `unknown`, 자원 조회 권한이 없는 요청은 `restricted`로 남는다.
- `query_workload_requests(..., request_event_resources={("r", 5, ("kubernetes", "c", "uid1")), ("r", 6, ("kubernetes", "c", "uid2"))})`는 요청 식별자 r을 재사용해도 발생 시각 5에는 uid1, 6에는 uid2에서 관측한 기록만 고른다. 기존 출처 조건도 함께 적용하며 관측 누락과 권한 제한은 각각 `unknown`과 `restricted`로 남긴다.
- `query_workload_requests(..., request_event_collections={("r", 5, 8), ("r", 6, 7)})`는 요청 r이 시각 5에 발생한 경우에는 시각 8에 수집한 기록을, 시각 6에 발생한 경우에는 시각 7에 수집한 기록을 고른다. 조회 기준 시각 이후에 수집한 기록은 관측 내용을 숨기고 요청 상태를 `unknown`으로 남긴다.
- `query_workload_requests(..., request_source_collections={("edge", 6), ("edge", 8), ("worker", 7)})`는 같은 요청을 반복 수집했을 때 edge에서는 시각 6과 8, worker에서는 시각 7의 기록만 고른다. 실행 근거의 출처는 제한하지 않는다. 조회 시점 이후에 수집한 요청이나 자원 조회 권한이 없는 요청은 관측 내용을 숨기고 기존 상태를 유지한다. 같은 자원의 일부 실행만 제한되면 관측 내용은 남을 수 있다.
- `query_agent_sources(..., as_of=10, max_age=2, source_stale_only={"archive": True}, source_fresh_only={"live": True})`는 archive에서 시각 8보다 앞서 수집한 참조를, live에서 시각 8부터 10까지 수집한 참조를 고른다. 수집 시각이 없는 참조는 제외하고 누락 사유를 남긴다. 같은 출처에 두 조건을 동시에 지정할 수 없다.
- `lookup_observations(..., analysis_run_methods={("east", "read()"), ("west", "write()")})`는 분석 실행 east의 read()와 west의 write()만 기존 조건과 함께 대조한다. 실행과 메서드가 뒤바뀐 조합은 제외한다.

세 조회 동작은 합성 자료로 각각 검증했다. 운영 환경의 수집 시각과 실제 메서드 실행 여부는 확인하지 않았다.

- `query_mapping_candidates(..., report_latest_support=True)`는 매핑 위치마다 각 출처에서 조회할 수 있는 마지막 수집 기록을 확인한다. 그때 해당 자산을 제안한 출처는 후보의 `latest_sources`에, 과거에만 제안한 출처는 `historical_only_sources`에 담는다. 같은 시각에 제안한 자산은 모두 포함한다. 이 구분은 기존 충돌 판정을 유지하며 실제 자산이 삭제됐는지는 알려 주지 않는다.
- `query_mapping_candidates(..., candidate_min_latest_sources=2)`는 각 매핑 위치에서 출처별로 조회 가능한 최신 수집 기록을 확인한다. 후보마다 그 자산을 제안한 출처 수를 `latest_source_count`로 표시한다. 같은 시점에 여러 자산을 제안한 출처는 각 후보에서 한 번씩 센다. 한 후보라도 두 곳에 못 미치면 `incomplete`가 참이 된다. 과거 제안과 충돌은 그대로 남는다.
- `query_security_events(..., source_occurred_from={"edge": 4})`는 공통 발생 구간 `[start, end)` 안에서 edge의 합성 이벤트를 시각 4부터 포함한다. 다른 출처에는 공통 구간을 그대로 적용한다. 출처와 발생 시각을 모두 조회할 권한이 필요하다.
- `lookup_observations(..., trace_source_builds={("east", "old"), ("west", "new")})`는 east의 old 빌드와 west의 new 빌드에서 관측한 요청만 분석 이력과 대조한다. 출처와 빌드가 뒤바뀌거나 빠지면 `restricted`를 반환한다. 이 조건은 분석 이력에는 적용하지 않는다. 허용된 요청에 대조할 분석 이력이 없으면 `no-snapshot`을 반환한다.
- `lookup_observations(..., trace_source_modules={("pier", "dock"), ("yard", "rail")})`는 같은 빌드에서도 pier의 dock 모듈과 yard의 rail 모듈에서 관측한 요청만 분석 이력과 대조한다. 출처와 모듈이 뒤바뀌거나 빠지면 `restricted`를 반환한다. 분석 이력의 출처는 이 조건으로 제한하지 않는다. 실제 계측은 수행하지 않는다.
- `query_mapping_candidates(..., report_latest_disjoint=True)`는 매핑 위치마다 각 출처의 마지막 조회 가능 시점에 수집된 자산 후보를 모두 비교한다. 공통 후보가 하나도 없는 출처 쌍만 이름순으로 정렬해 `latest_disjoint`에 담는다. 일부만 겹치는 쌍은 `latest_conflicts`에는 포함되지만 이 목록에서는 빠진다. 기존 충돌 판정은 유지하며 실제 자산을 확정하지 않는다.
- `query_security_events(..., source_occurred_from={"west": 3}, source_occurred_until={"west": 4})`는 공통 조회 구간 안에서 west의 합성 이벤트 중 시각 3부터 4 직전까지 발생한 것만 고른다. 다른 출처의 발생 구간은 그대로 둔다. 출처와 발생 시각을 모두 조회할 권한이 필요하며 실제 공급원을 교체하지 않는다.
- `lookup_observations(..., trace_source_artifacts={("pier", "A"), ("boat", "B")})`는 같은 빌드 이름을 쓰더라도 관측 출처와 산출물 지문이 지정한 쌍과 일치하는 요청만 분석 이력과 대조한다. 쌍이 뒤바뀌거나 지문이 빠지면 `restricted`를 반환한다. 분석 이력의 지문까지 비교하려면 `require_artifact_digest=True`를 함께 지정한다. 실제 계측은 수행하지 않는다.
- `lookup_observations(..., trace_source_commits={("pier", "a"), ("deck", "b")})`는 빌드 이름이 같아도 관측 출처와 커밋이 지정한 쌍과 일치할 때만 요청을 분석 이력과 대조한다. 출처나 커밋이 빠지거나 쌍이 뒤바뀌면 `restricted`를 반환한다. 선택한 요청과 분석 이력의 커밋이 다르면 `mismatch`로 표시한다.
- `query_mapping_candidates(..., report_latest_common=True)`는 매핑 위치마다 조회 가능한 각 출처의 최신 후보를 비교한다. 모든 출처에 공통된 자산을 식별자순으로 정렬해 `latest_common`에 담는다. 두 출처씩 비교하면 늘 겹쳐도 전체에 공통된 자산이 없으면 빈 목록을 반환한다. 출처가 하나면 그 출처의 최신 후보만 담는다. 이 목록은 자산을 확정하거나 기존 충돌·권한 제한을 해소하지 않는다.
- `query_security_events(..., source_limits={"edge": 1, "log": 3}, per_source_limit=2)`는 정렬한 보안 이벤트에서 `edge`는 한 건, `log`와 나머지 출처는 두 건까지 남긴다. 출처별 한도는 양의 정수로 지정한다. 출처를 읽을 수 없으면 `restricted`를 반환하고, 수집 공백과 한도에 따른 잘림(`truncated`)을 구분한다.
- `lookup_observations(..., trace_source_methods={("east", "Tile.read(int)"), ("west", "Tile.read(long)")})`는 관측 출처와 메서드 서명이 지정한 쌍과 일치하는 요청만 분석 이력과 대조한다. 둘 중 하나가 없거나 쌍이 뒤바뀌면 `restricted`를 반환한다. 요청을 선택한 뒤 분석 이력의 메서드 서명이 다르면 `mismatch`로 표시한다.
- `lookup_observations(..., trace_source_repositories={("east", "maps"), ("west", "roads")})`는 커밋과 빌드 이름이 같아도 관측 출처와 저장소가 지정한 쌍과 일치해야 분석 이력과 대조한다. 쌍이 뒤바뀌면 `restricted`, 선택한 관측과 분석 이력의 저장소가 다르면 `mismatch`를 반환한다.
- `query_mapping_candidates(..., expected_sources={"scan", "sync", "audit"})`는 조회 가능한 매핑 위치마다 지정한 출처 중 결과에 없는 이름을 정렬해 `missing_sources`에 담는다. 한 곳이라도 누락이 있으면 전체 결과의 `incomplete`가 참이 된다. 충돌과 권한 제한은 그대로 표시한다. 조회 시점이나 필터 때문에 보이지 않을 수도 있으므로 수집 중단으로 단정할 수 없다.
- `query_security_events(..., pair_limits={("edge", "x"): 1})`는 정렬한 합성 보안 이벤트에 공통 한도 `per_pair_limit`을 적용한 뒤 출처가 edge이고 참조가 x인 이벤트를 한 건까지만 남긴다. 다른 출처의 x에는 이 추가 한도가 적용되지 않는다. 두 필드 중 하나라도 읽을 권한이 없으면 `restricted`를 반환한다.
- `lookup_observations(..., analysis_source_repositories={("scanner", "sea/core")})`는 분석 출처가 scanner이고 저장소가 sea/core인 분석본만 관측 요청과 대조한다. 기존 권한과 조회 조건을 모두 적용한 뒤 비교할 분석본이 없으면 `no-snapshot`을 반환한다. 관측 요청의 출처는 이 조건으로 제한하지 않는다.
- `lookup_observations(..., analysis_source_commits={("scanner", "c1"), ("indexer", "c2")})`는 scanner가 분석한 커밋 c1과 indexer가 분석한 커밋 c2만 비교 대상으로 삼는다. 저장소 조건도 지정하면 두 조건을 모두 충족해야 한다. 관측 요청의 출처는 이 조건으로 제한하지 않는다.
- `query_mapping_candidates(..., slot_expected_sources={"main": {"inventory"}, "spare": {"mirror"}})`는 기본 위치에서는 inventory, 예비 위치에서는 mirror가 보이는지 확인한다. 공통 조건인 `expected_sources`도 지정하면 두 집합을 합쳐서 확인한다. 조회 가능한 위치에 한해 필요한 출처 중 보이지 않는 이름을 정렬해 `missing_sources`에 담는다. 조건이 없는 위치에는 이 항목을 추가하지 않는다. 출처가 빠지면 `incomplete`가 참이 되며, 수집 중단 여부는 알 수 없다.
- `query_security_events(..., pair_max_delay={("stream", "ref-1"): 2})`는 stream의 ref-1 이벤트가 발생한 뒤 2초 이내에 인지된 경우만 남긴다. 출처와 원본 참조, 발생 시각과 인지 시각을 모두 읽을 권한이 필요하다. 상한은 0 이상의 정수 초로 지정한다. 공통 조건과 출처별 조건도 함께 적용한 뒤 결과 수를 제한한다.
- `lookup_observations(..., analysis_source_builds={("scanner", "b1"), ("indexer", "b2")})`는 같은 커밋에서도 scanner가 분석한 빌드 b1과 indexer가 분석한 빌드 b2만 비교 대상으로 삼는다. 다른 조회 조건도 모두 충족해야 한다. 이 조건은 관측 요청의 출처를 제한하지 않는다.
- `lookup_observations(..., analysis_source_modules={("scanner", "api"), ("indexer", "core")})`는 같은 빌드에서도 scanner가 분석한 api 모듈과 indexer가 분석한 core 모듈만 비교한다. 출처와 모듈이 뒤바뀐 분석은 제외한다. 기존 빌드 조건과 관측 요청의 조회 범위는 유지한다.
- `query_mapping_candidates(..., source_max_age=2)`는 매핑 위치마다 출처별로 조회 가능한 모든 자원 후보에서 가장 최근 수집 시각을 찾는다. 마지막 수집 시각과 조회 기준 시각(`known_at`)의 차이가 2를 넘으면 해당 출처를 `stale_sources`에 이름순으로 담고 `incomplete`를 참으로 표시한다. 기록이 보이지 않는 필수 출처는 `missing_sources`에 따로 남긴다. 두 목록만으로 자산 삭제나 수집 중단을 판단할 수 없다.
- `query_security_events(..., pair_min_delay={("stream", "ref-1"): 3})`는 stream의 ref-1 이벤트 중 발생 후 3초 이상 지나서 인지한 것만 남긴다. 다른 출처나 참조에는 이 하한을 적용하지 않는다. 출처, 원본 참조, 발생 시각과 인지 시각을 모두 읽을 권한이 필요하다. 공통 조건과 출처별 조건을 함께 적용한 뒤 결과 수를 제한한다.
- `query_security_events(..., pair_delays={("stream", "ref-1"): {3, 8}})`는 stream의 ref-1 중 발생 시각과 인지 시각의 차이가 정확히 3초 또는 8초인 기록만 남긴다. 출처와 원본 참조, 두 시각을 읽을 권한이 필요하다. 다른 쌍에는 기존 조회 조건만 적용한다.
- `lookup_observations(..., analysis_source_artifacts={("scanner", "d1"), ("indexer", "d2")})`는 같은 빌드에서도 scanner가 분석한 산출물의 지문이 d1이거나 indexer가 분석한 산출물의 지문이 d2인 분석본만 대조한다. 지문이 없거나 출처와 지문의 조합이 다르면 제외한다. 관측 요청의 조회 범위는 그대로 유지한다.
- `query_workload_requests(..., request_source_resource_collections={("edge", old.resource, 8), ("edge", new.resource, 6)})`는 배포가 겹칠 때 edge가 이전 자원에서 시각 8에, 새 자원에서 시각 6에 수집한 요청만 선택한다. 자원은 전체 식별자로 비교한다. 조회 권한이 없거나 아직 관측을 확인할 수 없는 요청은 각각 `restricted`와 `unknown`으로 남는다.
- `query_agent_evidence(..., expected_ref_collections={("north", 1), ("south", 7)})`는 원본 참조 north의 수집 시각이 1이거나 south의 수집 시각이 7인 근거만 남긴 뒤 정렬과 건수 제한을 적용한다. 수집 시각이 없는 근거는 결과에서 제외하고 `freshness-unknown`으로 표시한다.
- `lookup_observations(..., analysis_source_configs={("scanner", "strict"), ("indexer", "base")})`는 같은 빌드를 재분석했을 때 scanner가 strict 설정으로 만든 분석본과 indexer가 base 설정으로 만든 분석본만 대조한다. 설정이 빠졌거나 두 출처의 설정이 뒤바뀐 분석본은 제외한다. 관측 요청의 조회 범위는 유지한다.
- `query_mapping_candidates(..., candidate_max_age=2)`는 자원 후보마다 출처별로 조회 가능한 마지막 수집 시각을 확인한다. 그 시각이 조회 기준 시각보다 2단위 넘게 앞서면 해당 출처를 후보의 `stale_sources`에 담고 결과의 `incomplete`를 참으로 표시한다. 같은 기준으로 `source_max_age=2`도 지정했을 때 한 출처가 같은 위치의 다른 자원만 최근에 확인했다면 위치 전체의 `stale_sources`는 비어 있어도 이전 후보에는 그 출처가 남는다. 이 차이만으로 자원 삭제나 수집 중단을 단정할 수 없다.
- `query_security_events(..., pair_known_since={("stream", "ref-1"): 8})`는 stream의 ref-1에 해당하는 합성 사건을 시각 8 이후에 인지한 것만 남긴다. 시각 8도 포함한다. 다른 쌍에는 이 하한을 적용하지 않으며 공통 조건과 출처별 조건은 유지한다. 출처, 원본 참조와 인지 시각을 읽을 권한이 필요하다. 실제 공급원에 연결하지 않는다.
- `lookup_observations(..., analysis_source_analyzers={("scanner", "v2"), ("indexer", "v1")})`는 같은 빌드를 재분석한 결과 중 scanner가 분석기 v2로 만들었거나 indexer가 v1으로 만든 분석본만 대조한다. 버전이 없거나 두 출처의 버전이 뒤바뀐 분석본은 제외한다. 실제 배포 상태는 확인하지 않는다.
- `query_workload_page(..., deployment_builds={("east", "r2"), ("west", "r1")})`는 east 배포의 r2 빌드와 west 배포의 r1 빌드만 한 목록에서 조회한다. 기존 조건도 함께 적용한다. 쌍의 순서는 바꿔도 되지만 조합을 바꾸면 커서 없이 첫 페이지부터 조회한다. 식별자가 빠져 요청한 조합인지 판정할 수 없는 근거가 남으면 결과는 `partial`이다.
- `query_agent_sources(..., source_ref_collections={"log": {("a", 1), ("b", 4)}, "trace": {("a", 4)}})`는 읽을 수 있는 공급원마다 원본 참조와 수집 시각을 쌍으로 지정한다. 예를 들어 시각 4에 수집한 참조 a는 trace에서만 선택한다. 각 공급원의 건수 한도는 선택한 뒤 적용한다.
- `lookup_observations(..., analysis_source_schemas={("scanner", "v2"), ("indexer", "v1")})`는 같은 빌드의 분석본에서 출처와 자료 형식(스키마) 버전을 함께 확인한다. scanner의 v1이나 버전이 빠진 분석본은 제외한다. 세 예제는 로컬 합성 자료로 검증했으며 실제 배포나 운영 공급원에 연결하지 않는다.

- `query_mapping_candidates(..., candidate_expected_sources={"scan", "inventory"})`는 자원 후보별로 조회 가능한 근거에서 빠진 필수 출처를 `missing_sources`에 정렬해 담는다. 한 후보라도 빠진 출처가 있으면 전체 결과의 `incomplete`가 참이 된다. 같은 위치에서 scan은 자원 A만, inventory는 자원 B만 확인했다면 위치 전체에는 두 출처가 모두 있지만 A에는 inventory가, B에는 scan이 빠져 있다. 이 결과만으로 자원 삭제나 수집 중단을 단정할 수 없다.
- `query_security_events(..., pair_known_until={("stream", "ref-1"): 8})`은 stream의 ref-1에 한해 시각 8까지 인지한 합성 사건만 남긴다. 공통 조건과 공급원별 시간 조건도 충족해야 한다. 다른 쌍에는 이 상한을 적용하지 않는다. 공급원, 원본 참조와 인지 시각을 읽을 권한이 필요하다.
- `lookup_observations(..., analysis_source_indexes={("scanner", "idx-a"), ("indexer", "idx-b")})`는 분석 출처와 색인 지문이 지정한 쌍과 일치하는 분석본만 비교한다. 같은 빌드라도 scanner가 만든 idx-b는 제외한다. 세 예제는 로컬 합성 자료로 검증했으며 운영 환경의 수집 상태는 확인하지 않았다.

- `query_workload_page(..., deployment_sources={("blue", "inventory"), ("green", "watch")})`는 blue 배포에서는 inventory가, green 배포에서는 watch가 제공한 근거만 조회한다. 빌드 조건도 같은 배포에서 충족해야 한다. 출처가 빠져 해당 조합인지 판단할 수 없으면 결과는 `partial`이다. 쌍의 순서는 바꿔도 되지만 조합을 바꾸면 커서 없이 첫 페이지부터 조회한다.
- `query_agent_evidence(..., expected_kind_collections={("observed", 1), ("candidate", 9)})`는 시각 1에 수집한 관측 근거와 시각 9에 수집한 후보만 고른다. 기본적으로 입력 순서대로 건수 제한을 적용하며, `newest_first=True`를 지정하면 최신순으로 제한한다. 결과에 근거 유형도 표시하려면 `include_kind=True`를 지정한다.
- `lookup_observations(..., analysis_source_methods={("scan", "Map.find(int)"), ("cache", "Map.find(String)")})`는 분석 출처별로 지정한 메서드만 실행 기록과 대조한다. 같은 빌드에서 이름이 같아도 매개변수 형식이 다르면 불일치로 표시한다. 세 예제 모두 로컬 합성 자료를 사용하며 실제 공급원에 연결하지 않는다.

- `query_mapping_candidates(..., candidate_min_sources=2)`는 권한과 조회 조건을 통과한 제안에서 자원 후보마다 서로 다른 출처 수를 세어 `source_count`에 담는다. 한 후보라도 두 곳에 못 미치면 전체 결과의 `incomplete`가 참이 된다. 출처가 서로 독립적이라고 가정하지 않으며, 기준을 충족해도 후보 간 충돌은 그대로 표시한다.
- `query_security_events(..., pair_occurred_from={("alpha", "r"): 3})`은 공급원 alpha의 원본 참조 r에 한해 시각 3부터 발생한 합성 사건을 조회한다. 공통 조건과 공급원별 조건도 충족해야 한다. 공급원, 원본 참조, 발생 시각을 모두 읽을 권한이 필요하다.
- `lookup_observations(..., trace_build_methods={("one", "parse(int)"), ("two", "parse(long)")})`는 빌드별로 지정한 메서드의 실행 기록만 분석본과 대조한다. 빌드 one의 `parse(long)`처럼 지정하지 않은 조합이나 빌드 또는 메서드가 빠진 기록은 해당 위치에 `restricted`로 표시한다. 세 예제는 로컬 합성 자료로 검증했다.

- `query_workload_page(..., deployment_build_sources={("canary", "a", "watch"), ("canary", "b", "sync")})`는 canary 배포에서 빌드 a는 watch가, 빌드 b는 sync가 보고한 근거만 읽는다. 기존 조건도 함께 적용한다. 값이 빠져 일치 여부를 판단할 수 없으면 결과는 `partial`이다. 조합의 순서만 바꾸면 이어서 읽을 수 있다. 조합을 바꾸면 커서 없이 다시 시작한다.
- `query_agent_evidence(..., expected_version_collections={("alpha", 1), ("beta", 7)})`는 같은 원본 참조에서도 시각 1에 수집한 alpha 버전과 시각 7에 수집한 beta 버전만 고른 뒤 건수 제한을 적용한다.
- `lookup_observations(..., trace_module_methods={("core", "parse(int)"), ("api", "parse(long)")})`는 모듈별로 지정한 메서드의 실행 기록만 분석본과 대조한다. 모듈이나 메서드가 빠졌거나 지정한 조합에 속하지 않으면 해당 위치에 `restricted`를 반환한다. 세 예제는 로컬 합성 자료로 검증했다.

- `query_mapping_candidates(..., candidate_min_exclusive_sources=2)`는 같은 매핑 위치에서 한 후보만 제안한 출처 수를 후보별로 `exclusive_source_count`에 담는다. 권한과 조회 조건을 통과한 제안만 세며, 한 후보라도 두 곳에 못 미치면 `incomplete`가 참이 된다. 출처의 독립성은 판단하지 않으며 후보 간 충돌도 그대로 표시한다.
- `query_security_events(..., pair_occurred_until={("east", "a"): 5})`는 공급원 east의 원본 참조 a에 한해 시각 5 전에 발생한 사건만 남긴다. 공통 조건과 공급원별 조건도 적용한다. 공급원, 원본 참조, 발생 시각을 모두 읽을 권한이 필요하다.
- `lookup_observations(..., trace_build_modules={("one", "core"), ("two", "api")})`는 빌드 one의 core 모듈과 빌드 two의 api 모듈에서 나온 실행 기록만 분석본과 대조한다. 빌드나 모듈이 빠졌거나 지정한 조합에 속하지 않으면 해당 위치에 `restricted`를 반환한다. 세 예제 모두 로컬 합성 자료로 검증했다.

- `query_workload_page(..., deployment_resources={("blue", ("vm", "west", "node", "1")), ("green", ("vm", "west", "node", "2"))})`는 이름이 같은 가상 머신의 1세대를 blue 배포에서, 2세대를 green 배포에서 조회한다. 식별 정보가 빠져 일치 여부를 판단할 수 없으면 결과는 `partial`이다. 쌍의 순서만 바꾸면 이어서 읽을 수 있다. 조합이 달라지면 커서 없이 다시 시작한다.
- `query_agent_sources(..., source_kind_collections={"east": {("observed", 2)}, "west": {("candidate", 8)}})`는 east에서 시각 2에 수집한 관측 기록과 west에서 시각 8에 수집한 후보 기록을 고른 뒤 출처별 건수 제한을 적용한다.
- `lookup_observations(..., trace_commit_builds={("rev1", "a"), ("rev2", "b")})`는 커밋 rev1의 빌드 a와 커밋 rev2의 빌드 b에서 나온 실행 기록만 분석본과 대조한다. 커밋이나 빌드가 빠졌거나 지정한 조합에 속하지 않으면 해당 위치에 `restricted`를 반환한다. 세 예제는 로컬 합성 자료로 검증했다.
- `lookup_observations(..., trace_build_artifacts={("v1", "A"), ("v2", "B")})`는 빌드 v1과 산출물 지문 A, 빌드 v2와 지문 B가 짝을 이룬 실행 기록만 대조한다. 값이 빠지거나 조합이 다르면 해당 위치에 `restricted`를 반환한다. 분석본의 지문까지 대조하려면 `require_artifact_digest=True`를 함께 지정한다. 같은 분석 실행의 충돌은 그대로 표시한다.

- `query_workload_page(..., build_resources={("a", ("vm", "west", "node", "1")), ("b", ("vm", "west", "node", "2"))})`는 배포 이름을 지정하지 않고 빌드 a의 1세대 가상 머신과 빌드 b의 2세대 가상 머신을 조회한다. 조회가 허용된 기록에서 정보가 빠져 일치할 가능성이 남으면 `partial`로 표시한다. 쌍을 바꾸면 커서 없이 다시 시작한다.
- `query_agent_sources(..., source_version_collections={"wind": {("v1", 3), ("v2", 9)}, "rain": {("v1", 9)}})`는 wind에서 시각 3에 수집한 v1과 시각 9에 수집한 v2를, rain에서는 시각 9에 수집한 v1을 고른다. 조회가 허용된 각 출처에 쌍을 지정한다. 출처별 건수 제한은 선택 후 적용한다.
- `lookup_observations(..., trace_commit_artifacts={("c1", "A"), ("c2", "B")})`는 커밋 c1과 산출물 지문 A, 커밋 c2와 지문 B가 짝을 이룬 실행 기록만 대조한다. 쌍이 다르면 `restricted`를 반환한다. 쌍이 맞아도 빌드가 빠지면 `unknown`으로 남는다. 분석본의 지문까지 대조하려면 `require_artifact_digest=True`를 함께 지정한다. 세 예제는 로컬 합성 자료로 검증했다.

- `query_mapping_candidates(..., report_latest_exclusive=True)`는 매핑 위치별로 조회 조건과 권한을 충족하는 기록에서 출처별로 가장 최근에 수집한 제안을 찾는다. 이때 한 자산만 제안한 출처를 해당 후보의 `latest_exclusive_sources`에 정렬해 담는다. 같은 자산을 반복해서 제안한 출처는 한 번만 세고, 같은 시각에 여러 자산을 제안한 출처는 제외한다. 기존 충돌 판정은 유지한다.
- `query_security_events(..., pair_known_times={("delta", "a"): {4, 10}})`는 출처 delta의 원본 참조 a에 대해 기존 조건을 만족하면서 시각 4 또는 10에 인지한 이벤트만 남긴다. 출처와 원본 참조, 인지 시각을 읽을 권한이 필요하다. 다른 쌍에는 기존 조건만 적용한다.
- `lookup_observations(..., trace_repository_commits={("north", "a1"), ("south", "a2")})`는 north 저장소의 커밋 a1과 south 저장소의 커밋 a2에서 나온 실행 기록을 분석 이력과 대조한다. 저장소나 커밋이 빠지거나 조합이 다르면 해당 기록에 `restricted`를 반환한다. 분석 이력 자체는 이 조건으로 걸러 내지 않는다.

- `query_workload_page(..., deployment_build_resources={("blue", "a", ("vm", "west", "node", "2"))})`는 blue 배포의 빌드 a가 west의 2세대 가상 머신 node와 연결된 근거를 조회한다. 세 값이 한 조합에 속해야 한다. 허용된 기록에서 값이 빠져 일치할 가능성이 남으면 `partial`로 표시한다. 조합을 바꾸면 커서 없이 다시 시작한다.
- `query_agent_evidence(..., expected_version_ref_collections={("v1", "x", 3)})`는 버전 v1의 원본 참조 x 중 시각 3에 수집한 기록을 고른 뒤 건수 제한을 적용한다. 여러 출처를 조회하는 `query_agent_sources`에는 `source_version_ref_collections={"east": {("v1", "x", 3)}, "west": {("v1", "x", 9)}}`처럼 조회가 허용된 출처마다 조합을 지정한다.
- `lookup_observations(..., trace_repository_builds={("core", "12"), ("mirror", "34")})`는 core 저장소의 빌드 12와 mirror 저장소의 빌드 34에서 나온 실행 기록을 분석 이력과 대조한다. 저장소나 빌드가 빠지거나 조합이 다르면 해당 기록에 `restricted`를 반환한다. 분석 이력에는 이 조건을 적용하지 않는다.

- `query_mapping_candidates(..., candidate_min_latest_exclusive_sources=2)`는 매핑 위치별로 각 출처의 최신 제안을 확인한다. 그때 한 자산만 제안한 출처의 수를 해당 후보의 `latest_exclusive_source_count`에 담는다. 과거에 여러 자산을 제안했어도 최신 제안이 하나로 좁혀졌다면 센다. 한 후보라도 출처가 두 곳에 못 미치면 `incomplete`가 참이 된다. 기존 충돌 판정은 유지한다.
- `query_security_events(..., pair_occurred_times={("river", "x"): {1, 3}})`는 출처 river의 원본 참조 x에 대해 시각 1 또는 3에 발생한 이벤트만 남긴다. 출처와 원본 참조, 발생 시각을 읽을 권한이 필요하다. 인지 시각 등 기존 조건도 함께 적용하며 다른 쌍에는 기존 조건만 적용한다.
- `lookup_observations(..., trace_repository_modules={("core", "tasks"), ("mirror", "lib/jobs")})`는 core 저장소의 tasks 모듈과 mirror 저장소의 lib/jobs 모듈에서 나온 실행 기록을 분석 이력과 대조한다. 저장소나 모듈이 빠지거나 조합이 다르면 해당 기록에 `restricted`를 반환한다. 분석 이력에는 이 조건을 적용하지 않는다.

## 저장된 요청과 빌드 대조

`flow_collect.collect("sample-build.json", "sample-requests.log")`는 지정한 빌드 명세(최대 64 KiB)와 줄 단위 OpenTelemetry 로그(최대 512 KiB)를 읽는다. 명세 안의 경로는 열지 않는다. 명세의 `buildIdentity`에 있는 저장소, 리비전, 빌드, 모듈, 산출물 지문을 각 로그 묶음과 대조한다. [합성 예제](../../../tests/test_flow_collect.py)처럼 두 입력의 지문과 빌드 지문을 보관하면 나중에 같은 자료인지 확인할 수 있다.

`matched`는 식별 정보가 일치하는 실행 구간을 찾았다는 뜻이다. 다른 빌드만 확인되면 `mismatch`, 연결을 판단할 수 없으면 `unresolved`다. 일치한 구간 외에 불일치나 거부된 기록, 시간 충돌이 있으면 `partial`이다. 추적별 시작·종료 시각은 일치한 구간의 범위다. 이 결과만으로 요청 전체의 소요 시간이나 실제 배포, 지연 원인을 확정할 수 없다.

워크로드를 따로 조회할 때는 `query_workload_page(..., source_resources={("inventory", ("vm", "west", "batch", "1")), ("watch", ("vm", "west", "batch", "2"))})`처럼 출처와 전체 자원 식별자를 쌍으로 지정한다. 이 예에서는 같은 이름의 가상 머신 중 inventory가 기록한 1세대와 watch가 기록한 2세대만 선택한다. 다른 조건과 함께 적용한 뒤 페이지를 나눈다. 쌍을 바꾸면 첫 페이지부터 다시 조회한다.

## 별도 로컬 이력 HTTP 조회

`history_main`은 호스트가 명시한 catalog/history/analysis 세 파일을 시작 시 한 번 고정하는 별도
loopback listener다. PostgreSQL workspace 서버와 기존 서비스 분석 화면은 이 경로를 사용하지
않는다. `current`나 저장소 이름으로 버전을 추정하지 않으며, 파일을 바꿨다면 새 설정으로 다시
시작해야 한다. #171의 인수 검증에는 #174의 제한 상태 전파 수정도 포함한다.

기존 개발용 Python 환경에서 실행한다. 이 실행만을 위해 새 의존성을 설치하지 않는다.

```sh
python3 -m jjamtong.tools.evidence_web.history_main --manifest /absolute/path/history-host.json --port 28760
```

manifest는 다음 형태다. SHA 자리에는 발행자가 고정한 실제 파일 바이트의 SHA-256을 넣는다.
`<64 lowercase hex characters>`는 설명용 자리이므로 그대로 실행할 수 없다.

```json
{
  "schema": "jjamtong.local-history-http-manifest.v1",
  "scope": {"tenantId": "tenant-example", "authorizationContextRef": "host-local-scope"},
  "snapshots": {
    "catalog": {"path": "registry/catalog.json", "snapshotId": "catalog-example", "sha256": "<64 lowercase hex characters>"},
    "history": {"path": "versions/history.json", "snapshotId": "history-example", "sha256": "<64 lowercase hex characters>"},
    "analysis": {"path": "versions/analysis.json", "snapshotId": "analysis-example", "sha256": "<64 lowercase hex characters>"}
  }
}
```

manifest는 64 KiB, 각 snapshot은 4 MiB 이하다. snapshot 경로는 manifest 부모 아래의 상대
경로이며, symlink·비정규 파일·경로 탈출·크기 초과·읽는 중 파일 변경은 거절한다. Unix의 no-follow·
directory FD·nonblocking open 기능이 필요하다. 필요한 기능이나 schema/ID/SHA/tenant 검증이
실패하면 listener를 시작하지 않는다. 이것은 로컬 고정 파일 reader이며 네트워크 파일 시스템의
원자성이나 운영 HA를 보장하지 않는다. HA는 장애에도 서비스를 유지하는 고가용성을 뜻한다.

| GET 경로 | 읽는 근거 |
| --- | --- |
| `/api/history/changes/{changeId}/builds` | 선택한 변경에 연결된 빌드·산출물 |
| `/api/history/builds/{buildId}/analyses` | 선택한 빌드의 독립 분석 실행 |
| `/api/history/traces/{traceRef}` | 정확한 빌드·분석본과 일치하는 Trace 참조 |

필수 query는 `authorizationContextRef`와 `catalogSnapshot/historySnapshot/analysisSnapshot`
각각의 `.snapshotId`, `.digestSha256`, `.tenantId`다. 호스트의 ref 문자열은 인증 자격증명이 아니다.
선택 필드는 `pageSize`(기본 25, 1~100), `sort`(`id:asc`만), `cursor`, `filter`(JSON 객체 문자열)다.
filter는 생략하거나 `{}`만 지원하고 다른 객체는 비성공으로 반환한다. 같은 cursor를 다시 읽을
때도 동일한 snapshot·범위·페이지 설정을 보낸다. 만료를 첫 페이지나 최신 결과로 대체하지 않는다.

```python
import json
from urllib.parse import urlencode
from urllib.request import urlopen

# 신뢰하는 호출자가 선택한 같은 manifest를 읽는 합성 로컬 예시다.
with open("/absolute/path/history-host.json", encoding="utf-8") as stream:
    manifest = json.load(stream)
query = {"authorizationContextRef": manifest["scope"]["authorizationContextRef"], "pageSize": 1}
for kind, snapshot in manifest["snapshots"].items():
    prefix = kind + "Snapshot."
    query[prefix + "snapshotId"] = snapshot["snapshotId"]
    query[prefix + "digestSha256"] = snapshot["sha256"]
    query[prefix + "tenantId"] = manifest["scope"]["tenantId"]
url = "http://127.0.0.1:28760/api/history/changes/change-example/builds?" + urlencode(query)
with urlopen(url, timeout=5) as response:
    result = json.load(response)
```

`change-example`도 선택한 history 파일의 실제 ID로 바꾼다. 필드 누락·중복·알 수 없는 필드·잘못된
URL/encoding·전송 타입은 HTTP 400, 없는 경로는 404다. 문법이 맞는 요청의 미수집·없는 대상·
버전/범위 불일치·cursor/예산 거절은 HTTP 200의 `status.state/reasons`로 읽는다. 200만으로 데이터
조회 성공을 판단하지 않는다. Host/Origin/cross-site는 403, POST/PUT/PATCH/DELETE/OPTIONS/HEAD는 405, 응답 상한은
413, 동시 연결 상한은 503이다. 기존 no-store·nosniff·same-origin 정책과 응답 4 MiB·동시 연결
8개 상한을 유지한다. 원본·로컬 경로·설정 scope ref·예외 문자열을 오류 body에 넣지 않는다.

최소 공개 record의 필드와 wire 상한은 [서비스 이력 조회 계약](../../../docs/contracts/SERVICE-HISTORY-QUERY.md#로컬-http의-최소-전송-계약)을
따른다. 지원하지 않는 확장은 `UNSUPPORTED_HISTORY_HTTP_RECORD`로 시작 전에 거절한다.
record별 출처·시각·확장 정보는 [#173](https://github.com/DDINGJOO/JJAM-TONG/issues/173)에 남아
있으며, 원본을 지운 성공 응답으로 대신하지 않는다. 서비스 목록·변경 목록·analysis 상세·이력 UI·
원격 PR 수집·조직 인증/인가·영속/서버 간 공유 cursor도 후속 구현이다. 합성 로컬 검증은 기업 환경의
수용량을 증명하지 않는다.
