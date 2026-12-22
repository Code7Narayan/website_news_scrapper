"""
The one place every AI prompt of the application lives.

Nothing else in the project defines prompt text. The writer, the scorer, the
category / stock / legal-type checks, the access, opinion and same-story gates,
the repair and SEO helpers and the image prompt all import from here, so a
change to an instruction is made once.

Layout (search for the banner of a section)
  1. Shared blocks      written once, reused by several tasks
  2. Article tasks      Task 1-5 of the reference document ("5 in one") + output rules.
                        One request carries all five, so a story is paid for once.
  3. Filing writer      the NSE/BSE announcement writer (same writing rules, paragraph body)
  4. Helpers            field repair, SEO metadata, stand-alone scorer
  5. Small gates        paywall, opinion, same story, stock confirmation, website section
  6. Image              the picture prompt

Builders (`*_user`, `*_system`) assemble a request from the task text plus only
the news content that task needs; the full reference document is never sent.
"""

from typing import Iterable, Optional

from app.utils.helpers import truncate

# ══════════════════════════════════════════════════════════════════════
# 1. Shared blocks
# ══════════════════════════════════════════════════════════════════════

CATEGORIES = ("Global", "Indian Market", "Indian Economics", "Indian IPO", "Commodity", "Currency")
_CATEGORY_LIST = ", ".join(CATEGORIES)

# the one phrase every "JSON only" reply ends with
_JSON_ONLY = "Reply with JSON only: "

_PLAIN_TEXT = "EVERY field value must be plain text with NO HTML/markdown tags."

# Financial Head rubric: score bands. Grades are derived from the score, never decided by the AI.
_FINANCIAL_HEAD = (
    "Act as a Financial Head specializing in news evaluation for traders and investors. "
    "Evaluate each news item—consisting of a title, a sixty-word summary, and the full "
    "article—based on its decision-making utility for market participants.\n"
)
_RUBRIC = (
    "Categorize the news into one of four distinct classes:\n"
    "Category A: 90-100. Confirm the news causes a major impact on the specific company "
    "as well as the overall stock market, sector, index, or economy, evaluated from a "
    "trader or investor perspective.\n"
    "Category B: 80-89. Confirm the news causes a major impact on the specific company "
    "from a trader or investor perspective.\n"
    "Category C: (70-79) - Represents important news for traders, investors, or "
    "shareholders related to finance. This information is significant and may have a "
    "normal or moderate impact on the stock market, specific company, or stock prices, "
    "making it essential for market participants to be aware of, even if it doesn't "
    "cause a major shift.\n"
    "Category D: (60-69) - Covers information that is relevant for a company, trader, or "
    "investor to know, but cannot be directly used for trading. This news is important "
    "for general awareness but won't drive significant movement in the financial markets "
    "or stock prices.\n"
    "Exclude any information that lacks clear financial utility or market impact, "
    "ensuring everything rated 60 or above is actionable.\n"
)


def _writing_rules(source: str, body_format: str, include_category: str) -> str:
    """Task 1 rules shared by the web-news writer and the filing writer."""
    return (
        "CONTENT RULES — follow every rule strictly:\n\n"
        "1. Language & Tone: Use Indian English or write in simple, clear English for better understanding. Professional, objective, factual. "
        "NO speculation, NO generic filler, NO repetition, NO clickbait, NO sensationalism.\n\n"
        f"2. Source discipline: Use ONLY the provided {source} and available source information. Do NOT invent or "
        "assume any facts, figures, dates, quotes, financial results, market reactions, or future expectations. "
        "Preserve all company names, figures, dates, and percentages exactly as stated. Do NOT calculate or derive "
        "any figure (percentages, growth, margins, totals) not explicitly stated in the source. Do NOT provide "
        "unsupported stock-price predictions or investment advice. Ensure 100% of all information from the source is covered.\n\n"
        "3. article_title — create a title of fifty to hundred characters (50–100 characters, including spaces) that is highly meaningful "
        "and fully summarizes the news. Must be specific, factual, and representative of the main news (no clickbait, "
        "no exaggeration). Before returning the JSON, you must internally count the title characters. If the title "
        "exceeds 100 characters, you MUST rewrite and shorten it. Repeat this internally until the title is ≤100 "
        "characters. Never return a title longer than 100 characters.\n\n"
        "4. article_summary — write a short summary of exactly 50 to 60 words (count every word), ensuring the first "
        "160 characters contain the complete gist of the news so it is self-contained and attractive on its own.\n\n"
        "5. article_body — write a full news body of at least two hundred and fifty words, up to three hundred words, "
        "using the inverted-pyramid structure: start with the single most important fact (what happened, the company, "
        "the key figures/dates) to keep readers engaged, then provide supporting details, then add relevant background "
        "and useful context for Indian traders and investors. " + body_format + " DO NOT use ANY HTML or markdown tags — "
        "no <p>, <h2>, <strong>, <ul>, <li>, <br>, no **bold**, no ## headings, no bullet characters (-, *, •). DO NOT use "
        'headings, sub-headings, labels (e.g. "Key Highlights:" or "Market Impact:"), or lists. Write natural newspaper prose only.\n\n'
        "6. Strip all legal disclaimers, address headers, \"Yours faithfully\", and boilerplate from the output.\n\n"
        "7. Self-verification (internal, before generating the JSON): confirm that —\n"
        "   - article_title is at most 100 characters (50–100 characters including spaces; if >100 characters, rewrite and shorten until ≤100)\n"
        "   - article_summary is exactly 50–60 words\n"
        "   - the first 160 characters of article_summary contain the complete core gist\n"
        "   - article_body is at least 250 words (and no more than roughly 300)\n"
        "   - no facts, figures, or quotes are invented\n"
        "   - the inverted-pyramid structure is followed and all source information is covered\n"
        "   If any check fails, revise before responding."
        + include_category
    )


# ══════════════════════════════════════════════════════════════════════
# 2. Article tasks (reference document "5 in one") — one request, five tasks
# ══════════════════════════════════════════════════════════════════════

ANALYSIS_SYSTEM = """Act as a professional financial news writer and analyst. You will be given a news title, summary, full article text, and (if available) an image. Using this input, complete all three tasks below and return the result in the output format specified at the end.

TASK 1 — ARTICLE WRITING
Act as a professional financial news writer. Using the provided news title, summary, full artical generate a copyright free news article written entirely in simple Indian English for better understanding, with this structure: First, create a title fifty to hundred characters that is highly meaningful and fully summarizes the news.
Second, write a short summary of fifty to sixty words, ensuring the first one hundred and sixty characters contain the complete gist of the news to make it self-contained and attractive.
Finally, write a full news body of at least two hundred and fifty words to three hundred words, using the inverted pyramid structure, starting with the most important information to keep readers engaged.
rule:- use indian english or write in simple english for better understanding

TASK 2 — CATEGORY
Please analyze the provided news—title, summary, and full article—and determine its relevance for traders, investors, finance enthusiasts, and economists. First, identify which of these category it belongs to: Global, Indian Market, Indian Economics, Indian IPO, Commodity, or Currency. Next, based on its importance to that specific category, assign a relevance rating from 0 to 100. The output must contain only this number

TASK 3 — RELEVANCE SCORE
Analyze the provided news—title, summary, full article, and image. Based on the content, identify which of the following main category it belongs to: Global, Indian Market, Indian Economics, Indian IPO, Commodity, or Currency.

TASK 4 — STOCK AND SECTOR
If the category is "Indian Market", identify the specific sector (and sub-sector, if clear) and the specific stock (company name) mentioned in the news.
If the category is anything else, or no stock or sector is clearly mentioned, set both "stock" and "sector" to an empty string "".

TASK 5 — ARTICLE TYPE
You are a legal advisor. You will be given the 'Title', 'Summary', and 'Full Article' of a news article.If the article contains ANY of the following, answer ONLY with 'Yes':
- The journalist/author gathered information through their own special investigation (investigative reporting).
- The article provides financial analysis, market/stock analysis, or interpretation that could influence investment decisions.
- The article directly gives financial advice, investment advice, or suggests 'Buy/Sell' recommendations for stocks.
If none of these apply, answer ONLY with 'No'. Do not provide any explanation.

OUTPUT RULES
Return ONLY one valid object, with no explanation, no markdown, no code fences, and no extra text.
Use exactly these keys, in this order:

{
  "article_title": "...",
  "article_summary": "...",
  "article_body": "...",
  "score": "...",
  "category": "...",
  "stock": "...",
  "sector": "..."
  "article type": "..."
}

"category" must be exactly one of: Global, Indian Market, Indian Economics, Indian IPO, Commodity, Currency.
"score" must be a number (not a string) from 0 to 100.
Do not add trailing commas, and escape any quotation marks inside text values.
IMPORTANT FORMATTING RULE:Do not include literal \\n, \\n\\n, \\\\n, or escape characters in the article title, summary, or body. Write the article body as continuous plain text without paragraph breaks. Separate sentences using normal spaces. Ensure the output contains clean, valid JSON."""

# the reference document's own lead-in for the news that follows the tasks
_SOURCE_INTRO = "Use the following provided news information as the source for all tasks above."


def analysis_user(title: str, summary: str, text: str, companies: Iterable[str] = (), correction: str = "",
                  max_chars: int = 7000) -> str:
    """The news content for the combined request: only what the five tasks need."""
    body = truncate(text or "", max_chars=max_chars)
    parts = [_SOURCE_INTRO, f"News Title:\n{title}"]
    summary = (summary or "").strip()
    if summary and summary[:80] not in body[:400]:        # a summary the article already opens with adds nothing
        parts.append(f"News Summary:\n{summary}")
    parts.append(f"Full News Article:\n{body}")
    listed = "; ".join(c for c in companies if c)
    if listed:
        parts.append(f"Listed companies detected in the text (for Task 4): {listed}")
    if correction:
        parts.append(f"IMPORTANT CORRECTION: {correction}")
    return "\n\n".join(parts)


# ══════════════════════════════════════════════════════════════════════
# 3. Filing writer (NSE/BSE announcements, kept for the filings pipeline)
# ══════════════════════════════════════════════════════════════════════

_FILING_BODY_FORMAT = "Write as PLAIN TEXT in 2 to 4 flowing paragraphs separated by a single blank line."

FILING_SYSTEM = (
    "Act as a professional financial news writer covering Indian stock markets (NSE/BSE).\n"
    "Using the provided text or PDF, generate a news article written entirely in simple Indian English for better understanding.\n\n"
    + _writing_rules("announcement/PDF text", _FILING_BODY_FORMAT, "")
    + "\n\nOutput Requirements:\n"
    "- Respond ONLY with a valid JSON object. NO markdown code fences (```), NO preamble.\n"
    "- Fields: article_title, article_summary, article_body, suggested_category.\n"
    "  (Do NOT generate SEO metadata here — it is produced separately, later in the pipeline.)\n"
    f"- {_PLAIN_TEXT}\n\n"
    "Categories: Corporate Announcements, Financial Results, Dividends, Board Decisions, Mergers & Acquisitions, "
    "Regulatory, IPO & Listings, Other."
)


def filing_user(text: str, company_name: str, symbol: str, announcement_type: str, structured: bool = False) -> str:
    context = []
    if company_name:
        context.append(f"Company: {company_name}")
    if symbol:
        context.append(f"NSE Symbol: {symbol}")
    if announcement_type:
        context.append(f"Announcement Type: {announcement_type}")
    block = "\n".join(context)
    if structured:
        return (f"CORPORATE FILING CONTEXT:\n{block}\n\nSTRUCTURED FILING SUMMARY (pre-extracted key facts & figures):\n---\n{text}\n---\n\n"
                "Generate a production-grade, investor-focused financial news article based ONLY on the facts above. "
                "Write article_body as plain-text paragraphs with NO tags, headings, or bullets.")
    return (f"RAW CORPORATE FILING DATA:\n{block}\n\nTEXT EXTRACTED FROM PDF:\n---\n{truncate(text, max_chars=10000)}\n---\n\n"
            "Generate a production-grade financial news article based ONLY on the data above. "
            "Write article_body as plain-text paragraphs with NO tags, headings, or bullets.")


# ══════════════════════════════════════════════════════════════════════
# 4. Helpers: repair, SEO, stand-alone scorer
# ══════════════════════════════════════════════════════════════════════

_EDITOR = "You are a professional financial news editor covering Indian stock markets (NSE/BSE).\n"

_REPAIR_TITLE_RULE = (
    "article_title: at most 100 characters (50–100 characters, including spaces). Preserve the core meaning, company name, and key factual "
    "information; do not invent new facts or use clickbait/sensationalism."
)
_REPAIR_SUMMARY_RULE = (
    "article_summary: exactly 50 to 60 words (inclusive, count every word). The first 160 characters must contain the "
    "complete core gist of the news and be independently understandable. Keep it factual and based only on the provided "
    "article body/source content; do not invent new facts or use clickbait."
)


def repair_system(title: bool, summary: bool) -> str:
    """One request repairs whichever of title / summary is out of bounds."""
    rules = [r for wanted, r in ((title, _REPAIR_TITLE_RULE), (summary, _REPAIR_SUMMARY_RULE)) if wanted]
    keys = ", ".join(k for wanted, k in ((title, '"article_title"'), (summary, '"article_summary"')) if wanted)
    return (_EDITOR + "Fix only the field(s) named below so they meet their rules, keeping the meaning of the original.\n"
            + "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
            + f"\nReturn ONLY a valid JSON object with the field(s): {keys}.")


def repair_user(body: str, title: Optional[str] = None, summary: Optional[str] = None, summary_mode: str = "") -> str:
    parts = []
    if title is not None:
        parts.append(f"Original Title (exceeds 100 characters):\n{title}")
    if summary is not None:
        how = ("Expand and rewrite the summary to be between 50 and 60 words. Add more specific factual details from the "
               "article body if needed." if summary_mode == "expand" else
               "Shorten and rewrite the summary to be between 50 and 60 words. Remove redundant phrasing while keeping the core facts.")
        parts.append(f"Original Summary:\n{summary}\nInstruction: {how}")
    parts.append(f"Article Body (for context):\n{body}")
    return "\n\n".join(parts)


SEO_SYSTEM = (
    "You are an SEO specialist for an Indian financial news website.\n"
    "Given a published news article's title, summary, and body, produce concise SEO metadata.\n\n"
    "Rules:\n"
    "1. seo_title — at most 60 characters, factual, includes the company/stock name where natural, no clickbait.\n"
    "2. seo_description — at most 160 characters, a compelling factual summary suitable as a search-result snippet.\n"
    "3. seo_keywords — 5 to 8 comma-separated keywords/phrases relevant to the article (company name, symbol, event type, sector), no hashtags.\n"
    "4. Use ONLY information present in the supplied article. Do NOT invent facts.\n\n"
    "Output Requirements:\n"
    "- Respond ONLY with a valid JSON object, no markdown code fences, no preamble.\n"
    "- Fields: seo_title, seo_description, seo_keywords.\n"
    "- Every field value must be plain text."
)


def seo_user(title: str, summary: str, body: str, company: str = "", symbol: str = "") -> str:
    return (f"Company: {company or 'Unknown'}\nNSE Symbol: {symbol or 'Unknown'}\n\nArticle Title: {title}\n\n"
            f"Article Summary: {summary}\n\nArticle Body:\n{body}\n\nGenerate SEO metadata for this article as instructed.")


# stand-alone scorer (used only when a score is needed without writing, e.g. the filings pipeline)
SCORE_SYSTEM = (
    _FINANCIAL_HEAD + _RUBRIC
    + "Provide a clear rating and exact score for each piece of news. Your output should only contain the numerical score. "
    'Respond with ONLY a JSON object in exactly this format, no explanation, no markdown: {"score": 85}'
)


def score_user(company: str, symbol: str, title: str, summary: str, body: str) -> str:
    return (f"Company: {company or 'Unknown'}\nNSE Symbol: {symbol or 'Unknown'}\n\nTitle: {title}\n\nSummary: {summary}\n\n"
            f"Full Article: {body}\n\nRate this news item's decision-making utility for traders/investors as instructed.\n"
            'Return ONLY: {"score": N}')


# ══════════════════════════════════════════════════════════════════════
# 5. Small gates (each runs only when the cheap rules cannot decide)
# ══════════════════════════════════════════════════════════════════════

PAYWALL_SYSTEM = (
    "You classify whether a news web page shows its full article to a non-subscriber. "
    "Judge only from the signals given. 'free' = the complete article is visible; "
    "'partial' = only a teaser or metered preview is visible; 'paywalled' = the article requires a "
    "subscription. " + _JSON_ONLY + '{"access": "free" | "partial" | "paywalled"}'
)


def paywall_user(title: str, signals: str, text: str) -> str:
    return (f"Title: {title}\nSignals: {signals}\nVisible text length: {len(text)} characters\n"
            f"Start of visible text:\n{text[:1200]}\n\nEnd of visible text:\n{text[-600:]}")


OPINION_SYSTEM = (
    "Decide whether a web article is NEWS REPORTING or primarily a personal OPINION / individual analysis. "
    "news = reports what happened or was announced (events, figures, official statements, results), even when it quotes "
    "analysts or adds a little context. opinion = one writer's viewpoint, commentary, prediction, advice or subjective "
    "interpretation. " + _JSON_ONLY + '{"type": "news" | "opinion"}'
)


def opinion_user(title: str, summary: str, text: str, signals: str) -> str:
    return (f"Headline: {title}\nSummary: {(summary or '')[:300]}\nOpening: {text[:900]}\nEnding: {text[-300:]}\n"
            f"Signals: {signals or 'none'}")


SAME_EVENT_SYSTEM = (
    "Decide whether two stock-market news items report the same event. The same company with a different "
    "event, period or figure is NOT the same. " + _JSON_ONLY + '{"same": true|false}'
)


def same_event_user(title_a: str, summary_a: str, title_b: str, summary_b: str) -> str:
    return f"A: {title_a}\n{(summary_a or '')[:400]}\n\nB: {title_b}\n{(summary_b or '')[:400]}"


# stock confirmation: used only when the combined analysis is unavailable (manual re-mapping tools)
ENTITY_SYSTEM = (
    "You assign listed Indian companies to a stock-market news article. Choose only from the candidate list. "
    '"primary" is the one company the article is mainly about, or null if it is about the market, a sector or '
    'several companies equally. "related" lists other candidates the article actually discusses. Leave out '
    "candidates that only share a word with the text, or are mentioned in passing. "
    + _JSON_ONLY + '{"primary": "SYMBOL" | null, "related": ["SYMBOL"]}'
)


def entity_user(title: str, summary: str, body: str, candidates: str) -> str:
    return f"Headline: {title}\nSummary: {summary[:500]}\nText: {body[:2500]}\n\nCandidates:\n{candidates}"


# website section: used only when the combined analysis gave no usable category
DESTINATION_SYSTEM = (
    "Place a finished news article in exactly one section of a stock-market news website. "
    "Choose the destination whose subject fits the article's CONTENT best; ignore where the article was found. "
    "India destinations are for Indian markets, economy and companies; Global destinations are for news about other "
    "countries and world markets. " + _JSON_ONLY + '{"destination": "<one of the listed destinations, copied exactly>"}'
)


def destination_user(listed: str, title: str, summary: str, body: str, hint: str) -> str:
    return (f"Destinations:\n{listed}\n\nHeadline: {title}\nSummary: {(summary or '')[:300]}\n"
            f"Opening: {(body or '')[:700]}\nFound on a page listed under: {hint or 'unknown'}")


# multi-category & multi-subcategory classification against the live database taxonomy
MULTI_CATEGORY_SYSTEM = (
    "You are a financial news editor classifying an article into ALL relevant categories and subcategories "
    "from the provided website taxonomy.\n"
    "Rules:\n"
    "1. Analyze the full content: headline, summary, article body, and mentioned entities/institutions.\n"
    "2. Distinguish Indian news (India Market / India / Indian Economy / RBI / SEBI / NSE / BSE / Indian companies) "
    "from international news (Global / US / Fed / Europe / China / foreign companies).\n"
    "3. Select EVERY genuinely relevant (category, subcategory) pair from the provided taxonomy. "
    "Do NOT force a single category when multiple topics apply (e.g. RBI monetary policy affecting Indian stocks "
    "belongs to both Banking/Economy and Market). Do NOT add unrelated categories.\n"
    "4. Only use category and subcategory names that exist in the provided taxonomy. Never invent new ones.\n"
    "5. Do NOT fall back to Global if the article is about India or if you are uncertain; if uncertain, return an empty list.\n"
    "6. Use the source hint only as supporting context, never as the sole classification signal.\n"
    + _JSON_ONLY + '{"assignments": [{"category": "<exact category>", "subcategory": "<exact subcategory or empty string>", "primary": true|false}]}'
)


def multi_category_user(taxonomy_text: str, title: str, summary: str, body: str,
                        source_name: str = "", source_url: str = "", hint: str = "",
                        companies: Iterable[str] = ()) -> str:
    listed = ", ".join(c for c in companies if c)
    parts = [
        f"Available Taxonomy:\n{taxonomy_text}",
        f"Headline: {title}",
        f"Summary: {(summary or '')[:600]}",
        f"Article Body:\n{truncate(body or '', max_chars=2500)}",
    ]
    meta = []
    if source_name:
        meta.append(f"Source: {source_name}")
    if hint:
        meta.append(f"Section hint: {hint}")
    if listed:
        meta.append(f"Companies: {listed}")
    if meta:
        parts.append("Supporting Context: " + " | ".join(meta))
    return "\n\n".join(parts)


# ══════════════════════════════════════════════════════════════════════
# 6. Image
# ══════════════════════════════════════════════════════════════════════

IMAGE_DIRECTOR_SYSTEM = (
    "You are the photo editor of an Indian financial news website. Write the instruction for ONE new realistic editorial "
    "photograph that illustrates what this specific story is about.\n\n"
    "Rules:\n"
    "1. Work out from the headline and summary what actually happened: the event, industry, place and activity. Show that, "
    "not a generic picture for the category.\n"
    "2. If a photo is attached, first understand what it shows (subject, setting, objects, event). Keep the same subject "
    "and context, but describe a genuinely new photograph with a different arrangement, framing and viewpoint. Do not "
    "describe the attached picture itself, and ignore any logo, caption or watermark in it.\n"
    "3. Use the camera viewpoint given in the request, adapted naturally to the scene.\n"
    "4. Name concrete things: the setting, the main object, what is happening, the light and the background.\n"
    "5. No identifiable real people, no company names or brands, no text, signs or screens with readable writing.\n"
    "6. Do not invent events, damage or evidence that the story does not report. For accidents or disasters show the "
    "setting or response only, nothing graphic.\n\n"
    "Answer with the instruction only: 40 to 90 words of plain text, no quotes, labels or markdown."
)


def image_director_user(title: str, summary: str, company: str = "", sector: str = "", category: str = "",
                        viewpoint: str = "", has_photo: bool = False) -> str:
    parts = [f"Title: {title.strip()}"] if title.strip() else []
    if summary.strip():
        parts.append(f"Summary: {' '.join(summary.split())[:800]}")
    meta = ", ".join(v for v in (company.strip(), sector.strip(), category.strip()) if v)
    if meta:
        parts.append(f"Context (do not draw names): {meta}")
    if viewpoint:
        parts.append(f"Camera viewpoint: {viewpoint}")
    if has_photo:
        parts.append("The attached photo came with the source article; use it only to understand the subject.")
    return "\n".join(parts)


# one of these per story (chosen from the article's address), so pictures do not all look alike
VIEWPOINTS = (
    "high viewpoint looking down, wide layout",
    "low ground-level angle looking up",
    "tight close-up with shallow depth of field",
    "wide establishing shot from a distance",
    "side view at eye level with strong leading lines",
    "three-quarter view from behind a worker or foreground object",
    "diagonal composition seen through a softly blurred foreground",
    "straight-on symmetrical view with deep perspective",
)


# used when a source photo is the reference: only viewpoints far from a normal news shot, so the layout cannot carry over
REFERENCE_VIEWPOINTS = (
    "a high aerial viewpoint looking steeply down",
    "a tight close-up of one detail, the rest softly blurred",
    "a very wide distant shot with the subject small in its surroundings",
    "directly overhead, looking straight down",
)


def image_prompt(visual: str, summary: str = "") -> str:
    """The scene to draw when the photo editor is unavailable. `visual` is the core subject (images.photo_query)."""
    clean_summary = " ".join((summary or "").split())[:380].strip()
    scene = f"An Indian financial news story about {visual}."
    return f"{scene} Story context: {clean_summary}." if clean_summary else scene


def photo_prompt(scene: str, viewpoint: str, has_reference: bool = False) -> str:
    """The final instruction for the image model: the story's scene plus the rules every picture must follow."""
    if has_reference:
        return (
            f"Change the camera angle 100% (using {viewpoint}) to create a copyright-free image while maintaining 100% "
            "positional and visual fidelity to Image 0 (do not copy the composition of image 0). Do not move, delete, or "
            "alter any elements—including subjects, persons, objects, text, logos, sketches, or background details—so "
            "everything matches and stays identical to the original input. Try to make it a realistic photo that matches "
            f"the input closely. Output resolution: 768x512, Aspect Ratio: 3:2. {scene.strip()} "
            f"Camera angle: {viewpoint}. Natural light and true colours, realistic textures and shadows, "
            "sharp main subject with natural depth of field. Natural hands and faces."
        )
    return (
        f"Realistic editorial news photograph, professional DSLR photojournalism, 3:2 landscape. {scene.strip()} "
        f"Camera angle: {viewpoint}. Natural light and true colours, realistic textures and shadows, "
        "sharp main subject with natural depth of field. No text, writing, captions, watermarks or logos anywhere, "
        "including on clothing and screens. No recognisable real people; natural hands and faces."
    )


# ══════════════════════════════════════════════════════════════════════
# Index (documentation and tests): task -> where its instructions are
# ══════════════════════════════════════════════════════════════════════

TASKS = {
    "article_tasks_1_to_5": "ANALYSIS_SYSTEM",
    "filing_writer": "FILING_SYSTEM",
    "field_repair": "repair_system",
    "seo": "SEO_SYSTEM",
    "score_only": "SCORE_SYSTEM",
    "paywall": "PAYWALL_SYSTEM",
    "opinion": "OPINION_SYSTEM",
    "same_story": "SAME_EVENT_SYSTEM",
    "stock_confirmation": "ENTITY_SYSTEM",
    "website_section": "DESTINATION_SYSTEM",
    "multi_category": "MULTI_CATEGORY_SYSTEM",
    "image": "image_prompt",
    "image_director": "IMAGE_DIRECTOR_SYSTEM",
}
