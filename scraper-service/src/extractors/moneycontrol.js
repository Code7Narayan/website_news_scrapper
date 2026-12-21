'use strict';

const {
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
  loadDom,
} = require('./common');

const PUBLISHER = 'moneycontrol';

const CATEGORIES = {
  'mc-economy': {
    id: 'mc-economy',
    name: 'Moneycontrol - Economy',
    url: 'https://www.moneycontrol.com/news/business/economy/',
  },
  'mc-commodities': {
    id: 'mc-commodities',
    name: 'Moneycontrol - Commodities',
    url: 'https://www.moneycontrol.com/news/business/commodities/',
  },
  'mc-rupee': {
    id: 'mc-rupee',
    name: 'Moneycontrol - Indian Rupee',
    url: 'https://www.moneycontrol.com/news/tags/indian-rupee.html',
  },
  'mc-world': {
    id: 'mc-world',
    name: 'Moneycontrol - World',
    url: 'https://www.moneycontrol.com/world/',
  },
};

const SKIP_PATH = /\/(tags|tag|topic|topics|author|authors|video|videos|photos|gallery|podcast|login|signin|register|subscribe|subscription|search|about|contact|privacy|terms|advertise|careers|web-stories|live-blog|mc-pro)(\/|$)/i;
const ARTICLE_URL_PATTERN = /moneycontrol\.com\/(?:news|world|business|markets|india)\/.+-\d{6,}\.html$/i;

function isValidArticleUrl(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    if (!/moneycontrol\.com$/i.test(parsed.hostname)) return false;
    if (SKIP_PATH.test(parsed.pathname)) return false;
    return ARTICLE_URL_PATTERN.test(rawUrl);
  } catch (_) {
    return false;
  }
}

function extractListing(html, baseUrl) {
  const $ = loadDom(html);
  const baseCanonical = canonicalUrl(baseUrl);
  const seen = new Map();

  const titleText = cleanSpace($('title').text());
  if (/attention required!\s*\|\s*cloudflare|just a moment\.\.\.|access denied/i.test(titleText)) {
    const err = new Error(`Publisher challenge page on listing (${titleText})`);
    err.errorType = 'access_denied';
    err.transient = false;
    throw err;
  }

  const candidateSelectors = [
    '#cagetory li.clearfix a[href]',
    '#category li.clearfix a[href]',
    '.news_list a[href]',
    'ul.newslist a[href]',
    'h2 a[href]',
    'h3 a[href]',
    'a[href]',
  ];

  for (const sel of candidateSelectors) {
    $(sel).each((_, el) => {
      const href = $(el).attr('href');
      if (!href) return;
      const absUrl = canonicalUrl(resolveUrl(baseUrl, href));
      if (!absUrl || absUrl === baseCanonical) return;
      if (!isValidArticleUrl(absUrl)) return;

      const title = cleanSpace($(el).text()) || cleanSpace($(el).attr('title') || '') || cleanSpace($(el).attr('aria-label') || '');
      if (title && title.length < 15) return;

      const existing = seen.get(absUrl);
      if (!existing) {
        seen.set(absUrl, {
          url: absUrl,
          title,
          summary: '',
          image_url: '',
          published: null,
        });
      } else if (title.length > existing.title.length) {
        existing.title = title;
      }
    });
    if (seen.size >= 25 && sel !== 'a[href]') break;
  }

  return Array.from(seen.values());
}

function extractArticle(html, url) {
  const $ = loadDom(html);
  const { articleNode, isAccessibleForFree } = extractJsonLd($);

  const title = cleanSpace(
    getMeta($, 'og:title', 'twitter:title') ||
      (articleNode && articleNode.headline) ||
      $('h1.article_title, h1.artTitle, article h1, h1').first().text() ||
      $('title').text()
  );

  const summary = cleanSpace(
    getMeta($, 'og:description', 'description', 'twitter:description') ||
      (articleNode && articleNode.description) ||
      $('h2.article_desc, .article_desc, .artSubTitle').first().text()
  );

  const rawImage =
    getMeta($, 'og:image', 'og:image:url', 'twitter:image', 'twitter:image:src') ||
    imageFromJsonLd(articleNode && articleNode.image) ||
    $('.article_image img, #contentdata img, article img').first().attr('src') ||
    '';
  const imageUrl = resolveUrl(url, rawImage);

  const published =
    parseIsoDate(articleNode && (articleNode.datePublished || articleNode.dateModified)) ||
    parseIsoDate(getMeta($, 'article:published_time', 'publish-date', 'date', 'pubdate')) ||
    parseIsoDate($('time[datetime]').first().attr('datetime')) ||
    parseIsoDate($('.article_schedule, .arttidate').first().text());

  const author =
    authorFromJsonLd(articleNode && articleNode.author) ||
    getMeta($, 'author', 'article:author') ||
    cleanSpace($('.article_author, [rel="author"], .author_name').first().text());

  let canonical = url;
  const canonicalHref = $('link[rel="canonical"]').attr('href');
  if (canonicalHref) {
    const resolved = resolveUrl(url, canonicalHref);
    try {
      const p = new URL(resolved);
      if (p.pathname !== '/' && /moneycontrol\.com$/i.test(p.hostname)) {
        canonical = canonicalUrl(resolved);
      }
    } catch (_) {}
  }

  const text = extractParagraphs($, [
    '#contentdata',
    '.content_wrapper',
    '[itemprop="articleBody"]',
    '.arti-flow',
    'article',
    'main',
  ]);

  const ldBody = isAccessibleForFree !== false && articleNode && articleNode.articleBody
    ? cleanSpace(String(articleNode.articleBody))
    : '';
  const finalText = text.length >= ldBody.length * 0.6 ? text : ldBody;

  const contentTier = getMeta($, 'article:content_tier').toLowerCase();
  const accessVerdict = detectAccess($, html, canonical, finalText, {
    isAccessibleForFree,
    contentTier,
  });

  const accessible = accessVerdict.access === 'free';
  const finalSummary = summary || (finalText ? finalText.split('\n')[0].slice(0, 400) : '');

  return {
    publisher: PUBLISHER,
    url: canonical,
    original_url: url,
    title,
    summary: finalSummary,
    text: accessible ? finalText : '',
    published,
    image_url: imageUrl,
    author,
    section: getMeta($, 'article:section', 'section') || (articleNode && articleNode.articleSection) || '',
    schema_type: articleNode ? String(Array.isArray(articleNode['@type']) ? articleNode['@type'][0] : articleNode['@type'] || '') : '',
    accessible_flag: isAccessibleForFree,
    content_tier: contentTier,
    markers: accessVerdict.markers || [],
    access: {
      status: accessVerdict.access,
      reason: accessVerdict.reason,
      method: accessVerdict.method,
    },
    fingerprint: accessible && finalText.length > 300 ? contentFingerprint(finalText) : '',
    via: 'node-playwright',
  };
}

module.exports = {
  PUBLISHER,
  CATEGORIES,
  WAIT_FOR_LISTING_SELECTOR: '#cagetory a, h2 a, h3 a, a[href$=".html"]',
  WAIT_FOR_ARTICLE_SELECTOR: 'h1.article_title, h1, #contentdata, [itemprop="articleBody"]',
  isValidArticleUrl,
  extractListing,
  extractArticle,
};
