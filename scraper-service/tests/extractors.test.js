'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

const bs = require('../src/extractors/businessStandard');
const mc = require('../src/extractors/moneycontrol');
const { validateArticle } = require('../src/extractors/common');
const { ScraperOrchestrator } = require('../src/scraper');

const LONG_PARAGRAPHS = [
  '<p>Indian equity benchmarks traded higher on Monday as banking, automobile, and information technology shares attracted steady institutional buying across major counters in Mumbai.</p>',
  '<p>Analysts noted that moderating crude oil prices and resilient domestic macroeconomic indicators supported investor sentiment ahead of quarterly corporate earnings announcements.</p>',
  '<p>Private sector lenders led the gains after reporting healthy credit growth and stable asset quality ratios during the third quarter of the current financial year.</p>',
  '<p>Foreign portfolio investors remained selective, focusing on large-cap financial and industrial companies with strong balance sheets and clear earnings visibility.</p>',
  '<p>Meanwhile, the Indian rupee moved in a narrow range against the US dollar as traders awaited commentary from global central banks on interest rate trajectories.</p>',
].join('\n');

test('Business Standard URL validation and listing discovery', () => {
  assert.equal(
    bs.isValidArticleUrl('https://www.business-standard.com/companies/news/tata-motors-q3-profit-rises-126040100123_1.html'),
    true
  );
  assert.equal(bs.isValidArticleUrl('https://www.business-standard.com/topic/tata-motors'), false);
  assert.equal(bs.isValidArticleUrl('https://www.moneycontrol.com/news/business/economy/foo-1234567.html'), false);

  const listingHtml = `
    <html><body>
      <div class="listingstyle">
        <a href="/companies/news/tata-motors-q3-profit-rises-126040100123_1.html?utm_source=web">Tata Motors Q3 profit rises 18% on strong EV demand</a>
        <a href="/author/john-doe">John Doe</a>
        <a href="/companies/news/infosys-wins-european-deal-126040100456_1.html">Infosys wins multi-year European cloud transformation deal</a>
      </div>
    </body></html>
  `;
  const links = bs.extractListing(listingHtml, 'https://www.business-standard.com/companies/news');
  assert.equal(links.length, 2);
  assert.equal(
    links[0].url,
    'https://www.business-standard.com/companies/news/tata-motors-q3-profit-rises-126040100123_1.html'
  );
});

test('Business Standard article extraction with JSON-LD and DOM', () => {
  const html = `
    <html>
      <head>
        <title>Tata Motors Q3 profit rises | Business Standard</title>
        <meta property="og:title" content="Tata Motors Q3 profit rises 18% on strong EV demand" />
        <meta property="og:description" content="Automaker reports higher margins across domestic passenger and commercial segments." />
        <meta property="og:image" content="https://bsmedia.business-standard.com/media-handler/123.jpg" />
        <link rel="canonical" href="https://www.business-standard.com/companies/news/tata-motors-q3-profit-rises-126040100123_1.html" />
        <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "headline": "Tata Motors Q3 profit rises 18%",
            "datePublished": "2026-12-21T09:30:00+05:30",
            "author": { "@type": "Person", "name": "Ananya Sharma" },
            "isAccessibleForFree": true
          }
        </script>
      </head>
      <body>
        <article>
          <h1 class="MainStory_stryhdtl__abc">Tata Motors Q3 profit rises 18% on strong EV demand</h1>
          <div class="MainStory_storycontent__xyz">
            ${LONG_PARAGRAPHS}
          </div>
        </article>
      </body>
    </html>
  `;
  const art = bs.extractArticle(
    html,
    'https://www.business-standard.com/companies/news/tata-motors-q3-profit-rises-126040100123_1.html?utm_medium=test'
  );
  assert.equal(art.publisher, 'business-standard');
  assert.equal(art.title, 'Tata Motors Q3 profit rises 18% on strong EV demand');
  assert.equal(art.author, 'Ananya Sharma');
  assert.equal(art.published, '2026-12-21T04:00:00');
  assert.equal(art.access.status, 'free');
  assert.ok(art.text.length > 500);
  assert.ok(art.fingerprint);
  assert.equal(validateArticle(art, 300), null);
});

test('Moneycontrol URL validation, listing, and paywall handling', () => {
  assert.equal(
    mc.isValidArticleUrl('https://www.moneycontrol.com/news/business/economy/india-gdp-growth-12345678.html'),
    true
  );
  assert.equal(mc.isValidArticleUrl('https://www.moneycontrol.com/news/tags/indian-rupee.html'), false);

  const paywalledHtml = `
    <html>
      <head>
        <meta property="og:title" content="Exclusive: Deep dive into RBI liquidity operations" />
        <script type="application/ld+json">
          { "@type": "NewsArticle", "isAccessibleForFree": false }
        </script>
      </head>
      <body>
        <div id="contentdata"><p>Short preview paragraph for subscribers only.</p></div>
      </body>
    </html>
  `;
  const art = mc.extractArticle(
    paywalledHtml,
    'https://www.moneycontrol.com/news/business/economy/rbi-liquidity-12345678.html'
  );
  assert.equal(art.access.status, 'paywalled');
  assert.equal(art.text, '');
});

test('ScraperOrchestrator handles duplicates, retries, and error classification', async () => {
  let calls = 0;
  const fakeBrowser = {
    async fetchPage(url) {
      calls += 1;
      if (url.endsWith('/news/business/economy/')) {
        if (calls === 1) {
          const err = new Error('Timeout 30000ms exceeded');
          err.errorType = 'timeout';
          err.transient = true;
          throw err;
        }
        return {
          url,
          status: 200,
          html: `
            <ul id="cagetory">
              <li class="clearfix"><a href="https://www.moneycontrol.com/news/business/economy/story-one-1234567.html">Story One Headline Long Enough</a></li>
              <li class="clearfix"><a href="https://www.moneycontrol.com/news/business/economy/story-two-1234568.html">Story Two Headline Long Enough</a></li>
            </ul>
          `,
        };
      }
      return {
        url,
        status: 200,
        html: `
          <html><head><meta property="og:title" content="Same Story Headline For Duplicate Test" /></head>
          <body><div id="contentdata">${LONG_PARAGRAPHS}</div></body></html>
        `,
      };
    },
  };

  // Stub robots check by disabling it for unit test
  const origConfig = require('../src/config');
  const prevRobots = origConfig.respectRobots;
  origConfig.respectRobots = false;

  try {
    const orchestrator = new ScraperOrchestrator(fakeBrowser);
    const res = await orchestrator.scrapeSource({
      publisher: 'moneycontrol',
      url: 'https://www.moneycontrol.com/news/business/economy/',
      retryCount: 1,
      maxArticles: 5,
    });
    assert.equal(res.ok, true);
    assert.equal(res.stats.extracted, 1);
    assert.equal(res.stats.duplicates, 1);
    assert.equal(res.articles.length, 1);
  } finally {
    origConfig.respectRobots = prevRobots;
  }
});

test('robots.js distinguishes HTTP 403 access error from Disallow crawl restriction', async () => {
  const { checkRobots, clearRobotsCache } = require('../src/robots');
  const origFetch = global.fetch;
  const origConfig = require('../src/config');
  const prevRobots = origConfig.respectRobots;
  origConfig.respectRobots = true;

  try {
    clearRobotsCache();
    global.fetch = async () => ({
      status: 403,
      text: async () => '<title>Access Denied</title>',
    });
    const resBs403 = await checkRobots('https://www.business-standard.com/companies/news');
    assert.equal(resBs403.allowed, false);
    assert.equal(resBs403.errorType, 'robots_access_error');
    assert.equal(resBs403.status, 'forbidden');
    assert.equal(resBs403.statusCode, 403);
    assert.equal(resBs403.transient, false);

    const resMc403 = await checkRobots('https://www.moneycontrol.com/news/business/economy/');
    assert.equal(resMc403.allowed, false);
    assert.equal(resMc403.errorType, 'robots_access_error');
    assert.equal(resMc403.status, 'forbidden');
    assert.equal(resMc403.statusCode, 403);
    assert.equal(resMc403.transient, false);

    clearRobotsCache();
    global.fetch = async () => ({
      status: 200,
      text: async () => 'User-agent: *\nDisallow: /companies/\n',
    });
    const resDisallow = await checkRobots('https://www.business-standard.com/companies/news');
    assert.equal(resDisallow.allowed, false);
    assert.equal(resDisallow.errorType, 'robots_restricted');
    assert.equal(resDisallow.status, 'blocked');
    assert.equal(resDisallow.statusCode, null);
    assert.equal(resDisallow.transient, false);
  } finally {
    global.fetch = origFetch;
    origConfig.respectRobots = prevRobots;
    clearRobotsCache();
  }
});
