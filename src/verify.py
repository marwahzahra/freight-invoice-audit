"""Score the audit against the planted-error answer key and run sanity checks. Exits 1 on failure."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from audit import ROOT, run  # noqa: E402


def main():
    con, s = run()
    key = pd.read_csv(ROOT / "data/answer_key.csv")
    flags = con.execute("select invoice_id, check_name as error_type from exceptions").df()
    m = key.merge(flags, how="outer", on=["invoice_id", "error_type"], indicator=True)
    tp, fn, fp = (m._merge == "both").sum(), (m._merge == "left_only").sum(), (m._merge == "right_only").sum()
    rows = []
    for t, g in m.groupby("error_type"):
        rows.append((t, (g._merge == "both").sum(), (g._merge == "left_only").sum(), (g._merge == "right_only").sum()))
    print(f"{'check':24}{'caught':>8}{'missed':>8}{'false':>8}")
    for r in rows:
        print(f"{r[0]:24}{r[1]:>8}{r[2]:>8}{r[3]:>8}")
    print(f"{'TOTAL':24}{tp:>8}{fn:>8}{fp:>8}")

    checks = {
        "every planted error caught": fn == 0,
        "no false alarms": fp == 0,
        "approved spot-rate loads not flagged on rate": con.execute("""
            select count(*) from exceptions x join expected e using (bol)
            where e.is_spot and x.check_name = 'RATE_OVER_CONTRACT'""").fetchone()[0] == 0,
        "real detention (POD-supported) loads billed correctly pass": con.execute("""
            select count(*) from inv v join expected e using (bol)
            where e.supported_det_hours > 0 and v.billed_det_hours = e.supported_det_hours
              and v.invoice_id in (select invoice_id from exceptions where check_name = 'DETENTION_UNSUPPORTED')""").fetchone()[0] == 0,
        "every ship week has an EIA diesel price": con.execute("""
            select count(*) from shipments s left join fsc_by_week f on f.week_start = date_trunc('week', s.ship_date)
            where f.week_start is null""").fetchone()[0] == 0,
        "dispute log ties to summary": abs(con.execute("select sum(variance_usd) from dispute_log where variance_usd > 0").fetchone()[0]
                                           - s["overcharge_usd"]) < 0.01,
        "accrual excludes loads invoiced by close": con.execute("""
            select count(*) from accrual a join invoices i using (bol) where i.invoice_date <= date '2026-11-30'""").fetchone()[0] == 0,
        "accrual covers only loads delivered by close": con.execute(
            "select count(*) from accrual where delivery_date > date '2026-11-30'").fetchone()[0] == 0,
    }
    ok = True
    for k, v in checks.items():
        print(("PASS " if v else "FAIL ") + k)
        ok &= bool(v)
    print(f"{sum(checks.values())}/{len(checks)} checks passed")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
