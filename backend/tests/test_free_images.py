"""Free image services: Cloudflare FLUX, Hugging Face FLUX and Pexels photos, all falling back to the local card."""

import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image

from app.automation import config, images


def picture(size=(1024, 1024), colour=(30, 90, 160), kind="JPEG") -> bytes:
    out = io.BytesIO()
    image = Image.new("RGB", size, colour)
    image.paste((230, 190, 60), (0, 0, size[0] // 2, size[1] // 2))
    image.save(out, kind)
    return out.getvalue()


class Settings:
    def __init__(self, **values):
        self.values = {"wf1_image_api_key": "secret-token", "wf1_cloudflare_account_id": "0123456789abcdef0123456789abcdef", "wf1_image_provider": "card",
                       "wf1_image_dir": "", "wf1_image_public_prefix": "", "wf1_image_model": "", **values}

    def __call__(self, key):
        return self.values.get(key, "")


def answer(status=200, content=b"", json=None, kind=None):
    headers = {"content-type": kind} if kind else {}
    body = {"json": json} if json is not None else {"content": content}
    return httpx.Response(status, headers=headers, request=httpx.Request("GET", "https://x.test"), **body)


TOPIC = images.Topic(sector="Banking", category="Indian Market", headline="Banks report steady credit growth")


class FreeServices(unittest.TestCase):
    def test_cloudflare_makes_a_picture_from_the_article_prompt(self):
        body = {"success": True, "result": {"image": base64.b64encode(picture()).decode()}}
        with patch.object(images.config, "get_str", Settings()), patch.object(images.httpx, "post", return_value=answer(json=body)) as post:
            result, note = images.try_provider("cloudflare", TOPIC, "seed")
        self.assertEqual(result.size, (768, 512))
        url = post.call_args.args[0]
        self.assertIn("/accounts/0123456789abcdef0123456789abcdef/ai/run/@cf/black-forest-labs/flux-2-klein-4b", url)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer secret-token")
        files = post.call_args.kwargs["files"]
        prompt = files["prompt"][1]
        self.assertIn("bank building", prompt, "the picture follows the article")
        self.assertIn("Camera angle:", prompt)
        self.assertIn("3:2", prompt)
        self.assertNotIn("copyright", prompt.lower(), "no claim that a new angle clears rights")
        self.assertEqual((files["width"][1], files["height"][1]), ("768", "512"))
        self.assertNotIn("input_image_0", files, "no reference picture unless one is given")
        self.assertNotIn("Banks report", prompt, "no headline text that could be drawn as lettering")
        self.assertEqual(note, "")

    def test_cloudflare_flux2_klein_uses_multipart(self):
        body = {"success": True, "result": {"image": base64.b64encode(picture()).decode()}}
        cfg = Settings(wf1_image_model="@cf/black-forest-labs/flux-2-klein-4b")
        with patch.object(images.config, "get_str", cfg), patch.object(images.httpx, "post", return_value=answer(json=body)) as post:
            result, note = images.try_provider("cloudflare", TOPIC, "seed")
        self.assertEqual(result.size, (images.WIDTH, images.HEIGHT))
        url = post.call_args.args[0]
        self.assertIn("/ai/run/@cf/black-forest-labs/flux-2-klein-4b", url)
        self.assertIn("files", post.call_args.kwargs)
        self.assertNotIn("json", post.call_args.kwargs)
        self.assertEqual(note, "")

    def test_huggingface_returns_image_bytes(self):
        with patch.object(images.config, "get_str", Settings()), \
                patch.object(images.httpx, "post", return_value=answer(content=picture(kind="PNG"), kind="image/png")) as post:
            result, _ = images.try_provider("huggingface", TOPIC, "seed")
        self.assertEqual(result.size, (images.WIDTH, images.HEIGHT))
        self.assertIn("FLUX.1-schnell", post.call_args.args[0])
        with patch.object(images.config, "get_str", Settings()), \
                patch.object(images.httpx, "post", return_value=answer(json={"error": "model loading"}, kind="application/json")):
            with self.assertRaises(RuntimeError):
                images.try_provider("huggingface", TOPIC, "seed")

    def test_pexels_finds_a_photo_for_the_story_and_credits_it(self):
        photos = {"photos": [{"photographer": f"Person {i}", "src": {"large2x": f"https://img.test/{i}.jpg"}} for i in range(5)]}
        calls = []

        def get(url, **kwargs):
            calls.append((url, kwargs))
            return answer(json=photos) if "api.pexels.com" in url else answer(content=picture((1600, 1000)))

        with patch.object(images.config, "get_str", Settings()), patch.object(images.httpx, "get", side_effect=get):
            first, note = images.try_provider("pexels", TOPIC, "story-1")
            again, note_again = images.try_provider("pexels", TOPIC, "story-1")
        self.assertEqual(first.size, (images.WIDTH, images.HEIGHT))
        self.assertEqual(calls[0][1]["headers"]["Authorization"], "secret-token", "Pexels takes the bare key")
        self.assertEqual(calls[0][1]["params"]["query"], "bank building")
        self.assertTrue(note.startswith("Photo by Person") and note.endswith("on Pexels"))
        self.assertEqual(note, note_again, "the same story always gets the same photo")

    def test_pexels_tries_a_general_search_when_the_specific_one_finds_nothing(self):
        queries = []

        def get(url, **kwargs):
            if "api.pexels.com" in url:
                queries.append(kwargs["params"]["query"])
                return answer(json={"photos": [] if len(queries) == 1 else [{"photographer": "A", "src": {"large": "https://img.test/a.jpg"}}]})
            return answer(content=picture((1200, 800)))

        with patch.object(images.config, "get_str", Settings()), patch.object(images.httpx, "get", side_effect=get):
            _, note = images.try_provider("pexels", TOPIC, "s")
        self.assertEqual(queries, ["bank building", "stock market trading screen"])
        self.assertIn("Pexels", note)

    def test_search_words_come_from_the_article_not_the_company(self):
        query = lambda **kw: images.photo_query(images.Topic(**kw))
        self.assertEqual(query(headline="Tata Motors unveils electric SUV"), "electric car")
        self.assertEqual(query(headline="Rupee ends flat"), "Indian rupee notes and coins")
        self.assertEqual(query(headline="Quarterly results", sector="Pharma"), "pharmaceutical laboratory")
        self.assertEqual(query(headline="Quarterly results", category="Commodity"), "gold bars")
        self.assertEqual(query(), "stock market trading screen")
        self.assertEqual(query(headline="Novelis secures $290 million in bonds", sector="Raw Material"), "bank building and finance documents")

    def test_a_missing_key_or_a_refused_key_is_explained_and_the_card_is_used(self):
        folder = tempfile.mkdtemp(prefix="wf1-free-")
        for settings, post, expect in (
                (Settings(wf1_image_api_key=""), None, "no image service key"),
                (Settings(wf1_cloudflare_account_id="me@example.com"), None, "not an email address"),
                (Settings(), answer(401, json={"error": "bad token"}), "the key was refused"),
                (Settings(), answer(429, json={"error": "limit"}), "free allowance is used up")):
            with patch.object(images.config, "get_str", settings), patch.object(images.httpx, "post", return_value=post), \
                    patch.object(images, "image_dir", return_value=Path(folder)):
                generated = images.generate(1, "https://example.test/a", TOPIC, "cloudflare")
            self.assertEqual(generated.provider, "card", "never holds a story back")
            self.assertIn(expect, generated.note)
            self.assertTrue(Path(generated.path).is_file())
            self.assertNotIn("secret-token", generated.note)

    def test_a_working_service_is_the_provider_used(self):
        folder = tempfile.mkdtemp(prefix="wf1-free-")
        body = {"result": {"image": base64.b64encode(picture()).decode()}}
        with patch.object(images.config, "get_str", Settings()), patch.object(images.httpx, "post", return_value=answer(json=body)), \
                patch.object(images, "image_dir", return_value=Path(folder)):
            generated = images.generate(2, "https://example.test/b", TOPIC, "cloudflare")
        self.assertEqual((generated.provider, generated.note), ("cloudflare", ""))
        self.assertEqual(Image.open(generated.path).size, (images.WIDTH, images.HEIGHT))

    def test_make_for_uses_article_summary_in_image_prompt(self):
        from types import SimpleNamespace
        folder = tempfile.mkdtemp(prefix="wf1-summary-")
        body = {"result": {"image": base64.b64encode(picture()).decode()}}
        mapping = SimpleNamespace(primary={"name": "HDFC Bank", "symbol": "HDFCBANK"}, sector="Banking", related=[])
        record = {
            "url": "https://example.test/hdfc",
            "analysis": {"category": "Indian Market"},
            "draft": {
                "title": "HDFC Bank opens 200 rural branches",
                "summary": "HDFC Bank launched 200 new digital-first branches across semi-urban Maharashtra.",
            },
        }
        with patch.object(images.config, "get_str", Settings(wf1_image_provider="cloudflare")), \
                patch.object(images.ai, "ask_text", return_value=None), \
                patch.object(images.sources, "get", return_value=None), \
                patch.object(images.httpx, "post", return_value=answer(json=body)) as post, \
                patch.object(images, "image_dir", return_value=Path(folder)):
            generated = images.make_for(10, record, mapping)
        sent_prompt = post.call_args.kwargs["files"]["prompt"][1]
        self.assertIn("200 new digital-first branches across semi-urban Maharashtra", sent_prompt)
        self.assertIn("Camera angle:", sent_prompt)
        self.assertIn("3:2", sent_prompt)
        self.assertEqual((generated.prompt, generated.mode), (sent_prompt, "text-to-image"))

    def test_image_director_ai_prompt_is_used_once_when_available(self):
        from types import SimpleNamespace
        folder = tempfile.mkdtemp(prefix="wf1-director-")
        body = {"result": {"image": base64.b64encode(picture()).decode()}}
        mapping = SimpleNamespace(primary={"name": "Tata Power", "symbol": "TATAPOWER"}, sector="Power", related=[])
        record = {
            "url": "https://example.test/tata-power",
            "analysis": {"category": "Indian Market"},
            "draft": {
                "title": "Tata Power commissions 500 MW solar park in Rajasthan",
                "summary": "Tata Power commissioned a 500 MW utility-scale solar facility across desert terrain in Bikaner.",
            },
        }
        director_prompt = "Wide low-angle DSLR editorial photograph of rows of photovoltaic solar panels in the Rajasthan desert at golden hour, 3:2 ratio, no text."
        with patch.object(images.config, "get_str", Settings(wf1_image_provider="cloudflare")), \
                patch.object(images.ai, "ask_text", return_value=director_prompt) as ask_text, \
                patch.object(images.sources, "get", return_value=None), \
                patch.object(images.httpx, "post", return_value=answer(json=body)) as post, \
                patch.object(images, "image_dir", return_value=Path(folder)):
            generated = images.make_for(11, record, mapping)
        self.assertEqual(ask_text.call_count, 1)
        self.assertIn("500 MW solar park in Rajasthan", ask_text.call_args.args[1])
        sent = post.call_args.kwargs["files"]["prompt"][1]
        self.assertIn(director_prompt, sent)
        self.assertIn("No text, writing", sent, "the fixed rules always apply to the editor's scene")
        self.assertEqual(generated.prompt, sent)


class SecretSetting(unittest.TestCase):
    def test_the_key_is_never_returned_by_the_settings_api(self):
        with patch.object(config.settings_service, "get", side_effect=lambda k, d=None: "super-secret" if k == "wf1_image_api_key" else None):
            self.assertEqual(config.snapshot()["wf1_image_api_key"], "")
            entry = next(s for s in config.schema() if s["key"] == "wf1_image_api_key")
            self.assertEqual((entry["type"], entry["is_set"]), ("secret", True))
            self.assertNotIn("super-secret", str(config.schema()) + str(config.snapshot()))
        with self.assertRaises(ValueError) as caught:
            config.validate({"wf1_cloudflare_account_id": "someone@example.com"})
        self.assertIn("not your email", str(caught.exception))
        self.assertEqual(config.validate({"wf1_cloudflare_account_id": "0123456789abcdef0123456789abcdef"})["wf1_cloudflare_account_id"][:4], "0123")
        self.assertIn("pexels", config.SETTINGS["wf1_image_provider"][2])
        self.assertEqual(config.validate({"wf1_image_provider": "huggingface"}), {"wf1_image_provider": "huggingface"})


if __name__ == "__main__":
    unittest.main()
