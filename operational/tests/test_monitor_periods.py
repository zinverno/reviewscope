"""Frozen hand controls and independent membership proofs for publication windows."""

import hashlib
import json
import os
from threading import Event
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from operational import decision_worker, worker
from operational.tests.test_access import CSRF, ROOT, key  # noqa: F401
from operational.tests.test_browser_delivery import importer
from operational.tests.test_decision_storage import FIELDS, cabinet, query
from operational.tests.test_deliveries import COVER, call, json_input
from reviewscope.aspect_decisions import definitions

MONTHS = dict(
    a1="2025-01-01",
    a2="2025-02-01",
    b1="2025-02-01",
    b2="2025-03-01",
    zone="Europe/Moscow",
    common=False,
)
FULL = COVER | dict(
    mode="cumulative",
    coverage="full",
    basis="Synthetic source inventory",
    covered_from="2024-12-01T00:00:00Z",
    covered_until="2025-03-01T00:00:00Z",
    received_at="2025-03-03T00:00:00Z",
    filters={"places": ["p1"]},
)
ROWS = [
    dict(id="jan", place="p1", date="2025-01-31", text="Долго ждал свой заказ в очереди"),
    dict(id="edge", place="p1", date="2025-01-31T21:00:00Z", text="Быстро"),
    dict(id="feb", place="p1", date="2025-02-01", text="Приемлемо"),
    dict(id="bad", place="p1", date="oops", text="Неверная дата"),
    dict(id="none", place="p1", text="Неизвестно"),
    dict(id="blank", place="p1", date="2025-01-01", text=" "),
    dict(id="old", place="p1", date="2024-12-31", text="Вне окна"),
    dict(place="p1", date="2025-02-28", text="Без номера"),
]


def deliver(db, path, root, w, src, rows, coverage=FULL, basis="published"):
    (path / "coverage").write_text(json.dumps(coverage))
    args = [
        "--workspace",
        str(w),
        "--source",
        str(src),
        "--object-root",
        str(root),
        "--coverage-passport",
        str(path / "coverage"),
    ]
    inp = json_input(
        path,
        rows,
        FIELDS | {"date": "published_at", "place": "source_place_id"},
        {"source": "synthetic", "observed_at": "2025-03-02T00:00:00Z", "event_basis": basis},
    )
    snap = call([*args, *inp, "--apply"])["snapshot_id"]
    db.execute(
        """INSERT INTO browser_admission(workspace_id,source_id,checksum,evidence_allowed,
     candidate_allowed,decision_allowed,monitor_allowed,human_review_allowed)
     SELECT workspace_id,source_id,file_sha256,true,true,true,true,true FROM import_batch
     WHERE id=(SELECT batch_id FROM snapshot WHERE id=%s)""",
        (snap,),
    )
    return snap


def monitor(reader, w, p, src, aspect, version, m=None, prior=None, threshold=1):
    saved = query(
        reader,
        "monitor_save(%s,%s,%s,%s,%s,%s,%s,'test',%s,1,'accepted_in_delivery',false)",
        (w, p, src, m, prior, aspect, version, threshold),
    )
    assert saved["code"] == 201
    return saved["monitor_id"], saved["version_id"]


def publish(reader, conn, scope, v, snap, parent=None):
    run = query(
        reader, "monitor_start(%s,%s,%s,%s,%s,%s,%s,%s)", (*scope, v, snap, parent, uuid4())
    )
    assert run["code"] == 202, run
    claim = conn.execute("SELECT * FROM claim_job()").fetchone()
    assert worker.process(conn, claim, Event()) == "succeeded"
    return run["run_id"]


def direct(db, r, lo, hi):
    return db.execute(
        """SELECT d.version_id,d.outcome,i.external_place_id,i.external_review_id
    FROM decision_row d JOIN review_version v ON d.version_id=v.id
    JOIN review_identity i ON i.id=v.identity_id
    WHERE d.run_id=%s AND d.outcome<>'excluded_blank' AND
    coalesce(v.published_date,(v.published_at AT TIME ZONE 'Europe/Moscow')::date) >= %s::date AND
    coalesce(v.published_date,(v.published_at AT TIME ZONE 'Europe/Moscow')::date) < %s::date
    ORDER BY d.version_id""",
        (r, lo, hi),
    ).fetchall()


def check_side(db, side):
    rows = direct(db, side["decision"], side["start"], side["end"])
    outcomes = [x[1] for x in rows]
    original = side["original"]
    assert original["n"] == len(rows)
    assert original["c"] == outcomes.count("complaint") + outcomes.count("mixed")
    assert original["m"] == len(rows) - outcomes.count("not_mentioned") - outcomes.count(
        "topic_uncertain"
    )
    assert original["u"] == outcomes.count("unclear") + outcomes.count("topic_uncertain")
    for group in side["groups"]:
        ids = [str(x[0]) for x in rows if x[2] == group["place"]]
        assert hashlib.sha256(json.dumps(ids).encode()).hexdigest() == group["versions_sha256"]
    return rows


def test_periods_api(db, tmp_path, key, monkeypatch):  # noqa: F811
    with (
        cabinet(db, tmp_path, key, definition=definitions()["queue"]) as (
            s,
            reader,
            _,
            root,
            web,
            p,
        ),
        importer(tmp_path, monkeypatch),
        worker.connect() as conn,
    ):
        w, src, _, aspect, version = s
        m, v = monitor(reader, w, p, src, aspect, version)
        scope = (w, p, src, m)
        a = deliver(db, tmp_path, root, w, src, ROWS)
        ra = publish(reader, conn, scope, v, a)
        b = deliver(
            db,
            tmp_path,
            root,
            w,
            src,
            [*ROWS[1:], dict(id="jan", place="p2", date="2025-02-01", text="Точка два")],
            FULL | dict(filters={"places": ["p2", "p1"]}),
        )
        rb = publish(reader, conn, scope, v, b, ra)
        url = f"{ROOT}/workspaces/{w}/projects/{p}/monitors/{m}/periods/comparisons"
        q = {"source_id": str(src)}
        params = MONTHS | q | dict(ra=ra, rb=rb)

        def post(data, status=200, tail="/preview"):
            resp = web.post(url + tail, json=data, headers=CSRF)
            assert resp.status_code == status, (resp.status_code, resp.text)
            return resp.json()

        def get(tail="", status=200, **ks):
            resp = web.get(url + tail, params=q | ks)
            assert resp.status_code == status, (resp.status_code, resp.text)
            return resp.json()

        assert web.post(url + "/preview", json=params).status_code == 403
        for changes in (
            dict(a1=params["a2"]),
            dict(b2=params["b1"]),
            dict(b1="2025-01-31"),
            dict(b1="2025-03-02"),
            dict(a1="1735689600"),
            dict(zone="local"),
        ):
            post(params | changes, 422)
        post(params | dict(ra=str(uuid4())), 404)
        one = post(params | dict(rb=ra))["document"]
        assert one["reasons"] == [], one["a"]["problems"]
        assert [x[3] for x in check_side(db, one["a"])] == ["jan"]
        assert {x[3] for x in check_side(db, one["b"])} == {"edge", "feb", None}
        assert one["a"]["balance"] == dict(
            input=8, accepted=8, eligible=7, blank=1, duplicates=0, quarantine=0
        )
        assert [one["a"]["selected"][k] for k in ("invalid", "missing", "outside", "undated")] == [
            1,
            1,
            4,
            2,
        ]
        utc = post(params | dict(rb=ra, zone="UTC"))["document"]
        assert utc["b"]["selected"]["n"] == 2
        assert utc["a"]["selected"]["n"] == 2
        doc = post(params)["document"]
        assert doc["reasons"] == ["composition"] and doc["change"] is None
        assert doc["weights_changed"]
        assert doc["common_places"] == ["p1"] and doc["b"]["original"]["n"] == 4
        assert doc["b"]["receipt"]["confirmed_source_removals"] == 0
        check_side(db, doc["b"])
        params["common"] = True
        preview = post(params)
        doc = preview["document"]
        assert not doc["weights_changed"]
        assert doc["b"]["excluded"] == 1 and doc["change"] is not None
        assert doc["b"]["selected"]["anonymous"] == 1
        cmd = params | dict(idempotency_key=str(uuid4()), digest=preview["digest"])
        post(cmd | dict(digest="0" * 64), 409, "")
        assert get()["total"] == 0
        saved = post(cmd, 201, "")
        assert post(cmd, 200, "")["id"] == saved["id"]
        post(cmd | dict(common=False), 409, "")
        path = "/" + saved["id"]
        result = get(path)
        assert result["document"] == doc and get()["total"] == 1
        assert ROWS[0]["text"] not in json.dumps(doc, ensure_ascii=False)
        for group, n in (
            ("inside", 3),
            ("outside", 1),
            ("original", 4),
            ("undated", 2),
            ("blank", 1),
            ("eligible", 6),
        ):
            members = get(path + "/members", side="b", group=group)
            assert members["total"] == n, (group, members)
        assert (
            get(path + "/members", side="a", group="inside")["rows"][0]["context"]
            == ROWS[0]["text"]
        )
        for group, key_name in (("mention", "m"), ("complaint", "c"), ("uncertain", "u")):
            assert (
                get(path + "/members", side="b", group=group)["total"]
                == doc["b"]["selected"][key_name]
            )
        assert web.get(url + path, params={"source_id": str(uuid4())}).status_code == 404
        assert (
            web.get(
                url + path + "/members", params=q | dict(side="b", group="inside", offset=-1)
            ).status_code
            == 422
        )
        assert web.post(url, json=cmd).status_code == 403
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("SELECT * FROM period_comparison")
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute("UPDATE period_comparison SET document='{}'")
        c = deliver(db, tmp_path, root, w, src, [ROWS[0] | dict(date="2025-02-02"), *ROWS[1:]])
        rc = publish(reader, conn, scope, v, c, rb)
        conflict = post(params | dict(rb=rc))["document"]
        assert conflict["reasons"] == ["overlap"] and conflict["change"] is None
        assert result == get(path)
        _, v2 = monitor(reader, w, p, src, aspect, version, m, v, 2)
        independent = publish(reader, conn, scope, v2, b)
        assert "profile" in post(params | dict(rb=independent))["document"]["reasons"]
        independent_params = params | dict(ra=independent, rb=independent, common=False)
        other = post(independent_params)["digest"]
        second = post(
            independent_params | dict(digest=other, idempotency_key=str(uuid4())), 201, ""
        )

        def allow(allowed):
            db.execute(
                """UPDATE browser_admission SET monitor_allowed=%s WHERE checksum=(
             SELECT file_sha256 FROM import_batch WHERE id=(SELECT batch_id FROM snapshot WHERE id=%s))""",
                (allowed, a),
            )

        allow(False)
        get(path, 404)
        get(path + "/members", 404, side="b", group="inside")
        assert [x["id"] for x in get()["rows"]] == [second["id"]]
        assert get("/" + second["id"])["digest"] == other
        post(cmd, 404, "")
        allow(True)
        assert get(path) == result
        assert get(offset=1)["total"] == 2
        from operational.tests.human_lifecycle import write_history

        run = doc["a"]["decision"]
        _, _, revision = write_history(reader, (w, src, a), run, check_side(db, doc["a"])[0][0])
        assert get(path) == result
        assert post(cmd, 200, "")["id"] == saved["id"]
        manual = post(params)
        assert manual["document"]["a"]["human"]["id"] == revision
        assert manual["document"]["a"]["selected"] == doc["a"]["selected"]
        pinned = post(params | dict(digest=manual["digest"], idempotency_key=str(uuid4())), 201, "")
        db.execute(
            "UPDATE browser_admission SET human_review_allowed=false WHERE workspace_id=%s", (w,)
        )
        get("/" + pinned["id"], 404)
        assert get(path) == result and get()["total"] == 2
        db.execute(
            "UPDATE browser_admission SET human_review_allowed=true WHERE workspace_id=%s", (w,)
        )
        assert get("/" + pinned["id"])["document"] == manual["document"]
        db.execute(
            "UPDATE browser_admission SET human_review_allowed=false WHERE workspace_id=%s", (w,)
        )
        monkeypatch.setattr(
            decision_worker, "score_batches", lambda *a, **kw: pytest.fail("scorer called")
        )
        assert post(params)["document"] == doc
        db.execute(
            "UPDATE workspace_membership SET role='viewer' WHERE workspace_id=%s AND role='owner'",
            (w,),
        )
        get(path, 403)
        get(path + "/members", 403, side="b", group="inside")
        post(params, 403)


@pytest.mark.parametrize(
    "profile", ["typical", "diverse"] if os.getenv("RS_MEASURE_MONITORS") == "1" else ["smoke"]
)
def test_monitor_resource_periods(db, tmp_path, key, monkeypatch, profile):  # noqa: F811

    import resource
    from pathlib import Path
    from time import perf_counter

    n = 100 if profile == "smoke" else 10_000
    with (
        cabinet(db, tmp_path, key, definition=definitions()["queue"]) as (
            s,
            reader,
            _,
            root,
            web,
            p,
        ),
        importer(tmp_path, monkeypatch),
        worker.connect() as conn,
    ):
        w, src, _, aspect, version = s
        m, v = monitor(reader, w, p, src, aspect, version)
        scope = (w, p, src, m)
        runs = []
        for month in (1, 2):
            rows = [
                dict(
                    id=f"{month}-{i}",
                    place="p1",
                    date=f"2025-0{month}-15",
                    text=("Долго ждал свой заказ" if i % 5 == 0 else "Заказ получил")
                    + (f" в очереди {i} номер {i * 37}" if profile == "diverse" else f" {i % 20}"),
                )
                for i in range(n)
            ]
            snap = deliver(db, tmp_path, root, w, src, rows)
            runs.append(publish(reader, conn, scope, v, snap, runs[0] if runs else None))

        from unittest.mock import Mock

        jobs = query(db, "count(*) FROM analysis_run WHERE workspace_id=%s", (w,))
        scorer = Mock(side_effect=AssertionError("unexpected scoring"))

        def no_score(*args, **kwargs):
            pytest.fail("unexpected scoring")

        monkeypatch.setattr(decision_worker, "run_batches", no_score)
        monkeypatch.setattr(decision_worker, "score_batches", scorer)
        url = f"{ROOT}/workspaces/{w}/projects/{p}/monitors/{m}/periods/comparisons"
        q = {"source_id": str(src)}
        params = MONTHS | q | dict(ra=runs[0], rb=runs[1])

        def measure(op):
            t = perf_counter()
            resp = op()
            assert resp.status_code in (200, 201), (resp.status_code, resp.text[:80])
            return resp.json(), round((perf_counter() - t) * 1000, 2)

        logs = []
        for analyzed in (False, True):
            if analyzed:
                db.execute("ANALYZE snapshot_member,decision_row,review_version,review_identity")
            decision = query(db, "decision_id FROM monitor_run WHERE id=%s", (runs[0],))
            plan = query_plan(db, w, decision)
            preview, prep = measure(lambda: web.post(url + "/preview", json=params, headers=CSRF))
            doc = preview["document"]
            assert doc["reasons"] == []
            for side in ("a", "b"):
                assert len(check_side(db, doc[side])) == n
            saved, pub = measure(
                lambda preview=preview: web.post(
                    url,
                    json=params | dict(idempotency_key=str(uuid4()), digest=preview["digest"]),
                    headers=CSRF,
                )
            )
            path = url + "/" + saved["id"]
            reopened, read = measure(lambda path=path: web.get(path, params=q))
            assert reopened["document"] == doc and reopened["digest"] == preview["digest"]
            members, page = measure(
                lambda path=path: web.get(
                    path + "/members", params=q | dict(side="b", group="inside")
                )
            )
            assert members["total"] == n and len(members["rows"]) == 8
            storage = query(
                db, "pg_column_size(c) FROM period_comparison c WHERE id=%s", (saved["id"],)
            )
            assert query(db, "count(*) FROM analysis_run WHERE workspace_id=%s", (w,)) == jobs
            scorer.assert_not_called()
            logs.append(
                dict(
                    profile=profile,
                    n=n,
                    analyzed=analyzed,
                    plan=plan,
                    prepare_ms=prep,
                    publish_ms=pub,
                    reopen_ms=read,
                    page_ms=page,
                    bytes=storage,
                    api_process_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    scorer_calls=scorer.call_count,
                )
            )
        print(json.dumps(logs))
        if out := os.environ.get("RS_TEST_BROWSER_OUT"):
            (Path(out) / f"period-{profile}.json").write_text(json.dumps(logs, indent=2))


def query_plan(db, w, r):
    plan = db.execute(
        """EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) SELECT place,count(*),count(*) FILTER(WHERE complaint)
    FROM period_rows(%s,%s,
    'Europe/Moscow','2025-01-01','2025-02-01') WHERE bucket='inside' GROUP BY place""",
        (w, r),
    ).fetchone()[0][0]
    nodes = [plan["Plan"]]
    scans = []
    while nodes:
        node = nodes.pop()
        nodes.extend(node.get("Plans", []))
        if "Relation Name" in node:
            scans.append(
                [
                    node["Relation Name"],
                    node["Node Type"],
                    node["Actual Rows"],
                    node["Actual Loops"],
                ]
            )
            assert node["Node Type"] != "Seq Scan" or node["Actual Loops"] <= 2, scans
    assert scans
    return dict(ms=plan["Execution Time"], blocks=plan["Plan"]["Shared Hit Blocks"], scans=scans)


def test_periods_manual_controls(db):
    def total(points, selected=None):
        groups = [
            dict(
                place=k,
                c=c,
                n=n,
                m=c,
                u=0,
                accepted=n,
                blank=0,
                missing=0,
                other=0,
                invalid=0,
                local_time=0,
            )
            for k, (c, n) in points.items()
        ]
        return query(db, "period_totals(%s,%s)", (Jsonb(groups), selected))

    def change(a, b):
        return query(db, "period_change(%s,%s)", (Jsonb(a), Jsonb(b)))

    before = total({"X": (120, 1000)})
    assert before["share"] == 0.12
    assert change(before, total({"X": (240, 2000)})) == dict(count=120, pp=0)
    after = total({"X": (180, 2000)})
    assert after["share"] == 0.09 and change(before, after) == dict(count=60, pp=-3)
    new = {"X": (10, 100), "Y": (50, 100)}
    assert total(new)["share"] == 0.3 and total(new, ["X"])["share"] == 0.1
    old = {"X": (90, 900), "Y": (30, 100)}
    new = {"X": (9, 100), "Y": (261, 900)}
    assert change(total(old), total(new)) == dict(count=150, pp=15)
    for k in old:
        assert change(total(old, [k]), total(new, [k]))["pp"] == -1
    assert total({"X": (0, 0)})["share"] is None
    zero = total({"X": (0, 100)})
    assert zero["share"] == 0 and zero["among_mentions"] is None and not zero["small"]
    a, b = total({"X": (1, 2)}), total({"X": (2, 3)})
    assert a["small"] and b["small"] and change(a, b)["pp"] == pytest.approx(100 / 6)
    labels = ["complaint", "mixed", "denial", "unclear", "not_mentioned", "topic_uncertain"]
    result = query(
        db,
        """period_metrics(count(*),count(*) FILTER(WHERE complaint),
      count(*) FILTER(WHERE mention),count(*) FILTER(WHERE uncertain),2,9)
      FROM unnest(%s::decision_outcome[]) label CROSS JOIN LATERAL period_flags(label)""",
        (labels,),
    )
    assert [result[k] for k in ("n", "c", "m", "u")] == [6, 2, 4, 2]
    assert [
        result[k] for k in ("missing_share", "share", "among_mentions", "upper_share", "defined")
    ] == pytest.approx([2 / 9, 2 / 6, 2 / 4, 4 / 6, 4 / 6])


def test_periods_populated_0021_and_revoke_at_publish(tmp_path, monkeypatch, key):  # noqa: F811
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from time import monotonic, sleep

    from operational.retention import initialize, verify_restore_roles
    from operational.tests.conftest import ALEMBIC, new_db

    monkeypatch.setenv("PGDATABASE", new_db())
    subprocess.run([*ALEMBIC, "upgrade", "0021_saved_monitors"], check=True)
    with psycopg.connect(autocommit=True) as db:
        initialize(db)
        with (
            cabinet(db, tmp_path, key, definition=definitions()["queue"]) as (
                s,
                reader,
                _,
                root,
                _,
                p,
            ),
            worker.connect() as conn,
        ):
            w, src, _, aspect, version = s
            m, v = monitor(reader, w, p, src, aspect, version)
            scope = (w, p, src, m)
            snap = deliver(db, tmp_path, root, w, src, ROWS)
            ra = publish(reader, conn, scope, v, snap)

            def fingerprints():
                return [
                    query(
                        db,
                        f"topic_hash(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t))) FROM {name} t",
                        (),
                    )
                    for name in (
                        "monitor_run",
                        "monitor_receipt",
                        "decision_binding",
                        "decision_row",
                        "review_version",
                        "snapshot",
                    )
                ]

            before = fingerprints()
            with db.transaction(force_rollback=True):
                db.execute(
                    Path("operational/migrations/versions/0022_period_comparison.sql").read_text()
                )
                assert query(db, "to_regclass('period_comparison') IS NOT NULL", ())
            assert (
                query(db, "to_regclass('period_comparison') IS NULL", ())
                and before == fingerprints()
            )
            subprocess.run([*ALEMBIC, "upgrade", "head"], check=True)
            assert before == fingerprints()
            verify_restore_roles(db)
            stmt = """period_prepare(%s,%s,%s,%s,%s,%s,'2025-01-01','2025-02-01',
               '2025-02-01','2025-03-01','Europe/Moscow',false,%s,%s)"""
            pair = (*scope, ra, ra)
            preview = query(reader, stmt, (*pair, None, None))
            command = (*pair, uuid4(), preview["digest"])
            with ThreadPoolExecutor(max_workers=1) as pool:
                with db.transaction():
                    db.execute("SELECT FROM workspace WHERE id=%s FOR UPDATE", (w,))
                    future = pool.submit(query, reader, stmt, command)
                    until = monotonic() + 5
                    while not query(
                        db, "pg_backend_pid()=ANY(pg_blocking_pids(%s))", (reader.info.backend_pid,)
                    ):
                        assert monotonic() < until
                        sleep(0.01)
                    db.execute(
                        "UPDATE browser_admission SET monitor_allowed=false WHERE workspace_id=%s",
                        (w,),
                    )
                assert future.result(timeout=5) is None
            assert query(db, "count(*) FROM period_comparison", ()) == 0
            assert before == fingerprints()


def test_periods_coverage_and_time(db, tmp_path, key):  # noqa: F811
    with (
        cabinet(db, tmp_path, key, definition=definitions()["queue"]) as (s, reader, _, root, _, p),
        worker.connect() as conn,
    ):
        w, src, _, aspect, version = s
        m, v = monitor(reader, w, p, src, aspect, version)
        scope = (w, p, src, m)

        def run(rows, coverage=FULL, basis="published", revision=v):
            snap = deliver(db, tmp_path, root, w, src, rows, coverage, basis)
            return publish(reader, conn, scope, revision, snap)

        a = run(ROWS)
        partial = run(
            [*ROWS, dict(id="local", date="2025-01-03T11:00", place="p1", text="Локальное")],
            FULL | dict(coverage="partial", covered_until="2025-02-14T00:00:00Z"),
        )
        disjoint = run([ROWS[2] | dict(place="p2")], FULL | dict(filters={"places": ["p2"]}))
        filtered = run([ROWS[1]], FULL | dict(filters={"places": ["p1"], "stars": [1]}))
        edited = run([ROWS[2]], FULL, "edited")
        submitted = run([ROWS[1] | dict(id="form")], FULL, "submitted")
        _, v2 = monitor(reader, w, p, src, aspect, version, m, v)
        same = run([ROWS[1], ROWS[2]], FULL | dict(mode="period"), revision=v2)

        def preview(b, first=a):
            return query(
                reader,
                """period_prepare(%s,%s,%s,%s,%s,%s,'2025-01-01','2025-02-01',
               '2025-02-01','2025-03-01','Europe/Moscow',false,NULL,NULL)""",
                (*scope, first, b),
            )["document"]

        trial = preview(partial)
        assert trial["change"] is None and trial["b"]["problems"] == ["coverage", "bounds"]
        assert trial["b"]["selected"]["local_time"] == 1
        for r, problem in [
            (disjoint, "disjoint"),
            (filtered, "filters"),
            (edited, "normalization"),
        ]:
            doc = preview(r)
            assert problem in doc["reasons"] and doc["change"] is None
        for other, basis in ((submitted, "submitted"), (edited, "edited")):
            assert db.execute(
                """SELECT v.metadata->>'event_basis', v.event_at IS NOT NULL OR v.event_date IS NOT NULL,
                          v.published_at, v.published_date
                   FROM monitor_run r JOIN decision_row d ON d.run_id=r.decision_id
                   JOIN review_version v ON v.id=d.version_id WHERE r.id=%s""",
                (other,),
            ).fetchall() == [(basis, True, None, None)]
            doc = preview(other, other)
            assert "empty" in doc["reasons"] and doc["change"] is None
            for side in ("a", "b"):
                counts = doc[side]["selected"]
                assert counts["other"] == 1 and counts["n"] == 0
        assert preview(edited)["b"]["selected"]["other"] == 1
        assert preview(same)["reasons"] == []
        assert "cumulative" in preview(same, same)["reasons"]
        for tz in ("UTC", "Europe/Moscow"):
            reader.execute("SELECT set_config('TimeZone',%s,false)", (tz,))
            assert preview(partial) == trial
