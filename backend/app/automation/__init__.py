"""
app/automation
==============
Web-news automation that runs beside the NSE PDF pipeline:

  scheduler -> poll sources -> extract -> previously seen? -> 48h sitemap and
  website comparison -> approval -> AI rewrite + score, and original image ->
  A-D grade -> stock / sector mapping -> upload to the website `news` table ->
  history -> publish.

No database schema changes: web items are stored in `scraped_pdfs` with
statuses prefixed `wf1_`, which no PDF pipeline stage ever selects.
"""
