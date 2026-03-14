#!/usr/bin/env python3
"""
sunopy - A Python wrapper for Suno AI music generation.

Uses browser cookie authentication to talk directly to Suno's API.

Usage as library:
    from sunopy import SunoClient, generate, download

Usage as CLI:
    python sunopy.py generate "a happy pop song about coding"
    python sunopy.py generate --custom --lyrics "verse..." --tags "pop" --title "My Song"
    python sunopy.py credits
"""

__version__ = "0.2.0"

import requests
import json
import time
import os
import logging
import argparse
import pathlib
import threading
import re
from dataclasses import dataclass
from typing import Optional

try:
    from playwright.sync_api import sync_playwright
    _HAS_PLAYWRIGHT = True
except ImportError:
    _HAS_PLAYWRIGHT = False


def _load_dotenv() -> None:
    """Load .env file from the same directory as this script (no deps needed)."""
    env_path = pathlib.Path(__file__).parent / ".env"
    if not env_path.exists():
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


_load_dotenv()

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SUNO_BASE = "https://studio-api.prod.suno.com"
AUTH_BASE = "https://auth.suno.com"
CLERK_JS_VERSION = "5.117.0"
CLERK_API_VERSION = "2025-11-10"

log = logging.getLogger("sunopy")

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class SunoError(Exception):
    """Base exception for all sunopy errors."""


class AuthError(SunoError):
    """Raised when authentication fails or credentials are missing."""


class GenerationError(SunoError):
    """Raised when music generation fails on the server side."""


class TimeoutError(SunoError):
    """Raised when polling for results exceeds the configured timeout."""


class CaptchaError(SunoError):
    """Raised when captcha solving fails."""


# ---------------------------------------------------------------------------
# Song dataclass
# ---------------------------------------------------------------------------

@dataclass
class Song:
    """Container for a generated song result."""

    id: str = ""
    title: str = ""
    status: str = ""
    audio_url: str = ""
    image_url: str = ""
    duration: float = 0.0
    lyrics: str = ""
    style: str = ""
    model: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Song":
        """Parse a song from the Suno API response."""
        metadata = d.get("metadata", {})
        if not isinstance(metadata, dict):
            metadata = {}
        return cls(
            id=d.get("id", ""),
            title=d.get("title", ""),
            status=d.get("status", ""),
            audio_url=d.get("audio_url", ""),
            image_url=d.get("image_large_url") or d.get("image_url", ""),
            duration=float(d.get("duration", 0) or 0),
            lyrics=metadata.get("prompt", ""),
            style=metadata.get("tags", ""),
            model=d.get("model_name", ""),
        )

    def __str__(self) -> str:
        return (
            f"Song(id={self.id!r}, title={self.title!r}, "
            f"status={self.status!r}, duration={self.duration}s)"
        )


# ---------------------------------------------------------------------------
# BrowserCaptchaSolver - headless browser fallback for hCaptcha
# ---------------------------------------------------------------------------

class BrowserCaptchaSolver:
    """Handles Suno's hCaptcha by automating a headless browser via Playwright.

    The browser loads Suno's create page with the user's cookie.
    The invisible hCaptcha auto-solves in the browser context, and we
    intercept the generation response from the network.
    """

    def __init__(self, cookie: str, headless: bool = True):
        if not _HAS_PLAYWRIGHT:
            raise CaptchaError(
                "playwright is required for captcha fallback. "
                "Run: pip install playwright && playwright install chromium"
            )
        self._cookie = cookie
        self._headless = headless
        self._browser = None
        self._page = None
        self._pw = None

    def _ensure_browser(self) -> None:
        """Launch browser and set up the Suno session if not already running."""
        if self._page is not None:
            return
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self._headless)
        context = self._browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/133.0.0.0 Safari/537.36"
            )
        )
        context.add_cookies([{
            "name": "__client",
            "value": self._cookie,
            "domain": ".suno.com",
            "path": "/",
            "httpOnly": False,
            "secure": True,
            "sameSite": "None",
        }])
        self._page = context.new_page()
        log.info("Browser launched, navigating to Suno create page...")
        self._page.goto("https://suno.com/create", wait_until="load", timeout=60000)
        log.info("Suno create page loaded.")

    def solve_and_generate(
        self,
        prompt: str,
        custom: bool = False,
        tags: Optional[str] = None,
        title: Optional[str] = None,
        instrumental: bool = False,
        model: str = "v5",
        timeout: int = 300,
    ) -> list[dict]:
        """Generate music via the browser, bypassing captcha.

        Returns raw clip dicts from the Suno API response.
        """
        self._ensure_browser()
        page = self._page

        gen_response: dict = {"data": None, "error": None}

        def handle_response(response):
            if "/api/generate/" not in response.url:
                return
            if response.status == 200:
                try:
                    gen_response["data"] = response.json()
                except Exception:
                    pass
            else:
                try:
                    gen_response["error"] = response.text()
                except Exception:
                    gen_response["error"] = f"HTTP {response.status}"

        page.on("response", handle_response)

        try:
            if custom:
                adv_btn = page.get_by_role("button", name="Advanced")
                if adv_btn.is_visible():
                    adv_btn.click()
                    page.wait_for_timeout(1000)

                lyrics_box = page.locator("textarea").first
                if lyrics_box.is_visible():
                    lyrics_box.fill(prompt)

                if tags:
                    style_input = page.get_by_role(
                        "textbox",
                        name=re.compile(r"Style|Genre|pop", re.IGNORECASE),
                    )
                    if style_input.count() > 0 and style_input.first.is_visible():
                        style_input.first.fill(tags)

                if title:
                    title_input = page.get_by_role(
                        "textbox",
                        name=re.compile(r"Title|Song name", re.IGNORECASE),
                    )
                    if title_input.count() > 0 and title_input.first.is_visible():
                        title_input.first.fill(title)
            else:
                desc_box = page.get_by_role("textbox").first
                desc_box.fill(prompt)

            if instrumental:
                instr_btn = page.get_by_role(
                    "button",
                    name=re.compile(r"Instrumental", re.IGNORECASE),
                )
                if instr_btn.is_visible():
                    instr_btn.click()

            create_btn = page.get_by_role("button", name="Create song")
            create_btn.wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(1000)
            create_btn.click()
            log.info("Clicked Create - waiting for captcha and generation...")

            deadline = time.time() + 60
            while time.time() < deadline:
                if gen_response["data"] is not None:
                    break
                if gen_response["error"] is not None:
                    raise GenerationError(f"Generation failed: {gen_response['error']}")
                page.wait_for_timeout(1000)

            if gen_response["data"] is None:
                raise TimeoutError("Timed out waiting for generation response")

            return gen_response["data"].get("clips", [])

        finally:
            page.remove_listener("response", handle_response)

    def close(self) -> None:
        """Close the browser."""
        if self._browser:
            self._browser.close()
            self._browser = None
            self._page = None
        if self._pw:
            self._pw.stop()
            self._pw = None


# ---------------------------------------------------------------------------
# SunoAuth - cookie-based token management
# ---------------------------------------------------------------------------

class SunoAuth:
    """Manages Suno authentication with automatic token refresh via auth.suno.com."""

    def __init__(self, cookie: str):
        self.cookie = cookie
        self._client_token: Optional[str] = None
        self.session_id: Optional[str] = None
        self.token: Optional[str] = None
        self._lock = threading.Lock()
        self._parse_cookie()
        self._extract_session_id()
        self._refresh_token()

    def _parse_cookie(self) -> None:
        """Extract the __client token from the cookie string.

        Accepts either:
          - A full cookie header: "__client=eyJ...; __session=eyJ...; ..."
          - Just the __client JWT value: "eyJhbG..."
        """
        cookie = self.cookie.strip()
        if cookie.startswith("eyJ") and "=" not in cookie.split(";")[0].split("eyJ")[0]:
            self._client_token = cookie
        elif "__client=" in cookie:
            for part in cookie.split(";"):
                part = part.strip()
                if part.startswith("__client=") and not part.startswith("__client_"):
                    self._client_token = part.split("=", 1)[1].strip()
                    break

        if not self._client_token:
            raise AuthError(
                "Could not extract __client token from cookie. "
                "Copy the __client cookie value from suno.com DevTools."
            )
        log.debug("Extracted __client token (length=%d)", len(self._client_token))

    def _clerk_params(self) -> dict:
        """Common query parameters for Clerk API calls."""
        return {
            "_is_native": "true",
            "_clerk_js_version": CLERK_JS_VERSION,
            "__clerk_api_version": CLERK_API_VERSION,
        }

    def _extract_session_id(self) -> None:
        """Extract session ID from auth.suno.com client endpoint."""
        resp = requests.get(
            f"{AUTH_BASE}/v1/client",
            headers={"Authorization": self._client_token},
            params=self._clerk_params(),
        )
        resp.raise_for_status()
        data = resp.json()

        session_id = data.get("response", {}).get("last_active_session_id")
        if not session_id:
            sessions = data.get("response", {}).get("sessions", [])
            if sessions:
                session_id = sessions[0].get("id")

        if not session_id:
            raise AuthError("No active sessions found. Cookie may be expired.")

        self.session_id = session_id
        log.debug("Extracted session ID: %s", self.session_id)

    def _refresh_token(self) -> None:
        """Refresh JWT access token via auth.suno.com."""
        resp = requests.post(
            f"{AUTH_BASE}/v1/client/sessions/{self.session_id}/tokens",
            headers={"Authorization": self._client_token},
            params=self._clerk_params(),
        )
        resp.raise_for_status()
        self.token = resp.json().get("jwt")
        if not self.token:
            raise AuthError("Token refresh returned no JWT. Session may be expired.")
        log.debug("Token refreshed successfully.")

    def get_headers(self) -> dict:
        """Return request headers with a fresh auth token (thread-safe)."""
        with self._lock:
            self._refresh_token()
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
        }


# ---------------------------------------------------------------------------
# SunoClient - direct Suno studio API
# ---------------------------------------------------------------------------

class SunoClient:
    """Suno client using browser cookie authentication.

    Talks directly to studio-api.prod.suno.com. Requires the __client cookie
    value from your browser's developer tools while logged into suno.com.
    """

    def __init__(self, cookie: Optional[str] = None, headless: bool = True):
        self.cookie = cookie or os.environ.get("SUNO_COOKIE", "")
        if not self.cookie:
            raise AuthError(
                "No cookie provided. Set SUNO_COOKIE env var or pass cookie= parameter."
            )
        self.auth = SunoAuth(self.cookie)
        self._browser_solver: Optional[BrowserCaptchaSolver] = None
        self._headless = headless

    def _get_browser_solver(self) -> BrowserCaptchaSolver:
        """Lazily initialize the browser-based captcha solver."""
        if self._browser_solver is None:
            raw_cookie = self.auth._client_token or self.cookie
            self._browser_solver = BrowserCaptchaSolver(
                cookie=raw_cookie, headless=self._headless
            )
        return self._browser_solver

    def generate(
        self,
        prompt: str,
        custom: bool = False,
        tags: Optional[str] = None,
        title: Optional[str] = None,
        instrumental: bool = False,
        model: str = "chirp-crow",
        wait: bool = True,
        timeout: int = 300,
    ) -> list[Song]:
        """Generate music from a text prompt.

        Tries the direct API first. If it fails (e.g. captcha required),
        falls back to headless browser generation.

        Args:
            prompt: Description of the song (or lyrics if custom=True).
            custom: If True, treat prompt as lyrics and use tags/title.
            tags: Genre/style tags (only used when custom=True).
            title: Song title (only used when custom=True).
            instrumental: Generate instrumental-only track.
            model: Model version to use.
            wait: If True, poll until generation completes.
            timeout: Maximum seconds to wait for completion.

        Returns:
            List of Song objects (typically 2 per generation).
        """
        headers = self.auth.get_headers()

        payload: dict = {
            "mv": model,
            "make_instrumental": instrumental,
            "prompt": "",
            "generation_type": "TEXT",
            "tags": "",
            "negative_tags": "",
            "title": "",
            "override_fields": [],
            "continue_clip_id": None,
            "continue_at": None,
            "metadata": {
                "web_client_pathname": "/create",
                "is_max_mode": False,
                "is_mumble": False,
                "create_mode": "custom" if custom else "song",
                "disable_volume_normalization": False,
                "can_control_sliders": ["weirdness_constraint", "style_weight"],
            },
        }

        if custom:
            payload["prompt"] = prompt
            payload["tags"] = tags or ""
            payload["title"] = title or "Untitled"
        else:
            payload["gpt_description_prompt"] = prompt

        log.info("Sending generation request (model=%s, custom=%s)...", model, custom)
        try:
            resp = requests.post(
                f"{SUNO_BASE}/api/generate/v2-web/", headers=headers, json=payload
            )
            resp.raise_for_status()
            data = resp.json()

            clips = data.get("clips", [])
            if not clips:
                raise GenerationError(f"No clips returned from API: {data}")

            song_ids = [c["id"] for c in clips]
            log.info("Generation started. Song IDs: %s", song_ids)

            if wait:
                return self._poll(song_ids, timeout=timeout)
            return [Song.from_dict(c) for c in clips]

        except (requests.exceptions.HTTPError, GenerationError) as exc:
            log.warning("Direct API failed (%s), falling back to browser...", exc)
            solver = self._get_browser_solver()
            clips = solver.solve_and_generate(
                prompt=prompt,
                custom=custom,
                tags=tags,
                title=title,
                instrumental=instrumental,
                model=model,
                timeout=timeout,
            )
            if not clips:
                raise GenerationError("No clips returned from browser generation")
            song_ids = [c["id"] for c in clips]
            log.info("Browser generation started. Song IDs: %s", song_ids)
            if wait:
                return self._poll(song_ids, timeout=timeout)
            return [Song.from_dict(c) for c in clips]

    def _poll(
        self, ids: list[str], interval: int = 10, timeout: int = 300
    ) -> list[Song]:
        """Poll until all songs are complete or an error occurs."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            headers = self.auth.get_headers()
            id_str = ",".join(ids)
            resp = requests.get(
                f"{SUNO_BASE}/api/feed/v2?ids={id_str}", headers=headers
            )
            resp.raise_for_status()
            data = resp.json()
            songs = data.get("clips", data) if isinstance(data, dict) else data

            if all(
                s.get("status") in ("streaming", "complete") and s.get("audio_url")
                for s in songs
            ):
                log.info("All songs complete.")
                return [Song.from_dict(s) for s in songs]

            statuses = [s.get("status", "unknown") for s in songs]
            if any(s == "error" for s in statuses):
                raise GenerationError(f"Generation failed: {songs}")

            log.info("Status: %s - waiting %ds...", statuses, interval)
            time.sleep(interval)

        raise TimeoutError(f"Generation timed out after {timeout}s")

    def get_credits(self) -> dict:
        """Get remaining credits / billing info."""
        headers = self.auth.get_headers()
        resp = requests.get(f"{SUNO_BASE}/api/billing/info/", headers=headers)
        resp.raise_for_status()
        return resp.json()


# Backward compatibility alias
CookieClient = SunoClient


# ---------------------------------------------------------------------------
# Standalone helpers
# ---------------------------------------------------------------------------

def _sanitize_filename(name: str) -> str:
    """Remove special characters from a filename."""
    name = re.sub(r'[^\w\s\-]', '', name, flags=re.UNICODE)
    name = re.sub(r'\s+', '_', name.strip())
    return name or "untitled"


def download(url: str, path: str) -> pathlib.Path:
    """Download an audio file from a URL to a local path.

    Args:
        url: The audio URL (e.g. Song.audio_url).
        path: Local file path to save to.

    Returns:
        pathlib.Path of the saved file.
    """
    dest = pathlib.Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    log.info("Downloading %s -> %s", url, dest)
    resp = requests.get(url, stream=True, timeout=120)
    resp.raise_for_status()

    with open(dest, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            if chunk:
                f.write(chunk)

    log.info("Downloaded %.1f KB to %s", dest.stat().st_size / 1024, dest)
    return dest


def generate(
    prompt: str,
    custom: bool = False,
    tags: Optional[str] = None,
    title: Optional[str] = None,
    instrumental: bool = False,
    model: str = "chirp-crow",
    wait: bool = True,
    timeout: int = 300,
    cookie: Optional[str] = None,
    headless: bool = True,
) -> list[Song]:
    """Convenience function to generate music.

    Reads SUNO_COOKIE from env if cookie is not passed explicitly.

    Args:
        prompt: Song description or lyrics.
        custom: Use custom mode (prompt = lyrics).
        tags: Style tags for custom mode.
        title: Song title for custom mode.
        instrumental: Instrumental-only.
        model: Model version.
        wait: Wait for completion.
        timeout: Max wait seconds.
        cookie: Suno browser cookie string.
        headless: Run browser in headless mode (for captcha fallback).

    Returns:
        List of Song objects.
    """
    client = SunoClient(cookie=cookie, headless=headless)
    return client.generate(
        prompt=prompt,
        custom=custom,
        tags=tags,
        title=title,
        instrumental=instrumental,
        model=model,
        wait=wait,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="sunopy",
        description="Suno AI music generation CLI",
    )
    parser.add_argument("--version", action="version", version=f"sunopy {__version__}")
    parser.add_argument("--cookie", default=None, help="Suno __client cookie (or set SUNO_COOKIE)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    gen_parser = subparsers.add_parser("generate", help="Generate music")
    gen_parser.add_argument("prompt", nargs="?", default=None, help="Song description prompt")
    gen_parser.add_argument("--custom", action="store_true", help="Use custom mode (prompt as lyrics)")
    gen_parser.add_argument("--lyrics", default=None, help="Lyrics text (implies --custom)")
    gen_parser.add_argument("--tags", default=None, help="Style/genre tags for custom mode")
    gen_parser.add_argument("--title", default=None, help="Song title for custom mode")
    gen_parser.add_argument("--instrumental", action="store_true", help="Generate instrumental only")
    gen_parser.add_argument("--model", default=None, help="Model version (default: chirp-crow)")
    gen_parser.add_argument("--output-dir", "-o", default="./output", help="Output directory (default: ./output)")
    gen_parser.add_argument("--no-wait", action="store_true", help="Don't wait for completion")
    gen_parser.add_argument("--timeout", type=int, default=300, help="Timeout in seconds (default: 300)")

    subparsers.add_parser("credits", help="Show remaining credits")

    return parser


def _cli_main() -> None:
    """Entry point for CLI execution."""
    parser = _build_parser()
    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    if not args.command:
        parser.print_help()
        return

    cookie = args.cookie or os.environ.get("SUNO_COOKIE", "")

    if args.command == "credits":
        if not cookie:
            print("Error: No cookie. Set --cookie or SUNO_COOKIE env var.")
            return
        client = SunoClient(cookie=cookie)
        info = client.get_credits()
        print(json.dumps(info, indent=2))
        return

    if args.command == "generate":
        prompt = args.prompt
        custom = args.custom

        if args.lyrics:
            prompt = args.lyrics
            custom = True

        if not prompt:
            print("Error: A prompt is required. Provide positional prompt or --lyrics.")
            return

        try:
            songs = generate(
                prompt=prompt,
                custom=custom,
                tags=args.tags,
                title=args.title,
                instrumental=args.instrumental,
                model=args.model or "chirp-crow",
                wait=not args.no_wait,
                timeout=args.timeout,
                cookie=cookie or None,
                headless=True,
            )
        except SunoError as exc:
            print(f"Error: {exc}")
            return

        print(f"\n{'='*60}")
        print(f"  Generated {len(songs)} song(s)")
        print(f"{'='*60}")

        output_dir = pathlib.Path(args.output_dir)
        downloaded: list[str] = []

        for i, song in enumerate(songs, 1):
            print(f"\n  [{i}] {song.title or 'Untitled'}")
            print(f"      ID:       {song.id}")
            print(f"      Status:   {song.status}")
            print(f"      Duration: {song.duration}s")
            print(f"      Style:    {song.style}")
            print(f"      URL:      {song.audio_url}")

            if song.audio_url and not args.no_wait:
                safe_title = _sanitize_filename(song.title or song.id)
                filename = f"{safe_title}_{song.id[:8]}.mp3"
                dest = output_dir / filename
                try:
                    path = download(song.audio_url, str(dest))
                    downloaded.append(str(path))
                    print(f"      Saved:    {path}")
                except Exception as exc:
                    print(f"      Download failed: {exc}")

        if downloaded:
            print(f"\n{'='*60}")
            print(f"  Downloaded {len(downloaded)} file(s) to {output_dir.resolve()}")
            for fp in downloaded:
                print(f"    - {fp}")
            print(f"{'='*60}\n")


if __name__ == "__main__":
    _cli_main()
