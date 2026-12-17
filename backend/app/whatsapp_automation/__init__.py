"""
Independent WhatsApp Channel Automation module.

Completely isolated from Telegram and the existing News Distribution Bot:
- Own settings (`wa_*` keys in `scraper_settings`)
- Own delivery tracking table (`whatsapp_delivery_logs`)
- Own background scheduler (`wa_auto_publish`)
- Own API router (`/api/v1/whatsapp-automation`)
- Own Node.js WhatsApp Web service (`whatsapp-service/`)

Only READS `news` (`status = 'published' AND rating = 'B'`); never modifies `news`.
"""
