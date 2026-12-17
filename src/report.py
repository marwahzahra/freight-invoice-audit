"""Chart: real diesel prices driving the fuel surcharge, and overcharges found by check."""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def main():
    s = json.load(open(ROOT / "output/summary.json"))
    d = pd.read_csv(ROOT / "data/raw/eia_diesel_weekly_2026.csv", parse_dates=["week_start"])
    t = json.load(open(ROOT / "data/contract/terms.json"))
    d["fsc"] = ((d.diesel_usd_per_gal - t["fsc_base_diesel_usd"]) / t["fsc_mpg"]).clip(lower=0).round(2)

    fig, (a, b) = plt.subplots(1, 2, figsize=(12, 4.2), gridspec_kw={"width_ratios": [1.15, 1]})
    a.plot(d.week_start, d.diesel_usd_per_gal, color="#1f4e79", lw=2)
    a.set_ylabel("Diesel, $/gal (EIA weekly U.S. retail)")
    a2 = a.twinx()
    a2.step(d.week_start, d.fsc, where="post", color="#c55a11", lw=1.4)
    a2.set_ylabel("Fuel surcharge, $/mile", color="#c55a11")
    a.set_title("Real 2026 diesel prices set the weekly fuel surcharge", loc="left", fontsize=11)
    a.spines["top"].set_visible(False); a2.spines["top"].set_visible(False)

    bc = pd.DataFrame(s["by_check"]).sort_values("overcharge_usd")
    labels = bc.check_name.str.replace("_", " ").str.title().str.replace("Bol", "BOL").str.replace("Fsc", "FSC")
    b.barh(labels, bc.overcharge_usd / 1000, color="#1f4e79")
    for y, (v, n) in enumerate(zip(bc.overcharge_usd, bc.invoices)):
        b.text(v / 1000 + 2, y, f"${v/1000:,.1f}K · {n} inv", va="center", fontsize=8.5)
    b.set_xlabel("Overcharge found, $K")
    b.set_xlim(0, bc.overcharge_usd.max() / 1000 * 1.35)
    b.set_title(f"${s['overcharge_usd']/1000:,.0f}K overbilled on {s['invoices_disputed']} of "
                f"{s['invoices_audited']:,} invoices", loc="left", fontsize=11)
    for sp in ("top", "right"): b.spines[sp].set_visible(False)
    fig.tight_layout()
    (ROOT / "output/figures").mkdir(parents=True, exist_ok=True)
    fig.savefig(ROOT / "output/figures/audit_summary.png", dpi=150)


if __name__ == "__main__":
    main()
