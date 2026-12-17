-- Calendar comparisons never enqueue work or materialize review text.
CREATE TABLE period_comparison (
 workspace_id uuid NOT NULL, project_id uuid NOT NULL, source_id uuid NOT NULL, monitor_id uuid NOT NULL,
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), created_by uuid NOT NULL REFERENCES principal,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(), request_key uuid NOT NULL,
 a_run uuid NOT NULL REFERENCES monitor_run(id) ON DELETE CASCADE,
 b_run uuid NOT NULL REFERENCES monitor_run(id) ON DELETE CASCADE,
 document jsonb NOT NULL, digest text GENERATED ALWAYS AS (topic_hash(document)) STORED,
 UNIQUE(workspace_id,request_key),
 FOREIGN KEY(workspace_id,project_id,source_id,monitor_id) REFERENCES monitor ON DELETE CASCADE,
 CHECK(a_run=(document#>>'{a,run_id}')::uuid AND b_run=(document#>>'{b,run_id}')::uuid)
);
CREATE INDEX period_history ON period_comparison(monitor_id,created_at DESC,id);
CREATE TRIGGER immutable_rows BEFORE UPDATE OR DELETE ON period_comparison FOR EACH ROW EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER immutable_table BEFORE TRUNCATE ON period_comparison FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();

CREATE FUNCTION period_flags(label decision_outcome)
RETURNS TABLE(complaint boolean,mention boolean,uncertain boolean)
LANGUAGE sql IMMUTABLE AS $$
 SELECT label IN ('complaint','mixed'),
 label IN ('complaint','mixed','denial','positive','neutral','unclear'),
 label IN ('unclear','topic_uncertain')
$$;

CREATE FUNCTION period_rows(w uuid,r uuid,z text,lo date,hi date)
RETURNS TABLE(vid uuid,identity_id uuid,place text,day date,bucket text,outcome decision_outcome,
 anonymous boolean,rules text,complaint boolean,mention boolean,uncertain boolean)
LANGUAGE sql STABLE AS $$
 SELECT v.id,i.id,v.external_place_id::text,d.day,
 CASE WHEN x.outcome='excluded_blank' THEN 'blank'
      WHEN d.day>=lo AND d.day<hi THEN 'inside'
      WHEN d.day IS NOT NULL THEN 'outside'
      WHEN v.metadata#>>'{event,kind}'='missing' THEN 'missing'
      WHEN v.metadata->>'event_basis' IS DISTINCT FROM 'published' THEN 'other'
      WHEN v.metadata#>>'{event,kind}'='invalid' THEN 'invalid' ELSE 'local' END,
 x.outcome,i.external_review_id IS NULL,
 topic_hash(jsonb_build_array(v.normalization_version,v.metadata->>'rules',v.metadata->>'event_basis')),
 flags.*
 FROM decision_row x JOIN snapshot_member sm USING(workspace_id,source_id,snapshot_id,version_id)
 JOIN review_version v ON (v.workspace_id,v.source_id,v.id)=(w,x.source_id,x.version_id) AND v.content_sha256=x.content_sha256
 -- Constrain the primary-key probe even with stale statistics after a large load.
 JOIN LATERAL (SELECT id,external_review_id FROM review_identity
   WHERE (workspace_id,source_id,id)=(w,v.source_id,v.identity_id) LIMIT 1) i ON true
 CROSS JOIN LATERAL period_flags(x.outcome) flags
 CROSS JOIN LATERAL (SELECT CASE WHEN v.metadata->>'event_basis'='published'
   THEN coalesce(v.published_date,(v.published_at AT TIME ZONE z)::date) END AS day) d
 WHERE (x.workspace_id,x.run_id)=(w,r)
$$;

CREATE FUNCTION period_metrics(n bigint,c bigint,m bigint,u bigint,undated bigint,eligible bigint)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
 SELECT jsonb_build_object('n',n,'c',c,'m',m,'u',u,'eligible',eligible,'undated',undated,
  'missing_share',undated::numeric/nullif(eligible,0),'share',c::numeric/nullif(n,0),
  'among_mentions',c::numeric/nullif(m,0),'abstention',u::numeric/nullif(n,0),
  'defined',(n-u)::numeric/nullif(n,0),'upper_share',(c+u)::numeric/nullif(n,0),
  'small',n BETWEEN 1 AND 29)
$$;

CREATE FUNCTION period_totals(groups jsonb,places text[]) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
 WITH points AS (
 SELECT * FROM jsonb_to_recordset(groups) g(place text,n int,c int,m int,u int,accepted int,blank int,
 missing int,invalid int,other int,local_time int,outside int,anonymous int,versions_sha256 text)
 WHERE places IS NULL OR place=ANY(places)
 ), t AS (
 SELECT coalesce(sum(n),0) n,coalesce(sum(c),0) c,coalesce(sum(m),0) m,coalesce(sum(u),0) u,
 coalesce(sum(accepted),0) accepted,coalesce(sum(blank),0) blank,coalesce(sum(outside),0) outside,
 coalesce(sum(missing),0) missing,coalesce(sum(invalid),0) invalid,coalesce(sum(other),0) other,
 coalesce(sum(local_time),0) local_time,coalesce(sum(anonymous),0) anonymous FROM points)
 SELECT to_jsonb(t)||period_metrics(n,c,m,u,missing+invalid+other+local_time,accepted-blank)
 FROM t
$$;

CREATE FUNCTION period_side(w uuid,rr uuid,z text,lo date,hi date,h uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' AS $$
DECLARE result jsonb; spec jsonb; passport jsonb; observed jsonb; batch import_batch; receipt jsonb;
 decision uuid; human jsonb; groups jsonb; totals jsonb; declared text[]; problems text[]:='{}';
 rules text; finish timestamptz:=hi::timestamp AT TIME ZONE z;
BEGIN
 SELECT jsonb_build_object('run_id',rr,'decision',b.run_id,'source',mr.source_id,'snapshot',sn.id,
  'monitor_version',mv.version_id,'version_no',mv.version_no,'monitor_digest',mv.digest,
  'receipt_sha256',q.digest,'receipt',q.document,'artifact_sha256',ar.checksum,
  'start',lo,'end',hi,'days',hi-lo,'observed',sn.filters->'observed_at'),
 (mv.payload-'name')||jsonb_build_object('engine',j.engine_version,'definition',j.definition_version,
  'model',j.model_version,'runtime',b.manifest->'runtime'),b.run_id,q.document,sn.filters->'observed_at'
 INTO result,spec,decision,receipt,observed
 FROM monitor_run mr JOIN monitor_version mv USING(version_id)
 JOIN decision_binding b ON (b.workspace_id,b.run_id)=(w,mr.decision_id)
 JOIN monitor_receipt q ON (q.workspace_id,q.run_id)=(w,b.run_id)
 JOIN snapshot sn ON (sn.workspace_id,sn.source_id,sn.id)=(w,mr.source_id,mr.snapshot_id)
 JOIN analysis_run j ON (j.workspace_id,j.id)=(w,b.run_id)
 JOIN artifact ar ON (ar.workspace_id,ar.run_id,ar.id)=(w,j.id,j.output_artifact_id)
 WHERE (mr.workspace_id,mr.id)=(w,rr) AND j.status='succeeded' AND ar.storage_state='available'
 AND (sn.manifest_sha256,sn.duckdb_sha256)=(mr.manifest_sha,mr.snapshot_sha)
 AND (mv.aspect_id,mv.aspect_version_id,mv.aspect_digest,mv.payload->>'profile',mv.payload->>'profile_sha256',
 mv.payload->>'threshold_set')=(b.aspect_id,b.version_id,b.digest,b.profile,b.profile_sha256,b.threshold_set)
 AND (q.document->>'run_id',q.document->>'monitor_digest',q.document->>'rows_sha256',q.document->'runtime')
 =(rr::text,mv.digest,b.manifest->>'rows_sha256',b.manifest->'runtime');
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT i.* INTO STRICT batch FROM import_batch i JOIN snapshot sn ON (sn.workspace_id,sn.source_id,sn.batch_id)=(w,i.source_id,i.id)
 WHERE i.workspace_id=w AND sn.id=(result->>'snapshot')::uuid AND i.file_sha256=receipt->>'file_sha256';
 passport:=batch.delivery->'coverage_passport';
 IF h IS NOT NULL THEN
  SELECT jsonb_build_object('id',id,'digest',digest) INTO STRICT human FROM human_review_result
   WHERE (workspace_id,run_id,id)=(w,decision,h);
 END IF;
 IF passport->>'coverage' IS DISTINCT FROM 'full' THEN problems:=array_append(problems,'coverage'); END IF;
 IF nullif(btrim(passport->>'basis'),'') IS NULL OR coalesce(passport->>'mode','') NOT IN ('period','cumulative')
 THEN problems:=array_append(problems,'basis'); END IF;
 IF (batch.covered_from<=lo::timestamp AT TIME ZONE z AND batch.covered_until>=finish) IS NOT TRUE
 THEN problems:=array_append(problems,'bounds'); END IF;
 IF (batch.received_at>=finish AND observed->>'kind'='instant' AND (observed->>'value')::timestamptz>=finish
     AND batch.received_at>=(observed->>'value')::timestamptz
     AND (batch.covered_until IS NULL OR batch.covered_until<=(observed->>'value')::timestamptz)) IS NOT TRUE
 THEN problems:=array_append(problems,'as_of'); END IF;

 IF jsonb_typeof(passport#>'{filters,places}')='array' THEN
  SELECT array_agg(item#>>'{}' ORDER BY item#>>'{}') INTO declared
  FROM jsonb_array_elements(passport#>'{filters,places}') item
  HAVING bool_and(jsonb_typeof(item)='string') AND count(*)=count(DISTINCT item);
 END IF;
 WITH per_point AS (
  SELECT place,count(*) accepted,count(*) FILTER(WHERE bucket='blank') blank,
  count(*) FILTER(WHERE bucket='inside') n,count(*) FILTER(WHERE bucket='inside' AND complaint) c,
  count(*) FILTER(WHERE bucket='inside' AND mention) m,count(*) FILTER(WHERE bucket='inside' AND uncertain) u,
  count(*) FILTER(WHERE bucket='missing') missing,count(*) FILTER(WHERE bucket='invalid') invalid,
  count(*) FILTER(WHERE bucket='other') other,count(*) FILTER(WHERE bucket='local') local_time,
  count(*) FILTER(WHERE bucket='outside') outside,count(*) FILTER(WHERE bucket='inside' AND anonymous) anonymous,
  topic_hash(coalesce(jsonb_agg(vid ORDER BY vid) FILTER(WHERE bucket='inside'),'[]')) versions_sha256,
  min(x.rules) min_rule,max(x.rules) max_rule FROM period_rows(w,decision,z,lo,hi) x GROUP BY place
 )
 SELECT jsonb_agg(to_jsonb(g)-'min_rule'-'max_rule' ORDER BY place),
 CASE WHEN min(min_rule)=max(max_rule) THEN min(min_rule) END INTO groups,rules FROM per_point g;
 groups:=coalesce(groups,'[]');
 totals:=period_totals(groups,NULL);
 IF (totals->>'accepted')::bigint<>batch.accepted_count OR totals->'eligible'<>receipt->'eligible'
 OR (SELECT count(*) FROM decision_row WHERE workspace_id=w AND run_id=decision)<>batch.accepted_count THEN RETURN NULL; END IF;
 IF declared IS NULL OR EXISTS(SELECT FROM jsonb_array_elements(groups) g WHERE NOT (g->>'place'=ANY(declared)))
 OR cardinality(declared)<>(SELECT count(*) FROM source_location WHERE workspace_id=w AND source_id=batch.source_id AND external_place_id=ANY(declared))
 THEN declared:=NULL; problems:=array_append(problems,'places'); END IF;
 RETURN result||jsonb_build_object('passport',passport,'batch',batch.id,'registered',batch.registered_at,
 'balance',jsonb_build_object('input',batch.input_count,'accepted',batch.accepted_count,'quarantine',batch.rejected_count,
 'duplicates',batch.confirmed_duplicate_count,'eligible',totals->'eligible','blank',totals->'blank'),
 'human',human,'spec',spec,'rules',rules,'declared',declared,'groups',groups,'original',totals,'problems',problems);
END $$;
CREATE FUNCTION period_change(a jsonb,b jsonb) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
 SELECT jsonb_build_object('count',(b->>'c')::int-(a->>'c')::int,
 'pp',100*((b->>'c')::numeric*(a->>'n')::numeric-(a->>'c')::numeric*(b->>'n')::numeric)
 /nullif((a->>'n')::numeric*(b->>'n')::numeric,0))
$$;

CREATE FUNCTION period_build(w uuid,params jsonb,ha uuid,hb uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE z text:=params->>'zone'; shared boolean:=(params->>'common')::boolean;
 a1 date:=(params->>'a1')::date; a2 date:=(params->>'a2')::date;
 b1 date:=(params->>'b1')::date; b2 date:=(params->>'b2')::date;
 a jsonb:=period_side(w,(params->>'ra')::uuid,z,a1,a2,ha);
 b jsonb:=period_side(w,(params->>'rb')::uuid,z,b1,b2,hb);
 reasons text[]:='{}'; common text[]; selected text[]; lhs jsonb; rhs jsonb; change jsonb; weights boolean;
BEGIN
 IF a IS NULL OR b IS NULL THEN RETURN NULL; END IF;
 IF a->'problems'<>'[]' OR b->'problems'<>'[]' THEN reasons:=array_append(reasons,'passport'); END IF;
 IF a->'snapshot'=b->'snapshot' AND a#>>'{passport,mode}' IS DISTINCT FROM 'cumulative'
 THEN reasons:=array_append(reasons,'cumulative'); END IF;
 IF a->'spec'<>b->'spec' THEN reasons:=array_append(reasons,'profile'); END IF;
 IF a->>'rules' IS NULL OR a->'rules'<>b->'rules' THEN reasons:=array_append(reasons,'normalization'); END IF;
 IF nullif(a#>'{passport,filters}','null')-'places' IS DISTINCT FROM nullif(b#>'{passport,filters}','null')-'places'
 THEN reasons:=array_append(reasons,'filters'); END IF;
 IF a->'declared'<>'null' AND b->'declared'<>'null' THEN
  SELECT array_agg(item ORDER BY item) INTO common FROM jsonb_array_elements_text(a->'declared') item
    WHERE (b->'declared') ? item;
  IF common IS NULL THEN reasons:=array_append(reasons,'disjoint');
  ELSIF shared THEN selected:=common;
  ELSIF a->'declared'<>b->'declared' THEN reasons:=array_append(reasons,'composition'); END IF;
 END IF;
 IF shared AND selected IS NULL THEN RETURN NULL; END IF;
 lhs:=period_totals(a->'groups',selected); rhs:=period_totals(b->'groups',selected);
 IF a->'snapshot'<>b->'snapshot' AND EXISTS(
  SELECT identity_id FROM period_rows(w,(a->>'decision')::uuid,z,a1,a2)
  WHERE bucket='inside' AND NOT anonymous AND (selected IS NULL OR place=ANY(selected))
  INTERSECT
  SELECT identity_id FROM period_rows(w,(b->>'decision')::uuid,z,b1,b2)
  WHERE bucket='inside' AND NOT anonymous AND (selected IS NULL OR place=ANY(selected)))
 THEN reasons:=array_append(reasons,'overlap'); END IF;
 IF lhs->>'n'='0' OR rhs->>'n'='0' THEN reasons:=array_append(reasons,'empty');
 ELSE
  SELECT EXISTS(SELECT FROM jsonb_to_recordset(a->'groups') l(place text,n int)
   FULL JOIN jsonb_to_recordset(b->'groups') r(place text,n int) USING(place)
   WHERE (selected IS NULL OR place=ANY(selected))
   AND coalesce(l.n,0)::bigint*(rhs->>'n')::int<>coalesce(r.n,0)::bigint*(lhs->>'n')::int) INTO weights;
 END IF;
 IF cardinality(reasons)=0 THEN change:=period_change(lhs,rhs); END IF;
 RETURN jsonb_build_object('algorithm','publication-1','params',params,'common_places',common,
  'a',a||jsonb_build_object('selected',lhs,'excluded',(a#>>'{original,n}')::int-(lhs->>'n')::int),
  'b',b||jsonb_build_object('selected',rhs,'excluded',(b#>>'{original,n}')::int-(rhs->>'n')::int),
  'reasons',reasons,'change',change,'weights_changed',weights);
END $$;

-- Lock the union once in canonical order, including all ancestors on both sides.
CREATE FUNCTION period_access(w uuid,m uuid,ra uuid,rb uuid,ha uuid,hb uuid)
RETURNS boolean LANGUAGE plpgsql SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE x monitor_run; h uuid; seen int:=0;
BEGIN
 PERFORM FROM monitor_run mr CROSS JOIN LATERAL monitor_lineage(w,mr.decision_id) l
 JOIN snapshot sn ON (sn.workspace_id,sn.source_id,sn.id)=(w,l.source_id,l.snapshot_id)
 JOIN import_batch b ON (b.workspace_id,b.source_id,b.id)=(w,l.source_id,sn.batch_id)
 JOIN browser_admission a ON (a.workspace_id,a.source_id,a.checksum)=(w,l.source_id,b.file_sha256)
 WHERE (mr.workspace_id,mr.monitor_id)=(w,m) AND mr.id IN (ra,rb)
 ORDER BY a.source_id,a.checksum FOR SHARE OF a;
 FOR x IN SELECT * FROM monitor_run WHERE workspace_id=w AND monitor_id=m AND id IN (ra,rb) LOOP
  seen:=seen+1;
  IF NOT monitor_job_allowed(w,x.decision_id) THEN RETURN false; END IF;
  h:=CASE WHEN x.id=ra THEN ha ELSE hb END;
  IF h IS NOT NULL AND NOT human_scope(w,x.source_id,x.snapshot_id,x.decision_id,false) THEN RETURN false; END IF;
 END LOOP;
 RETURN seen=CASE WHEN ra=rb THEN 1 ELSE 2 END;
END $$;

CREATE FUNCTION period_prepare(w uuid,p uuid,src uuid,m uuid,ra uuid,rb uuid,a1 date,a2 date,b1 date,b2 date,
 z text,shared boolean,k uuid,expected text) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' SET datestyle='ISO, YMD' AS $$
DECLARE params jsonb; doc jsonb; saved period_comparison; ha uuid; hb uuid;
BEGIN
 IF k IS NOT NULL AND job_writer(w)<>200 THEN RETURN NULL; END IF;
 IF NOT monitor_scope(w,p,src) OR NOT EXISTS(SELECT FROM monitor WHERE
 (workspace_id,project_id,source_id,monitor_id)=(w,p,src,m)) THEN RETURN NULL; END IF;
 IF (a1<a2 AND a2<=b1 AND b1<b2 AND isfinite(a1) AND isfinite(b2) AND z IN ('UTC','Europe/Moscow')) IS NOT TRUE
 OR shared IS NULL THEN RETURN jsonb_build_object('code',422,'reason','invalid_windows'); END IF;
 params:=jsonb_build_object('ra',ra,'rb',rb,'a1',a1,'a2',a2,'b1',b1,'b2',b2,'zone',z,'common',shared);
 IF NOT period_access(w,m,ra,rb,NULL,NULL) THEN RETURN NULL; END IF;
 IF k IS NOT NULL THEN
  SELECT * INTO saved FROM period_comparison WHERE workspace_id=w AND request_key=k;
  IF FOUND THEN
   IF (saved.monitor_id,saved.created_by,saved.document->'params',saved.digest) IS DISTINCT FROM (m,access_actor(),params,expected)
   THEN RETURN jsonb_build_object('code',409,'reason','key_conflict'); END IF;
   IF NOT period_access(w,m,ra,rb,(saved.document#>>'{a,human,id}')::uuid,(saved.document#>>'{b,human,id}')::uuid)
   THEN RETURN NULL; END IF;
   RETURN jsonb_build_object('code',200,'id',saved.id,'digest',saved.digest);
  END IF;
 END IF;
 -- Bind the last visible immutable manual result. Never merge its labels into machine counts.
 SELECT h.id INTO ha FROM monitor_run x JOIN human_review_result h ON (h.workspace_id,h.run_id)=(w,x.decision_id)
 WHERE x.id=ra AND human_scope(w,src,x.snapshot_id,x.decision_id,false) ORDER BY h.created_at DESC,h.id LIMIT 1;
 SELECT h.id INTO hb FROM monitor_run x JOIN human_review_result h ON (h.workspace_id,h.run_id)=(w,x.decision_id)
 WHERE x.id=rb AND human_scope(w,src,x.snapshot_id,x.decision_id,false) ORDER BY h.created_at DESC,h.id LIMIT 1;
 doc:=period_build(w,params,ha,hb);
 IF doc IS NULL THEN RETURN jsonb_build_object('code',409,'reason','incomplete_or_no_common'); END IF;
 IF octet_length(doc::text)>53000 THEN RETURN jsonb_build_object('code',422,'reason','scope_too_large'); END IF;
 IF k IS NULL THEN RETURN jsonb_build_object('code',200,'document',doc,'digest',topic_hash(doc)); END IF;
 IF expected IS DISTINCT FROM topic_hash(doc) THEN RETURN jsonb_build_object('code',409,'reason','preview_changed'); END IF;
 INSERT INTO period_comparison(workspace_id,project_id,source_id,monitor_id,a_run,b_run,request_key,created_by,document)
 VALUES(w,p,src,m,ra,rb,k,access_actor(),doc) RETURNING * INTO saved;
 RETURN jsonb_build_object('code',201,'id',saved.id,'digest',saved.digest);
END $$;
CREATE FUNCTION period_allowed(c period_comparison) RETURNS boolean LANGUAGE sql VOLATILE
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT period_access(c.workspace_id,c.monitor_id,c.a_run,c.b_run,
  (c.document#>>'{a,human,id}')::uuid,(c.document#>>'{b,human,id}')::uuid)
$$;

CREATE FUNCTION period_page(w uuid,p uuid,src uuid,m uuid,cid uuid,side text,f text,skip int,point int)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' AS $$
DECLARE saved period_comparison; doc jsonb; info jsonb; r uuid; loc text; result jsonb;
BEGIN
 IF skip IS NULL OR skip<0 OR NOT monitor_scope(w,p,src) THEN RETURN NULL; END IF;
 IF cid IS NULL THEN
  WITH visible AS MATERIALIZED (
   SELECT id,created_at,digest,document->'params' params FROM period_comparison c
   WHERE (workspace_id,project_id,source_id,monitor_id)=(w,p,src,m) AND period_allowed(c))
  SELECT jsonb_build_object('total',(SELECT count(*) FROM visible),'offset',skip,
    'rows',coalesce(jsonb_agg(to_jsonb(x) ORDER BY created_at DESC,id),'[]'))
  INTO result FROM (SELECT * FROM visible ORDER BY created_at DESC,id OFFSET skip LIMIT 25) x;
  RETURN result;
 END IF;
 SELECT * INTO saved FROM period_comparison WHERE (workspace_id,project_id,source_id,monitor_id,id)=(w,p,src,m,cid);
 IF NOT FOUND OR NOT period_allowed(saved) THEN RETURN NULL; END IF;
 doc:=saved.document;
 IF side IS NULL THEN
  RETURN jsonb_build_object('id',cid,'created_at',saved.created_at,'created_by',saved.created_by,'digest',saved.digest,'document',doc);
 END IF;
 IF side NOT IN ('a','b') THEN RETURN NULL; END IF;
 info:=doc->side; r:=(info->>'decision')::uuid;
 IF point IS NOT NULL THEN
  loc:=info->'groups'->point->>'place';
  IF loc IS NULL OR point<0 THEN RETURN NULL; END IF;
 END IF;
 WITH matches AS MATERIALIZED (
  SELECT x.vid,x.day,x.bucket,x.place FROM period_rows(w,r,doc#>>'{params,zone}',(info->>'start')::date,(info->>'end')::date) x
  WHERE (point IS NULL OR x.place=loc)
  AND (f='original' OR NOT (doc#>>'{params,common}')::boolean OR (doc->'common_places') ? x.place)
  AND CASE f WHEN 'undated' THEN bucket IN ('missing','local','invalid','other')
   WHEN 'outside' THEN bucket='outside' WHEN 'blank' THEN bucket='blank'
   WHEN 'eligible' THEN bucket<>'blank'
   ELSE bucket='inside' AND CASE f WHEN 'inside' THEN true WHEN 'original' THEN true
   WHEN 'complaint' THEN complaint WHEN 'mention' THEN mention WHEN 'uncertain' THEN uncertain
   WHEN 'missed' THEN NOT complaint WHEN 'defined' THEN NOT uncertain ELSE false END END
 ), page AS (SELECT * FROM matches ORDER BY vid OFFSET skip LIMIT 8)
 SELECT jsonb_build_object('offset',skip,'total',(SELECT count(*) FROM matches),'rows',
  coalesce(jsonb_agg(to_jsonb(details) ORDER BY details.vid),'[]')) INTO result FROM (
  SELECT pg.*,x.outcome,x.reason,x."start",x."end",x.content_sha256,
   greatest(0,coalesce(x."start",0)-100) AS context_start,
   substring(v.text_content FROM greatest(1,coalesce(x."start",0)-99) FOR 560) AS context,
   substring(v.text_content FROM x.counter_start+1 FOR least(x.counter_end-x.counter_start,300)) AS counter
  FROM page pg JOIN review_version v ON (v.workspace_id,v.source_id,v.id)=(w,src,pg.vid)
  JOIN decision_row x ON (x.workspace_id,x.run_id,x.version_id)=(w,r,pg.vid)
 ) details;
 RETURN result;
END $$;

ALTER TABLE period_comparison ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON period_comparison FROM PUBLIC,rs_runtime,rs_worker,rs_upload,rs_retention;
CREATE POLICY owner_export ON period_comparison FOR SELECT TO rs_retention USING (
 (workspace_id,(document#>>'{a,decision}')::uuid) IN (SELECT * FROM monitor_export_runs()) AND
 (workspace_id,(document#>>'{b,decision}')::uuid) IN (SELECT * FROM monitor_export_runs()) AND
 (document#>>'{a,human,id}' IS NULL OR (workspace_id,(document#>>'{a,decision}')::uuid) IN (SELECT * FROM human_export_runs())) AND
 (document#>>'{b,human,id}' IS NULL OR (workspace_id,(document#>>'{b,decision}')::uuid) IN (SELECT * FROM human_export_runs())));
GRANT SELECT ON period_comparison TO rs_retention;
ALTER FUNCTION retention_plan(uuid,text,uuid) RENAME TO pre_period_retention_plan;
CREATE FUNCTION retention_plan(w uuid,k text,t uuid) RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT jsonb_set(pre_period_retention_plan(w,k,t),'{tables,period_comparison}',to_jsonb(count(*)))
 FROM period_comparison WHERE workspace_id=w AND source_id IN (SELECT retention_sources(w,k,t))
$$;
REVOKE ALL ON FUNCTION retention_plan(uuid,text,uuid) FROM PUBLIC;

CREATE FUNCTION period_intact(w uuid,cid uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp SET timezone='UTC' SET datestyle='ISO, YMD' AS $$
 SELECT c.digest=topic_hash(c.document) AND c.document=period_build(w,c.document->'params',
 (c.document#>>'{a,human,id}')::uuid,(c.document#>>'{b,human,id}')::uuid)
 FROM period_comparison c JOIN monitor_run a ON (a.workspace_id,a.monitor_id,a.id)=(w,c.monitor_id,c.a_run)
 JOIN monitor_run b ON (b.workspace_id,b.monitor_id,b.id)=(w,c.monitor_id,c.b_run)
 WHERE session_user='rs_retention' AND c.workspace_id=w AND c.id=cid
 AND (w,a.decision_id) IN (SELECT * FROM monitor_export_runs()) AND (w,b.decision_id) IN (SELECT * FROM monitor_export_runs())
$$;
CREATE FUNCTION period_roles_safe() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT (SELECT relrowsecurity FROM pg_class WHERE oid='public.period_comparison'::regclass)
 AND NOT EXISTS(SELECT FROM pg_roles u WHERE u.rolname IN ('rs_runtime','rs_worker','rs_upload')
 AND (has_any_column_privilege(u.oid,'public.period_comparison','SELECT,INSERT,UPDATE,REFERENCES')
 OR has_table_privilege(u.oid,'public.period_comparison','TRIGGER,DELETE,TRUNCATE')))
 AND NOT EXISTS(SELECT FROM pg_roles u,pg_proc f WHERE u.rolname IN ('rs_runtime','rs_worker','rs_upload','rs_retention')
 AND f.pronamespace='public'::regnamespace AND starts_with(f.proname,'period_') AND has_function_privilege(u.oid,f.oid,'EXECUTE')
 AND NOT ((u.rolname='rs_runtime' AND f.proname IN ('period_prepare','period_page'))
 OR (u.rolname='rs_retention' AND f.proname='period_intact')))
$$;
DO $$
DECLARE fn regprocedure;
BEGIN
 FOR fn IN SELECT oid::regprocedure FROM pg_proc WHERE pronamespace='public'::regnamespace AND starts_with(proname,'period_') LOOP
  EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC',fn);
 END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION period_intact(uuid,uuid) TO rs_retention;
GRANT EXECUTE ON FUNCTION period_prepare(uuid,uuid,uuid,uuid,uuid,uuid,date,date,date,date,text,boolean,uuid,text),
 period_page(uuid,uuid,uuid,uuid,uuid,text,text,int,int) TO rs_runtime;
CREATE OR REPLACE FUNCTION browser_role_safe() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
 SELECT pre26_browser_role_safe() AND monitor_roles_safe() AND period_roles_safe()
$$;
