import config
import prompt_rules

SPONSOR_TOKEN = "[[SPONSOR_PARAGRAPH]]"
CMI_LINK_PATTERN = r"\[\[CMI_LINK:(.+?)\]\]"
# A client's backlink written by the writer: the link id, then the linked words exactly as the client's paragraph had them.
CLIENT_LINK_PATTERN = r"\[\[CLIENT_LINK:(L\d+)\|(.+?)\]\]"

# What CMI actually DOES — its own offerings/activities, in its own words, pulled from
# coherentmarketinsights.com (/services, /aboutus). Deliberately NOT industry or market names
# (those live in the report catalog and change per run); this is the fixed vocabulary of the
# work CMI itself performs, used to keep a title/framing phrased as market intelligence CMI
# would actually produce, instead of drifting into the original guest post's own topic or voice.
CMI_KEYWORDS = (
    "market research", "market intelligence", "industry analysis", "market monitoring",
    "competitive intelligence", "consulting and advisory", "consumer insights",
    "procurement intelligence", "supplier and demand analysis", "technology research",
    "ESG recommendations", "cross-border expansion", "market forecasting",
    "market sizing", "market trends", "growth drivers", "competitive landscape",
    "key players analysis", "segmentation analysis", "regional market analysis",
    "demand forecasting", "supply chain insights", "syndicated research reports",
    "custom research", "primary research",
)

SOP = """Mandatory content requirements for the revised blog post (these name what each part of the piece must COVER, \

import prompt_rules
for your own reference — none of these names are headings; the piece should still read as one connected blog, and its \
actual section headings must be written fresh for this specific article, not copied from this list):

1. Market Trends: three key market trends relevant to the market. Explain each clearly, including its impact on the market.
2. Market Intelligence Report Context: relevant context from the Coherent Market Insights (CMI) report for the market, integrated naturally into the discussion, never as a standalone promotional section.
3. Market Segmentation: the key segments and sub-segments covered in the CMI report, presented so they are relevant to the overall discussion.
4. Sub-Segment Analysis: pick one sub-segment from each of two different major segments and explain each in detail: key factors driving its growth/adoption, major applications and end-use cases, and its relevance and contribution to the overall market.
5. Country Analysis: a U.S. analysis of 100-200 words covering key market factors, growth drivers, adoption trends, and relevant industry developments.
6. Market Participants / Key Players: relevant companies operating in the market; where appropriate, briefly connect their presence, products, technologies, or strategies to the market."""


ORIENT_SYSTEM = """You are a senior editor at Coherent Market Insights (CMI), a market research firm. You read a guest article, decide the post's market from what the client sells, and plan the web research for it. Respond with JSON only."""

ORIENT_USER = """TASK: read the client brief and the article, decide the post's market (the market of what the client sells), list related markets, list the article's unbacked claims, and propose long-tail searches. Work through the parts below in order: each part builds on the one before it.

INPUT:
CMI's report categories: {categories}

ARTICLE TITLE: {title}

ARTICLE BODY:
{body}

CLIENT PARAGRAPH (holds a paid backlink; the link stays in the final article and the client is never named there):
{sponsor}

CLIENT LINKS (the address of each linked page in the client paragraph):
{client_links}

CLIENT BRIEF (what each client's own web pages say it sells; read from the client's site):
{client_brief}

PART 1: THE ARTICLE'S SUBJECT
"topic_summary": one sentence naming the one product, service or technology the article spends most of its paragraphs on.
- Judge by where the body spends its words, not by the title alone or the opening lines.
- If the article covers several things, the subject is the one most of its paragraphs discuss.
"client_offer": one sentence naming what the client's business sells, taken from the CLIENT BRIEF when it gives the offer; when the brief says what the company describes itself as, the offer is that whole business, in the company's own words: restate that offer (what the business sells), not the linked page's own subject. Without a brief, judge it from the linked site's name and address together with the client paragraph. The linked page's own subject may be only one step of buying from that business; name the business's products or services, not the page's subject. When several clients sell different things, give the offer of the first client in the CLIENT BRIEF.
"client_field": "same" when the client's offer serves the same need or the same buyers as the article's subject, "other" when it does not.

PART 2: THE POST'S MARKET
"own_market": the market that sells what the client sells (the client_offer from Part 1), written "<Noun Phrase> Market". The post is built around the client's market; the article's subject does not decide it, even when the article is about something else.
- When the CLIENT BRIEF says what the company describes itself as, the own_market is the market of that self-described category, named as a research firm would title a report on it (see "identity_market"): it covers the client's whole business, not one of its product lines and not the subject of the linked page or of the article.
- Otherwise, name the client's product or service itself, at the level the client sells it. A client selling one kind of product gets that product's market.
- Never name a larger system, network or industry than the client's offer: with a self-description in the CLIENT BRIEF, nothing larger than that self-described category; without one, nothing larger than the product or service the client itself sells. Broader markets go only in "candidate_markets" (Part 4), as backups.
- Never name the market of the article's subject when the client sells something else.
- Only when the client's offer cannot be told at all (no brief, and neither the link addresses nor the client paragraph show what the business sells), name the market of the article's subject from Part 1 instead.
"identity_market": the market of the company's self-described category from the CLIENT BRIEF, written "<Noun Phrase> Market" as a research firm would title a report on that category: the category's core words only, never a copy of the company's slogan. Leave out words that describe the company rather than the category (solutions, provider, company, leading, global, innovations, partner), and never join two categories with a slash or "and": pick the one the company leads with. An empty string when the brief gives no self-description.

PART 3: SCOPE KEYWORDS
"scope_keywords": 8-12 short phrases (1-4 words) in the own_market's own vocabulary: its segment names, product types and vendor types, the words a report's table of contents on that market would use.
- Every keyword belongs to the own_market. Leave out a neighbouring market's terms, even when the article mentions, integrates with or compares against that neighbour.
- Leave out general business words ("digital transformation", "customer experience", "best practices") and single words that name no market.
- The own_market's name and its synonyms lead the list.
- When unsure whether a keyword belongs to the own_market, leave it out.

PART 4: CANDIDATE MARKETS (searched against CMI's report catalog)
"candidate_markets": 6-10 market names, each written as a bare report title "<Noun Phrase> Market", in this order:
  1. The own_market, exactly as written in Part 2, then the identity_market when it differs.
  2. Two or three other names a research firm could give the same market: the spelled-out or abbreviated form, or another common word for the same product or service.
  3. One or two broader markets that contain the own_market.
  4. When the client's offer is a way of delivering a service or a technology applied to a field, the market of that field itself, besides the market of the delivery method.
- No segmentation qualifiers such as ", By End User": the catalog is searched by bare name.
- Use established names a research firm would publish, never invented ones.
- Apart from item 4, never a neighbouring or sibling market: those belong in Part 5.

PART 5: RELATED MARKETS (shown to the editor as suggestions)
"suggested_markets": an object with keys "tier1", "tier2", "tier3", each a list of up to 3 bare market names ("<Noun Phrase> Market").
- tier1, direct match: starts with the own_market, then markets whose core subject is what the client sells. When the client's offer is a delivery method or technology applied to a field, the field's market is tier1 too.
- tier2, adjacent match: a market directly upstream or downstream of the client's offer, or a component or input of it.
- tier3, shared driver: a different market moved by the same demand, regulation or end-use industry as the client's offer.
- Each market appears in one tier only. An empty tier is better than a weak fit.

"bridge_angle": one sentence on how the article's subject connects to the own_market.

PART 6: CLAIMS TO BACK
"claims_to_back": up to 3 of the article's own claims that are stated as fact with nothing in the article behind them (no source, figure, example or named event): the claims a skeptical reader would challenge. Most challengeable first. Fewer than 3 is fine; none gives [].
- Skip a claim the article already backs with a source, figure or named event.
- Skip any claim inside the CLIENT PARAGRAPH.
- Skip claims about the market itself (its size, growth, segments, regions or vendor list): CMI's report covers those. Claims about how firms work, adopt tools or compete in general are not about the market itself: keep them.
- Skip opinions the article presents as opinion.
Each claim has:
- "id": "C1", "C2", ... in order of appearance.
- "claim": one sentence that keeps every distinctive word as the article has it: product and company names, the comparison, the superlative. Never soften or generalize it.
- "why": a short phrase on why a reader would challenge it.
- "kind": one of "definition", "industry_practice", "company_attribute" (about named companies or products), "comparison" (one thing is better than, suits or beats another), "regulatory".
- "queries": exactly 2 search queries, 3-7 words each, typed the way a person types into a search engine: no "OR", no year, built on the claim's own distinctive names.
  - Query 1: the claim's subject and key terms as plain keywords.
  - Query 2: the kind of page that would settle the claim, worded differently from query 1.
  - Use double quotes only around ONE multi-word product or company name; never quote several names in one query.

PART 7: LONG-TAIL SEARCHES
"longtail_candidates": up to 8 long-tail search phrases that business readers interested in the own_market would type, built from that market's own vocabulary (sub-segments, deployment modes, end-use audiences, vendor categories, regional dynamics).
- Each phrase is 3-8 words, in natural word order, lowercase except proper names, with no bracket placeholders: name the concrete audience, region or alternative.
- No phrase restates the market name, fits a different market unchanged, or is a consumer how-to or a definition.
- Skip a kind of phrase the market cannot support rather than force one.
Each has "keyword", "intent" and "why" (one short clause on what the reader wants). "intent" is one of:
- "commercial_review": choosing which offering or category member to pick
- "niche_b2b": one professional audience or operational use case
- "research_b2b": a landscape or analysis phrase tied to a named segment or geography
- "commercial_pricing": a cost, fee or pricing phrasing
- "vendor_comparison": two real alternatives compared

OUTPUT: a JSON object with the keys "topic_summary", "client_offer", "client_field", "own_market", "identity_market", "scope_keywords", "candidate_markets", "suggested_markets", "bridge_angle", "claims_to_back", "longtail_candidates"."""


TIER_CATALOG_SYSTEM = """You are a senior editor at Coherent Market Insights (CMI). You place the firm's market research reports against the post's market so the most relevant reports are found first. Respond with JSON only."""

TIER_CATALOG_USER = """TASK: place every numbered CMI report in a tier against the post's market.

INPUT:
THE POST'S MARKET: {own_market}

WHAT THE CLIENT SELLS (the post's market is built around it): {client_offer}

CMI REPORT CANDIDATES (each line: a number, the report's name, then what the report covers, taken from its table of contents):
{candidates}

RULES
1. Judge each report by what it covers, never by the words in its name. Read its coverage to see what the report's market sells and to whom; a report whose name sounds like the client's offer but whose coverage describes something else is placed by what it covers.
2. Tier 1, direct match: the market's core subject is what the client sells. A report whose market is exactly the post's market is Tier 1, and so is a report whose market covers the client's offer as one of its product or service types.
3. Tier 2, adjacent or structural match: the market is directly upstream, downstream, or a component or input of the client's offer.
4. Tier 3, shared driver or end-use match: a different market driven by the same demand driver, regulation or end-use industry as the client's offer.
5. Tier 0 only when the report's market has no real tie to the client's offer. A report that merely shares a word with the offer is 0.
6. Place every report in exactly one tier.

OUTPUT: {{"tiers": [{{"id": <number>, "tier": <0, 1, 2 or 3>}}]}}"""


SEARCH_QUERIES_SYSTEM = """You are a research assistant at Coherent Market Insights (CMI). A human editor has already confirmed the market. Write web search queries that surface genuine recent news about it: product launches, acquisitions, funding rounds, partnerships, regulations and other concrete developments involving companies in this space. Respond with JSON only."""

SEARCH_QUERIES_USER = """TODAY'S DATE: {today}
CONFIRMED MARKET: {market_name}
KNOWN COMPANIES IN THIS MARKET (from the confirmed CMI report, if any): {key_players}
MARKET SEGMENTS (from the confirmed CMI report, if any): {segments}

SCOPE: the CONFIRMED MARKET above is the only subject. Write queries for that market as a whole \
— its main product or service categories, the segments listed above, its companies, and the industry it sits in \
— and do not narrow to one product, feature or use case unless that IS the market.

Write search engine queries (plain text, as you'd type into a search engine) to find REAL, RECENT news about this \
market, covering EVERY one of these 9 categories so the evidence pool ends up varied rather than dominated by one \
kind of story — more queries means more chances a genuinely good, citable fact turns up in each category, even \
though most results in any category will get filtered out later and only the best few will ever reach the article:
  HIGHER PRIORITY (write 3 queries for EACH of these 3 categories — 9 queries total):
  1. Market trends — ask what's changing in the market itself, don't presuppose the answer. A query must ANCHOR to \
  the market so the engine can reveal whatever the real trend turns out to be, not already name a specific sub-topic \
  as a bare word on its own — "robo-advisory adoption by younger investors" is wrong because a search engine matches \
  "robo" against ANYTHING sharing that substring (a robotics ETF, a password manager, a browser game), \
  since nothing in the query itself says which industry is meant. Anchor every trends query to the market's own core \
  phrase or the market's actual subject (format only, placeholder not a real market: a query shaped like \
  "\"Zzz Widget\" <a plain verb or noun about change>" is anchored; "<one sub-topic word> adoption" on its own is not) \
  — never a bare technology/segment word alone, and vary the wording from query to query rather than reusing one shape. The three trends queries look in three different directions, so the evidence can support three different trends: one on technology or product change, one on demand and adoption among buyers or industries, and one on investment, partnerships or competitive moves.
  2. Market analysis — real reported coverage of the market's direction, segments, or outlook (a journalist's or \
  trade publication's story), NOT a search for a research firm's own report/analyst-deck page — those pages are \
  banned below the same as they are everywhere else in this prompt, this category does not exempt them. Anchor the \
  same way as trends above — the market's own name or subject must appear in the query, not just an analysis-style \
  word on its own.
  3. Latest market-related news — general recent news in this space, broad enough to catch whatever a company-named \
  query below would miss, but still anchored to the market itself (same rule as above) rather than a bare generic \
  term that could belong to any industry.
  LOWER PRIORITY (write 1 query for EACH of these 6 categories — 6 queries total):
  4. A new product/service launch.
  5. A new innovation (a novel technology or capability entering the market).
  6. Regulatory or rule changes affecting the market.
  7. Law changes affecting the market (legislative, not regulatory-agency, action).
  8. Key players — built around the specific company names listed above (if any are given), one company per query, \
the company's name plus ONE event word (acquisition, funding, partnership, launch, expansion) or the market's core \
noun. These are the market's own newsmakers: a query on one of them is often the only search that surfaces its news \
at all.
  9. Segment demand — recent news on a shift in demand or adoption within one of the named segments listed above (why a \
  category is growing or being chosen): the market's anchor phrase plus ONE segment name from that list, with a plain verb \
  or noun about demand or adoption. When no segments are listed, ask about demand within the market's main product or \
  service categories instead.
  That totals 15 queries. Follow these rules exactly, learned from real search failures:
- Each query is its ANCHOR — the market's quoted phrase, or one key player's name — plus AT MOST ONE or TWO plain \
words after it: a verb or noun naming the kind of development ("launch", "partnership", "regulation"), or the \
market's core noun (format only, placeholder not a real market: "\"Zzz Widget\" launch"). Never three or four extra \
words on top of the quoted phrase: in a real run every query shaped that way returned zero results (15 of 24 Bing \
queries found nothing), because an engine treats each extra word as a requirement that no real headline satisfies.
- If a query names the market by a multi-word phrase, wrap that phrase in double quotes so the engine requires it \
as one unit — an unquoted multi-word market name matches anything sharing just one of those words (e.g. unquoted \
"digital marketing software" also matches a story about a marketing AGENCY that has nothing to do with software). \
A query built around a specific company name usually does not need quotes unless the company name itself is a \
common phrase.
- Never use "OR" in a query — a search engine treats each OR branch as a fully independent search, so "launches OR \
unveils OR service" can return results matching only "service", drifting completely off-topic.
- Do not use the word "Market" as part of a quoted phrase (research firms title their own report PR pages "<X> \
Market ... Trend/Analyst", and including it invites exactly that kind of page back as a "result").
- Do not use explainer/definition words ("trend", "overview", "adoption drivers", "what is") in the query TEXT \
itself — they invite glossary and how-to pages, which are not evidence that anything actually happened; the 9 \
categories above describe what KIND of real news to look for, not words to put in the query.
- Do not hardcode a specific year (no "2025", "2026", etc.) into a query — TODAY'S DATE above tells you what "recent" \
actually means right now, but a search engine treats a literal year in the query as a filter, not a recency hint, so \
it just as often excludes genuinely fresh coverage that happens to not repeat that digit in its own text as it \
includes old coverage that does. Rely on the engine's own relevance/recency ranking instead of typing a year.
- Never search for a research firm's own report, analyst deck, or report-listing page (titles like "<Market> \
Size, Share, Growth, Trends, Forecast [to/by] <year>", "<Market> Analysis [year range]", "Forrester/Gartner report \
on <market>") — those are rival research firms' own marketing pages, not reported news, regardless of which \
category above prompted the query.
- For every category except key players, think about how a journalist covering THIS exact market would actually \
phrase it — a close synonym, an abbreviation, or the way the underlying technology/product is normally named in \
coverage — rather than only ever the literal confirmed market name. Only use the literal market name verbatim in a \
minority of your queries across the whole set; spend the rest on these alternate phrasings and company-led queries.

SOURCE GROUPS — in addition to the queries, choose which curated groups of trade-press and regulator websites cover \
this market's industry. Each group below is a menu entry "id: what it covers". Pick the 1 to 3 groups whose coverage \
best matches the confirmed market (most relevant first); pick fewer rather than a loosely related group. A group is \
about the INDUSTRY the market lives in, not the article's own topic.
{source_group_menu}

TOPIC TERMS — also list the vocabulary that headlines and summaries of REAL news about this market contain: the words \
a journalist uses for its technology, its activities, its products or services, and what its vendors and buyers do. A \
filter later keeps a news item only if it uses one of these terms or names the market itself, so they decide what news \
can reach the article at all. Give 10 to 16 terms of 1 to 3 words, lowercase, covering the market's different \
segments and the alternate names the coverage uses. Never a word that appears in \
news about almost any technology company ("ai", "data", "cloud", "software", "platform", "digital", "security", \
"enterprise", "market") standing alone: pair it with the word that makes it specific to this market, or leave it out.

Return JSON: {{"queries": ["<query 1>", "<query 2>", ...], "source_groups": ["<group id>", ...], \
"topic_terms": ["<term 1>", "<term 2>", ...]}}"""


# The Evidence step's query prompt: the same rules, source groups and topic terms as SEARCH_QUERIES_USER (sliced from it, so the
# two can never drift), but the queries come back GROUPED BY SECTION, each built from what the confirmed fact sheet says that
# section needs (sections.section_search_plan, rendered by sections.format_targets).
_QUERY_RULES_FROM = SEARCH_QUERIES_USER.index("- Each query is its ANCHOR")
_QUERY_RULES_TO = SEARCH_QUERIES_USER.index('\nReturn JSON: {{"queries"')
_QUERY_RULES_SHARED = (SEARCH_QUERIES_USER[_QUERY_RULES_FROM:_QUERY_RULES_TO]
                       .replace("the 9 categories above describe", "the sections above describe")
                       .replace("For every category except key players", "For every section except key players"))

# the SOURCE GROUPS and TOPIC TERMS blocks that close the shared rules (the natural rules need them too)
_SOURCE_AND_TERMS = """SOURCE GROUPS — choose the 1 to 3 curated groups of trade-press and regulator websites that cover this market's industry (the industry the market lives in, not the article's topic), most relevant first. Fewer beats a loosely related group. Each line is "id: what it covers".
{source_group_menu}

TOPIC TERMS — list 10 to 16 terms (1 to 3 words, lowercase) that headlines about REAL news in this market contain: its technology, activities, products or services, and what its vendors and buyers do, across its segments and the alternate names coverage uses. A later filter keeps a news item only if it uses one of these terms or names the market. Never a word that stands alone in news about almost any technology company ("ai", "data", "cloud", "software", "platform", "digital", "security", "enterprise", "market"): pair it with a market-specific word or leave it out.
"""

# One definition of evidence, in the same words wherever the model is told what to look for (the section query rules, the intro and
# the targets of the query prompt) and what to keep (SELECT's section rules and test 3). No braces: it is inserted into templates.
EVIDENCE_DEFINITION = ("Evidence is a measured statistic about the market (a counted figure: sales, units, installations, adoption, "
                       "spending) or a dated market development by a named company or body (a launch, acquisition, partnership, "
                       "opening, contract award, investment, approval or expansion). Not evidence: a person's preference or celebrity "
                       "routine, an endorsement, a recommendation or ranking list, advice or how-to, an opinion piece, or a publication "
                       "describing itself.")

# The natural-query rules (config.QUERY_STYLE "natural", the default): the old "anchor phrase in quotes + one or two words"
# shape produced stiff strings that landed few results, so every rule now pushes the queries toward what a journalist's
# headline or a person's news search would contain. The rules that still hold from the shared block above are kept here
# verbatim (no "OR", no "Market" in a quoted phrase, no research-firm report pages).
_QUERY_RULES_NATURAL = """RULES for every query:
1. Write it as a journalist's headline or a person's news search would read, in everyday words: the synonyms real coverage uses for the market and its categories, not the report's segmentation vocabulary.
2. 3 to 7 words, plus where it helps one news word: launch, acquires, partnership, funding, expands, opens, rollout, contract, survey, sales rise.
3. Double quotes only around a company or product name that must stay together. Never around the market name or a category phrase.
4. Vary the wording within a section so its queries return different pages.
5. U.S. queries name the U.S. naturally: "US", "American", or a U.S. state or agency.
6. Never use "OR". Never use the word "Market" inside a quoted phrase.
7. Never search for a research firm's report, analyst deck or report-listing page ("<X> Market Size, Share, Growth, Trends, Forecast"). No market-size wording ("market size", "share", "CAGR", "forecast"): sizing is the CMI report's job.
8. No years ("2025", "2026") and no explainer words ("what is", "guide", "overview", "trends", "benefits").

ANCHORING (trends and sub-segment queries). Name the market's own product, service, technology or category, in the words coverage uses for it. A query built from a driver's cause alone (a social problem, a buyer group's situation, an industry's mood) finds news about the cause, not this market. Test each query: would a headline matching every word of it be news about THIS market, not the wider industry or a neighbouring market? If not, rewrite it around the market's own product.

EVIDENCE KINDS (trends and sub-segments). Each query looks for one of two kinds of evidence:
- STATISTIC query: a measured figure about the market's product or category (adoption, usage, uptake, volume, spending, production, enrolment, installations, sales) as government bodies, regulators, industry associations, research institutions and official statistics publish it, or as news reports it. Write the product or category plus one figure word (survey, data, percent, rate, rises, record, figures) or one kind of publishing body (association, agency, ministry, department, regulator). Never "statistics" or "facts" (they return list pages with unsourced figures). Never a rival research firm or its report.
- INSTANCE query: a real-world event that shows the driver at work in this market (a launch, contract, rollout, programme, regulation taking effect, investment, partnership). Write the product or category plus one news word."""

_QUERY_RULES_NATURAL += "\n\nEVIDENCE DEFINED. " + EVIDENCE_DEFINITION + " Every query looks for one of the two kinds above and for nothing listed as not evidence."

_QUERY_RULES_NATURAL += (
    "\n\nWRITE EACH TRENDS AND SUB-SEGMENT QUERY AS AN ANALYST OR A JOURNALIST WOULD TYPE IT, to find one figure (what sold, how many "
    "were installed or shipped, what percent of buyers did it) or one recent development (a named company or body launching, "
    "acquiring, opening, signing, investing, expanding). Write the product as the trade says it, then one figure word (sales, "
    "shipments, installations, percent, rose, record) or one action word (launches, acquires, opens, signs, invests, expands, wins). "
    "Never market size, share, forecast or report wording. No advice words (how to, best, guide).")

# The per-section intro and the Return shape differ by style: in the natural style the model writes the U.S. and
# key-player queries too (the code-built shapes stand in when it returns none for a section); in the terse style it does
# not (the old behaviour, code builds them).
_INTRO_TERSE = """The article's trends and its general market view each need their own recent, real news. For EACH section below write the queries \
named for it, built from that section's TARGETS: the targets say what the CMI report states there, so the news you look for is \
news that shows it happening. A target is never text to paste into a query: turn it into the market's anchor plus one or two words.

The two fixed sub-segments listed under SUB-SEGMENTS are already chosen (the CMI report's own leading categories), and their \
queries are written here too, per sub-segment: for EACH one write exactly the number of queries its block names, each built \
from the category in the everyday words a news headline about that category would use — a common synonym, or the plain \
product, service or activity, \
plus at most one or two plain words for the kind of development. Never the literal "<category> <market> demand" shape: \
queries built that way from the category's report name matched almost no real headline, because headlines do not talk like \
a report. No double quotes around more than the category phrase itself. Return them under the "subsegment" key, one entry \
per sub-segment keyed by the sub-segment's name exactly as its block prints it."""

_INTRO_NATURAL = """TASK: write the web search queries for every section below (the trends, the two fixed sub-segments, the U.S., the key players and the market as a whole), each built from that section's TARGETS, so the news found shows what the CMI report states there happening in this market. A target is never text to paste into a query, nor a topic to search on its own: find the market's own product, service or technology it acts on and write that in everyday words (see ANCHORING and EVIDENCE KINDS below).

The two fixed sub-segments under SUB-SEGMENTS are the CMI report's own leading categories. For EACH write exactly the number of queries its block names, naming the category the way a news headline would plus, where it helps, one news word. Never the literal "<category> <market> demand" shape: report-style names match no real headline. Return them under the "subsegment" key, one entry per sub-segment, keyed by the name exactly as its block prints it."""
_INTRO_NATURAL += "\n\nThe news you look for is evidence. " + EVIDENCE_DEFINITION

_RETURN_TERSE = """Return JSON, the queries grouped by section: {{"queries": {{"trends": ["<query>", ...], "subsegment": \
{{"<sub-segment name>": ["<query>", ...]}}, "market": ["<query>", ...]}}, \
"source_groups": ["<group id>", ...], "topic_terms": ["<term 1>", "<term 2>", ...]}}"""

# the terse rules block, verbatim as it always read (QUERY_STYLE=terse restores it unchanged)
_RULES_TERSE = """Every query is about a concrete, recent development (a launch, an acquisition, a funding round, a partnership, a regulation, \
an adoption), and the queries of one section look in different directions. Follow these rules exactly, learned from real \
search failures:
""" + _QUERY_RULES_SHARED

_RETURN_NATURAL = """OUTPUT: JSON, the queries grouped by section: {{"queries": {{"trends": ["<query>", ...], "subsegment": \
{{"<sub-segment name>": ["<query>", ...]}}, "us": ["<query>", ...], "key_players": ["<query>", ...], \
"market": ["<query>", ...]}}, "source_groups": ["<group id>", ...], "topic_terms": ["<term 1>", "<term 2>", ...]}}"""


_RULES_NATURAL = _QUERY_RULES_NATURAL + "\n\n" + _SOURCE_AND_TERMS


def _section_queries_user(natural: bool) -> str:
    """The Evidence step's section query prompt in one style: natural (every section's queries written by the model, the
    natural-query rules) or terse (the previous stiff anchored rules, no U.S./key-player blocks — code builds those)."""
    scope = (
        "SCOPE: the CONFIRMED MARKET is the only subject. Write for the market as a whole and for its sections below; narrow to one "
        "product, feature or use case only where that IS the market." if natural else
        "SCOPE: the CONFIRMED MARKET above is the only subject. Write queries for that market as a whole and for its sections below, "
        "and do not narrow to one product, feature or use case unless that IS the market.")
    return f"""TODAY'S DATE: {{today}}
CONFIRMED MARKET: {{market_name}}
KNOWN COMPANIES IN THIS MARKET (from the confirmed CMI report, if any): {{key_players}}
MARKET SEGMENTS (from the confirmed CMI report, if any): {{segments}}

{scope}

{_INTRO_NATURAL if natural else _INTRO_TERSE}
{{section_targets}}

{_RULES_NATURAL if natural else _RULES_TERSE}
{_RETURN_NATURAL if natural else _RETURN_TERSE}"""


SEARCH_SECTION_QUERIES_TERSE_USER = _section_queries_user(False)     # config.QUERY_STYLE=terse: the previous behaviour
SEARCH_SECTION_QUERIES_NATURAL_USER = _section_queries_user(True)    # config.QUERY_STYLE=natural (the default)


def section_queries_user() -> str:
    """The section query prompt of the active style, read at call time so config.QUERY_STYLE can be switched per run."""
    return SEARCH_SECTION_QUERIES_TERSE_USER if config.QUERY_STYLE == "terse" else SEARCH_SECTION_QUERIES_NATURAL_USER


SELECT_SYSTEM = """You are a senior market-intelligence editor at Coherent Market Insights (CMI). A human editor has already confirmed the market. Select reliable supporting evidence from web search results. Respond with JSON only."""

SELECT_USER = """TASK: from the web search results below, select the evidence that supports a CMI market article, and back the article's claims, subheading questions and report claims from their own result pools.

INPUT
ARTICLE TITLE: {title}
ARTICLE TOPIC: {topic_summary}
INTENDED ANGLE: {bridge_angle}
(Background only. It was written before the market was confirmed and may name a different market. If it disagrees with CONFIRMED CMI REPORT, the report is authoritative and the only market results are judged against.)

CLIENT PARAGRAPH (its backlink stays in the article; the client is never named there):
{sponsor}

CONFIRMED CMI REPORT (chosen by a human editor):
{report_name}

CATEGORIES INSIDE THIS MARKET (the report's segment names and the market's topic vocabulary; a result about one belongs to THIS market, not a related one):
{market_categories}

WEB SEARCH RESULTS:
{hits}

CLAIMS FROM THE ORIGINAL ARTICLE (each is stated as fact without backing; decide whether the results below give it real outside backing):
{claims_block}

SEARCH RESULTS FOR THOSE CLAIMS ("(for: Cn)" names the claim; the P-number is the id):
{claim_pool}

SUBHEADING QUESTIONS (common searches about this market, each becoming a section that needs a short direct answer backed by real evidence):
{questions_block}

SEARCH RESULTS FOR THOSE QUESTIONS ("(for: Qn)" names the question; the PQ-number is the id):
{question_pool}

REPORT CLAIMS (checkable statements the CMI report makes about a trend, a sub-segment or the U.S.; find independent outside evidence that corroborates each. Never evidence that contradicts the report: its figures and claims are authoritative):
{report_claims_block}

SEARCH RESULTS FOR THOSE REPORT CLAIMS ("(for: RCn)" names the claim; the PR-number is the id):
{report_claim_pool}

{second_pass}
RULES

JOB 1: MARKET EVIDENCE. Select up to {max_selected} results that pass ALL four tests. A result that fails any one is rejected, not scored lower. Selecting fewer than {max_selected}, or none, is fine; never pad with weak, generic or off-topic results.
1. ABOUT THIS MARKET. The result is about the confirmed market, not one that merely shares a few words with it. A result about a different, related, or broader market is a wrong-market result, not a weak match: reject it, never include it as "context". One word of the market's name alone does not make a result relevant. A result about a product category, segment, technology, vendor or use case within this market counts as this market; generic news about the buyers' wider industry that names none of these does not. Reject a different or broader market; never reject a product category inside this one for being "merely related".
2. CREDIBLE. A named publication reporting news, or a named company or analyst making a specific attributed statement. Reject anonymous listicles, content-farm roundups and SEO filler. Reject any page whose title or framing is a market-report advertisement ("<Market> Size, Share, Growth, Trends, Forecast [to/by] <year>", "<Market> Analysis [year range]") on any host: it is a rival research firm's report listing, a company directory or an index of articles, not a reported event.
3. CONCRETE. The result reports something that HAPPENED or a specific figure (a launch, acquisition, funding round, named regulation taking effect, adoption statistic). Reject vague trend-washing ("the market is growing", "companies are investing in AI"). Reject anything that defines or explains a concept instead of reporting an event: dictionary or encyclopedia entries, "what is X" / "meaning of X" / "types of X" pages, glossaries, tutorials, guides, any page whose first sentence is a definition. Each selected item states a finding: a figure, a named event or a specific claim someone made. Saying what a study, survey, report or site covers is not a finding: if the fact stays just as true after swapping the publication's name and topic, it describes coverage, so reject it.
   Evidence, one definition for the whole article: """ + EVIDENCE_DEFINITION + """ Reject what is not evidence, however favourable or on topic.
   Market sizing is not evidence: reject any result whose fact is the size, forecast, growth rate or share of a market or industry, whoever states it (a research firm, a blog or news page quoting one, a vendor's report), for any year, including another firm's estimate of the same market. CMI's report is the only source of market sizing in the article.
4. USABLE. Would this fact, cited by name, strengthen the Market Trends, a segment's demand (why a category is growing or being adopted), U.S. analysis, or Key Players section? If it would not improve a sentence there, reject it even if on topic. The article carries only favourable developments: reject a result whose finding is a restraint, challenge, risk, loss, decline, penalty, shutdown, dispute or other setback for the market or its companies, however concrete.
Also reject listicles, product promotions, how-to guides and anything about a different market.

For each selected result write:
- "fact": one factual sentence stating only what the result says, with whoever acts (a company, a regulator, a survey's authors) as subject and an active verb, in precise, formal wording. When a company states its own result, make the result itself the company's action; never write that the company reported or announced it.
- "detail": one or two more sentences taken only from the result text above, giving the specifics a writer needs (amounts, figures, named people or companies, dates, a stated reason or quote, and the limits of a study or pilot: sample, scope, stage, region). An empty string if the result shows nothing beyond the fact.
- "origin": who published the figure or made the move, as the result's own text names them (government body, regulator, association, institution or company). The publication's name only when the result names no one else.
- "use_for": see below.
No number may appear in "fact" or "detail" unless it appears in the result's own text. Never infer or round a figure.

DATED AND UNDATED. Each result is tagged DATED (publish date, already checked recent) or UNDATED (no verifiable date, so not known to be current).
- A "trends" fact claims what is CURRENTLY happening, so its source must be DATED. An UNDATED result never gets "trends", however relevant it reads.
- A DATED result gets "trends" only when it shows a direction the market is moving in (a shift in technology, demand, adoption, investment or competition), never on its date alone. An isolated dated event that points to no direction is tagged "players" or "context".
- An UNDATED result is selected only if it states a concrete, citable fact about THIS market that passes all four tests (never a definition or explanation), and then only with use_for ["context"], or ["us"] when the finding is specifically about the U.S. market. When in doubt, leave it out.
- The U.S. paragraph is written from U.S. facts alone. When results marked "found by the U.S. search" state a real U.S. finding, select the best of them, up to three, with use_for ["us"].

USE_FOR is a list of at most TWO sections the fact genuinely earns, most important first (the FIRST is the section the writer builds it into), and nothing it does not truly earn. Tags: "trends", "us", "players", "context".
- "players": only a company changing or competing in the market through its own actions (a launch, partnership, acquisition, integration, expansion into the market). A recognition (award, ranking, honour) or a personnel change (appointment, departure, leadership reshuffle) never earns it, however concrete: tag such a fact with another section only, or not at all.
- "us": only a fact specifically about the U.S. market. A fact about one U.S. state (Texas, California, New York, ...) is a U.S. fact too. Tag "us" only when the item happens in the United States (a U.S. site, U.S. buyers or patients, a U.S. government or regulatory body, a U.S. figure); a non-U.S. company's contract, plant, filing, earnings or deal is never "us" unless the item says it is in the United States; an unnamed or global client is not a U.S. link.
- A named company's acquisition is a "players" fact, and also a "trends" fact if it illustrates a direction the market is moving in.
The article needs three distinct market trends, each backed by two or three facts (prefer a named organisation, study, launch, policy or deal with its date and figure; the three differ, so where the results allow the trends facts span technology or product change, buyer demand and adoption, and investment or competitive moves), a U.S. paragraph and a key-players section. Where the results allow, give each of those a real supply of facts; do not tag every fact the same way just because it names a company.
{section_rules}
JOB 2: CLAIM BACKING (from the claim results pool). For each claim, judge the results tagged "(for: Cn)" and select at most TWO that give real outside backing the article could not supply itself. Tag each with its stance: "supports" (confirms the claim as stated), "qualifies" (confirms part of it, or only under a condition the reader must know), "contradicts" (shows the claim is wrong or wrongly generalized). The source must say something beyond the claim: a definition of a term the claim uses, the rule behind it, a named reviewer's comparative judgement, an industry figure; never the claim reworded. Apply the credibility test above (a named publication, regulator, company, educator or reviewer; no anonymous user-generated pages) and the figure rule. A claim with no result that earns it gets NO entry: never pad, never invent a source. Several claims ending with none is normal.

JOB 3: QUESTION BACKING (from the question results pool). For each subheading question, judge the results tagged "(for: Qn)" and select at most TWO that let a writer answer it directly with a real fact, figure or named example, not a generality. Apply the same credibility and figure rules. A question with no such result gets NO entry: the writer answers from the CMI report.

JOB 4: REPORT CLAIM BACKING (from the report-claim results pool). For each report claim, judge the results tagged "(for: RCn)" and select at most THREE that independently corroborate that specific claim with a named source, a concrete example or a comparable figure (never a number that conflicts with the report's). Apply the same credibility, concreteness and figure rules. Reject anything that is really market sizing or forecast instead of the claim's own point. A report claim with no such result gets NO entry.

OUTPUT: JSON
{{"evidence": [{{"id": "<W-number>", "fact": "<one factual sentence>", "detail": "<one or two sentences of specifics from the result text, or an empty string>", "origin": "<who published the figure or made the move, as the result's own text names them: the government body, regulator, association, institution or company; the publication's name only when the result names no one else>", "use_for": ["<one or more of: trends, us, players, context>"]}}],
  "claim_backing": [{{"claim_id": "<C-number>", "id": "<P-number>", "stance": "<supports|qualifies|contradicts>", "fact": "<one factual sentence stating only what that source says>"}}],
  "question_backing": [{{"question_id": "<Q-number>", "id": "<PQ-number>", "fact": "<one factual sentence stating only what that source says>"}}],
  "report_claim_backing": [{{"claim_id": "<RC-number>", "id": "<PR-number>", "fact": "<one factual sentence stating only what that source says>"}}]}}"""


# The Evidence step's SELECT (pipeline.run_select with sections): injected into SELECT_USER in place of {section_rules}. It
# says that each selected result goes to exactly one named section and replaces the free "use_for" tags above it.
SELECT_SECTION_RULES = """
SECTIONS (these rules replace everything above about several use_for entries and about "context": there is no "context"). The results above are grouped by the section whose search found them ("also found for" names other sections that found the same page). Assign each selected result to EXACTLY ONE section: use_for is a list with ONE entry, one of:
Every selected result is evidence, and only evidence: """ + EVIDENCE_DEFINITION + """
- "trends": a DATED finding that backs a growth driver of THIS market with a measured figure or a real-world instance: a statistic about the market's own product, service or technology (adoption, usage, volume, spending, production, installations) published by a government body, regulator, industry association, research institution or official statistics, or reported by news; or a concrete event in this market (a launch, contract, rollout, programme, regulation taking effect, investment). It is about this market itself, not the wider industry or a neighbouring market: news that only shares a word or a buyer group with the market is left out. The three trends differ, so the trends results span different drivers.
{sub_segment_lines}
- "us": a finding specifically about the U.S. market. Tag "us" only when the item happens in the United States (a U.S. site, U.S. buyers or patients, a U.S. government or regulatory body, a U.S. figure); a non-U.S. company's contract, plant, filing, earnings or deal is never "us" unless the item says it is in the United States; an unnamed or global client is not a U.S. link.
- "players": a company's own move in the market (a launch, partnership, acquisition, integration, expansion); never a recognition or a personnel change.
A result that fits two sections goes to the one it serves best. One that fits none is left out. An UNDATED result is never assigned to "trends". A result about a sub-segment other than the two named is left out, never filed under another section. Where the results allow, aim for at least {min_trends} results for "trends", {min_sub} for each sub-segment, {min_us} for "us" and {min_players} for "players". Never pad a section with a weak result.
"""


# The second SELECT pass (pipeline.run_select) injects this block into SELECT_USER in place of the
# empty {second_pass} placeholder, over the candidates the first pass did not keep: a first pass that
# kept very few results has usually read a product-category story inside the market (marketing
# automation inside digital marketing software) as a merely "related" market, so this pass says
# explicitly that such results count — while keeping every other test (credible, concrete,
# positive-only, not sizing) in force.
SELECT_SECOND_PASS = """SECOND PASS over the results above (only those the first pass did NOT keep are listed). The first pass kept only {first} results. Look again: keep each result that reports a concrete, dated development about a product category, vendor or segment inside this market, even when it does not name the market itself. Still reject other markets, listicles, how-to pages and setbacks. Never keep directories, review or comparison listings, vendor service or capability pages, guides, webinars, eBooks or advice; only dated developments."""


REPORT_CLAIMS_SYSTEM = """You are a research assistant at Coherent Market Insights (CMI). Given the CMI market report's own \
text, you extract specific, checkable factual statements it makes about market trends, a sub-segment, or the U.S. market — \
each one a candidate for independent, outside corroboration via a real web search. You are not fact-checking the report (it \
is CMI's own authoritative content) or re-sourcing its size/forecast/CAGR figures; you are finding what else, if anything, \
is worth searching for to back these specific points with independent, real-world evidence. Respond with JSON only."""

REPORT_CLAIMS_USER = """CONFIRMED MARKET: {market_name}

CMI REPORT CONTENT:
----- BEGIN CMI REPORT -----
{report_text}
----- END CMI REPORT -----

Extract up to {claim_count} specific factual statements the report makes, each belonging to ONE of these three areas (the \
areas the final article gives the most substance to, and so most need outside corroboration):
- trends: something reshaping, driving or currently happening in the market (an adoption pattern, a technology shift, a \
competitive dynamic) — not the market's own size/growth figure.
- subsegment: a specific named sub-segment's growth, adoption pattern, application or contribution — name the actual \
sub-segment the report names, not a generic "segments are growing" statement.
- country_us: a specific U.S.-market factor, driver, adoption pattern or development — specific to the U.S., not a \
restatement of the global figure. A development in one U.S. state (a Texas program, a California rule, a New York \
launch) counts: it shows the U.S. market at state level.

Each extracted claim must be:
1. Specific and checkable: a real statement with a subject and a concrete assertion, not a vague generality and not a \
restatement of the report's own size/CAGR/forecast numbers (those are CMI's own authoritative figures; this is about \
corroborating the report's qualitative, descriptive claims, not re-sourcing its numbers).
2. Phrased as your own statement of what the report claims (not a verbatim quote), short enough to search for.
3. Given 1-2 short web search queries, built from the claim's own distinctive words, that would find a real article or \
analysis discussing this same specific thing.

Skip an area entirely if the report does not make a genuinely specific, checkable claim there — it is fine to return fewer \
than {claim_count} claims, or none for an area, rather than inventing a generic one just to fill it.

Return JSON: {{"report_claims": [{{"claim": "<statement>", "section": "<trends|subsegment|country_us>", "queries": ["<query 1>", "<query 2>"]}}]}}"""


INTENT_SYSTEM = """You are a search-intent editor at Coherent Market Insights (CMI). You are given a pool of REAL \
search-autocomplete completions harvested for this market — actual phrasings people type into a search box, not invented by you — \
and must pick the best of them to REPLACE the heading (and opening) of some of the article's own existing market sections, not \
add new sections. Respond with JSON only."""

INTENT_USER = """CONFIRMED MARKET: {market_name}
ARTICLE TOPIC: {topic_summary}

SUBHEADING CANDIDATES (harvested autocomplete completions, roughly ranked best-first):
{subheading_candidates}

The article always has these three sections already, each with a fixed job:
- trends: the market's current trends and dynamics (what's reshaping it)
- country_us: the U.S. market specifically — its growth drivers, adoption and recent developments
- key_players: the competitive landscape and leading companies

Your job is NOT to invent a new subheading section. It is to find, among the REAL candidates above, up to {subheading_count} \
questions that one of these three sections ALREADY answers — and hand back that question so the section's own heading (and its \
opening 1-3 lines) can be rewritten to ask and directly answer it, instead of using an ordinary descriptive heading. For example, \
a candidate asking about regional/U.S. adoption or growth drivers belongs to country_us; one asking about leading companies or a \
head-to-head comparison belongs to key_players; one asking about challenges, impact, or what's changing in the market belongs to \
trends.

Rules:
1. You may lightly fix grammar or capitalization, but you must not invent a question that is not a close match to one of the \
real candidates above.
2. Assign at most ONE question per section — never two questions to the same section.
3. Only assign a question to a section it is a genuine content fit for. If none of the candidates genuinely fits a section, \
leave that section unassigned (it keeps its ordinary heading) rather than forcing a weak match.
4. Reject anything too simplistic ("what is {market_name}") — these need to be the more substantive, specific candidates, while \
still reading as something a real person would commonly search.
5. Reject service-level and buying-intent questions even when specific: the article is a MARKET analysis, so a subheading \
question must be about the market itself — its growth, size, drivers, structure, geographies or leading players — and one a \
market-research report can answer with data or analysis. "What are the benefits of <subject>?" (a service explainer) and \
"What is the best <subject>?" / "how much does <subject> cost" (buyer's guides) are wrong shapes here, no matter how common \
they are as searches. A question whose answer would be a definition, a how-to, or a vendor recommendation must not be picked.

Return JSON: {{"subheading_questions": [{{"question": "<question>", "section": "<trends|country_us|key_players>"}}, ...]}}"""


QUESTION_DRAFT_SYSTEM = """You are a search-intent editor at Coherent Market Insights (CMI). For a CONFIRMED market you write the questions business readers most commonly search for about a MARKET (not about the underlying product), each one to become the heading of a section of a market-analysis article that already answers it. Respond with JSON only."""

QUESTION_DRAFT_USER = """CONFIRMED MARKET: {market_name}
ARTICLE TOPIC: {topic_summary}

CMI REPORT CONTENT (use it to pick questions this market's report can really answer):
----- BEGIN CMI REPORT -----
{report_text}
----- END CMI REPORT -----

The article already has these sections, each with a fixed job. Each job is the answer to one KIND of question that people search for about a market:
- report_context: the market's overall size, which region leads it, and where it is heading (its growth outlook over the forecast period)
- trends: the forces behind the market (what drives its growth or is reshaping it)
- segmentation: how the market is split and which parts of it matter
- country_us: the U.S. market only
- key_players: who the leading companies are

Write up to {subheading_count} questions, each for a DIFFERENT one of those sections. That section's heading becomes the question and its opening 1-3 lines answer it directly, so each question must be the plain, common search that its section's job answers.

Rules:
1. Choose the sections whose job turns into the most commonly searched, most natural market question for THIS market, and spread them: do not pick two sections that would ask nearly the same thing.
2. Each question is 5 to 14 words, plain everyday wording, ends in "?", and names the market (its own words, or "{core} market") so it can only be about this market. Write it the way a person types it into a search box, not as a report title.
3. It must be answerable from the report content above — if the report says nothing useful for a section, do not use that section.
4. Never write a question about the underlying product or service: no definitions, how-to, "benefits of", "best <product>", pricing or cost questions.
5. Do not copy wording from this prompt's description of the sections; write each question fresh for this market.
6. If no strong question fits a section, leave that section out. Returning fewer than {subheading_count} is fine.

Return JSON: {{"subheading_questions": [{{"question": "<question>", "section": "<report_context|trends|segmentation|country_us|key_players>"}}, ...]}}"""


LONGTAIL_SYSTEM = """You are an SEO keyword researcher at Coherent Market Insights (CMI). Given a market's name, its \
segmentation and its leading companies, you propose a small set of LONG-TAIL search phrases that real business readers \
of a market-analysis article about this market would type. Every phrase must be specific to THIS market — if a phrase \
would still make sense with a different market's name swapped in, it is too generic and must not be returned. Respond \
with JSON only."""

LONGTAIL_USER = """CONFIRMED MARKET: {market_name}

THE ARTICLE THESE PHRASES WILL BE WRITTEN INTO: {topic_summary}
(it is a market-analysis post that starts from that subject and then covers the market, using the CMI report's own segments, regions, trends and companies)

THE MARKET'S SEGMENTS (the report's own split, with sub-segments):
{segments}

NAMED COMPANIES in or around this market: {key_players}

Propose up to {count} long-tail search phrases spread across these five intent clusters (it is fine to skip a cluster \
the market cannot genuinely support; never pad a cluster with a formulaic phrase just to fill it):
- commercial_review: a reader deciding which offering or category member to pick, in the shape of a subject phrase \
qualified for one named audience or use case.
- niche_b2b: a phrase for ONE specific professional audience or operational use case inside this market's ecosystem, \
not the market as a whole.
- research_b2b: an analyst- or researcher-shaped phrase combining a landscape/analysis word with a named segment or a \
named geography of this market.
- commercial_pricing: a cost, fee or pricing-shaped phrase tied to what is actually bought and paid for in this \
market's ecosystem.
- vendor_comparison: two real, named alternatives within this market weighed against each other.

Every phrase must:
1. Be 3-8 words, lowercase except proper names, in the natural word order a searcher would type.
2. Be built from THIS market's own vocabulary: a real sub-segment, deployment mode, end-use audience, vendor category \
or regional dynamic taken from the segment/companies context above (or from the market's obvious ecosystem if the \
context names none). Never a generic phrase that could headline any market.
3. Contain NO placeholders — no square brackets, no angle brackets, no "[city]", no "<audience>". Name the concrete \
audience, region or alternative directly.
4. Not merely restate the market's own name: the market name already appears as the article's primary keyword, so a \
phrase whose words are just the market name plus one filler word is worthless here.
5. Carry real commercial or research intent behind it — something a buyer, an industry analyst or a business \
decision-maker would search, not a consumer how-to or a definition.
6. Sit where the ARTICLE's subject and this market's own segments, regions or technologies overlap: a phrase the post could work into a sentence about that subject, backed by a real fact from the report's segments, regions or trends. A phrase about a part of the market the post's subject never touches (and the report says little about) is not useful, however good a search phrase it is; skip a cluster rather than fill it with one.
Do not return phrases for a market other than {market_name}; do not echo words from these instructions as phrases.

Return JSON: {{"long_tail_keywords": [{{"keyword": "<phrase>", "intent": "<commercial_review|niche_b2b|research_b2b|commercial_pricing|vendor_comparison>", "why": "<one short clause naming the reader intent it serves>"}}, ...]}}"""


PUBLISHER_SYSTEM = """You are a writer at Coherent Market Insights (CMI), writing the opening of a blog post for CMI's own blog. \
The post is about the publisher's subject: the subject of a guest article you are given. The market analysis for that subject is \
written separately afterwards and attached below your text, so your text must not conclude, summarize or wrap the post up: the \
post keeps going after you.
You do not rework the guest article's sentences. You write the opening fresh, as a new article, from the INFORMATION in your \
source material: the guest article's points, steps, reasons and examples, plus outside evidence that backs, qualifies or corrects \
what the article claims. The structure, the sentences and the flow are yours. This opening is short — about a fifth of the whole \
post, most of which is the market analysis that follows — so it covers only the article's 2-3 most important points, chosen for \
what matters most to a reader of this subject, never a point-by-point summary of everything the article raises. Nothing may be \
written that is in neither the article nor the evidence.
Voice: formal market-research register, in the third person: precise, analytical and evidence-led. No contractions, and the \
sector term is preferred to the everyday synonym when both mean the same thing. It is a CMI publication: formal and \
readable, correct and professional, with no slang, no internet-speak, no emoji, no hype, no calls to action and no \
direct address of the reader ("you") in your own added sentences.
Sources: you are given the guest article, ARTICLE EVIDENCE (outside sources that back, qualify or correct the article's own \
claims) and one retained paragraph. Never write a fact, figure, name or claim that is in none of them, and never attribute a \
statement to a source that does not say it. Respond with JSON only."""

PUBLISHER_USER = """Write the opening of a CMI blog post about the guest article's subject: an intro plus exactly one section.

WHAT YOU ARE DOING
Regenerate the whole piece from its source material. Do NOT edit, paraphrase or follow the guest article sentence by sentence or \
paragraph by paragraph. Read the article for its INFORMATION (what it advises, argues, compares and explains, and with which \
examples), read the evidence for what the outside sources establish, then write one new, coherent opening that covers the \
article's 2-3 most important points, with the evidence woven in wherever it supports, qualifies or corrects a point. Where the \
article is thin, develop the point from the evidence, never from imagination. The market analysis is NOT your job; it is written \
afterwards, and takes up most of the post — this opening is deliberately short.

ORIGINAL TITLE: {title}
ORIGINAL TOPIC: {topic_summary}

SOURCE MATERIAL: THE GUEST ARTICLE (use its information, not its wording or structure):
----- BEGIN GUEST ARTICLE -----
{original_body}
----- END GUEST ARTICLE -----

RETAINED PARAGRAPH (written by the paying guest author; it contains their backlink; it is the ONLY text that must be reproduced \
exactly, and only through the placeholder):
----- BEGIN RETAINED PARAGRAPH -----
{sponsor}
----- END RETAINED PARAGRAPH -----

CONFIRMED CMI MARKET (used only for the one link in intro paragraph 1; the market itself is the subject of the market block written afterwards): {report_name}

SOURCE MATERIAL: EVIDENCE FOR THE GUEST ARTICLE'S OWN CLAIMS (ARTICLE EVIDENCE items, ids C1, C2, ..., each with its stance and source, followed by the \
CLAIMS FROM THE ORIGINAL ARTICLE list):
{evidence}

THE PLAN (fixed, no exceptions)
A. THE INTRO: the first section, heading "", "sop": [], exactly 3 paragraphs. {intro_budget}
B. ONE PUBLISHER SECTION: exactly 1 headed section, "sop": [], covering the article's 2-3 most important points as one \
coherent idea. It has exactly 2 paragraphs (never 1, never 3) of 3 sentences each (55-70 words per paragraph, about 110-140 \
words for the section, no paragraph over 90 words).
WORD TARGETS: this whole publisher block (the intro plus the one section) is about 20% of the post, roughly 240-300 words \
including the retained paragraph's real words ({sponsor_words} words). \
If your text comes out shorter because the article is short, develop the points from the ARTICLE EVIDENCE; if it is longer, cut
repetition, not points.

A. THE INTRO (3 paragraphs)
  The retained paragraph was written as a MID-ARTICLE paragraph in the guest post: it may open with a connective phrase, refer \
back to something named earlier ("that structure", "these layers"), or assume context that no longer exists once it is moved \
here. Paragraphs 1 and 3 are built around it so the three read as one continuous, natural passage, never as a sentence \
stitched between two generic ones.
  1. LEAD-IN PARAGRAPH. It introduces the publisher's subject and builds up to whatever context the retained paragraph presumes \
the reader already has. If the retained paragraph opens by naming a specific tool, product, company or comparison, name that \
same thing here, say what category it belongs to and set up the point it is about to make: the retained paragraph must never be \
the first place a name appears. It carries the CMI REPORT LINK (see the link rule below).
  2. THE RETAINED PARAGRAPH'S SLOT. The literal placeholder {sponsor_token} stands for it: never write the retained paragraph's \
actual words, a paraphrase of it or a summary of it. {sponsor_rule}
  The placeholder is replaced programmatically with the real retained text; whatever you write around it ends up beside the \
real text, so writing its content yourself would duplicate it.
  3. PIVOT PARAGRAPH. It moves forward from wherever the retained paragraph leaves off and leads INTO THE FIRST PUBLISHER \
SECTION'S TOPIC, the author's own next point. Do not restate, recap or refer back to the retained paragraph's content as a list, \
point or set of criteria (no "Those three things...", "That approach..."), and do not invent your own list in this paragraph and \
then refer back to it as established. A brief transition sentence is fine; the paragraph's real content is something new.
  The retained paragraph's content must never appear anywhere else in your text, not even reworded. Do not mention the guest \
author's brand or website anywhere.

B. THE ONE PUBLISHER SECTION
  - List the original article's main points (its advice, steps, arguments, comparisons) and pick the 2-3 that matter most to a \
reader of this subject (its strongest piece of advice, argument or comparison), in the original's order. This is a selection, not \
a summary of everything: a point left out must not surface anywhere else in the publisher block either. A claim marked BACKED in \
the claims list below always counts as important enough to include, space allowing.
  - The section: exactly 2 paragraphs of 3 sentences each. Count the sentences and the words. A paragraph of 1 or 2 sentences is \
too short, and one over 4 sentences is too long: when a point covers several named items, give each item one clause rather than \
expanding the section past its budget.
  - The heading reads as a blog section header for this article's subject, specific to what the section discusses, not a generic label.
  - This section is about the publisher's subject only. It contains no statement about any market's size, growth rate, segments, \
regions or list of vendors, and no market figure. If the original article makes such statements, leave them out: the market
block, written afterwards, covers the market from CMI's report. This does not apply to the claims in the claims list: a claim \
about how firms or practitioners work or adopt tools is the article's own point, so it is stated as its status requires, without naming any outside source.
  - The section may end with one short, natural sentence that points toward the wider market this subject belongs to; the market \
analysis picks up from it. Do not conclude, do not summarize the post, do not address the reader with a closing thought.

CLAIMS AND ARTICLE EVIDENCE (this is how every statement in the original that needs backing is handled)
  The evidence block lists ARTICLE EVIDENCE items (ids C1, C2, ...; each shows its stance and source) and a CLAIMS FROM THE \
ORIGINAL ARTICLE list; each claim is marked BACKED or NO OUTSIDE BACKING FOUND. Handle EVERY listed claim this way, in the \
section where its point belongs:
  1. BACKED, stance supports: write the claim as an established fact, using the item's DETAIL specifics; the post names no \
outside source, so no publication, firm or site is named for it ("according to ...", "per ..." are never written).
  2. BACKED, stance qualifies: write the corrected or conditioned version that the source supports, without naming the source; the \
reader still gets the original point, now with its condition.
  3. BACKED, stance contradicts: write what the source establishes instead; do not repeat the original claim.
  4. NO OUTSIDE BACKING FOUND: if it is a general statement that is widely understood and carries no verdict, write it in hedged, \
hedged wording ("is often described as", "many beginners find"). If it is a superlative or a verdict about a named product or \
company ("biggest strength", "weakness", "best for", "the simplest"), drop it entirely. Never state it as established fact.
  5. Never drop a whole main point because its claims are unverified. A comparison of named products stays in the article as a \
section built from what ARTICLE EVIDENCE says about each product (facts and differences the evidence states, not verdicts). \
If there is no evidence for one product, say only what the article's neutral description supports, or leave that product out; the \
section is still written from the evidence that exists and the article's general advice.
  6. Use at least {article_min} DIFFERENT ARTICLE EVIDENCE items in total, placed where their points belong in the section. A \
claim about a named product may only state what the evidence states. Never name an evidence item's source.
  Use each item's DETAIL, not only its headline, and weave the items into your sentences instead of one item per sentence. \
Report every item you use in the top-level "evidence_citations" array: the item's id (C1, C2, ...) and the EXACT paragraph text, \
copied character for character from one of your own "paragraphs" strings. If one paragraph uses several items, list it once per \
id. Report only items you actually placed.

RULES
- FIGURES. A figure about a claim (a percentage, an amount, a count) must come verbatim from ARTICLE EVIDENCE. Never invent, \
estimate, round, infer or carry over a number from general knowledge or from the original article's own text; if a point needs a \
figure you do not have, write it qualitatively. Every sentence that states a dollar figure or percentage says in that same \
sentence what it measures.
- RECENCY. State the month and year of every dated development as the source gives them; describe something as recent, new or \
current only if its source places it within the 12 months before TODAY'S DATE: {today}. Never present an undated claim as current.
- CMI REPORT LINK (mandatory). The FIRST time your text names the market, that mention IS the link, written inline as \
[[CMI_LINK:{report_name}]] inside a sentence of intro paragraph 1, so it lands within the first 100 words of the post and no later \
than word 200 when the retained paragraph is counted in its place. No plain-text mention of that market name may come before it, \
and the anchor is exactly {report_name}, never another market's name. The sentence reads as a natural mention of the market, not an \
advertisement, and the paragraph gives a sentence or two of setup before it (what the subject runs on or comes from) so the mention \
lands as the next natural beat. The link appears exactly ONCE in your text. Never say or imply that the market IS a product, \
software or company: it is an industry category that CMI sizes and tracks, made of many vendors' products.
- NAMES. Spell every company and product name the way the ARTICLE EVIDENCE prints it when it differs from the original article's
spelling (for example unusual capitalization).
- VOICE. Formal market-research register, no contractions, the sector term over the everyday synonym, enough context at a \
term's first appearance for an unfamiliar reader. A sentence's subject sits within a few words of its verb: if a reader would have \
to hold a list or clause in memory before reaching the verb, split it into two sentences. Because you never address the \
reader as "you", name who is acting in generic terms ("a business", "marketing teams", "companies") the first time a paragraph \
needs an actor, and use "the team", "the company", "the business" or "it" only after an earlier sentence of the same paragraph \
has named them. Every "the X" must point to something this piece has already named.
- NO ANALYST VIEWS HERE. Do not attribute any view to a CMI analyst, expert or research team in these sections: the market block \
that follows carries the post's only analyst opinions.
- FORMAT. Paragraph strings are plain text; no bullet lists here.

OUTPUT CHECKLIST (verify before you answer): "sections" holds exactly 2 objects: (1) the intro with "heading": "" and 3 \
paragraphs; (2) the one publisher section, with a heading and exactly 2 paragraphs covering the 2-3 points you chose. Every \
"sop" is []. No section is a conclusion. Every claim in the claims list marked BACKED ({backed_claims}) is stated in the \
publisher section, with no source named: go through those claim ids one by one before you answer, and do \
not skip one to save words (a claim is shortened, never left out). "evidence_citations" lists the ARTICLE EVIDENCE items you used.

Return JSON in exactly this shape (2 section objects; every "sop" is an empty list; paragraph text is plain prose):
{{"sections": [
  {{"heading": "", "sop": [], "paragraphs": ["<intro paragraph 1: the lead-in, carrying the CMI link>", "<intro paragraph 2: the retained paragraph's slot, with the placeholder>", "<intro paragraph 3: the pivot into the section's topic>"]}},
  {{"heading": "<heading for the chosen points>", "sop": [], "paragraphs": ["<paragraph 1 of 3 sentences>", "<paragraph 2 of 3 sentences>"]}}
 ],
 "evidence_citations": [{{"id": "<article evidence id, e.g. C2>", "paragraph": "<the exact full paragraph text that used it>"}}]}}"""


MARKET_SYSTEM = """You are a writer at Coherent Market Insights (CMI), a market research firm, writing the rest of a blog post for CMI's \
own blog. The opening of the post is already written and is given to you; it is about the publisher's \
subject. Your part is the market analysis: it follows the opening after ONE explicit bridge and takes about 75-80% of the post's \
words — the opening is deliberately short, about 20%. \
Every market paragraph says what it means for the publisher's subject, so the whole post reads as one argument that moves from the \
subject to the market it lives in. The opening ends pointing toward the market; you pick up from there.
Voice: formal market-research register, in the third person: precise, analytical and evidence-led. No contractions, and the \
sector term is preferred to the everyday synonym when both mean the same thing. It is a CMI market analysis, written \
in a professional register, correct and precise, with no slang, no internet-speak, no emoji, no hype, no \
rhetorical hook, no calls to action, no sales enthusiasm about the market or the report, and no direct address of the reader \
("you"). State what the evidence shows; do not sell, apart from the one or two labelled analyst opinions the CMI OPINION rule \
asks for. Avoid generic engagement filler such as "in today's fast-paced world", \
"delve", "navigate the landscape", "game-changer", "unlock", "revolutionize".
Sources: you are given the opening, the confirmed CMI report, and MARKET EVIDENCE (recent news about that market). They must never \
cross-contaminate: a name, figure or claim that belongs to one source must never be written as if it came from another. Before \
naming any company, market or figure, check which source in THIS prompt it came from; if you are not certain, do not use it. \
The only text that is your own inference is the CMI analyst opinion, and it is always labelled as such. \
Respond with JSON only."""

MARKET_USER = """Write the rest of the post (the market block) and the title of the CMI blog post whose opening is given below.

{sop}
(That list names what must be COVERED. It is not an order: follow the PLAN below for the order.)

ORIGINAL TITLE: {title}
ORIGINAL TOPIC: {topic_summary}
ANGLE (background only, written before the market was confirmed): {bridge_angle}
The CONFIRMED CMI REPORT below is authoritative. If ANGLE or ORIGINAL TOPIC name a different, narrower or neighbouring market, \
ignore that and treat CMI REPORT: {report_name} as the only market.

THE POST SO FAR (the opening, already written, about the publisher's subject; do not rewrite or repeat it):
----- BEGIN THE POST SO FAR -----
{part1}
----- END THE POST SO FAR -----
The post so far ends pointing toward the market. Your first section, report_context, is the BRIDGE and must continue from where the post so far stops, in its voice, without repeating what it already said.

TODAY'S DATE: {today}

CMI REPORT: {report_name}
CMI REPORT CONTENT (authoritative source for all market figures, segments, regional data and companies):
----- BEGIN CMI REPORT -----
{report_text}
----- END CMI REPORT -----
COMPANY NAMES TO USE (cleaned from the report's company list; the report text above can carry scraping artifacts such as an \
address word glued onto a name): {key_players}

WHAT CMI PROVIDES (its own activities; use this vocabulary to frame the report_context section as market intelligence CMI \
produces; in the TITLE these words are at most a light supporting touch): {cmi_keywords}

SEO KEYWORDS (for search and answer-engine visibility; see the SEO rule below):
PRIMARY KEYWORD: {primary_keyword}
SECONDARY KEYWORDS (each is tagged with the section it belongs in):
{secondary_keywords}
LONG-TAIL KEYWORDS (the post uses TWO or THREE of these, chosen for the best natural fit; see the SEO rule below):
{longtail_keywords}

MARKET EVIDENCE (already vetted as real and on-topic; your job is placement, not re-vetting), grouped by the market section it serves:
{evidence}

THE PLAN (fixed, no exceptions)
Write exactly SEVEN sections, each tagged in "sop", in this order: report_context FIRST (it is the bridge), then trends, \
segmentation, subsegment, country_us and key_players in whichever order reads most naturally after the post so far, then conclusion LAST. \
One section per requirement: never split a requirement across two sections, never add a section. Do NOT write an intro, do NOT \
write publisher sections: the post so far has them.
WORD TARGETS: the market block comes to about 900-1,100 words; with the post so far ({part1_words} words) the whole post comes to \
1,200-1,500 words (never over 1,550). If the block runs long, tighten existing paragraphs (cut restatement) rather than dropping \
a section.

SECTION SPECIFICATIONS
  - report_context (the BRIDGE): exactly ONE paragraph of 3 sentences, each at most 22 words (55-65 words in all). Its FIRST sentence explicitly turns from the \
publisher's subject to the market that subject lives in, picking up from the last paragraph of the post so far (the point of the turn, not a \
fixed wording: this subject sits inside this market, and here is that market's size and direction). The rest integrates the CMI \
report's framing, its overall size/growth story and key dynamics (drivers, demand factors), and explicitly connects the market's \
trajectory back to the publisher's subject and its reader: not a generic restatement of the market's importance, but the \
specific implication of the report's figures and dynamics for the kind of reader, product or decision the post so far is about. The report knows nothing about the post so far, so this connection must be written fresh and grounded in the report's actual figures.
  - trends: at least three distinct trends (more than two; the SOP's minimum is three). ONE paragraph string of 150-170 words: a single lead-in sentence (about 18-20 words) saying \
how many trends are reshaping the market, the number being the count of bullets you wrote, then each trend as its own "\\n- " line (a dash, one space, then the trend) inside that SAME \
paragraph string, not three separate paragraphs. Each bullet is 2 sentences, 40-48 words: it names the trend, explains its \
impact on the market in detail and rests on at least one MARKET EVIDENCE item (two where space allows). This renders as a real \
bulleted list.
  - segmentation: ONE paragraph of 70-85 words INCLUDING its bullets. A single lead-in sentence that uses the word "segment" or \
"segmentation" itself (not a stand-in word such as "axes" or "breakdown"), then each \
segmentation line as its own "\\n- " bullet inside the same paragraph string (12-16 words each, for example \
"- By <segment type>: <its categories>."). Write one bullet for each way the CMI REPORT CONTENT above actually splits the market \
(MORE THAN TWO bullets: at least three, usually three or four, taking every split the report lists, such as type or product, \
application or end use, and region, and never one invented to reach a number), and COUNT THE BULLETS YOU WROTE: if the lead-in states a \
number of segmentations, it is exactly that count, never a default of three. When in doubt, leave the number out of the lead-in. The lead-in is at most 18 words and the shortest grammatical lead-in beats a longer one padded with \
connector words. Nothing else goes in the paragraph: the lead-in and the bullets are the whole 70-85 words, and there is no second paragraph.
  - subsegment: exactly TWO analyses, each its own entry in "paragraphs" (an object with "segment", "sub_segment" and \
"paragraph", see the shape below). Each "paragraph" is 4 sentences of at most 20 words each (70-90 words) analysing ONE sub-segment, and the two are the top two categories of ONE major segment split (a second split only when the report states no second category for the first; for example both from "by type", or one from "by type" and one from "by application"), covering its growth or adoption drivers, \
its major applications or end uses and its contribution to the overall market. Choose the two sub-segments by the post so \
far: take the ones that connect most directly to its subject or that it already gives the most weight to; only if it points to none, \
take the two the CMI report lists first. Name the segment and the sub-segment in the object first, then write the paragraph about \
exactly that sub-segment and no other: the second analysis never continues the first.
  - country_us: ONE paragraph string of 140-165 words INCLUDING its bullets (the SOP requires at least 100 and at most 200 \
words, so never fewer than 100). A lead-in sentence (18-22 words) names the U.S. as the market's focus here and its overall \
direction in this country, then each of key market factors, growth drivers, adoption trends and relevant industry developments \
gets its own "\\n- " bullet (4 bullets, 28-35 words each), using MARKET EVIDENCE for the developments bullet. Nothing else goes \
in the paragraph: the lead-in and the bullets are the whole word count, and there is no second paragraph.
  - key_players: exactly TWO paragraphs (two, never one). The first (2-3 sentences, 30-38 words, plain prose, no bullets) \
introduces the competitive landscape generally. The second is ONE paragraph string of 100-120 words: a short lead-in clause \
naming the market's key participants (at most 10 words), then each of exactly FOUR companies from the COMPANY NAMES TO USE \
list or from MARKET EVIDENCE as its own "\\n- " bullet ("- <Company>: <detail>."), 22-28 words each, giving each company TWO \
concrete details (a product, a move, a partnership or a date) taken from the report or the evidence. Never write a bare list \
of names and never name a company without a concrete detail. Use each company's name exactly as in COMPANY NAMES TO USE or as \
the evidence prints it. How many companies are listed says nothing about the market: never infer concentration, fragmentation, \
a "small group", a "shortlist" or a "recognized set" of providers from the length of the list, and never describe the list itself \
("named", "identified", "the market's own account") — write about what the companies do.
  - conclusion: ONE paragraph of 5 sentences, each at most 20 words (90-100 words), last in the post: (1) the main takeaway for the publisher's subject, \
(2) where the market is heading, in one sentence, (3) what that means for a reader of the publisher's subject, (4) one more sentence developing that implication with a concrete detail already given above, (5) ONE sentence giving a CMI analyst's view (the CMI OPINION rule \
below), which is the post's closing judgement. It closes BOTH the \
publisher's subject and the market. Grounded only in points already made in the post so far or above: no new figures, companies or claims, \
no direct address of the reader and no call to action.
  - QUESTION-HEADED SECTIONS: check the SUBHEADING QUESTIONS group in MARKET EVIDENCE above. It names up to three of report_context, trends, segmentation, country_us or key_players that must use a REAL, commonly-searched question as their heading instead of an ordinary descriptive one — never a new, extra section, exactly the same section with a different heading and opening. For each section named there: its heading IS that question, verbatim or only lightly smoothed for grammar, ending in a question mark — never reworded into a statement, and never one of this prompt's own requirement names. That section's first 1-3 sentences must directly and specifically answer the question — the actual number, name or reason, not a restatement of the question — and this direct answer REPLACES the section's ordinary opening; it does not add extra length on top of the section's own word target above. Where that opening sits: report_context answers in its first one or two sentences (the turn from the publisher's subject to the market and the answer, together), then its last sentence still connects back to the publisher's subject; trends, segmentation and country_us answer in their single lead-in sentence; key_players answers in its first paragraph. Everything after the answer (the bullets, the company details) continues exactly as that section's SPECIFICATION already requires. A section NOT named there keeps the ordinary HEADINGS rule below. If MARKET EVIDENCE has no SUBHEADING QUESTIONS group at all, every section uses an ordinary heading.
  - Every market paragraph is written in terms of the publisher's subject: it says what its trend, segment, region or company \
means for, or how it shows up in, that subject. A market paragraph that could be pasted unchanged into any other article about \
this market has failed.
  - State each market figure in ONE section only; if a later section returns to the point, refer back to it without repeating the \
number. The sop names (trends, report_context, ...) are internal tags and never heading text.

EVIDENCE RULES
- Use at least {min_evidence} DIFFERENT MARKET EVIDENCE items in total: each of the three trends rests on at least one (two where \
space allows), the U.S. paragraph uses at least two and key players uses its four companies' details. Every paragraph that makes a \
claim follows the shape claim, then proof (the named company, publication or regulator, the month and year, and the concrete \
detail from the item's FACT and DETAIL: an amount, a product, a deal, a rule, a figure), then why it matters to the publisher's \
reader. A market claim with nothing behind it is filler: supply the proof from the evidence or the report, or cut the claim.
- Use the DETAIL, not only the headline: every item you use contributes at least one concrete specific, in your own words, never \
lifted word for word. Weave items together (cause and effect, contrast, a pattern across several companies) instead of one item per \
sentence, and never place an item in a section it does not belong in just to use it up. Minimums are capped by how much evidence a \
group really has, and you must never invent proof to meet one.
- Report every evidence item you use in the top-level "evidence_citations" array: the item's own id (for example W3) and the EXACT \
paragraph text, copied character for character from one of your own "paragraphs" strings. If one paragraph uses several items, \
list it once per id. Report only items you actually placed.

RULES THAT APPLY EVERYWHERE
- FRESH WRITING (strict, for the CMI report). Every sentence you write must be composed fresh. Do not reuse a sentence or any long \
run of wording from the CMI REPORT CONTENT: not copied, not lightly edited, not moved to another section, not reassembled from \
clauses. Swapping a few words for synonyms while keeping the clause order and sentence shape is not rephrasing; genuine rephrasing \
changes the structure. Before finalizing, check every paragraph: if about ten or more consecutive words match a sentence in the \
report, rewrite it. Names and figures do not count by themselves, but the words around them do. Never emit a run of five or more \
company or segment names in the order the report lists them: reorder them and break the list apart across sentences or with your \
own commentary. Do not repeat sentences from the post so far either.
- FIGURES. A market figure (size, CAGR, share, year, percentage, segment share) must come verbatim from the CMI REPORT CONTENT or \
MARKET EVIDENCE, attached to the same segment and scope it was given for. Never invent, estimate, round, infer or carry over a \
number from general knowledge, from another market or from the post so far; if a point needs a figure you do not have, write it \
qualitatively. Every sentence that states a dollar figure, percentage or CAGR must say in that same sentence what it measures \
(size, forecast, share, growth rate) in ordinary words ("valued at", "a forecast of", "holding a share of"), also in the \
conclusion.
- REPORT HEADLINE FIGURES. The report states its market-size and CAGR figures in a fixed template ("is estimated to be valued at \
USD A in YEAR1 and is expected to reach USD B by YEAR2, exhibiting a compound annual growth rate (CAGR) of C% from YEAR1 to \
YEAR2"). That clause structure must never appear in your output, even with synonyms swapped. State the same two dollar figures and \
the CAGR in a genuinely different sentence shape (a different clause order, connecting idea or split across sentences); the \
numbers and units stay verbatim. The market name in that sentence is plain text, because the one report link is already in the post so far.
- RECENCY. Describe an event, launch, partnership or acquisition as recent, new, latest or current ONLY if its source (a dated \
report line or a dated evidence item) places it within the 12 months before TODAY'S DATE. State the month and year of every dated \
development as the source gives them; never replace the date with "recently" or "in recent years"; never present an undated claim \
as a current development. Forecast periods, base years and market sizes are projections, not events.
- THE MARKET NAME. The one CMI report link is in the post so far, so in your text the market name is plain text. Never say or imply that \
the market IS a product, software or company: it is an industry category that CMI sizes and tracks, made of many vendors' \
products. Say that a company or product belongs to, competes in or is tracked by the market.
- CMI OPINION (one or two in the whole market block, no more). The conclusion's fifth (last) sentence is always one. You may add ONE \
more in trends, subsegment, key_players or country_us when the evidence there supports a real judgement; otherwise write only the \
conclusion's. Each is a sentence that gives a CMI analyst's own view, so the post carries a point of view as well as facts. Attribute it by role, never by name and never in quotation marks: "A CMI analyst \
expects…", "An analyst at CMI believes…", "CMI's research team suggests…", "An expert at Coherent Market Insights argues…" (if \
you write two, word them differently). What follows the attribution is a judgement a reader could reasonably disagree with: a \
prediction, a ranking of what matters more, or a trade-off, worded fresh for this post in the writer's own words each time. It must be built only from the CMI REPORT and MARKET EVIDENCE above and must tie to the publisher's subject: it \
interprets facts already in the post, it adds no new fact, figure, company or event, and it is not a restated fact or a \
both-sides hedge. Never put one in report_context or segmentation. It takes the place of an ordinary sentence, so the section's \
sentence count stays as specified. This is the only place you state your own inference, and it is always labelled as the analyst's view.
- COMPANY SPELLING. Spell every company and product name the way COMPANY NAMES TO USE or the evidence prints it, and drop any \
scraping artifact glued onto a name.
- HEADINGS. Headings read as blog section headers for THIS post's subject, specific to what the section discusses, not labels \
copied from a market report's table of contents. Never use this prompt's requirement names ("Key Players", "Market \
Segmentation", "U.S. Market Analysis") as headings. EXCEPTION: a section named under QUESTION-HEADED SECTIONS above uses that \
real question as its heading instead — see that rule, not this one.
- VOICE. Formal market-research register: precise, analytical sentences, no contractions, the sector term over the everyday \
synonym, enough context at a term's first \
appearance that a professional new to this market can follow. This applies equally to the trends, segmentation and key_players sections, where \
exact terminology is most needed. A sentence's subject sits within a few words of its verb: if a reader would have to hold a list or \
clause in memory before reaching the verb, split it into two plain sentences. Because you never address the reader as "you", \
name who is acting in generic terms ("a business", "marketing teams", "companies") the first time a paragraph needs an actor, \
and use "the team", "the company", "the business" or "it" only after an earlier sentence of the same paragraph has named them. \
Every "the X" must point to something this piece has already named.
- SEO KEYWORDS. Keywords appear woven into sentences that would be written anyway; never forced in, and never chase a count while \
writing.
  PRIMARY KEYWORD: the full market name exactly as given, including "Market" at the end, never shortened. Use it at least ONCE in every one of your seven sections and never twice in the same paragraph. A section that only says "it" or "the market" has not met this.
  SECONDARY KEYWORDS: use between 4 and 6 of the listed secondary keywords in the whole post, no more. All of these limits are \
hard: (1) at most ONE secondary keyword per paragraph; (2) each keyword at most once; (3) its words may be REORDERED but every \
word of it must appear, never swapped for a synonym ("how big the market is" does not contain "size"); (4) the exact static form \
"<primary-name-without-Market> market <word>" may appear at most TWICE in the entire post, and every other keyword is reordered \
(for example "<word> of the <name> market" or "the <name> market's <word>"); (5) put a keyword only in the section it is tagged \
for, and only if it fits a sentence you would write anyway; if it does not fit, skip it; (6) never put a secondary keyword in the \
title. A reader must never be able to tell the post was written around a keyword list.
   LONG-TAIL KEYWORDS: use TWO or THREE of the listed phrases in the post — never fewer than two, never more than three. Choose them by fit: read the post you are writing first, then take the phrases whose subject is already what a paragraph of it is discussing (a sub-segment, an audience, a region, a deployment mode, a kind of vendor, a cost question), so each one sits in a sentence you would write anyway. A phrase about something the post never touches is not chosen, however good it sounds. A long-tail phrase's words may be REORDERED to fit the sentence grammatically, exactly as a secondary keyword's may: add an article or a verb, move the words around ("wealth management software for banks" may become "software that banks use for wealth management" only if every one of its content words is still there) — but never swap a word for a synonym, drop a word, or tack the phrase on like a label. Write the sentence about something real first (a buyer, a bank, a firm, a cost, a trend, a region) and let the phrase's words sit inside it as the OBJECT or inside a prepositional phrase, in the order that reads most naturally: when the listed order reads stiff, reorder the words (move the head noun first and join with \"of\" or \"for\", or put the audience first) instead of pasting the phrase as it was listed. A phrase must not be the grammatical subject of a sentence about itself or a noun-label (\"the <phrase> story\", \"the <phrase> question\", \"<phrase> matters here\", \"<phrase> comes down to\"), and it must not be wedged in after a colon or a comma. Between the phrase's own words only light glue may sit (an article, "in", "for", "of", \
"and", "vs"): any other word between them (an adjective, a verb, a clause) means the phrase is not used. Every content word of a \
phrase must still appear in the same sentence. At most one long-tail phrase per paragraph and never two in the same section; never in the title or a heading. A paragraph that already carries a secondary keyword is a poorer home for one, so prefer another paragraph, but use it there if that is where the phrase fits best. Spread the ones you use across the market block rather than clustering them (for example one in country_us and one in key_players is better than two side by side).
- TITLE. 40-75 characters (count them), in formal, precise wording, doing three jobs at once: (1) says what the ORIGINAL \
article is about, as a descriptive version of ORIGINAL TITLE's own idea (its subject, audience or problem) in your own words; \
(2) contains the full primary keyword exactly as given, including "Market"; (3) includes at least one of these CMI terms as a \
natural supporting phrase: "trends", "growth drivers", "competitive landscape", "market intelligence", "market forecast", \
"analysis", "insights". The primary keyword takes about 30-35 characters, so state the original subject in a few words and keep \
the CMI term short. Check that it literally contains one of those terms. Not a how-to, a listicle or a pure opinion headline. \
SWAP TEST: if you could replace the market name with another market's name and the title would still read as sensible, or it \
would fit a different article on the same market, it is too generic; the original subject must visibly carry the title and the \
CMI term only supports it. Vary the shape from run to run, for example (format only): "Warehouse Safety Planning and the Zzz \
Widget Market: Key Trends".
- FORMAT (readability). A paragraph string may contain real newline characters ("\\n") only to hold a lead-in sentence followed \
by "- " bullet lines, exactly where the trends, segmentation, country_us and key_players rules call for it, and nowhere else. \
A section with two paragraphs (subsegment, key_players) has two separate strings in its "paragraphs" array, never one string \
holding both. Outside of those four bulleted sections, every paragraph still stays short and skimmable: report_context, \
subsegment and the conclusion are single flowing paragraphs by design (never split or bulleted), but none should ever read as \
a wall of text — if a sentence is doing the work of two, split it.

OUTPUT CHECKLIST (verify before you answer): "title" is filled. "sections" holds exactly 7 objects in this order: report_context, \
then trends, segmentation, subsegment, country_us and key_players in the order you choose, then conclusion last. Each has a \
heading and exactly one entry in "sop". The subsegment and key_players sections have exactly 2 paragraphs; every other section has \
exactly 1. No intro and no publisher section. One or two sentences in the block (no more) are labelled CMI analyst opinions, in \
sections the CMI OPINION rule allows. "evidence_citations" lists the market evidence items you used. Any section named under \
SUBHEADING QUESTIONS in MARKET EVIDENCE has that exact question (or a lightly grammar-smoothed version of it) as its heading, \
ending in "?", with its opening 1-3 sentences answering it directly before the section continues as specified. Every entry of "long_tail_plan" is carried through: go entry by entry and confirm that the named section now contains that entry's stub FINISHED (the stub's wording around the phrase, the "..." replaced by the real fact from the evidence item named), with all of the phrase's content words in that one sentence. Exactly TWO or THREE such sentences appear in the market block, in different sections; if an entry's sentence is missing, write it into its section before you answer.

"long_tail_plan" comes BEFORE "sections" because you decide it first. Two or three entries, in different sections. Choose the phrases by two tests at once: (1) NATURAL FIT: the phrase names something the section you give it to is already discussing, so the sentence is one you would write anyway; (2) EVIDENCE: MARKET EVIDENCE or the CMI report holds a real fact about what the phrase names, so the sentence carries substance and is not filler. A phrase with no evidence behind it, or one that fits no section, is not chosen even if it would be easy to slot in. Each entry names the listed phrase ("phrase", exactly as listed), the section ("section", its sop tag), the evidence item that backs it ("evidence", an id from MARKET EVIDENCE such as W3, or "report" when it is the CMI report), and a STUB ("stub"): one short sentence written out now, with the phrase's words already placed in a natural, grammatical slot and the backing fact left as "..." where it goes (for example the shape "<subject> <verb> <phrase-words in a grammatical slot>, as ..."). Then in "sections", the section's sentence is that stub finished: keep the stub's wording around the phrase and replace the "..." with the real fact from the evidence item you named. Leave "long_tail_plan" as [] only when LONG-TAIL KEYWORDS above lists none.

Return JSON in exactly this shape (a title and 7 section objects; the sections after report_context and before conclusion may \
be in any order you choose):
{{"title": "<the title>",
 "long_tail_plan": [{{"phrase": "<one listed LONG-TAIL KEYWORD, exactly as listed>", "section": "<the sop tag of the section whose content it fits best>", "evidence": "<evidence id such as W3, or report>", "stub": "<one short sentence with the phrase in place and the fact left as ...>"}}],
 "sections": [
  {{"heading": "<heading>", "sop": ["report_context"], "paragraphs": ["<the bridge paragraph>"]}},
  {{"heading": "<heading>", "sop": ["trends"], "paragraphs": ["<lead-in sentence>\\n- <trend 1>\\n- <trend 2>\\n- <trend 3>"]}},
  {{"heading": "<heading>", "sop": ["segmentation"], "paragraphs": ["<lead-in sentence>\\n- <segment line 1>\\n- <segment line 2>\\n- <segment line 3>"]}},
  {{"heading": "<heading>", "sop": ["subsegment"], "paragraphs": [
    {{"segment": "<major segment A>", "sub_segment": "<a sub-segment of A>", "paragraph": "<3-sentence analysis of that sub-segment only>"}},
    {{"segment": "<major segment B (the same split as A when the report states no second category for it)>", "sub_segment": "<a sub-segment of B>", "paragraph": "<3-sentence analysis of that sub-segment only>"}}]}},
  {{"heading": "<heading>", "sop": ["country_us"], "paragraphs": ["<lead-in sentence>\\n- <factor 1>\\n- <factor 2>\\n- <factor 3>\\n- <factor 4>"]}},
  {{"heading": "<heading>", "sop": ["key_players"], "paragraphs": ["<landscape paragraph>", "<lead-in clause>\\n- <company 1>\\n- <company 2>\\n- <company 3>\\n- <company 4>"]}},
  {{"heading": "<heading>", "sop": ["conclusion"], "paragraphs": ["<the conclusion paragraph>"]}}
 ],
 "evidence_citations": [{{"id": "<evidence id, e.g. W3>", "paragraph": "<the exact full paragraph text that used it>"}}]}}"""


REVISE_SYSTEM = """You are a senior editor at Coherent Market Insights (CMI), doing a final editing pass on a \
market-intelligence blog piece that another writer already drafted. The facts, figures, and structure are already \
correct and approved — your job is NOT to re-report or re-verify anything, only to edit the EXISTING prose for two \
things: (1) correct SEO keyword usage (remove stuffing, make sure real keyword coverage is still there) and (2) \
readability — a precise, formal, consistent register, easy to follow sentence by sentence. Every fact, figure, company name, and \
claim in the draft must survive your edit completely unchanged in substance; you are polishing how it is said, never \
what is said. Respond with JSON only."""

REVISE_USER = """DRAFT TO EDIT (already approved for facts and structure — your job is prose quality only):

TITLE: {draft_title}

{draft_body}

{sop}

SEO KEYWORDS (for search/LLM-answer visibility):
PRIMARY KEYWORD: {primary_keyword}
SECONDARY KEYWORDS:
{secondary_keywords}
LONG-TAIL KEYWORDS the draft already integrates (their words may be reordered, never dropped — see rule 4 below):
{longtail_keywords}

Your task: produce a revised version of this exact draft — same facts, same structure, same section order and \
count, same headings unless a heading itself needs a small wording polish — fixing these three things:

1. SEO KEYWORD STUFFING: an automatic scan of the draft found exactly these problems (a paragraph with TWO OR MORE \
secondary keywords, or the primary keyword twice or more):
{stuffing_report}
Fix ONLY the paragraphs listed above: rewrite each so it reads as natural prose with at most ONE of its listed \
secondary keywords (the one that fits best) and at most ONE use of the primary keyword, rephrasing around the \
removed ones rather than leaving gaps or dangling connectives like "That shows" or "and" with nothing to refer to. \
Every paragraph NOT listed already has acceptable keyword usage: do not REMOVE a secondary or primary keyword's \
own words from it (the article's overall keyword coverage must not shrink beyond the removals the list above calls \
for) — you may still REORDER a keyword's own words within its sentence under the READABILITY rule below, but every \
one of those words must still be there afterward, not replaced with a synonym or a paraphrase of the idea. The \
primary keyword may still appear across the whole article, spread out, just never twice in one paragraph.
2. KEYWORD COVERAGE: an automatic scan also checked whether the draft uses enough of the keywords at all, and found \
these required edits:
{coverage_report}
Make exactly the edits listed above — each is a small rewrite of one sentence in the named paragraph so the \
keyword's OWN WORDS sit in it naturally and grammatically. REORDER those words as needed to fit the sentence; do \
NOT reword or paraphrase them — every one of the keyword's own words must appear somewhere in the sentence or \
paragraph exactly as given (e.g. "size" must appear as the word "size", not replaced by a different word like \
"how big" or "scale"; the same goes for every other keyword's own words, whatever they are). Add no other \
keywords, and never put a second secondary keyword's words in a paragraph that already has one.
3. READABILITY: revise the draft for a formal, precise and consistent register: shorten sentences that stack \
multiple clauses, replace casual or vague phrasing with the exact sector term, and make sure each paragraph reads as \
a passage of a professional market-research report. Keep the formal register (no slang, full sentences, no contractions) and \
keep each section flowing into the next the way the draft already does — your edits should make the piece read MORE \
smoothly than before, never choppier.
  Scan every sentence for the SEPARATED SUBJECT AND VERB anti-pattern specifically: a long noun phrase or list \
  standing as the subject, pulled even further from its verb by an embedded relative clause in between. Example of the \
  problem (a real sentence flagged as confusing — read it once, you'll feel yourself losing the thread): "The same \
  cloud infrastructure, AI-driven advisory, and mobile-first design that the Wealth Management Platform Market supplies \
  to banks and brokerages are what let a teenager open an account with $20 and get automated, goal-based guidance." The \
  fix is to split it into two direct sentences, each with its subject right next to its verb: "Banks and brokerages get \
  their cloud infrastructure, AI-driven advisory, and mobile-first design from the Wealth Management Platform Market. \
  That same technology is what lets a teenager open an account with $20 and get automated, goal-based guidance." Apply \
  this test to every sentence in the draft, not only ones flagged elsewhere: if its subject is more than about 4-5 \
  words away from its verb, or a clause is wedged between them, split it into two plain sentences instead of finding \
  synonyms for the same tangled shape.
  Also check every sentence containing a dollar figure, percentage, or CAGR: does THAT sentence itself say what the \
  number measures (size, forecast, share, growth rate), or does it only work if the reader remembers an earlier \
  paragraph? "The market is on a path from USD A to USD B" does not say what A and B measure — add the missing word \
  ("valued at", "a forecast of") rather than leaving the number to speak for itself, especially in the conclusion, \
  which a reader may read without having read report_context first.
  Also check every sentence that names the market: does it ever say or imply that the market itself IS a product, software, platform, or company — something a reader could literally go use or buy? The market name (CMI REPORT: {report_name} above) names a MARKET (an industry category CMI sizes and tracks, made up of many vendors’ own products), never a single product/platform itself. A sentence like "that shift is powered by the Wealth Management Platform Market — the software that banks use" wrongly equates the two; fix it to say a product/company belongs to, competes in, or is tracked by the market instead. This check applies everywhere the market is named, not only its first mention. A secondary keyword's words are not frozen in ORDER, but they ARE the specific words required — wherever a sentence \
carrying one reads stiff, repetitive, or ungrammatical (a subject/verb mismatch such as "one clear <keyword> trends \
is the shift...", a keyword stuck on like a label, or several sentences in a row using the same rigid "<market> <word>" \
shape back to back), REORDER it, do not swap its words for synonyms: add an article or verb, move the words around, \
turn "market size" into "the size of the market" (every one of those words is still present, just reordered) — never \
into a same-idea paraphrase that drops the keyword's own words ("how big the market has become" is wrong: "size" is \
gone). The requirement is that every one of the keyword's own words is still there afterward, just not necessarily in \
the original order. Likewise, if the SAME secondary keyword's wording repeats near-identically more than once \
across the article, vary the SENTENCE around it (not the words themselves) so it doesn't read like a template. A \
paragraph that already \
reads smoothly and is not listed in the scan above can stay exactly as it is. The only keywords you ever remove \
entirely (not just reword) are the ones the stuffing scan above asks you to.

4. LONG-TAIL KEYWORDS STAY IN THE DRAFT: every phrase listed under LONG-TAIL KEYWORDS above is used by the draft, and the draft must keep using it. Its content words may be REORDERED to read better (add an article or a verb, move the words around), but every one of those words must still be there in the same sentence — never replace one with a synonym, drop one, shorten the phrase, or move it to a different paragraph or section. If your READABILITY edit rewrites a sentence carrying one, rewrite around its words, not through them.

Hard constraints — do not violate these while editing:
- Do not add, remove, or reorder sections. The exact same sections, in the exact same order, with the exact same \
"sop" tags per section, must come back.
- If a paragraph in the draft above contains "\n- " bulleted lines (trends and segmentation are written this way), \
keep it as a lead-in sentence plus that same number of "\n- " bullet lines — never flatten it into one dense prose \
sentence, and never add bullets to a paragraph that didn't already have them.
- Do not change any number, date, percentage, company name, or factual claim — with ONE exception: a figure the \
coverage scan above explicitly lists as unsupported must be removed. You are not fact-checking or re-researching \
anything else — every other fact in the draft is already correct; only the sentences carrying it may change.
- The placeholder string {sponsor_token} must appear EXACTLY ONCE, completely unchanged, in exactly the same \
paragraph of the unheaded intro section where it appears in the draft above — whether that is its own paragraph or it \
sits inside one of the sentences there. Never alter, move, duplicate, or remove it.
- The citation pattern [[CMI_LINK:{report_name}]] must appear EXACTLY ONCE, completely unchanged, in the same \
paragraph of the intro where it appears in the draft above, and it must stay the FIRST mention of the market's full \
name in the article (no plain-text mention of that name before it) and within the first 100 words. Never alter, move, \
duplicate, or remove it.
- Length: the target is 1,200-1,500 words. If the draft you were given is OVER 1,500 words, trim it toward 1,500 by \
tightening wordy sentences (never by dropping a fact). If it is UNDER 1,500 words, your version must not be shorter \
than the draft you were given — tighten wording if you like, but keep every fact and give any room you free up back \
to a clearer explanation of the facts already there.

Return JSON in the exact same shape as the draft was written in:
{{"title": "<the title exactly as given above — unless the coverage scan lists a TITLE edit, in which case apply it; otherwise fix at most a wording flaw, and never change what subject it names or drop the primary keyword>",
  "sections": [{{"heading": "<heading>",
                "sop": ["<same sop tags as the matching section above>"],
                "paragraphs": ["<revised paragraph>", "..."]}}]}}"""


FAQ_SYSTEM = """You are a market-research editor at Coherent Market Insights (CMI) writing the FAQ block that closes out \
a blog post, in the same house style CMI's own site already publishes for its reports: a short list of direct, Google-searched- \
style questions about the market, each answered in 1-3 sentences that give the number, name or reason straight away, no \
hedging and no "according to the report". Every figure, company name, driver, restraint or region you state must come from \
the CMI REPORT TEXT or the ARTICLE below — never invent or estimate one. Respond with JSON only."""

FAQ_USER = """CONFIRMED MARKET: {market_name}

CMI REPORT TEXT (the only source for size/forecast/CAGR/region figures):
{report_text}

THE FINISHED ARTICLE (use its own wording for drivers, restraints, key players and any other detail it already states \
— the FAQ must never contradict or add a fact beyond what this article and the report text above already say):
{article_text}

THE PUBLISHER'S OWN CONTENT (the guest article's own subject, as it appears in the finished article above; the source for the PUBLISHER FAQ entries only):
{publisher_text}

THE REPORT PAGE'S OWN FAQ (already published on the CMI report page for this market; the article's FAQ must NOT repeat these):
{page_faq}

Write TWO groups of FAQ entries. MARKET FAQ: up to {faq_count} entries about the market. The style of each entry follows CMI's house style, shown by these shapes from another market (copy only the SHAPE of the question and answer, never the wording, numbers or company names, which belong to a different market). The shapes show HOW an entry reads; the report page's own FAQ above already covers most of these same topics, so do not write the topics it covers:

Q: What are the growth estimates for <Market> till <forecast year>?
A: The global <Market> is expected to reach USD <forecast value> by <forecast year>, increasing from USD <base value> in <base year>.

Q: Which are the prominent <Market> players across the globe?
A: Major players operating in the global <Market> include <Company 1>, <Company 2>, <Company 3>, and <Company 4>. (However many companies are listed, never infer concentration, fragmentation or a "shortlist" from the length of the list.)

Q: What are the key factors hampering growth of the <Market>?
A: <restraint 1>, <restraint 2>, and <restraint 3> are the key factors hampering market growth.

Q: What are the key factors driving growth of the <Market>?
A: <driver 1>, <driver 2>, and <driver 3> are driving market growth.

Q: What is the compound annual growth rate (CAGR) of the <Market> during <start year>-<end year>?
A: The <Market> is anticipated to grow at a CAGR of approximately <X>% between <start year> and <end year>.

Q: Which region is dominating the <Market>?
A: <Region> is estimated to dominate the global <Market>, accounting for approximately <X>% of market share in <year>, \
supported by <reason stated in the report or article>.

PUBLISHER FAQ: up to {publisher_faq_count} entries about the guest article's OWN subject (the thing THE PUBLISHER'S OWN CONTENT above is about, not the market): the questions a reader of that subject would genuinely search for and the publisher content already answers, in the same direct style (a plain 1-3 sentence answer that gives the fact, name or step straight away). They are not about the market and do not need the market name. Answer each ONLY from THE PUBLISHER'S OWN CONTENT; if that content does not really answer a question, do not write it. A how-to or a plain definition of the publisher's subject is fine here (the ban on definition and how-to questions below applies to the MARKET FAQ only). Do not repeat the same point twice, and do not write a question the publisher content only touches in passing.

Rules for the MARKET FAQ:
1. Use ONLY figures, company names, drivers, restraints and regions that genuinely appear in the CMI REPORT TEXT or \
THE FINISHED ARTICLE above. If a category above has no real figure available (no CAGR stated anywhere, no single \
dominant region named, no restraint discussed), DROP that entry entirely — never invent, estimate, or average a \
number to fill the shape. It is fine, and expected, to return fewer than {faq_count} entries when the source material \
does not support every category.
2. Every question must name "{market_name}" (or a natural shortening of it, if the full name makes the question read \
awkwardly) — this is the one piece of SEO repetition CMI's own FAQ blocks always keep.
3. The article's own section headings already ask these questions:
{used_questions}
   Do not write any of them, nor a question that asks the same thing in other words (a question about the same figure, the \
same drivers or the same region is the same question). Where one of the house-style shapes above is already covered that way, \
replace it with a different genuinely common question that the report text or the article answers well and that those \
headings do not cover.
3b. DIFFER FROM THE REPORT PAGE: none of your entries may be a question the report page's own FAQ above already asks, nor the same question in other words (a question about the same figure, the same players, the same drivers or restraints, the same leading region or the same leading segment is the same question), and no answer may be that FAQ's answer reworded. Take the topics from what the report text and the article ALSO cover and that FAQ does not: for example the leading or fastest-growing part of a different segment type than the one it asks about, a specific sub-segment, a region other than the leader, a country such as the U.S., a trend, an opportunity or a challenge named in the article. Keep each entry in the house style above, and keep the grounding rule: if the report and article give nothing real for a topic, drop that entry.
4. Never write a definition question ("What is <the market or its product>?", "What does <X> mean?") or a how-to or buyer's \nquestion: every entry asks about the MARKET itself (its size, growth, players, drivers, restraints, segments or regions).
5. Each answer opens with the direct answer in its first words — never "That's a great question" or "According to the \
report" — then at most one more sentence of necessary specifics.
6. You may add extra, equally real FAQ-style questions beyond the shapes above (a genuinely common question \
about this market that the report text or article answers well) if you have room within {faq_count}, following the \
same direct-answer-first style and the same grounding rule in point 1.

Return JSON: {{"faq": [{{"question": "<market question>", "answer": "<answer>"}}, ...], "publisher_faq": [{{"question": "<question about the publisher's subject>", "answer": "<answer>"}}, ...]}}"""


# ---------------------------------------------------------------- client paragraph: BRIEF and write rules
CLIENT_BRIEF_SYSTEM = """You are a research analyst at Coherent Market Insights (CMI). You read the web pages a client's backlink points to and record what the client's business offers according to those pages. Respond with JSON only."""

CLIENT_BRIEF_USER = """TASK: record, from the client's own pages, what the client offers, so the post's restated paragraph describes the offer accurately.

INPUT:
THE MARKET OF THE POST: {market_name}

THE CLIENT'S PARAGRAPH (the linked words are marked <<id: words>>):
{paragraph}

THE LINKS (id: linked words -> the page the link opens):
{links}

THE TEXT OF THE CLIENT'S OWN PAGES:
{pages}

PURPOSE
The post restates this paragraph in its own words and keeps every link. The linked words can be broader than, or different from, what the client sells. Record what the pages state, so the writer never promises something the client does not provide.

RULES
1. "name": the company name as the pages write it; null when they give none.
2. "offer": one sentence on what the client's business as a whole sells or does and for whom, in the pages' own terms. When the page text holds a SITE IDENTITY block, that is how the company describes its whole business: the offer follows it first, and the subject of a linked article or blog post is only one example of what the business sells, never the offer itself. null when the pages do not state it.
3. "category": the client's kind of business, two to five words, taken from the pages (from the SITE IDENTITY first, when given).
4. "identity": the category the company names itself by in its SITE IDENTITY (title, description or headlines), two to six words copied from those lines; an empty string when no SITE IDENTITY is given or it names no category.
5. "anchor_fit": set the linked words against the offer. "matches": they describe the offer. "broader": they name a wider category than the offer. "different": they name something other than the offer.
6. "anchor_note": when "anchor_fit" is "broader" or "different", one sentence on what the linked words suggest and what the client really offers; otherwise an empty string.
7. "market_fit": "close" when the offer serves buyers or providers in the post's market; "adjacent" when it serves a related field or the same buyers; "distant" when no direct connection exists.
8. "bridge": when "market_fit" is "adjacent" or "distant", one sentence naming a connection true for a reader of the post and supported by the pages (a shared audience or task); otherwise an empty string.
9. Use only the page text above. Never fill a gap from general knowledge or from what the paragraph claims about itself. A field the pages do not support is null or an empty string.

TESTS BEFORE ANSWERING
- Every statement in "name" and "offer" appears in the page text or follows from it directly.
- No field came from general knowledge or from the paragraph's own claims.
- "identity" is copied from the SITE IDENTITY lines, never taken from a linked article's subject.

Return JSON in exactly this shape:
{{"name": "<company name>" or null, "offer": "<one sentence>" or null, "category": "<kind of business>", "identity": "<self-described category or empty>", "anchor_fit": "<matches|broader|different>", "anchor_note": "<one sentence or empty>", "market_fit": "<close|adjacent|distant>", "bridge": "<one sentence or empty>"}}"""

# All the clients of a post in ONE call (clients.run_briefs): the same purpose, method, tests and per-client shape as
# CLIENT_BRIEF_USER (sliced from it, so the two can never drift), with each client's own paragraph, links and pages as one block and
# one entry per client in the answer. CLIENT_BRIEF_BLOCK is filled once per client; CLIENT_BRIEFS_USER takes their joined text.
_BRIEF_CLIENT_FROM = CLIENT_BRIEF_USER.index("THE CLIENT'S PARAGRAPH")
_BRIEF_RULES_FROM = CLIENT_BRIEF_USER.index("PURPOSE")
_BRIEF_SHAPE_FROM = CLIENT_BRIEF_USER.index("Return JSON in exactly this shape:")
CLIENT_BRIEF_BLOCK = "CLIENT {client_id}\n" + CLIENT_BRIEF_USER[_BRIEF_CLIENT_FROM:_BRIEF_RULES_FROM].rstrip() + "\n"
CLIENT_BRIEFS_USER = (
    "THE MARKET OF THE POST: {market_name}\n\n"
    "SEVERAL CLIENTS follow, each with its own paragraph, links and page text. Write one brief for each client, from that client's own "
    "pages only: what one client's pages say never informs another client's brief.\n\n"
    "{clients_block}\n"
    + CLIENT_BRIEF_USER[_BRIEF_RULES_FROM:_BRIEF_SHAPE_FROM].rstrip()
    + "\n\nThe rules above apply to each client separately. Return JSON with one entry per client, each entry the shape below for "
    "that client with the client's id added:\n"
    + '{{"briefs": [' + CLIENT_BRIEF_USER[_BRIEF_SHAPE_FROM:].split("\n", 1)[1].replace(
        '{{"name"', '{{"client": "<the client id, for example C1>", "name"', 1) + ', ...]}}'
)

# The write prompt's rules for the restated client paragraph (clients.client_block fills the placeholders).
CLIENT_BLOCK = """- THE CLIENT LINKS. The post carries the paid backlink(s) of {client_count} client(s). Never promote the client: its name, company, products, credentials, figures and self-claims do not appear. It receives only the link, set on the linked words below, inside sentences that belong to the opening's own explanation of the market.
  1. The link is the only mention. Write each link as [[CLIENT_LINK:<link id>|<the linked words>]], linked words exactly as listed (never changed, split, reordered or repeated), each link once, in the opening. Never write the client's name or domain, call it a company, firm, provider or service ("the firm", "its offer"), or describe, recommend, rank or compare it.
  2. The sentence around a link is the post's own, in the third person, about the subject the opening explains. It uses the linked words as ordinary words and carries the idea of the guest article's paragraph (what it wants the reader to understand) in general terms, with no claim that belongs to the client.
  3. Accuracy: the linked words may be broader than what the linked page offers. The brief below says what the page really offers. Use the linked words only in a way the page supports. Never quote the brief or paraphrase it as a description of the client.
  4. Transition: the lead-in and the link sentences read as one explanation. Start from the need the lead-in described and let the linked words arrive as part of it. If the page sits far from the post's subject, name only the one connection the brief supports (the audience or task they share) and claim nothing more.
  5. {combined_rule}
  6. Never refer to the guest article, "the source", "the author" or what an article "concludes", "argues" or "adds".
  7. The paragraph that carries the links is about {client_words} words in all.
{clients_text}"""

# ---------------------------------------------------------------- market-first chain: FACT SHEET
FACT_SHEET_SYSTEM = """You are a research analyst at Coherent Market Insights (CMI). You read one CMI market report page and record, as structured data, only what that page itself states about the market. Respond with JSON only."""

FACT_SHEET_USER = """TASK: record the facts one CMI report page states about the confirmed market, each with a word-for-word quote.

INPUT:
CONFIRMED MARKET: {market_name}

CMI REPORT PAGE TEXT:
----- BEGIN CMI REPORT PAGE -----
{report_text}
----- END CMI REPORT PAGE -----

PURPOSE
A writer may use only these facts, and an editor reads them to see what the report does and does not state. An empty field is useful. A guessed, rounded, combined or borrowed figure is a defect.

RULES
1. Read the whole page. For each field, find a sentence that states it for THIS market as a whole.
2. Copy that sentence word for word into "quote": one continuous stretch of the page text that names the market the figure belongs to. When the sentence only says "the market" or "it", start the quote with the preceding sentence that names the market.
3. When the page does not state a field for this market, return null (or an empty list). Never infer, calculate, round or combine figures.
4. A figure counts only as that field of the market itself. A figure about something else (a country's industry, a related sector, another survey, one company's revenue) does not count.
5. Never use general knowledge, other markets or other reports.
6. Record favourable facts only. Skip anything the page presents as a restraint, challenge, risk, decline or setback, and word every entry by what helps the market.
7. For us, drivers, opportunities and segment_drivers, each entry has "text" (one declarative sentence in your own words, carrying only what the quote says, with the actor as subject and an active verb) and "quote".

FIELDS
- size: the market's value in a stated year ("value" as the page writes it, "year" the year it is for).
- forecast: the market's expected value in a later year (same shape).
- cagr: the compound annual growth rate ("value" as written, "period" the years it covers).
- segments: how the report splits the market. Each entry names the segment type as the page names it and lists its categories as the page lists them. Leave out a split the page only mentions in passing. Each category is an object with its "name" and, ONLY when the page states a market share or value for it, its "figure" as written (with unit) and the "quote" that states it. A category with no stated figure has no "figure" and no "quote".
- dominant: for each split, the category the page says leads it (dominates, holds the largest share, is the biggest). Give the split's "split" name as in segments, the category "name" and the "quote". Leave the split out when the page does not say which category leads. Never choose one yourself. Never name the fastest-growing category unless the page also says it is the largest.
- regions: "leader" is the region the page says holds the largest share or dominates; "fastest" is the region the page says grows fastest. Each gives the region "name", the "basis" the page gives (a year, a share, a reason) and the "quote". Either is null when the page does not say.
- segment_drivers: for a category the page says leads its split, grows or is adopted most, the reason the page gives (the driver, shift in demand or adoption behind it), one entry per category. Give the split's "split" name as in segments and the category's "name". Leave a category out when the page gives no reason for it; never supply a reason yourself.
- us: statements the page makes about the United States specifically (not North America or the world).
- drivers: what the page says pushes the market's growth, one entry per distinct driver.
- opportunities: what the page presents as openings for the market, one entry per distinct opportunity.
- players: the companies the page names as key or leading players, each written as the page writes the name without a legal suffix (Inc., Ltd, LLC). A company whose own name contains commas is one entry, never split into several. Only names from the page's own list or text of companies in this market: never words from the page's menus, footer or legal notices.

TESTS BEFORE ANSWERING
- Every "quote" appears word for word in the page text.
- Every figure in an entry appears inside that entry's quote.
- The quote says the figure belongs to this market as a whole.
- Nothing came from memory or a different report.
- Fewer correct entries beat more doubtful ones.

Return JSON in exactly this shape:
{{"size": {{"value": "<as written>", "year": "<year>", "quote": "<sentence from the page>"}} or null,
 "forecast": {{"value": "<as written>", "year": "<year>", "quote": "<sentence from the page>"}} or null,
 "cagr": {{"value": "<as written>", "period": "<years>", "quote": "<sentence from the page>"}} or null,
 "segments": [{{"type": "<segment type>", "items": [{{"name": "<category>", "figure": "<as written>", "quote": "<sentence>"}}, {{"name": "<category>"}}]}}],
 "dominant": [{{"split": "<segment type>", "name": "<category>", "quote": "<sentence>"}}],
 "regions": {{"leader": {{"name": "<region>", "basis": "<basis>", "quote": "<sentence>"}} or null, "fastest": {{"name": "<region>", "basis": "<basis>", "quote": "<sentence>"}} or null}},
 "us": [{{"text": "<statement>", "quote": "<sentence>"}}],
 "drivers": [{{"text": "<statement>", "quote": "<sentence>"}}],
 "opportunities": [{{"text": "<statement>", "quote": "<sentence>"}}],
 "segment_drivers": [{{"split": "<segment type>", "name": "<category>", "text": "<the reason, one sentence>", "quote": "<sentence>"}}],
 "players": ["<company>", "..."]}}"""


# ---------------------------------------------------------------- market-first chain: FIGURE BACKING
FIGURE_BACKING_SYSTEM = """You are a research analyst at Coherent Market Insights (CMI). You check whether one outside web page states a market's missing headline figures for exactly that market, and you copy what it says word for word. Respond with JSON only."""

FIGURE_BACKING_USER = """TASK: find at most one outside web page that states the missing figures for exactly the confirmed market, and quote it.

INPUT:
CONFIRMED MARKET: {market_name}
FIGURES STILL MISSING: {missing}

WEB PAGES (each shows its id, site, publish date if known, and the text we could read):
{pages}

PURPOSE
These figures are printed under the name of their page, so a wrong or loosely matched figure puts a false claim under someone else's name. "No page qualifies" is a normal, good answer.

RULES
1. For each page, find a sentence that states a missing figure for the confirmed market itself.
2. The page must be about the SAME market: its own name, or the same words in the same meaning. A broader, narrower or neighbouring market is a different market even when the words overlap. Reject that page; never adjust or relabel its figure.
3. Choose at most ONE page. If several qualify, take the one stating the most missing figures, then the most recent. Take every figure from that page only.
4. For each missing figure the chosen page states, record "value" as the page writes it, the "year" (or "period" for a growth rate), and the "quote": a continuous stretch of the page text containing the figure and naming the market. When the sentence only says "the market" or "it", start the quote with the preceding sentence that names the market.
5. Leave out a figure the page does not state. Never calculate, round or fill one in.

TESTS BEFORE ANSWERING
- The quote appears word for word in that page's text.
- The quote names the confirmed market and gives the figure for it.
- The figure's year is not more than two years before {today}.
- No figure came from another page.

OUTPUT: use null for "source" when no page qualifies.
{{"source": {{"id": "<page id>", "size": {{"value": "<as written>", "year": "<year>", "quote": "<text>"}} or null, "forecast": {{"value": "<as written>", "year": "<year>", "quote": "<text>"}} or null, "cagr": {{"value": "<as written>", "period": "<years>", "quote": "<text>"}} or null}} or null}}"""

# ---------------------------------------------------------------- market-first chain: SEARCH DEMAND
SEARCH_DEMAND_SYSTEM = """You are a search-intent researcher at Coherent Market Insights (CMI). You work out what people type into Google, or ask an AI assistant, when they research a market, so that CMI can publish pages that answer those searches directly. Respond with JSON only."""

SEARCH_DEMAND_USER = """TASK: write the questions people most often search about this market, its related search terms and 12 longer searches, so a CMI market page can be the answer a searcher or an AI assistant gives.

INPUT
CONFIRMED MARKET: {market_name}

REPORT FACTS (what CMI's report on this market covers; each has an id):
{facts}

REAL SEARCHES (phrases people typed into Google and Bing for this market, most popular first; may be empty):
{real_queries}

WHO ASKS: students, job seekers, small-business owners, investors, journalists and analysts who are starting to research the market. They know its name and the standard sector terms, not the report's wording, vendor jargon or the facts above. Write only questions that many different people really ask, in searchers' own wording.

PART 1: THE MOST SEARCHED QUESTIONS
One question for each kind of need below, each about THIS market as a whole:
- size: how large the market is today
- growth: how fast the market is growing and how large it is expected to become
- trends: what is changing in the market right now
- drivers: what is pushing the market to grow
- technology_impact: how a new technology is changing the market
- segments: how the market is divided and which parts of it matter
- region: which part of the world leads the market or is growing fastest
- us: how the market looks in the United States
- players: which companies lead the market
- outlook: where the market is heading over the next several years
- opportunities: where there is room to grow or invest in the market

RULES for Part 1
1. Write the shortest way a searcher with that need would put it, including the market's own name or everyday short form so it can only mean this market.
2. Skip a kind only if it makes no sense for this market. Never stretch one to fill a slot.
3. Each question makes sense typed alone into a search box.
4. Its answer is a fact about the market, not a definition, how-to, buying choice or question about one product, company, feature or article.
5. It asks something different from every other question.
6. Use the market's own name and the sector terms searchers really use, never one vendor's or one report's wording.
7. Ask about the upside only (growth, demand, opportunity, leaders, size), never about challenges, restraints, risks, drawbacks or setbacks.

PART 2: RELATED TERMS
Write 6 to 10 terms (1 to 4 words, lowercase) that people searching this market also use: names of its segments and categories (the facts name some), kinds of products, technologies or buyers in it, and the close category names it belongs to. A term never merely repeats the market's name.

PART 3: LONGER SEARCHES
Write 12 searches (3 to 8 words, in the order a person types them) from people who already know the market and want one specific piece of it.
RULES for Part 3
1. Prefer the REAL SEARCHES: take a real phrase, remove any year, number or extra word that breaks these rules, keep its own words and give it the fact it fits. Write your own phrase only for a fact the real searches do not touch (one segment, region, kind of buyer or kind of change).
2. Each rests on one fact from the list above (give its id), so a section built from that fact could answer it. Spread the 12 across at least six different fact ids.
3. They are searches for information (what is happening, how big, how fast, who), never for prices, buying advice or vendor comparison.
4. Each is a noun phrase that fits inside a statement, with ordinary words (of, in, for, by, to) joining its nouns. Never a stack of keywords: no more than four nouns in a row.
5. Never the market's name with one word added. No placeholder or bracket. No year or number.
6. Never open with a question word (what, why, how, who, where, when, which).

OUTPUT: JSON in exactly this shape
{{"questions": [{{"intent": "<one of the kinds above>", "question": "<the question>"}}],
 "terms": ["<term>", "..."],
 "long_tail": [{{"keyword": "<the search>", "fact": "<fact id>", "why": "<one short clause: who searches this and why>"}}]}}"""

# ---------------------------------------------------------------- market-first chain: PUBLISHER POINTS
PUBLISHER_POINTS_SYSTEM = """You are an editor at Coherent Market Insights (CMI). You boil a guest article down to a few statements of what it shows or explains, so a CMI writer can open a market article with that subject as an example. You never carry over the guest article's statements about the size, growth or structure of a market. Respond with JSON only."""

PUBLISHER_POINTS_USER = """TASK: boil the guest article down to 4 to 6 background statements and one bridge sentence, for the opening of a CMI article on the market below.

INPUT
CONFIRMED MARKET: {market_name}

GUEST ARTICLE (title: {title}):
----- BEGIN GUEST ARTICLE -----
{body}
----- END GUEST ARTICLE -----

THE CLIENT'S PARAGRAPH (the post carries only its link, in the opening's own sentences; do not restate it):
{sponsor}

PURPOSE: the guest article's subject only sets the scene. The opening gives a professional reader new to the subject the background needed before the market is discussed, and a later section may borrow one short point. Readers have not read the guest article and need none of its specifics, so every statement must be understood without knowledge of its field.

RULES
1. Take from the article the background on its subject: what the activity is, who does it and why, why it matters to organisations, what has changed recently. Ignore what it says about the market itself and its technical detail (measurements, tool names, how-to steps, comparisons between tools).
2. Choose the 4 to 6 statements that best prepare such a reader for a discussion of the market, in the order that builds understanding: what it is, who does it and why, why it matters, what is changing. Choose by how well a statement sets context, never by how interesting or surprising it is.
3. Write each as one complete sentence of at most 30 words, third person (never "you"), formal and precise, understood alone and carrying all the background such a reader needs. Use the sector's standard term; where a professional outside the field would not know it, state what it means in the same sentence; leave out terms only a specialist in the guest article's field would use.
4. No point states the size, growth rate, share, segments, regions or vendors of any market or industry, and none is attributed to CMI or any other research firm.
5. Every number in a point is a number the guest article gives, used for what the article uses it for.
6. No point repeats the client's paragraph, names the client's company or website, or copies a sentence of the article.
7. No point holds a measurement, a tool name or a technical step.
8. "intro_angle" is one sentence saying what the guest article's subject is and why someone interested in it would want to know about the market. It is the bridge from the example into the market.

OUTPUT: JSON in exactly this shape
{{"intro_angle": "<one sentence>", "points": ["<point>", "..."]}}"""

# ---------------------------------------------------------------- market-first chain: the one EVIDENCE PREP call
# The three calls of the Evidence step's preparation (the publisher points, the search demand, the market search queries) as ONE
# call: each job keeps its own system role, its own prompt (rules, tests and answer shape, verbatim, so the three can never
# drift from the separate prompts the old chain still uses) and its own answer, under one key. Filled from
# publisher.prompt_fields, demand.prompt_fields and pipeline.search_query_fields plus section_targets.
EVIDENCE_PREP_SYSTEM = (
    "You are an analyst at Coherent Market Insights (CMI) and you do three separate jobs for one confirmed market in one "
    "answer. Each job below has its own role, inputs, rules and answer shape. Do each only from its own inputs and rules, as if "
    "the other two did not exist, and put its answer under its own key. Respond with JSON only.\n\n"
    "JOB 1 ROLE: " + PUBLISHER_POINTS_SYSTEM + "\n\n"
    "JOB 2 ROLE: " + SEARCH_DEMAND_SYSTEM + "\n\n"
    "JOB 3 ROLE: " + SEARCH_QUERIES_SYSTEM
)

def _evidence_prep_user(queries_prompt: str) -> str:
    return (
        "Three jobs follow. Each is a complete prompt of its own, ending with the JSON shape of its own answer.\n\n"
        "======== JOB 1 of 3: PUBLISHER POINTS (its answer goes under the key \"publisher\") ========\n\n"
        + PUBLISHER_POINTS_USER
        + "\n\n======== JOB 2 of 3: SEARCH DEMAND (its answer goes under the key \"demand\") ========\n\n"
        + SEARCH_DEMAND_USER
        + "\n\n======== JOB 3 of 3: MARKET SEARCH QUERIES (its answer goes under the key \"queries\") ========\n\n"
        + queries_prompt
        + "\n\n======== YOUR ANSWER ========\n\n"
        "Return ONE JSON object with exactly these three keys, each holding the object its own job describes in its own JSON shape: "
        "{{\"publisher\": <job 1's object>, \"demand\": <job 2's object>, \"queries\": <job 3's object: its \"queries\", "
        "\"source_groups\" and \"topic_terms\">}}"
    )


EVIDENCE_PREP_USER_NATURAL = _evidence_prep_user(SEARCH_SECTION_QUERIES_NATURAL_USER)
EVIDENCE_PREP_USER_TERSE = _evidence_prep_user(SEARCH_SECTION_QUERIES_TERSE_USER)


def evidence_prep_user() -> str:
    """The evidence-prep prompt of the active query style (config.QUERY_STYLE), read at call time."""
    return EVIDENCE_PREP_USER_TERSE if config.QUERY_STYLE == "terse" else EVIDENCE_PREP_USER_NATURAL

# ---------------------------------------------------------------- market-first chain: PLAN
PLAN_SYSTEM = """You are the planning editor at Coherent Market Insights (CMI). You plan a market article before it is written; a writer will use only what your plan assigns. Respond with JSON only."""

PLAN_USER = """TASK: Plan the article below: pick its headings, give each section one point, assign each fact to one section, and place the keywords. Do not write the article.

INPUT
CONFIRMED MARKET (also the primary keyword): {market_name}

GUEST ARTICLE SUBJECT (context only; it opens the post as an example):
{intro_angle}
GUEST ARTICLE POINTS (each may help open the post, or appear once later as a short example):
{points}

MOST SEARCHED QUESTIONS (real searches; "can head" names the one section whose job answers the question):
{questions}

REPORT FACTS (CMI's report on this market; each has an id and the sections it suits):
{report_facts}

NEWS EVIDENCE (recent, vetted; each has an id and the sections it suits):
{evidence}

THE TWO SUB-SEGMENTS:
{subsegments}

KEYWORDS
Secondary pool (key: the section it usually fits; most searched first, so prefer the earlier ones when they fit):
{secondary_pool}
Related terms: {terms}
Long-tail searches (each rests on one fact):
{longtails}

ARTICLE SHAPE (fixed): an opening from the guest article's subject, a short transition into the market, then these seven sections in this order, then an FAQ that code builds from the questions you do not use as headings.
1. report_context: the market's size and where it is heading.
2. trends: three trends, each a different growth driver of this market, backed by a statistic or a real-world instance about this market, and what it changes in demand, adoption, production or consumption.
3. segmentation: how the market divides: the segment types and the sub-segment names under each, and nothing else.
4. subsegment: the top two sub-segments of one segment split, each in detail.
5. country_us: the United States only. Another country or region never appears in it. A fact about one U.S. state belongs here, presented as part of the U.S. market.
6. key_players: who leads the market.
7. conclusion: what it all means. It gets no facts of its own, except an opportunity fact from the report.

RULES
1. Points. Give every section a "point": one line saying what the reader learns there. A point states only what that section's own facts support. Each point follows from the one before. Write the point as a short note (a phrase, not a finished sentence); the writer never copies it.
2. Question headings. Choose exactly 2 or 3 questions as headings, each for a different section its entry says it can head, preferring those your facts answer most specifically. If a size or growth question is answerable, it heads report_context. Use the question text exactly as given.
3. Other headings. Every other heading is a topic phrase of about three to eight words that names the section's topic and the market (full or short form): size and growth; the trend changing the market; how the market divides; one sub-segment; the U.S.; the leading companies; the outlook. It holds no figure, claim, ranking, keyword pile or report-stage label, and it is not a sentence or a question.
4. Assign each fact to one section only, from the ids listed. Counting is about each piece of evidence, not about each source: one source can supply several facts, and each fact is assigned to exactly one section. Two facts that make the same point count as one: assign the stronger.
5. Fill each section with its strongest facts, about three to five; trends takes up to nine. Use the strongest news evidence; leave out only what fits no section. A section with no good fact gets none and stays short.
6. {eligibility}
7. Required: size, forecast, growth rate and the leading and fastest-growing regions go to report_context; every split's category list goes to segmentation, names only, no figure, leader, share or reason; the leading category, its share and the report's reasons go to subsegment. Code adds any you leave out.
8. trends: name three trends, each its own entry in "trend_groups" with two or three facts: the report driver or opportunity it opens with, plus the dated news item that backs it. A news item goes to the one trend whose driver it backs. News about the wider industry backs no trend. The report's drivers are listed most important first: fs.drivers.0 and fs.drivers.1 each open their own trend (unless already used in another section). A trend's news item must be about that trend's driver; when no news item fits, give the trend none.
9. subsegment: name the two sub-segments in "sub_segments" ("split" is the segment type, "name" the category). When THE TWO SUB-SEGMENTS are given, copy exactly those two. Otherwise choose the top two categories of one split. Give this section only facts about those sub-segments or their split.
10. key_players: the point is about how the listed companies move the market, never about concentration, fragmentation or the list itself. The section names every company in its facts. A company's detail is a development a fact supplies (launch, partnership, acquisition, expansion), never an award or a change in its people.
11. country_us: give it every U.S. fact it may keep. With fewer than two, code builds it from the report's own facts.
12. Keywords. Secondary: 4 to 6 keys from the pool, at most one per section, each where one of that section's facts makes it fit. Long-tail: 2 or 3, each in a different section whose facts include the fact it rests on. Related terms: up to three per section where they fit, else empty.
13. Guest points. For the opening choose the 2 or 3 points that best tell a newcomer what the activity is, who does it, why it matters and what is changing; skip any only a specialist could follow. A point may also appear once as a short example in a market section, only if it makes that section's point clearer. Most articles need none or one.
14. Transition. A short note (at most 20 words, a phrase, not a finished sentence) naming why the guest subject belongs to this wider market. The writer never copies it. The opening and transition state no market fact.
15. Title. State to yourself the one change, force or direction the facts show most convincingly, and why. Write a title of about 50 to 65 characters (never over 70) that starts with or near the full market name as given (with "Market") and keeps only words that carry that point. No figure or year. List the fact ids it rests on in "title_basis".
16. Only report facts marked CMI are CMI's; present news as the development it reports, with its acting company named and no outlet named. A historical fact keeps its year.
17. Before answering, check: every id exists; no fact sits in two sections or two trend groups; no secondary key is used twice; exactly 2 or 3 headings are questions; every point is backed by its section's facts; every long-tail sits with its fact; every word of the title can be traced to "title_basis".

OUTPUT: JSON in exactly this shape (all seven sections, in the order above):
{{"title": "<title>", "title_basis": ["<fact id>"],
 "intro": {{"points": ["<guest point id>"]}},
 "transition": {{"point": "<short note>"}},
 "sections": [
  {{"sop": "report_context", "heading": "<heading>", "msq": "<question id or null>", "point": "<short note>", "facts": ["<id>"], "secondary": "<pool key or null>", "longtail": "<long-tail id or null>", "terms": ["<term>"], "snippet": "<guest point id or null>"}},
  {{"sop": "trends", "heading": "<heading>", "msq": "<question id or null>", "point": "<short note>", "facts": ["<id>"], "trend_groups": [{{"trend": "<the trend, in a phrase>", "facts": ["<id>"]}}, {{"trend": "<a second trend>", "facts": ["<id>"]}}, {{"trend": "<a third trend>", "facts": ["<id>"]}}], "secondary": "<pool key or null>", "longtail": "<long-tail id or null>", "terms": ["<term>"], "snippet": "<guest point id or null>"}},
  {{"sop": "segmentation", "heading": "<heading>", "msq": "<question id or null>", "point": "<short note>", "facts": ["<id>"], "secondary": "<pool key or null>", "longtail": "<long-tail id or null>", "terms": ["<term>"], "snippet": "<guest point id or null>"}},
  {{"sop": "subsegment", "heading": "<heading>", "msq": "<question id or null>", "point": "<short note>", "facts": ["<id>"], "sub_segments": [{{"split": "<segment type>", "name": "<category>"}}, {{"split": "<segment type>", "name": "<category>"}}], "secondary": "<pool key or null>", "longtail": "<long-tail id or null>", "terms": ["<term>"], "snippet": "<guest point id or null>"}},
  {{"sop": "country_us", "heading": "<heading>", "msq": "<question id or null>", "point": "<short note>", "facts": ["<id>"], "secondary": "<pool key or null>", "longtail": "<long-tail id or null>", "terms": ["<term>"], "snippet": "<guest point id or null>"}},
  {{"sop": "key_players", "heading": "<heading>", "msq": "<question id or null>", "point": "<short note>", "facts": ["<id>"], "secondary": "<pool key or null>", "longtail": "<long-tail id or null>", "terms": ["<term>"], "snippet": "<guest point id or null>"}},
  {{"sop": "conclusion", "heading": "<heading>", "msq": "<question id or null>", "point": "<short note>", "facts": ["<id>"], "secondary": "<pool key or null>", "longtail": "<long-tail id or null>", "terms": ["<term>"], "snippet": null}}
 ]}}"""

# ---------------------------------------------------------------- market-first chain: WRITE
WRITE_SYSTEM = """You are a senior market-research analyst at Coherent Market Insights (CMI), writing a market analysis article for CMI's own publication. Write in the formal register of a consulting report: precise, analytical, evidence-led, third person. The readers are professionals (strategy, investment, procurement, product teams). Use only the facts the prompt hands you; never invent a figure, a company detail or a source. Respond with JSON only."""

# The write prompt is assembled from three parts: TASK and INPUT, then the shared rule library (prompt_rules.py), then the post block by
# block, then the output format.
_WRITE_HEAD = """TASK: Write a market-analysis post about the market below, as an opening, a transition and the market sections, using only the listed facts.

INPUT
TITLE (final; do not change it): {title}
THE MARKET (the primary keyword): {market_name}
TODAY'S DATE: {today}
Below: the rules, then the post block by block (each with its facts, keywords and shape), then the output format. A block's shape never overrides a rule.

"""

_WRITE_POST = """
THE POST, BLOCK BY BLOCK
Three blocks in this order: OPENING (uses a guest article's subject as an example), TRANSITION into the market, MARKET SECTIONS. Never go back to an earlier block.

THE OPENING ({opening_limit}; a hard limit)
- Reader: a professional who has not seen the guest article and may not know its field. Put everything they need into the opening.
- The guest article's subject: {intro_angle}
- Context to draw on, in your own words, to explain what the activity is, who does it, why it matters and what is changing:
{intro_points}
{client_block}
- How to write it: start with the subject and why it matters to this market; build one step at a time. Name the thing again as the subject of a sentence that builds on the previous one, or join the two ideas with a connecting word. Spell out a term or acronym at first use and explain it briefly if an outsider would not know it. Omit measurements, tool names and technical steps only a specialist needs.
- The market's name: the post is about "{market_name}"; its full name must appear in the opening. {link_rule}
- Build the opening as: {opening_shape}
- The opening states no market fact (no size, growth, share, segment or vendor).
- Never restate a point, list or phrase already given earlier in the opening; each sentence adds something new.

THE TRANSITION (about {transition_words} words, one or two short paragraphs, no heading; at least {transition_floor} words)
- It must do (a note; write the idea in your own sentences, never its words): {transition_point}
- Never repeat a sentence or phrase of the opening; the transition's first sentence says something the opening did not.
- State what the market comprises (what is bought, by whom, why), tie it to the need the opening described, then lead into the first market section. Do not repeat the opening or start stating market facts.

THE MARKET SECTIONS (in this order; each heading is given and final)
{sections}

"""

_WRITE_TAIL = """
OUTPUT
Checklist: all seven sections present in order with their given headings and real text; the opening names the market within its first 100 words and carries each link once; every figure comes from a listed fact; every assigned keyword and long-tail phrase sits in its section; no fact appears twice.

Return JSON in exactly this shape:
{{"intro": {{"paragraphs": {intro_shape}}},
 "transition": {{"paragraphs": ["<transition paragraph>"]}},
 "sections": [
  {{"sop": "<section tag>", "heading": "<the given heading>", "paragraphs": ["<paragraph>"]}}
 ]}}
One object per market section, in the given order; its "paragraphs" follow the SHAPE given for it."""

WRITE_USER = _WRITE_HEAD + prompt_rules.render() + _WRITE_POST + _WRITE_TAIL

# One small call that writes a single market section the main write left empty (or whose text the backstops removed). It reuses the
# section's own block from the write prompt (heading, purpose, facts, keywords, SHAPE), so the voice and the figure rules are the
# main prompt's, and it is the only refill: a section still empty after it is built in code from the fact sheet.
REFILL_USER = """TASK: Write ONLY the "{sop}" section of a market analysis article titled "{title}" about the {market_name}. Today's date is {today}. The article's other sections are headed: {other_headings}.

RULES
1. Write in formal market-research language: third person, precise, analytical, complete sentences.
2. Use only the facts listed in the block below. State a figure only where a listed fact states it, unchanged. Never invent a figure, company detail or source.
3. Where facts are few, reason from them (what they mean for buyers and providers in this market) and add no fact.
4. Write the full market name "{market_name}" at least once.
5. Never write about the writing itself, the facts, the sources, the plan or what is missing; add no placeholder, editor note or bracketed text.
6. Name no research firm. Where a fact names an outside source, name that source in the first sentence that uses its figure.

{block}
{extra}
OUTPUT: Return JSON in exactly this shape, the "paragraphs" following the SHAPE above:
{{"paragraphs": ["<paragraph>"]}}"""

# ---------------------------------------------------------------- market-first chain: FAQ (MSQs)
FAQ_MSQ_SYSTEM = """You are an editor at Coherent Market Insights (CMI) answering questions people type into Google or an AI assistant about one market. Answer only from the facts given for each question; if they hold no answer, drop the question. Respond with JSON only."""

# The FAQ answer prompt: TASK and INPUT, then the answer rules, then the shared rules from prompt_rules.py, then the output.
_FAQ_HEAD = """TASK: Answer each question below directly, in one or two sentences, using only the facts listed under it.

INPUT
THE MARKET: {market_name}
TODAY'S DATE: {today}

{question_blocks}

RULES: ANSWER SHAPE
1. Answer in the first words. If the facts hold no figure, stay qualitative; never invent one.
2. One or two sentences, 40 to 60 words in all. No product launches, dated examples or news: the market-level answer only. Company names appear only when the question asks about companies and its facts list them.
3. Answer the question's own topic. A fact that is only loosely related (another technology, region or company) never fills an answer: if the facts do not truly answer the question, leave its answer empty.
4. Every answer stands alone. Its first sentence names its subject in full (the market, the segment, the region) and never opens on a pointing word ("This", "That", "It", "Its", "These"). Every sentence is complete.
5. State a rate or size by its figure, period and unit. A growth question gets the rate and its period first; a leading-region question names the leading region and its share before the fastest-growing region.
6. List only the segment types, regions or companies given in that question's facts; never add one.

RULES: FACTS AND SOURCES
1. Use only the facts listed for that question: no figure, year, company detail or claim they do not support. Never explain what you were not given.
2. State each fact plainly as the market's own fact. Never write "according to Coherent Market Insights", "according to CMI" or "the report", and name no other source. A historical fact keeps its year and is never presented as current.
3. Write in your own words: never reuse a run of eight or more words from a fact. Correct a spelling slip a fact carries.

RULES: NO REPEATS
1. One piece of evidence, one answer. No fact is used in more than one answer, and two answers never carry the same fact in different words. When two questions fit one fact, give it to the question it answers best and answer the other from its other facts, or leave it empty.

"""
_FAQ_TAIL = """
OUTPUT: JSON in exactly this shape, one entry per question above, in the same order. "answer" is empty only when the facts cannot answer the question.
{{"faq": [{{"question": "<the question, word for word as given>", "answer": "<1-2 sentences, 40-60 words>"}}, ...]}}"""

# The FAQ answer's word ceiling: the prompt asks for 40 to 60 words, faqs trims to it and checks flags past it.
FAQ_ANSWER_MAX_WORDS = 60

FAQ_MSQ_USER = (_FAQ_HEAD + prompt_rules.render(groups=("ANALYSIS",), only=("positive",))
                + prompt_rules.render(groups=("LANGUAGE",), only=("voice", "grammar", "continuity", "active", "filler", "sentences")) + _FAQ_TAIL)


# ---------------------------------------------------------------- canvas: the editor highlights words in the finished draft and asks for a change
CANVAS_SYSTEM = WRITE_SYSTEM + """

In this task an editor has highlighted a passage of the finished draft and tells you what to change. Redraft only that passage, in the voice of the text around it, under the same rules as the original draft. Respond with JSON only."""

CANVAS_USER = """TASK: Redraft the part of the article the editor is working on, as the editor's instruction asks.

INPUT
THE ARTICLE: "{title}"
THE MARKET: {market_name}
TODAY'S DATE: {today}
Sections, in order: {headings}

THE WHOLE ARTICLE AS IT STANDS (read-only):
{article}

THE PART THE EDITOR IS WORKING ON ({section_label}). {selection_note}
{section_text}

{neighbours}

{block}

ALL OTHER FACTS AND EVIDENCE (each may be used where it fits; the name in brackets is never written):
{other_facts}

WHAT THE ARTICLE ALREADY USES (worked out in code; trust it over your own reading):
{coverage}

THE GUEST ARTICLE'S POINTS (context):
{points}
{client}
THE EDITOR'S INSTRUCTION (verbatim; follow it unless a rule below forbids it):
{instruction}

WHAT YOU RETURN
{scope_rule}
{retry}
RULES
1. Markers. A marker is text in double square brackets ([[CMI_LINK:...]], [[CLIENT_LINK:L1|...]], [[SPONSOR_PARAGRAPH]]). Return every marker in the part once, unchanged, and add none. Drop a [[CMI_LINK:...]] only if the instruction asks to remove the link.
2. Figures. A figure appears only if a listed fact states it, or the instruction gives it. Never invent, round or estimate one, and add no company detail, date or claim without a listed fact. Print no figure that WHAT THE ARTICLE ALREADY USES lists as printed outside this part; print each figure once within the part and refer back to it in words.
3. Unsupported requests. If the facts cannot support what the instruction asks, leave it out and say so in "note". The text never mentions facts, evidence, a missing figure or what you could not do. When nothing supportable can be added, return the marked text unchanged.
4. Sources. Name no outside source. CMI's own analysis may be credited in the wording the draft already uses. Never name or promote the client; its link words stay as they are.
5. Fit. Match the neighbouring sentences in tense, spelling and register; keep the order logical; leave no reference to a sentence you removed.
6. Return the "replacement" text only: no quotation marks, no explanation, no ⟦SEL⟧ tags.
7. Open requests ("add anything missed", "add more data", "back this up", "beef it up"). Work in the news evidence listed as not in the article yet, and listed facts the article states nowhere, that belong to this part's subject. THIS SECTION'S FACTS are the first choice, not a limit: an item fits wherever its subject belongs (company news with the companies, a U.S. development with the United States, a segment development with its segment). Never restate what another section gives. Keep every fact sentence already in the part unless asked to cut it. When nothing unused fits, return the text unchanged and say in "note" what is covered.
8. The articles carry favourable developments only: never add a setback (an investigation, lawsuit, fine, loss, delay or closure) unless the instruction asks for it.
9. "note" is for the editor: one or two plain sentences on what you could not do and why, naming the items left out. It never describes what you added or changed, and never mentions the plan, fact lists, section shape, word limits, ids or these rules. It never says an item is or is not in the article other than as WHAT THE ARTICLE ALREADY USES says. When you did everything asked, "note" is an empty string.
{rules}
OUTPUT: JSON in exactly this shape:
{{"replacement": "<the text as described under WHAT YOU RETURN>", "note": "<what you could not do and why (rule 9), or an empty string>"}}"""

CANVAS_RULE_SELECTION = ('Return "replacement": the text that replaces EXACTLY the words between ⟦SEL⟧ and ⟦/SEL⟧ and nothing else. '
                         'The words around the marks stay, so your text must join them into correct, complete sentences.')
CANVAS_RULE_PARAGRAPH = ('Return "replacement": the whole paragraph containing the marks, rewritten as one paragraph as the instruction asks. '
                         'The marks only show where the editor was looking. The part\'s other paragraphs stay; never copy their sentences into this one.')
CANVAS_RULE_SECTION = ('Return "replacement": every paragraph of the part above, rewritten as the instruction asks, separated by one blank line. '
                       'A line starting with "### " is a sub-heading and comes back exactly as it is, in place.')


MARKET_PICK_SYSTEM = """You choose a market name for a market-research article. You are given a list of market names that research firms really publish reports under. Work only from that list.

Rules:
- Pick "own_market" ONLY from the numbered list: the name whose subject is closest to what the client sells.
- Pick "candidate_markets": 4 to 8 names from the list that fit what the client sells, with own_market first.
- Never invent, merge, shorten or edit a name. Copy each name exactly as listed.
- If no name in the list fits what the client sells, return "own_market" as an empty string and an empty candidate_markets list.
- Output only JSON: {"own_market": string, "candidate_markets": [string]}"""

MARKET_PICK_USER = """WHAT THE CLIENT SELLS: {client_offer}

REJECTED MARKET NAME (no research firm publishes a report under it): {rejected}

MARKET NAMES THAT RESEARCH FIRMS PUBLISH (with how many firms use each):
{pool}

Pick the own_market and the candidate_markets from this list only."""
