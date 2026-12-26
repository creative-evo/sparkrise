-- MySQL 8. Run in a dedicated read-only session on a validated M0 snapshot.
-- No migrations, credentials, file keys, URLs, profile bodies or payloads.
START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;

SELECT tenant_id, library_id, COUNT(*) AS assets,
       SUM(a.current_version_id IS NULL) AS missing_pointer,
       SUM(a.current_version_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM asset_asset_version v
            WHERE v.tenant_id=a.tenant_id AND v.workspace_id=a.workspace_id
              AND v.library_id=a.library_id AND v.asset_id=a.asset_id
              AND v.version_id=a.current_version_id
       )) AS dangling_or_wrong_pointer
  FROM asset_asset a WHERE a.deleted_at IS NULL
 GROUP BY tenant_id, library_id;

SELECT m.tenant_id, m.library_id, m.purpose, m.bucket_alias, m.status,
       COUNT(*) AS objects, SUM(m.sha256 IS NULL) AS missing_digest,
       SUM(m.bucket_alias NOT IN ('asset','artifact','public')) AS unexpected_alias
  FROM asset_object_manifest m
 GROUP BY m.tenant_id,m.library_id,m.purpose,m.bucket_alias,m.status;

SELECT v.tenant_id, v.library_id, COUNT(*) AS versions,
       SUM(m.object_id IS NULL) AS missing_manifest,
       SUM(m.object_id IS NOT NULL AND
           (NOT (m.library_id <=> v.library_id) OR NOT (m.workspace_id <=> v.workspace_id)
            OR (m.business_node_id IS NOT NULL AND NOT (m.business_node_id <=> v.business_node_id))
            OR NOT (m.sha256 <=> v.sha256) OR NOT (m.object_key <=> v.file_key)
            OR m.purpose <> 'asset' OR m.owner_service <> 'asset')) AS mismatched_manifest
  FROM asset_asset_version v
  LEFT JOIN asset_object_manifest m ON m.tenant_id=v.tenant_id AND m.object_id=v.object_id
 GROUP BY v.tenant_id,v.library_id;

SELECT tenant_id, COUNT(*) AS ambiguous_objects
  FROM (SELECT tenant_id,object_id FROM asset_asset_version
         WHERE object_id IS NOT NULL GROUP BY tenant_id,object_id HAVING COUNT(*)>1) bindings
 GROUP BY tenant_id;

SELECT tenant_id, library_id, status, index_status, COUNT(*) AS parses,
       SUM(asset_version_id IS NULL) AS missing_version,
       SUM(CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(degrade,'$.brandvault_status'))='unknown' THEN 1 ELSE 0 END) AS unknown_bv
  FROM asset_parse_task GROUP BY tenant_id,library_id,status,index_status;

SELECT tenant_id,library_id,status,COUNT(*) AS confirmations
  FROM production_workflow_run WHERE run_type='production.render_confirm'
 GROUP BY tenant_id,library_id,status;

ROLLBACK;
