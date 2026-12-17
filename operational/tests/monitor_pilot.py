"""Rehearse the two existing PR-02 exports. Never accept user-supplied files here."""

import json
from time import perf_counter

from operational.tests.test_deliveries import call, csv
from operational.tests.test_monitor_periods import FULL, check_side


def register_pair(args, path):
    snapshots = []
    for name, end, total in (("a", "2026-10-01", 3), ("b", "2026-11-01", 6)):
        started = perf_counter()
        passport = FULL | dict(
            covered_from="2026-09-01T00:00:00+03:00",
            covered_until=end + "T00:00:00+03:00",
            received_at=end + "T09:00:00+03:00",
            basis=f"PR-02 synthetic inventory: {total} rows",
        )
        path.write_text(json.dumps(passport))
        cmd = [*args, *csv(name)]
        counts = dict(input=total, accepted=total, quarantined=0, confirmed_duplicates=0)
        assert call([*cmd, "--dry-run"]) == counts | dict(outcome="planned")
        planned = perf_counter()
        applied = call([*cmd, "--apply"])
        snapshots.append(applied.pop("snapshot_id"))
        assert applied == counts | dict(outcome="applied")
        print(
            "PR-10 synthetic",
            name,
            "plan/apply seconds",
            round(planned - started, 3),
            round(perf_counter() - planned, 3),
            flush=True,
        )
    return snapshots


def verify_pair(db, snapshots, comparisons):
    initial, pinned = [
        db.execute("SELECT document FROM period_comparison WHERE id=%s", (key,)).fetchone()[0]
        for key in comparisons
    ]
    assert initial["reasons"] == [] and initial["change"] == {"count": 0, "pp": 0}
    assert initial["params"]["zone"] == "Europe/Moscow"
    for side, snap, expected in zip(
        "ab", snapshots, ({"r1", "r2", "r3"}, {"r4", None, "r6"}), strict=True
    ):
        window = initial[side]
        assert window["snapshot"] == snap and window["human"] is None
        assert window["selected"] == window["original"]
        assert [g["place"] for g in window["groups"]] == ["p1"]
        rows = check_side(db, window)
        assert len(rows) == 3 and {row[3] for row in rows} == expected
        assert {row[1] for row in rows} == {"not_mentioned"}
        assert window["selected"]["small"] and window["declared"] == ["p1"]
        # The frozen human result covers a whole run. Check membership in the exact window.
        revision = pinned[side]["human"]
        summary, digest = db.execute(
            "SELECT summary,digest FROM human_review_result WHERE id=%s AND run_id=%s",
            (revision["id"], window["decision"]),
        ).fetchone()
        assert digest == revision["digest"]
        assert (summary["complaints"], summary["resolved"]) == (1, 1)
        assert (summary["reviewed"], summary["disputed"], summary["unreviewed"]) == (
            (1, 0, 2) if side == "a" else (2, 1, 4)
        )
        events = db.execute(
            """SELECT m.version_id,e.action,e.outcome FROM human_result_member m
            JOIN human_review_event e ON e.id=m.event_id AND e.run_id=m.run_id
            AND e.workspace_id=m.workspace_id AND e.version_id=m.version_id
            WHERE m.result_id=%s AND m.run_id=%s""",
            (revision["id"], window["decision"]),
        ).fetchall()
        ids = {key: vid for vid, _, _, key in rows}
        expected_events = {(ids["r1" if side == "a" else "r4"], "correct", "complaint")}
        if side == "b":
            expected_events.add((ids[None], "dispute", None))
        assert set(events) == expected_events
        pinned[side]["human"] = None
    assert pinned == initial
