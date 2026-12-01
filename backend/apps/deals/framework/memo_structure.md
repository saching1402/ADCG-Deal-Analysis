# IC Memo Structure, Mandatory Dimensions & CSS Cheatsheet

Companion to SKILL.md. The scorecard fragment is injected first (at `{{SCORECARD}}`); this file
covers the **prose body** that goes at `{{BODY}}`.

## Section order (operating company / asset / CV)

1. **TL;DR** — 3 bold bullets: the verdict; the model/edge in one line; the single gating item.
2. **Key Findings** — 6–9 numbered, each a headline claim + number + sourcing tag (HARD/ESTIMATE)
   + severity tag. Identity confirmation first if the name is ambiguous.
3. **Details:**
   - Company summary & genesis (founding, owners, HQ, footprint, scale, leadership).
   - **Business model & value-chain position** — revenue mechanics AND cost/vendor mechanics;
     where the margin sits; who holds pricing power at each node; working capital; seasonality;
     who bears the key risk. A model-comparison table vs the main alternative model helps.
   - **Historical financials** — revenue & growth split **organic vs M&A**, margins, EBITDA, cash
     conversion / capex intensity, leverage. Mark estimates. A small table is expected.
   - **Valuation** — a **named-comps table** (trading AND transaction) with the implied band and
     the premium/discount reasoning. This is the centrepiece of the valuation view.
   - **Deal/CV rationale** — for a CV: why the sponsor is keeping this asset (star asset compounding vs no buyer),
     the lead secondaries investor who set / validated the price, price vs NAV.
4. **Pros & Cons (IC voice)** — two lists, as if the committee is deliberating. Every Con a
   severity tag, ordered highest-first; every Pro a conviction tag. **Tag each bullet with the IC
   dimension it addresses.**
5. **Recommendation** — simple and plain: the decision, why (3 bullets), what we still need to
   confirm (≤ 3), next step. No gates or kill criteria.
6. **Caveats** — enumerate data gaps, undisclosed terms, unverified sources.

**Fund/GP variant:** swap Business model → strategy/economics/fee-layering; Financials → AUM &
track record by vintage (DPI/TVPI/MOIC/net IRR vs benchmark); Ownership → GP ownership, key-person,
LPA terms, **conflicts of interest**; Competition → named peer managers. Demand GIPS-compliant,
vehicle-level track records.

## Mandatory Pros/Cons dimensions (the floor, all eight must appear)

1. **Industry attractiveness** — secular tailwinds/headwinds, TAM, growth; is the market itself a
   tailwind or must growth come from share gains?
2. **Competition** — named rivals, which flanks, and whether the target benefits from or is hurt by it.
3. **M&A / roll-up potential** — is the sub-segment suited to buy-and-build? Multiple arbitrage?
   Are other sponsors running the same playbook (name them) — optionality or asset competition?
4. **Revenue visibility** — recurring vs transactional; contract tenure; renewal/re-bid; NRR. Don't
   accept a "recurring" label at face value.
5. **Valuation** — expensive/attractive vs **named** comps, with the implied band and premium/
   discount reasoning. If EBITDA is unverified, say it's un-anchorable until QoE confirms it.
6. **Regulatory tailwinds/headwinds** — the specific statutes/programs that help or bite; net direction.
7. **Historical financial performance** — revenue, growth (organic vs M&A), EBITDA, margins to the
   extent verifiable; mark estimates.
8. **Market position** — genuine market leadership vs niche/category leadership in a fragmented market.
Add target-specific points (weather, vendor dependency, key-man, capital intensity, US-expansion
trap, CV conflict) alongside these. If a dimension is genuinely immaterial, say briefly why.

## CSS-class cheatsheet (write the body with these — they match the shell)

- TL;DR box: `<div class="tldr"><ul><li>…</li></ul></div>`
- Section header: `<h2>Bottom line</h2>` (mono, oxblood, rule above). Sub-head: `<h3>…</h3>`.
- Key findings: `<ol class="findings"><li>…<span class="sev s-high">HIGH</span></li></ol>`
- Severity tags: `s-high` (HIGH), `s-medhigh` (MEDIUM-HIGH), `s-med` (MEDIUM), `s-low` (LOW).
  Conviction tag: `<span class="conv">HIGH</span>`.
- Tables: plain `<table>`; highlight the target row with `<tr class="hl">`; numeric cells `td.num`.
- Pros/Cons block — stacked, pros first, then cons (never side by side):
  ```html
  <h3>Pros</h3><ol class="pc-list pros">
    <li><b>Claim in one line.</b> Evidence … <i>Why it matters:</i> … <span class="conv">HIGH</span></li>
  </ol>
  <h3>Cons</h3><ol class="pc-list cons">
    <li><b>Claim in one line.</b> Evidence … <i>Why it matters:</i> … <span class="sev s-high">HIGH</span></li>
  </ol>
  <h3>Net assessment</h3><p>…</p>
  ```
- Key risks — numbered paragraphs, no table: `<ol class="risk-list"><li><b>Valuation —</b> what could go wrong …</li></ol>`
- Caveats: `<div class="caveat"><strong>Treat as ESTIMATE…</strong> …</div>`
- Keep the body as HTML fragments only (no `<html>/<head>/<body>` — the shell supplies those).

## Copyright / sourcing discipline

Paraphrase; never paste source paragraphs. Short attributed quotes only (<15 words), one per
source. Attribute inline in plain text ("per Davy", "RBC note", "The Grocer") — the artifact can't
use chat citation tags. Never invent attributions; omit if unsure.
