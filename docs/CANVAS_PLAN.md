# Canvas: highlight-and-redraft on the final draft — implementation plan

Status: plan, agreed decisions 2026-11-18. Nothing built yet.

## Agreed decisions
1. A suggestion never adds a made-up figure. Figures the editor supplies (typed in an instruction, or typed directly in the text) are allowed.
2. Selection is word-level: exactly the words the editor highlights, not snapped to sentences.
3. A change arrives as a suggestion (old struck through, new highlighted) with Accept / Reject / Try again; nothing changes until Accept.
4. Every accepted change is saved to disk, so a server restart or the 6 h run expiry does not lose the editor's work.

## What already exists and is reused
| Need | Existing piece |
|---|---|
| All run context (fact sheet, evidence, plan, clients, original blog) | `RunState` in `main._RUNS`; `run.plan`, `run.plan_inputs` (items, points, clients, keywords per section) |
| Draft in a safe shape | `run.sections[i]["paragraphs"]` are strings with link markers (`[[CMI_LINK:…]]`, `[[CLIENT_LINK:Ln\|words]]`, `prompts.SPONSOR_TOKEN`); URLs are filled in only by `pipeline.expand_segments` |
| Per-section facts block for a prompt | `writer._refill_block(ps, inp, ids)` and `writer._refill_item_ids` |
| Guardrails | `writer.strip_meta_sentences`, `strip_outside_sources`, `strip_untraced_figures`, `strip_repeat_figures`, `strip_repeat_evidence`, `clients.normalize_tokens` |
| Re-check + docx with no LLM | `pipeline.run_finalize` (checks + `write_docx`) |
| Display segments + keyword marks | `main._display_sections` / `_keyword_view` |

## Phase 1 — select, suggest, accept (body, FAQ answers, title)

### 1.1 Locating a selection (word-level, link-safe)
The page shows *display text* (markers expanded to link words, the sponsor token expanded to the client paragraph); the run stores *raw text*. New `canvas.py` module:

- `display_map(raw, sponsor, report_url) -> (display_text, spans)`: walks the same tokenisation `expand_segments` uses and records, for every display character, its raw offset; each link's words form one **atomic span** tied to its whole raw marker.
- `locate(run, target, start, end, quote) -> RawSelection`: `target` is `{"kind": "body", "section": i, "paragraph": j}`, `{"kind": "faq", "index": k}` or `{"kind": "title"}`; `start/end` are display offsets inside that paragraph, `quote` the selected text (checked against `display_text[start:end]`, so a stale page is refused with 409 "the draft changed, reload").
- A selection that touches any part of a link widens to the whole link (the marker is never split). A selection that touches the restated client paragraph's link keeps the link words exact (see 1.3).

Frontend: every rendered paragraph gets `data-target` (JSON of the target above). On `mouseup`, the DOM `Selection` is converted to display offsets inside that paragraph by walking its text nodes (keyword `<mark>` spans don't change text, so offsets stay valid). A selection spanning two paragraphs is limited to the first and the bubble says so.

### 1.2 `POST /canvas/suggest` (one DeepSeek call)
Request: `{run_token, target, start, end, quote, instruction, scope}`, where `scope` is `"selection"` (default) or `"paragraph"` or `"section"` (bubble toggle: "rewrite only the highlighted words / the whole paragraph / the whole section").

Prompt (`prompts.CANVAS_SYSTEM` = `WRITE_SYSTEM` voice + `CANVAS_USER`), built by `canvas.build_prompt`:
- THE ARTICLE: title and all headings; the target section's full text with the selection wrapped in `⟦SEL⟧…⟦/SEL⟧`; the paragraphs right before and after.
- THIS SECTION'S FACTS: `_refill_block` for the target section (its planned facts, evidence, keywords, word limit).
- ALL OTHER FACTS AND EVIDENCE: every `plan_inputs.items` entry, compact (`[id] text (source)`), so "add the U.S. figure" works.
- ARTICLE CONTEXT: the original blog's points (`inp.points`) and the client block when the target is the opening (client is never named; its link words stay exact).
- EDITOR'S INSTRUCTION, verbatim.
- RULES (shared with the writer via `prompt_rules`): formal CMI register, positive wording, no outside source named, CMI credit allowed, keep every link marker inside the selection exactly once and unchanged, a figure only if a listed fact states it or the editor's instruction gives it, rewrite only inside `⟦SEL⟧`, match the surrounding sentence so the splice reads whole.
- Output JSON: `{"replacement": "<text for the selected span>", "note": "<what could not be done and why, or empty>"}`.

Code after the call (`canvas.check_suggestion`):
1. Splice the replacement into the raw paragraph (scope `paragraph`/`section`: replace those wholesale).
2. Link markers inside the selection must come back unchanged and exactly once; client link words exact (`clients.normalize_tokens`). Failing that: one retry with the problem stated; still failing → no suggestion, note "the link could not be kept".
3. Run the strips on **only the changed paragraph(s)** inside a copy of the sections (so repeat checks see the rest of the article): meta sentences, outside sources, untraced figures, repeat figures, repeat evidence. Figures allowed = the usual set + numbers in the instruction + numbers the editor typed earlier (`run.canvas.editor_numbers`). A sentence the strips remove is reported in `note` ("dropped: it carried 12% which no fact supports").
4. Return `{suggestion_id, before_display, after_display (segments), note, word_delta, section_words}`; the suggestion is stored on the run (`run.canvas.pending[id]`), not applied.

"Try again" = the same request with `retry_of` (temperature 0.5 instead of 0.3, the previous replacement shown as "not this").

### 1.3 Protected text
- The client paragraph's link words and URLs: never editable; a selection may change the words around them.
- The CMI report link: may be removed only by an explicit instruction ("remove the link"); otherwise kept.
- Headings: title and section headings are editable (manual only in Phase 1), never by the LLM's body call.

### 1.4 `POST /canvas/apply` and re-check
Request: `{run_token, suggestion_id}` (or `{run_token, target, new_text}` for a direct manual edit, see 1.6).
- Applies to `run.sections` / `run.faq` / `run.title`, pushes the previous text to `run.canvas.history`.
- Calls a new `pipeline.refresh_final(run…)`: the checks + `write_docx` half of `run_finalize`, without telemetry or cost logging. Returns the same payload shape as `/finalize` (`result`) so the frontend's `renderFinalPanel` is reused as is.
- Saves the snapshot (1.5).

`POST /canvas/undo` `{run_token}` pops `run.canvas.history` (last change first) and re-checks. "Revert to the agent's draft" restores `run.canvas.original` (kept at the first edit).

### 1.5 Saving to disk
- `canvas.save(run, token)` writes `backend/runs/<token>.pkl` after every apply/undo: the fields the canvas and finalize need (`article, sponsor, report, plan, plan_inputs, selection, hits, fact_sheet, clients, filename, title, sections, faq, evidence, evidence_citations, longtails, report_mode, canvas`), never the logger or futures. Atomic write (temp file + rename).
- `_get_run` falls back to `canvas.load(token)` when the token is not in memory (a fresh logger is attached), so the final page and the canvas keep working after a restart or expiry.
- Files older than 14 days are deleted at startup. The folder is gitignored and stays on the editor's own machine.

### 1.6 Manual edits (Phase 1, minimal)
Double-click a paragraph (or the title, or a heading) → plain-text edit box with the link words shown as locked chips; Save sends `{target, new_text}` with the chips turned back into their markers. Numbers the editor typed are added to `run.canvas.editor_numbers` (allowed figures). No LLM, then the same apply + re-check.

### 1.7 Frontend (final page)
- The final article becomes the canvas: same rendering, plus `data-target` attributes and selection handling. Keyword marks stay; they are redrawn from each re-check payload.
- Selection bubble (floating near the selection): instruction box, scope toggle (words / paragraph / section), Send. Quick actions: Shorten, Expand, More formal, Simplify, Add a figure from the report, Add evidence.
- Pending suggestion shown inline: old text struck through, new text highlighted, the `note` under it, buttons Accept / Reject / Try again. One pending suggestion at a time; the rest of the article is locked while one is open.
- Toolbar above the article: Undo, Revert to the agent's draft, edits counter, "Saved" indicator. Checklist and legend refresh after each apply. Download always serves the latest docx.
- Recheck of a humanized upload keeps working; after a recheck the canvas edits the run's own draft, not the uploaded one (stated in the recheck panel).

### 1.8 Tests (deterministic, `backend/devtools/test_canvas.py`)
- `display_map`/`locate`: plain text, a selection over a CMI link widens to the marker, a selection over client link words, the sponsor token paragraph, a stale `quote` is refused.
- Splice + marker checks: a replacement that drops or duplicates a marker is refused; client link words altered → refused.
- Guardrails on the changed paragraph only: an invented figure is stripped and reported; a figure from the instruction is kept; a figure the editor typed earlier is kept; an outside source name is stripped.
- Apply/undo/revert round trip; `refresh_final` returns checks and writes the docx; save → drop from `_RUNS` → load → same draft.
- `/canvas/suggest` with `llm.chat_json` stubbed (no live calls in tests).
- One live UI check through the preview at the end (select words → suggest → accept → download), on port 8010.

## Phase 2 (after Phase 1 is in use)
- Inline typing directly in the article (contenteditable per paragraph with locked link chips) instead of the edit box.
- History list with per-change preview and jump-back; "compare with the agent's draft" view.
- A facts/evidence drawer beside the canvas: click an item → "work this into the selection".
- Scope "whole article" instructions (tone, length) as a batched per-section run with one review screen.

## Files touched (Phase 1)
- New: `backend/canvas.py`, `backend/devtools/test_canvas.py`, `backend/runs/` (gitignored).
- `backend/main.py`: routes `/canvas/suggest`, `/canvas/apply`, `/canvas/undo`, `/canvas/revert`; `_get_run` disk fallback; `RunState.canvas`.
- `backend/pipeline.py`: `refresh_final` split out of `run_finalize`.
- `backend/prompts.py` (+ `prompt_rules.py` shared rules): `CANVAS_SYSTEM`, `CANVAS_USER`.
- `backend/writer.py`: strips callable on a subset of paragraphs with an extra allowed-figures set.
- `frontend/app.js`, `index.html`, `styles.css`: canvas selection, bubble, suggestion view, toolbar, manual edit box.

## Cost and speed
One DeepSeek call per suggestion (≈6-12k tokens in, ≤800 out), about 5-15 s. Accept, undo and manual edits make no LLM call (re-check + docx ≈1 s).
