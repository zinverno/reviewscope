"""Full vs incremental on the same admitted delivery. All runs use the deployed lexical scorer."""

import hashlib
import json
import os
import re
from pathlib import Path
from threading import Event
from time import monotonic, process_time
from uuid import uuid4

import psycopg
import pytest

from operational import worker
from operational.tests.monitor_resource_fixture import resource_pair
from operational.tests.test_access import key  # noqa: F401
from operational.tests.test_decision_storage import cabinet, enqueue, page
from operational.tests.test_deliveries import call
from operational.tests.test_retention import ask
from reviewscope.aspect_decisions import definitions


def explain_delta(db, w, src, a, b, profile):
    # Inspect the deployed body. EXPLAIN of the function call alone hides its joins.
    body = db.execute(
        "SELECT prosrc FROM pg_proc WHERE oid='monitor_delta_rows(uuid,uuid,uuid,uuid)'::regprocedure"
    ).fetchone()[0]
    for number, arg in enumerate(("w", "src", "pre", "tgt"), 1):
        body = re.sub(r"\b" + arg + r"\b", "$" + str(number), body)
    db.execute("PREPARE delta_plan(uuid,uuid,uuid,uuid) AS " + body)
    args = (w, src, a, b)
    from psycopg import sql

    stmt = sql.SQL("EXPLAIN (ANALYZE,BUFFERS,SETTINGS,FORMAT JSON) EXECUTE delta_plan({})").format(
        sql.SQL(",").join(map(sql.Literal, args))
    )
    for analyzed in (False, True):
        if analyzed:
            db.execute("ANALYZE snapshot,snapshot_member,review_version,review_identity,import_row")
        for mode in ("force_generic_plan", "force_custom_plan"):
            with db.transaction():
                db.execute("SET LOCAL statement_timeout=10000")
                db.execute("SET LOCAL random_page_cost=20")
                db.execute("SET LOCAL plan_cache_mode=" + mode)
                result = db.execute(stmt).fetchone()[0][0]
            todo = [result["Plan"]]
            scans = []
            while todo:
                node = todo.pop()
                todo.extend(node.get("Plans", []))
                if "Relation Name" in node:
                    scans.append(
                        [
                            node["Relation Name"],
                            node["Node Type"],
                            node["Actual Rows"],
                            node["Actual Loops"],
                        ]
                    )
                    if node["Node Type"] == "Seq Scan":
                        assert node["Actual Loops"] <= 2, scans
            assert result["Execution Time"] < 10000
            print(
                json.dumps(
                    dict(
                        monitor_plan=profile,
                        analyzed=analyzed,
                        mode=mode,
                        ms=result["Execution Time"],
                        blocks=result["Plan"]["Shared Hit Blocks"],
                        scans=scans,
                    )
                ),
                flush=True,
            )


def explain_publication_reads(db, reader, web, w, project, src, monitor, version, run, profile):
    decision, member = db.execute(
        """SELECT r.decision_id,h.version_id FROM monitor_run r JOIN monitor_reuse h
           ON (h.workspace_id,h.run_id)=(r.workspace_id,r.decision_id)
           WHERE r.id=%s ORDER BY h.version_id LIMIT 1""",
        (run,),
    ).fetchone()
    request = ask(web, w, "source", src, "export")
    with psycopg.connect(user="rs_retention", autocommit=True) as owner:
        owner.execute("SELECT set_config('rs.export_request',%s,false)", (request["id"],))
        queries = (
            (
                "catalog",
                reader,
                "SELECT monitor_page(%s,%s,%s,NULL,NULL,'catalog',0,NULL)",
                (w, project, src),
            ),
            (
                "detail",
                reader,
                "SELECT monitor_page(%s,%s,%s,%s,%s,'run',0,%s)",
                (w, project, src, monitor, version, run),
            ),
            ("manifest", db, "SELECT monitor_document(%s,%s)", (w, decision)),
            (
                "owner-provenance",
                owner,
                """SELECT row_to_json(r)::text FROM
              (SELECT * FROM monitor_reuse ORDER BY run_id,version_id) r""",
                (),
            ),
        )
        assert owner.execute(
            "SELECT count(*) FROM monitor_reuse WHERE (workspace_id,run_id,version_id)=(%s,%s,%s)",
            (w, decision, member),
        ).fetchone() == (1,)
        for analyzed in (False, True):
            if analyzed:
                db.execute(
                    "ANALYZE monitor,monitor_run,monitor_reuse,monitor_receipt,decision_binding,decision_row"
                )
            for mode in ("force_generic_plan", "force_custom_plan"):
                for label, conn, query, params in queries:
                    with conn.transaction():
                        conn.execute("SET LOCAL statement_timeout=10000")
                        conn.execute("SET LOCAL random_page_cost=20")
                        conn.execute("SET LOCAL plan_cache_mode=" + mode)
                        plan = conn.execute(
                            "EXPLAIN (ANALYZE,BUFFERS,SETTINGS,FORMAT JSON) " + query,
                            params,
                            prepare=True,
                        ).fetchone()[0][0]
                    assert plan["Execution Time"] < 10000
                    if label == "owner-provenance":
                        assert plan["Plan"]["Actual Rows"] == 19000
                        nodes = [plan["Plan"]]
                        while nodes:
                            node = nodes.pop()
                            nodes.extend(node.get("Plans", []))
                            if node.get("Relation Name") == "decision_binding":
                                assert node["Actual Loops"] <= 4
                    print(
                        json.dumps(
                            dict(
                                monitor_operation=label,
                                profile=profile,
                                mode=mode,
                                analyzed=analyzed,
                                ms=plan["Execution Time"],
                                blocks=plan["Plan"]["Shared Hit Blocks"],
                            )
                        ),
                        flush=True,
                    )


@pytest.mark.parametrize(
    "profile",
    ["small"]
    + (["repeated-10k", "diverse-4mib-10k"] if os.getenv("RS_MEASURE_MONITORS") == "1" else []),
)
def test_monitor_resource(db, tmp_path, key, profile):  # noqa: F811
    with (
        cabinet(db, tmp_path, key, definition=definitions()["queue"]) as (
            s,
            reader,
            _,
            root,
            web,
            p,
        ),
        worker.connect() as conn,
    ):
        w, src, _, aspect, version = s
        if profile == "small":
            from operational.tests.test_deliveries import csv

            inputs = [csv("a"), csv("b")]
        else:
            for table in (
                "snapshot",
                "snapshot_member",
                "review_version",
                "review_identity",
                "import_row",
                "monitor",
                "monitor_run",
                "monitor_reuse",
                "monitor_receipt",
                "decision_binding",
                "decision_row",
            ):
                db.execute(f"ALTER TABLE {table} SET (autovacuum_enabled=false)")
            inputs = list(resource_pair(tmp_path, profile))
        args = [
            "--workspace",
            str(w),
            "--source",
            str(src),
            "--object-root",
            str(root),
            "--coverage-passport",
            str(tmp_path / "coverage"),
        ]
        saved = reader.execute(
            "SELECT monitor_save(%s,%s,%s,NULL,NULL,%s,%s,'resource',1,1,'accepted_in_delivery',false)",
            (w, p, src, aspect, version),
        ).fetchone()[0]
        m, v = saved["monitor_id"], saved["version_id"]

        def admit(argv):
            result = call([*args, *argv, "--apply"])
            file = Path(argv[argv.index("--input") + 1])
            db.execute(
                """INSERT INTO browser_admission(workspace_id,source_id,checksum,evidence_allowed,candidate_allowed,decision_allowed,monitor_allowed)
                       VALUES (%s,%s,%s,true,true,true,true) ON CONFLICT DO NOTHING""",
                (w, src, hashlib.sha256(file.read_bytes()).hexdigest()),
            )
            return result["snapshot_id"]

        a = admit(inputs[0])
        c_args = inputs[0].copy()
        c_args[c_args.index("--delivery-id") + 1] = str(uuid4())
        c = admit(c_args)
        b = admit(inputs[1])
        if profile != "small":
            estimate = db.execute(
                "EXPLAIN (FORMAT JSON) SELECT * FROM live_job(%s,%s,%s)", (w, uuid4(), uuid4())
            ).fetchone()[0][0]["Plan"]
            assert estimate["Plan Rows"] == 1
            explain_delta(db, w, src, a, b, profile)
        samples = []

        def execute(snap, tag, parent=None, ordinary=False):
            tic, cpu = monotonic(), process_time()
            if ordinary:
                code, did = enqueue(reader, (w, src, snap, aspect, version))
                assert code == 202
                rid = None
            else:
                res = reader.execute(
                    "SELECT monitor_start(%s,%s,%s,%s,%s,%s,%s,%s)",
                    (w, p, src, m, v, snap, parent, uuid4()),
                ).fetchone()[0]
                assert res["code"] == 202, res
                rid, did = res["run_id"], res["decision_run_id"]
            job = conn.execute("SELECT * FROM claim_job()").fetchone()
            assert str(job[1]) == str(did)
            outcome = worker.process(conn, job, Event())
            assert outcome == "succeeded", db.execute(
                "SELECT reason FROM analysis_run WHERE id=%s", (did,)
            ).fetchone()
            wall = monotonic() - tic
            scope = (w, src, snap, aspect, version)
            first = page(reader, scope, did)
            latency = []
            for offset in (0, 0, max(0, first["filtered_total"] - 25)):
                start = monotonic()
                section = page(reader, scope, did, skip=offset)
                latency.append(
                    (monotonic() - start, len(json.dumps(section, ensure_ascii=False).encode()))
                )
                assert latency[-1][0] < 12 and latency[-1][1] <= 65536
            samples.append(
                dict(
                    profile=profile,
                    tag=tag,
                    wall_s=wall,
                    parent_cpu_s=process_time() - cpu,
                    rows_sha=first["rows_sha256"],
                    evaluated=first["summary"]["N_evaluated"],
                    provenance_bytes=int(
                        db.execute(
                            "SELECT coalesce(sum(pg_column_size(h)),0) FROM monitor_reuse h WHERE run_id=%s",
                            (did,),
                        ).fetchone()[0]
                    ),
                    accepted=first["summary"]["N_accepted"],
                    eligible=first["summary"]["N_eligible"],
                    page_seconds_bytes=latency,
                    artifact_bytes=db.execute(
                        "SELECT size_bytes FROM artifact WHERE run_id=%s", (did,)
                    ).fetchone()[0],
                )
            )
            return rid, first

        first_id, first = execute(a, "full-A")
        _, control = execute(b, "independent-full-B", ordinary=True)
        rid, inc = execute(b, "incremental-B", first_id)
        assert inc["rows_sha256"] == control["rows_sha256"] and inc["summary"] == control["summary"]
        _, identical = execute(c, "stable-repeat", first_id)
        assert identical["rows_sha256"] == first["rows_sha256"]
        if profile != "small":
            receipt = db.execute(
                "SELECT document FROM monitor_receipt WHERE document->>'run_id'=%s", (rid,)
            ).fetchone()[0]
            assert receipt["categories"] == dict(
                unchanged_version=9000,
                changed_version=400,
                newly_observed=400,
                not_observed_in_target=600,
                unlinked_observation=200,
            )
            assert receipt["reused_eligible"] == 9000 and receipt["computed_eligible"] == 1000
            explain_publication_reads(db, reader, web, w, p, src, m, v, rid, profile)
        print(json.dumps({"monitor_measurements": samples}), flush=True)
