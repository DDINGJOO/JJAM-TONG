#!/usr/bin/env python3
"""Print a local, review-required Notion work history proposal as JSON."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
from uuid import UUID

from agent_workflow import review_rounds


TARGET_NAME = "JJAM-TONG 작업 이력"
ATTEMPT = re.compile(r"[0-9a-f]{64}")
MAX_ATTEMPTS = 32
MAX_RECORD_BYTES = 1024 * 1024
MAX_ROW_BYTES = 400_000
ISSUE_BASE = "https://github.com/DDINGJOO/JJAM-TONG/issues/"
ISSUE_NUMBER = r"[1-9][0-9]{0,19}"
ISSUE = re.compile(rf"(?:#|{re.escape(ISSUE_BASE)})({ISSUE_NUMBER})")
COMMENT = re.compile(rf"{re.escape(ISSUE_BASE)}{ISSUE_NUMBER}#issuecomment-{ISSUE_NUMBER}")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                       r"(?:\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-5][0-9])")
UNKNOWN = "미확인"


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate journal field")
        result[key] = value
    return result


def read_record(journal_fd, attempt, kind, *, optional=False):
    label = f"{attempt}.{kind}.json"
    try:
        fd = os.open(label, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=journal_fd)
    except FileNotFoundError:
        if optional:
            return None
        raise ValueError(f"missing journal record {label}") from None
    except OSError:
        raise ValueError(f"cannot open journal record {label}") from None
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f"journal record must be a regular file: {label}")
        data = stream.read(MAX_RECORD_BYTES + 1)
    if len(data) > MAX_RECORD_BYTES:
        raise ValueError(f"journal record exceeds size limit: {label}")
    try:
        record = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise ValueError(f"invalid JSON in journal record {label}") from None
    if (not isinstance(record, dict) or type(record.get("schema")) is not int
            or record["schema"] != 1 or record.get("attempt") != attempt):
        raise ValueError(f"invalid journal schema or attempt identity: {label}")
    return record


def entries(record, key, item_type=dict):
    items = record.get(key, [])
    if (not isinstance(items, list) or len(items) > 128
            or any(not isinstance(item, item_type) for item in items)):
        raise ValueError(f"invalid journal field: {key}")
    return items


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def timestamp(value):
    match = TIMESTAMP.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return None
    offset = "+00:00" if match[1] == "Z" else match[1]
    try:
        datetime.fromisoformat(value[:19] + offset)
    except ValueError:
        return None
    return value


def rich_text(value):
    # Stay within 2000 UTF-16 units per Notion text object, including emoji.
    return [{"type": "text", "text": {"content": value[index:index + 1000]}}
            for index in range(0, len(value), 1000)]


def code_block(record, fields):
    lines = []
    for key in fields.split():
        value = record.get(key)
        if type(value) not in (str, int):
            continue
        parts = str(value).splitlines() or [""]
        lines.append(f"{key}: {parts[0]}")
        # Each line starts with trusted text, even if a value contains a code fence.
        lines.extend(f"  | {line}" for line in parts[1:])
    return "```\n" + "\n".join(lines) + "\n```" if lines else ""


def section(heading, blocks):
    blocks = [block for block in blocks if block]
    return f"## {heading}\n\n" + "\n\n".join(blocks) if blocks else ""


def review_blocks(reviews):
    for review in reviews:
        yield code_block(review,
                         "round reviewer persona verdict opinion evidence version revision fingerprint scope_note")
        scores = review.get("scores")
        if isinstance(scores, dict):
            values = {key: "해당 없음" if scores[key] is None else scores[key]
                      for key in ("correctness", "evidence", "portability", "operations") if key in scores}
            scorecard = code_block(values, "correctness evidence portability operations")
            if scorecard:
                yield "### 점수\n\n" + scorecard
        response = review.get("author_response")
        if isinstance(response, dict):
            reply = code_block(response, "actor summary evidence version revision fingerprint")
            if reply:
                yield "### 작성자 답변\n\n" + reply


def outcome(start, finish, reviews):
    if finish is None:
        return "진행 중"
    state = finish.get("state")
    if state in ("timeout", "timed_out"):
        return "시간 초과"
    if state in ("failed", "error"):
        return "실행 실패"
    latest = {}
    for review in reviews:
        reviewer, persona, number = (review.get(key) for key in ("reviewer", "persona", "round"))
        if not nonblank(reviewer) or not nonblank(persona) or type(number) is not int or number < 1:
            raise ValueError("invalid review round identity")
        identity = reviewer, persona
        if identity not in latest or number > latest[identity]["round"]:
            latest[identity] = review
    if any(review.get("verdict") == "changes_requested" for review in latest.values()):
        return "후속 수정"
    version_fields = ("version", "revision", "fingerprint")
    if (state == "complete" and finish.get("result") == "complete" and latest
            and set(entries(start, "required_personas", str)).issubset(persona for _, persona in latest)
            and all(review.get("verdict") == "approve" and reviewer != start.get("owner")
                    and all(nonblank(finish.get(key)) and review.get(key) == finish[key] for key in version_fields)
                    for (reviewer, _), review in latest.items())):
        try:
            review_rounds({"owner": start.get("owner"), "review_rounds": reviews})
        except ValueError:
            return "실행 종료"
        return "검토 통과"
    return "실행 종료"


def proposal_row(attempt, start, finish, progress):
    ticket, task = start.get("ticket"), start.get("task_id")
    end = finish or {}
    if (not all(nonblank(value) and len(value) <= 1200 for value in (ticket, task))
            or any(key in end and end[key] != start.get(key)
                   for key in ("ticket", "task_id", "run_id", "tool", "owner", "role"))):
        raise ValueError(f"invalid task identity for attempt {attempt}")

    issue = ISSUE.fullmatch(ticket)
    title_ticket = f"#{issue[1]}" if issue else ticket
    reviews = entries(end, "review_rounds")
    if progress is not None and "entries" not in progress:
        raise ValueError(f"missing PDCA entries for attempt {attempt}")
    steps = entries(progress or {}, "entries")
    for step in steps:
        if (step.get("phase") not in ("plan", "do", "check", "act")
                or type(step.get("round")) is not int or step["round"] < 1
                or not all(nonblank(step.get(key)) for key in ("actor", "summary", "evidence"))):
            raise ValueError(f"invalid PDCA entry for attempt {attempt}")
    actions = []
    for record in (start, end):
        actions.extend(entries(record, "next_actions", str))
        if nonblank(record.get("next_action")):
            actions.append(record["next_action"])
    actions = list(dict.fromkeys(action for action in actions if nonblank(action)))

    properties = {
        "작업명": {"title": rich_text(f"{title_ticket} · {task}")},
        "실행 키": {"rich_text": rich_text(f"jjamtong:attempt:{attempt}")},
        "결과": {"select": {"name": outcome(start, finish, reviews)}},
    }
    started, finished = timestamp(start.get("started_at")), timestamp(end.get("finished_at"))
    if started:
        properties["시작 시각"] = {"date": {"start": started}}
    if finished:
        properties["종료 시각"] = {"date": {"start": finished}}
    if issue:
        properties["이슈"] = {"url": ISSUE_BASE + issue[1]}
    comment = end.get("evidence_comment_url", start.get("evidence_comment_url"))
    if isinstance(comment, str) and COMMENT.fullmatch(comment):
        properties["근거 댓글"] = {"url": comment}
    if actions:
        summary = "\n".join(actions)
        preview = summary if len(summary) <= 1000 else summary[:999] + "…"
        properties["다음 조치"] = {"rich_text": rich_text(preview)}

    execution = {
        **start, "started_at": started or UNKNOWN,
        "finished_at": finished or ("종료 기록 없음" if finish is None else UNKNOWN),
        "state": (start if finish is None else end).get("state") or UNKNOWN,
        "result": end.get("result") or UNKNOWN,
        "parent_ticket": end.get("parent_ticket", start.get("parent_ticket")) or UNKNOWN,
        "reason": end.get("reason"),
    }
    sections = [
        section("실행", [code_block(execution, "ticket task_id run_id owner role tool parent_ticket "
                                             "started_at finished_at state result reason"),
                        code_block(start, "version revision"), code_block(end, "version revision fingerprint")]),
        section("PDCA", (code_block({**step, "at": timestamp(step.get("at")) or UNKNOWN},
                                    "phase round actor at summary evidence") for step in steps)),
        section("검토 라운드", review_blocks(reviews)),
    ]
    for heading, key, fields in (
            ("체크포인트", "checkpoints", "kind actor at summary evidence"),
            ("평가", "assessments", "kind status reviewer coordinator reason opinion reference version revision fingerprint"),
            ("교훈", "lessons", "kind at pattern impact correction verification evidence")):
        sections.append(section(heading, (code_block(item, fields) for item in entries(end, key))))
    validation = entries(end, "validation_references", str)
    sections.append(section("검증 근거", (code_block({"reference": ref}, "reference") for ref in validation)))
    adrs = [code_block({"path": path}, "path") for path in entries(end, "related_adrs", str)]
    if "adr_changes" in end:
        if end["adr_changes"] is None:
            adrs.append(code_block({"changes": UNKNOWN}, "changes"))
        else:
            for change in entries(end, "adr_changes"):
                hashes = {key: change.get(key) or "없음" for key in ("before", "after")}
                adrs.append(code_block({**change, **hashes}, "path before after"))
    sections.extend([section("ADR", adrs),
                     section("다음 조치", (code_block({"action": action}, "action") for action in actions))])
    row = {"properties": properties, "markdown": "\n\n".join(part for part in sections if part) + "\n"}
    if len(json.dumps(row, ensure_ascii=False).encode("utf-8")) > MAX_ROW_BYTES:
        raise ValueError(f"proposal row exceeds size limit for attempt {attempt}")
    return row


def build_proposal(state_dir, data_source_id, attempts):
    if not 1 <= len(attempts) <= MAX_ATTEMPTS or any(not ATTEMPT.fullmatch(value) for value in attempts):
        raise ValueError(f"provide 1 to {MAX_ATTEMPTS} attempt IDs as lowercase SHA-256 hashes")
    try:
        source_id = str(UUID(data_source_id))
    except ValueError:
        raise ValueError("data source ID must be a UUID") from None
    try:
        journal_fd = os.open(Path(state_dir) / "journal", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise ValueError("cannot open the local journal directory") from None
    rows = []
    try:
        for attempt in sorted(set(attempts)):
            start = read_record(journal_fd, attempt, "start")
            finish = read_record(journal_fd, attempt, "finish", optional=True)
            progress = read_record(journal_fd, attempt, "pdca", optional=True)
            rows.append(proposal_row(attempt, start, finish, progress))
    finally:
        os.close(journal_fd)
    return {"dry_run": True, "requires_review": True,
            "target": {"name": TARGET_NAME, "data_source_id": source_id}, "rows": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True, help="Local agent workflow state directory")
    parser.add_argument("--data-source-id", required=True, help="Existing Notion data source UUID")
    parser.add_argument("--attempt", action="append", required=True, help="Journal attempt hash (repeatable)")
    args = parser.parse_args(argv)
    try:
        proposal = build_proposal(args.state_dir, args.data_source_id, args.attempt)
    except UnicodeError:
        parser.error("journal text contains invalid Unicode")
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(proposal, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
