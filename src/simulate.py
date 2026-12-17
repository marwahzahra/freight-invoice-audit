"""Simulate a year of inbound truckload freight to one plant, plus the carrier invoices for it.

Real input: weekly U.S. No. 2 diesel retail prices from the EIA (data/raw).
Simulated: the rate contract, the TMS shipment records, proof-of-delivery (POD) records and
carrier invoices. A known share of invoices carries a planted billing error, written to an
answer key the audit never reads (data/answer_key.csv), so the audit can be scored.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RNG = np.random.default_rng(20261216)

CLOSE_DATE = pd.Timestamp("2026-11-30")   # month-end being closed
DATA_CUTOFF = pd.Timestamp("2026-12-15")  # last day of invoices in the extract

ORIGINS = [  # supplier city, one-way miles to the plant (rounded road miles)
    ("Reno, NV", 220), ("Sparks, NV", 225), ("Sacramento, CA", 115), ("Stockton, CA", 75),
    ("Fresno, CA", 155), ("Los Angeles, CA", 370), ("Ontario, CA", 410), ("San Diego, CA", 490),
    ("Phoenix, AZ", 740), ("Tucson, AZ", 850), ("Las Vegas, NV", 560), ("Salt Lake City, UT", 740),
    ("Portland, OR", 640), ("Seattle, WA", 810), ("Boise, ID", 600), ("Denver, CO", 1250),
    ("Dallas, TX", 1720), ("Austin, TX", 1720), ("Monterrey, MX (border xfer Laredo, TX)", 1720),
    ("Chicago, IL", 2130), ("Detroit, MI", 2390), ("Atlanta, GA", 2470), ("Columbus, OH", 2370),
    ("Memphis, TN", 2060),
]
CARRIERS = [f"Carrier {c}" for c in "ABCDEFGH"]

CONTRACT_TERMS = {
    "fsc_base_diesel_usd": 1.25,   # surcharge starts above this diesel price
    "fsc_mpg": 6.0,                # surcharge per mile = (diesel - base) / mpg, rounded to the cent
    "fsc_price_week": "EIA weekly price for the week containing the ship date (week starts Monday)",
    "min_charge_usd": 450.0,
    "detention_free_hours": 2.0,
    "detention_rate_per_hour": 75.0,
    "detention_increment_hours": 0.25,
    "stop_off_usd": 100.0,
    "lumper": "pass-through at the receipt amount; not payable without a receipt",
    "audit_tolerance_usd": 1.00,
}

ERROR_TYPES = {  # share of invoices with each planted error
    "RATE_OVER_CONTRACT": 0.020,
    "MILES_OVER_LANE": 0.012,
    "FSC_WRONG_WEEK": 0.018,
    "DUPLICATE_BILL": 0.010,
    "DETENTION_UNSUPPORTED": 0.012,
    "LUMPER_NO_RECEIPT": 0.006,
    "STOP_OFF_OVER": 0.006,
    "NO_MATCHING_BOL": 0.004,
}


def diesel():
    d = pd.read_csv(ROOT / "data/raw/eia_diesel_weekly_2026.csv", parse_dates=["week_start"])
    return d


def fsc_rate(price):
    t = CONTRACT_TERMS
    return max(0.0, round((price - t["fsc_base_diesel_usd"]) / t["fsc_mpg"], 2))


def week_of(ts):
    return ts - pd.Timedelta(days=ts.weekday())


def build_contract():
    rows = []
    for i, (origin, miles) in enumerate(ORIGINS):
        carriers = RNG.choice(CARRIERS, size=RNG.integers(1, 3), replace=False)
        for c in carriers:
            base = 3.40 if miles < 300 else 2.85 if miles < 900 else 2.35
            rows.append({"lane_id": f"L{i+1:02d}", "origin": origin, "destination": "Plant (Bay Area, CA)",
                         "lane_miles": miles, "carrier": c,
                         "rate_per_mile": round(base * RNG.uniform(0.9, 1.12), 2)})
    return pd.DataFrame(rows)


def build_shipments(contract, n=6200):
    lanes = contract.sample(n=n, replace=True, random_state=7).reset_index(drop=True)
    ship = pd.Timestamp("2026-01-05") + pd.to_timedelta(RNG.integers(0, 344, n), unit="D")
    transit = np.ceil(lanes["lane_miles"] / 500).astype(int)
    s = pd.DataFrame({
        "bol": [f"BOL{100000+i}" for i in range(n)],
        "carrier": lanes["carrier"], "lane_id": lanes["lane_id"], "lane_miles": lanes["lane_miles"],
        "ship_date": ship, "delivery_date": ship + pd.to_timedelta(transit, unit="D"),
        "extra_stops": RNG.choice([0, 0, 0, 0, 0, 0, 1, 1, 2], n),
        "weight_lb": RNG.integers(18000, 44000, n),
    })
    spot = RNG.random(n) < 0.05  # approved spot moves: billed at the spot quote, not contract
    s["spot_rate_per_mile"] = np.where(spot, (lanes["rate_per_mile"] * RNG.uniform(1.1, 1.35, n)).round(2), np.nan)
    return s[s["delivery_date"] <= DATA_CUTOFF].reset_index(drop=True)


def build_pod(s):
    n = len(s)
    arr = s["delivery_date"] + pd.to_timedelta(RNG.integers(6 * 60, 16 * 60, n), unit="m")
    dwell = np.where(RNG.random(n) < 0.12, RNG.uniform(2.3, 7.0, n), RNG.uniform(0.5, 1.9, n))
    lumper = np.where(RNG.random(n) < 0.08, RNG.integers(120, 380, n).astype(float), np.nan)
    return pd.DataFrame({"bol": s["bol"], "arrival_ts": arr,
                         "departure_ts": arr + pd.to_timedelta(np.round(dwell * 60), unit="m"),
                         "lumper_receipt_usd": lumper})


def det_hours(dwell_h):
    t = CONTRACT_TERMS
    over = max(0.0, dwell_h - t["detention_free_hours"])
    return np.floor(over / t["detention_increment_hours"]) * t["detention_increment_hours"]


def lines_for(sh, pod, contract_rate, price_for_week):
    """Correct invoice lines for one shipment."""
    t = CONTRACT_TERMS
    rate = sh["spot_rate_per_mile"] if pd.notna(sh["spot_rate_per_mile"]) else contract_rate
    miles = sh["lane_miles"]
    lh = max(t["min_charge_usd"], round(rate * miles, 2))
    out = [("LINEHAUL", miles, rate, lh),
           ("FUEL_SURCHARGE", miles, fsc_rate(price_for_week(sh["ship_date"])), None)]
    dwell = (pod["departure_ts"] - pod["arrival_ts"]).total_seconds() / 3600
    h = det_hours(dwell)
    if h > 0:
        out.append(("DETENTION", h, t["detention_rate_per_hour"], None))
    if pd.notna(pod["lumper_receipt_usd"]):
        out.append(("LUMPER", 1, pod["lumper_receipt_usd"], None))
    if sh["extra_stops"] > 0:
        out.append(("STOP_OFF", sh["extra_stops"], t["stop_off_usd"], None))
    return [(c, q, r, a if a is not None else round(q * r, 2)) for c, q, r, a in out]


def main():
    d = diesel()
    prices = dict(zip(d["week_start"], d["diesel_usd_per_gal"]))
    weeks = sorted(prices)
    price_for_week = lambda ts: prices[week_of(ts)]

    contract = build_contract()
    rate_lookup = {(r.carrier, r.lane_id): r.rate_per_mile for r in contract.itertuples()}
    s = build_shipments(contract)
    pod = build_pod(s).set_index("bol")

    inv_rows, line_rows, key = [], [], []
    inv_no = 500000
    err_names, err_p = list(ERROR_TYPES), np.array(list(ERROR_TYPES.values()))
    for sh in s.itertuples(index=False):
        sh = sh._asdict()
        p = pod.loc[sh["bol"]]
        lines = lines_for(sh, p, rate_lookup[(sh["carrier"], sh["lane_id"])], price_for_week)
        inv_date = sh["delivery_date"] + pd.Timedelta(days=int(RNG.integers(3, 31)))
        if inv_date > DATA_CUTOFF:
            continue  # not billed yet
        u = RNG.random()
        err = None
        cum = np.cumsum(err_p)
        if u < cum[-1]:
            err = err_names[int(np.searchsorted(cum, u, side="right"))]
        lines = [list(l) for l in lines]
        def find(code):
            return next((l for l in lines if l[0] == code), None)
        bol = sh["bol"]
        if err == "RATE_OVER_CONTRACT" and pd.isna(sh["spot_rate_per_mile"]):
            l = find("LINEHAUL"); old = l[3]; l[2] = round(l[2] * RNG.uniform(1.06, 1.18), 2); l[3] = max(450.0, round(l[1] * l[2], 2))
            if l[3] - old <= 1.0: err = None  # minimum charge absorbs it; no dollar impact
        elif err == "MILES_OVER_LANE":
            m = int(round(sh["lane_miles"] * RNG.uniform(1.05, 1.15)))
            for code in ("LINEHAUL", "FUEL_SURCHARGE"):
                l = find(code); l[1] = m; l[3] = max(450.0, round(m * l[2], 2)) if code == "LINEHAUL" else round(m * l[2], 2)
        elif err == "FSC_WRONG_WEEK":
            wk = week_of(sh["ship_date"]); i = weeks.index(wk)
            alt = [w for w in weeks[i + 1:i + 4]
                   if abs(fsc_rate(prices[w]) - fsc_rate(prices[wk])) * sh["lane_miles"] > CONTRACT_TERMS["audit_tolerance_usd"]]
            if alt:
                l = find("FUEL_SURCHARGE"); l[2] = fsc_rate(prices[alt[0]]); l[3] = round(l[1] * l[2], 2)
            else:
                err = None
        elif err == "DETENTION_UNSUPPORTED":
            l = find("DETENTION")
            if l: l[1] = l[1] + float(RNG.choice([1.0, 1.5, 2.0])); l[3] = round(l[1] * l[2], 2)
            else: lines.append(["DETENTION", float(RNG.choice([1.0, 1.5, 2.5])), 75.0, 0.0]); lines[-1][3] = round(lines[-1][1] * 75.0, 2)
        elif err == "LUMPER_NO_RECEIPT":
            if find("LUMPER"): err = None
            else: lines.append(["LUMPER", 1, float(RNG.integers(150, 350)), 0.0]); lines[-1][3] = lines[-1][2]
        elif err == "STOP_OFF_OVER":
            l = find("STOP_OFF")
            if l: l[1] += 1; l[3] = round(l[1] * 100.0, 2)
            else: lines.append(["STOP_OFF", 1, 100.0, 100.0])
        elif err == "NO_MATCHING_BOL":
            bol = f"BOL{900000 + inv_no}"
        elif err == "RATE_OVER_CONTRACT":
            err = None  # spot shipment; rate check does not apply
        # carriers' own rounding: a few cents on some lines, inside tolerance
        for l in lines:
            if RNG.random() < 0.05:
                l[3] = round(l[3] + float(RNG.choice([-0.02, -0.01, 0.01, 0.02])), 2)
        invs = [(f"INV{inv_no}", inv_date)]
        if err == "DUPLICATE_BILL":
            invs.append((f"INV{inv_no}D", inv_date + pd.Timedelta(days=int(RNG.integers(10, 26)))))
        for k, (iid, dt) in enumerate(invs):
            if dt > DATA_CUTOFF:
                if k == 1: err = None
                continue
            inv_rows.append({"invoice_id": iid, "carrier": sh["carrier"], "bol": bol, "invoice_date": dt})
            for j, (code, q, r, a) in enumerate(lines):
                line_rows.append({"invoice_id": iid, "line_no": j + 1, "charge_code": code,
                                  "quantity": q, "unit_rate": r, "amount_usd": a})
        if err:
            key.append({"invoice_id": invs[-1][0] if err == "DUPLICATE_BILL" else invs[0][0], "error_type": err})
        inv_no += 1

    out = ROOT / "data"
    contract.to_csv(out / "contract/lane_rates.csv", index=False)
    json.dump(CONTRACT_TERMS, open(out / "contract/terms.json", "w"), indent=2)
    s.to_csv(out / "tms/shipments.csv", index=False)
    pod.reset_index().to_csv(out / "tms/proof_of_delivery.csv", index=False)
    pd.DataFrame(inv_rows).to_csv(out / "ap/invoices.csv", index=False)
    pd.DataFrame(line_rows).to_csv(out / "ap/invoice_lines.csv", index=False)
    pd.DataFrame(key).to_csv(out / "answer_key.csv", index=False)
    print(f"shipments={len(s)} invoices={len(inv_rows)} lines={len(line_rows)} planted_errors={len(key)}")


if __name__ == "__main__":
    main()
