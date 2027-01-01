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
        explanation = ("승인 근거가 없습니다." if result["reason"] == "approval-missing"
                       else "요청과 빌드의 연결을 확인할 수 없습니다.")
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
</style><main>로컬 요청 조사 · {status}<h1>{heading}</h1>{detail}</main></html>"""
