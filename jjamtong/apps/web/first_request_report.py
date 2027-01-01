"""Self-contained report. Only allowlisted fields from the selected request reach HTML."""
from html import escape


MARKER = "<!doctype html><!-- jjamtong-first-request-v1 -->"


def render(result):
    status = result["status"]
    if status == "MATCHED":
        request = escape(result["requestId"])
        route = escape(result["route"])
        heading = f'GET {route} · HTTP {result["httpStatus"]}'
        detail = f"""<p>요청 {result['selected']} / 2 · <code>{request}</code></p>
<h2>실행 시간</h2>
<p>핸들러 전체 <strong>{result['durationNs']:,} ns</strong></p>
<p>하위 작업 <strong>{result['childDurationNs']:,} ns</strong><br>
시작 시점은 핸들러 진입 후 {result['childOffsetNs']:,} ns입니다.</p>"""
        if "native" in result:
            rust = result["native"]
            detail += f"""<h2>하위 작업에서 호출한 Rust 함수</h2>
<p><code>{escape(rust['symbol'])}</code> · <strong>{rust['durationNs']:,} ns</strong><br>
Java가 직접 호출한 함수 안에서 측정한 시간입니다.</p>"""
            if "spans" in rust:
                detail += """<h2>Rust 함수 내부의 호출</h2>
<p>직접 계측한 호출을 시작 순서로 표시합니다. 표에 없는 함수의 실행 여부는 알 수 없습니다. 상위 호출의 숫자는 표의 순서를 가리킵니다. 각 시간에는 하위 호출 시간이 포함됩니다.</p>
<table><thead><tr><th scope="col">순서</th><th scope="col">함수</th>
<th scope="col">상위 호출</th><th scope="col">소요 시간</th></tr></thead><tbody>"""
                for span in rust["spans"]:
                    parent = span["parentSpanId"] or escape(rust["symbol"])
                    detail += (f'<tr><th scope="row">{span["spanId"]}</th>'
                               f'<td><code>{escape(span["function"])}</code></td>'
                               f'<td>{parent}</td><td>{span["durationNs"]:,} ns</td></tr>')
                detail += "</tbody></table>"
        detail += """<details><summary>빌드와 실행 근거 확인</summary><dl>"""
        for title, key in (("빌드", "buildId"), ("JAR SHA-256", "buildFingerprint"),
                           ("핸들러", "handler"), ("JVM 세션", "sessionId"),
                           ("승인 명세 SHA-256", "approvalSha256"), ("수집 채널", "source")):
            detail += f"<dt>{title}</dt><dd><code>{escape(result[key])}</code></dd>"
        if "native" in result:
            detail += f"""<dt>로드한 Rust 라이브러리 SHA-256</dt>
<dd><code>{escape(rust['sha256'])}</code><br>함수 주소로 파일 경로를 확인했습니다.</dd>"""
        if "registration" in result:
            link = result["registration"]
            detail += "<dt>승인자가 선언한 소스 연결</dt>"
            for key in ("tenantId", "serviceId", "repositoryId", "revision", "modulePath", "snapshotId", "sha256"):
                detail += f"<dd>{key} · <code>{escape(link[key])}</code></dd>"
        detail += "</dl>로컬 실행 기록과 승인한 빌드가 일치합니다. 배포 환경은 확인하지 않았습니다.</details>"
    else:
        heading = {"PARTIAL": "수집 미완료", "RESTRICTED": "접근 제한",
                   "UNKNOWN": "근거 부족", "UNSUPPORTED": "지원하지 않는 형식",
                   "MISMATCH": "근거 불일치"}[status]
        explanation = {
            "approval-missing": "승인 근거가 없습니다.",
            "native-approval": "Rust 함수와 라이브러리의 승인 정보를 확인하세요.",
            "native-parent": "JNI 진입 기록의 요청이 다릅니다.",
            "native-binding": "Rust 진입 기록의 세션, 요청 또는 함수가 다릅니다.",
            "request-binding": "Java 실행 기록과 요청, 빌드 또는 응답이 일치하지 않습니다.",
            "native-build": "Rust 라이브러리의 지문이 승인한 값과 다릅니다.",
            "native-functions-incomplete": "Rust 내부 호출 기록을 완성하지 못했습니다. 계측 범위와 허용한 이름, 호출 수 상한을 확인하세요.",
            "native-functions-count": "Rust 내부 호출 기록의 개수가 맞지 않거나 수집 한도를 벗어났습니다.",
            "native-functions-order": "Rust 호출 순번이 예상한 순서와 다릅니다.",
            "native-functions-name": "기록된 Rust 함수 이름이 승인 목록에 없습니다.",
            "native-functions-approval": "승인 명세의 Rust 함수 목록이 올바르지 않습니다.",
            "channel-fields": "예상한 기록이 없거나 필드 형식이 다릅니다.",
            "incomplete-channel": "수집 기록이 끊겼거나 길이 제한을 넘었습니다.",
            "extra-record": "예상한 기록 뒤에 추가 기록이 있습니다.",
            "native-functions-fields": "Rust 호출 기록의 필드 형식이 올바르지 않습니다.",
            "native-functions-parent": "Rust 호출 기록에서 상위 호출을 확인할 수 없습니다.",
            "native-functions-timing": "Rust 호출의 시작 시점과 소요 시간이 호출 순서와 맞지 않습니다.",
            "native-functions-binding": "Rust 내부 호출 기록의 세션이나 요청이 다릅니다.",
        }.get(result["reason"], "요청과 빌드의 연결을 확인할 수 없습니다.")
        if "selected" in result:
            explanation = f"선택한 요청 {result['selected']} / 2 · 두 요청의 기록을 모두 검증해야 선택한 결과를 표시할 수 있습니다. {explanation}"
        detail = f"""<p>{explanation}</p>
<details><summary>판정 사유 확인</summary><code>{escape(result['reason'])}</code></details>"""
    return f"""{MARKER}<html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>로컬 요청 조사 · {status}</title><style>
body{{max-width:44rem;margin:6vh auto;padding:0 1.25rem;font:17px/1.6 system-ui;
color:#172e41;background:#f5f8fa;overflow-wrap:anywhere}}
h1{{font-size:clamp(1.45rem,4vw,2rem)}} h2{{font-size:1.2rem}}
details{{background:white;padding:1rem;border:1px solid #bccbd4;border-radius:10px}}
summary{{cursor:pointer;font-weight:650;padding:.4rem}}
summary:focus-visible{{outline:3px solid #1554ba}}dt{{font-weight:650}}dd{{margin:0 0 1rem}}
code{{font-size:.91rem}}strong{{color:#005b59}}
table{{width:100%;border-collapse:collapse;margin:0 0 1rem;background:white}}
th,td{{padding:.35rem .5rem;text-align:left;vertical-align:top;border-bottom:1px solid #bccbd4}}
</style><main>로컬 요청 조사 · {status}<h1>{heading}</h1>{detail}</main></html>"""
