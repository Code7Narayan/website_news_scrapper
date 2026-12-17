"""The article's photo as a reference: finding it, refusing bad ones, permission per website, and every fallback."""

import base64
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup
from PIL import Image

from app.automation import images, source_image, sources
from app.automation.extract import extract_article

from test_free_images import Settings, answer, picture


def noisy(size=(1200, 800), kind="JPEG") -> bytes:
    return picture(size, kind=kind)


def different(size=(768, 512)) -> bytes:
    """A layout unlike noisy(): what a genuinely new picture looks like to the similarity check."""
    out = io.BytesIO()
    image = Image.new("RGB", size, (40, 120, 60))
    for x in range(0, size[0], 160):
        image.paste((240, 240, 230), (x + 80, 0, x + 160, size[1]))
    image.save(out, "JPEG")
    return out.getvalue()


PAGE = """<html><head>
<meta property="og:image" content="/photos/plant.jpg">
<meta name="twitter:image" content="https://cdn.example.test/photos/plant-wide.webp">
<script type="application/ld+json">{"@type":"NewsArticle","headline":"H","image":"https://cdn.example.test/photos/ld.jpg"}</script>
</head><body>
<header><img src="/img/site-logo.png"></header>
<nav><figure><img src="/photos/menu.jpg"></figure></nav>
<article>
  <img src="/photos/inside.jpg" width="900">
  <img src="/ads/banner-728.jpg">
  <img src="/photos/thumb.jpg" width="80">
  <div class="related-stories"><img src="/photos/other-story.jpg"></div>
  <img src="/icons/share.svg">
  <p>Text of the article.</p>
</article>
<footer><img src="/photos/footer.jpg"></footer>
</body></html>"""


class FindingTheImage(unittest.TestCase):
    def test_metadata_and_article_pictures_only(self):
        found = extract_article(PAGE, "https://example.test/news/a").image_candidates
        self.assertEqual(found, ["https://example.test/photos/plant.jpg", "https://cdn.example.test/photos/plant-wide.webp",
                                 "https://cdn.example.test/photos/ld.jpg", "https://example.test/photos/inside.jpg"])

    def test_lazy_src_srcset_and_short_banners_are_handled(self):
        html = """<html><body><article>
          <img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
               data-lazy-src="/photos/lazy.jpg">
          <img srcset="/photos/small.jpg 400w, /photos/large.jpg 1200w" src="/photos/fallback.jpg">
          <img src="/photos/strip-banner.jpg" width="728" height="90">
        </article></body></html>"""
        found = extract_article(html, "https://example.test/news/b").image_candidates
        self.assertEqual(found, ["https://example.test/photos/lazy.jpg", "https://example.test/photos/large.jpg"])

    def test_feed_thumbnail_comes_first_and_furniture_is_dropped(self):
        record = {"image_url": "https://x.test/a.jpg", "image_candidates": ["https://x.test/logo.png", "https://x.test/b.jpg", "ftp://x/c.jpg"]}
        self.assertEqual(source_image.candidates(record), ["https://x.test/a.jpg", "https://x.test/b.jpg"])

    def test_bad_files_are_refused(self):
        flat = io.BytesIO()
        Image.new("RGB", (900, 600), (20, 20, 20)).save(flat, "JPEG")
        for data, why in ((b"<html>not an image</html>", "not a readable"), (noisy((200, 150)), "too small"),
                          (noisy((3000, 300)), "not a photo shape"), (flat.getvalue(), "single colour"),
                          (noisy(kind="GIF"), "unsupported format"), (noisy()[:2000], "not a readable")):
            with self.assertRaises(source_image.ImageRejected) as caught:
                source_image.check(data)
            self.assertIn(why, str(caught.exception))
        self.assertEqual(source_image.check(noisy(kind="WEBP")).size, (1200, 800))

    def test_the_first_candidate_that_passes_is_used(self):
        pages = {"https://x.test/a.jpg": SimpleNamespace(content_type="text/html", body=b"<html>"),
                 "https://x.test/b.jpg": SimpleNamespace(content_type="image/jpeg", body=noisy())}

        class Fake:
            def __init__(self, *a, **k):
                pass

            def get(self, url, **kwargs):
                return pages[url]

            def close(self):
                pass

        with patch.object(source_image, "Fetcher", Fake):
            photo, url, why = source_image.reference_for({"image_url": "https://x.test/a.jpg", "image_candidates": ["https://x.test/b.jpg"]})
            self.assertEqual((photo.size, url, why), ((1200, 800), "https://x.test/b.jpg", ""))
            photo, url, why = source_image.reference_for({"image_url": "https://x.test/a.jpg"})
            self.assertIsNone(photo)
            self.assertIn("not an image", why)

    def test_permission_is_off_unless_the_operator_switches_it_on(self):
        base = {"name": "N", "url": "https://x.test/feed"}
        self.assertFalse(sources.parse_source(base).image_reference)
        self.assertTrue(sources.parse_source({**base, "image_reference": True}).image_reference)
        self.assertFalse(sources.parse_source({**base, "image_reference": "false"}).image_reference)


MAPPING = SimpleNamespace(primary={"name": "Adani Green", "symbol": "ADANIGREEN"}, sector="Power", related=[])
RECORD = {"url": "https://example.test/solar", "source_id": "site", "image_url": "https://example.test/solar.jpg",
          "analysis": {"category": "Indian Market"},
          "draft": {"title": "Firm signs solar power agreement", "summary": "A 25-year solar power purchase agreement was signed."}}


class ImageToImage(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="wf1-ref-"))
        self.good = answer(json={"result": {"image": base64.b64encode(different()).decode()}})
        self.copy = answer(json={"result": {"image": base64.b64encode(noisy((768, 512))).decode()}})
        self.photo = source_image.check(noisy())

    def make(self, allowed=True, reference=None, post=None, director=None, **kwargs):
        reference = reference if reference is not None else (self.photo, "https://example.test/solar.jpg", "")
        with patch.object(images.config, "get_str", Settings(wf1_image_provider="cloudflare")), \
                patch.object(images.sources, "get", return_value=SimpleNamespace(image_reference=allowed)), \
                patch.object(images.source_image, "reference_for", return_value=reference) as fetch, \
                patch.object(images.ai, "ask_text", return_value=director) as ask, \
                patch.object(images.httpx, "post", side_effect=post or [self.good]) as sent, \
                patch.object(images, "image_dir", return_value=self.folder):
            generated = images.make_for(5, RECORD, MAPPING, **kwargs)
        return generated, fetch, ask, sent

    def test_the_photo_is_given_to_the_editor_and_the_image_model(self):
        generated, _, ask, sent = self.make(director="Rows of solar panels seen from above at dawn with two technicians walking between them.")
        files = sent.call_args.kwargs["files"]
        self.assertIn("input_image_0", files)
        self.assertLess(max(Image.open(io.BytesIO(files["input_image_0"][1])).size), 512, "inputs must be under 512x512")
        self.assertIn("do not copy the composition", files["prompt"][1])
        self.assertTrue(ask.call_args.kwargs["image_jpeg"], "the editor looks at the picture")
        self.assertEqual((generated.mode, generated.source_url, generated.provider),
                         ("image-to-image", "https://example.test/solar.jpg", "cloudflare"))
        self.assertEqual(Image.open(generated.path).size, (768, 512))

    def test_without_permission_the_photo_is_never_downloaded(self):
        generated, fetch, ask, sent = self.make(allowed=False)
        fetch.assert_not_called()
        self.assertNotIn("input_image_0", sent.call_args.kwargs["files"])
        self.assertNotIn("image_jpeg", ask.call_args.kwargs)
        self.assertEqual((generated.mode, generated.source_url), ("text-to-image", ""))
        self.assertIn("not marked as permitting", generated.note)

    def test_unavailable_photo_falls_back_to_the_text(self):
        generated, _, _, sent = self.make(reference=(None, "", "too small (120x90)"))
        self.assertEqual(generated.mode, "text-to-image")
        self.assertIn("too small", generated.note)
        self.assertNotIn("input_image_0", sent.call_args.kwargs["files"])

    def test_a_failing_transformation_is_retried_once_then_made_from_text(self):
        down = answer(500, json={"errors": "busy"})
        generated, _, _, sent = self.make(post=[down, down, self.good])
        self.assertEqual(sent.call_count, 3)
        self.assertEqual(generated.mode, "text-to-image")
        self.assertIn("image-to-image failed", generated.note)

    def test_a_picture_that_repeats_the_source_is_never_used_as_a_transformation(self):
        generated, _, _, sent = self.make(post=[self.copy, self.copy, self.good])
        self.assertEqual(sent.call_count, 3, "one more viewpoint, then from the text")
        first, second = (c.kwargs["files"]["prompt"][1] for c in sent.call_args_list[:2])
        self.assertNotEqual(first, second, "the second try uses another viewpoint")
        self.assertNotIn("input_image_0", sent.call_args.kwargs["files"])
        self.assertEqual((generated.mode, generated.source_url), ("text-to-image", ""))
        self.assertIn("too close to the source photo", generated.note)
        generated, _, _, sent = self.make(post=[self.copy, self.good])
        self.assertEqual((sent.call_count, generated.mode), (2, "image-to-image"))

    def test_a_blank_result_is_never_published(self):
        flat = io.BytesIO()
        Image.new("RGB", (768, 512), (0, 0, 0)).save(flat, "JPEG")
        blank = answer(json={"result": {"image": base64.b64encode(flat.getvalue()).decode()}})
        generated, _, _, sent = self.make(post=[blank] * 4)
        self.assertEqual(sent.call_count, 4, "two tries with the photo, two from text, no more")
        self.assertEqual((generated.provider, generated.mode), ("card", "card"))
        self.assertTrue(Path(generated.path).stat().st_size > 1000)

    def test_used_up_allowance_is_not_retried(self):
        limit = answer(429, json={"errors": "limit"})
        generated, _, _, sent = self.make(post=[limit, limit])
        self.assertEqual(sent.call_count, 2, "once with the photo, once from text")
        self.assertEqual(generated.provider, "card")

    def test_each_story_has_its_own_viewpoint_and_a_regeneration_changes_it(self):
        seeds = [f"https://example.test/story-{i}" for i in range(40)]
        self.assertGreaterEqual(len({images.viewpoint_for(s) for s in seeds}), 6)
        self.assertNotEqual(images.viewpoint_for(seeds[0]), images.viewpoint_for(seeds[0], 1))
        first, *_ = self.make()
        second, *_ = self.make(variation=1)
        self.assertNotEqual(first.filename, second.filename, "the website and browsers see a new file")

    def test_one_story_is_never_generated_twice_at_once(self):
        images._busy.add(5)
        try:
            with self.assertRaises(RuntimeError):
                self.make()
        finally:
            images._busy.discard(5)

    def test_cloudflare_flux2_klein_is_used_exclusively_regardless_of_other_settings(self):
        cfg = Settings(wf1_image_provider="openai", wf1_image_model="@cf/black-forest-labs/flux-1-schnell")
        with patch.object(images.config, "get_str", cfg), \
                patch.object(images.sources, "get", return_value=SimpleNamespace(image_reference=True)), \
                patch.object(images.source_image, "reference_for", return_value=(self.photo, "https://example.test/solar.jpg", "")), \
                patch.object(images.ai, "ask_text", return_value="Aerial view of solar farm rows at sunrise."), \
                patch.object(images.httpx, "post", return_value=self.good) as sent, \
                patch.object(images, "image_dir", return_value=self.folder):
            generated = images.make_for(6, RECORD, MAPPING)
        url = sent.call_args.args[0]
        self.assertTrue(url.endswith("/ai/run/@cf/black-forest-labs/flux-2-klein-4b"))
        self.assertIn("input_image_0", sent.call_args.kwargs["files"])
        self.assertEqual((generated.provider, generated.mode, generated.source_url),
                         ("cloudflare", "image-to-image", "https://example.test/solar.jpg"))
        self.assertEqual(Image.open(generated.path).size, (768, 512))


if __name__ == "__main__":
    unittest.main()
