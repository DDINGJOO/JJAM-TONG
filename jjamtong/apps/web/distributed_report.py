"""Standalone Korean report for one verified local HTTP request."""
from html import escape


MARKER = "<!doctype html><!-- jjamtong-distributed-http-v1 -->"
LABELS = {
    "java-server": "Java 서버",
    "java-client": "Java HTTP 클라이언트",
    "rust-server": "Rust 서버",
}


def render(result):
    status = result["status"]
    if status == "MATCHED":
        heading = "실행 근거 일치"
        code = result["httpStatus"]
        outcome = "HTTP 오류 응답" if code >= 400 else "HTTP 응답"
        body = f"""<p>요청 {result['selected']} / 2 · {outcome} <strong>{code}</strong></p>
<p>요청 추적 ID <code>{escape(result['traceId'])}</code></p>
<h2>실행 구간</h2><ol>"""
        for span in result["spans"]:
            start = ""
            if "offsetNs" in span:
                start = f"<br>Java 서버 진입 후 <span>{span['offsetNs']:,} ns</span>에 시작"
            if span["role"] == "rust-server":
                start = "<br>Java 서버를 기준으로 한 시작 시각은 측정하지 않았습니다."
            parent_note = " (수집 범위 밖)" if span["role"] == "java-server" else ""
            body += f"""<li><h3>{LABELS[span['role']]}</h3>
<p><code>GET {escape(span['route'])}</code> · HTTP {span['httpStatus']}
· <strong>{span['durationNs']:,} ns</strong>{start}</p>
<details><summary>구간 식별자 확인</summary><dl>
<dt>구간 ID</dt><dd><code>{escape(span['spanId'])}</code></dd>
<dt>부모 구간 ID{parent_note}</dt><dd><code>{escape(span['parentSpanId'])}</code></dd>
</dl></details></li>"""
        body += """</ol><p>각 구간은 해당 프로세스에서 잰 경과 시간입니다.
상위 구간에 하위 구간의 시간이 포함되므로 세 시간을 더하지 않습니다.</p>
<h2>빌드</h2><details><summary>승인 명세와 두 실행 파일의 지문 확인</summary><dl>"""
        for key, label in (("java", "Java JAR"), ("rust", "Rust 실행 파일")):
            build = result["builds"][key]
            body += (f"<dt>{label} · {escape(build['buildId'])}</dt>"
                     f"<dd>SHA-256 <code>{escape(build['sha256'])}</code></dd>")
        body += f"""<dt>승인 명세 SHA-256</dt><dd><code>{escape(result['approvalSha256'])}</code></dd>
<dt>수집 세션 ID</dt><dd><code>{escape(result['sessionId'])}</code></dd>
</dl></details>"""
    else:
        heading = {"PARTIAL": "수집 미완료", "RESTRICTED": "접근 제한",
                   "UNKNOWN": "근거를 판정할 수 없음", "UNSUPPORTED": "지원하지 않는 입력",
                   "MISMATCH": "실행 근거 불일치"}[status]
        explanation = {
            "missing-file": "승인 명세나 실행 파일을 찾을 수 없습니다.",
            "approval-digest": "승인 명세의 지문이 지정한 값과 다릅니다.",
            "missing-record": "필요한 실행 기록이 도착하기 전에 수집이 끝났습니다.",
            "java-build": "Java 실행 파일의 지문이 승인한 값과 다릅니다.",
            "rust-build": "Rust 실행 파일의 지문이 승인한 값과 다릅니다.",
            "span-binding": "실행 구간을 승인한 요청과 빌드에 연결할 수 없습니다.",
            "channel-timeout": "제한 시간 안에 실행 기록을 받지 못했습니다.",
        }.get(result["reason"], "이번 요청과 빌드의 연결을 확인하지 못했습니다.")
        body = f"""<p>{explanation}</p>
<details><summary>판정 사유 확인</summary><code>{escape(result['reason'])}</code></details>"""
    return f"""{MARKER}
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>로컬 HTTP 요청 추적 · {heading}</title>
<style>
body{{max-width:42rem;margin:4vh auto;padding:0 1.25rem 2rem;color:#192e36;
background:#f4f8f8;font:1rem/1.6 system-ui,sans-serif;overflow-wrap:anywhere}}
h1{{font-size:clamp(1.5rem,5vw,2.2rem)}}h2{{font-size:1.3rem}}h3{{font-size:1.08rem;margin:0}}
ol{{padding-left:1.6rem}}li{{margin:0 0 1.1rem}}li p{{margin:.25rem 0}}
details{{padding:.5rem .75rem;background:white;border:1px solid #9eafb5;border-radius:.4rem}}
summary{{cursor:pointer;font-weight:650;padding:.25rem 0}}summary:focus-visible{{outline:2px solid #1458ad}}
dt{{font-weight:650}}dd{{margin:0 0 .75rem}}code{{font-size:.92rem}}strong{{color:#004d48}}strong,span{{white-space:nowrap}}
</style></head><body><main><h1>{heading}</h1>{body}</main></body></html>
"""
