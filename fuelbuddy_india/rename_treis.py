# Phase 1 of splitting India prod's only company (ERPNext v14), ported from the rehearsal script phase1.py (run on a prod copy):
# Treis Solutions LLP (abbr TSL) becomes FuelBuddy Future Energy Private Limited (abbr FFEPL), an empty Treis Solutions LLP is
# re-created with twins of its records, and documents dated on/after the cutoff take FuelBuddy's GSTINs and addresses. Phase 2
# (move_to_treis) then moves every document dated before the cutoff to the re-created Treis. One step per call, in this order:
#   bench --site <site> execute fuelbuddy_india.rename_treis.<step> [--kwargs "{...}"]
#   preflight, audit, snap {'tag': 'base'}, rename, abbr, code, treis {'gstin': ...} (also sets Treis's defaults; treis_defaults
#   re-applies them), gst {'gstins': [...]}, snap {'tag': 'p1'}, compare {'a': 'base', 'b': 'p1'}; after the move: riv_company,
#   chain, split, snap {'tag': 'p2'}, compare {'a': 'p1', 'b': 'p2'} (read its before_cutoff_* keys: users post meanwhile)
# Every step takes old, new, old_abbr, new_abbr, cutoff (defaults: the constants below); the first write step records them in
# args.json, and while it exists every step but preflight and compare refuses other values.
# Write steps refuse unless the site is closed (preflight shows every check), audit / snap / chain / split while a move runs;
# every step exits non-zero with the real error.
# Evidence (steps.jsonl, one JSON per step, args.json, abbr.sql, extra.json for move_to_treis): sites/<site>/private/rename_treis.
import contextlib
import functools
import glob
import hashlib
import json
import os
import sys
import time

import frappe
from frappe.utils import cint, flt, now_datetime

OLD, NEW = "Treis Solutions LLP", "FuelBuddy Future Energy Private Limited"  # rename turns OLD into NEW; treis re-creates OLD
OLD_ABBR, NEW_ABBR = "TSL", "FFEPL"
CUTOFF = "2025-09-29"
ARGS = ("old", "new", "old_abbr", "new_abbr", "cutoff")  # every step's kwargs for the five above (set_args)
DEFAULTS = dict(zip(ARGS, (OLD, NEW, OLD_ABBR, NEW_ABBR, CUTOFF)))
KEEP_EINVOICED = 1  # documents from the cutoff on with an IRN / e-way bill keep Treis's GSTIN and address (filed under it)
KEY_DTS = ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice", "Purchase Order", "Purchase Receipt", "Purchase Invoice",
	"Payment Entry", "Journal Entry", "Stock Entry", "Stock Reconciliation", "Material Request", "Bank Transaction", "Period Closing Voucher")
DATE = {"Quotation": "transaction_date", "Sales Order": "transaction_date", "Purchase Order": "transaction_date",
	"Material Request": "transaction_date", "Bank Transaction": "date"}
ABBR_DTS = ("Account", "Warehouse", "Cost Center", "Department", "Item Tax Template", "Sales Taxes and Charges Template",
	"Purchase Taxes and Charges Template")  # company records named "<name> - <abbr>" that abbr renames


class Refused(frappe.ValidationError):
	"""A guard said no: the message is the whole story, no traceback."""


def exits(fn):
	"""Exit 1 with the real message on any error: v14 bench execute retries a method that raised through eval, which buries the
	error under a NameError, but lets SystemExit through. A refusal prints no traceback. The five ARGS are set first."""

	@functools.wraps(fn)
	def step(*args, **kwargs):
		try:
			set_args(kwargs)
			return fn(*args, **kwargs)
		except Exception as e:
			if isinstance(e, Refused):
				sys.exit(f"rename_treis.{fn.__name__}: {e}")
			print(frappe.get_traceback(), flush=True)
			sys.exit(f"rename_treis.{fn.__name__}: {type(e).__name__}: {e}")

	return step


def set_args(kw):
	"""Pops the five ARGS from a step's kwargs (not passed: DEFAULTS), refuses bad values and sets the globals for this call."""
	global OLD, NEW, OLD_ABBR, NEW_ABBR, CUTOFF
	a = {k: kw.pop(k, DEFAULTS[k]) for k in ARGS}
	a = {k: v.strip() if isinstance(v, str) else v for k, v in a.items()}
	for k, v in a.items():
		if not isinstance(v, str) or not v:
			frappe.throw(f"{k} must be a non-empty string, not {v!r} (leave it out for the default {DEFAULTS[k]!r})", Refused)
	if a["old"].lower() == a["new"].lower():  # the database compares names case-insensitively
		frappe.throw(f"old and new must be two different companies, not both {a['old']!r}", Refused)
	for k in ("old_abbr", "new_abbr"):
		if not (a[k].isascii() and a[k].isalnum()):  # pasted into SQL text and a regexp
			frappe.throw(f"{k} {a[k]!r}: letters A-Z, a-z and digits 0-9 only", Refused)
	if a["old_abbr"].lower() == a["new_abbr"].lower():
		frappe.throw(f"old_abbr and new_abbr must differ, not both {a['old_abbr']!r}", Refused)
	a["cutoff"] = strict_date(a["cutoff"])
	for k, col in (("old", "name"), ("new", "name"), ("old_abbr", "abbr"), ("new_abbr", "abbr")):
		# MariaDB matches ignoring case and trailing spaces, Python and REPLACE() don't: the stored spelling only
		stored = [v for v in frappe.db.sql_list(f"select {col} from tabCompany where {col} = %s", a[k]) if v != a[k]]
		if stored:
			frappe.throw(f"{k} {a[k]!r} is spelt {stored[0]!r} in the database: pass it exactly as stored", Refused)
	OLD, NEW, OLD_ABBR, NEW_ABBR, CUTOFF = (a[k] for k in ARGS)
	print("values in use:", a, flush=True)


def strict_date(value):
	"""value as YYYY-MM-DD (time.strptime: year first, a real day), normalised; anything else is refused."""
	try:
		return "%04d-%02d-%02d" % time.strptime(value.strip(), "%Y-%m-%d")[:3]
	except (AttributeError, TypeError, ValueError):  # AttributeError / TypeError: not text
		frappe.throw(f"cutoff {value!r} is not a date: give it as YYYY-MM-DD, e.g. 2025-09-29", Refused)


def in_use():
	return dict(zip(ARGS, (OLD, NEW, OLD_ABBR, NEW_ABBR, CUTOFF)))


def check_args():
	"""Refuses this call's values while args.json (recorded by the first write step) holds other ones."""
	rec = load("args.json")
	if rec is not None and rec != in_use():
		frappe.throw(f"the values in use {in_use()} differ from the ones the first write step recorded in "
			f"{ev('args.json', make=False)}: {rec}. Pass the same values to every step (after restoring a backup, move the whole "
			"evidence folder away, never args.json alone)", Refused)


def write_step(fn):
	"""Closed site, one write step at a time and no move meanwhile, a rollback on any error; the first one records args.json."""

	@functools.wraps(fn)
	def step(*args, **kwargs):
		if not frappe.db.sql("select get_lock('rename_treis', 0)")[0][0]:
			frappe.throw("another rename_treis step is running", Refused)
		fresh = False
		try:
			check_args()  # under the lock: no other write step records args.json meanwhile
			bad = [c for c, ok in closed_site(fn.__name__ == "rename" and not cint(kwargs.get("backup_checked"))) if not ok]
			if bad:
				frappe.throw("the site is not closed, still needed: " + "; ".join(bad), Refused)
			if not frappe.db.sql("select get_lock('move_to_ffe', 0)")[0][0]:  # held for the whole step: no move starts meanwhile
				frappe.throw("a move (lock move_to_ffe) started meanwhile", Refused)
			fresh = load("args.json") is None
			if fresh:
				save("args.json", in_use())
			frappe.flags.webhooks = {}  # no webhook fires from this process, even from a stale cache
			return fn(*args, **kwargs)
		except BaseException as e:
			frappe.db.rollback()
			if fresh and isinstance(e, Refused):  # the step's own guards refuse before it writes: nothing to record
				with contextlib.suppress(FileNotFoundError):  # already gone: the Refused still goes up
					os.remove(ev("args.json", make=False))
			raise
		finally:
			frappe.db.sql("select release_lock('move_to_ffe')")
			frappe.db.sql("select release_lock('rename_treis')")

	return exits(step)


def read_step(fn):
	"""A read-only step that scans big tables: refused while a move runs, so it never adds its scans to the move's load."""

	@functools.wraps(fn)
	def step(*args, **kwargs):
		check_args()
		if not frappe.db.sql("select is_free_lock('move_to_ffe')")[0][0]:
			frappe.throw("a move is running, still needed: no move_to_ffe / move_to_treis run (lock move_to_ffe free)", Refused)
		return fn(*args, **kwargs)

	return exits(step)


def closed_site(backup, move_lock=True):
	"""[(check, passed)]: every write step needs all of them; backup=True adds the backup check (rename); move_lock=False leaves
	out the move lock (move_to_treis's last step holds it)."""
	from frappe.utils.background_jobs import get_workers
	from frappe.utils.scheduler import is_scheduler_disabled

	def backup_newer():
		done = [f for f, size, complete in backups() if complete]
		return done and os.path.getmtime(done[0]) > os.path.getmtime(frappe.get_site_path("site_config.json"))

	checks = {
		"maintenance mode on": lambda: cint(frappe.conf.maintenance_mode),
		"scheduler paused (pause_scheduler) or disabled": lambda: cint(frappe.conf.pause_scheduler) or is_scheduler_disabled(verbose=False),
		"emails muted (mute_emails)": frappe.are_emails_muted,
		"no enabled Webhook": lambda: not frappe.db.count("Webhook", {"enabled": 1}),
		"no RQ worker alive": lambda: not get_workers(),
	}
	if move_lock:
		checks["no move_to_ffe / move_to_treis run (lock move_to_ffe free)"] = lambda: frappe.db.sql("select is_free_lock('move_to_ffe')")[0][0]
	if backup:
		checks["a database backup newer than site_config.json (rename only; backup_checked=1 skips it)"] = backup_newer
	out = []
	for label, check in checks.items():
		try:
			out.append((label, bool(check())))
		except Exception as e:
			out.append((f"{label} (check failed: {e})", False))
	return out


def backups():
	"""Full database dumps in the site's backup folder, newest first: [(path, bytes, complete)]. v14 bench backup writes
	<prefix>-site_config_backup*.json only after the dump succeeded, so a running or failed dump is not complete."""
	from frappe.utils.backups import get_backup_path

	out = []
	for f in glob.glob(os.path.join(get_backup_path(), "*-database*.sql.gz")):
		if "-partial-database" not in f:
			size = os.path.getsize(f)
			out.append((f, size, bool(size and glob.glob(f[: f.rindex("-database")] + "-site_config_backup*.json"))))
	return sorted(out, key=lambda b: -os.path.getmtime(b[0]))


def ev(name="", make=True):
	"""The evidence dir (made and printed on first use in a process, unless make=False), or a file in it."""
	d = os.path.abspath(frappe.get_site_path("private", "rename_treis"))
	if make and not frappe.flags.rename_treis_ev:
		os.makedirs(d, exist_ok=True)
		frappe.flags.rename_treis_ev = 1
		print("evidence:", d, flush=True)
	return os.path.join(d, name)


def log(step, **kw):
	kw["step"], kw["at"] = step, str(now_datetime())[:19]
	with open(ev("steps.jsonl"), "a") as f:
		f.write(json.dumps(kw, default=str) + "\n")
	print(json.dumps(kw, default=str)[:3000], flush=True)


def save(name, obj, indent=1):
	"""Writes <name>.tmp, then replaces the file with it: a kill or a full disk never leaves a partial file."""
	p = ev(name)
	with open(p + ".tmp", "w") as f:
		json.dump(obj, f, indent=indent, default=str)
		f.flush()
		os.fsync(f.fileno())  # a late write error (full disk) surfaces here, before the replace
	os.replace(p + ".tmp", p)


def load(name, default=None):
	p = ev(name, make=False)
	if not os.path.exists(p):
		return default
	with open(p) as f:
		return json.load(f)


def esc_like(s):
	return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def cols(t):
	return set(frappe.db.get_table_columns(t))


def company_of_record():
	return [c for c in (OLD, NEW) if frappe.db.exists("Company", c)]


def need_both(step):
	missing = [c for c in (OLD, NEW) if not frappe.db.exists("Company", c)]
	if missing:
		frappe.throw(f"{step} needs both companies; missing: {', '.join(missing)}", Refused)


def rn_map_exists():
	return frappe.db.sql("""select count(*) from information_schema.tables where table_schema = database()
		and table_name = '_rn_map'""")[0][0]


def abbr_done():
	return not rn_map_exists() and frappe.db.get_value("Company", NEW, "abbr") == NEW_ABBR


# ---------------------------------------------------------------- preflight / audit: read-only, before anything runs
@exits
def preflight():
	"""Read-only, never refuses (bad values aside): prints args.json, every closed-site check and how far phase 1 got."""
	rec = load("args.json")
	print("args.json (recorded by the first write step):", "none recorded" if rec is None else rec, flush=True)
	if rec not in (None, in_use()):
		print("FAIL args.json differs from the values in use: every step but preflight and compare refuses them", flush=True)
	checks = closed_site(backup=True)
	for label, ok in checks:
		print("pass" if ok else "FAIL", label, flush=True)
	b = backups()
	print("newest database backup:", f"{os.path.basename(b[0][0])}, {b[0][1]} bytes, "
		f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(b[0][0])))}, "
		f"{'complete' if b[0][2] else 'NOT complete (empty, or no site_config_backup json: still running or failed)'}" if b else "none")
	for c in (OLD, NEW):
		print(f"{c}:", frappe.db.get_value("Company", c, ["abbr", "gstin", "pan"], as_dict=True) or "does not exist")
	print("_rn_map (abbr unfinished):", "yes" if rn_map_exists() else "no")
	for name in ("treis_master.json", "gst_map.json"):
		print(f"{name}:", "yes" if os.path.exists(ev(name, make=False)) else "no")
	rec = load("orphan_singles.json", [])
	print("orphan Singles (rename sets custom=1 on them while it runs):", orphan_singles(), "recorded in orphan_singles.json:", rec,
		"custom now (1 after a killed rename: run rename again):",
		dict(frappe.db.sql("select name, custom from tabDocType where name in %s", (tuple(rec),))) if rec else {})
	return {"evidence": ev(make=False), "failing": [c for c, ok in checks if not ok]}


@read_step
def audit():
	"""What refers to Treis by name, before anything runs -> audit.json."""
	if not frappe.db.exists("Company", OLD) or frappe.db.exists("Company", NEW):
		frappe.throw(f"audit runs before rename, while only {OLD} exists", Refused)
	gstin, pan = frappe.db.get_value("Company", OLD, ["gstin", "pan"])
	needles = [n for n in (OLD, "Treis", " - " + OLD_ABBR, gstin, pan) if n]
	where = {"Server Script": ["script"], "Client Script": ["script"], "Custom Field": ["default", "options", "depends_on"],
		"Property Setter": ["value"], "Print Format": ["html", "css"], "Report": ["query", "report_script", "javascript"],
		"Notification": ["condition", "message", "subject"], "Letter Head": ["content", "footer"], "Email Template": ["response"],
		"Dashboard Chart": ["filters_json"], "Number Card": ["filters_json"], "Assignment Rule": ["assign_condition"],
		"Workflow Transition": ["condition"], "Web Form": ["condition_json"], "Auto Repeat": ["subject", "message"]}
	hits = []
	for dt, fields in where.items():
		if not frappe.db.table_exists(dt):
			continue
		c = cols(dt)
		for f in [f for f in fields if f in c]:
			for n in needles:
				for name, val in frappe.db.sql(f"select name, `{f}` from `tab{dt}` where `{f}` like %s", "%" + esc_like(n) + "%"):
					i = str(val).find(n)
					hits.append({"doctype": dt, "name": name, "field": f, "needle": n, "snippet": str(val)[max(0, i - 80): i + 80]})
	ss = frappe.db.sql("""select name, script_type, reference_doctype, doctype_event, disabled from `tabServer Script` order by script_type,
		reference_doctype""", as_dict=True) if frappe.db.table_exists("Server Script") else []
	out = {"hardcoded_refs": hits, "server_scripts": ss}
	named = named_with_abbr(OLD)
	out["named_with_abbr"] = named
	side = {}
	for dt in KEY_DTS:
		if frappe.db.table_exists(dt):
			f = DATE.get(dt, "posting_date")
			side[dt] = frappe.db.sql(f"""select sum(`{f}` < %(c)s), sum(`{f}` >= %(c)s), sum(docstatus = 0), sum(docstatus = 2)
				from `tab{dt}` where company = %(co)s""", {"c": CUTOFF, "co": OLD})[0]
	out["docs_before_after_draft_cancelled"] = side
	out["open_sales_orders_before_cutoff"] = frappe.db.sql("""select count(*), sum(per_delivered > 0) from `tabSales Order`
		where company = %s and docstatus = 1 and transaction_date < %s and status not in ('Completed', 'Closed') and per_delivered < 100""",
		(OLD, CUTOFF))[0]
	ei = [c for c in ("irn", "ewaybill") if c in cols("Sales Invoice")]
	if ei:
		out["einvoiced_si_from_cutoff"] = frappe.db.sql(f"""select count(*) from `tabSales Invoice` where company = %s and posting_date >= %s
			and ({' or '.join(f"ifnull({c}, '') != ''" for c in ei)})""", (OLD, CUTOFF))[0][0]
	out["fiscal_years"] = frappe.db.sql("""select f.name, f.year_start_date, f.year_end_date, f.disabled, group_concat(c.company)
		from `tabFiscal Year` f left join `tabFiscal Year Company` c on c.parent = f.name group by f.name order by f.year_start_date""")
	out["pcv"] = frappe.db.sql("select name, posting_date, docstatus from `tabPeriod Closing Voucher` where company = %s", OLD)
	out["closing_stock_balance"] = frappe.db.sql("select name, from_date, to_date, status from `tabClosing Stock Balance`") \
		if frappe.db.table_exists("Closing Stock Balance") else []
	out["valuation_method"] = [frappe.db.get_single_value("Stock Settings", "valuation_method"),
		frappe.db.sql("select valuation_method, count(*) from tabItem group by 1")]
	out["frozen"] = {"acc_frozen_upto": frappe.db.get_single_value("Accounts Settings", "acc_frozen_upto"),
		"stock_frozen_upto": frappe.db.get_single_value("Stock Settings", "stock_frozen_upto"),
		"stock_frozen_upto_days": frappe.db.get_single_value("Stock Settings", "stock_frozen_upto_days")}
	gs = frappe.get_single("GST Settings")
	out["gst_settings"] = {k: gs.get(k) for k in ("enable_e_invoice", "auto_generate_e_invoice", "enable_e_waybill",
		"auto_generate_e_waybill", "enable_api", "e_invoice_applicable_from", "sandbox_mode") if gs.meta.has_field(k)}
	out["company_addresses"] = frappe.db.sql("""select a.name, a.address_type, a.gstin, a.gst_state, a.city, a.is_primary_address,
		a.is_shipping_address, a.disabled from tabAddress a join `tabDynamic Link` d on d.parent = a.name and d.parenttype = 'Address'
		and d.link_doctype = 'Company' and d.link_name = %s""", OLD, as_dict=True)
	out["bank_accounts"] = frappe.db.sql("select name, account, is_company_account, disabled from `tabBank Account` where company = %s", OLD)
	save("audit.json", out)
	log("audit", named_with_abbr=named, refs=len(hits), server_scripts=len(ss), docs=side,
		open_so=out["open_sales_orders_before_cutoff"], einv=out.get("einvoiced_si_from_cutoff"), fy=out["fiscal_years"], pcv=out["pcv"],
		csb=out["closing_stock_balance"], val=out["valuation_method"], frozen=out["frozen"], gst=out["gst_settings"],
		addresses=out["company_addresses"], banks=out["bank_accounts"])
	return {"evidence": ev("audit.json"), "hardcoded_refs": len(hits), "server_scripts": len(ss), "named_with_abbr": named}


def named_with_abbr(company):
	"""{doctype: count} of company's records named '... - TSL', in every doctype with a company column."""
	named = {}
	for t, in frappe.db.sql("""select c.table_name from information_schema.columns c join information_schema.columns n
			on n.table_schema = c.table_schema and n.table_name = c.table_name and n.column_name = 'name'
			where c.table_schema = database() and c.column_name = 'company'"""):
		dt = t[3:]
		if frappe.db.exists("DocType", dt) and not frappe.get_meta(dt).istable:
			n = frappe.db.sql(f"select count(*) from `{t}` where company = %s and name like %s", (company, "% - " + OLD_ABBR))[0][0]
			if n:
				named[dt] = n
	return named


# ---------------------------------------------------------------- snap: totals that must not change (company-independent)
def stem(sql_col):
	return f"regexp_replace({sql_col}, ' - ({OLD_ABBR}|{NEW_ABBR})$', '')"


@read_step
def snap(tag):
	t = time.time()
	s = {}
	s["gl_by_account_stem"] = {r[0]: flt(r[1], 2) for r in frappe.db.sql(f"""select {stem('account')},
		sum(debit) - sum(credit) from `tabGL Entry` where is_cancelled = 0 group by 1""")}
	s["gl_by_company"] = frappe.db.sql("""select company, posting_date >= %s, count(*), sum(debit), sum(credit) from `tabGL Entry`
		where is_cancelled = 0 group by 1, 2""", CUTOFF)
	s["stock_by_item_wh_stem"] = {f"{r[0]}|{r[1]}": [flt(r[2], 3), flt(r[3], 2)] for r in frappe.db.sql(f"""select item_code,
		{stem('warehouse')}, sum(actual_qty), sum(stock_value_difference) from `tabStock Ledger Entry` where is_cancelled = 0 group by 1, 2""")}
	s["ple_by_party"] = {f"{r[0]}|{r[1]}": flt(r[2], 2) for r in frappe.db.sql("""select party_type, party, sum(amount)
		from `tabPayment Ledger Entry` where delinked = 0 group by 1, 2""")}
	s["before_cutoff"] = {  # what the move must keep while users post on the open site: compare p1 p2 on this slice
		"gl_by_account_stem": {r[0]: flt(r[1], 2) for r in frappe.db.sql(f"""select {stem('account')}, sum(debit) - sum(credit)
			from `tabGL Entry` where is_cancelled = 0 and posting_date < %s group by 1""", CUTOFF)},
		"stock_by_item_wh_stem": {f"{r[0]}|{r[1]}": [flt(r[2], 3), flt(r[3], 2)] for r in frappe.db.sql(f"""select item_code,
			{stem('warehouse')}, sum(actual_qty), sum(stock_value_difference) from `tabStock Ledger Entry` where is_cancelled = 0
			and posting_date < %s group by 1, 2""", CUTOFF)},
		"ple_by_party": {f"{r[0]}|{r[1]}": flt(r[2], 2) for r in frappe.db.sql("""select party_type, party, sum(amount)
			from `tabPayment Ledger Entry` where delinked = 0 and posting_date < %s group by 1, 2""", CUTOFF)},
	}
	s["docs"] = {}
	for dt in KEY_DTS:
		if frappe.db.table_exists(dt):
			f = DATE.get(dt, "posting_date")
			s["docs"][dt] = frappe.db.sql(f"""select company, `{f}` >= %s, docstatus, count(*) from `tab{dt}` group by 1, 2, 3""", CUTOFF)
	s["company_gstin"] = {dt: frappe.db.sql(f"""select company, {DATE.get(dt, 'posting_date')} >= %s, company_gstin, count(*)
		from `tab{dt}` group by 1, 2, 3""", CUTOFF) for dt in ("Sales Invoice", "Delivery Note", "Sales Order", "Purchase Invoice")
		if "company_gstin" in cols(dt)}
	save(f"snap_{tag}.json", s, indent=None)
	log("snap", tag=tag, seconds=round(time.time() - t, 1), gl_accounts=len(s["gl_by_account_stem"]),
		stock_pairs=len(s["stock_by_item_wh_stem"]), parties=len(s["ple_by_party"]), gl_by_company=s["gl_by_company"])
	return {"evidence": ev(f"snap_{tag}.json"), "seconds": round(time.time() - t, 1)}


@exits
def compare(a, b):
	A, B = load(f"snap_{a}.json"), load(f"snap_{b}.json")
	if not (A and B):
		frappe.throw(f"compare: run snap {a} and snap {b} first (no snap_{a}.json / snap_{b}.json in {ev()})", Refused)

	def differ(x, y):
		diff = {k: [x.get(k), y.get(k)] for k in set(x) | set(y) if x.get(k) != y.get(k)}
		return {"differ": len(diff), "first": dict(list(sorted(diff.items()))[:15])}

	out, both = {}, "before_cutoff" in A and "before_cutoff" in B
	for k in ("gl_by_account_stem", "stock_by_item_wh_stem", "ple_by_party"):
		out[k] = differ(A[k], B[k])
		if both:
			out["before_cutoff_" + k] = differ(A["before_cutoff"][k], B["before_cutoff"][k])
	if not both:
		out["before_cutoff"] = "not in both snaps (one was taken before snap had the slice): take it again"
	tot = {}
	for tag, S in (("a", A), ("b", B)):
		tot[tag] = {dt: sum(r[3] for r in rows) for dt, rows in S["docs"].items()}
		tot[tag + "_before"] = {dt: sum(r[3] for r in rows if not r[1]) for dt, rows in S["docs"].items()}
	out["doc_totals_equal"] = tot["a"] == tot["b"]
	out["doc_totals_before_cutoff_equal"] = tot["a_before"] == tot["b_before"]
	out["doc_totals"] = {dt: [tot["a"].get(dt), tot["b"].get(dt)] for dt in tot["a"]}
	save(f"compare_{a}_{b}.json", out)
	summary = {k: (v["differ"] if isinstance(v, dict) and "differ" in v else v) for k, v in out.items()}
	log("compare", a=a, b=b, **summary)
	return summary


# ---------------------------------------------------------------- rename: the company, then the abbreviation on every record
def orphan_singles():
	"""Standard Singles linking Company whose module no app on this bench has (prod: Zenoti Settings, Shopify Setting, though
	installed_apps still lists ecommerce_integrations). frappe's Company rename loads and saves every Single linking Company and
	survives only an ImportError: get_module_app's 'Module Zenoti not found' aborts it."""
	from frappe.model.rename_doc import get_link_fields

	if not getattr(frappe.local, "module_app", None):
		frappe.setup_module_map()
	singles = tuple({f["parent"] for f in get_link_fields("Company") if f["issingle"]})
	rows = frappe.db.sql("select name, module from tabDocType where name in %s and issingle = 1 and custom = 0", (singles,)) if singles else []
	return sorted(dt for dt, module in rows if frappe.scrub(module or "") not in frappe.local.module_app)


def set_custom(doctypes, value):
	"""custom = 1: get_controller gives these the plain Document class instead of importing their missing module."""
	if doctypes:
		frappe.db.sql("update tabDocType set custom = %s where name in %s", (value, tuple(doctypes)))
		frappe.db.commit()
		frappe.db.value_cache.clear()  # get_controller reads DocType.custom through this per-connection cache
		for dt in doctypes:
			frappe.clear_cache(doctype=dt)  # also drops this process's cached controller class


@write_step
def rename(backup_checked=0):
	"""Company OLD -> NEW with frappe's own rename, one transaction (684 s on the prod copy). backup_checked=1 skips the backup
	check, for a backup taken outside bench."""
	cos = company_of_record()
	if not cos:
		frappe.throw(f"neither {OLD} nor {NEW} exists", Refused)
	orphans = sorted(set(orphan_singles()) | set(load("orphan_singles.json", [])))  # the file: a killed run left them flipped
	if NEW in cos:
		set_custom(orphans, 0)
		return {"skipped": f"{NEW} already exists", "orphan_singles_restored": orphans}
	save("orphan_singles.json", orphans)
	t0 = time.time()
	set_custom(orphans, 1)
	try:
		frappe.rename_doc("Company", OLD, NEW, force=True, show_alert=False, rebuild_search=False)
		frappe.db.commit()
	except BaseException:
		frappe.db.rollback()  # before the restore below commits
		raise
	finally:
		set_custom(orphans, 0)
	log("company_rename_native", seconds=round(time.time() - t0, 1), orphan_singles=orphans)
	return {"evidence": ev(), "seconds": round(time.time() - t0, 1), "orphan_singles": orphans}


@write_step
def abbr():
	"""Abbreviation TSL -> FFEPL on the renamed company's records (ABBR_DTS) and on every link to them, in plain SQL: the link
	statements go to abbr.sql (a manual replay needs _rn_map) and are applied one by one, a commit each. A re-run after an interrupted
	run converges: the map is rebuilt from both states and every statement only changes values still on TSL."""
	from frappe.model.dynamic_links import get_dynamic_links
	from frappe.model.rename_doc import get_link_fields

	if not frappe.db.exists("Company", NEW):
		frappe.throw(f"{NEW} does not exist: run rename first", Refused)
	if frappe.db.exists("Company", OLD):
		frappe.throw(f"{OLD} exists, so treis already ran: abbr now would repoint its records to {NEW}", Refused)
	other = {dt: n for dt, n in named_with_abbr(NEW).items() if dt not in ABBR_DTS}
	if other:
		frappe.throw(f"{NEW} has records named '... - {OLD_ABBR}' in doctypes abbr does not rename: {other} (rename them first, "
			"or add the doctype to ABBR_DTS)", Refused)
	resume = rn_map_exists()  # an earlier abbr stopped before its end: skip the statements it applied
	log("abbr_start", resume=int(resume))  # first, so a fresh run killed early still marks where its own run starts
	t0 = time.time()
	coll = frappe.db.sql("""select collation_name from information_schema.columns where table_schema = database()
		and table_name = 'tabAccount' and column_name = 'name'""")[0][0]
	frappe.db.sql_ddl("drop table if exists _rn_map")
	frappe.db.sql_ddl(f"""create table _rn_map (dt varchar(140) not null, old varchar(255) not null, new varchar(255) not null,
		primary key (dt, old)) character set utf8mb4 collate {coll}""")
	frappe.db.set_value("Company", NEW, "abbr", NEW_ABBR, update_modified=False)  # committed with the records below
	for dt in ABBR_DTS:  # map from both states, so a rerun after an interrupted run still covers everything
		frappe.db.sql(f"""insert ignore into _rn_map select %s, name, concat(left(name, char_length(name) - {len(OLD_ABBR)}), %s)
			from `tab{dt}` where company = %s and name like %s""", (dt, NEW_ABBR, NEW, "% - " + OLD_ABBR))
		frappe.db.sql(f"""insert ignore into _rn_map select %s, concat(left(name, char_length(name) - {len(NEW_ABBR)}), %s), name
			from `tab{dt}` where company = %s and name like %s""", (dt, OLD_ABBR, NEW, "% - " + NEW_ABBR))
		frappe.db.sql(f"update `tab{dt}` t join _rn_map m on m.dt = %s and m.old = t.name set t.name = m.new", dt)
		for c in dict.fromkeys(tf.options for tf in frappe.get_meta(dt).get_table_fields()):
			frappe.db.sql(f"""update `tab{c}` t join _rn_map m on m.dt = %s and m.old = t.parent set t.parent = m.new
				where t.parenttype = %s""", (dt, dt))
	frappe.db.commit()
	stmts, by_table = [], {}
	for dt in ABBR_DTS:
		for lf in get_link_fields(dt):
			by_table.setdefault((lf["parent"], bool(lf.get("issingle"))), []).append((lf["fieldname"], dt))
	for (parent, single), fields in by_table.items():
		if single:
			for fn, dt in fields:
				stmts.append(f"""update tabSingles s join _rn_map m on m.dt = '{dt}' and m.old = s.value set s.value = m.new
					where s.doctype = {frappe.db.escape(parent)} and s.field = '{fn}'""")
			continue
		if not frappe.db.table_exists(parent):
			continue
		c = cols(parent)
		fields = list(dict.fromkeys(f for f in fields if f[0] in c))
		for k in range(0, len(fields), 40):  # MariaDB joins at most 61 tables
			part = fields[k : k + 40]
			joins = " ".join(f"left join _rn_map m{i} on m{i}.dt = '{dt}' and m{i}.old = t.`{fn}`" for i, (fn, dt) in enumerate(part))
			sets = ", ".join(f"t.`{fn}` = coalesce(m{i}.new, t.`{fn}`)" for i, (fn, dt) in enumerate(part))
			where = " or ".join(f"m{i}.old is not null" for i in range(len(part)))
			stmts.append(f"update `tab{parent}` t {joins} set {sets} where {where}")
	for df in get_dynamic_links():
		p, fn, opt = df["parent"], df["fieldname"], df["options"]
		if frappe.db.table_exists(p) and not frappe.get_meta(p).issingle and {fn, opt} <= cols(p):
			stmts.append(f"update `tab{p}` t join _rn_map m on m.dt = t.`{opt}` and m.old = t.`{fn}` set t.`{fn}` = m.new")
	for tb, cl in frappe.db.sql("""select table_name, column_name from information_schema.columns where table_schema = database()
			and column_name = 'item_tax_rate'"""):
		stmts.append(f"""update `{tb}` set `{cl}` = replace(`{cl}`, ' - {OLD_ABBR}"', ' - {NEW_ABBR}"') where `{cl}` like '% - {OLD_ABBR}"%'""")
	stmts.append("update tabDefaultValue t join _rn_map m on m.old = t.defvalue set t.defvalue = m.new")
	stmts.append("update tabFile t join _rn_map m on m.dt = t.attached_to_doctype and m.old = t.attached_to_name set t.attached_to_name = m.new")
	size = dict(frappe.db.sql("select table_name, data_length from information_schema.tables where table_schema = database()"))
	stmts.sort(key=lambda q: -(size.get(q.split("`")[1], 0) if "`" in q else 0))  # biggest tables first
	stmts = [" ".join(q.split()) for q in stmts]
	with open(ev("abbr.sql"), "w") as f:  # bench mariadb runs mysql with --safe-updates
		f.write("SET SESSION sql_safe_updates=0, sql_select_limit=DEFAULT, max_join_size=DEFAULT; SET SESSION sql_big_selects=1;\n")
		f.write("".join(q + ";\n" for q in stmts))
	log("abbr_plan", seconds=round(time.time() - t0, 1), map_rows=frappe.db.sql("select dt, count(*) from _rn_map group by 1"),
		statements=len(stmts))
	done = set()
	if resume and os.path.exists(ev("steps.jsonl")):
		with open(ev("steps.jsonl")) as f:
			for line in f:
				try:
					r = json.loads(line)
				except ValueError:
					continue
				if r.get("step") == "abbr_start" and not r.get("resume"):
					done = set()  # a fresh abbr started here: what earlier runs applied (e.g. before a restore) does not count
				elif r.get("step") == "abbr_sql" and r.get("q"):
					done.add(r["q"])
	for i, q in enumerate(stmts, 1):
		qh, table = hashlib.sha1(q.encode()).hexdigest()[:16], q.split("`")[1] if "`" in q else q.split()[1]
		if qh in done:  # committed by the interrupted run (re-applying would only change nothing, slowly)
			log("abbr_sql", i=i, of=len(stmts), q=qh, table=table, skipped=1)
			continue
		t = time.time()
		frappe.db.sql(q)
		rows = frappe.db._cursor.rowcount
		frappe.db.commit()  # one statement per transaction: a re-run continues, and frappe's per-transaction write count stays low
		log("abbr_sql", i=i, of=len(stmts), q=qh, table=table, rows=rows, seconds=round(time.time() - t, 1))
	frappe.db.sql_ddl("drop table _rn_map")
	frappe.clear_cache()
	log("abbr_leftover_scan", note="full scans for values still on the old name / abbreviation")
	# leftovers: any company-ish column or key link still on the old name / abbreviation
	left = {}
	for tb, cl in frappe.db.sql("""select table_name, column_name from information_schema.columns where table_schema = database()
			and (column_name like '%%company%%') and data_type in ('varchar', 'text', 'longtext')"""):
		n = frappe.db.sql(f"select count(*) from `{tb}` where `{cl}` = %s", OLD)[0][0]
		if n:
			left[f"{tb}.{cl}"] = n
	for tb, cl in (("tabGL Entry", "account"), ("tabGL Entry", "cost_center"), ("tabStock Ledger Entry", "warehouse"),
			("tabSales Invoice Item", "income_account"), ("tabSales Order Item", "warehouse"), ("tabDelivery Note Item", "warehouse"),
			("tabBin", "warehouse"), ("tabPayment Ledger Entry", "account"), ("tabSales Taxes and Charges", "account_head")):
		n = frappe.db.sql(f"select count(*) from `{tb}` where `{cl}` like %s", "% - " + OLD_ABBR)[0][0]
		if n:
			left[f"{tb}.{cl} ends - {OLD_ABBR}"] = n
	log("rename_leftovers", left=left, total_seconds=round(time.time() - t0, 1))
	return {"evidence": ev("abbr.sql"), "statements": len(stmts), "seconds": round(time.time() - t0, 1), "leftovers": left}


# ---------------------------------------------------------------- code: scripts and settings that name records by " - TSL"
def code_refs():
	"""[(doctype, name, field)] of scripts and settings whose text still names a record '... - TSL': what code rewrites."""
	out = []
	for dt, fields in {"Server Script": ["script"], "Client Script": ["script"], "Property Setter": ["value"],
			"Report": ["query", "report_script", "javascript"], "Custom Field": ["default"]}.items():
		c = cols(dt)
		for f in [f for f in fields if f in c]:
			out += [(dt, name, f) for name, in frappe.db.sql(f"select name from `tab{dt}` where `{f}` like %s", f"% - {OLD_ABBR}%")]
	return out


def gstin_of(value, label):
	"""A confirmed GSTIN: a string in india_compliance's Registered Regular format whose check digit is right."""
	from india_compliance.gst_india.constants import GSTIN_FORMATS
	from india_compliance.gst_india.utils import validate_gstin

	if not isinstance(value, str) or not value.strip():
		frappe.throw(f"{label}: a GSTIN string is required", Refused)
	g = value.strip().upper()
	if not GSTIN_FORMATS["Registered Regular"].match(g):
		frappe.throw(f"{label} {g} is not a regular GSTIN (format check failed)", Refused)
	try:
		return validate_gstin(g, f"{label} {g}")
	except frappe.ValidationError as e:
		frappe.throw(str(e), Refused)


@write_step
def code():
	if frappe.db.exists("Company", OLD):
		frappe.throw(f"{OLD} exists: code runs after rename + abbr and before treis (' - {OLD_ABBR}' names are Treis's own again)",
			Refused)
	if not abbr_done():
		frappe.throw(f"abbr has not finished (_rn_map exists or the abbreviation is not {NEW_ABBR} yet): run abbr first", Refused)
	changed = []
	for dt, name, f in code_refs():
		frappe.db.sql(f"update `tab{dt}` set `{f}` = replace(`{f}`, %s, %s) where name = %s", (f" - {OLD_ABBR}", f" - {NEW_ABBR}", name))
		changed.append(f"{dt} {name}.{f}")
	frappe.db.commit()
	frappe.clear_cache()
	pf = frappe.db.sql_list("select name from `tabPrint Format` where html like %s or html like %s", (f"%{OLD}%", f"% - {OLD_ABBR}%"))
	log("code", replaced=changed, print_formats_to_review=pf)
	return {"replaced": len(changed), "print_formats_to_review": pf}


# ---------------------------------------------------------------- treis: the re-created company and the twins its documents need
def twin_of(dt, name, extra):
	if name in extra.get(dt, {}):
		return extra[dt][name]
	if name and name.endswith(" - " + NEW_ABBR):
		return name[: -len(NEW_ABBR)] + OLD_ABBR
	return None


@write_step
def treis(gstin=None, treis_gstin=None):
	"""Gives the renamed company its own GSTIN, re-creates Treis (abbr TSL) with twins of its records, and merges the Bank Account
	map into extra.json (move_to_treis's extra). gstin: FuelBuddy's confirmed main GSTIN. treis_gstin: Treis's own master GSTIN
	(default: the master GSTIN the company had before the first run, kept in treis_master.json)."""
	if not abbr_done():
		frappe.throw(f"abbr has not finished (_rn_map exists or the abbreviation is not {NEW_ABBR} yet): run abbr first", Refused)
	if not frappe.db.exists("Company", OLD) and code_refs():
		frappe.throw(f"code has not run: {len(code_refs())} scripts / settings still name records '... - {OLD_ABBR}', which mean "
			f"Treis's twins once treis has run: run code first", Refused)
	if not gstin:
		frappe.throw("gstin is required: FuelBuddy's confirmed main GSTIN", Refused)
	gstin = gstin_of(gstin, "gstin")
	pan = gstin[2:12]
	master, first = load("treis_master.json"), False
	if not master:  # first run: Treis's master GSTIN / PAN and every PAN on its addresses, before the master changes
		first, m = True, frappe.db.get_value("Company", NEW, ["gstin", "pan"], as_dict=True)
		if frappe.db.exists("Company", OLD):  # an earlier run created Treis and its treis_master.json is gone
			if not treis_gstin:
				frappe.throw(f"treis_master.json is missing and {NEW}'s master GSTIN looks changed already: pass treis_gstin (Treis's "
					"own master GSTIN)", Refused)
			g = gstin_of(treis_gstin, "treis_gstin")
			master = {"gstin": g, "pan": g[2:12], "pans": [g[2:12]]}
		elif m.pan == pan:
			frappe.throw(f"gstin {gstin} is on Treis's PAN {pan} (the company's master GSTIN today): give FuelBuddy's own GSTIN", Refused)
		else:
			pans = {m.pan} | {x[2:12] for x in frappe.db.sql_list("""select a.gstin from tabAddress a join `tabDynamic Link` d
				on d.parent = a.name and d.parenttype = 'Address' and d.link_doctype = 'Company' and d.link_name = %s
				where ifnull(a.gstin, '') != ''""", NEW)}
			master = {"gstin": m.gstin, "pan": m.pan, "pans": sorted(p for p in pans if p)}
	if master.get("fuelbuddy_gstin", gstin) != gstin:
		frappe.throw(f"gstin {gstin} differs from the first run's {master['fuelbuddy_gstin']} (treis_master.json); gst may already "
			"use that one", Refused)
	old_gstin = gstin_of(treis_gstin, "treis_gstin") if treis_gstin else master["gstin"]
	old_pan = old_gstin[2:12] if treis_gstin else master["pan"]
	if pan in set(master["pans"]) | {old_pan}:
		frappe.throw(f"gstin {gstin} is on Treis's PAN {pan}: give FuelBuddy's own GSTIN", Refused)
	if first:  # only once every check passed: a refused run must not pin a wrong gstin
		save("treis_master.json", {**master, "fuelbuddy_gstin": gstin})
	t0 = time.time()
	src = frappe.db.get_value("Company", NEW, ["default_currency", "country", "enable_perpetual_inventory", "gstin", "pan"],
		as_dict=True)
	if (src.gstin, src.pan) != (gstin, pan):
		frappe.db.set_value("Company", NEW, {"gstin": gstin, "pan": pan}, update_modified=False)
		frappe.db.commit()
	if not frappe.db.exists("Company", OLD):
		c = frappe.get_doc({"doctype": "Company", "company_name": OLD, "abbr": OLD_ABBR, "default_currency": src.default_currency,
			"country": src.country, "create_chart_of_accounts_based_on": "Existing Company", "existing_company": NEW,
			"enable_perpetual_inventory": src.enable_perpetual_inventory, "gst_category": "Registered Regular",
			"gstin": old_gstin, "pan": old_pan})
		c.insert()  # bench execute runs as Administrator: no ignore_permissions needed
		frappe.db.commit()
	elif treis_gstin:
		frappe.db.set_value("Company", OLD, {"gstin": old_gstin, "pan": old_pan}, update_modified=False)
		frappe.db.commit()
	for fy in frappe.get_all("Fiscal Year", filters={"year_start_date": ["<", CUTOFF]}, pluck="name"):
		cos = frappe.get_all("Fiscal Year Company", filters={"parent": fy}, pluck="company")
		if cos and OLD not in cos:
			d = frappe.get_doc("Fiscal Year", fy)
			d.append("companies", {"company": OLD})
			d.save()
	frappe.db.commit()
	log("treis_company", seconds=round(time.time() - t0, 1), accounts=frappe.db.count("Account", {"company": OLD}),
		cost_centers=frappe.db.count("Cost Center", {"company": OLD}), warehouses=frappe.db.count("Warehouse", {"company": OLD}))
	acc_missing = frappe.db.sql(f"""select a.name from tabAccount a where a.company = %s and not exists(select 1 from tabAccount b
		where b.name = concat(left(a.name, char_length(a.name) - {len(NEW_ABBR)}), %s))""", (NEW, OLD_ABBR), pluck=True)
	extra, made, failed = load("extra.json", {}), {}, {}  # merged: hand-added entries survive a re-run
	for dt in ("Warehouse", "Cost Center", "Department", "Sales Taxes and Charges Template", "Purchase Taxes and Charges Template",
			"Item Tax Template"):
		t = time.time()
		made[dt] = sql_twins(dt)
		made[dt + " seconds"] = round(time.time() - t, 1)
	for name in frappe.get_all("Bank Account", filters={"company": NEW}, pluck="name"):  # no abbreviation in its name: a new name + extra map
		try:
			d = frappe.copy_doc(frappe.get_doc("Bank Account", name))
			d.company, d.account_name, d.integration_id, d.is_default = OLD, d.account_name + " " + OLD_ABBR, None, 0
			if d.account and d.account.endswith(" - " + NEW_ABBR):
				d.account = d.account[: -len(NEW_ABBR)] + OLD_ABBR
			twin = f"{d.account_name} - {d.bank}"  # ERPNext's Bank Account autoname
			if not frappe.db.exists("Bank Account", {"name": twin, "company": OLD}):  # a re-run reuses its copy
				d.insert()
				frappe.db.commit()
				twin = d.name
			extra.setdefault("Bank Account", {})[name] = twin
		except Exception as e:
			frappe.db.rollback()
			failed.setdefault("Bank Account", []).append(f"{name}: {str(e)[:200]}")
	gs = frappe.get_single("GST Settings")
	if not [r for r in gs.gst_accounts if r.company == OLD]:
		for r in [r for r in gs.gst_accounts if r.company == NEW]:
			row = {k: (twin_of("Account", v, extra) or v if isinstance(v, str) and v.endswith(" - " + NEW_ABBR) else v)
				for k, v in r.as_dict().items() if k not in ("name", "idx", "parent", "parentfield", "parenttype", "creation", "modified",
				"owner", "modified_by", "doctype")}
			row["company"] = OLD
			gs.append("gst_accounts", row)
		gs.flags.ignore_mandatory = True
		gs.save()
		frappe.db.commit()
	save("extra.json", extra)
	log("treis_twins", seconds=round(time.time() - t0, 1), made=made, failed={k: [len(v), v[:5]] for k, v in failed.items()},
		extra={k: len(v) for k, v in extra.items()}, accounts_without_twin=acc_missing[:30], n_accounts_without_twin=len(acc_missing))
	defaults = set_treis_defaults()  # here, so the move's stock hand-over can never post to ERPNext's own picks
	return {"evidence": ev("extra.json"), "fuelbuddy_gstin": gstin, "treis_gstin": old_gstin, "failed": failed,
		"extra": {k: len(v) for k, v in extra.items()}, "accounts_without_twin": len(acc_missing), "defaults_changed": defaults}


def sql_twins(dt):
	"""Copy every NEW record of dt named '... - FFEPL' to OLD as '... - TSL' (and its child rows) in one INSERT ... SELECT each."""
	def swap(col):
		return (f"if(t.`{col}` like '%% - {NEW_ABBR}', concat(left(t.`{col}`, char_length(t.`{col}`) - {len(NEW_ABBR)}), "
			f"'{OLD_ABBR}'), t.`{col}`)")

	maps = ("Account", "Cost Center", "Warehouse", "Department")

	def select(t, meta, header):
		order = frappe.db.sql_list("""select column_name from information_schema.columns where table_schema = database()
			and table_name = %s order by ordinal_position""", "tab" + t)
		links = {f.fieldname for f in meta.fields if f.fieldtype == "Link" and f.options in maps}
		out = []
		for c in order:
			if c == "name":
				out.append(swap("name") if header else f"left(md5(concat(t.name, '{OLD_ABBR}')), 10)")
			elif c == "parent" and not header:
				out.append(swap("parent"))
			elif c == "company":
				out.append(frappe.db.escape(OLD))
			elif c in links or c == "old_parent":
				out.append(swap(c))
			elif c in ("lft", "rgt", "is_default", "default"):
				out.append("0")
			elif c in ("creation", "modified"):
				out.append("now(6)")
			else:
				out.append(f"t.`{c}`")
		return order, out

	meta = frappe.get_meta(dt)
	order, sel = select(dt, meta, True)
	new_name = f"concat(left(t.name, char_length(t.name) - {len(NEW_ABBR)}), '{OLD_ABBR}')"
	frappe.db.sql(f"""insert into `tab{dt}` ({", ".join(f"`{c}`" for c in order)}) select {", ".join(sel)} from `tab{dt}` t
		where t.company = %s and t.name like %s and not exists(select 1 from `tab{dt}` x where x.name = {new_name})""",
		(NEW, "% - " + NEW_ABBR))
	made = frappe.db.sql(f"select count(*) from `tab{dt}` where company = %s", OLD)[0][0]
	for tf in meta.get_table_fields():
		cm = frappe.get_meta(tf.options)
		corder, csel = select(tf.options, cm, False)
		frappe.db.sql(f"""insert ignore into `tab{tf.options}` ({", ".join(f"`{c}`" for c in corder)}) select {", ".join(csel)}
			from `tab{tf.options}` t join `tab{dt}` p on p.name = t.parent and p.company = %s
			where t.parenttype = %s and t.parentfield = %s and not exists(select 1 from `tab{tf.options}` x where x.parent = {swap("parent")}
				and x.parenttype = t.parenttype and x.parentfield = t.parentfield)""", (NEW, dt, tf.fieldname))
	if meta.get("is_tree") or meta.has_field("lft"):
		from frappe.utils.nestedset import rebuild_tree

		rebuild_tree(dt, meta.get("nsm_parent_field") or "parent_" + frappe.scrub(dt))
	frappe.db.commit()
	return made


@write_step
def treis_defaults():
	"""Treis's Company account / cost center / warehouse defaults = the twins of FuelBuddy's (treis also does this at its end)."""
	need_both("treis_defaults")
	return {"changed": set_treis_defaults()}


def set_treis_defaults():
	"""ERPNext picked other defaults when Treis was created; its default inventory account then booked every warehouse without its
	own account to "Stock In Hand FMS - TSL" in the rehearsal's hand-over."""
	f = frappe.get_doc("Company", NEW)
	vals = {}
	for df in frappe.get_meta("Company").fields:
		if df.fieldtype != "Link" or df.options not in ("Account", "Cost Center", "Warehouse"):
			continue
		fv = f.get(df.fieldname)
		tw = fv[: -len(NEW_ABBR)] + OLD_ABBR if fv and fv.endswith(" - " + NEW_ABBR) else fv
		if tw and not frappe.db.exists(df.options, tw):
			print("no twin, left as is:", df.fieldname, fv)
			continue
		if (frappe.db.get_value("Company", OLD, df.fieldname) or None) != (tw or None):
			vals[df.fieldname] = tw or None
	if vals:
		frappe.db.set_value("Company", OLD, vals, update_modified=False)
	frappe.db.commit()
	frappe.clear_cache()
	log("treis_defaults", changed=vals)
	return vals


# ---------------------------------------------------------------- gst: Treis keeps its addresses + GSTIN, FuelBuddy gets its own
@write_step
def gst(gstins=None):
	"""gstins: FuelBuddy's GSTINs, one per state (a list, or the same as a JSON string), all on the PAN treis gave it and including
	its master GSTIN; every state of a Treis address on Treis's own PAN needs one. A re-run must pass the same list."""
	need_both("gst")
	if not os.path.exists(ev("treis_master.json")):
		frappe.throw("treis has not run (no treis_master.json): run treis first", Refused)
	try:
		gstins = json.loads(gstins) if isinstance(gstins, str) else gstins
	except ValueError:
		gstins = None
	if not isinstance(gstins, list) or not gstins or not all(isinstance(g, str) and g.strip() for g in gstins):
		frappe.throw("gstins must be a list of FuelBuddy's GSTINs, one per state, e.g. ['06...', '07...']", Refused)
	gstins = [gstin_of(g, "GSTIN") for g in gstins]
	new_gstin, new_pan = frappe.db.get_value("Company", NEW, ["gstin", "pan"])
	by_state = {g[:2]: g for g in gstins}
	if len(by_state) < len(gstins):
		frappe.throw("gstins: one GSTIN per state", Refused)
	if {g[2:12] for g in gstins} != {new_pan}:
		frappe.throw(f"gstins: every GSTIN must be on {NEW}'s PAN {new_pan} (set by treis)", Refused)
	if new_gstin not in gstins:
		frappe.throw(f"gstins must include {NEW}'s master GSTIN {new_gstin}", Refused)
	t0 = time.time()
	saved = load("gst_map.json")
	if saved:  # a re-run: never copy the copied addresses again
		if saved["gstins"] != by_state:
			frappe.throw(f"gstins differ from the earlier run's {sorted(saved['gstins'].values())} (gst_map.json)", Refused)
		copies = set(saved["address_map"].values())
		have = set(frappe.db.sql_list("""select parent from `tabDynamic Link` where parenttype = 'Address' and link_doctype = 'Company'
			and link_name = %s and parent in %s""", (NEW, tuple(copies)))) if copies else set()
		if have != copies:
			frappe.throw(f"gst_map.json does not match the database: {len(copies - have)} of its {len(copies)} address copies are missing "
				f"or not linked to {NEW}. " + (f"Its run never committed (killed, or the database was restored): delete {ev('gst_map.json')} "
				"and run gst again" if not have else "Fix those addresses by hand first"), Refused)
		amap = {o: [n, frappe.get_doc("Address", n).get_display()] for o, n in saved["address_map"].items()}
		gmap, old_gstin = saved["gstin_map"], saved["treis_gstin"]
		log("gst_addresses_reused", address_map=saved["address_map"], gstin_map=gmap)
	else:
		old_gstin, amap, gmap = gst_addresses(by_state)
	gst_documents(amap, gmap, old_gstin, new_gstin, t0)
	return {"evidence": ev("gst_map.json"), "seconds": round(time.time() - t0, 1), "gstin_map": gmap, "addresses_copied": len(amap)}


def gst_addresses(by_state):
	# Treis's own PAN = the PAN of the GSTIN its documents from the cutoff on carry (the Company master's GSTIN field differs)
	main = frappe.db.sql_list("""select company_gstin from `tabSales Invoice` where company = %s and posting_date >= %s
		and ifnull(company_gstin, '') != '' group by 1 order by count(*) desc limit 1""", (NEW, CUTOFF))
	if not main:
		frappe.throw(f"no Sales Invoice of {NEW} from {CUTOFF} on has a company GSTIN: Treis's own PAN is unknown", Refused)
	main = main[0]
	pan = main[2:12]
	addrs = frappe.db.sql("""select a.name, a.gstin from tabAddress a join `tabDynamic Link` d on d.parent = a.name
		and d.parenttype = 'Address' and d.link_doctype = 'Company' and d.link_name = %s""", NEW)
	new_pan = frappe.db.get_value("Company", NEW, "pan")
	if pan == new_pan or any(g and g[2:12] == new_pan for a, g in addrs):
		frappe.throw(f"the address split already ran ({NEW}'s own PAN {new_pan} is on its documents or addresses) but gst_map.json "
			f"is missing: put it back in {ev()} before running gst again", Refused)
	missing =[f"{g[:2]} ({a} {g})" for a, g in addrs if g and g[2:12] == pan and g[:2] not in by_state]
	if missing:
		frappe.throw(f"gstins has no FuelBuddy GSTIN for these states of Treis's own addresses: {', '.join(missing)}", Refused)
	gmap, amap, other = {}, {}, []
	for a, g in addrs:
		frappe.db.sql("""update `tabDynamic Link` set link_name = %s where parenttype = 'Address' and parent = %s
			and link_doctype = 'Company' and link_name = %s""", (OLD, a, NEW))  # every Treis address stays with Treis's history
		if g and g[2:12] != pan:
			other.append([a, g])  # another entity's GSTIN on a Treis address: history only, no FuelBuddy copy
			continue
		src = frappe.get_doc("Address", a)
		d = frappe.copy_doc(src)
		d.address_title = NEW
		if g:
			d.gstin = gmap.setdefault(g, by_state[g[:2]])
		d.links = []
		d.append("links", {"link_doctype": "Company", "link_name": NEW})
		d.insert()
		amap[a] = [d.name, d.get_display()]
	save("gst_map.json", {"gstins": by_state, "treis_gstin": main, "address_map": {k: v[0] for k, v in amap.items()},
		"gstin_map": gmap, "other_entity_addresses_kept_with_treis": other})  # before the commit: a re-run never copies the copies
	frappe.db.commit()
	log("gst_addresses", treis_pan=pan, address_map={k: v[0] for k, v in amap.items()}, gstin_map=gmap,
		other_entity_addresses_kept_with_treis=other)
	return main, amap, gmap


def gst_documents(amap, gmap, old_gstin, new_gstin, t0):
	frappe.db.sql("drop temporary table if exists gst_map")
	frappe.db.sql("create temporary table gst_map (kind varchar(10), old varchar(255), new varchar(255), disp longtext, primary key (kind, old))")
	for o, (n, disp) in amap.items():
		frappe.db.sql("insert into gst_map values ('Address', %s, %s, %s)", (o, n, disp))
	for o, n in gmap.items():
		frappe.db.sql("insert into gst_map values ('GSTIN', %s, %s, null)", (o, n))
	disp_of = {"dispatch_address_name": "dispatch_address", "source_warehouse_address": "source_address_display",
		"target_warehouse_address": "target_address_display"}
	stats = {}
	for p in frappe.db.sql_list("""select parent from tabDocField where fieldname = 'company' and fieldtype = 'Link' and options = 'Company'
			union select dt from `tabCustom Field` where fieldname = 'company' and fieldtype = 'Link' and options = 'Company'"""):
		if not frappe.db.table_exists(p) or p in ("Company", "GL Entry"):
			continue
		m = frappe.get_meta(p)
		if m.istable or m.issingle:
			continue
		c = cols(p)
		df = next((f for f in ("posting_date", "transaction_date", "date") if f in c), None)
		if not df:
			continue
		cond = f"t.company = %(co)s and t.`{df}` >= %(cut)s"
		if KEEP_EINVOICED:
			for ef in ("irn", "ewaybill"):
				if ef in c:
					cond += f" and ifnull(t.`{ef}`, '') = ''"
		for f in m.fields:
			if f.fieldtype == "Link" and f.options == "Address" and f.fieldname in c:
				disp = disp_of.get(f.fieldname, f.fieldname + "_display")
				sd = f", t.`{disp}` = m.disp" if disp in c else ""
				frappe.db.sql(f"""update `tab{p}` t join gst_map m on m.kind = 'Address' and m.old = t.`{f.fieldname}`
					set t.`{f.fieldname}` = m.new{sd} where {cond}""", {"co": NEW, "cut": CUTOFF})
		for gf in ("company_gstin", "bill_from_gstin", "bill_to_gstin"):
			if gf in c:
				frappe.db.sql(f"""update `tab{p}` t join gst_map m on m.kind = 'GSTIN' and m.old = t.`{gf}` set t.`{gf}` = m.new
					where {cond}""", {"co": NEW, "cut": CUTOFF})
		stats[p] = frappe.db.sql(f"""select sum(company_gstin = %(n)s), sum(company_gstin = %(o)s) from `tab{p}` t
			where t.company = %(co)s and t.`{df}` >= %(cut)s""", {"n": new_gstin, "o": old_gstin, "co": NEW, "cut": CUTOFF})[0] \
			if "company_gstin" in c else None
		frappe.db.commit()
	if "company_gstin" in cols("GL Entry"):
		ex = ""
		if KEEP_EINVOICED:
			ex = """and not exists(select 1 from `tabSales Invoice` s where g.voucher_type = 'Sales Invoice' and s.name = g.voucher_no
				and (ifnull(s.irn, '') != '' or ifnull(s.ewaybill, '') != ''))""" if {"irn", "ewaybill"} <= cols("Sales Invoice") else ""
		frappe.db.sql(f"""update `tabGL Entry` g join gst_map m on m.kind = 'GSTIN' and m.old = g.company_gstin
			set g.company_gstin = m.new where g.company = %s and g.posting_date >= %s {ex}""", (NEW, CUTOFF))
		frappe.db.commit()
	log("gst_documents", seconds=round(time.time() - t0, 1), new_vs_old_gstin_from_cutoff={k: v for k, v in stats.items() if v and any(v)})


# ---------------------------------------------------------------- after the move (phase 2): reposts, stock chain, AR / AP split
@write_step
def riv_company():
	"""Queued reposts follow their voucher's company (ERPNext's own RIV.set_company rule); FuelBuddy's warehouse map would drop a
	moved voucher's stock GL."""
	need_both("riv_company")
	n = {}
	for vt in frappe.db.sql_list("select distinct voucher_type from `tabRepost Item Valuation` where ifnull(voucher_type, '') != ''"):
		frappe.db.sql(f"""update `tabRepost Item Valuation` r join `tab{vt}` v on v.name = r.voucher_no set r.company = v.company
			where r.voucher_type = %s and r.company != v.company""", vt)
		n[vt] = frappe.db._cursor.rowcount
	# Item-and-Warehouse reposts dated before the cutoff: that warehouse's history now sits in its Treis twin
	frappe.db.sql(f"""update `tabRepost Item Valuation` r join `tabWarehouse` w
			on w.name = concat(left(r.warehouse, char_length(r.warehouse) - {len(NEW_ABBR)}), %s)
		set r.warehouse = w.name, r.company = w.company where r.based_on = 'Item and Warehouse' and r.posting_date < %s
		and r.company = %s and r.warehouse like %s and r.docstatus < 2""", (OLD_ABBR, CUTOFF, NEW, "% - " + NEW_ABBR))
	n["Item and Warehouse"] = frappe.db._cursor.rowcount
	frappe.db.commit()
	log("riv_company", updated=n)
	return {"updated": n}


@read_step
def chain():
	"""FuelBuddy's first stock row after the cutoff must continue from the qty its Treis twin closed with the day before (moved rows
	are gone from the FuelBuddy warehouse; a hand-over receipt there must not count that stock twice)."""
	ho = tuple(frappe.db.sql_list("select name from `tabStock Entry` where remarks like %s", "move_to_ffe reverse stock hand-over%")) or ("",)
	res = {"pairs": 0, "ok": 0, "doubled": [], "other": [], "nothing_after": 0, "closed_at_zero": 0}
	for item, wt in frappe.db.sql("""select distinct item_code, warehouse from `tabStock Ledger Entry` where company = %s
			and is_cancelled = 0 and posting_date < %s""", (OLD, CUTOFF)):
		res["pairs"] += 1
		q = frappe.db.sql("""select qty_after_transaction from `tabStock Ledger Entry` where item_code = %s and warehouse = %s
			and is_cancelled = 0 and posting_date < %s and voucher_no not in %s order by posting_date desc, posting_time desc, creation desc
			limit 1""", (item, wt, CUTOFF, ho))
		q = flt(q[0][0]) if q else 0
		wf = wt[: -len(OLD_ABBR)] + NEW_ABBR
		f = frappe.db.sql("""select qty_after_transaction - actual_qty, voucher_no from `tabStock Ledger Entry` where item_code = %s
			and warehouse = %s and is_cancelled = 0 and posting_date >= %s and voucher_no not in %s
			order by posting_date, posting_time, creation limit 1""", (item, wf, CUTOFF, ho))
		if not f:
			res["nothing_after"] += 1
			continue
		prev = flt(f[0][0])
		if abs(prev - q) < 0.001:
			res["ok"] += 1
			res["closed_at_zero"] += not q
		elif q and abs(prev - 2 * q) < 0.001:
			res["doubled"].append([item, wf, q, prev, f[0][1]])
		else:
			res["other"].append([item, wf, q, prev, f[0][1]])
	log("chain", pairs=res["pairs"], ok=res["ok"], closed_at_zero=res["closed_at_zero"], nothing_after=res["nothing_after"],
		doubled=len(res["doubled"]), other=len(res["other"]), doubled_first=res["doubled"][:10], other_first=res["other"][:20])
	return {k: (len(v) if isinstance(v, list) else v) for k, v in res.items()}


@read_step
def split():
	"""After the move: payments / journals in one company that settle a document in the other (AR / AP split across the two)."""
	# one row per settling PLE row: the settled document's company from a distinct list (a JE with 50 party rows counted once)
	rows = frappe.db.sql("""select p.company, d.company, p.party_type, count(*), sum(p.amount) from `tabPayment Ledger Entry` p
		join (select distinct voucher_type, voucher_no, company from `tabPayment Ledger Entry`
			where against_voucher_no = voucher_no and delinked = 0) d on d.voucher_type = p.against_voucher_type and d.voucher_no = p.against_voucher_no
		where p.delinked = 0 and p.voucher_no != p.against_voucher_no and p.company != d.company group by 1, 2, 3""")
	ar = frappe.db.sql("""select company, party_type, sum(amount) from `tabPayment Ledger Entry` where delinked = 0 group by 1, 2""")
	log("split", cross_company_settlements=rows, outstanding_by_company=ar)
	return {"cross_company_settlements": rows, "outstanding_by_company": ar}
