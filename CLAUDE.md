# CLAUDE.md — Mindari / Deal Analysis

Context for AI assistants working on this repo. Keep it current.

**What it is:** the PE team's deal pipeline ("IC Agent"). Landing page (`''`, `pages/HomePage.tsx`) = a quiet glossy
canvas with one action — "What are we looking at today?" + company search (+ voice mic) → **Analyse a new deal** (→ `new?q=&w=`); no deal
count or quick links on it;
the pipeline of every deal analysed is its own tab (`#pipeline`);
**+ New deal** takes a company name, optional terms and 15–20+ data-room files, then a background worker reads the files,
researches the web, scores the deal on the **ADCG Buyout** or **ADCG Venture Growth** framework and writes the IC memo.

**Independence (hard rule):** this app is fully separate from the Venture GP Atlas website — different end users, own
GitHub repo, own Railway project, own Postgres, own Volume, own user accounts and own `ANTHROPIC_API_KEY`. No shared
database, API calls, imports, auth or data feeds in either direction. The venture GP tier list used for the Marquee GP
Index lives in `framework/venture_growth_skill.md`; edit it there, never fetch it from another app.

**Stack:** Django 5 + DRF + SimpleJWT + PostgreSQL
(`backend/`), React 18 + TS + Vite + React Query (`frontend/`), ONE Railway service from the repo root (root `Dockerfile`
builds the React app into Django as `frontend_dist`, served by WhiteNoise + `spa_index`) + Railway Postgres + a Railway
Volume at `/data` for uploaded files. Look: white canvas, navy ink, gold accent; Bricolage Grotesque / IBM Plex.

## Data model (`apps/deals/models.py`)
- `Deal` — name, website, `track` (auto|buyout|vg requested) / `track_resolved`, sponsor, sector, sub_sector, notes,
  `stage` (new → analyzed → internal → pre_ic → final_ic → approved | passed | on_hold), headline ev/multiple/leverage/
  one_liner, `adcg_score`, `risk_score`, band, recommendation, facts, `summary` (engine output), `scorecard` (full deal
  JSON with criteria + rationales), `research` (dossier markdown), `memo_html` (assembled memo), sources, status, `legacy`
  (seeded from the prior ADCG ledger: scores only).
- `DealFile` — the upload + `digest` (fact sheet Claude wrote), method (native-pdf | text | image), status.
- `AnalysisJob` — one run: stage, model, tokens, searches, cost, log, instructions (deal lead's steer/rationale).

## Analysis pipeline (`apps/deals/engine.py`, run by `analysis_worker`, never in a request)
1. **read & verify** (`digest`) — HARD GATE: every file must be fully read before research starts.
   - Upload: `extract.inspect` (local, free) runs on every file; `block` (password-protected, damaged, empty, no values)
     → 422, file not stored; `ok`/`warn` + notes saved in `DealFile.readability` (pages, text-layer coverage, sheets…).
   - Protected files (common in data rooms): AES copy/print-protected PDFs open via `cryptography` (owner password
     removed); `extract.unwrap_office` handles OLE-wrapped .xlsx/.docx/.pptx — encrypted without a prompt (Excel's
     default "VelvetSweatshop" password) → decrypted with `msoffcrypto-tool`; real password / IRM sensitivity label →
     blocked with the exact fix; legacy binary saved under a modern extension → converted. Messages say the true cause.
   - `extract.prepare` → `Part`s covering everything: PDFs of ANY size are split natively (`PART_PAGES` 40 pages /
     `PART_MB` 18 MB per part; owner-password removed; an oversize page is rasterised); pptx/ppt/doc/rtf/odt → PDF via
     LibreOffice; xlsx/xls/ods → all sheets/rows (recalculated through LibreOffice when formulas have no saved values);
     docx paragraphs+tables in order; images; text/CSV/HTML/email.
   - Each part's fact sheet is checked by `extract.digest_ok` (length, "can't read" phrases, figures); a failed part is
     retried as page images (poppler `pdftoppm`) or with the main model; still failing → recorded in
     `DealFile.coverage.failed`; file status `partial` / `error`.
   - Any `partial`/`error` file → `FilesBlocked` → job + deal status `blocked` ("Files need attention" panel: re-read,
     replace, remove, or run with `allow_partial`, which skips re-reading and tells the memo exactly what wasn't read).
   - Bad key / no credit aborts the read without marking files failed (`preflight()` checks the key first).
   - Migration 0004 re-queues files read before the gate existed (old text-only fallback or failing fact sheets).
   Docker image includes `poppler-utils` + LibreOffice (writer/calc/impress) + fonts for this.
   - Each file gets a `doc_role` (`roles.py`: cim, model, qoe, market, structure, sponsor_memo, legal, financials,
     other) guessed from name + fact sheet; the user can change it in the Files tab (PATCH `files/<fid>/` {doc_role}).
DEAL FLOW (deal lead, Nov-26, redrawn 18-Nov as a diagram: Materials lane (factual base) + Web lane (sense check) →
7 steps → the business-plan panel (history bars + sponsor projections, value creation, sponsor cases, ADCG independent
review) → memo outline I–IV + Appendix; materials AND web TOGETHER at every step; shown on top of every framework page by
`components/DealFlow.tsx`, keep the two in sync): digest → overview → research → risk → integrate → score → memo
(`AnalysisJob.STAGES`, UI labels in `lib/format.ts`). `deal.research` = `OVERVIEW_HEAD` "# Opportunity summary" +
`RESEARCH_HEAD` "# Research & analysis" + `INTEGRATION_HEAD` "# Business plan, actuals & reconciliation".
2. **overview** (`stage_overview`, `prompts.OVERVIEW_TASK`) — materials + ≤10 web searches (`OVERVIEW_SEARCHES`) → the
   Opportunity summary: what the company does / for whom / how it delivers, how it makes money, customers, value chain,
   competition (IM list + web), history, management, the deal, claims to test. The IM leads the description (it explains
   a private, unglamorous business best — e.g. facility management), the web verifies. JSON: track, sector, sub_sector,
   website, sources. Replaces the old web-only "independent research" (data room withheld) and `identity_hint`.
3. **research** (`stage_research`, `RESEARCH_TASK`) — materials + summary + web (`ANALYSIS_MAX_SEARCHES`, 28): industry
   from first principles, market, competitors beyond the IM, people checks, comps & valuation, testing the claims; does
   not re-describe the company.
4. **risk** (`stage_risk`) — materials + research + web (`RISK_MAX_SEARCHES`, 18): PE track record in the sub-sector
   (graveyard themes), sponsor record, 2nd/3rd-order risks, capital structure / exit → `Deal.risk_review` +
   `Deal.risk_items` {risks[], track_record[], theme_verdict}.
5. **integrate** (`stage_integrate`, `INTEGRATE_TASK`) — business plan, actuals & reconciliation: identity check, numbers
   that replace estimates, actuals, management 5-yr plan + growth bridge + plan vs reality, terms, disagreements between
   materials and research, reconciliation across uploads; JSON sets headline `facts` (6 fixed keys, ≤22 chars, `src`
   tag "IM"/"Press"/"Est.", `engine.clean_facts`), ev/multiple/leverage/one_liner/sponsor, marks each risk
   `in_cim` yes|understated|no, adds risks only the materials raise, and `reconciliation`. ≤6 searches.
   HOW TO USE THE SOURCES (`prompts.APP_CONTEXT`, `MEMO_RULES`, `memo_blueprint.md`): describe the business from the
   Opportunity summary (IM-led, web-verified); market, competition beyond the IM, comps, precedents and risks from
   research; numbers only the company has from the materials; no generic web padding; tags HARD / IM / MGMT / ESTIMATE,
   no page refs except where documents disagree.
   SPONSOR MATERIALS = FACTUAL BASE (deal lead, 18-Nov-26): IM / market study / model / QoE are reviewed by many
   sophisticated LPs, so numbers and terms are summarised faithfully; the web contests the STORY (industry growth,
   position, oversold claims). `prompts.DEAL_TERMS` = key terms per deal type (buyout incl. co-invest fees & carry; CV:
   size, price vs NAV, lead, LP election, GP commitment/carry roll, CV fee/carry/hurdle, term; VG: instrument, pre/post,
   valuation cap & discount, liquidation preference, anti-dilution, pro-rata…) — appended to OVERVIEW_TASK (Deal /
   Company / Industry primer summary) and INTEGRATE_TASK (business plan: ONE history+plan table, value-creation levers,
   sponsor cases as presented, "ADCG independent review" + sensitivity tables). RESEARCH_TASK = independent market
   assessment (claims table Confirmed / Partly / Not supported, industry risks, exitability).
   18-Nov-26 (2): RISK_TASK = ONE combined review, all sources at the same time and ranked only by materiality
   (deal lead: the sponsor's own risks are INCLUDED, never handled first or separately) — sponsor-flagged, across all
   materials (QoE, DD, market study, model), independent web sense-check (regulation, disruption incl. AI labs, rates & capital structure, macro, geopolitics &
   tariffs, input costs/labour, 2nd/3rd-order, graveyard themes); each risk has `flagged_by` sponsor|materials|independent
   (Risk tab shows "Flagged by the sponsor / Found in the materials / Found by the independent review"). INTEGRATE_TASK
   adds 4a every case (sponsor · management · CV secondary lead's haircut · lender/VDD), value creation ranked in 3–4
   drivers, 4c returns across scenarios, 4d WHAT LOOKS OVERSTATED (3–6 crisp checks, memo `.overstated` box in §8).
   DEAL-SPECIFIC FACTORS: framework config `deal_specific {weight 10, min 2, max 4, guidance}` (defaults
   `with_deal_specific`, migration 0023, validated 0–30, editable card `#fw-deal-specific` on each framework page,
   rendered into the prompt); scorer returns `deal_specific[{name, why, score, rationale}]` → `scoring._clean` scales the
   framework sections to (100−w)% and adds section `Deal-specific factors` (w%) — none returned = no scaling. Criteria tab
   tags them "This deal" and compares defaults at the scaled weight. SCORE PANEL: `scoring.score_header` (total + band
   left; GP tier — `apply_gp_tiers` records `scorecard.gp_tiers` — / Marquee index, framework score before preferences,
   deal-specific factors right) inserted by `stage_memo` right under the Part III banner (`.sc-head`).
   FIGURES (deal lead, 18-Nov-26, all frameworks): DIGEST_SYSTEM adds "## Charts & figures worth reusing" (≤8 per file:
   location, title, type, the data read off the chart); MEMO_RULES / blueprint "Figures": redraw the important ones as
   inline SVG in `<figure class="fig">` with a caption + "Redrawn from IM p.x" (or "ADCG analysis"), ~5–8 per memo, only
   where a picture carries the argument; never copy the data room's charts wholesale or chart what a table shows.
NO RISK SCORE (deal lead's rule): ADCG does not score risk. `scoring.no_risk()` strips the risk card / gauge / formula
from the rendered scorecard, the VG risk register isn't scored or shown, `summary` has no `risk`, `Deal.risk_score` is
set to None, prompts (`APP_CONTEXT`, `frameworks.prompt_text`) forbid any numeric risk score; risks are highlighted
qualitatively (risk review, Pros & Cons). The UI shows no risk score (deal header, pipeline, memo history, Framework
tab has no Risk model section). The `risk` key stays in framework configs only for backward compatibility.
6. **score** — scorecard JSON in the skill schema → `apps/deals/scoring` (verbatim `adcg_scorecard.py` + the VG engine:
   Marquee GP Index, VJR, venture risk register). Retries once on bad JSON.
MEMO STRUCTURE (deal lead, 18-Nov-26 — all three frameworks; `memo_blueprint.md` "The memo structure",
`prompts.memo_tasks(track, sections)` = 4 calls): I Summary and Analysis (banner `.part-h`) — 1 Deal Overview · 2 Company
Overview · 3 Industry Primer and Independent Market Assessment · 4 Business Model, Value Chain, Competitive Landscape and
Exitability · 5 Value Creation Plan · 6 Financials and Business Plan (`table.bp`, plan cols `.plan`) · 7 Valuation
Analysis · 8 Returns Analysis and Independent Sensitivities (`.indep` box) | `h2.part` II · Investment Pros and Cons (+
Key risks inside) | III ADCG <Buyout|CV|Venture Growth> Deal Scoring — III.n per framework section (score, weight,
criterion table) + app-built `III.<n+1> · Framework Scoring Summary` (`scoring.memo_bars`) | `h2.part` IV · Recommendation
and Next Steps (.tldr first) | Appendix A.1 Sources and References · A.2 Definitions and Methodology. Shell: SCORECARD =
parts 1–3 + bars, BODY = part 4. Older memos (1–10 numbering) still render and revise.
OLDER MEMO CONTENT RULES (deal lead, still apply inside the new structure): section 6 is written by the app = the score bars + overall only (`scoring.memo_bars`;
criteria, weightings, Marquee GP Index and VJR live in the Scorecard tab); no Contrarian app/note, no staged gates or kill
criteria, no Prior Deals appendix; Recommendation is plain-English (decision · why · what to confirm · next step · what
we don't know yet); Pros & Cons is the centrepiece (7–10 each with evidence + "Why it matters" + Net assessment) as two STACKED numbered
lists (pros first, then cons — `.pc-list`); Recommendation is neutral/balanced, ~half a page (leaning · why ·
what would change our view · next step); Key risks = numbered bold-led paragraphs (`.risk-list`, **Valuation —** …), no
table, ≤ a page; section 5 = historical financials + business plan together (below); tables only where numbers are compared. SECTION BRIEF (deal lead, Nov-26 — `memo_blueprint.md` "WHERE EACH PART COMES
FROM"): 1 Company overview from the materials first (incl. the sponsor: who, where they invest, track record), verified
on the web · 2 **Industry primer** (never "technology primer") — materials' market claims CONTESTED with reliable external
sources (real growth, competition, sponsor crowding, valuation hype) · 3 business model / value chain / competition =
materials + web + any data-room market study (competitor revenues, locations, customers) · 4 transaction = `.kf` key-facts
grid (structure, EV, EBITDA adj/reported, multiple, leverage, debt terms, interest cover, equity, CV size, unfunded),
sources & uses `.su` REPLICATED from the materials, only 3–6 key findings · 5 **Financials, valuation & business plan** —
historical financials replicated EXACTLY from the materials (source of truth), business plan alongside, history vs plan,
bridge by driver + neutral market read per driver, our case (ESTIMATE). Story that flows, easy on the eye, ~20–28
pages. Source pills are tiny (`.src` 8px; doc/page refs inside the pill or `.ref`); `memo_css.patch` adds the current
pill/`.su`/`.kf` CSS to old memos at read time (preview + PDF).
7. **memo** — house format in `framework/memo_blueprint.md` (modelled on the Armada VG memo; buyout variant adds the
   IM's actuals, 5-yr business plan, growth bridge, plan vs reality, returns). Three calls (`prompts.MEMO_TASKS[track]`:
   1–3 story, 4–6 deal/financials/weights, 7–10) with components `.src` tags, `.gap`, `.explain`, `.flow`, `.chain`,
   `.cards`, SVG charts → `framework/memo_shell.html` + scorecard fragment +
   app-built "Appendix — Prior Deals" from the pipeline. Every completed memo is saved as a `MemoVersion` (html, scores,
   model, framework version, timestamp); `Deal.memo_html` = latest. `GET memo/` → latest + `versions`; `?version=<id>`;
   `?list=1`. **Download PDF** (memo toolbar, next to Download HTML; replaced the browser Print button): `GET memo/pdf/
   [?version=]` → `memo_pdf.render` = headless Chromium (Docker installs `chromium`; `CHROMIUM_PATH` overrides) with the
   paper colour forced (`print-color-adjust: exact`, `@page` background #f6f4ee, old memos' white print body / 12 mm
   margin neutralised) — looks like the preview; file name = the asset: "<Deal name> – Mindari IC memo vN.pdf" (HTML
   download named the same); audit `memo.download_pdf`. UI never shows a previous memo while a run is in progress or after an unfinished run (status card +
   dated History instead); older versions open only on request, with an "Older memo — vN, <date>" banner.
REVIEW & REVISE (cheap re-run): `MemoComment` (deal, memo version, author, stance agree|disagree|context|question|change,
text, quote = selected passage, section, via typed|voice, status open|applied|dismissed, applied_in, response).
API `<id>/comments/` GET/POST · `<id>/comments/<cid>/` PATCH/DELETE (applied ones are kept) · `<id>/revise/` POST {model}
→ `AnalysisJob.mode='revise'` → `engine.stage_revise`: stages `rescore` (scorecard JSON + comments → changed criteria →
`score()` → new bars) and `revise` (memo with scorecard placeholder → only the affected sections as ```html blocks,
each starting with its original <h2>, swapped in by `apply_sections`/`memo_sections`) → new `MemoVersion`, comments
marked applied with a response, "Deal lead review — comments applied" table at the end. No digest/research/risk/
integrate. UI (`components/MemoReader.tsx`): memo iframe + sticky Review panel; the frame is sandboxed WITHOUT scripts,
so the selection is POLLED (220 ms) — a selection shows a "Comment on this" button, a click inside a highlighted passage
focuses its note; quotes are painted with the CSS Custom Highlight API (`findRange` matches ignoring whitespace);
no stance labels (deal lead wants plain comments: highlight → "Comment on this", or a general comment); composer has ⌘/Ctrl+Enter and voice dictation via the Web Speech API (Chrome/Edge/Safari).
UPDATE WITH NEW FILES (deal lead, 23-Nov-26 — cheap path for a few extra materials, e.g. a revised model / QoE / answers):
`AnalysisJob.mode='update'` (`POST <id>/update/` {model, allow_partial}; needs a memo + files not yet read) →
`engine.stage_update`: `stage_digest` reads ONLY the unread files (same readability gate / blocked panel) →
stage `update` (`P.UPDATE_TASK`: deal brief + research dossier + `memo_text(memo)` + current scores + the NEW fact sheets →
what the files are · What changes table before→now (a model compared year by year) · questions now answered · new risks
· effect on the view + JSON summary/changes/answered/headline) → appended to `deal.research` under "# Updates from new
materials", `refresh_headline`, fund: a new workbook recomputes `fa.compute` (memo block replaced between `<!--fa-->`
markers) → `stage_revise(job, update=md)` (`P.UPDATE_REVISE_NOTE`; open comments applied in the same pass) → new
MemoVersion + "Updates from new materials" table (`update_notes`: memo vN · date · files · what changed;
`AnalysisJob.result` {files, summary, changes, answered, version}, migration 0027); audit `analysis.updated`. No
overview / research / risk / full integration. UI: shared `components/UpdateDialog.tsx` (files not yet in the memo, add
files with the rejected-file handling, cost ~$0.60–2.50 Sonnet, model) opened from the Review panel ("＋ Add files &
update memo"), the Files tab ("Update memo with these files" when a memo exists) and `FilesStatus` ("Update memo with N
new file(s)" + "Full re-run"); progress steps `UPDATE_STEPS` (read the new files · work out what changed · re-score ·
rewrite affected sections).
Cost: `request_cost` uses per-model prices in `settings.ANALYSIS_MODELS` (Sonnet/Opus 5.5 cache reads 0.05× input);
meta `recent_costs` = actual avg of the last 10 done runs per model, shown next to the estimate on the New deal page.
`ask()` continues replies cut off at max_tokens (up to 3 continuations) and retries an empty reply once with twice the
room; digests get 12K tokens per 25-page part. THINKING: the 5.x models think by default and `max_tokens` covers
thinking + text, so `engine.thinking_opts` turns thinking off for reading/memo writing (Haiku 5.5 `disabled`, Sonnet 5.5
`between_tools`, Opus effort low) and keeps it with +16K room for research/risk/score (`think=True`). Without this a
digest can spend its whole budget thinking and return no text ("summary came back empty").
Files card: read failures (not missing files) are retried by "Re-read N files & run".
CV PRICING STANCE (deal lead, 01-Dec-26): in a CV the GP is on both sides by design; the incoming lead secondaries investor
sets / validates the price. `prompts.CV_STANCE` (appended to every CV prompt by `prompts.framework('cv')`) forbids the
"buyer and seller / own mark / sponsor-set price / price-setting conflict" framing as a con, risk, recommendation theme or
score reason (one neutral line on who set the price + price vs NAV); the CV thesis = backing a sponsor's STAR assets.
`engine.cv_language_guard` (end of `stage_memo` and `stage_revise`, CV only) finds sections / scorecard rationales still
using it (`CV_CONFLICT`) and rewrites only those (`P.CV_STANCE_TASK`, ≤2 passes; job log says whether any remain).
Framework: `defaults.CV_GOVERNANCE` / `cv_pricing_stance` (migration 0028, CV + Buyout, main + personal copies; reference
md files updated). RECONCILE RULE (all frameworks, `prompts.RECONCILE_RULE`): differing debt / leverage / EBITDA / NAV
figures are first explained by date and basis (Oct vs Nov, signing vs close, pro forma, adj. vs reported, gross vs net,
holdco / PIK / RCF), shown as a short dated reconciliation; only what stays unexplained is a measured "to confirm" point.
MISSING INFORMATION & UNLISTED GPs (deal lead, 01-Dec-26, all frameworks, `prompts.EVIDENCE_RULE` in every prompt): a gap
in the materials is never a low score — research it on the web (RESEARCH_TASK items 10–11: investor quality + a criterion
gap sweep, since scoring can't search); only when nothing is found anywhere → null + "No information in the materials or
public sources" + a diligence question. A sponsor / CV lead / manager / VC not on the ADCG lists is assessed from public
evidence (HEC–Dow Jones, Preqin / PitchBook top performers, PEI 300, fund sizes and series momentum, exits, LP base,
reputation, litigation) and scored like the lists would; `scoring.apply_gp_tiers` keeps that score ("assessed from public
sources") and NO LONGER falls back to `unlisted_score` — no evidence = null with a clear note.
Revise includes the data-room fact sheets when the comments touch figures (`FIGURE_TALK`) or `job.result.with_materials`.
Migration 0029 queued the Walter CV memo revise with the deal lead's comment (no-op if the deal isn't found).
IC QUESTIONS & ANSWERS (deal lead, 14-Dec-26, every framework): after the memo goes to the IC, the deal lead pastes the
members' questions (whole emails fine) or attaches .pdf/.docx/.eml/.txt (read locally, not stored) → `POST <id>/qa/`
{text, files[], web, model} → `AnalysisJob.mode='qa'` (never touches the deal's status / memo; excluded from the deal's
`jobs`, the pipeline's running list and the "already running" checks) → `engine.run_qa` / `stage_qa`: qa_read (Haiku
splits the text into questions + asker + search keywords, ≤40) → qa_search (`qa.page_texts` = FULL text of every
data-room file per PDF page / slide / 40-row sheet block, cached in `DealFile.text_pages` {sha, pages}, migration 0030;
`qa.Index` BM25 → ≤7 excerpts per question, ≤3 per file) → qa_answer (batches of 5; materials fact sheets + memo text +
research dossier + fund analytics brief cached, the excerpts, web search 3/question; `P.QA_ANSWER_TASK`: headline, answer_md
with a table where numbers compare, optional visual {bar|line|table}, gaps, confidence, sources with EXACT quotes, kinds
excerpt|factsheet|memo|web) → qa_check (`qa.verify`: quote must be in that excerpt / file / fact sheet / memo — normalised,
"…" fragments in order; a web URL must be one the search returned (`ask(seen=…)` collects them); chart values checked
against the cited text; unverified sources lower the confidence and show "⚠ not verified"). Output: `GET <id>/qa/` runs,
`<id>/qa/<jid>/` full (answer_html via `qa.md_html`, escaped; visual_html via `qa.chart_svg` / `table_html`), DELETE (cancels
a queued/running one), `<id>/qa/<jid>/pdf|docx|html/` (`qa.document` → `memo_pdf.render`; `qa.docx_bytes` with charts as
PNG via headless Chromium `qa.chart_png`, else a data table). UI `components/ICQA.tsx`: deal tab "IC Q&A" + the same panel
under the latest memo ("IC Q&A ↓" in the memo toolbar): 4-step explainer, big paste box + attach, web toggle, model,
live progress steps, run chips (answered / partly / not found), KPI strip, question index, answer cards (status +
confidence pills, headline, detail, chart, "Still to confirm", sources with ✓/⚠; a file source opens the original at the
page), Download PDF / Word. Audit `analysis.qa`.
RESUME (27-Nov-26): `engine.resumable` — if the previous full run failed at integrate / score / memo within 7 days, every live
file is still `digested` and none was uploaded since, the next run reuses the opportunity summary, research and risk
review and starts at the business-plan step (logged "Resuming the run of …"). `fa.from_files` uses `DealFile.name`.
RUN HEALTH (deal lead, 23-Dec-26 — SMART run sat "Queued" with 0 of 10 files read): `analysis_worker` refills each slot
as soon as its run ends (the old `pool.map` batch made a new run wait for every run in the batch, and one crashing run
killed the worker for good); a crash is written on that job (`run_one`), claim errors are retried, a heartbeat goes to
`AppSetting['worker']` every ~10 s, and `start.sh` restarts the worker if it ever exits. `views.health(job)` (in `job_json`)
explains a queued run after 45 s — waiting behind named runs / engine not picking up (heartbeat > 60 s) — and flags a running
run with no logged step for 20 min as stalled. `POST <id>/restart/` cancels the stuck run and queues an identical one
(digests kept; `resumable` reuses summary/research/risk when it stopped later); a cancelled run finishing late never
overwrites the new run's deal status. UI: `RunNotice` at the top of the progress card (blue waiting / amber stuck / red
failed) with one action: Start again · Restart from here · Try again (from here) + "Change files or settings…".
NET RETURNS ON ADCG'S TERMS (deal lead, 23-Dec-26 — SMART memo repeated the PPM feeder's net returns although his
comment gave ADCG's 1.5% / 20% over 8% terms): `returns.py` — the model only EXTRACTS (`P.RETURNS_TASK`, label `returns`:
gross cases from the model / PPM, the materials' fee basis, ADCG's own terms ONLY when the deal lead states them in notes /
instructions / comments (latest wins), and `model_vs_cim` differences); the APP computes ADCG's net MOIC / IRR
(`net_from_gross`: yearly fee on invested capital, carry on total profit with full catch-up once the post-fee IRR clears the
hurdle, never below it) → `Deal.returns` (migration 0031), "# Net returns (computed by the app)" appended to `deal.research`,
headline fact "Net to ADCG" (src App). `engine.stage_returns` runs after integrate (non-fund, with files) and in revise when a
comment talks fees / carry / hurdle / net returns (`RT.FEE_TALK`), an update brings a model / returns change, or
`job.result.returns_refresh`; then `RETURNS_SCORE_NOTE` (re-score returns / fees / alignment criteria) and
`RETURNS_REVISE_NOTE` (rewrite key facts, §1, §8, Pros & Cons, Recommendation with the app's figures). `RT.insert` puts the
returns table (`<!--rt-->`, ADCG net vs materials net, Δ, assumptions) under the §8 Returns heading and the model-vs-IM / PPM
table (`<!--mvc-->`) under §6 — memo and revise. Fail-soft: the step never stops a run. REVISE_SCORE_TASK: comments or new
information that change facts MUST flow into the scores. Migration 0032 queued the SMART revise with the deal lead's comment. SENSITIVITIES & SWEEP (23-Dec-26, 2nd pass —
SMART's sensitivity table stayed on the PPM basis): RETURNS_TASK also extracts `sensitivities` (often net-only), the
materials' fee stack as numbers (mgmt / carry or performance fee / hurdle / upfront / underwriting / other annual) and a
`reference` case (gross + net on the same basis); `RT.calibrate` fits an extra annual drag so the materials' fee model
reproduces that case, `gross_from_net` backs out each sensitivity's implied gross, which is re-netted on ADCG's terms
(table "Sensitivities" in the `<!--rt-->` block, "implied" pill). In revise, `returns_sweep` (≤2 passes, label `revise
returns sweep`, `P.RETURNS_SWEEP_TASK`) rewrites every returns-bearing section (`RETURNS_TALK`, outside the scorecard,
not the appendix) the main rewrite skipped. If ADCG's terms net LOWER than the materials, the memo says so. Migration
0035 queued a second SMART revise.
WHAT CHANGED (deal lead, 23-Dec-26 — site only, never in the memo): every new `MemoVersion` gets `snapshot` (overall, band,
section scores, first returns case, facts) and `changes` (migration 0033) from `changes.record(job, version)` — called by
stage_memo, stage_revise (stage detail "Summarising what changed") and run_bench (no narration). The app diffs score /
band / section scores / net returns (ADCG or materials basis) / headline facts and the memo's h2 sections (`section_diff`:
rewritten with % changed, added, removed; original heading text); triggers = comments applied in that version, new files
(update result, or files uploaded since the previous version on a full re-run), mode; then a cheap Haiku call (label
`changes`, `changes.TASK`) groups it into 2–5 themes {title, effect positive|negative|mixed|neutral, summary, sections,
comment_ids} + a headline (fallback headline from the numbers; theme sections kept only when they match real headings).
Migration 0034 backfilled older versions (numbers + sections, no themes). API: `memo_meta` carries `changes`. UI
`components/WhatChanged.tsx`: `ChangeCard` above the memo (compact, dismissible per version via localStorage `wc-hidden`;
KPIs score / net returns / section scores / sections rewritten; theme cards; "Every section, figure and comment →"
details) and the deal tab **What changed** (before IC Q&A; `ChangesTimeline`); a section chip scrolls the memo frame to that
h2 and flashes it (`jumpInFrame`; from the tab via sessionStorage `memo-jump`, opening older versions when needed).
MEMO QUALITY CHECK (deal lead, 23-Dec-26 — SMART had III.3 after III.4/III.5 and III.4/III.5 twice): `memo_check.run`
at the end of stage_memo and stage_revise (so every comment / update run too), before the version is saved:
`structural` (app, exact) keeps one copy of any repeated section (Part III matched by the framework section it covers;
the copy whose stated score matches wins), puts Part III back in framework order numbered by framework position (summary
= n+1) and corrects each sub-section's stated "x / 10" and "weight y%" to the scorecard; then `review_and_fix` (label
`memo check` → findings JSON: contradicting figures, text vs computed scores / net returns, repeated content, broken house
rules; `memo fix` rewrites the flagged sections). Findings → `job.result.checks` → `MemoVersion.changes.checks` → "Quality
check" KPI + list in the What-changed card. Fail-soft. WHOLE-MEMO ORDER (deal lead, 23-Dec-26 — SMART v6 had §8 after §1
and again after IV, §2–6 after IV, Deal-specific twice, a summary numbered III.6 with the placeholder text):
`memo_check.canonical` runs first inside `structural` — splits the body (after </header>, before <footer>) into h2 blocks,
classifies each (I n · II · III.k by framework section · SUM · IV · A.n · Z review tables; unnumbered h2s stay with the
previous block), keeps ONE copy per key (Part III: the copy whose stated score matches; SUM: the one holding the
scorecard; else the longest), strips the `[SCORECARD …]` placeholder, re-places the part banners (I, III, A) and the
`.sc-head` panel (right under the III banner) and rebuilds the house order with III.k = framework position and the
summary III.(n+1). `engine.apply_sections` now splits a revised block that holds several sections, never writes the
placeholder or the app's scorecard / summary back, matches Part III by section name, and drops a section the memo
doesn't have. Migration 0038 repaired every deal's latest memo (new version, mode `repair`, only when something changed). PART III
HEADING (deal lead, 24-Dec-26): Part III is named like II and IV — `canonical` always emits `<h2 class="part">III · ADCG
<framework> Deal Scoring</h2>` (title from the memo's own banner / heading, else `memo_check.part3_title` from the framework
sections) followed by the `.sc-head` panel, before III.1; the old `part-h` III banner is dropped; prompts + blueprint ask for
the h2; stage_memo puts the panel under either form. Migration 0039 re-ran the repair on every latest memo.
RULES (deal lead, 23-Dec-26, `prompts.framework`): `SPONSOR_EXPERIENCE_RULE` (all tracks — adjacent businesses with the same
economics count, unrelated ones don't) and `GOVERNANCE_RULE` (non-fund — ADCG is a ~1–3% co-investor; its own lack of
rights is never a risk / con / score reason; judge the LEAD's rights; a minority lead with weak rights is a concern).
RETURNS: ADCG IS THE CO-INVESTOR — RETURNS_TASK marks each case `level` deal | co_investor | investor_net; `RT.compute` applies
ADCG's fees to `deal`-level gross only (co-investor cases shown "as the materials show it"); the deal-level case leads.
SPIDER CHART (deal lead, 23-Dec-26): `spider.py` — `axes(scorecard, summary)` (exact section scores, fallback note = most
telling rationale), `refresh(job, deal)` (Haiku label `spider`: ≤12-word comparative note per axis) → `scorecard.spider`;
`svg` (shape only, no numbers) + `insert` (`<!--spider-->` figure just before "II · Investment Pros and
Cons") in stage_memo and stage_revise (refreshed when scores move). Migration 0036 backfilled axes. ZOOMED SCALE (deal lead, 25-Dec-26 — every spider looked like a regular polygon: section scores cluster at 6–8 on a 0–10 radius): `spider.scale` maps the deal's own range (+ pipeline medians) onto the radius (span ≥ `MIN_SPAN` 2 points, anchored so the strongest section touches the outer ring; equal scores stay equal), marks each axis `rank` strongest / middle / weakest (dot + label colour) and `vs_pipeline` above / in line / below the median of the other deals on the same framework (`spider.peers`, ≥3 deals; dashed ring + legend); `scaled(ax, deal)` at read time (snapshot view, memo insert); the notes task gets rank + vs_pipeline so the strongest and weakest axes read differently. Migration 0040 redrew the chart in every latest memo in place. `GET <id>/snapshot/`
(`views.DealSnapshot` + `pros_cons(memo_html)`: pros / cons = the two lists in Part II, risks = `.risk-list` or Key-risks
paragraphs) → UI `components/Spider.tsx`: `GlanceCard` on the deal page above the tabs (spider + top 3 pros / cons) and
`SnapshotPanel` slide-out (score, section bars with weights, spider, net returns, every pro / con / key risk) from the
memo toolbar's "◈ Snapshot". Migration 0037 adds the deal lead's 4-point comment to SMART and queues (or joins) a revise.
Prompts in `prompts.py`; framework + materials are prompt-cached.

## Frameworks (editable, versioned — Framework tab)
MAIN vs PERSONAL (Nov-26): `Framework` rows = the MAIN framework (the deal lead's; team default) — only admins
(`users.views.is_admin`: superuser or role admin) edit it (`PUT ?scope=main`, restore, reset-to-defaults). Everyone else
edits their own `PersonalFramework` (user, key incl. `house`; created on first save, `base_version` = main version copied),
which ONLY their analyses use: `run_job` sets `frameworks.ACTIVE_USER` = job.created_by, so `frameworks.get(key)` returns
their copy (`as_framework`, unsaved Framework) else the main; each run records `AnalysisJob.framework_source` (username or
'' = main) + `framework_config` snapshot (Criteria tab uses it). `frameworks.main(key)` always = main. API: GET/PUT
`<key>/` default scope = main for admins, mine for others (`?scope=main` read-only view); `<key>/reset-mine/`;
`<key>/propose/` {note} → `FrameworkProposal` (changes = `frameworks.diff(main, mine)`); `proposals/` (admin: all,
others: own); `proposals/<id>/` {action approve|reject|withdraw, response} — approve saves the proposer's config as a new
MAIN version (note "Approved X's proposal") and drops their copy if identical. UI: `ScopeBar` on each framework page
(Main framework / My framework · View main · Reset to main · Propose to main), same in the ADCG preferences panel;
Account page "Framework change requests" (admin approve/reject with reply; others see status / withdraw). The Claude
skills follow the MAIN framework only — nothing on the site writes to them.
STANDING RULE (deal lead, 20-Dec-26): every change to a framework, the memo, the flow or the analysis rules made here is
mirrored in his Claude skills (adcg-buyout-skill, adcg-cv-skill, adcg-venture-growth-skill, adcg-fund-manager-evaluation)
in the same session via `propose_skills` — audited and brought fully in line on 20-Dec-26 (CV pricing stance, reconcile
rule, missing information / unlisted GPs, workbook + CD&R track-record checks, quartile search, IC follow-up questions).
Edits made by people on the Framework tab (weights, criteria, GP tiers) are NOT pushed to the skills automatically.
ADCG PREFERENCES (`Framework` key `house`, defaults `defaults.HOUSE_CONFIG`) — NOT a fourth framework in the UI: each
framework page has an "ADCG preferences" subsection (`FrameworkPage` `PrefsSection`, the ones whose `applies` include it)
and a glossy red "ADCG preferences" pill centred in the tab bar on the Framework tab (static next to + New deal under 1100px) opens the shared editor as a slide-out
(`pages/HousePrefs.tsx`, `openPrefs()` event; `#framework/house` also opens it):
house rules applied to every deal on every framework — preferences[{id,title,importance high|medium|low,applies[buyout|cv|vg],
guidance}] + `max_adjust` (0.5). `frameworks.house_text(track)` is appended to every stage's system prompt (memo: weave
into the narrative, never a list/section); the scorer returns `house_fit[{id,fit −2..2|null,why}]`;
`scoring.apply_house` → importance-weighted mean fit (−1..1) × max_adjust added to the overall (band recomputed), saved
as `scorecard.house` + `summary.framework_overall/house_adj`, noted under the memo bars, shown in the Criteria tab.
Not in `KEYS` (not a scoring track); `ALL_KEYS` for the API/seed.
THREE frameworks (Nov-26): `buyout` = **ADCG Buyout** (buyouts, co-invests alongside a sponsor) — sections Sector Focus ·
**Sponsor Quality** (replaced Trophy Asset; weights placeholder until the deal lead sets them) · Business Quality ·
Valuation & Leverage · Alignment (no sponsor criterion); `cv` = **ADCG CV** (continuation vehicles / GP-led secondaries)
= the ORIGINAL buyout framework (Trophy Asset; history copied by migration 0012, which also rebuilt `buyout` via
`defaults.buyout_from_cv`); `vg` = ADCG Venture Growth (unchanged). Track `cv` everywhere (`Deal.track`, research JSON,
`TRACK_RULE`, `SCORE_TASK['cv']`; CV memos use the buyout memo templates via `prompts.base()`; badge "CV";
`#framework/cv`). Existing deals keep their track until re-analysed. Alignment has NO Mark credibility / Minority
protections-information rights criteria in any framework (migration 0013 `defaults.drop_alignment_extras`, which also
rewrites the co-invest weighting rule so it never re-adds them): Buyout = management + structure/governance; CV = sponsor
track record + management + structure/governance. Business Quality (Buyout + CV) always includes Competitive intensity &
pricing pressure, Disruption risk, Moat & barriers to entry (`defaults.COMPETITION_CRITERIA`, migration 0014; never
swapped out by the sector library — `frameworks.render` says so). CV Trophy Asset (migration 0016,
`defaults.TROPHY_CRITERIA`) = the sponsor's STAR asset kept by choice to compound, not a failed sale: performance within
the sponsor's fund · why a CV (kept by choice vs no buyer) · compounding runway · value creation so far · market position.
VG (migration 0017, `defaults.THEME_CRITERIA` / `VAL_CRITERIA`, live weights kept): Theme = themes we must not miss —
early signals · technology step-change · TAM & revenue momentum · crowding & timing · value capture · durability & policy;
Valuation & Evolution = entry multiple vs comps · quality-adjusted multiple (EV/gross profit, margins & moat) · VJR ·
evolution across rounds · terms · exit maths. `scoring.vjr` measures the fundamental step-up on GROSS PROFIT when
`valuation_evolution.gm_from/gm_to` are given (else ARR) and echoes `milestone`. VG weights (migration 0018,
`defaults.reweight_vg`): Theme 25 · Valuation & Evolution 15 · Investor Syndicate 25 · Company & Management 20 ·
Competition 10 · Venture Fundamentals 5. Syndicate = Marquee GP index (auto) · tier-1 lead in each round · insiders
doubling down · strategic investors (Nvidia, AMD, Broadcom, Google…) · tier-1 concentration. Company & Management =
founder track record (exits) · pedigree & network · moat & IP · customer quality & scaling · execution · team.
ADCG GP TIERS (key `gps`, `defaults.GPS_CONFIG`, ONE list shared by Buyout + CV; personal copies like any framework):
`sponsor_tiers` T1/T2/T3 (buyout sponsors) + `secondary_tiers` P1/P2/P3 (lead secondaries investors, CV) + `unlisted_score`.
Criteria with `auto: sponsor_tier` (Buyout: Sponsor Quality; CV: Alignment "Underlying sponsor tier") and `auto:
secondary_tier` (CV: Alignment "Lead secondaries investor tier") — the CV dual manager check — are scored by
`scoring.apply_gp_tiers` from the scorer's `sponsor_gp` / `secondary_lead` (fuzzy `gp_tier` match; not listed → the
scorer's own score, else `unlisted_score`). `frameworks.gps_text` adds the lists to Buyout/CV prompts (migration 0020).
UI: `GpTiersSection` on the Buyout and CV framework pages (P1–P3 edited on the CV page).
GP TIER MEMBERS ARE FIRMS (migration 0021, `framework/gp_entities.py`): every tier member (ADCG GP tiers AND the VG
Marquee tiers) is `{name, domain, aliases?, note?, heard?}` — old plain strings still load via `gpe.as_member`
('NVentures / NVIDIA' → aliases; `VG_DOMAINS` gives VG names their websites). Matching is by IDENTITY, never shared words:
`gpe.find(tiers, name, domain)` = website first (`same_domain`), else the exact `name_key` of the name or an alias, and a
member whose website differs is never matched by name (The Sterling Group ≠ Sterling Investment Partners; 'TPG Capital'
≠ 'TPG' unless the scorer gives tpg.com). The scorer returns `sponsor_gp_domain` / `secondary_lead_domain` and each VG
investor's `domain`. Deal lead's verified lists (`SPONSOR_T1` 19, `SPONSOR_T2` 47; `heard` = the dictated spelling) are
loaded by `load_sponsor_lists`; lead secondaries `SECONDARY_P1` 8 / `SECONDARY_P2` 10 by `load_secondary_lists` (migration 0022;
a website-less entry under one of the firm's names is replaced). `GET /api/v1/frameworks/gp-lookup/?q=` = firms already on the lists (+ where) + live
web lookup (`suggest.external`). UI: `components/GpPicker.tsx` — `MemberChips` (logo chips; dashed = no website yet) and
the small **Find GP** voice/type finder next to the GP tiers / Marquee GP Index headings (pick a firm → tier buttons; a
firm already listed is moved; manual name + website fallback). Proposals list GP tier adds/moves (`frameworks.diff`).
SYNDICATE CLUSTERS (deal lead, 20-Nov-26, migration 0024): VG `marquee.floors` {t1_one 8, t1_two 9, t1_three 9.5,
good_three 8} — `scoring.marquee` lifts the formula score to the floor for distinct tier-1 names (and 3+ T1/T2/S names);
smaller / unlisted VCs never lower it; guidance on Marquee GP depth + Tier-1 concentration + `render` text says so;
editable on the VG framework page. Buyout / CV: scorer may return `co_sponsor_gp` / `_domain`; `apply_gp_tiers` checks
both, the stronger sets the sponsor-tier score (rationale names both), `scorecard.co_sponsor_tier` shows in the score panel.
GP tier moves (migration 0019, `defaults.move_tiers`): AlleyCorp → T1; 8VC, Factorial Funds, True Ventures, SOSV, Monolith → T2.
FUND MANAGER EVALUATION (deal lead, 20-Nov-26): 4th framework key/track `fund` = **ADCG Fund Manager Evaluation** — primary
fund commitments (large-cap / mid-market / lower mid-market buyout, venture & growth, GP-led and LP-led secondaries) from
the manager's data room. `defaults.FUND_CONFIG` (+ `framework/fund_skill.md` guidance): Strategy & Positioning 15 · Track
Record 25 · Underlying Portfolio Quality 20 · Team & Stability 20 · DDQ, ODD & Governance 10 · Terms & Market Standing 10
("Manager tier" auto=sponsor_tier, matched against BOTH ADCG GP lists — sponsor T1–T3 and secondaries P1–P3), weighting
rules for venture / secondaries / emerging managers, deal-specific 10%. Stage prompts via `prompts.task(name, track)`
(`FUND_OVERVIEW_TASK`, `FUND_RESEARCH_TASK` incl. background/litigation/departures/HEC–Dow Jones standing, `FUND_RISK_NOTE`,
`FUND_INTEGRATE_TASK`, `SCORE_TASK_FUND`). TRACK-RECORD ANALYTICS ARE COMPUTED BY THE APP, never by the model:
`fund_analytics.py` reads the portfolio workbook (deal schedule, fund table, long or wide cash flows; Total rows skipped;
xlsb/xls/ods converted) → `compute`: pooled MOIC / IRR (cash-flow XIRR, else two-point or weighted), loss ratio, ex-top-1/2/3,
top-2 share of gains, by fund / sector / deal lead / vintage / region, outcome buckets, dispersion → `Deal.analytics`
(migration 0025); fallback = deals/funds the model extracted. `fa.brief` feeds the prompts; `engine.insert_analytics` drops
`fa.memo_block` (KPI tiles + SVG scatter / histogram / ex-top bars / group bars) under "4 · Underlying Portfolio Analysis"
(re-inserted on revise). Fund memo (`prompts.fund_memo_tasks`): I — 1 Introduction to the Manager · 2 Strategy · 3 Track
Record · 4 Underlying Portfolio Analysis · 5 Team and Management Biographies · 6 Independent Background Verification · 7 DDQ
Check · 8 Operational Due Diligence (RAG visual) · 9 Market Standing and Peer Ranking · 10 Fund Terms and Alignment | II Pros
& Cons | III ADCG Fund Manager Evaluation Scoring | IV Recommendation | Appendix. `GET <id>/dashboard/` = standalone sortable
HTML dashboard (`fa.dashboard_html`; detail JSON `has_dashboard`) → "Track-record dashboard" button on the memo toolbar.
VINTAGE QUARTILES (deal lead, 22-Nov-26): every fund vs ITS OWN vintage-year quartiles for the narrowest published peer
group (e.g. Europe buyout). FUND_RESEARCH_TASK finds the thresholds (manager's own benchmark first, checked; else Cambridge /
Burgiss / Preqin / PitchBook / Invest Europe on the web; "not found" never estimated) → "Vintage benchmarks" table;
FUND_INTEGRATE_TASK returns `benchmarks[{fund, vintage, peer_group, source, as_of, origin materials|web, net_irr/net_tvpi/dpi
{uq, med, lq}}]` and the manager's claimed quartile verbatim — the model never assigns a quartile. `fa.benchmark` places each
fund per metric (≥UQ Q1, ≥median Q2, ≥LQ Q3, else Q4; inconsistent thresholds ignored; matched by fund then vintage), overall
= IRR & TVPI (a split rounds to the more conservative), `claim_check` confirmed / better / overstated, `too_early` < 4 yrs →
`Deal.analytics.quartiles`; `fa.quartile_brief` appended to `deal.research` (scorer + memo use it); `engine.insert_quartiles`
puts `fa.quartile_block` (KPIs, table with Q pills, net TVPI / net IRR band charts, "no benchmark" gap) under "3 · Track
Record" (memo, revise, dashboard). Migration 0026 updates the criterion guidance (`defaults.QUARTILE_GUIDE`).
FUND DASHBOARD & BACKGROUND (deal lead, 24-Nov-26, modelled on his Gemspring dashboards): `fund_analytics` also reads the
operating read-through (entry/current revenue, EBITDA, EV, multiple, net debt, hold, add-ons, ownership, sourcing, seller, HQ,
description — `OPS_NUM`/`OPS_TXT`, all optional) → per deal growth / margins / multiples / write-off / at-cost; pools add
capital lost realised vs unrealised, realised MOIC, median deal, hold, write-offs, share of capital; `value_creation`
(aggregate revenue vs EBITDA growth, margins, median entry vs current multiple, expansion/contraction, add-ons),
`deployment` (vintage × fund), `lead_concentration`. Multiples use MEDIANS. Realised deals without an exit date are dated by
hold. ANALYTICS v2 (deal lead, 30-Nov-26 — Gemspring dashboard showed blanks): `read_workbook` COMBINES deal
schedules split across sheets (`_union`; fund = sheet name when several are combined; '… Total' rows skipped) and joins
any table with a company column + descriptive columns (`_attr_table`: portfolio overview, operating metrics) across ALL
workbooks by `nkey` (case/punctuation/legal suffixes ignored) — `enrich` fills only EMPTY descriptive fields, never money.
FUND_INTEGRATE_TASK `deals` now ALWAYS carries fund / sector / lead / region / dates (money only when no schedule
parsed); `fa.recompute(src, analytics, meta.deals)` joins them + the portfolio map (theme stands in for a missing sector,
description, playbook); a deal with no date takes its fund's vintage from the fund table. `analytics.v` = `fa.VERSION`;
the dashboard view rebuilds older analytics from the workbooks (`fa.refresh`, local, free) on first open. FUND LABELS & DATA CHECKS (deal lead, 30-Nov-26
— "Summary of Investments" showed as the fund): `_deal_table` takes the fund from fund SECTION rows ('Gemspring Capital Fund
I, L.P.') and '<fund> Total' rows, the realised/unrealised status from section rows; a sheet title is a fund only when
`fundish` (never Summary / Schedule / Portfolio…); footnote markers stripped (`clean_name`), notes rows ('Subsequent Q1
Events(4)') skipped, `nkey` ignores '(fka …)'; money converted by the stated unit ('$ in millions' → ×1e6, `_unit`) and
tables 1,000× apart harmonised (`_rescale`); `canon_fund` maps labels onto the fund table's names (same number, series
words / initials, manager name ignored); a workbook fund that came from a sheet name loses to the materials' fund;
`verify` → `analytics.data_checks` (unit fixes, the same company with different numbers, deals with no fund, labels not in
the fund table, entry before vintage, stray units) → job log, `fa.brief` (model must say which figure it relied on) and a
"Data checks" panel on the dashboard Companies tab. Text columns must hold words: a header such as "Fund Investment ($)"
never maps to fund (`NUMERIC_HDR`), a text column that is mostly numbers is dropped (`_text_cols_ok`), numeric values never
become labels (`_is_num`); a title that contains a fund gives just the fund ("Fund III Schedule of Investments" → "Fund III").
CD&R FIXES (deal lead, 17-Dec-26): fund-level lines are never companies (`FUND_ROW`: 'Fund IX', 'Value Building
Partners I (s)', 'CD&R Fund VIII, L.P.' → skipped + data check); a fund label needs a fund NUMBER (`FUNDISH`, so a section
'Fund Currency Options' is not a fund); a 'lead' column must hold the manager's PEOPLE (`person_like`, `_lead_ok` on deal
and attribute tables — sellers / co-investors such as 'Weiss Family', 'Roper Technologies', 'Founder/Management' drop
the column with a data check; model-supplied non-person leads cleared); `_fund_table` rejects a sheet that repeats one fund
down the rows and rows without net IRR / TVPI / DPI; `merge_funds` = one row per fund from the workbook fund table + the
materials (PPM), blanks filled, empty ones dropped; `canon_fund` treats the manager's initials as the manager (CD&R Fund
VIII → Fund VIII); `benchmark` ignores 'not found' entries (no thresholds); analytics keep raw `benchmarks`; `recompute`
re-places quartiles from the merged funds (`bm_from_rows` for older runs). `fa.VERSION` 5 (older analytics rebuilt on
dashboard open). REFRESH VINTAGE QUARTILES: `POST <id>/benchmarks/` (fund deals) → `AnalysisJob.mode='bench'`
(`engine.SIDE_MODES` with 'qa': never touches deal status, excluded from the deal's jobs) → `engine.run_bench`: `fa.refresh`
the workbooks, `P.BENCH_TASK` (materials first, then web, 14 searches; thresholds never estimated) → quartiles re-placed,
the memo's quartile block (`<!--fa-q-->` markers / `fa.strip_div` for older memos) and `<!--fa-->` analytics block replaced
→ new MemoVersion. Memo toolbar button "Refresh vintage quartiles" (polls `GET <id>/benchmarks/`). Dashboard
quality rules: IBM Plex Sans (tabular figures) + Source Serif 4 loaded from Google Fonts, amounts scaled to millions,
filters / columns / tabs shown only when the data exists, fund cards = deal funds ∪ fund table (net IRR/TVPI/DPI + Q pill),
quartiles rendered natively (`quartiles()` — KPI strip, table with Q pills and thresholds, band charts), company drawer =
returns tiles + deal profile + entry/current. The run returns `portfolio_map` / `themes` / `manager_profile` / `team` / `background_checks` → `fa.qualitative` →
`Deal.analytics` (map, themes, manager, team, checks). Dashboard = `framework/fund_dashboard.html` (template filled by
`fa.dashboard_html`; JS recomputes everything from the deals with filters fund / sector / lead / vintage / status /
realised-only; 8 KPIs; tabs Fund overview (fund cards, quartiles, MOIC strip by fund, deployment by vintage, MOIC vs
invested) · Companies (sortable, expandable entry vs current record) · Sectors / Deal leads (exposure ledgers + auto
read-through) · Vintages · Value creation · Portfolio map (themes, playbooks, recurrence mix bars, search) · Manager & team
(profile, team cards, background-check register)). Memo: `memo_block` adds MOIC by fund, deployment, losses note, sector
and deal-lead exposure tables, key-people note, value-creation scatter + entry→current multiples; `engine.insert_fund_blocks`
puts `fa.theme_block` under "2 · Strategy" and `fa.checks_block` (register, Clean / Note / Flag) under "6 · Independent
Background Verification". FUND_RESEARCH_TASK runs a background check on EVERY partner / senior professional / firm entity
(courts, SEC IAPD / Form ADV, FINRA BrokerCheck, FCA and local regulators, sanctions, press, portfolio bankruptcies, prior
firms, departures vs DDQ; same-name hits tied to the person) with 45 searches; the scorer scores litigation from the register.
UI: Framework tab "ADCG Fund Manager Evaluation" (`#framework/fund`, `DealFlow` → `FundFlow`), New deal "ADCG Fund Manager",
badge "Fund". ADCG preferences can now be ticked for Fund (none apply by default).
`Framework` (key `buyout` | `cv` | `vg`: name, description, `config` JSON, `guidance` markdown, `version`) + `FrameworkVersion`
(snapshot per save; history/restore). Seeded by `seed_frameworks` from `framework/defaults.py` (structured from the two
ADCG skills; guidance = skill text minus what is now structured). `config`: `weights_flex`, `sections[{name, weight,
description, criteria[{name, guidance, auto?}]}]`, `bands[{label,min}]`, `risk{method derived|register, formula,
register[{name,weight}]}`, `overlays[]`, buyout: `weighting_rules[{when,rule}]`, `sector_library[{name,anchor,criteria,
comps}]`; vg: `tiers[{id,label,lead,part,cap?,members[]}]`, `marquee{base,slope}`, `vjr{ok,caution}`; `anchors[]`,
`calibration_note`. `frameworks.validate` enforces section weights = 100 and register = 100.
`frameworks.prompt_text(key)` = guidance + rendered AUTHORITATIVE "SCORECARD DEFINITION" + app-internal JSON schema
(`defaults.SCHEMA`) → used by every stage. `scoring.score(deal, track, cfg)` applies fixed weights, bands, tier points
+ member re-matching, marquee formula, VJR thresholds and register weights from the config. Each run records
`AnalysisJob.framework_version`. Edits apply to the next analysis; existing deals keep their scores until re-analysed.
API `/api/v1/frameworks/`: GET list · `<key>/` GET (`?preview=1` → rendered prompt block) / PUT {config, guidance, name,
description, note, base_version} (409 on stale base) · `<key>/history/` · `<key>/restore/` {version} | {reset: true}.
Other reference text stays in `apps/deals/framework/` (memo structure, memo shell, `lens.md`; the original skill copies
are the source for defaults).

## UI (`frontend/src`)
Skin = lsvp.com language on the same white canvas/layout: header + tabs float over the page in `.topbar` (no box;
soft blur/fade edge; `#main` is absolute with padding-top so content slides under), uppercase letter-spaced text tabs
with sliding underline, black clipped-corner primary buttons (`--clip`), big light display type, flat 3px cards with
pastel washes (`--wash-*`) instead of shadows, faint pastel glow top-right. Motion: Lenis inertia scroll on `#main` tuned to lsvp.com's Locomotive feel (lerp 0.088, wheelMultiplier 0.72 — measured: a 100px tick travels 72px, settles in ~0.85s)
(`useSmoothScroll`; inner scrollers excluded via `prevent`). Home search has a glowing silver mic (`HomePage` `MicButton`, `lib/dictation.ts` `useDictation({continuous:false})`): speak a company name → it fills the box live and opens the suggestions (`CompanySearch` `trailing` + `openSignal`); hidden where the browser has no Web Speech API, route fade/blur-in, blur-in reveal on scroll (`useReveal`),
reduced-motion respected. Banners render inside `#main`. Deals page views: **Cards** (default; `components/DealCards.tsx` — swipeable
glossy carousel, scroll-snap, centre card highlighted via JS-set --s/--o/--ry, mouse drag / trackpad / ← → / arrows,
click centre card = open, side card = centre it) and **Table**; choice remembered in localStorage `deals-view`. No board view. Pipeline table hover: `RowGlowTable` — one floating `.row-glow` (shadow + pastel wash + glossy sweep) glides behind the hovered row; row lifts, logo pops.
White header with navy top rule + tab bar (Home · Deals (route `#pipeline`) · Framework · Usage · Activity · open deal · **+ New deal** on the
right); the logo goes home. Deal tabs: IC memo · **Criteria** (`components/CriteriaTab.tsx` — "how this deal was scored": framework + version, sector playbook, Standard vs Tailored criteria per section (fuzzy-matched against `criteria_basis` = the framework snapshot the last scoring run used, from `views.criteria_basis`), defaults not used, default-vs-deal weight bars with the reason for each move) · Scorecard · Risk review · Research · Files · Runs · Activity. Hash
routes: `''` home (landing), `pipeline`, `framework` / `framework/vg`, `new` / `new?q=<name>` New deal page (not a modal), `deal-<uuid>[/<tab>]`. Logos: `components/Logo.tsx`
(Google favicon service by domain, initials fallback) — every deal row, board card, deal header, suggestion.
`components/CompanySearch.tsx` = search box with dropdown: mode `pipeline` (existing deals + "Analyse X as a new deal")
and mode `company` (real companies via `GET /api/v1/deals/suggest/?q=` → `apps/deals/suggest.py`: pipeline matches +
Clearbit Autocomplete + Clearout + Wikidata, keyless, merged by domain, cached 6h, each source fail-soft).
Ledger rows get websites from `data/ledger_seed.json`; `seed_ledger --if-empty` backfills empty websites on existing rows.

New deal page never creates or runs anything on its own: **Run analysis** unlocks with a company name (+ API key);
files are OPTIONAL — files = VDR access; no files = public-information analysis ("Run analysis — public info only").
**Save as draft** creates the deal without running. NEW DEAL LABELS BY FRAMEWORK (deal lead, 27-Nov-26): sections are 1 Company · 2 Opportunity details · 3 Data room; with
ADCG Fund Manager selected (`F` in `NewDealPage`) they read 1 Sponsor (Fund name, manager's website) · 2 Sponsor details
(GP name = the `sponsor` field, auto-filled from the fund name by `gpFromFund` until edited; "Fund terms & what to test" with
a fund placeholder) · 3 Data room (fund documents via `FilePicker docs`), plus a fund title/intro and summary wording. Quick
"Add:" chips append tests to the notes (`FUND_TESTS`: track record vs quartiles, deal-by-deal, deal / partner attribution,
background checks on the GPs, departures, geography & sector drift, losses & outliers, DPI, size step-up, fees; `DEAL_TESTS`
for the other frameworks).
RE-RUN AN EXISTING DEAL (deal lead, 18-Nov-26 — e.g. a ledger deal with scores only): the New deal page spots a company
already in the pipeline by name (`twin`, ignoring Group/Holdings/Inc… suffixes) and offers **Re-run <deal>** (uploads go
into that deal, analysis starts with `redigest`, empty fields never overwrite its saved values) · Open it · create a
separate deal; picking a pipeline row there opens `deal-<id>?run=1` (the run dialog opens once). The deal page's empty
memo state has a **Run the analysis →** button, and the run dialog (`RerunDialog`) has a file picker, so files can be
added and the run started in one step ("Run — public info only" when there are none). HEADLINE REFRESH: `engine.refresh_headline`
(both integrate paths) overwrites ev / multiple / leverage / sponsor / one_liner / facts with whatever the run found
(never "only if empty"), logging "Headline figures replaced with the latest materials: EV old → new; …"; a successful run
sets `legacy=False`; the run dialog and the Re-run banner say the headline figures will be replaced.
No data room: `deal_brief` says "Data room: NONE" (every company figure HARD or ESTIMATE, gaps → diligence gates);
digest is skipped; `stage_integrate` → `finalise_without_dataroom` (headline facts from research + what a VDR must
answer, no searches); risks get `in_cim = 'n/a'` ("No data room" in the Risk tab).

## Accounts & activity log
Each person has their own account (`apps/users`): **username login** (`USERNAME_FIELD='username'`, case-insensitive;
email is optional and, where set, also signs in — `LoginSerializer`; old clients posting `email` still work). Roles admin |
analyst | viewer. No emails in the UI. `seed_team` (start.sh, idempotent, never resets a password) creates ali, ray, lyes
(analysts) and admin (admin) with DJANGO_SUPERUSER_PASSWORD as the starter password, names the owner account `sachin`,
renames an untouched `lyees` → `lyes` and clears placeholder `@deal-analysis.local` emails (migration 0003 too).
`password_changed_at` null = still on a starter password → amber banner until they set their own. **Account** page
(`#account`): profile, change password (`POST users/me/password/`), and for admins a Team table (add user, role,
deactivate, reset password → `users/`, `users/<id>/`, `users/<id>/reset-password/`). Logout clears the query cache.
**Activity log** (`apps/audit`): `AuditMiddleware` writes an `AuditEvent` for every POST/PUT/PATCH/DELETE under
`/api/v1/` plus file downloads and sign-ins (failed ones too) — actor, action (`deal.update`, `file.upload`,
`analysis.start`, `framework.update`, `credit.sync`, `user.reset_password`, `auth.login`…), human summary, deal id +
name snapshot, old→new values for deal/file edits, status, IP, user agent; passwords/tokens never stored. The worker
adds `analysis.done|failed|blocked` (memo version, scores, cost). Append-only (no edit/delete API). `GET /api/v1/audit/`
?deal ?user ?group ?q ?before; `?export=csv`. UI: **Activity** tab (`#activity[?user=<id>]`) and a deal's Activity tab.
New mutating endpoints get a generic entry automatically — add a specific branch in `middleware._log` for a nice summary.

## Usage & capacity (Usage tab, header meters)
`apps/deals/usage.py` → `GET /api/v1/usage/` (meters + suggestions); `PATCH` = one of {console_balance} (deal lead types
the Claude Console balance → new anchor, drift vs estimate logged) | {topup} (adds to the estimate) | settings
(`storage_capacity_gb`, `db_capacity_gb`, `plan` hobby|pro|bucket, `warn_below`, `stop_below` — blank = off);
`POST` frees space on approved/passed/on-hold deals (or `deal_ids`); per deal `POST /api/v1/deals/<id>/free-space/`.
**Claude credit is user-controlled**: nothing is detected from billing and there is no default budget. Remaining =
recorded balance − Σ `AnalysisJob.cost` since `credit_as_of` (an estimate; re-sync from the Console). `stop_below`
makes `/analyze/` return 409 `code=credit_paused` (UI asks, then retries with `override_credit`). Log of syncs/top-ups
in `AppSetting` `credit_log`. Storage = real volume size via `shutil.disk_usage('/data')` when mounted (else setting;
bucket = no limit); DB = `pg_database_size`. Storage/DB levels warn 70% / high 85% / critical 95%. "Free up" deletes
original files with fact sheets (`DealFile.archived_at`); digests, research, scores and memos stay; re-analysis skips
archived files. `settings.STORAGE_PERSISTENT` false on Railway without a /data volume or bucket → critical banner.

## Uploads
File rows report `missing` when the stored copy is gone (e.g. lost in a redeploy before a volume); the Files tab
offers per-file **Re-upload** and **Re-upload missing files…** (multi-select matched by name, extras optionally added).
Accepted spreadsheets (`extract.SHEETS`): .xlsx .xlsm .xltx .xltm .xlsb .xls .ods .numbers (xlsb/xls/ods/numbers converted to
.xlsx via LibreOffice first) — an .xlsb model used to be greyed out in the file window; `FilePicker` also has "Show all
file types" (an unfiltered input; unsupported types are skipped with the reason). REJECTED UPLOADS (deal lead, 22-Nov-26): `FilePicker` pins rejected files on top in a `.rej-box` (name, server reason via `stripName`, restricted/password tip, **Replace…** = swap in another copy, **Remove**, Remove all rejected) + "Add more files"; `uploadAll` returns `rejected[{name,error}]` → `rejectedText` names every file in the New deal / Run dialog error, with "Continue without the rejected file(s)"; `FilesStatus` (deal page, run blocked) has **Add files…**. While a run is in progress the deal page shows `RunFiles` under the progress card: every file with live status (waiting / reading / ✓ read · pages / can't be read + reason) and ✕ to remove it — the digest gate re-reads the file list, so a removed file is simply dropped. One file per request (`POST /api/v1/deals/<id>/files/`), 3 in parallel from the browser with per-file progress and
retries; sha256 de-dup per deal; `MAX_UPLOAD_MB` (200) / `MAX_FILES_PER_DEAL` (60). Storage: `MEDIA_ROOT` (start.sh uses
`/data/media` when a Volume is mounted at `/data`) or an S3-compatible bucket when `S3_BUCKET` is set.

## API (`/api/v1/deals/`, JWT; edits need admin/analyst/staff)
GET list (+meta) · POST create · `suggest/?q=` · `<id>/` GET/PATCH/DELETE · `<id>/files/` POST · `<id>/files/<fid>/` GET (download,
`?digest=1`) / DELETE · `<id>/files/<fid>/replace/` POST (re-upload into the same slot; identical sha + existing
fact sheet → kept, otherwise reset to `uploaded`) · `<id>/analyze/` POST {model, instructions, redigest} · `<id>/cancel/` · `<id>/memo/` GET.

## Railway variables
`DATABASE_URL=${{Postgres.DATABASE_URL}}`, `ANTHROPIC_API_KEY`, `DJANGO_SUPERUSER_EMAIL` / `_PASSWORD`, optional
`SECRET_KEY`, `ANALYSIS_MODEL` (default claude-sonnet-5-5), `DIGEST_MODEL` (claude-haiku-5-5), `ANALYSIS_CONCURRENCY`,
`DIGEST_CONCURRENCY`, `MAX_UPLOAD_MB`, S3_* for a bucket. Attach a Volume mounted at `/data`.

## Conventions
Commit format `type(scope): message`. Tests: `cd backend && pytest` (pipeline test mocks `engine.ask`).
