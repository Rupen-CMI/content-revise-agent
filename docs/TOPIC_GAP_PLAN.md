# Topic-gap revamp plan (2026-12-02)

Goal: blogs are built around high-demand topics that rival research firms barely cover and CMI's report does not
cover at all, so each blog carries value beyond the CMI report. The prototype lives in `experiments/topic_gap/`.

Backup of the section-based agent (trends / segments / sub-segments / US): branch `backup/agent-v1-sections`
(pushed to origin; includes the uncommitted work of 2026-12-02).

## Decisions (user, 2026-12-02)
- Rival report pages: keep BOTH finders. `fast` = existing `external_reports` search + httpx page read;
  `browser` = the experiment's stealth-browser Google search (patchright, run through an external python set in
  config, laptop-only for now). Which one runs on client laptops is decided later.
- Recommended topic = high interest (demand >= market median, or rising on Google Trends) + low rival coverage
  (<= 2 full and <= 1 partial) + CMI verdict "no" (or no CMI report). CMI "partial" is shown but not recommended.
- Fixed parts kept: opening (CMI link, client links), market snapshot (CMI size/CAGR), key players, conclusion
  (CMI analyst view), FAQ. Removed: trends, segmentation, sub-segments, US analysis.
- 3-4 topic sections per blog; the agent pre-ticks the top recommended topics, the user can change the pick.

## New run flow
1. Article (step 1, unchanged): orient, clients, CMI catalog match.
2. Market & Reports (unchanged): pick market, CMI report, optional competitor reports, confirm fact sheet.
3. **Topics (new step)**: query mining (autocomplete + 6-month Google Trends) -> intel labelling ->
   grouping -> screen -> rival pages (fast or browser, cached 30 days per market) -> coverage judge (CMI page +
   rival pages) -> recommended topics. UI shows topics with demand, coverage level, CMI verdict, rival dots,
   evidence quotes; user ticks 3-4.
4. **Evidence per topic (rebuilt)**: each picked topic's phrases + analyst question drive searches through the
   existing question-evidence path (`pipeline.run_question_evidence`: Bing web + Google News, claim filter,
   DDGS fallback, page excerpts). Key-players evidence keeps the existing player-news search. A selection call
   keeps recent, figure-backed, attributable facts per topic; existing post-filters stay (stale, negative,
   figure verification).
5. **Write (revamped)**: layout = H1 title; opening (CMI link, client link / sponsor); market snapshot
   (CMI figures); one H2 per picked topic (2-3 headings phrased as the searched question); key players;
   conclusion with CMI analyst view; FAQ from high-demand questions.
6. **Checks**: drop section-bound checks (trend shape, sub-segment shape, US 100-200 words, US-only regions,
   segment-name coverage, structure check keyed to the 7 tags); keep the general ones (below); add "each topic
   section answers its analyst question with evidence".
7. **Quality review (new harness)**: run on the 7 test docs; measure share of blog claims NOT found in the CMI
   report page, topic answered with sourced evidence (yes/partial/no), SOP compliance; compare with the backup
   agent on the same docs.

## SOPs kept (general)
Word length; title rules (50-65 chars, near market name, no figure/year); one CMI link within first 200 words with
the report name as anchor; client links in the opening with exact words, client never named; sponsor placement;
SEO keywords (primary market name, secondary, tertiary terms, long-tail); only CMI and regulatory bodies named;
figure policy (<= 2 per sentence, within 12 months, traceable, no calculated multiples); no 8-word copied runs;
no repeated points/figures; positive policy; CMI analyst opinion 1-2; voice/sentence/active-voice rules; no
roadmap/meta sentences; opening <= 20% of body; FAQ rules (40-60 words, own words, no CMI credit).

## SOPs removed (topic structure)
3 trends x ~100 words; segmentation names-only; 2 sub-segments with dominant share; US 100-200 words and US-only
regions; "primary keyword once in every market section" becomes "once in every topic section"; per-section
keyword slot rules keyed to fixed sections (`keyword_research._SECTION_RULES`).

## Build phases (each tested before the next)
1. **Topic engine** in `backend/topic_gap/`: `mining.py` (from `step1_searched.py`, inputs = market + article
   context instead of a docx), `rivals.py` (fast + browser finders, cache), `coverage.py` (from
   `step2_coverage.py`; CMI page = the run's confirmed report, no catalog lookup), `engine.py`
   (`run_topics(market, context, report, logger) -> {topics, screened_out, sources, coverage}`).
   Offline tests with recorded LLM outputs.
2. **Topics step**: `config.CHAIN_MODE = "topics" | "sections"`; `RunState.topics`, `RunState.topic_pick`;
   endpoints `POST /topics`, `POST /topics/choice`, progress events; `GET /run` rehydration; frontend panel
   (reuse the experiment viewer's card/coverage layout) between Reports and Evidence.
3. **Evidence per topic**: per-topic query builder, question-evidence reuse, per-topic select prompt, items
   tagged `topic_<n>` so `PlanInputs.items` carries them.
4. **Planning + write + checks**: topic-mode ORDER and plan validation, new write prompt (reuse
   `prompt_rules` general blocks), topic-mode `run_checks_v3` = general checks + topic-answer check, keyword
   pool remapped to topic sections, `sopcheck` skip-list updated.
5. **Quality review**: devtools harness + live runs on the 7 test docs, report per blog.

The `sections` mode stays switchable until the topic mode is accepted; then the section code is removed
(the backup branch keeps it).

## Open items
- Client-laptop strategy for the browser finder (later).
- Main-app bugs found during the prototype, still unfixed: Bing autocomplete endpoint, `_names_market` failing
  on short words, DDGS breaker.
