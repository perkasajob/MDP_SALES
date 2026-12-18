-- Live APL customer-code -> outlet -> direct TP -> current-month DM.
-- Use Jakarta calendar time. Fall back to the latest earlier structure only
-- when the current month is absent; never select a future structure.
-- MySQL 5.7 compatible. Numeric JSON positions cover 0..9999.
-- Keep unmatched TP/DM values NULL; never infer a salesperson from Sector.
CREATE OR REPLACE SQL SECURITY INVOKER VIEW pj_v_outlet_dm AS
SELECT DISTINCT
    m.kode AS distributor_code,
    CAST(m.comid AS SIGNED) AS comid,
    CAST(m.id AS SIGNED) AS outid,
    CAST(h.dmid AS SIGNED) AS DMID,
    h.dm_name AS `DM Name`
FROM pj_d_sales_matching_outlet m
LEFT JOIN pj_outlet_tp t
    ON t.comid=m.comid AND t.outid=m.id
    AND TRIM(t.division) COLLATE utf8mb4_unicode_ci='LINE2'
LEFT JOIN pj_salesperson_directory person
    ON person.role='MR' AND person.person_id=t.tpid AND t.tpid>0
LEFT JOIN (
    SELECT CAST(NULLIF(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(p.rows_json,CONCAT('$[',ones.digit+10*tens.digit+100*hundreds.digit+1000*thousands.digit,'].MRID'))),'null'),'') AS DECIMAL(20,0)) AS tpid, NULLIF(CAST(NULLIF(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(p.rows_json,CONCAT('$[',ones.digit+10*tens.digit+100*hundreds.digit+1000*thousands.digit,'].DMID'))),'null'),'') AS DECIMAL(20,0)),0) AS dmid,
        CONVERT((TRIM(NULLIF(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(p.rows_json,CONCAT('$[',ones.digit+10*tens.digit+100*hundreds.digit+1000*thousands.digit,'].DMNAME'))),'null'),''))) USING utf8mb4) COLLATE utf8mb4_unicode_ci AS dm_name
    FROM pj_sales_structure_periods p
    CROSS JOIN (SELECT 0 AS digit UNION ALL SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4 UNION ALL SELECT 5 UNION ALL SELECT 6 UNION ALL SELECT 7 UNION ALL SELECT 8 UNION ALL SELECT 9) ones
    CROSS JOIN (SELECT 0 AS digit UNION ALL SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4 UNION ALL SELECT 5 UNION ALL SELECT 6 UNION ALL SELECT 7 UNION ALL SELECT 8 UNION ALL SELECT 9) tens
    CROSS JOIN (SELECT 0 AS digit UNION ALL SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4 UNION ALL SELECT 5 UNION ALL SELECT 6 UNION ALL SELECT 7 UNION ALL SELECT 8 UNION ALL SELECT 9) hundreds
    CROSS JOIN (SELECT 0 AS digit UNION ALL SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4 UNION ALL SELECT 5 UNION ALL SELECT 6 UNION ALL SELECT 7 UNION ALL SELECT 8 UNION ALL SELECT 9) thousands
    WHERE p.tahun*100+p.bulan=(
        SELECT MAX(tahun*100+bulan)
        FROM pj_sales_structure_periods
        WHERE tahun*100+bulan <= EXTRACT(YEAR_MONTH FROM CONVERT_TZ(UTC_TIMESTAMP(), '+00:00', '+07:00'))
    )
      -- Bound each digit early: a 57-person structure considers only 60
      -- positions rather than evaluating JSON paths for all 10,000 positions.
      AND thousands.digit <= FLOOR((JSON_LENGTH(p.rows_json)-1)/1000)
      AND hundreds.digit <= FLOOR((JSON_LENGTH(p.rows_json)-1)/100)
      AND tens.digit <= FLOOR((JSON_LENGTH(p.rows_json)-1)/10)
      AND ones.digit+10*tens.digit+100*hundreds.digit+1000*thousands.digit < JSON_LENGTH(p.rows_json)
    GROUP BY tpid,dmid,dm_name
) h ON h.tpid=person.person_id
WHERE m.comid>0 AND m.id>0 AND m.kode IS NOT NULL AND TRIM(m.kode)<>''
  AND h.dmid IS NOT NULL
  AND EXISTS (
      SELECT 1 FROM pj_d_new_autosales_xmatch_dist d
      WHERE d.COMID=m.comid AND d.DISID=m.disid
        AND UPPER(d.NAMA) REGEXP '(^|[^A-Z])APL([^A-Z]|$)'
  )
  -- Corrections take precedence over older rows for the same source key.
  AND NOT EXISTS (
      SELECT 1 FROM pj_d_sales_matching_outlet newer
      WHERE newer.comid=m.comid AND newer.disid=m.disid AND newer.kode=m.kode
        AND (COALESCE(newer.modified,newer.created,'1000-01-01')>COALESCE(m.modified,m.created,'1000-01-01')
          OR (COALESCE(newer.modified,newer.created,'1000-01-01')=COALESCE(m.modified,m.created,'1000-01-01') AND newer._pj_row>m._pj_row))
  );
