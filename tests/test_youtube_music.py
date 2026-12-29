from __future__ import annotations

import importlib.util
import json
import plistlib
import subprocess
import sys
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from dotfiles_scripts import build_alfred_workflow, setup_launcher

WORKFLOW = Path(__file__).resolve().parent.parent / "alfred" / "youtube-music"
NOW = 1_800_000_000.0


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ytm", WORKFLOW / "ytm.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["ytm"] = module
    spec.loader.exec_module(module)
    return module


ytm = _load()


@pytest.fixture(autouse=True)
def _cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("alfred_workflow_cache", str(tmp_path / "cache"))


def _player(**fields: Any) -> dict[str, Any]:
    player: dict[str, Any] = {
        "ad": False,
        "playing": True,
        "title": "One More Time",
        "byline": "Daft Punk • Discovery • 2001",
        "position": 62.4,
        "duration": 321,
        "like": "INDIFFERENT",
        "repeat": "NONE",
        "volume": 40,
        "muted": False,
        "art": "",
    }
    player.update(fields)
    return player


def _chrome(page: dict[str, Any]) -> Any:
    calls: list[tuple[str, ...]] = []

    def chrome(*args: str) -> dict[str, Any]:
        calls.append(args)
        return page

    chrome.calls = calls  # type: ignore[attr-defined]
    return chrome


def _song(video_id: str, title: str) -> dict[str, Any]:
    return {
        "playlistItemData": {"videoId": video_id},
        "flexColumns": [
            {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": title}]}}},
            {
                "musicResponsiveListItemFlexColumnRenderer": {
                    "text": {"runs": [{"text": "Daft Punk"}, {"text": " • "}, {"text": "5:21"}]}
                }
            },
        ],
        "thumbnail": {
            "musicThumbnailRenderer": {
                "thumbnail": {"thumbnails": [{"url": f"https://img/{video_id}"}]}
            }
        },
    }


def _titles(output: dict[str, Any]) -> list[str]:
    return [row["title"] for row in output["items"]]


def _no_songs(query: str, now: float) -> list[dict[str, Any]]:
    raise AssertionError(f"searched for {query!r}")


def test_parse_songs_reads_nested_shelves_and_drops_duplicates() -> None:
    response = {
        "contents": {
            "tabs": [
                {"shelf": [{"musicResponsiveListItemRenderer": _song("a", "One More Time")}]},
                {"shelf": [{"musicResponsiveListItemRenderer": _song("a", "One More Time")}]},
                {"musicResponsiveListItemRenderer": _song("b", "Face to Face")},
                {"musicResponsiveListItemRenderer": {"flexColumns": []}},
            ]
        }
    }
    assert ytm.parse_songs(response) == [
        {
            "videoId": "a",
            "title": "One More Time",
            "subtitle": "Daft Punk • 5:21",
            "thumbnail": "https://img/a",
        },
        {
            "videoId": "b",
            "title": "Face to Face",
            "subtitle": "Daft Punk • 5:21",
            "thumbnail": "https://img/b",
        },
    ]


def test_search_is_cached_per_query_for_an_hour() -> None:
    fetched: list[str] = []

    def fetch(query: str, now: float) -> list[dict[str, Any]]:
        fetched.append(query)
        return [{"videoId": "a", "title": query}]

    assert ytm.search("Daft Punk", NOW, fetch) == [{"videoId": "a", "title": "Daft Punk"}]
    assert ytm.search("daft punk", NOW + 60, fetch)[0]["title"] == "Daft Punk"
    ytm.search("daft punk", NOW + 3601, fetch)
    assert fetched == ["Daft Punk", "daft punk"]


def test_empty_query_shows_the_song_then_every_control() -> None:
    chrome = _chrome({"status": "ok", "value": _player()})
    output = ytm.script_filter("", NOW, chrome, _no_songs)
    assert _titles(output) == [
        "One More Time",
        "Pause",
        "Next song",
        "Previous song",
        "Like",
        "Dislike",
        "Repeat all",
        "Shuffle",
        "Volume up",
        "Volume down",
        "Mute",
        "Show the YouTube Music tab",
    ]
    playing = output["items"][0]
    assert playing["subtitle"] == "▶ 1:02 / 5:21 · Daft Punk • Discovery • 2001"
    assert playing["arg"] == "playpause"
    assert playing["mods"]["cmd"]["arg"] == "show"
    assert chrome.calls == [("exec", ytm.STATE_JS)]


def test_controls_follow_the_player_state() -> None:
    player = _player(playing=False, like="LIKE", repeat="ONE", muted=True, volume=0)
    rows = {row["arg"]: row for _, row in ytm.controls(player)}
    assert rows["playpause"]["title"] == "Play"
    assert rows["like"]["title"] == "Remove like"
    assert rows["repeat"]["title"] == "Repeat off"
    assert rows["mute"]["title"] == "Unmute"
    assert rows["volume:10"]["subtitle"] == "muted → 10%"
    assert "Volume down" not in [row["title"] for row in rows.values()]


def test_volume_rows_stop_at_the_limits() -> None:
    titles = [row["title"] for _, row in ytm.controls(_player(volume=100))]
    assert "Volume up" not in titles
    assert "Volume down" in titles


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("ne", ["Next song"]),
        ("thumbs", ["Like", "Dislike"]),
        ("vol", ["Volume up", "Volume down", "Mute"]),
        ("vol 30", ["Set volume to 30%"]),
        ("Volume 250%", ["Set volume to 100%"]),
    ],
)
def test_typing_narrows_the_controls(query: str, expected: list[str]) -> None:
    chrome = _chrome({"status": "ok", "value": _player()})
    output = ytm.script_filter(query, NOW, chrome, lambda q, n: [])
    controls = [row["title"] for row in output["items"] if not row["title"].startswith("Search")]
    assert controls == expected


def test_volume_queries_skip_the_song_search() -> None:
    chrome = _chrome({"status": "ok", "value": _player()})
    output = ytm.script_filter("vol 30", NOW, chrome, _no_songs)
    assert output["items"][0]["arg"] == "volume:30"


def test_songs_follow_the_controls_and_end_with_a_full_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ytm, "artwork", lambda urls, now: {"https://img/a": "/cache/a.jpg"})
    chrome = _chrome({"status": "ok", "value": _player()})
    songs = [
        {
            "videoId": "a",
            "title": "Next to Me",
            "subtitle": "Imagine Dragons",
            "thumbnail": "https://img/a",
        }
    ]
    output = ytm.script_filter("next", NOW, chrome, lambda q, n: songs)
    assert _titles(output) == ["Next song", "Next to Me", "Search YouTube Music for “next”"]
    song = output["items"][1]
    assert song["arg"] == "play:a"
    assert song["icon"] == {"path": "/cache/a.jpg"}
    assert song["mods"]["cmd"]["arg"] == "search:next"
    assert song["text"]["copy"] == "https://music.youtube.com/watch?v=a"


def test_without_a_tab_search_still_works() -> None:
    chrome = _chrome({"status": "no-tab"})
    songs = [{"videoId": "a", "title": "One More Time"}]
    output = ytm.script_filter("daft", NOW, chrome, lambda q, n: songs)
    assert _titles(output) == [
        "Open YouTube Music",
        "One More Time",
        "Search YouTube Music for “daft”",
    ]
    assert output["items"][0]["arg"] == "open"


def test_disabled_javascript_says_which_setting_to_turn_on() -> None:
    output = ytm.script_filter("", NOW, _chrome({"status": "js-off"}), _no_songs)
    assert len(output["items"]) == 1
    assert "Allow JavaScript from Apple Events" in output["items"][0]["subtitle"]


def test_a_failed_search_is_reported_below_the_controls() -> None:
    def fail(query: str, now: float) -> list[dict[str, Any]]:
        raise OSError("timed out")

    output = ytm.script_filter("daft", NOW, _chrome({"status": "ok", "value": _player()}), fail)
    assert output["items"][-1] == {
        "title": "YouTube Music search failed",
        "subtitle": "timed out",
        "valid": False,
    }


def test_nothing_playing_offers_search_and_the_tab() -> None:
    chrome = _chrome({"status": "ok", "value": _player(title="")})
    assert _titles(ytm.script_filter("", NOW, chrome, _no_songs)) == [
        "Nothing playing",
        "Show the YouTube Music tab",
    ]


def test_an_ad_shows_instead_of_the_song() -> None:
    row = ytm.now_playing(_player(ad=True, position=3, duration=15), {})
    assert row["title"] == "Ad playing"
    assert row["subtitle"] == "0:03 / 0:15 · the song plays after it"


def test_buttons_are_clicked_in_the_tab() -> None:
    chrome = _chrome({"status": "ok", "value": True})
    assert ytm.perform("dislike", chrome) == ""
    assert chrome.calls == [("exec", ytm.click_js(ytm.LIKE_BUTTONS, 1))]


def test_a_missing_button_is_reported() -> None:
    assert (
        ytm.perform("next", _chrome({"status": "ok", "value": False}))
        == "That control isn't on the page"
    )


def test_a_lost_result_counts_as_done() -> None:
    chrome = _chrome({"status": "ok", "value": None})
    assert ytm.perform("play:abc", chrome) == ""
    assert [call[0] for call in chrome.calls] == ["exec"]


def test_play_navigates_inside_the_tab() -> None:
    chrome = _chrome({"status": "ok", "value": True})
    assert ytm.perform("play:fa5IWHDbftI", chrome) == ""
    assert chrome.calls == [
        ("exec", ytm.navigate_js({"watchEndpoint": {"videoId": "fa5IWHDbftI"}}))
    ]


@pytest.mark.parametrize("status", ["no-tab", "js-off"])
def test_play_loads_the_song_url_when_the_page_cant_be_scripted(status: str) -> None:
    chrome = _chrome({"status": status})
    ytm.perform("play:abc", chrome)
    assert chrome.calls[1] == ("open", "https://music.youtube.com/watch?v=abc")


def test_full_search_opens_a_new_tab_rather_than_stopping_the_song() -> None:
    chrome = _chrome({"status": "js-off"})
    ytm.perform("search:daft punk", chrome)
    assert chrome.calls[1] == (
        "open",
        "https://music.youtube.com/search?q=daft+punk",
        "new",
        "focus",
    )


def test_show_opens_youtube_music_when_no_tab_is_open() -> None:
    chrome = _chrome({"status": "no-tab"})
    assert ytm.perform("show", chrome) == "There's no YouTube Music tab in Chrome"
    assert chrome.calls == [("focus",), ("open", "https://music.youtube.com/", "new", "focus")]


def test_volume_is_clamped() -> None:
    chrome = _chrome({"status": "ok", "value": True})
    ytm.perform("volume:180", chrome)
    assert "slider.value = 100;" in chrome.calls[0][1]


def test_main_prints_alfred_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ytm, "bridge", _chrome({"status": "no-tab"}))
    assert ytm.main(["filter", ""]) == 0
    assert json.loads(capsys.readouterr().out)["items"][0]["arg"] == "open"


@pytest.mark.skipif(not Path("/usr/bin/osascript").exists(), reason="needs macOS")
def test_page_scripts_parse() -> None:
    scripts = [
        ytm.STATE_JS,
        *ytm.CONTROLS.values(),
        ytm.navigate_js({"searchEndpoint": {"query": 'it\'s \\ "quoted"'}}),
        ytm.volume_js(50),
    ]
    check = "function run(argv) { argv.forEach((source) => new Function(`return (${source})`)); }"
    done = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", check, *scripts],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(not Path("/usr/bin/osascript").exists(), reason="needs macOS")
def test_the_new_player_is_read_from_its_own_controls() -> None:
    page = """
    const el = (attributes, fields = {}) =>
      ({ getAttribute: (name) => attributes[name] ?? null, textContent: "", ...fields });
    const controls = {
      ".ytMusicMiniPlayerProgressBar": el({}, { value: "53", max: "176" }),
      ".ytMusicMiniPlayerVolumeWrapper input": el({}, { value: "80" }),
      ".ytmusicTrackInfoTitle": el({}, { textContent: " One More\\n Time " }),
      ".ytmusicTrackInfoBylineItem": el({ title: "Daft Punk • Discovery • 2001" }),
      ".ytmusicPlayerControlsRepeatButton button":
        el({ title: "Repeat one", "aria-pressed": "true" }),
      "like-button-view-model button": el({ "aria-pressed": "true" }),
    };
    const elements = {
      "ytmusic-miniplayer": { querySelector: (selector) => controls[selector] || null },
      video: { paused: false, muted: false, currentTime: 1260, duration: 1332 },
    };
    const document = { querySelector: (selector) => elements[selector] || null };
    """
    done = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", f"{page} JSON.stringify({ytm.STATE_JS})"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == _player(position=53, duration=176, volume=80) | {
        "like": "LIKE",
        "repeat": "ONE",
    }


def test_build_packages_an_installable_workflow(tmp_path: Path) -> None:
    target, version = build_alfred_workflow.build(WORKFLOW, tmp_path)
    workflow = setup_launcher.read_package(target)
    assert workflow == setup_launcher.Workflow("com.joshm1.youtube-music", version, "YouTube Music")
    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())
        info = plistlib.loads(archive.read("info.plist"))
    assert {"ytm.py", "chrome.js", "icon.png"} <= names
    scriptfilter = info["objects"][0]
    assert scriptfilter["config"]["keyword"] == "ym"
    modifiers = {c["modifiers"] for c in info["connections"][scriptfilter["uid"]]}
    assert modifiers == {0, 1048576}
