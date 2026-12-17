# Central prompts and AI calls

All AI instructions live in one file: [`backend/app/ai/prompts.py`](../backend/app/ai/prompts.py).
Nothing else in the project defines prompt text (a test, `test_no_other_module_defines_prompt_text`, enforces it).
The file is in the existing `app/ai` package next to the provider and the article generator.

## What is in it

| Section | Contents | Used by |
|---|---|---|
| Shared blocks | category list, Financial Head score bands (A 90-100 … D 60-69), the writing rules once | every task below |
| **Article tasks** | `ANALYSIS_SYSTEM`: Task 1 writing (+ originality rules), Task 2 relevance score, Task 3 category, Task 4 stock and sector, Task 5 article type, OUTPUT RULES — exactly the keys of the reference document | `ArticleGenerator.analyse_news` → `writer.analyse` |
| Filing writer | `FILING_SYSTEM`: same writing rules, paragraph body, filing categories | `ArticleGenerator.generate` (filings) |
| Helpers | one field-repair request (title and/or summary), SEO metadata, stand-alone score | `article_generator`, `final_impact_scorer` |
| Small gates | paywall, opinion, same story, stock confirmation, website place | `paywall`, `quality`, `compare`, `entities`, `categories` |
| Image | `image_prompt(visual)`: a wordless, flat-style scene of what the story is about; the headline is not put in the prompt (image models draw quoted words as garbled lettering) | `images` |

Each task's text is kept intact and in its own block; builders (`analysis_user`, `paywall_user`, …) add only the news content that task needs.
The reference document itself is never sent; the task text is sent once, as the system prompt.

## One request instead of four

Per approved story, before: rewrite (~2,400 tokens) + score (~900) + stock confirmation (~850) + website place (~400) = 3-4 requests, about 4,500 tokens.
Now: **one** request (about 3,000 tokens measured on live articles with `gemini-3.1-flash-lite`) returns

`article_title, article_summary, article_body, score, category, stock, sector, article type`

and everything downstream is derived from it with no further AI call:

* `score` → grade (A ≥ 90, B ≥ 80, C ≥ 70, D ≥ 60, else D on the website) and the minimum-score decision
* `category` → website section and subcategory (`categories.place`): Global → Global, Indian Market / Economics / IPO → India › market / economy / ipo, Commodity and Currency by the story's own geography
* `stock`, `sector` → must resolve to a row of the `stocks` / `sectors` tables (the AI can never add a company); only for "Indian Market"
* `article type` Yes/No → legal-review decision

Results are stored on the item (`record["draft"]`, `record["analysis"]`, `record["mapping"]`), so a retry after a later failure (upload, publish) reuses them and spends no tokens.
A reply that fails validation (for example a 247-word body) is corrected once, immediately, by telling the model what was wrong; a rejected copy or invented figure is handled the same way.
Title and summary repair is one request instead of two.

Unchanged on purpose: paywall, opinion and same-story checks run before approval, only when cheap rules cannot decide, and only on pages that may never be written, so they are not folded into the writing request.

## Image rules (after approval)

```
approved → one AI request → score < minimum   → website DRAFT, no image, status "Draft · low score"
                          → article type Yes → website DRAFT, no image, status "Draft · needs review"
                          → otherwise        → image → upload → publish
```

* Drafts are written to the existing `news` / `auto_generated_news` tables with `status = draft`, rating from the score (D below 60) and the website's default image.
* A person can still send a draft through ("Send for approval again" or "Publish on website"): only then is the image generated (from the article's title, sector and category), the thumbnail is set on the same row, and it is published.
* Manual approval mode is unchanged: nothing is processed, and so no image is made, before approval.

## Pictures from the article's own photo (only with permission)

Per website, "I have permission to use this website's article photos as a reference" (Websites → Edit) is **off by default**.

| Website permission | What happens |
|---|---|
| off | the publisher's photo is never downloaded; the picture is made from the article's headline and summary |
| on | the photo is downloaded and checked (format, size, shape, not blank; logos, ads and menus are skipped), the photo editor (your AI provider) looks at it, and FLUX.2 klein makes a new picture with it as reference |

A transformed picture that still repeats the source layout is thrown away (one more try from a distant viewpoint, then text only).
A changed camera angle does **not** clear copyright: switch a website on only if its licence or your agreement allows it.
Order of fallbacks: image-to-image → text-to-image → local card. Output is always 768×512 JPEG.

## Reference-document notes

* It says "three tasks" but defines five; all five are implemented.
* Its Task 2 / Task 3 headings overlap (Task 2 mixes category and rating, Task 3 is titled "relevance score" but asks for the category). Both texts are kept; Task 2 is the score (with the existing Financial Head bands), Task 3 the category.
* Body format: the document asks for continuous text without paragraph breaks. The web-news writer follows that; the NSE filing writer keeps its two-to-four paragraphs.
* Output key `"article type"` keeps its space (the missing comma in the document's example is fixed); `article_type` is also accepted when reading.

## Changing a prompt

Edit the text in `prompts.py` only. Run `pytest tests/test_central_prompts.py` (checks every task, key order and kept rules) and, with a local test database, `tests/test_automation_e2e.py`.
