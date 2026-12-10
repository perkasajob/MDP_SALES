# Sales Quantum V2 — Python + MySQL

This application is independent of the working application in `C:\SALES\IntegratedPython`.
Its own database is **1.1.1.15 / pj_sales_quantum_v2**. It does not require Microsoft Access,
ACE, VBA, an MDB or an ACCDB. The original application and database remain available.

## Start the application

Double-click **StartDashboard.cmd**. The dashboard opens at http://127.0.0.1:56659/.
Month and year default to the current month and year. Upload the distributor CSV,
check its latest Billing Date, select the invoice period, then run the process.
Unmatched outlets/products and TENDER questions still require an explicit user decision.

Use **Tutup aplikasi** beside **Buka folder hasil** to release the connection and stop
this dashboard. The older dashboard uses a different port and is independent.

Console examples, from this folder:

```powershell
.\RunConsole.cmd --status
.\RunConsole.cmd --year 2026 --month 12
.\RunConsole.cmd --year 2026 --month 11 --restart
.\RunConsole.cmd --import-csv "C:\path\Invoice List Report.csv"
```

Without `--restart`, an interrupted run resumes its saved checkpoint. A changed invoice
source is detected by a SHA-256 fingerprint and starts a new workspace. `--restart`
explicitly starts a fresh run. If manual input is needed, use the dashboard to choose
and then continue. Close output workbooks in Excel before regenerating them.

## Folder structure

| Folder/file | Purpose |
|---|---|
| Source | Commented Python, HTML, separate CSS and JavaScript; editable application source |
| Source/business_rules.json | Versioned financial and classification rule definitions |
| .env | Private MySQL host, port, database, username and password |
| .env.example | Connection-settings template without credentials |
| database.json | Non-connection application options, such as dashboard port |
| runtime | Private Python 3.15.2 runtime |
| vendor315 | Required Python packages and ODBC library |
| Imports | Uploaded CSV originals and their preview metadata |
| Output | Eight final business workbooks; previous replaced files are backed up |
| Logs | Diagnostic logs |
| Tests | Financial, parsing, native database and reference comparison checks |
| Migration | One-time migration records, retired-table backups and verification evidence |
| Reference | Read-only migration inventory and reference data for regression checks |

The default output path is relative to this application folder. A custom absolute output
folder can be selected in the dashboard. Edit the files under this **V2 Source** folder
for changes to this version; the old Source folder belongs to the old application.

## Output workbooks

- REPORT_HARIAN_OUTLET_GPASLI.xlsx
- REPORT_HARIAN_GP.xlsx — ERP input, including NONREGULER/TENDER and `_QL2` sales labels
- REPORT_HARIAN_QL.xlsx — original columns BS through CC removed
- REPORT_QL2.xlsx, REPORT_QL1.xlsx and REPORT_N1.xlsx — compatible upload layouts
- Sales_Invoice.xlsx — 23-column ERP layout
- Customer_Baru.xlsx

Audit timestamps are database metadata and never become Excel business columns.
The upload PHP remains unchanged. Optional old regional/intermediate exports can be
turned on by adding `"diagnostic_exports": true` to database.json.

## Database and processing design

Fixed, readable tables contain all processing runs, identified by a `run_id`
column. Starting another month or rerunning sales adds records; it does not create
another family of hash-named tables.

| Table | Purpose |
|---|---|
| pj_process_runs | Period, status, source fingerprint and timestamps for each run |
| pj_process_steps | Ordered business steps belonging to each run |
| pj_run_state | Saved next step and output folder; `workspace_id` isolates the run because the legacy business `run_id` field stores the human processing token |
| pj_sales_source | Distributor source snapshot for each run |
| pj_sales_base | Original daily-report rows before Panel allocations |
| pj_sales_result | Final daily-report rows after assignments and allocations |
| pj_report_periods | Published completed run for each month |
| pj_report_harian | Stable view of the published monthly reports |
| pj_dataset_catalog | Readable physical names and business field definitions |
| pj_run_objects | Dataset availability within each run |
| pj_stage_* / pj_base_* | Fixed intermediate datasets needed by the verified calculation rules |

Master and decision tables retain their existing names: `pj_outlet_tp`,
`pj_sales_panel`, `pj_sls_tender`, salesperson structure/directory and histories.
These decisions remain separate from calculated results.

Application SQL automatically scopes fixed dataset reads and writes to the selected
run. Compound indexes include the run key. Publication changes a monthly pointer
in a transaction; a failed new run leaves the last published report available.
Panel restores original rows from `pj_sales_base` before applying saved splits,
preventing duplicate allocation on repeated regeneration. Saved months remain
available after restarting the application.

Cleanup deletes an explicitly selected obsolete run's records, never a shared
table. Published runs and active/pending runs are protected. The calculation rules
remain compatible with the verified financial conventions; converting those rules
to larger Python business stages is separate future work.

Use V2 consistently after switching: its masters and decisions are independent of
the old application. Generated `slhid` values are per-run line numbers; persistent
Panel choices use invoice/product/value keys and duplicate occurrence numbers.
Server `created` and `modified` timestamps are excluded from Excel business columns.

## Another PC

Copy this folder to the other PC (Reference, Migration and Tests are audit material
and can be omitted from an operational copy). Configure the private `.env` file:
`MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE`, `MYSQL_USER` and `MYSQL_PASSWORD`.
The current credentials were moved from the existing connection configuration
without displaying them. PyMySQL connects directly; no ODBC driver or Windows DSN
is required. Keep `.env` private; `.env.example` contains placeholders for sharing.

The application reads `.env` from this folder, independent of the current terminal
directory. Existing process environment values take precedence. Password dollar
signs are literal; quote passwords containing spaces or `#`. Restart the application
after editing settings. Database safety checks still restrict writes to the V2
server/database. `database.json` now contains only non-connection options.

The private runtime and packages must stay together. Access/Office is not needed
to generate reports; Excel is optional for opening them. To install dependencies
in a separate Python environment, use the pinned `requirements.txt`.

## Verification and maintenance

Validated periods: **November 2026: 2,051 rows; December 2026: 424 rows**.
All six business datasets match their references at eight decimal places. December
also matches including generated line IDs; November has 340 differently numbered
lines with unchanged business contents. Native transaction/Panel tests, saved-period
HTTP checks, all eight output layouts, and actual shutdown/restart passed.

Regression evidence is stored in `Migration/comparison_2026_11.json`,
`Migration/comparison_2026_12.json` and the native/UI verification records. The November
control was calculated in a disposable copy of the old calculator with a read-only
MySQL session; that one-time control is outside this application. Runtime processing
uses Source, .env, database.json, runtime and vendor315.

```powershell
.\runtime\python.exe Tests\test_native_engine.py
.\runtime\python.exe Tests\verify_native_integration.py
```

The native integration test creates and removes its own temporary MySQL tables. Run
it with sales processing stopped. Migration scripts are audit/maintenance tools, not
startup steps. Do not rerun migration into an existing V2 database. No EXE was built
for this iteration. Back up MySQL and Imports/Output before future schema upgrades.

## Fixed-table migration — 10 December 2026

All three pre-migration completed runs were retained, including the newer December
run with 541 rows. The migration compared 42 saved report/baseline/state datasets
exactly, then verified a full 541-row rerun against that newer run. Regeneration,
immutable publication, run isolation and protected cleanup were tested as well.

Previous hash-named tables are archived in `pj_sales_quantum_v2_archive_20261210`.
They are rollback material and are not read by the application. Source backup,
archived object names and saved view definitions are under
`Migration/fixed_tables_backup`. The existing V2 database name and launchers remain
unchanged. The original Access-based application is unaffected.

To list saved processing runs:

```powershell
.\runtime\python.exe Source\run_maintenance.py
```

To explicitly remove an obsolete unpublished run:

```powershell
.\runtime\python.exe Source\run_maintenance.py --delete-run RUN_ID
```

Published runs, the selected active workspace and runs awaiting processing/manual
input are protected. Cleanup removes rows belonging to that run, never shared tables.

## PyMySQL connection — 10 December 2026

V2 uses PyMySQL with python-dotenv. Connection settings and credentials are in
`.env`; database.json contains only application options. No Windows ODBC DSN or
ODBC client driver is needed for V2. Operational dependency versions are pinned
in requirements.txt, and the private packages are included in vendor315.

The driver change was checked with a full 541-row sales run. All six report
business datasets match the preceding driver at eight decimal places. Parameter
binding, Unicode, exact Decimal/date values, rollback/commit, reconnect and Panel
writes also passed. Evidence is in Migration/pymysql_full_comparison.json and
Migration/pymysql_transport_checks.json. The old ODBC package is retained only
as rollback material under Migration/env_config_backup/retired_odbc.

Global history supports legacy tables with mixed Latin-1 and UTF-8 collations.
The read query normalizes text to utf8mb4_unicode_ci before combining sources;
stored history data is unchanged. Regression checks cover mixed collations,
Unicode, search, date/error filters, details and 20-entry pagination.
