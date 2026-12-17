"""Deterministic ZIP delivery into operator-verified private owner custody on Linux."""

import hashlib
import json
import os
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from operational.delivery_objects import encoded, object_directory, open_object, private_directory
from operational.import_delivery import FORMAT, verify_snapshot
from operational.retention import (
    exclusive,
    one,
    request,
    require,
    root_binding,
    scope,
    verify_catalog,
)
from reviewscope.access.ledger import gate

LIMIT = 256 * 1024 * 1024
TABLES = {
    "workspace": "id",
    "retention_policy": "source_id,class",
    "client_project": "id",
    "location": "project_id,id",
    "source": "id",
    "source_location": "source_id,external_place_id",
    "import_batch": "source_id,id",
    "review_identity": "source_id,id",
    "review_version": "source_id,id",
    "import_row": "source_id,batch_id,position",
    "snapshot": "id",
    "snapshot_member": "snapshot_id,version_id",
    "analysis_run": "id",
    "artifact": "id",
}
RUN_FIELDS = """workspace_id,id,snapshot_id,engine_version,model_version,definition_version,
created_at,finished_at,status,output_artifact_id,job_kind,attempt,stage,processed,total,reason"""


def export(conn, rid, root, handoff):
    private_directory(handoff)
    require(not handoff.is_relative_to(root) and not root.is_relative_to(handoff), "handoff_scope")
    with exclusive(conn):
        with conn.cursor() as cur:
            gate(cur)
        q = request(conn, rid)
        w, k, t = scope(q)
        require(q["action"] == "export", "request_unavailable")
        # A completed selection is delivered once. The owner can verify/retrieve that same archive.
        name = str(rid) + ".zip"
        if q["state"] == "completed":
            require(one(conn, "SELECT retention_current_owner(%s)", (rid,)), "owner_required")
            with os.fdopen(
                os.open(handoff / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
            ) as f:
                require(
                    hashlib.file_digest(f, "sha256").hexdigest() == q["report"]["archive_sha256"],
                    "handoff_mismatch",
                )
            return q["report"]
        require(one(conn, "SELECT retention_eligible(%s)", (rid,)), "owner_required")
        root_binding(conn, w, root)
        conn.execute("SELECT set_config('rs.export_request',%s,true)", (str(rid),))
        conn.execute("SET LOCAL TIME ZONE 'UTC'")
        plan = one(conn, "SELECT retention_preview(%s,%s,%s)", scope(q))
        require(plan == q["report"], "preview_changed")
        verify_catalog(conn)
        visible = {str(a): size for a, size in conn.execute("SELECT id,size_bytes FROM artifact")}
        refs = [row for row in plan["references"] if row[2] != "artifact" or row[1] in visible]
        directory = object_directory(root, w, create=False) if refs else None
        for source, batch in conn.execute(
            "SELECT source_id,batch_id FROM snapshot WHERE filters->>'format'=%s ORDER BY id",
            (FORMAT,),
        ):
            verify_snapshot(conn, (w, source), batch, directory)
        omissions = [
            "credentials_and_sessions",
            "operator_authorizations",
            "service_diagnostics",
            "backups",
            "external_downloads",
            "ml_index_cache_not_applicable",
        ]
        if len(refs) != len(plan["references"]):
            omissions.append("revoked_artifacts")
        if one(conn, "SELECT EXISTS(SELECT FROM import_batch WHERE delivery IS NULL)"):
            omissions.append("legacy_position_journal_and_configuration_unavailable")
        manifest = {
            "version": "owner-export-1",
            "request_id": str(rid),
            "selection": [str(w), k, str(t)],
            "references": refs,
            "omitted": omissions,
            "entries": {},
        }
        total = 0
        with (
            os.fdopen(os.open(handoff, os.O_TMPFILE | os.O_RDWR, 0o600), "w+b") as spool,
            ZipFile(spool, "w", ZIP_STORED) as archive,
        ):

            def member(path, chunks):
                nonlocal total
                sha = hashlib.sha256()
                count = 0
                with archive.open(ZipInfo(path), "w") as out:
                    for chunk in chunks:
                        total += len(chunk)
                        require(total <= LIMIT, "export_limit")
                        out.write(chunk)
                        sha.update(chunk)
                        count += len(chunk)
                return {"bytes": count, "sha256": sha.hexdigest()}

            tables = dict(TABLES)
            if one(conn, "SELECT to_regclass('public.browser_delivery') IS NOT NULL"):
                tables["browser_delivery"] = "source_id,id"
                omissions.extend(
                    ["browser_admission_authorizations", "browser_confirmation_credentials"]
                )
            if one(conn, "SELECT to_regclass('public.aspect_version') IS NOT NULL"):
                manifest["version"] = "owner-export-2"
                tables.update(aspect="project_id,aspect_id", aspect_version="project_id,aspect_id,version_no")
                if k == "source":
                    omissions.append("project_definitions_outside_source_scope")
            if one(conn, "SELECT to_regclass('public.decision_row') IS NOT NULL"):
                tables.update(decision_binding="run_id", decision_row="run_id,version_id")
            if one(conn, "SELECT to_regclass('public.human_review_event') IS NOT NULL"):
                tables.update(
                    human_review_event="run_id,version_id,sequence",
                    human_review_plan="run_id,id",
                    human_plan_member="run_id,plan_id,ordinal",
                    human_review_result="run_id,id",
                    human_result_member="run_id,result_id,version_id",
                )
                omissions.append("human_review_request_keys")
            if one(conn, "SELECT to_regclass('public.relation_result') IS NOT NULL"):
                tables.update(relation_result="snapshot_id,id", relation_pair="snapshot_id,result_id,left_id,right_id")
                omissions.append("relation_request_keys")
            if one(conn, "SELECT to_regclass('public.topic_result') IS NOT NULL"):
                tables.update(topic_result="snapshot_id,result_id", topic_input="snapshot_id,result_id,version_id",
                              topic_candidate="snapshot_id,result_id,id", topic_event="snapshot_id,result_id,id",
                              topic_history="snapshot_id,result_id,id")
                omissions.append("topic_request_keys")
            if one(conn, "SELECT to_regclass('public.monitor') IS NOT NULL"):
                tables.update(monitor="monitor_id", monitor_version="monitor_id,version_no", monitor_archive="monitor_id",
                              monitor_run="created_at,id", monitor_receipt="run_id", monitor_reuse="run_id,version_id")
            if one(conn, "SELECT to_regclass('public.period_comparison') IS NOT NULL"):
                tables["period_comparison"] = "created_at,id"
                omissions.append("comparison_request_keys")
            for table, order in tables.items():
                run_fields = RUN_FIELDS
                if table == "analysis_run" and one(
                    conn,
                    "SELECT EXISTS(SELECT FROM pg_attribute WHERE attrelid='analysis_run'::regclass AND attname='candidate_params' AND NOT attisdropped)",
                ):
                    run_fields += ",candidate_params"
                fields = {
                    "relation_result": "workspace_id,source_id,snapshot_id,id,actor,run_id,revision_id,manifest,digest",
                    "human_review_event": "workspace_id,run_id,version_id,id,sequence,previous_id,actor,created_at,action,outcome,reason,spans,selection,plan_id,machine,content_sha256,text_sha256",
                    "human_review_plan": "workspace_id,run_id,id,actor,created_at,seed,requested,eligible,size,algorithm,digest",
                    "human_plan_member": "workspace_id,run_id,plan_id,version_id,ordinal",
                    "human_review_result": "workspace_id,run_id,id,actor,created_at,algorithm,digest,manifest_sha256,rows_sha256,artifact_sha256,summary",
                    "human_result_member": "workspace_id,run_id,result_id,version_id,event_id",
                    "decision_binding": "workspace_id,run_id,project_id,source_id,snapshot_id,aspect_id,version_id,digest,profile,threshold_set,profile_sha256,manifest",
                    "decision_row": 'workspace_id,run_id,snapshot_id,version_id,content_sha256,text_sha256,outcome,"start","end",counter_start,counter_end,score,reason',
                    "workspace": "id,name,state,created_at",
                    "analysis_run": run_fields,
                    "period_comparison": "workspace_id,project_id,source_id,monitor_id,id,created_at,created_by,document,digest",
                    "aspect": "workspace_id,project_id,aspect_id,current_no,created_by,created_at,archived_by,archived_at",
                    "aspect_version": "workspace_id,project_id,aspect_id,version_id,version_no,payload,digest,origin,created_by,created_at",
                    "browser_delivery": "workspace_id,id,source_id,fmt,locations,checksum,fingerprint,diagnostics,expires_at,snapshot_id",
                }.get(table, "*")
                with conn.cursor(name="export_rows") as cur:
                    cur.itersize = 64
                    cur.execute(
                        f"SELECT row_to_json(r)::text FROM (SELECT {fields} FROM {table} ORDER BY {order}) r"
                    )
                    path = "rows/" + table + ".jsonl"
                    manifest["entries"][path] = member(
                        path, ((line + "\n").encode() for (line,) in cur)
                    )
            for sha in sorted({row[3] for row in refs}):
                with open_object(directory, sha) as f:
                    path = "objects/" + sha
                    item = member(path, iter(lambda: f.read(65536), b""))
                    require(item["sha256"] == sha, "checksum_mismatch")
                    manifest["entries"][path] = item
            for _, parent, kind, sha in refs:
                if kind == "artifact":
                    require(
                        manifest["entries"]["objects/" + sha]["bytes"] == visible[parent],
                        "size_mismatch",
                    )
            raw = encoded(manifest)
            member("manifest.json", [raw])
            archive.close()
            spool.flush()
            os.fsync(spool.fileno())
            spool.seek(0)
            checksum = hashlib.file_digest(spool, "sha256").hexdigest()
            result = {
                "archive_sha256": checksum,
                "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": spool.seek(0, os.SEEK_END),
                "custody": "external_uncontrolled",
            }
            # O_TMPFILE has no visible partial filename, even if the exporter dies.
            fd = os.open(handoff, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                try:
                    os.link(
                        f"/proc/self/fd/{spool.fileno()}", name, dst_dir_fd=fd, follow_symlinks=True
                    )
                except FileExistsError:
                    with os.fdopen(
                        os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
                    ) as old:
                        require(
                            hashlib.file_digest(old, "sha256").hexdigest() == checksum,
                            "handoff_conflict",
                        )
                os.fsync(fd)
            finally:
                os.close(fd)
        conn.execute(
            "UPDATE retention_request SET state='completed',report=%s::jsonb WHERE id=%s",
            (json.dumps(result), rid),
        )
        return result
