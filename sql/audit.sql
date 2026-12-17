-- Freight invoice audit. Inputs are registered as views by src/audit.py:
-- shipments, pod, lane_rates, diesel, invoices, invoice_lines, terms (one row)

create or replace table fsc_by_week as
select week_start,
       diesel_usd_per_gal,
       greatest(0, round((diesel_usd_per_gal - t.fsc_base_diesel_usd) / t.fsc_mpg, 2)) as fsc_per_mile
from diesel, terms t;

-- What each shipment should cost under the contract, from TMS and POD evidence only
create or replace table expected as
select s.bol, s.carrier, s.lane_id, s.lane_miles, s.ship_date, s.delivery_date, s.extra_stops,
       coalesce(s.spot_rate_per_mile, r.rate_per_mile) as exp_rate,
       s.spot_rate_per_mile is not null as is_spot,
       greatest(t.min_charge_usd, round(coalesce(s.spot_rate_per_mile, r.rate_per_mile) * s.lane_miles, 2)) as exp_linehaul,
       f.fsc_per_mile as exp_fsc_rate,
       f.week_start as fsc_week,
       round(f.fsc_per_mile * s.lane_miles, 2) as exp_fsc,
       date_diff('minute', p.arrival_ts, p.departure_ts) / 60.0 as dwell_hours,
       floor(greatest(0, date_diff('minute', p.arrival_ts, p.departure_ts) / 60.0 - t.detention_free_hours)
             / t.detention_increment_hours) * t.detention_increment_hours as supported_det_hours,
       p.lumper_receipt_usd
from shipments s
join lane_rates r using (carrier, lane_id)
join pod p using (bol)
join fsc_by_week f on f.week_start = date_trunc('week', s.ship_date)
cross join terms t;

create or replace table expected_total as
select e.*,
       exp_linehaul + exp_fsc + supported_det_hours * t.detention_rate_per_hour
       + coalesce(lumper_receipt_usd, 0) + extra_stops * t.stop_off_usd as exp_total
from expected e, terms t;

-- One row per invoice with billed components pivoted out
create or replace table inv as
select *, row_number() over (partition by bol order by invoice_date, invoice_id) as bill_seq from (
select i.invoice_id, i.carrier, i.bol, i.invoice_date,
       sum(amount_usd) as billed_total,
       max(case when charge_code = 'LINEHAUL' then quantity end) as billed_miles,
       max(case when charge_code = 'LINEHAUL' then unit_rate end) as billed_rate,
       sum(case when charge_code = 'LINEHAUL' then amount_usd else 0 end) as billed_linehaul,
       max(case when charge_code = 'FUEL_SURCHARGE' then unit_rate end) as billed_fsc_rate,
       sum(case when charge_code = 'FUEL_SURCHARGE' then amount_usd else 0 end) as billed_fsc,
       sum(case when charge_code = 'DETENTION' then quantity else 0 end) as billed_det_hours,
       sum(case when charge_code = 'DETENTION' then amount_usd else 0 end) as billed_det,
       sum(case when charge_code = 'LUMPER' then amount_usd else 0 end) as billed_lumper,
       sum(case when charge_code = 'STOP_OFF' then quantity else 0 end) as billed_stops,
       sum(case when charge_code = 'STOP_OFF' then amount_usd else 0 end) as billed_stop_amt
from invoices i join invoice_lines l using (invoice_id)
group by all);

-- Exceptions: one row per invoice and failed check. Root cause wins: a BOL with no shipment
-- or a duplicate bill is not checked line by line; billed miles that differ from the lane
-- suppress the fuel-surcharge check (the miles are the cause).
create or replace table exceptions as
with j as (
  select v.*, e.* exclude (bol, carrier), t.audit_tolerance_usd as tol, t.detention_rate_per_hour as det_rate,
         t.stop_off_usd as stop_rate
  from inv v left join expected e using (bol) cross join terms t
)
select invoice_id, carrier, bol, invoice_date, 'NO_MATCHING_BOL' as check_name,
       billed_total as billed_usd, 0.0 as expected_usd,
       'BOL not found in TMS shipments' as evidence
from j where lane_id is null
union all
select invoice_id, carrier, bol, invoice_date, 'DUPLICATE_BILL', billed_total, 0.0,
       'BOL already billed on an earlier invoice'
from j where lane_id is not null and bill_seq > 1
union all
select invoice_id, carrier, bol, invoice_date, 'MILES_OVER_LANE',
       billed_linehaul + billed_fsc, exp_linehaul + exp_fsc,
       printf('billed %d mi vs contract lane %d mi', billed_miles::int, lane_miles::int)
from j where lane_id is not null and bill_seq = 1 and billed_miles <> lane_miles
  and abs(billed_linehaul + billed_fsc - exp_linehaul - exp_fsc) > tol
union all
select invoice_id, carrier, bol, invoice_date, 'RATE_OVER_CONTRACT', billed_linehaul, exp_linehaul,
       printf('billed $%.2f/mi vs %s $%.2f/mi', billed_rate, case when is_spot then 'approved spot' else 'contract' end, exp_rate)
from j where lane_id is not null and bill_seq = 1 and billed_miles = lane_miles
  and abs(billed_linehaul - exp_linehaul) > tol
union all
select invoice_id, carrier, bol, invoice_date, 'FSC_WRONG_WEEK', billed_fsc, exp_fsc,
       printf('billed $%.2f/mi vs $%.2f/mi for ship week %s', billed_fsc_rate, exp_fsc_rate, strftime(fsc_week, '%Y-%m-%d'))
from j where lane_id is not null and bill_seq = 1 and billed_miles = lane_miles
  and abs(billed_fsc - exp_fsc) > tol
union all
select invoice_id, carrier, bol, invoice_date, 'DETENTION_UNSUPPORTED', billed_det, supported_det_hours * det_rate,
       printf('billed %.2f h vs %.2f h supported by POD (dwell %.2f h, 2 h free)', billed_det_hours, supported_det_hours, dwell_hours)
from j where lane_id is not null and bill_seq = 1 and billed_det - supported_det_hours * det_rate > tol
union all
select invoice_id, carrier, bol, invoice_date, 'LUMPER_NO_RECEIPT', billed_lumper, coalesce(lumper_receipt_usd, 0),
       case when lumper_receipt_usd is null then 'lumper billed, no receipt on POD'
            else printf('billed $%.2f vs receipt $%.2f', billed_lumper, lumper_receipt_usd) end
from j where lane_id is not null and bill_seq = 1 and billed_lumper - coalesce(lumper_receipt_usd, 0) > tol
union all
select invoice_id, carrier, bol, invoice_date, 'STOP_OFF_OVER', billed_stop_amt, extra_stops * stop_rate,
       printf('billed %d stops vs %d in TMS', billed_stops::int, extra_stops::int)
from j where lane_id is not null and bill_seq = 1 and billed_stop_amt - extra_stops * stop_rate > tol;

create or replace table dispute_log as
select * replace (round(billed_usd, 2) as billed_usd, round(expected_usd, 2) as expected_usd), round(billed_usd - expected_usd, 2) as variance_usd,
       case when billed_usd > expected_usd then 'DISPUTE: short-pay and request credit'
            else 'UNDERBILLED: pay as billed, expect rebill' end as action
from exceptions
order by invoice_date, invoice_id;

-- Month-end accrual: delivered by close, no invoice received by close.
create or replace table accrual as
select e.bol, e.carrier, e.lane_id, e.delivery_date, round(e.exp_total, 2) as accrual_usd
from expected_total e, close_params c
where e.delivery_date <= c.close_date
  and not exists (select 1 from invoices i where i.bol = e.bol and i.invoice_date <= c.close_date);
