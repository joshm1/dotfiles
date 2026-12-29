"""Alfred workflow for YouTube Music in Google Chrome: its installed web app or a tab.

Runs under macOS's /usr/bin/python3 (3.9) with only the standard library.

``ytm.py filter [query]`` prints Alfred JSON: the playing song and the player controls,
then songs matching the query. ``ytm.py run <action>`` performs a row's action, such as
``next``, ``volume:40`` or ``play:<video id>``, and prints a message only when it fails.

Chrome is driven by chrome.js. Songs come from YouTube Music's own search endpoint
without signing in, so search works before a tab is open.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

BUNDLE_ID = "com.joshm1.youtube-music"
BRIDGE = Path(__file__).resolve().parent / "chrome.js"
ORIGIN = "https://music.youtube.com"
SEARCH_ENDPOINT = f"{ORIGIN}/youtubei/v1/search?prettyPrint=false"
SONGS_ONLY = "EgWKAQIIAWoMEA4QChADEAQQCRAF"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HTTP_TIMEOUT = 6.0
ART_TIMEOUT = 3.0
BRIDGE_TIMEOUT = 10.0
SEARCH_TTL_SECONDS = 3600.0
CACHE_MAX_AGE_SECONDS = 30 * 24 * 3600.0
MIN_SEARCH_LENGTH = 2
MAX_SONGS = 12
VOLUME_STEP = 10
JS_SETTING = "View › Developer › Allow JavaScript from Apple Events"
REPEAT = {
    "NONE": ("Repeat all", "Repeat is off"),
    "ALL": ("Repeat one", "Repeating the queue"),
    "ONE": ("Repeat off", "Repeating this song"),
}
VOLUME_QUERY = re.compile(r"^vol(?:ume)?\s*(\d{1,3})\s*%?$")

Json = dict[str, Any]
Bridge = Callable[..., Json]

# Chrome runs Apple Events scripts in an isolated world: it shares the page's DOM, so state
# is read from the player and the <video> element, and buttons are clicked there.
#
# YouTube Music serves one of two players: <ytmusic-player-bar>, or the newer
# <ytmusic-miniplayer>. The newer one plays songs back to back on one <video> timeline, so
# the position in the song comes from its progress bar.
STATE_JS = """(() => {
  const mini = document.querySelector("ytmusic-miniplayer");
  const bar = mini || document.querySelector("ytmusic-player-bar");
  if (!bar && !document.querySelector("ytmusic-app-layout")) return null;
  const video = document.querySelector("video");
  const find = (selector) => (bar ? bar.querySelector(selector) : null);
  const attribute = (selector, name) => {
    const el = find(selector);
    return (el && el.getAttribute(name)) || "";
  };
  const text = (selector) => {
    const el = find(selector);
    return el ? el.textContent.replace(/\\s+/g, " ").trim() : "";
  };
  const number = (value) => (Number.isFinite(Number(value)) ? Number(value) : 0);
  const shared = {
    playing: Boolean(video && !video.paused),
    muted: Boolean(video && video.muted),
  };
  if (mini || !bar) {
    const progress = find(".ytMusicMiniPlayerProgressBar");
    const volume = find(".ytMusicMiniPlayerVolumeWrapper input");
    const image = find("img.ytmusicTrackInfoThumbnail");
    const pressed = (selector) => attribute(selector, "aria-pressed") === "true";
    const repeat = ".ytmusicPlayerControlsRepeatButton button";
    // Only the button's label tells repeating one song from repeating the queue.
    const repeating = /\\bone\\b/i.test(attribute(repeat, "title")) ? "ONE" : "ALL";
    return {
      ...shared,
      ad: Boolean(document.querySelector("#movie_player.ad-showing")),
      title: text(".ytmusicTrackInfoTitle"),
      byline: attribute(".ytmusicTrackInfoBylineItem", "title") || text(".ytmusicTrackInfoByline"),
      position: progress ? number(progress.value) : 0,
      duration: progress ? number(progress.max) : 0,
      like: pressed("like-button-view-model button") ? "LIKE"
        : pressed("dislike-button-view-model button") ? "DISLIKE" : "INDIFFERENT",
      repeat: pressed(repeat) ? repeating : "NONE",
      volume: volume ? Math.round(number(volume.value)) : 0,
      art: image ? image.src : "",
    };
  }
  const image = find(".thumbnail img, img.image");
  return {
    ...shared,
    ad: bar.hasAttribute("is-advertisement"),
    title: text(".title"),
    byline: text(".byline"),
    position: video ? number(video.currentTime) : 0,
    duration: video ? number(video.duration) : 0,
    like: attribute("ytmusic-like-button-renderer", "like-status"),
    repeat: bar.getAttribute("repeat-mode") || "NONE",
    volume: Math.round(number(attribute("#volume-slider", "value"))),
    art: image ? image.src : "",
  };
})()"""

RESTART_AFTER_SECONDS = 3


def button(bar: str, mini: str) -> str:
    """A selector for one button in whichever player the page has."""
    return f"ytmusic-player-bar {bar}, ytmusic-miniplayer {mini}"


PREVIOUS_BUTTON = button(".previous-button", ".ytmusicPlayerControlsPreviousButton button")
NEXT_BUTTON = button(".next-button", ".ytmusicPlayerControlsNextButton button")
LIKE_BUTTONS = button(
    "ytmusic-like-button-renderer button",
    ":is(like-button-view-model, dislike-button-view-model) button",
)


def click_js(selector: str, nth: int = 0) -> str:
    return (
        f"(() => {{ const el = document.querySelectorAll({json.dumps(selector)})[{nth}];"
        " if (!el) return false; el.click(); return true; })()"
    )


def queue_step_js(step: int, fallback: str) -> str:
    """Plays the queue item ``step`` places from the current one, else clicks ``fallback``.

    In a tab the user hasn't clicked in, the Next button only cues the next song; playing
    its queue item starts it.
    """
    return f"""(() => {{
  const items = [...document.querySelectorAll("ytmusic-player-queue-item")];
  const current = items.findIndex((item) => item.hasAttribute("selected"));
  const target = current < 0 ? null : items[current + ({step})];
  const play = target && target.querySelector("ytmusic-play-button-renderer");
  if (play) {{ play.click(); return true; }}
  const fallback = document.querySelector({json.dumps(fallback)});
  if (!fallback) return false;
  fallback.click();
  return true;
}})()"""


def previous_js() -> str:
    # Like the Previous button: past the first seconds of a song, start it over.
    return (
        '(() => { const video = document.querySelector("video");'
        ' const progress = document.querySelector(".ytMusicMiniPlayerProgressBar");'
        " const position = progress ? Number(progress.value) : video ? video.currentTime : 0;"
        f" return position > {RESTART_AFTER_SECONDS}"
        f" ? {click_js(PREVIOUS_BUTTON)} : {queue_step_js(-1, PREVIOUS_BUTTON)}; }})()"
    )


# What each control runs in the tab. The like and dislike buttons are labeled in the page's
# language, so they're told apart by position.
CONTROLS = {
    "playpause": click_js(
        button("#play-pause-button", ".ytmusicPlayerControlsPlayPauseButton button")
    ),
    "next": queue_step_js(1, NEXT_BUTTON),
    "previous": previous_js(),
    "like": click_js(LIKE_BUTTONS, 0),
    "dislike": click_js(LIKE_BUTTONS, 1),
    "repeat": click_js(button(".repeat", ".ytmusicPlayerControlsRepeatButton button")),
    "shuffle": click_js(button(".shuffle", ".ytmusicPlayerControlsShuffleButton button")),
    "mute": click_js(button(".volume", ".ytMusicMiniPlayerMuteButton button")),
}


def page_world_js(code: str) -> str:
    """Runs the expression ``code`` in the page's own world and returns its value.

    The app's navigation and the slider's value live on the page's objects, which the
    isolated world can't see. A script element runs in the page's world when it carries the
    page's nonce and its text comes through a Trusted Types policy; it hands its result
    back through a data attribute.
    """
    inner = (
        f"(() => {{ let out; try {{ out = {{ ok: true, value: ({code}) }}; }}"
        " catch (error) { out = { ok: false, error: String(error) }; }"
        " document.documentElement.dataset.ymAlfred = JSON.stringify(out); })()"
    )
    return f"""(() => {{
  const root = document.documentElement;
  const script = document.createElement("script");
  const nonced = document.querySelector("script[nonce]");
  if (nonced) script.nonce = nonced.nonce;
  const source = {json.dumps(inner)};
  if (window.trustedTypes) {{
    // A new name per policy: a page may forbid making two policies with the same name.
    window.ymAlfredPolicy = window.ymAlfredPolicy ||
      trustedTypes.createPolicy(`ym-alfred-${{Date.now()}}`, {{ createScript: (text) => text }});
    script.textContent = window.ymAlfredPolicy.createScript(source);
  }} else {{
    script.textContent = source;
  }}
  root.appendChild(script);
  script.remove();
  const raw = root.dataset.ymAlfred;
  delete root.dataset.ymAlfred;
  if (!raw) throw new Error("YouTube Music blocked the workflow's script");
  const result = JSON.parse(raw);
  if (!result.ok) throw new Error(result.error);
  return result.value;
}})()"""


def navigate_js(endpoint: Json) -> str:
    """Navigates inside the app, so the song playing keeps playing."""
    detail = json.dumps({"endpoint": endpoint})
    return page_world_js(
        '(() => { const app = document.querySelector("ytmusic-app"); if (!app) return false;'
        ' app.dispatchEvent(new CustomEvent("yt-navigate",'
        f" {{ bubbles: true, composed: true, detail: {detail} }})); return true; }})()"
    )


def volume_js(percent: int) -> str:
    # The slider maps its value onto the player's volume curve; setting the player's
    # volume directly would leave the slider showing the old level.
    player_bar = page_world_js(
        '(() => { const bar = document.querySelector("ytmusic-player-bar");'
        ' const slider = bar && bar.querySelector("#volume-slider");'
        ' const player = document.getElementById("movie_player");'
        " if (!slider || !player || !player.isMuted) return false;"
        ' if (player.isMuted()) bar.querySelector(".volume").click();'
        f' slider.value = {percent}; slider.dispatchEvent(new CustomEvent("change"));'
        " return true; })()"
    )
    return f"""(() => {{
  const mini = document.querySelector("ytmusic-miniplayer");
  if (!mini) return {player_bar};
  const slider = mini.querySelector(".ytMusicMiniPlayerVolumeWrapper input");
  const video = document.querySelector("video");
  if (!slider) return false;
  const set = () => {{
    slider.value = {percent};
    slider.dispatchEvent(new Event("input", {{ bubbles: true }}));
    slider.dispatchEvent(new Event("change", {{ bubbles: true }}));
  }};
  set();
  if (video && video.muted) {{
    mini.querySelector(".ytMusicMiniPlayerMuteButton button").click();
    // Unmuting moves the slider to a different level a moment later.
    setTimeout(set, 150);
  }}
  return true;
}})()"""


def bridge(*args: str) -> Json:
    try:
        done = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", str(BRIDGE), *args],
            capture_output=True,
            text=True,
            timeout=BRIDGE_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"status": "error", "error": "Chrome didn't answer"}
    try:
        result = json.loads(done.stdout)
    except ValueError:
        return {"status": "error", "error": done.stderr.strip() or "chrome.js printed nothing"}
    return result if isinstance(result, dict) else {"status": "error", "error": done.stdout}


def cache_dir() -> Path:
    path = Path(
        os.environ.get("alfred_workflow_cache")
        or Path.home() / "Library" / "Caches" / "com.runningwithcrayons.Alfred" / BUNDLE_ID
    )
    path.mkdir(parents=True, exist_ok=True)
    return path


def digest(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


def prune(folder: Path, now: float) -> None:
    for path in folder.glob("*"):
        try:
            if now - path.stat().st_mtime > CACHE_MAX_AGE_SECONDS:
                path.unlink()
        except OSError:
            pass


def watch_url(video_id: str) -> str:
    return f"{ORIGIN}/watch?v={urllib.parse.quote(video_id)}"


def search_url(query: str) -> str:
    return f"{ORIGIN}/search?q={urllib.parse.quote_plus(query)}"


def clock(seconds: float) -> str:
    whole = max(0, int(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


# --- search ---------------------------------------------------------------------------


def renderers(node: Any) -> list[Json]:
    found: list[Json] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            item = current.get("musicResponsiveListItemRenderer")
            if isinstance(item, dict):
                found.append(item)
                continue
            stack.extend(reversed(list(current.values())))
        elif isinstance(current, list):
            stack.extend(reversed(current))
    return found


def column_text(column: Json) -> str:
    text = (column.get("musicResponsiveListItemFlexColumnRenderer") or {}).get("text") or {}
    return "".join(str(run.get("text", "")) for run in text.get("runs") or [])


def parse_songs(response: Any) -> list[Json]:
    songs: list[Json] = []
    seen: set[str] = set()
    for item in renderers(response):
        video_id = (item.get("playlistItemData") or {}).get("videoId")
        columns = [column_text(column) for column in item.get("flexColumns") or []]
        if not video_id or video_id in seen or not columns or not columns[0]:
            continue
        seen.add(video_id)
        thumbnail = (item.get("thumbnail") or {}).get("musicThumbnailRenderer") or {}
        thumbs = (thumbnail.get("thumbnail") or {}).get("thumbnails") or []
        songs.append(
            {
                "videoId": video_id,
                "title": columns[0],
                "subtitle": columns[1] if len(columns) > 1 else "",
                "thumbnail": thumbs[0].get("url", "") if thumbs else "",
            }
        )
    return songs


def fetch_songs(query: str, now: float) -> list[Json]:
    version = "1." + time.strftime("%Y%m%d", time.gmtime(now)) + ".01.00"
    body = {
        "context": {"client": {"clientName": "WEB_REMIX", "clientVersion": version, "hl": "en"}},
        "query": query,
        "params": SONGS_ONLY,
    }
    request = urllib.request.Request(
        SEARCH_ENDPOINT,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Origin": ORIGIN, "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
        return parse_songs(json.load(response))[:MAX_SONGS]


def search(
    query: str, now: float, fetch: Callable[[str, float], list[Json]] = fetch_songs
) -> list[Json]:
    """Songs for ``query``, from a cache kept for an hour; raises when the search fails."""
    folder = cache_dir() / "search"
    folder.mkdir(exist_ok=True)
    path = folder / f"{digest(query.casefold())}.json"
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if now - float(cached["fetchedAt"]) < SEARCH_TTL_SECONDS:
            return list(cached["songs"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    songs = fetch(query, now)
    path.write_text(json.dumps({"fetchedAt": now, "songs": songs}), encoding="utf-8")
    prune(folder, now)
    return songs


def download(url: str, target: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=ART_TIMEOUT) as response:
        data = response.read()
    partial = target.with_suffix(".partial")
    partial.write_bytes(data)
    partial.replace(target)


def artwork(
    urls: list[str], now: float, fetch: Callable[[str, Path], None] = download
) -> dict[str, str]:
    """Local copies of cover images by URL, for Alfred's icons; missing ones are skipped."""
    folder = cache_dir() / "art"
    folder.mkdir(exist_ok=True)
    paths = {url: folder / f"{digest(url)}.jpg" for url in urls if url}
    missing = [url for url, path in paths.items() if not path.exists()]

    def get(url: str) -> None:
        with contextlib.suppress(OSError, urllib.error.URLError, ValueError):
            fetch(url, paths[url])

    if missing:
        with ThreadPoolExecutor(max_workers=min(8, len(missing))) as pool:
            list(pool.map(get, missing))
        prune(folder, now)
    return {url: str(path) for url, path in paths.items() if path.exists()}


# --- rows -----------------------------------------------------------------------------


def item(title: str, subtitle: str, arg: str | None = None, **extra: Any) -> Json:
    row: Json = {"title": title, "subtitle": subtitle, "valid": arg is not None}
    if arg is not None:
        row["arg"] = arg
    row.update(extra)
    return row


def icon(path: str | None) -> Json:
    return {"icon": {"path": path}} if path else {}


def now_playing(player: Json, art: dict[str, str]) -> Json:
    position = f"{clock(player.get('position', 0))} / {clock(player.get('duration', 0))}"
    show = {"cmd": {"arg": "show", "subtitle": "Show the YouTube Music tab"}}
    if player.get("ad"):
        return item("Ad playing", f"{position} · the song plays after it", "show")
    mark = "▶" if player.get("playing") else "⏸"
    byline = f" · {player['byline']}" if player.get("byline") else ""
    return item(
        player.get("title") or "Untitled",
        f"{mark} {position}{byline}",
        "playpause",
        mods=show,
        **icon(art.get(player.get("art", ""))),
    )


def controls(player: Json) -> list[tuple[list[str], Json]]:
    """Each control row with the words that find it."""
    song = player.get("title") or "this song"
    playing = bool(player.get("playing"))
    liked = player.get("like")
    repeat_title, repeat_now = REPEAT.get(player.get("repeat", "NONE"), REPEAT["NONE"])
    # The slider reads 0 while muted; raising the volume unmutes.
    volume = int(player.get("volume") or 0)
    muted = bool(player.get("muted"))
    level = "muted" if muted else f"{volume}%"
    louder, quieter = min(100, volume + VOLUME_STEP), max(0, volume - VOLUME_STEP)
    up = item("Volume up", f"{level} → {louder}%", f"volume:{louder}")
    down = item("Volume down", f"{level} → {quieter}%", f"volume:{quieter}")
    return [
        (["play", "pause", "toggle"], item("Pause" if playing else "Play", song, "playpause")),
        (["next", "skip"], item("Next song", "Skip to the next song in the queue", "next")),
        (["previous", "back"], item("Previous song", "Go back in the queue", "previous")),
        (
            ["like", "thumbs up"],
            item("Remove like" if liked == "LIKE" else "Like", song, "like"),
        ),
        (
            ["dislike", "thumbs down"],
            item("Remove dislike" if liked == "DISLIKE" else "Dislike", song, "dislike"),
        ),
        (["repeat", "loop"], item(repeat_title, repeat_now, "repeat")),
        (["shuffle"], item("Shuffle", "Shuffle the queue", "shuffle")),
        *([(["volume up", "louder"], up)] if muted or volume < 100 else []),
        *([(["volume down", "quieter"], down)] if not muted and volume > 0 else []),
        (
            ["mute", "unmute", "volume"],
            item("Unmute" if muted else "Mute", f"Volume {level}", "mute"),
        ),
        (["show", "open", "tab"], item("Show the YouTube Music tab", "Bring it forward", "show")),
    ]


def matches(words: list[str], query: str) -> bool:
    return any(word.startswith(query) or query.startswith(word + " ") for word in words)


def song_rows(songs: list[Json], query: str, art: dict[str, str]) -> list[Json]:
    everything = {"cmd": {"arg": f"search:{query}", "subtitle": f"Show all results for “{query}”"}}
    rows = [
        item(
            song["title"],
            song.get("subtitle", ""),
            f"play:{song['videoId']}",
            mods=everything,
            quicklookurl=watch_url(song["videoId"]),
            text={"copy": watch_url(song["videoId"])},
            **icon(art.get(song.get("thumbnail", ""))),
        )
        for song in songs
    ]
    rows.append(
        item(
            f"Search YouTube Music for “{query}”", "Show all results in the tab", f"search:{query}"
        )
    )
    return rows


def tab_rows(page: Json, query: str, art: dict[str, str]) -> list[Json]:
    status = page.get("status")
    if status == "no-tab":
        return [item("Open YouTube Music", "It isn't open in Chrome", "open")]
    if status == "js-off":
        return [
            item(
                "Let Alfred control YouTube Music in Chrome",
                f"Turn on {JS_SETTING} in Chrome, then try again",
                "show",
            )
        ]
    if status != "ok":
        return [item("Couldn't reach Chrome", str(page.get("error") or status))]
    player = page.get("value")
    if not isinstance(player, dict):
        return [item("YouTube Music is still loading", "Try again in a moment", "show")]

    volume = VOLUME_QUERY.match(query)
    if volume:
        percent = min(100, int(volume.group(1)))
        return [
            item(
                f"Set volume to {percent}%", f"Now {player.get('volume', 0)}%", f"volume:{percent}"
            )
        ]
    rows = [row for words, row in controls(player) if not query or matches(words, query)]
    if not (player.get("title") or player.get("ad")):
        rows = [row for row in rows if row.get("arg") == "show"]
        if not query:
            rows.insert(0, item("Nothing playing", "Type to search for a song"))
    elif not query:
        rows.insert(0, now_playing(player, art))
    return rows


def script_filter(
    query: str,
    now: float,
    chrome: Bridge | None = None,
    find: Callable[[str, float], list[Json]] | None = None,
) -> Json:
    chrome = chrome or bridge
    find = find or search
    query = " ".join(query.split())
    page = chrome("exec", STATE_JS)
    songs: list[Json] = []
    failure: Json | None = None
    wants_songs = len(query) >= MIN_SEARCH_LENGTH and not VOLUME_QUERY.match(query.casefold())
    if wants_songs:
        try:
            songs = find(query, now)
        except (OSError, urllib.error.URLError, ValueError) as error:
            failure = item("YouTube Music search failed", str(error))
    player = page.get("value") if page.get("status") == "ok" else None
    urls = [song.get("thumbnail", "") for song in songs]
    if isinstance(player, dict) and not query:
        urls.append(player.get("art", ""))
    art = artwork(urls, now)

    rows = tab_rows(page, query.casefold(), art)
    if wants_songs:
        rows += song_rows(songs, query, art) if failure is None else [failure]
    return {"items": rows, "skipknowledge": True}


# --- actions --------------------------------------------------------------------------


def perform(action: str, chrome: Bridge | None = None) -> str:
    """Runs a row's action; returns a message for Alfred to show, empty on success."""
    chrome = chrome or bridge
    verb, _, value = action.partition(":")
    if verb in CONTROLS:
        result = chrome("exec", CONTROLS[verb])
    elif verb == "volume":
        result = chrome("exec", volume_js(max(0, min(100, int(value or 0)))))
    elif verb == "play":
        result = chrome("exec", navigate_js({"watchEndpoint": {"videoId": value}}))
        if not succeeded(result):
            result = chrome("open", watch_url(value))
    elif verb == "search":
        result = chrome("exec", navigate_js({"searchEndpoint": {"query": value}}))
        if succeeded(result):
            result = chrome("focus")
        else:
            # A new tab, so loading the results doesn't stop the song playing.
            result = chrome("open", search_url(value), "new", "focus")
    elif verb in ("show", "open"):
        result = chrome("focus")
        if result.get("status") == "no-tab":
            result = chrome("open", f"{ORIGIN}/", "new", "focus")
    else:
        return f"Unknown action: {action}"
    return failure_message(result)


def succeeded(result: Json) -> bool:
    # A value of None means Chrome lost the script's result, which happens when the page
    # navigates while the script runs: the action went through.
    return result.get("status") == "ok" and result.get("value") is not False


def failure_message(result: Json) -> str:
    status = result.get("status")
    if status == "ok":
        return "" if succeeded(result) else "That control isn't on the page"
    if status == "no-tab":
        return "There's no YouTube Music tab in Chrome"
    if status == "js-off":
        return f"Turn on {JS_SETTING} in Chrome"
    return str(result.get("error") or "Chrome didn't do that")


def main(argv: list[str]) -> int:
    command, rest = (argv[0], argv[1:]) if argv else ("filter", [])
    if command == "run":
        sys.stdout.write(perform(" ".join(rest)))
        return 0
    sys.stdout.write(json.dumps(script_filter(" ".join(rest), time.time())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
