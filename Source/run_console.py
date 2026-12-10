"""Run the isolated Python/MySQL workflow in a terminal, without Office."""

import argparse
import datetime as dt
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from bootstrap import ROOT, initialize_source_python

initialize_source_python()
from sales_workflow import ProcessingPeriod, SalesWorkflow


def main():
    today = dt.date.today()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, default=today.year)
    parser.add_argument("--month", type=int, default=today.month)
    parser.add_argument("--output", type=pathlib.Path, default=ROOT / "Output")
    parser.add_argument("--status", action="store_true")
    parser.add_argument(
        "--restart",
        action="store_true",
        help="Start a fresh isolated run instead of resuming a failed checkpoint",
    )
    parser.add_argument("--import-csv", type=pathlib.Path)
    args = parser.parse_args()
    workflow = SalesWorkflow(
        report_progress=lambda data: print(
            json.dumps(data, default=str, ensure_ascii=False), flush=True
        )
    )
    try:
        if args.status:
            print(json.dumps(workflow.dashboard_summary(), default=str, indent=2))
            return 0
        if args.import_csv:
            from distributor_csv import (
                stage_distributor_upload,
                publish_distributor_upload,
            )

            staged = stage_distributor_upload(
                ROOT, args.import_csv.name, args.import_csv.read_bytes()
            )
            print(
                json.dumps(
                    publish_distributor_upload(workflow, staged["upload_id"]),
                    default=str,
                )
            )
            return 0
        workflow.force_new_run = args.restart
        state = workflow.run_until_manual_input_or_completion(
            ProcessingPeriod(args.year, args.month, args.output.resolve())
        )
        print(json.dumps(state, default=str, indent=2))
        return 0 if state["status"] == "COMPLETE" else 2
    finally:
        workflow.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        import traceback

        traceback.print_exc()
        raise SystemExit(1)
