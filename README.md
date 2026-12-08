# FuelBuddy India

Moves every Treis Solutions LLP transaction dated on/after 2025-09-29 to FuelBuddy Future Energy Private Limited, in batches
of plain SQL updates (no document is re-saved or re-submitted).

## Install

```
bench get-app <this repo>
bench --site <site> install-app fuelbuddy_india
```

## Run (System Manager)

From the browser console, dry run first, then the move:

```js
frappe.call({method: "fuelbuddy_india.move_to_ffe.start", args: {dry_run: 1}, callback: r => console.log(r.message)})
frappe.call({method: "fuelbuddy_india.move_to_ffe.start", args: {dry_run: 0, keep: 0, batch: 1000}, callback: r => console.log(r.message)})
```

Or `bench --site <site> execute fuelbuddy_india.move_to_ffe.run --kwargs "{'dry_run': 0, 'keep': 0}"`.

| Argument | Default | Meaning |
|---|---|---|
| `dry_run` | 1 | 1 only counts and reports, 0 moves |
| `keep` | 1 | 1 keeps documents tied to pre-cutoff or e-invoiced ones in Treis; 0 moves everything dated on/after the cutoff |
| `batch` | 200 | documents per commit |
| `extra` | `{}` | Treis records whose FFE twin is not named `<name> - <FFE abbr>`, e.g. `{"Bank Account": {"TS HDFC": "FFE HDFC"}}` |

Re-running is safe: it continues with whatever is still on Treis.

## Progress

- Error Log list: `move_to_ffe running: <n> moved, <n> failed`, updated every 10 s; `move_to_ffe finished` holds the summary.
- `frappe.call({method: "fuelbuddy_india.move_to_ffe.status", callback: r => console.log(r.message)})`

## What moves

The 14 main transaction types first (Quotation ... Bank Transaction), then every other submittable doctype with a company and a
date, plus Opportunity and Loyalty Point Entry: header, child rows, GL / payment / stock ledgers and batch bundles. Treis stock at
the cutoff is handed over with a Material Issue / Material Receipt pair and reposted.

Never moved: Period Closing Voucher (redo the year-end closing), Repost Item Valuation and other repost logs, Stock Closing Entry,
Cost Center Allocation, Budget, BOM, Transaction Deletion Record. Documents that use a Treis account, warehouse, cost center,
address or GSTIN with no FFE twin stay until it is mapped in `extra`.

## Reverse move (move_to_treis)

Moves every document dated before 2025-09-29 from the renamed company (FuelBuddy Future Energy Private Limited, formerly Treis)
to the re-created Treis Solutions LLP, the same way. Then Treis hands the stock it holds at the cutoff to the renamed company on
28 Sep 23:59:59: a Material Issue in Treis, a Material Receipt in the renamed company.

Before it:

- the company is renamed (name and abbreviation)
- Treis Solutions LLP is re-created with twins of its accounts, warehouses and cost centers, and its Company defaults are set

It runs in two parts, on the server in a screen or tmux session:

1. Site open, ERPNext's repost job stopped: a dry run, then the move with `'finish': 0` (the long part).
2. Site closed (Rename, below): the same run without `finish`. It moves what is left, then does the last step: the sweep, the
   stock hand-over and the Bins. Then `riv_company`, `chain`, `split`, `snap p2` and `compare` (Rename, below), start the repost
   job and reopen the site.

```
bench --site <site> execute frappe.db.set_value --args "['Scheduled Job Type', {'method': 'erpnext.stock.doctype.repost_item_valuation.repost_item_valuation.repost_entries'}, 'stopped', 1]"
bench --site <site> execute fuelbuddy_india.move_to_treis.run --kwargs "{'dry_run': 1, 'keep': 0}"
bench --site <site> execute fuelbuddy_india.move_to_treis.run --kwargs "{'dry_run': 0, 'keep': 0, 'finish': 0}"   # 1: site open
bench --site <site> execute fuelbuddy_india.move_to_treis.run --kwargs "{'dry_run': 0, 'keep': 0}"                # 2: site closed
```

Part 1 can also be started from the browser console (System Manager); `start` never does the last step:

```js
frappe.call({method: "fuelbuddy_india.move_to_treis.start", args: {dry_run: 1}, callback: r => console.log(r.message)})
frappe.call({method: "fuelbuddy_india.move_to_treis.start", args: {dry_run: 0, keep: 0}, callback: r => console.log(r.message)})
```

`keep` must be 0 (it refuses 1). `extra` defaults to `sites/<site>/private/rename_treis/extra.json`, which rename_treis.treis
writes (add twins made by hand there; an explicit `extra` wins). To keep the load on prod low it does one thing at a time: one
document per commit (`batch` is ignored, always 1), together with its Repost Item Valuations that existed when the run started,
one statement at a time, and one run at a time (every run, with or without `only`, takes the same lock as move_to_ffe; none
starts while a rename_treis step runs; `start` refuses while a move is queued or running). The stock hand-over goes one
item/warehouse pair per commit: the issue, the receipt, ERPNext's shift of the later stock rows and a queued repost. That makes
the run long (likely days), so prefer bench execute to `start`, which holds a long-queue worker for the whole run and stops after
7 days (check `status`, then start it again).

`pause` (`run` and `start`; seconds from 0 to 60, default 0) sleeps after each document's commit, outside any transaction, in the
move and the sweep. On a laptop copy of prod a Delivery Note took about 45 ms, a Sales Invoice 25 ms and a Sales Order 12 ms, so
`'pause': 0.05` roughly halves the load of the heaviest documents (and cuts it more for the lighter ones) and adds about 28 h
over the 2 million documents.

ERPNext's repost job stays stopped from part 1 until after `riv_company`: Item-and-Warehouse reposts dated before the cutoff and
reposts queued during the move only follow it with `rename_treis.riv_company`. A real run refuses unless the job is stopped and no
repost job of this site is queued or running in RQ (also when it can't reach RQ); it checks again every 10 s and, when that
changes, stops after the current document (run it again once fixed: it continues). A dry run only warns. Repost Item Valuations
left "In Progress" by an earlier job don't matter. Nobody should press "Start Reposting" on a Repost Item Valuation meanwhile: it
runs the job even while it is stopped (the move then stops, but the reposts run), and any user who can open one can press it.

A run that does the last step (`finish` 1, the default without `only`) refuses unless the site is closed (the closed-site checks
of rename_treis's write steps except the move lock, which the run holds), and skips the last step, with a message, if the site was
reopened meanwhile.

`run()` also takes `only` (a list of doctypes to move) and `finish` (0 skips the sweep, the stock hand-over and the Bins; the
default with `only`); the last run, without `only` or `finish` and with the site closed, finishes.

`run` and `start` also take `old` (the renamed company, default FuelBuddy Future Energy Private Limited) and `new` (the
re-created one, default Treis Solutions LLP), both spelt exactly as in the database, letter case included, and `cutoff` (default
2025-09-29, written YYYY-MM-DD). Once rename_treis has written `args.json` (Rename, below), the move refuses unless `old` is its
`new`, `new` its `old` and `cutoff` its `cutoff`:

```
bench --site <site> execute fuelbuddy_india.move_to_treis.run --kwargs "{'dry_run': 1, 'keep': 0, 'old': 'FuelBuddy Future Energy Private Limited', 'new': 'Treis Solutions LLP', 'cutoff': '2025-09-29'}"
```

Re-running is safe, also after a killed or failed run: it continues with whatever is still before the cutoff in the renamed
company and never hands the stock over twice (the hand-over receipts stay where they are).

## Rename (rename_treis)

Phase 1, before the reverse move: renames Treis Solutions LLP to FuelBuddy Future Energy Private Limited (abbreviation TSL ->
FFEPL), re-creates an empty Treis Solutions LLP with twins of its records, and gives the renamed company's documents from
2025-09-29 on its own GSTINs and addresses. One step per command, on the server in screen or tmux. A write step refuses unless the
site is closed and no other rename_treis step runs; on an error it rolls back and exits non-zero with the real message.

Close the site (`preflight` prints every check as pass / FAIL):

```
bench --site <site> set-maintenance-mode on
bench --site <site> set-config pause_scheduler 1
bench --site <site> set-config mute_emails 1
bench --site <site> execute frappe.get_all --kwargs "{'doctype': 'Webhook', 'filters': {'enabled': 1}, 'pluck': 'name'}"  # note them
bench --site <site> execute frappe.db.set_value --args "['Webhook', {'enabled': 1}, 'enabled', 0]"
bench --site <site> clear-cache                # drops the cached webhook list
sudo supervisorctl stop <bench>-workers:       # Docker: stop the queue-* and scheduler containers; let running jobs end
bench --site <site> backup                     # rename needs a complete database backup (its site_config_backup json is written
                                               # only after the dump succeeded) that is newer than site_config.json
```

Then, in this order:

```
bench --site <site> execute fuelbuddy_india.rename_treis.preflight
bench --site <site> execute fuelbuddy_india.rename_treis.audit
bench --site <site> execute fuelbuddy_india.rename_treis.snap --kwargs "{'tag': 'base'}"
bench --site <site> execute fuelbuddy_india.rename_treis.rename
bench --site <site> execute fuelbuddy_india.rename_treis.abbr
bench --site <site> execute fuelbuddy_india.rename_treis.code
bench --site <site> execute fuelbuddy_india.rename_treis.treis --kwargs "{'gstin': '<FuelBuddy main GSTIN>'}"
bench --site <site> execute fuelbuddy_india.rename_treis.treis_defaults
bench --site <site> execute fuelbuddy_india.rename_treis.gst --kwargs "{'gstins': ['<FuelBuddy GSTIN>', '<one per state>']}"
bench --site <site> execute fuelbuddy_india.rename_treis.snap --kwargs "{'tag': 'p1'}"
bench --site <site> execute fuelbuddy_india.rename_treis.compare --kwargs "{'a': 'base', 'b': 'p1'}"
```

Then stop the repost job (Reverse move, above), reopen the site (below) and run part 1 of the move.

- `preflight`: read-only; the closed-site checks, the newest backup, which companies exist, whether abbr or treis is unfinished.
- `audit`: before rename only; what names Treis or " - TSL" (scripts, reports, print formats, ...).
- `rename`: the company, one transaction (12-25 min); `'backup_checked': 1` skips the backup check (backup taken outside bench).
- `abbr`: TSL -> FFEPL on the records and every link to them, statement by statement, progress in `steps.jsonl` (on a laptop
  copy of prod: 1 min check, 32 min of statements, 5 min leftover scan; plan 45-120 min). It refuses if records of other
  doctypes are named "... - TSL". On that copy MariaDB grew to 2.7 GB during the biggest tables and was killed for memory: check
  the database server's free memory first; if MariaDB restarts mid-way, run `abbr` again (it continues).
- `code`: " - TSL" -> " - FFEPL" in scripts, property setters and reports; lists the print formats to review by hand.
- `treis`: refuses until `code` ran; FuelBuddy's master GSTIN, then Treis, its twins and its Company defaults;
  `'treis_gstin': '<GSTIN>'` sets Treis's own master GSTIN (default: the one the company had). A re-run must pass the same `gstin`.
- `treis_defaults`: re-applies Treis's Company defaults (twins of FuelBuddy's).
- `gst`: FuelBuddy's GSTINs, one per state, on its PAN, including its master GSTIN; each state where Treis has an address on its
  own PAN needs one.
- `snap` / `compare`: phase 1 changed no balance, stock, party or document total.

Every step also takes `old`, `new`, `old_abbr`, `new_abbr` and `cutoff` (defaults: Treis Solutions LLP, FuelBuddy Future Energy
Private Limited, TSL, FFEPL, 2025-09-29): rename turns `old` into `new` and `old_abbr` into `new_abbr`, treis re-creates `old`.
A step refuses an empty value, `old` = `new`, an abbreviation with anything but letters and digits, `old_abbr` = `new_abbr`, a
name or abbreviation spelt otherwise than in the database (letter case included) and a cutoff that is not a date written
YYYY-MM-DD. The first write step that passes its checks records the values in `args.json` (evidence, below); while it exists,
every step except `preflight` and `compare` refuses other values. Pass the same values to every step: `args.json` only goes with
the whole evidence folder after restoring a backup (below), never on its own. `preflight` prints the values in use and the
recorded ones:

```
bench --site <site> execute fuelbuddy_india.rename_treis.preflight --kwargs "{'old': 'Treis Solutions LLP', 'new': 'FuelBuddy Future Energy Private Limited', 'old_abbr': 'TSL', 'new_abbr': 'FFEPL', 'cutoff': '2025-09-29'}"
```

Evidence goes to `sites/<site>/private/rename_treis/` under the bench folder (every step prints the full path): `steps.jsonl`, one
JSON per step, `args.json` (the values every step must use), `extra.json` (move_to_treis's default `extra`) and `abbr.sql`.
A manual replay of it (`bench --site <site> mariadb < <bench>/sites/<site>/private/rename_treis/abbr.sql`) works only while the
`_rn_map` table exists and must be followed by `abbr`, which runs the statements again (they then change nothing but take as
long) and drops `_rn_map`: run `abbr` itself unless bench can't. After restoring any backup, move that folder away (keep it to
look at) and start again from `preflight`: its files describe the database as it was before the restore.

After killing a step (or losing the SSH session), wait until `SHOW PROCESSLIST` no longer shows its statement (or KILL that
connection) before running it again: the rename_treis lock is held until then. After a killed `rename`, run `rename` again: it
puts the orphan Singles back (preflight shows their `custom` flag).

After part 1 of the move, close the site again (as above), then finish the move and check it, and start the repost job:

```
bench --site <site> execute fuelbuddy_india.move_to_treis.run --kwargs "{'dry_run': 0, 'keep': 0}"   # part 2 of the move
bench --site <site> execute fuelbuddy_india.rename_treis.riv_company
bench --site <site> execute fuelbuddy_india.rename_treis.chain
bench --site <site> execute fuelbuddy_india.rename_treis.split
bench --site <site> execute fuelbuddy_india.rename_treis.snap --kwargs "{'tag': 'p2'}"
bench --site <site> execute fuelbuddy_india.rename_treis.compare --kwargs "{'a': 'p1', 'b': 'p2'}"   # read before_cutoff_*
bench --site <site> execute frappe.db.set_value --args "['Scheduled Job Type', {'method': 'erpnext.stock.doctype.repost_item_valuation.repost_item_valuation.repost_entries'}, 'stopped', 0]"
```

In `compare p1 p2` the balances by account / item-warehouse / party stem before the cutoff must be unchanged (`before_cutoff_*`
0); the document totals before the cutoff differ by the stock hand-over (an issue and a receipt per item / warehouse pair, dated
the day before the cutoff).

Reopen the site:

```
bench --site <site> set-config mute_emails 0
bench --site <site> set-config pause_scheduler 0
bench --site <site> execute frappe.db.set_value --args "['Webhook', ['<webhook noted above>', '...'], 'enabled', 1]"
bench --site <site> clear-cache
sudo supervisorctl start <bench>-workers:
bench --site <site> set-maintenance-mode off
```

`audit`, `snap`, `chain` and `split` scan big tables, so they refuse while a move runs; `preflight` (small tables; it shows a
running move as FAIL) and `compare` (reads only the snap files) don't.

Safe to re-run: `preflight`, `snap`, `compare`, `chain`, `split` (read-only) and `audit` (before rename); `rename` (skips once
renamed); `abbr` (continues an interrupted run; refuses once Treis exists); `code` (before treis); `treis` (reuses its copies and
`treis_master.json`, merges `extra.json`, refuses another `gstin`); `treis_defaults`; `riv_company`; `gst` (reuses
`gst_map.json`, refuses other `gstins`, and refuses if the split ran but `gst_map.json` is gone or no longer matches the
database).
