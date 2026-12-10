"""Safe retention of unpublished processing runs."""


def delete_obsolete_run(workflow, run_id):
    """Remove one obsolete run's records, never tables or published reports.

    The caller supplies an explicit run. The shared writer lease and locked
    publication rows prevent cleanup racing with another PC's publication.
    """
    from relational_store import identifier

    if run_id == workflow.database.namespace:
        raise ValueError("Cannot remove the active workspace.")
    with workflow.exclusive_processing_lease():
        with workflow.local_transaction():
            cursor = workflow.shared.connection.raw.cursor()
            published = cursor.execute(
                "SELECT run_id FROM pj_report_periods FOR UPDATE"
            ).fetchall()
            if run_id in {r[0] for r in published}:
                raise ValueError("Cannot remove a published monthly report.")
            record = cursor.execute(
                "SELECT status FROM pj_process_runs WHERE namespace=? FOR UPDATE",
                run_id,
            ).fetchone()
            if not record or record[0] not in (
                "COMPLETE",
                "FAILED",
                "READY",
                "INITIALIZING",
            ):
                raise ValueError(
                    "Run does not exist or still requires processing/manual input."
                )
            for logical, physical in cursor.execute(
                "SELECT logical_name,physical_name FROM pj_dataset_catalog"
            ).fetchall():
                if not cursor.execute(
                    "SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?",
                    physical,
                ).fetchone():
                    continue
                scope = "workspace_id" if logical in ("WFState", "WFLog") else "run_id"
                cursor.execute(
                    "DELETE FROM "
                    + identifier(physical)
                    + " WHERE "
                    + identifier(scope)
                    + "=?",
                    run_id,
                )
            cursor.execute("DELETE FROM pj_run_objects WHERE namespace=?", run_id)
            cursor.execute("DELETE FROM pj_process_runs WHERE namespace=?", run_id)
