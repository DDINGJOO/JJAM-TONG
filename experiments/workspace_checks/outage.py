"""Crash one private DB with an uncommitted transaction and keep its HTTP reader alive."""
import time

from jjamtong.platform.evidence.postgres import PREFIX


def run(lab):
    before = lab.get("/api/snapshots", {})
    if before[0] != 200 or len(before[1]["snapshots"]) != 2:
        raise AssertionError("Expected two committed builds")
    conn = lab.connect()
    try:
        # A separate marker distinguishes crash recovery from accidentally committing.
        conn.execute("CREATE TABLE recovery_marker(id int PRIMARY KEY)")
        conn.execute("INSERT INTO recovery_marker VALUES (1)")
        conn.commit()
        conn.execute("INSERT INTO recovery_marker VALUES (2)")
        if conn.execute("SELECT count(*) FROM recovery_marker").fetchone()[0] != 2:
            raise AssertionError("The uncommitted marker is missing")
        started = time.monotonic()
        lab.interrupt()
    finally:
        conn.close()
    code, error = lab.get("/api/snapshots", {})
    if code != 503 or not error or error.get("error") != "DATABASE_UNAVAILABLE" or "snapshots" in error:
        raise AssertionError("Outage must not appear as success, a missing record or overload")
    if lab.get("/api/context", {})[0] != 200:
        raise AssertionError("The HTTP process should remain available")
    restart = time.monotonic()
    changed = lab.restart()
    if lab.get("/api/snapshots", {}) != before:
        raise AssertionError("Catalog changed across restart")
    recovered = time.monotonic()
    with lab.connect() as conn:
        if conn.execute("SELECT id FROM recovery_marker ORDER BY id").fetchall() != [(1,)]:
            raise AssertionError("Transaction boundary was not preserved")
        for index in lab.indices:
            row = conn.execute("SELECT document FROM " + PREFIX +
                               "analysis WHERE tenant_id=%s AND run_id=%s",
                               (lab.tenant, index["analysisRunId"])).fetchone()
            if row != (index,) or lab.store.publish(lab.tenant, index):
                raise AssertionError("An acknowledged publication was lost or duplicated")
    return {"outageHttp": code, "reason": error["error"], "committedBuilds": len(lab.indices),
            "uncommittedRolledBack": True, "portReconfigured": changed,
            "restartToReadMs": round(1000 * (recovered - restart), 1),
            "interruptToReadMs": round(1000 * (recovered - started), 1)}
