from __future__ import annotations

import argparse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend" / "mobile.html").read_text(encoding="utf-8")
CSS = (ROOT / "frontend" / "mobile.css").read_text(encoding="utf-8")
JS = (ROOT / "frontend" / "mobile.js").read_text(encoding="utf-8")


def require_tokens(source: str, tokens: list[str], label: str) -> None:
    missing = [token for token in tokens if token not in source]
    if missing:
        raise RuntimeError(f"{label} is missing: {', '.join(missing)}")


def check_shell() -> None:
    require_tokens(
        HTML,
        [
            'name="viewport"',
            'id="currentTab"',
            'id="playlistTab"',
            'id="lyricsTab"',
            'class="tab-bar"',
        ],
        "Mobile shell",
    )
    require_tokens(
        CSS,
        [
            "@media (max-width: 350px)",
            "@media (min-width: 481px)",
            "env(safe-area-inset-bottom, 0px)",
            "min-height: 44px;",
            "[hidden] { display: none !important; }",
        ],
        "Responsive mobile CSS",
    )
    require_tokens(JS, ['showPage(button.dataset.target)', 'createHttpApi()', 'createDemoApi()'], "Mobile shell JS")


def check_current() -> None:
    require_tokens(
        HTML,
        [
            'id="currentPage"',
            'id="mobileArtwork"',
            'id="mobileTitle"',
            'id="mobilePerformer"',
            'id="mobileElapsed"',
            'id="mobileDuration"',
            'id="mobilePause"',
            'id="mobileSkip"',
            'id="mobileReload"',
            'id="mobileOriginalVocal"',
            'id="mobilePlayerLyrics"',
        ],
        "Current page",
    )
    require_tokens(
        JS,
        [
            'playerCommand(state.player.paused ? "resume" : "pause")',
            'api.skip()',
            'api.reload()',
            'audioMode: state.preferences.audioMode === "original" ? "cleaned" : "original"',
            'lyricsEnabled: !state.preferences.lyricsEnabled',
            'renderCurrent()',
            'positiveFiniteNumber(clock.duration, state.player.duration',
        ],
        "Current page behavior",
    )


def check_playlist() -> None:
    require_tokens(
        HTML,
        [
            'id="playlistPage"',
            'id="mobileRandom"',
            'id="mobileQueue"',
            'id="mobileQueueForm"',
            'id="mobileUrl"',
            'id="mobileAdd"',
            'id="mobileClearQueue"',
            'id="mobilePlaylistToast"',
        ],
        "Playlist page",
    )
    require_tokens(
        JS,
        [
            'randomPlayback: !state.preferences.randomPlayback',
            'api.addQueue(url)',
            'api.removeQueue(Number(button.dataset.removeId))',
            'api.clearQueue()',
            'setQueueResolving(true)',
            'showPlaylistToast("info", "Track removed from queue.")',
            'meta.textContent = `#${item.id}',
        ],
        "Playlist page behavior",
    )
    require_tokens(CSS, [".queue-form.resolving .button-spinner", ".mobile-toast.error"], "Playlist states")


def check_lyrics() -> None:
    require_tokens(
        HTML,
        [
            'id="lyricsPage"',
            'id="lyricsTrackLabel"',
            'id="lyricsRetry"',
            'id="mobileLyricsState"',
            'id="mobileLyricsText"',
            'id="lyricsSourceLabel"',
            'id="geniusLink"',
        ],
        "Lyrics page",
    )
    require_tokens(
        JS,
        [
            'request(`/mobile/api/lyrics${refresh ? "?refresh=1" : ""}`)',
            'renderLyricsState("searching"',
            'navigator.onLine ? "error" : "offline"',
            'result.plainLyrics || result.plain_lyrics',
            '$("geniusLink").href = geniusUrl',
            'if (nextLyricsKey !== lyricsLookupKey)',
            'geniusSearchUrl(current)',
        ],
        "Lyrics page behavior",
    )
    if "scrape" in JS.lower():
        raise RuntimeError("Mobile lyrics implementation must not include scraping logic.")


def check_transport() -> None:
    require_tokens(
        JS,
        [
            'new EventSource("/mobile/api/events"',
            'request("/mobile/api/pair"',
            'request("/mobile/api/commands"',
            '"X-Kapp-CSRF"',
            'eventSource.addEventListener("snapshot"',
            'eventSource.addEventListener("command-result"',
        ],
        "Mobile pairing and SSE transport",
    )
    forbidden = ["kapp-mobile-token", 'status: () => request("/api/mobile/status")']
    present = [token for token in forbidden if token in JS]
    if present:
        raise RuntimeError(f"Legacy mobile polling/token transport remains: {', '.join(present)}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", choices=("current", "playlist", "lyrics", "all"), default="all")
    args = parser.parse_args()

    check_shell()
    check_transport()
    checks = {"current": check_current, "playlist": check_playlist, "lyrics": check_lyrics}
    if args.page == "all":
        for check in checks.values():
            check()
    else:
        checks[args.page]()
    print(f"MOBILE_CONTROL_UI_OFFLINE_{args.page.upper()} true")


if __name__ == "__main__":
    main()
