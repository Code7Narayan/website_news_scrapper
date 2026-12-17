"""
News Distribution Bot: a separate module that posts the website's published news to Telegram and prepares it for WhatsApp.

It is independent of the news scraper: its own settings (`dist_*` keys in the existing `scraper_settings` table),
its own scheduler thread, its own records, its own routes. The scraper's tables and news rows are only ever READ
(`news`, `categories`); nothing in them is changed.

  config      settings and validation
  store       publish records, attempts and activity log (JSON in `scraper_settings`, no new tables)
  selector    the eligible news (published, rating B by default) from the live database
  formatter   the post text for each platform
  telegram    Telegram Bot API client (official)
  whatsapp    assisted posting: WhatsApp has no official Channel posting API, so posts are prepared for a person to send
  engine      one publishing cycle, retries, and the bot's own scheduler
  routes      the API used by the dashboard page
"""
