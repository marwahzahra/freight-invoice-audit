# Freight Invoice Audit

**This project audits carrier invoices before they are paid.** Each invoice is checked against the rate contract, the shipment records in the transportation management system (TMS) and the proof of delivery (POD). The audit builds a dispute log of overcharges, with the evidence for each one, and it estimates the month-end accrual for loads that were delivered but not yet billed.

![Diesel price and fuel surcharge, and overcharges by check](output/figures/audit_summary.png)

## Results

| | |
|---|---|
| Invoices audited | 5,932 ($19.37M billed, Jan–Dec 15, 2026) |
| Overcharges found | **$343K (1.77% of billed) on 461 invoices** |
| Underbillings (pay as billed, expect a rebill) | 56 invoices, $1.2K |
| Planted errors caught | **517 of 517, with zero false alarms** |
| November accrual | 304 open loads, $1.03M |
| Accrual accuracy (206 loads billed since close) | Lane-level: off by $88 (0.01%). Average cost per load: off by $15.1K (2.15%) |

Duplicate bills and invoices with no matching bill of lading (BOL) make up 77% of the dollars. They are also the easiest overcharges to catch. Fuel-surcharge errors are the most common line-level error by count (66 overbilled, plus most of the underbillings), but each one is small.

## What each check compares

| Check | Billed vs. what it should be |
|---|---|
| `NO_MATCHING_BOL` | BOL on the invoice has no shipment in TMS |
| `DUPLICATE_BILL` | BOL already paid on an earlier invoice |
| `MILES_OVER_LANE` | Billed miles vs. contract lane miles (line haul and fuel surcharge) |
| `RATE_OVER_CONTRACT` | Line haul vs. the contract rate per mile, or the approved spot quote, with a $450 minimum |
| `FSC_WRONG_WEEK` | Fuel surcharge vs. (EIA diesel price for the ship week − $1.25) ÷ 6 mpg, per mile |
| `DETENTION_UNSUPPORTED` | Detention hours vs. POD dwell time beyond 2 free hours, in 0.25 h steps |
| `LUMPER_NO_RECEIPT` | Unloading (lumper) charge vs. the receipt on the POD |
| `STOP_OFF_OVER` | Billed stops vs. extra stops in TMS |

The checks follow root-cause rules, so each problem is counted once:
- A duplicate bill, or an invoice with no matching BOL, is disputed in full and not checked line by line.
- When billed miles are wrong, the fuel-surcharge check is skipped, because the miles are the cause.
- Differences of $1 or less are ignored, so carrier rounding does not raise an alarm.

Approved spot-rate loads and detention that the POD supports pass through the audit untouched, and `verify.py` checks both.

## Month-end accrual

The accrual covers every load delivered by November 30 that had no invoice by November 30. Each load is priced from its own lane rate, fuel surcharge, POD-supported detention, lumper receipt and stops.

Carriers have since billed 206 of those loads. The lane-level accrual came within $88 of the amounts the audit approved, because it uses the same contract terms. The common shortcut is to accrue every open load at the average cost of the prior two months. On the same loads, that shortcut missed by $15.1K, because a 75-mile load and a 2,400-mile load do not cost the same.

## Data

- **Real:** weekly U.S. No. 2 diesel retail prices for 2026 from the U.S. Energy Information Administration (`data/raw/eia_diesel_weekly_2026.csv`). The March jump from $3.90 to $5.40 and the September peak of $6.53 are what make the fuel-surcharge week matter.
- **Simulated:** the rate contract, TMS shipments, POD records and carrier invoices (`src/simulate.py`, fixed seed). Inbound truckload freight from 24 supplier cities to one plant uses 8 carriers and about 6,200 loads. Roughly 9% of invoices have a planted error of a known type and amount. The answer key (`data/answer_key.csv`) is read only by `verify.py` and the tests, never by the audit.

Because the error rates are planted, the 1.77% overcharge rate describes this simulation, not any real carrier.

## Run it

```bash
pip install -r requirements.txt
./run.sh   # simulate → audit and score against the answer key → chart → tests
```

- `sql/audit.sql` contains the audit logic, in DuckDB SQL.
- `src/audit.py` loads the data and writes `output/dispute_log.csv`, `output/accrual_2026-11.csv` and `output/summary.json`.
- CI reruns everything on each push. It fails if any of the 8 verification checks or 5 tests fail, or if the regenerated data no longer matches the committed copy.
