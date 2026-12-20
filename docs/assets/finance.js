// Project-finance model for the B2G upgrade: a line-by-line port of analysis/project_finance.py.
// Works in the browser (window.B2GFinance) and in Node (module.exports) so both can be tested against each other.
(function (root) {
  const START_YEAR = 2025;

  // m = b2g_model.json (proposal model output), a = assumptions
  function tranches(m) {
    const premium = m.capex.bidirectional.stations - m.capex.unidirectional.stations;
    const years = Object.keys(m.fleet_by_year).map(Number).sort((x, y) => x - y);
    const final = m.fleet_by_year[years[years.length - 1]];
    const out = {};
    let prev = 0;
    for (const y of years) {
      const fleet = m.fleet_by_year[y];
      if (fleet > prev) { out[y] = premium * (fleet - prev) / final; prev = fleet; }
    }
    return out;
  }

  function baseRevenue(m, year) {
    const r = m.revenue_a_by_period;
    if (year <= 2026) return r['2025-2026'] / 2;
    if (year <= 2029) return r['2027-2029'] / 3;
    return r['2030'];
  }

  const npv = (rate, flows) => flows.reduce((s, cf, t) => s + cf / (1 + rate) ** t, 0);

  function irr(flows) {
    let lo = -0.99, hi = 1.0, fLo = npv(lo, flows);
    if (fLo * npv(hi, flows) > 0) return null;
    for (let k = 0; k < 200; k++) {
      const mid = (lo + hi) / 2, fMid = npv(mid, flows);
      if (fLo * fMid <= 0) hi = mid; else { lo = mid; fLo = fMid; }
    }
    return (lo + hi) / 2;
  }

  function run(m, a) {
    const shareA = m.discharge_scenarios.A, refPrice = 150;
    const tr = tranches(m);
    const rows = [];
    let installed = 0, lcfProj = 0, lcfLev = 0;
    const debt = {}, bal = {}, annuity = {};
    for (const y in tr) {
      debt[y] = tr[y] * a.gearing; bal[y] = debt[y];
      annuity[y] = a.interest ? debt[y] * a.interest / (1 - (1 + a.interest) ** -a.tenor) : debt[y] / a.tenor;
    }
    const taxWithLcf = (taxable, lcf) => {
      const use = Math.min(lcf, Math.max(taxable, 0));
      return [a.tax_rate * Math.max(taxable - use, 0), lcf - use + Math.max(-taxable, 0)];
    };

    for (let t = 0; t < a.life_years; t++) {
      const year = START_YEAR + t;
      const cap = tr[year] || 0;
      installed += cap;
      const mwh = baseRevenue(m, year) / refPrice * (a.fleet_share / shareA);
      const grow = (1 + a.escalation) ** Math.max(0, year - 2030);
      const gross = mwh * a.discharge_price * grow;
      const energyCost = mwh * a.recharge_price / a.round_trip_eff * grow;
      const wear = mwh * a.degradation * grow;
      const rev = gross - energyCost - wear;
      const om = a.om_pct * installed;
      let dep = 0;
      for (const y in tr) if (+y <= year && year < +y + a.dep_years) dep += tr[y] / a.dep_years;

      let interest = 0, principal = 0;
      for (const y in debt) {
        const age = year - +y;
        if (age < 1 || bal[y] <= 1e-6) continue;
        const i = bal[y] * a.interest;
        const p = age <= a.grace ? 0 : Math.min(bal[y], annuity[y] - i);
        interest += i; principal += p; bal[y] -= p;
      }
      let taxProj, taxLev;
      [taxProj, lcfProj] = taxWithLcf(rev - om - dep, lcfProj);
      [taxLev, lcfLev] = taxWithLcf(rev - om - dep - interest, lcfLev);
      const itc = a.itc_pct * cap;
      const cfads = rev - om - taxLev, ds = interest + principal;
      rows.push({
        year, capex: cap, mwh, gross_revenue: gross, energy_cost: energyCost, wear, revenue: rev, om, depreciation: dep,
        interest, principal, debt_service: ds, tax_project: taxProj, tax_levered: taxLev, itc, cfads,
        dscr: ds > 1e-6 ? cfads / ds : null,
        project_cf: rev - om - taxProj - cap + itc,
        equity_cf: cfads - ds - cap * (1 - a.gearing) + itc,
      });
    }
    const proj = rows.map((r) => r.project_cf), eq = rows.map((r) => r.equity_cf);
    const pvCapex = npv(a.wacc, rows.map((r) => r.capex));
    const projectNpv = npv(a.wacc, proj);
    let cum = 0, payback = null;
    for (const r of rows) { cum += r.project_cf; if (payback === null && cum >= 0) payback = r.year; }
    const dscrs = rows.map((r) => r.dscr).filter((d) => d !== null);
    return {
      premium: Object.values(tr).reduce((s, v) => s + v, 0),
      project_npv: projectNpv, project_irr: irr(proj),
      equity_npv: npv(a.cost_of_equity, eq), equity_irr: irr(eq),
      min_dscr: dscrs.length ? Math.min(...dscrs) : null,
      avg_dscr: dscrs.length ? dscrs.reduce((s, v) => s + v, 0) / dscrs.length : null,
      payback_year: payback,
      breakeven_itc: pvCapex ? Math.max(0, -(projectNpv - npv(a.wacc, rows.map((r) => r.itc))) / pvCapex) : null,
      rows,
    };
  }

  const api = { run, npv, irr, tranches };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.B2GFinance = api;
})(typeof window !== 'undefined' ? window : globalThis);
