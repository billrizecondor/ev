"""
Project-finance view of the Bus-to-Grid (B2G) upgrade: NPV, IRR, debt service and tax.

This is an EXTENSION of the proposal, which assessed CAPEX, OPEX and revenue but did not
model financing or tax. It treats the bidirectional-charger premium as a stand-alone
investment (as if held in a special-purpose vehicle) and asks whether its own cash flows
can repay debt and earn a return.

From the proposal (via b2g_financial_model.py):
  * the CAPEX premium of bidirectional over unidirectional chargers (+30 % per kW)
  * the fleet roll-out that sets when chargers are installed
  * discharging revenue for Scenario A (15 % of the fleet, EUR 150/MWh) by period
Added assumptions (all adjustable in the web demo): project life, revenue escalation,
O&M, depreciation, tax rate, discount rate, debt terms and an investment tax credit.

Two corrections to the proposal's gross revenue (EUR 150/MWh x discharged MWh):
  * every MWh sold has to be bought back when the bus recharges (night price / round-trip efficiency)
  * extra cycling wears the batteries: a degradation cost per MWh discharged
Charging-cost savings are NOT counted: smart charging works with unidirectional chargers
too, so they are not caused by the bidirectional upgrade.

Usage:
    python analysis/project_finance.py
"""
from dataclasses import dataclass, asdict, replace
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b2g_financial_model import (  # noqa: E402  (constants from the proposal model)
    capex, FLEET_BY_YEAR, REVENUE_A_BY_PERIOD, DISCHARGE_PRICE, DISCHARGE_SCENARIOS,
)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "data" / "b2g_finance.json"
START_YEAR = 2025


@dataclass
class Assumptions:
    # revenue
    discharge_price: float = DISCHARGE_PRICE          # EUR/MWh (proposal: 150)
    fleet_share: float = DISCHARGE_SCENARIOS["A"]      # share of fleet discharging at peaks (proposal: 15 %)
    recharge_price: float = 30.0                       # EUR/MWh paid to recharge, night window (proposal range 10-30)
    round_trip_eff: float = 0.90                       # charge -> discharge efficiency (assumption)
    degradation: float = 50.0                          # battery wear cost, EUR per MWh discharged (assumption)
    escalation: float = 0.02                           # yearly growth of the net margin after 2030 (assumption)
    life_years: int = 15                               # project life from 2025 (assumption)
    # costs and tax
    om_pct: float = 0.03                               # yearly O&M as % of installed premium CAPEX (assumption)
    dep_years: int = 10                                # straight-line tax depreciation per tranche (assumption)
    tax_rate: float = 0.30                             # German corporate + trade tax, approx. (assumption)
    itc_pct: float = 0.0                               # investment tax credit / grant, % of CAPEX (assumption)
    # financing
    wacc: float = 0.06                                 # discount rate for project NPV (assumption)
    cost_of_equity: float = 0.10                       # discount rate for equity NPV (assumption)
    gearing: float = 0.60                              # debt share of CAPEX (assumption)
    interest: float = 0.045                            # debt interest rate (assumption)
    tenor: int = 10                                    # years of amortisation after grace (assumption)
    grace: int = 2                                     # interest-only years per tranche (assumption)


def premium_tranches() -> dict:
    """Bidirectional premium, installed in step with the fleet roll-out."""
    premium = capex()["bidirectional"]["stations"] - capex()["unidirectional"]["stations"]
    final = FLEET_BY_YEAR[max(FLEET_BY_YEAR)]
    tranches, prev = {}, 0
    for year, fleet in sorted(FLEET_BY_YEAR.items()):
        if fleet > prev:
            tranches[year] = premium * (fleet - prev) / final
            prev = fleet
    return tranches


def base_revenue(year: int) -> float:
    """Scenario A gross discharging revenue per year from the proposal, flat after 2030 before escalation."""
    per_year = {2025: REVENUE_A_BY_PERIOD["2025-2026"] / 2, 2026: REVENUE_A_BY_PERIOD["2025-2026"] / 2}
    per_year.update({y: REVENUE_A_BY_PERIOD["2027-2029"] / 3 for y in (2027, 2028, 2029)})
    return per_year.get(year, REVENUE_A_BY_PERIOD["2030"])


def npv(rate: float, flows: list) -> float:
    return sum(cf / (1 + rate) ** t for t, cf in enumerate(flows))


def irr(flows: list):
    """Bisection on NPV(rate) = 0; None if the cash flows never change sign."""
    lo, hi = -0.99, 1.0
    f_lo, f_hi = npv(lo, flows), npv(hi, flows)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid, flows)
        if f_lo * f_mid <= 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


def run(a: Assumptions) -> dict:
    years = list(range(START_YEAR, START_YEAR + a.life_years))
    tranches = premium_tranches()
    rows = []
    installed = 0.0
    lcf_proj = lcf_lev = 0.0           # tax loss carry-forward (unlevered / levered)
    debt = {y: c * a.gearing for y, c in tranches.items()}
    balances = dict(debt)
    annuity = {y: d * a.interest / (1 - (1 + a.interest) ** -a.tenor) if a.interest else d / a.tenor for y, d in debt.items()}

    for t, year in enumerate(years):
        cap = tranches.get(year, 0.0)
        installed += cap
        mwh = base_revenue(year) / DISCHARGE_PRICE * (a.fleet_share / DISCHARGE_SCENARIOS["A"])   # energy discharged
        grow = (1 + a.escalation) ** max(0, year - 2030)
        gross = mwh * a.discharge_price * grow
        energy_cost = mwh * a.recharge_price / a.round_trip_eff * grow
        wear = mwh * a.degradation * grow
        rev = gross - energy_cost - wear                                                   # net arbitrage margin
        om = a.om_pct * installed
        dep = sum(c / a.dep_years for y, c in tranches.items() if y <= year < y + a.dep_years)

        # debt service: interest-only during grace, then annuity over the tenor (per tranche)
        interest = principal = 0.0
        for y in debt:
            age = year - y
            if age < 1 or balances[y] <= 1e-6:
                continue
            i = balances[y] * a.interest
            p = 0.0 if age <= a.grace else min(balances[y], annuity[y] - i)
            interest += i
            principal += p
            balances[y] -= p

        def tax_with_lcf(taxable, lcf):
            use = min(lcf, max(taxable, 0.0))
            taxable_after = taxable - use
            lcf = lcf - use + max(-taxable, 0.0)
            return a.tax_rate * max(taxable_after, 0.0), lcf

        tax_proj, lcf_proj = tax_with_lcf(rev - om - dep, lcf_proj)
        tax_lev, lcf_lev = tax_with_lcf(rev - om - dep - interest, lcf_lev)
        itc = a.itc_pct * cap
        cfads = rev - om - tax_lev
        ds = interest + principal
        rows.append({
            "year": year, "capex": cap, "mwh": mwh, "gross_revenue": gross, "energy_cost": energy_cost, "wear": wear, "revenue": rev, "om": om, "depreciation": dep, "interest": interest,
            "principal": principal, "debt_service": ds, "tax_project": tax_proj, "tax_levered": tax_lev, "itc": itc,
            "cfads": cfads, "dscr": cfads / ds if ds > 1e-6 else None,
            "project_cf": rev - om - tax_proj - cap + itc,
            "equity_cf": cfads - ds - cap * (1 - a.gearing) + itc,
        })

    proj = [r["project_cf"] for r in rows]
    eq = [r["equity_cf"] for r in rows]
    pv_capex = npv(a.wacc, [r["capex"] for r in rows])
    project_npv = npv(a.wacc, proj)
    cum, payback = 0.0, None
    for r in rows:
        cum += r["project_cf"]
        if payback is None and cum >= 0:
            payback = r["year"]
    dscrs = [r["dscr"] for r in rows if r["dscr"] is not None]
    return {
        "premium": sum(tranches.values()),
        "tranches": tranches,
        "project_npv": project_npv,
        "project_irr": irr(proj),
        "equity_npv": npv(a.cost_of_equity, eq),
        "equity_irr": irr(eq),
        "min_dscr": min(dscrs) if dscrs else None,
        "avg_dscr": sum(dscrs) / len(dscrs) if dscrs else None,
        "payback_year": payback,
        # NPV is linear in the credit: the credit that makes project NPV zero
        "breakeven_itc": max(0.0, -(project_npv - npv(a.wacc, [r["itc"] for r in rows])) / pv_capex) if pv_capex else None,
        "rows": rows,
    }


def main() -> None:
    a = Assumptions()
    r = run(a)
    pct = lambda x: "n/a" if x is None else f"{x:.1%}"
    print(f"Bidirectional premium: EUR {r['premium'] / 1e6:.2f}M in tranches {{{', '.join(f'{y}: {c / 1e6:.2f}M' for y, c in r['tranches'].items())}}}")
    gross = run(replace(a, recharge_price=0.0, degradation=0.0))
    print(f"Gross revenue as in the proposal: project NPV EUR {gross['project_npv'] / 1e6:.2f}M, IRR {pct(gross['project_irr'])}")
    print(f"Project NPV @ {a.wacc:.0%}: EUR {r['project_npv'] / 1e6:.2f}M   project IRR: {pct(r['project_irr'])}")
    print(f"Equity NPV @ {a.cost_of_equity:.0%}: EUR {r['equity_npv'] / 1e6:.2f}M   equity IRR: {pct(r['equity_irr'])}")
    print(f"DSCR min / avg: {r['min_dscr']:.2f} / {r['avg_dscr']:.2f}   payback year: {r['payback_year']}")
    print(f"Investment tax credit needed for project NPV = 0: {pct(r['breakeven_itc'])} of CAPEX")
    for x in (0.10, 0.20, 0.30):
        rr = run(replace(a, itc_pct=x))
        print(f"  with {x:.0%} credit: project NPV EUR {rr['project_npv'] / 1e6:.2f}M, IRR {pct(rr['project_irr'])}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"defaults": asdict(a), "base_case": {k: v for k, v in r.items() if k != "tranches"}},
                              indent=1), encoding="utf-8")
    print(f"Wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
