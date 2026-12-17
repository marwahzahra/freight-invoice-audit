"""Run the freight invoice audit and the month-end accrual; write outputs/ files and a summary."""
import json
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output"
CLOSE_DATE = "2026-11-30"


def load(con):
    d = ROOT / "data"
    reads = {
        "shipments": d / "tms/shipments.csv", "pod": d / "tms/proof_of_delivery.csv",
        "lane_rates": d / "contract/lane_rates.csv", "diesel": d / "raw/eia_diesel_weekly_2026.csv",
        "invoices": d / "ap/invoices.csv", "invoice_lines": d / "ap/invoice_lines.csv",
    }
    for name, path in reads.items():
        con.execute(f"create or replace table {name} as select * from read_csv_auto('{path}')")
    terms = json.load(open(d / "contract/terms.json"))
    nums = {k: v for k, v in terms.items() if isinstance(v, (int, float))}
    con.execute("create or replace table terms as select " + ", ".join(f"{v}::double as {k}" for k, v in nums.items()))
    con.execute(f"create or replace table close_params as select date '{CLOSE_DATE}' as close_date")


def run(db=":memory:"):
    con = duckdb.connect(db)
    load(con)
    con.execute(open(ROOT / "sql/audit.sql").read())
    OUT.mkdir(exist_ok=True)
    dl = con.execute("select * from dispute_log").df()
    dl.to_csv(OUT / "dispute_log.csv", index=False)
    acc = con.execute("select * from accrual order by delivery_date, bol").df()
    acc.to_csv(OUT / "accrual_2026-11.csv", index=False)

    billed = con.execute("select sum(billed_total), count(*) from inv").fetchone()
    disputes = dl[dl.variance_usd > 0]
    by_type = (disputes.groupby("check_name")
               .agg(invoices=("invoice_id", "nunique"), overcharge_usd=("variance_usd", "sum"))
               .sort_values("overcharge_usd", ascending=False).round(2))
    by_carrier = (disputes.groupby("carrier")
                  .agg(invoices=("invoice_id", "nunique"), overcharge_usd=("variance_usd", "sum")).round(2))
    carrier_billed = con.execute("select carrier, sum(billed_total) b from inv group by 1").df().set_index("carrier")
    by_carrier["pct_of_billed"] = (100 * by_carrier.overcharge_usd / carrier_billed.loc[by_carrier.index, "b"]).round(2)
    by_carrier = by_carrier.sort_values("pct_of_billed", ascending=False)
    under = dl[dl.variance_usd < 0]

    # How good was the accrual? Compare it with what was later approved for the same loads.
    later = con.execute(f"""
        select a.bol, a.accrual_usd, v.billed_total,
               v.billed_total - coalesce((select sum(variance_usd) from dispute_log d
                                          where d.invoice_id = v.invoice_id and d.variance_usd > 0), 0) as approved_usd
        from accrual a join inv v on v.bol = a.bol and v.bill_seq = 1
        where v.invoice_date > date '{CLOSE_DATE}'""").df()
    # A common shortcut: accrue every open load at the average approved cost per load of the prior 2 months
    avg = con.execute(f"""
        select avg(exp_total) from expected_total
        where delivery_date between date '{CLOSE_DATE}' - interval 60 day and date '{CLOSE_DATE}'""").fetchone()[0]
    acc_err = later.accrual_usd.sum() - later.approved_usd.sum()
    naive_err = avg * len(later) - later.approved_usd.sum()

    summary = {
        "invoices_audited": int(billed[1]), "billed_usd": round(billed[0], 2),
        "invoices_disputed": int(disputes.invoice_id.nunique()),
        "overcharge_usd": round(disputes.variance_usd.sum(), 2),
        "overcharge_pct_of_billed": round(100 * disputes.variance_usd.sum() / billed[0], 2),
        "underbilled_invoices": int(under.invoice_id.nunique()),
        "underbilled_usd": round(-under.variance_usd.sum(), 2),
        "by_check": by_type.reset_index().to_dict("records"),
        "by_carrier": by_carrier.reset_index().to_dict("records"),
        "accrual": {
            "close_date": CLOSE_DATE, "open_loads": len(acc), "accrual_usd": round(acc.accrual_usd.sum(), 2),
            "loads_billed_since_close": len(later),
            "lane_level_error_usd": round(acc_err, 2),
            "lane_level_error_pct": round(100 * acc_err / later.approved_usd.sum(), 2),
            "average_cost_error_usd": round(naive_err, 2),
            "average_cost_error_pct": round(100 * naive_err / later.approved_usd.sum(), 2),
            "carriers_billed_over_approved_usd": round(later.billed_total.sum() - later.approved_usd.sum(), 2),
        },
    }
    json.dump(summary, open(OUT / "summary.json", "w"), indent=2, default=float)
    return con, summary


if __name__ == "__main__":
    _, s = run()
    print(json.dumps({k: v for k, v in s.items() if k not in ("by_carrier",)}, indent=1, default=float))
