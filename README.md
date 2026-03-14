# SunoPy

One file. One command. Generate AI music with Suno.

**SunoPy** is a lightweight Python wrapper for [Suno AI](https://suno.com) music generation. Single file, minimal dependencies — just `requests`.

## Requirements

- Python 3.10+
- `requests`
- `playwright` (optional — only needed if Suno triggers captcha on simple-mode generation)

```bash
pip install requests

# Optional: only if you hit captcha issues
pip install playwright && playwright install chromium
```

## Quick Start

### 1. Get Your Cookie

1. Go to [suno.com](https://suno.com) and log in
2. Open DevTools (`F12`)
3. Go to **Application** → **Cookies** → `https://suno.com`
4. Find `__client` and copy its **value** (starts with `eyJ...`)
5. Set it:

```bash
# Environment variable
export SUNO_COOKIE="eyJhbGciOiJS..."

# Or create a .env file next to sunopy.py
echo 'SUNO_COOKIE=eyJhbGciOiJS...' > .env
```

### 2. Generate a Song

```bash
# Describe what you want
python sunopy.py generate "a chill lofi hip hop beat about rainy days"

# Or write your own lyrics
python sunopy.py generate --custom \
  --lyrics "[Verse]\nWalking through the rain\n[Chorus]\nFeel the drops again" \
  --tags "lofi, chill, hip hop" \
  --title "Rainy Walk"
```

Songs download to `./output/` automatically.

## CLI Reference

```
python sunopy.py [--verbose] [--cookie COOKIE] COMMAND [OPTIONS]
```

### `generate`

```bash
python sunopy.py generate [OPTIONS] [PROMPT]

  PROMPT                  Song description (simple mode)
  --custom                Lyrics mode (prompt = lyrics)
  --lyrics TEXT           Lyrics text (implies --custom)
  --tags TEXT             Style/genre tags (custom mode)
  --title TEXT            Song title (custom mode)
  --instrumental          Instrumental only
  --model TEXT            Model version (default: chirp-crow)
  --output-dir, -o DIR    Output directory (default: ./output)
  --no-wait               Return immediately
  --timeout N             Max seconds to wait (default: 300)
```

### `credits`

```bash
python sunopy.py credits
```

### Examples

```bash
# Instrumental synthwave
python sunopy.py generate --instrumental "80s synthwave with neon vibes"

# Deathcore with Turkish lyrics
python sunopy.py generate --custom \
  --tags "deathcore, blast beats, guttural vocals, drop A tuning" \
  --title "Cehennemin Kapisi" \
  --lyrics "[Verse]
Karanlığın derinlerinde kayboldum
Çığlıklar yankılanıyor bu cehennemde

[Chorus]
CEHENNEMIN KAPISI AÇILDI
KAN DÖKÜLDÜ YERE"

# Extended timeout
python sunopy.py generate --timeout 600 "epic orchestral soundtrack"
```

## Python API

### Basic

```python
from sunopy import generate, download

songs = generate("a funky bass groove")

for song in songs:
    print(f"{song.title} — {song.duration}s")
    download(song.audio_url, f"./output/{song.title}.mp3")
```

### Custom Lyrics

```python
songs = generate(
    prompt="[Verse]\nCity lights at midnight\n[Chorus]\nWe own the night",
    custom=True,
    tags="alt rock, indie, driving rhythm",
    title="City Flames",
)
```

### Client Directly

```python
from sunopy import SunoClient

client = SunoClient(cookie="eyJhbG...")
songs = client.generate("dreamy lo-fi hip hop", instrumental=True)
credits = client.get_credits()
```

### All Parameters

```python
songs = generate(
    prompt="your description or lyrics",
    custom=False,           # True = lyrics mode
    tags="pop, upbeat",     # style tags (custom mode)
    title="My Song",        # song title (custom mode)
    instrumental=False,     # instrumental only
    model="chirp-crow",     # model version (v5)
    wait=True,              # wait for completion
    timeout=300,            # max wait in seconds
    cookie="...",           # or set SUNO_COOKIE env var
    headless=True,          # hide browser on captcha fallback
)
```

### Song Object

| Attribute    | Type   | Description              |
|-------------|--------|--------------------------|
| `id`        | str    | Unique song ID           |
| `title`     | str    | Song title               |
| `status`    | str    | `complete`, `streaming`, `error` |
| `audio_url` | str    | Direct MP3 URL           |
| `image_url` | str    | Album art URL            |
| `duration`  | float  | Length in seconds         |
| `lyrics`    | str    | Lyrics text              |
| `style`     | str    | Genre/style tags         |
| `model`     | str    | Model used               |

### Error Handling

```python
from sunopy import generate, AuthError, GenerationError, TimeoutError

try:
    songs = generate("your prompt")
except AuthError:
    print("Bad or expired cookie")
except GenerationError:
    print("Suno rejected the generation")
except TimeoutError:
    print("Took too long")
```

## How It Works

```
__client cookie
  → auth.suno.com (get session → refresh JWT)
  → studio-api.prod.suno.com/api/generate/v2-web/ (create songs)
  → studio-api.prod.suno.com/api/feed/v2?ids=... (poll until done)
  → cdn1.suno.ai/{id}.mp3 (download)
```

If the direct API returns 422 (captcha required), SunoPy falls back to a headless Chromium browser that solves it automatically. Custom mode (lyrics) typically works without captcha.

## Models

| Model | Version |
|-------|---------|
| `chirp-crow` | v5 (latest, default) |
| `chirp-v3-5` | v3.5 |

## Troubleshooting

**`AuthError: No active sessions found`** — Cookie expired. Get a fresh `__client` cookie from suno.com.

**`422 Token validation failed`** — Captcha required. Install playwright: `pip install playwright && playwright install chromium`

**Generation timeout** — Increase with `--timeout 600`

## License

MIT
