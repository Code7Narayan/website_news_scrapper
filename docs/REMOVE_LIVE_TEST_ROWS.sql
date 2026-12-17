-- Removes ONLY the rows created by the live test of 2026-12-09. NOT executed by anything; review it, then run it yourself.
-- Everything it deletes was created by that test (ids are listed). Nothing that existed before is touched.
-- Order matters: logs and the generated articles refer to the collected items.

DELETE FROM scraper_logs        WHERE id > 320700 AND stage IN ('wf1', 'wf1_run');   -- 320700 = highest log id before the test
DELETE FROM auto_generated_news WHERE id IN (359, 360);                              -- AI drafts
DELETE FROM news                WHERE id IN (642, 643) AND status = 'draft';         -- the two draft articles on the website
DELETE FROM scraped_pdfs        WHERE id IN (4399, 4400, 4401);                      -- collected items (highest id before: 4398)
DELETE FROM worker_state        WHERE worker_id = 'wf1_news';                        -- the new automation's run record
DELETE FROM scraper_settings    WHERE `key` IN ('automation_sitemap_state_json', 'automation_source_health_json');

-- The app cleared a stale dashboard banner ("AI API key error", 28 November) after a successful AI call.
-- To bring that banner back exactly as it was, restore these two rows from the backup:
--   backups/live-<date>/scraper_settings.sql  (REPLACE INTO ... 'ai_alert_message' / 'ai_alert_at')
-- Usually you will not want it back: it described an expired key that has since been replaced.
