"""
Original article images, 768x512. Publisher photos are never stored or published.

  card        (default) drawn locally with Pillow: no external service, no cost
  cloudflare  FLUX.2 klein on Cloudflare Workers AI: a new photograph from the article; for websites marked as
              permitting it, the article's own photo is given to the model as a reference (image-to-image).
              Free allowance of 10,000 neurons a day; needs an account id and API token
  huggingface FLUX.1 schnell through Hugging Face: generated from the article; free monthly credits
  pexels      a licensed stock photo found with keywords from the article (not generated); free key
  openai / gemini  the existing provider key, through its images endpoint (paid)
Every provider falls back to the card if it fails, so a story is never held back by its picture.
"""

import base64
import colorsys
import hashlib
import io
import random
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageStat

from app.ai import prompts
from app.ai.provider import build_ai_client, get_provider_api_key, sanitize_error
from app.automation import ai, config, source_image, sources
from app.utils.logger import get_logger

logger = get_logger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DIR = BACKEND_DIR / "app" / "storage" / "generated_images"
WIDTH, HEIGHT = 768, 512
_DEFAULT_MODELS = {"openai": "gpt-image-1", "gemini": "imagen-3.0-generate-002"}
_CLOUDFLARE_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
_ATTEMPTS = 2                  # per mode, for temporary failures and unusable pictures
_busy: set = set()             # items whose picture is being made right now
_busy_lock = threading.Lock()
FREE_PROVIDERS = ("cloudflare", "huggingface", "pexels")
_ENDPOINTS = {
    "huggingface": "https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell",
    "pexels": "https://api.pexels.com/v1/search",
}
FILE_PATTERN = re.compile(r"^news-\d+-[0-9a-f]{8}\.jpg$")


@dataclass
class Topic:
    company: str = ""
    symbol: str = ""
    sector: str = ""
    category: str = ""
    related: tuple = ()
    headline: str = ""       # the finished article's title, so the picture follows the story
    summary: str = ""        # the finished article's summary, so each story gets its own scene


@dataclass
class Generated:
    path: str
    filename: str
    provider: str
    note: str = ""
    prompt: str = ""
    mode: str = ""            # image-to-image | text-to-image | stock | card
    source_url: str = ""      # the article photo used as a reference (never published)


def image_dir() -> Path:
    configured = config.get_str("wf1_image_dir")
    path = Path(configured) if configured else DEFAULT_DIR
    if not path.is_absolute():
        path = BACKEND_DIR / path
    return path


def public_reference(filename: str) -> Optional[str]:
    """Value for news.thumbnail, or None when the website cannot reach the folder."""
    prefix = config.get_str("wf1_image_public_prefix").rstrip("/")
    if not prefix:
        return None
    value = f"{prefix}/{filename}"
    return value if len(value) <= 255 else None


def _font(size: int):
    return ImageFont.load_default(size=size)


def _ascii(value: str) -> str:
    return (value or "").replace("₹", "Rs ").encode("latin-1", "ignore").decode("latin-1").strip()


def _wrap(draw, value: str, font, width: int, lines: int) -> list[str]:
    result, current = [], ""
    for word in value.split():
        candidate = f"{current} {word}".strip()
        if draw.textlength(candidate, font=font) <= width or not current:
            current = candidate
        else:
            result.append(current)
            current = word
    if current:
        result.append(current)
    return result[:lines]


def render_card(topic: Topic, seed: str) -> Image.Image:
    """An abstract market graphic labelled with the subject. Deterministic per item."""
    digest = hashlib.sha256(f"{seed}|{topic.sector}|{topic.symbol}".encode()).digest()
    rng = random.Random(digest)
    hue = (hashlib.sha256((topic.sector or topic.category or "market").encode()).digest()[0]) / 255

    def rgb(h, s, v):
        return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h % 1, s, v))

    top, bottom = rgb(hue, 0.65, 0.20), rgb(hue + 0.08, 0.75, 0.07)
    image = Image.new("RGB", (WIDTH, HEIGHT), top)
    draw = ImageDraw.Draw(image, "RGBA")
    for y in range(HEIGHT):
        t = y / HEIGHT
        draw.line([(0, y), (WIDTH, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    for x in range(0, WIDTH, 100):
        draw.line([(x, 0), (x, HEIGHT)], fill=(255, 255, 255, 10))
    for y in range(0, HEIGHT, 75):
        draw.line([(0, y), (WIDTH, y)], fill=(255, 255, 255, 10))

    # abstract skyline of bars: deliberately without trend or up/down colours, so
    # the picture can never suggest a price move the story does not report
    accent = rgb(hue + 0.45, 0.35, 1.0)
    base_y = HEIGHT - 28
    for x in range(32, WIDTH - 32, 34):
        height = rng.uniform(35, 160)
        draw.rounded_rectangle([x, base_y - height, x + 18, base_y], radius=4, fill=accent + (int(rng.uniform(35, 105)),))
    for ring in range(3):
        cx, cy, r = rng.uniform(WIDTH * 0.70, WIDTH * 0.93), rng.uniform(HEIGHT * 0.12, HEIGHT * 0.37), 45 + ring * 28
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=accent + (45,), width=3)

    label = _ascii(topic.sector or topic.category or "Stock Market").upper()
    draw.rectangle([56, 68, 66, 106], fill=accent)
    draw.text((84, 72), label[:40], font=_font(26), fill=accent)
    heading = _ascii(topic.company or (f"{topic.category} Update" if topic.category else "Market Update"))
    y = 132
    for line in _wrap(draw, heading, _font(54), WIDTH - 112, 2):
        draw.text((56, y), line, font=_font(54), fill=(255, 255, 255))
        y += 66
    chips = [s for s in (topic.symbol, *topic.related) if s][:5]
    x = 56
    for chip in chips:
        chip = _ascii(chip)
        w = int(draw.textlength(chip, font=_font(24))) + 30
        draw.rounded_rectangle([x, y + 14, x + w, y + 56], radius=10, fill=(255, 255, 255, 28), outline=(255, 255, 255, 80))
        draw.text((x + 15, y + 20), chip, font=_font(24), fill=(255, 255, 255))
        x += w + 12
    return image


def viewpoint_for(seed: str, variation: int = 0, reference: bool = False) -> str:
    """A stable camera viewpoint per story; a regeneration moves on to the next one."""
    choices = prompts.REFERENCE_VIEWPOINTS if reference else prompts.VIEWPOINTS
    start = int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16)
    return choices[(start + variation) % len(choices)]


class TooClose(RuntimeError):
    """The new picture is essentially the source photo again."""


def resemblance(a: Image.Image, b: Image.Image, size: int) -> float:
    """Correlation of the two layouts (1 = same arrangement of light and dark, 0 = unrelated)."""
    def vector(image: Image.Image) -> list:
        values = list(image.convert("L").resize((size, size), Image.LANCZOS).tobytes())
        mean = sum(values) / len(values)
        values = [v - mean for v in values]
        length = sum(v * v for v in values) ** 0.5 or 1.0
        return [v / length for v in values]

    return sum(x * y for x, y in zip(vector(a), vector(b)))


def _check_new(image: Image.Image, reference: Image.Image) -> None:
    # measured on real output (fine / coarse): near copy 0.87 / 0.95, same layout re-shot 0.75 / 0.82 (refused),
    # a close-up of the same subject 0.65 / 0.72, a new composition 0.35 / 0.64 or less
    source = _fit(reference)
    fine, coarse = resemblance(image, source, 32), resemblance(image, source, 8)
    if fine > 0.7 or coarse > 0.8:
        raise TooClose(f"the result stayed too close to the source photo (similarity {fine:.2f})")


def _prompt(topic: Topic, viewpoint: str = "", reference: Optional[Image.Image] = None) -> str:
    """The instruction for this story: the AI photo editor's scene (it may look at the reference photo), with the fixed rules."""
    viewpoint = viewpoint or viewpoint_for(topic.headline)
    scene = ""
    if (topic.summary or "").strip() or reference is not None:
        picture = None
        if reference is not None:
            buffer = io.BytesIO()
            small = reference.copy()
            small.thumbnail((768, 768))
            small.save(buffer, "JPEG", quality=85)
            picture = buffer.getvalue()
        user = prompts.image_director_user(topic.headline, topic.summary, company=topic.company, sector=topic.sector,
                                           category=topic.category, viewpoint=viewpoint, has_photo=reference is not None)
        answer = ai.ask_text(prompts.IMAGE_DIRECTOR_SYSTEM, user, max_tokens=900, timeout=40,
                             **({"image_jpeg": picture} if picture else {}))
        if answer and len(answer) >= 20:
            scene = answer
    if not scene:
        scene = prompts.image_prompt(photo_query(topic), summary=topic.summary)
    return prompts.photo_prompt(scene, viewpoint, has_reference=reference is not None)


def _supports_image_to_image(provider: str) -> bool:
    """Only Cloudflare Workers AI (@cf/black-forest-labs/flux-2-klein-4b) is used for image-to-image."""
    return provider == "cloudflare"


def _ai_image(provider: str, topic: Topic, prompt: Optional[str] = None) -> Image.Image:
    if not get_provider_api_key(provider):
        raise RuntimeError(f"no {provider} API key configured")
    client = build_ai_client(provider)
    if client is None:
        raise RuntimeError(f"{provider} client unavailable")
    model = config.get_str("wf1_image_model") or _DEFAULT_MODELS[provider]
    options = {"model": model, "prompt": prompt or _prompt(topic), "n": 1, "timeout": 90}
    if model.startswith("gpt-image"):
        options["size"] = "1536x1024"
    else:
        options["size"] = "1024x1024"
        options["response_format"] = "b64_json"
    response = client.images.generate(**options)
    payload = response.data[0].b64_json
    if not payload:
        raise RuntimeError("image service returned no image data")
    return _fit(Image.open(io.BytesIO(base64.b64decode(payload))))


def _fit(image: Image.Image) -> Image.Image:
    """Centre-crop to 3:2 (768x512) and size for the website."""
    image = image.convert("RGB")
    ratio = WIDTH / HEIGHT
    w, h = image.size
    if w / h > ratio:
        cut = int((w - h * ratio) / 2)
        image = image.crop((cut, 0, w - cut, h))
    else:
        cut = int((h - w / ratio) / 2)
        image = image.crop((0, cut, w, h - cut))
    return image.resize((WIDTH, HEIGHT), Image.LANCZOS)


# ── free services ─────────────────────────────────────────────────────

def _token() -> str:
    token = config.get_str("wf1_image_api_key")
    if not token:
        raise RuntimeError("no image service key is saved in Settings")
    return token


def _check(response: "httpx.Response") -> None:
    if response.status_code >= 400:
        detail = ""
        try:
            body = response.json()
            detail = str(body.get("error") or body.get("errors") or body.get("message") or "")[:160]
        except Exception:
            pass
        reason = {401: "the key was refused", 403: "the key was refused", 404: "the service did not recognise the account or model",
                  429: "the free allowance is used up for now"}.get(
            response.status_code, f"HTTP {response.status_code}")
        raise RuntimeError(f"{reason}{f' ({detail})' if detail else ''}")


def _cloudflare_image(topic: Topic, prompt: Optional[str] = None, reference: Optional[Image.Image] = None,
                      seed: Optional[int] = None) -> Image.Image:
    account = config.get_str("wf1_cloudflare_account_id")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", account):
        raise RuntimeError("the Cloudflare account ID in Settings is not valid: it is the 32-character code from dash.cloudflare.com, "
                           "not an email address" if account else "the Cloudflare account ID is not saved in Settings")
    model = _CLOUDFLARE_MODEL
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
    headers = {"Authorization": f"Bearer {_token()}"}
    prompt_text = prompt or _prompt(topic, reference=reference)
    # FLUX.2 klein requires multipart/form-data for both image-to-image and text-to-image;
    # input reference images must be smaller than 512x512.
    files = {"prompt": (None, prompt_text), "width": (None, str(WIDTH)), "height": (None, str(HEIGHT))}
    if seed is not None:
        files["seed"] = (None, str(seed))
    if reference is not None:
        small = reference.copy()
        small.thumbnail((511, 511))
        buffer = io.BytesIO()
        small.save(buffer, "PNG")
        files["input_image_0"] = ("reference.png", buffer.getvalue(), "image/png")
    response = httpx.post(url, timeout=120, headers=headers, files=files)
    _check(response)
    body = response.json()
    payload = (body.get("result") or body).get("image")
    if not payload:
        raise RuntimeError("Cloudflare returned no image")
    return _fit(Image.open(io.BytesIO(base64.b64decode(payload))))


def _huggingface_image(topic: Topic, prompt: Optional[str] = None) -> Image.Image:
    response = httpx.post(_ENDPOINTS["huggingface"], timeout=120, headers={"Authorization": f"Bearer {_token()}", "Accept": "image/jpeg"},
                          json={"inputs": prompt or _prompt(topic)})
    _check(response)
    if not response.headers.get("content-type", "").startswith("image/"):
        raise RuntimeError("Hugging Face returned no image")
    return _fit(Image.open(io.BytesIO(response.content)))


# what a photo search should look for, by words in the headline, then sector, then category
_WORD_QUERIES = (
    (("oil", "crude", "petroleum", "refinery"), "oil refinery"), (("gold", "silver", "bullion"), "gold bars"),
    (("rupee", "currency", "forex", "dollar"), "Indian rupee notes and coins"),
    (("bond", "bonds", "debt", "funding", "financing", "fundraising", "borrowing"), "bank building and finance documents"), (("solar", "renewable", "wind", "hydrogen"), "solar panels"),
    (("bank", "lender", "loan", "nbfc"), "bank building"), (("ipo", "listing", "listed", "subscription"), "stock exchange trading screen"),
    (("pharma", "drug", "medicine", "hospital", "healthcare"), "pharmaceutical laboratory"),
    (("steel", "metal", "mining", "cement"), "steel factory"), (("electric", "ev", "vehicle", "auto", "car", "tractor"), "electric car"),
    (("software", "cloud", "ai", "artificial", "tech", "cyber", "data"), "software office technology"),
    (("airline", "flight", "aviation", "airport"), "airplane airport"), (("telecom", "5g", "spectrum", "mobile"), "telecom tower"),
    (("real", "housing", "property", "realty"), "city buildings real estate"), (("power", "energy", "electricity", "coal"), "power plant"),
    (("retail", "consumer", "fmcg", "food"), "shopping retail"), (("insurance",), "insurance documents"),
    (("farm", "agri", "crop", "fertiliser", "fertilizer", "sugar"), "farm field"), (("port", "shipping", "logistics", "railway"), "container port"),
)
_SECTOR_QUERIES = {"banking": "bank building", "raw material": "steel factory", "it": "software office technology", "information technology": "software office technology",
                   "pharma": "pharmaceutical laboratory", "healthcare": "pharmaceutical laboratory", "automobile": "electric car",
                   "energy": "power plant", "power": "power plant", "metals": "steel factory", "fmcg": "shopping retail",
                   "realty": "city buildings real estate", "telecom": "telecom tower", "infrastructure": "construction site"}
_CATEGORY_QUERIES = {"currency": "Indian rupee notes and coins", "commodity": "gold bars", "indian ipo": "stock exchange trading screen",
                     "global": "world map economy", "indian economics": "india economy city", "indian market": "stock market trading screen"}


def photo_query(topic: Topic) -> str:
    """Words for a stock-photo search, from the article rather than from any company name."""
    words = set(re.findall(r"[a-z0-9]+", f"{topic.headline} {topic.sector}".lower()))
    for triggers, query in _WORD_QUERIES:
        if words & set(triggers):
            return query
    for key, query in _SECTOR_QUERIES.items():
        if key in (topic.sector or "").lower():
            return query
    return _CATEGORY_QUERIES.get((topic.category or "").strip().lower(), "stock market trading screen")


def _pexels_image(topic: Topic, seed: str) -> tuple[Image.Image, str]:
    headers = {"Authorization": _token()}
    photos = []
    for query in (photo_query(topic), "stock market trading screen"):
        response = httpx.get(_ENDPOINTS["pexels"], timeout=30, headers=headers,
                             params={"query": query, "per_page": 15, "orientation": "landscape"})
        _check(response)
        photos = response.json().get("photos") or []
        if photos:
            break
    if not photos:
        raise RuntimeError("Pexels found no photo")
    photo = photos[int(hashlib.sha256(seed.encode()).hexdigest(), 16) % len(photos)]   # the same story always gets the same photo
    source = photo["src"].get("large2x") or photo["src"].get("large") or photo["src"]["original"]
    download = httpx.get(source, timeout=60)
    _check(download)
    return _fit(Image.open(io.BytesIO(download.content))), f"Photo by {photo.get('photographer', 'unknown')} on Pexels"


def try_provider(provider: str, topic: Topic, seed: str, prompt: Optional[str] = None,
                 reference: Optional[Image.Image] = None, variation: int = 0) -> tuple[Image.Image, str]:
    """(picture, note) from one provider. Raises when it cannot deliver."""
    if provider == "cloudflare":
        number = (int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16) + variation) % 2_000_000_000
        return _cloudflare_image(topic, prompt=prompt, reference=reference, seed=number), ""
    if provider == "huggingface":
        return _huggingface_image(topic, prompt=prompt), ""
    if provider == "pexels":
        return _pexels_image(topic, seed)
    return _ai_image(provider, topic, prompt=prompt), ""


def _usable(image: Image.Image) -> None:
    """Refuse an empty or broken result before it can become a thumbnail."""
    if image.size != (WIDTH, HEIGHT) or max(ImageStat.Stat(image.resize((64, 64))).stddev) < 6:
        raise RuntimeError("the image service returned a blank or broken picture")


def _attempt(provider: str, topic: Topic, seed: str, prompt: str, reference: Optional[Image.Image],
             variation: int) -> tuple[Image.Image, str]:
    """Up to _ATTEMPTS tries; a refused key, bad setting or used-up allowance is not retried."""
    for number in range(1, _ATTEMPTS + 1):
        try:
            image, note = try_provider(provider, topic, seed, prompt=prompt, reference=reference, variation=variation)
            _usable(image)
            return image, note
        except Exception as exc:
            permanent = any(t in str(exc) for t in ("refused", "not valid", "not saved", "not recognise", "allowance", "no image service key", "API key"))
            logger.warning(f"Image attempt {number}/{_ATTEMPTS} with {provider} failed: {sanitize_error(exc)[:200]}")
            if permanent or number == _ATTEMPTS:
                raise


def reference_allowed(record: dict) -> bool:
    """Only when the operator has marked this website's photos as usable for reference."""
    source = sources.get(record.get("source_id", ""))
    return bool(source and getattr(source, "image_reference", False))


def make_for(item_id: int, record: dict, mapping, variation: int = 0) -> Generated:
    """The picture for one story. Used only once the story is cleared to go live (or a person asks for a new one).

    With permission for the website, the article's own photo is the reference (image-to-image); otherwise, or when
    that fails, the picture is made from the article's text alone.
    """
    primary = mapping.primary or {}
    draft = record.get("draft") or {}
    topic = Topic(
        company=primary.get("name", ""), symbol=primary.get("symbol", ""), sector=mapping.sector,
        category=(record.get("analysis") or {}).get("category") or record.get("category_hint", ""),
        related=tuple(s["symbol"] for s in mapping.related[:3]),
        headline=draft.get("title") or record.get("title", ""),
        summary=draft.get("summary") or record.get("summary", ""),
    )
    provider = "cloudflare"
    seed = record.get("url", str(item_id))
    with _busy_lock:
        if item_id in _busy:
            raise RuntimeError("the picture for this story is already being made")
        _busy.add(item_id)
    try:
        reference, source_url, why = None, "", ""
        if not reference_allowed(record):
            why = "article photo not used: the website is not marked as permitting it"
        else:
            reference, source_url, why = source_image.reference_for(record)
            why = f"article photo unavailable ({why}); made from the text" if reference is None else ""
        generated = generate(item_id, seed, topic, provider, reference=reference, variation=variation)
        if generated.mode == "image-to-image":
            generated.source_url = source_url
        if why and not generated.note:
            generated.note = why
        logger.info(f"Image for item {item_id}: provider={generated.provider} model={_CLOUDFLARE_MODEL} "
                    f"mode={generated.mode} source={source_url or record.get('image_url') or '-'} "
                    f"note={generated.note or '-'}")
        return generated
    finally:
        with _busy_lock:
            _busy.discard(item_id)


def generate(item_id: int, seed: str, topic: Topic, provider: str, reference: Optional[Image.Image] = None,
             variation: int = 0) -> Generated:
    """Image-to-image when a reference is given, then text-to-image, then the local card: never an empty thumbnail.

    A transformed picture that still looks like the source is discarded (one more try from another viewpoint).
    """
    note, image, used, mode, prompt_used = "", None, provider, "", "Local abstract market card"
    viewpoint = viewpoint_for(seed, variation)
    if provider == "pexels":
        prompt_used = f"Pexels search: {photo_query(topic)}"
    plans = []
    if _supports_image_to_image(provider) and reference is not None:
        plans += [("image-to-image", reference, viewpoint_for(seed, variation + step, reference=True), variation + step)
                  for step in range(2)]
    if provider in ("openai", "gemini", *FREE_PROVIDERS):
        plans.append(("stock" if provider == "pexels" else "text-to-image", None, viewpoint, variation))
    skip_reference = False
    for plan, picture, angle, number in plans:
        if picture is not None and skip_reference:
            continue
        try:
            if provider != "pexels":
                prompt_used = _prompt(topic, angle, picture)
            candidate, extra = _attempt(provider, topic, seed, prompt_used, picture, number)
            if picture is not None:
                _check_new(candidate, picture)
            image, mode, note = candidate, plan, extra or ("" if plan == "image-to-image" else note)
            break
        except TooClose as exc:
            note = f"image-to-image rejected: {exc}"
            logger.warning(note)
        except Exception as exc:
            failed = "image-to-image" if picture is not None else f"{provider} image"
            note = f"{failed} failed: {sanitize_error(exc)[:200]}"
            skip_reference = True                       # a service problem: do not send the photo again
            logger.warning(note)
    if image is None:
        image = render_card(topic, seed)
        used, mode = "card", "card"
        note = f"{note}; used local card" if note else ""
    directory = image_dir()
    directory.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256((f"{seed}|{variation}" if variation else seed).encode()).hexdigest()[:8]
    filename = f"news-{item_id}-{name}.jpg"
    target = directory / filename
    temporary = target.with_suffix(".part")
    image.save(temporary, "JPEG", quality=86, optimize=True)
    with Image.open(temporary) as saved:
        saved.verify()                              # a half-written file is never published
    temporary.replace(target)
    return Generated(str(target), filename, used, note, prompt_used, mode)
