'use strict';

const crypto = require('crypto');
const cheerio = require('cheerio');

const TRACKING_PARAMS = /^(utm_.*|fbclid|gclid|igshid|mc_cid|mc_eid|cmpid|ref|ref_src|from|source|ito|ns_.*)$/i;
const ARTICLE_TYPES = new Set([
  'newsarticle',
  'article',
  'reportagenewsarticle',
  'blogposting',
  'analysisnewsarticle',
  'liveblogposting',
  'opinionnewsarticle',
  'reviewnewsarticle',
  'backgroundnewsarticle',
]);

const NOISE_LINE = /^(also read|read also|read more|recommended|related news|download (the|our) app|follow us|subscribe to|disclaimer|catch all|click here|join (our )?(whatsapp|telegram)|first published|published on)\b/i;
const AFTER_STORY = /^\(?\s*you can now subscribe to our .{0,60}(whatsapp|telegram) channel|^\d+ days free: unlock|^uh-oh! this is an exclusive story/i;
const PAYWALL_ATTR = /(paywall|pay-wall|premium-?wall|subscribe-?wall|subscription-?wall|regwall|meteredcontent|tp-modal|piano-|bs-premium|mc-pro)/i;
const STRONG_PAYWALL_PHRASES = /(subscribe (now )?to (continue|read|unlock)|to continue reading|unlock this (article|story)|this is a (premium|subscriber[- ]only|exclusive) (article|story|content)|already a (paid )?subscriber\?|available (only )?to (our )?subscribers|you('ve| have) reached your (free )?(article )?limit|sign up for a subscription to read|premium story|read this (article|story) with a subscription)/i;
const BOT_BLOCK_PHRASES = /(attention required!\s*\|\s*cloudflare|just a moment\.\.\.|verify you are human|access denied|you don't have permission to access|enable javascript and cookies to continue|ray id:)/i;

function cleanSpace(value) {
  return String(value || '').replace(/\s+/g, ' ').trim();
}

function canonicalUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || '').trim());
    const kept = [];
    for (const [k, v] of parsed.searchParams.entries()) {
      if (!TRACKING_PARAMS.test(k)) {
        kept.push([k, v]);
      }
    }
    parsed.search = '';
    for (const [k, v] of kept) {
      parsed.searchParams.append(k, v);
    }
    if (parsed.pathname.length > 1) {
      parsed.pathname = parsed.pathname.replace(/\/+$/, '');
    }
    parsed.hash = '';
    return parsed.toString();
  } catch (_) {
    return String(rawUrl || '').trim();
  }
}

function contentFingerprint(text) {
  const normalized = String(text || '').toLowerCase().replace(/[^a-z0-9]+/g, '');
  return crypto.createHash('sha256').update(normalized, 'utf8').digest('hex');
}

function parseIsoDate(raw) {
  if (!raw || typeof raw !== 'string') return null;
  let value = cleanSpace(raw);
  if (!value) return null;
  // Normalize IST suffix if present (e.g., "December 21, 2026 10:30 IST")
  value = value.replace(/\bIST\b/i, '+05:30').replace(/^Updated:\s*/i, '').replace(/^Published:\s*/i, '');
  const ms = Date.parse(value);
  if (Number.isNaN(ms)) return null;
  return new Date(ms).toISOString().replace(/\.\d{3}Z$/, '');
}

function extractJsonLd($) {
  let articleNode = null;
  let isAccessibleForFree = null;

  $('script[type="application/ld+json"]').each((_, el) => {
    const raw = $(el).text();
    if (!raw || !raw.trim()) return;
    let parsed;
    try {
      parsed = JSON.parse(raw.trim());
    } catch (_) {
      return;
    }

    const stack = [parsed];
    while (stack.length > 0) {
      const node = stack.pop();
      if (Array.isArray(node)) {
        for (const item of node) stack.push(item);
      } else if (node && typeof node === 'object') {
        const types = Array.isArray(node['@type']) ? node['@type'] : [node['@type']];
        const isArticle = types.some((t) => ARTICLE_TYPES.has(String(t || '').toLowerCase()));
        if (isArticle) {
          const curLen = String((articleNode && articleNode.headline) || '').length;
          const newLen = String(node.headline || '').length;
          if (!articleNode || newLen > curLen) {
            articleNode = node;
          }
        }
        if (node.isAccessibleForFree !== undefined && (isArticle || types.some((t) => String(t).includes('WebPage')))) {
          const flag = String(node.isAccessibleForFree).trim().toLowerCase();
          if (flag === 'false' || flag === 'no' || flag === '0') {
            isAccessibleForFree = false;
          } else if (isAccessibleForFree === null) {
            isAccessibleForFree = true;
          }
        }
        for (const val of Object.values(node)) {
          if (val && typeof val === 'object') stack.push(val);
        }
      }
    }
  });

  return { articleNode, isAccessibleForFree };
}

function getMeta($, ...names) {
  for (const name of names) {
    const val =
      $(`meta[property="${name}"]`).attr('content') ||
      $(`meta[name="${name}"]`).attr('content');
    if (val && cleanSpace(val)) return cleanSpace(val);
  }
  return '';
}

function imageFromJsonLd(imageVal) {
  if (!imageVal) return '';
  if (typeof imageVal === 'string') return imageVal;
  if (Array.isArray(imageVal) && imageVal.length > 0) return imageFromJsonLd(imageVal[0]);
  if (typeof imageVal === 'object') return String(imageVal.url || imageVal.contentUrl || '');
  return '';
}

function authorFromJsonLd(authorVal) {
  if (!authorVal) return '';
  if (typeof authorVal === 'string') return cleanSpace(authorVal);
  if (Array.isArray(authorVal)) {
    return authorVal.map(authorFromJsonLd).filter(Boolean).join(', ');
  }
  if (typeof authorVal === 'object') return cleanSpace(authorVal.name || '');
  return '';
}

function resolveUrl(baseUrl, candidate) {
  if (!candidate) return '';
  try {
    return new URL(String(candidate).trim(), baseUrl).toString();
  } catch (_) {
    return '';
  }
}

function extractParagraphs($, rootSelectorList) {
  const seen = new Set();
  const lines = [];

  for (const selector of rootSelectorList) {
    const container = $(selector).first();
    if (!container || container.length === 0) continue;

    // Work on a clone so we don't mutate the shared DOM
    const cloned = container.clone();
    cloned.find('script, style, noscript, nav, aside, footer, header, form, iframe, svg, button, figcaption').remove();
    cloned.find('[hidden], [style*="display:none"], [style*="display: none"]').remove();
    cloned.find('[class*="related"], [class*="recommend"], [class*="also-read"], [class*="alsoread"], [class*="promo"], [class*="newsletter"], [class*="share"], [class*="social"], [class*="advert"]').remove();

    cloned.find('p, h2, h3, li').each((_, el) => {
      const $el = $(el);
      const totalText = cleanSpace($el.text());
      if (!totalText || totalText.length < 35) return;

      // Drop teaser blocks where >= 75% of text is inside links
      let linkedLen = 0;
      $el.find('a[href]').each((__, a) => {
        linkedLen += cleanSpace($(a).text()).length;
      });
      if (totalText.length >= 25 && linkedLen >= 0.75 * totalText.length) return;
      if (NOISE_LINE.test(totalText)) return;

      if (!seen.has(totalText)) {
        seen.add(totalText);
        lines.push(totalText);
      }
    });

    if (lines.join('\n').length >= 300) {
      break;
    }
  }

  // Cut trailing publisher subscription promos
  const finalLines = [];
  for (let i = 0; i < lines.length; i += 1) {
    if (i >= 3 && AFTER_STORY.test(lines[i])) break;
    finalLines.push(lines[i]);
  }
  return finalLines.join('\n').slice(0, 30000);
}

function detectAccess($, rawHtml, articleUrl, text, metaInfo) {
  const titleText = cleanSpace($('title').text());
  const bodySnippet = cleanSpace($('body').text()).slice(0, 2000);

  if (BOT_BLOCK_PHRASES.test(titleText) || (bodySnippet.length < 1200 && BOT_BLOCK_PHRASES.test(bodySnippet))) {
    return {
      access: 'blocked',
      reason: `Publisher challenge/access restriction detected (${titleText || 'Access Denied'})`,
      method: 'rules',
    };
  }

  if (metaInfo.isAccessibleForFree === false) {
    return { access: 'paywalled', reason: 'publisher marks article isAccessibleForFree=false', method: 'metadata' };
  }
  if (metaInfo.contentTier === 'locked') {
    return { access: 'paywalled', reason: 'publisher content tier is locked', method: 'metadata' };
  }
  if (metaInfo.contentTier === 'metered') {
    return { access: 'partial', reason: 'publisher content tier is metered', method: 'metadata' };
  }

  const phraseMatch = (text || '').match(STRONG_PAYWALL_PHRASES);
  const suspiciousUrl = /\/(premium|prime|pro-exclusive|subscriber-only)(\/|-)/i.test(articleUrl);

  const markers = [];
  $('[class], [id]').each((_, el) => {
    if (markers.length >= 8) return;
    const attr = `${$(el).attr('class') || ''} ${$(el).attr('id') || ''}`;
    const m = attr.match(PAYWALL_ATTR);
    if (m) {
      const token = m[0].toLowerCase();
      if (!markers.includes(token)) markers.push(token);
    }
  });

  if (phraseMatch && (text || '').length < 2000) {
    return { access: 'paywalled', reason: `subscription prompt: '${phraseMatch[0]}'`, method: 'rules', markers };
  }
  if (metaInfo.isAccessibleForFree === true && !phraseMatch) {
    return { access: 'free', reason: 'publisher marks article free', method: 'metadata', markers };
  }
  if (!phraseMatch && markers.length === 0 && !suspiciousUrl) {
    return { access: 'free', reason: 'no subscription signals', method: 'rules', markers };
  }
  if (!phraseMatch && !suspiciousUrl && (text || '').length >= 2500) {
    return { access: 'free', reason: `long visible article despite markers: ${markers.join(', ')}`, method: 'rules', markers };
  }
  return {
    access: 'partial',
    reason: `uncertain access (${[phraseMatch ? phraseMatch[0] : '', ...markers, suspiciousUrl ? 'premium-url' : ''].filter(Boolean).join('; ')})`,
    method: 'rules',
    markers,
  };
}

function validateArticle(article, minChars = 300) {
  const title = cleanSpace(article.title);
  if (title.length < 10) {
    return { errorType: 'invalid_article', reason: 'no usable headline' };
  }
  const text = cleanSpace(article.text);
  if (!text) {
    return { errorType: 'empty_content', reason: 'no accessible article text extracted' };
  }
  if (text.length < minChars) {
    return {
      errorType: 'empty_content',
      reason: `only ${text.length} characters of article text were accessible (minimum ${minChars})`,
    };
  }
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length < 50 || new Set(words).size / words.length < 0.2) {
    return { errorType: 'invalid_article', reason: 'extracted text is repetitive or not article prose' };
  }
  return null;
}

function loadDom(html) {
  return cheerio.load(html || '');
}

module.exports = {
  cleanSpace,
  canonicalUrl,
  contentFingerprint,
  parseIsoDate,
  extractJsonLd,
  getMeta,
  imageFromJsonLd,
  authorFromJsonLd,
  resolveUrl,
  extractParagraphs,
  detectAccess,
  validateArticle,
  loadDom,
};
