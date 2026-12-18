"""Collect blind, local expectations. Never import or show a reference answer during collection."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).parent
FIXTURE_SHA256 = "ab7310e798de038c66880d8f0e398216dd7d82dc8e3715b6bf8b66c9fa11d0e6"
CHOICES = {
    "A": "직접 연결하며 원본 참조를 표시한다.",
    "B": "시간대 후보로 원본 참조를 표시한다.",
    "C": "연결할 수 없어 참조를 비운다.",
    "D": "일부 근거가 부족해 부분 결과로 표시한다.",
    "E": "일부 근거가 부족하고 작업을 중단한다.",
    "F": "접근을 거부하고 근거를 공개하지 않는다.",
    "G": "권한 회수를 알리고 근거를 공개하지 않는다.",
}


def cases():
    raw = (ROOT / "fixture-v1.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != FIXTURE_SHA256:
        raise ValueError("합성 입력이 변경됐습니다.")
    return json.loads(raw)["scenarios"]


def expected(case, choice):
    if choice not in CHOICES:
        raise ValueError("A부터 G 사이에서 한 글자를 선택하세요.")
    if choice in ("F", "G"):
        return {"access": "DENIED", "reason": "authorization-denied" if choice == "F" else "authorization-revoked"}
    answer = dict(access="GRANTED", status="UNRESOLVED", relation="UNRESOLVED", sourceRefs=[])
    if choice in ("A", "B"):
        answer.update(status="COMPLETE", relation="DIRECT" if choice == "A" else "TIME_WINDOW_CANDIDATE",
                      sourceRefs=[case["evidence"][0]["sourceRef"]])
    if choice in ("D", "E"):
        answer.update(status="PARTIAL", reason="requested-signals-incomplete")
        if choice == "E":
            answer.update(control="STOPPED")
    return answer


def record(path, selections):
    fixtures = cases()
    if len(selections) != len(fixtures):
        raise ValueError("모든 시나리오의 선택을 기록해야 합니다.")
    answers = {case["id"]: {"agentApi": expected(case, key), "humanUi": "NOT_RUN"}
               for case, key in zip(fixtures, selections)}
    record = dict(oracleVersion="v1", fixtureSha256=FIXTURE_SHA256,
                  provenance="submitted choices; authorship requires separate review", cases=answers)
    with path.open("x", encoding="utf-8") as output:
        json.dump(record, output, ensure_ascii=False, sort_keys=True, indent=2)
        output.write("\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compare(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("저장한 기대값의 해시와 다릅니다.")
    value = json.loads(raw)
    fixtures = cases()
    if value.get("fixtureSha256") != FIXTURE_SHA256 or set(value["cases"]) != {c["id"] for c in fixtures}:
        raise ValueError("시나리오 구성이 일치하지 않습니다.")
    if __package__:
        from .evaluator import evaluate
    else:
        from evaluator import evaluate
    return [c["id"] for c in fixtures if value["cases"][c["id"]] !=
            {"agentApi": evaluate(c), "humanUi": "NOT_RUN"}]


def main():
    parser = argparse.ArgumentParser(description="네 신호 합성 입력의 독립 기대값을 로컬에 기록합니다.")
    parser.add_argument("path", type=Path)
    parser.add_argument("--check", metavar="SHA256", help="이미 고정한 파일만 평가기와 대조합니다.")
    args = parser.parse_args()
    if args.check:
        mismatches = compare(args.path, args.check)
        if mismatches:
            raise SystemExit("불일치 " + ", ".join(mismatches))
        print("8건 일치. 작성자 확인과 화면 검증은 별도입니다.")
        return
    print("서비스 응답을 조회하기 전에 합성 사례마다 예상 결과를 선택하세요.")
    for key, label in CHOICES.items():
        print(key, label)
    selections = []
    for case in cases():
        print(json.dumps(case, ensure_ascii=False, indent=2))
        key = input(case["id"] + " [A-G] ").strip().upper()
        while key not in CHOICES:
            key = input("A부터 G 중 하나를 입력하세요. ").strip().upper()
        selections.append(key)
    print("SHA-256", record(args.path, selections))


if __name__ == "__main__":
    main()
