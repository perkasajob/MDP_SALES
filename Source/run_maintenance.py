"""List saved runs or explicitly remove one unpublished obsolete run."""

import argparse, pathlib, sys, json

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from bootstrap import initialize_source_python

initialize_source_python()
from sales_workflow import SalesWorkflow
from run_retention import delete_obsolete_run

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--delete-run", help="Explicit unpublished obsolete run ID to remove"
)
args = parser.parse_args()
w = SalesWorkflow()
try:
    if args.delete_run:
        delete_obsolete_run(w, args.delete_run)
        print("Removed obsolete run:", args.delete_run)
    c = w.shared.connection.raw.cursor()
    c.execute(
        "SELECT r.run_id,r.tahun,r.bulan,r.status,r.created,EXISTS(SELECT 1 FROM pj_report_periods p WHERE p.run_id=r.run_id) AS published FROM pj_process_runs r ORDER BY r.created DESC"
    )
    print(
        json.dumps(
            [dict(zip([d[0] for d in c.description], row)) for row in c.fetchall()],
            default=str,
            indent=2,
        )
    )
finally:
    w.close()
