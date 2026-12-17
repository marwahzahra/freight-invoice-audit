import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from audit import ROOT, run  # noqa: E402
from simulate import fsc_rate  # noqa: E402

CON, SUMMARY = run()


def test_fsc_formula():
    assert fsc_rate(1.25) == 0.0
    assert fsc_rate(1.00) == 0.0
    assert fsc_rate(5.015) == round((5.015 - 1.25) / 6, 2)


def test_every_planted_error_caught_without_false_alarms():
    key = pd.read_csv(ROOT / "data/answer_key.csv")
    flags = CON.execute("select invoice_id, check_name as error_type from exceptions").df()
    m = key.merge(flags, how="outer", on=["invoice_id", "error_type"], indicator=True)
    assert (m._merge == "both").all()


def test_one_root_cause_per_duplicate_or_missing_bol():
    n = CON.execute("""select count(*) from (select invoice_id from exceptions
        where invoice_id in (select invoice_id from exceptions where check_name in ('DUPLICATE_BILL','NO_MATCHING_BOL'))
        group by 1 having count(*) > 1)""").fetchone()[0]
    assert n == 0


def test_disputes_are_overcharges_only():
    dl = pd.read_csv(ROOT / "output/dispute_log.csv")
    assert (dl[dl.action.str.startswith("DISPUTE")].variance_usd > 0).all()
    assert (dl[dl.action.str.startswith("UNDERBILLED")].variance_usd < 0).all()


def test_accrual_scope():
    acc = pd.read_csv(ROOT / "output/accrual_2026-11.csv", parse_dates=["delivery_date"])
    assert (acc.delivery_date <= "2026-11-30").all() and acc.bol.is_unique and (acc.accrual_usd > 0).all()
