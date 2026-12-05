# Creating rich presences for Discord from Steam and local games
import asyncio
from datetime import datetime
import http.cookiejar as cookielib
import json
import os
from os.path import abspath, dirname, exists, join
import re
import signal
import sys
from time import sleep, time
import traceback

try:
    from bs4 import BeautifulSoup
    import psutil
    from pypresence import Presence
    from pypresence.exceptions import (
        ConnectionTimeout,
        DiscordError,
        DiscordNotFound,
        InvalidID,
        InvalidPipe,
        PipeClosed,
        PyPresenceException,
        ResponseTimeout,
        ServerError,
    )
    import requests
    from steamgrid import SteamGridDB
except ImportError:
    if sys.stdin and sys.stdin.isatty():
        answer = input(
            "Looks like either requests, pypresence, steamgrid, psutil, or "
            "beautifulsoup4 is not installed. Do you want to install them? (y/n) "
        )
        if answer.lower() == "y":
            import subprocess

            print("installing required packages...")
            subprocess.check_call(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "-r",
                    join(dirname(abspath(__file__)), "requirements.txt"),
                ]
            )
            from bs4 import BeautifulSoup
            import psutil
            from pypresence import Presence
            from pypresence.exceptions import (
                ConnectionTimeout,
                DiscordError,
                DiscordNotFound,
                InvalidID,
                InvalidPipe,
                PipeClosed,
                PyPresenceException,
                ResponseTimeout,
                ServerError,
            )
            import requests
            from steamgrid import SteamGridDB

            print("\npackages installed and imported successfully!")
        else:
            sys.exit(1)
    else:
        print(
            "ERROR: Missing required Python packages. Install them with: "
            f"{sys.executable} -m pip install -r {join(dirname(abspath(__file__)), 'requirements.txt')}",
            flush=True,
        )
        sys.exit(1)


BASE_DIR = dirname(abspath(__file__))
DATA_DIR = join(BASE_DIR, "data")
CURRENT_VERSION = "v1.12.4"

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64)"
DISCORD_DETECTABLE_URLS = (
    "https://discord.com/api/v10/applications/detectable",
    "https://discord.com/api/v9/applications/detectable",
)
DISCORD_APP_RPC_URL = "https://discord.com/api/v10/applications/{app_id}/rpc"
DETECTABLE_CACHE_TTL_SECONDS = 6 * 3600  # 6 hours
REQUEST_TIMEOUT_SECONDS = 15

DEFAULT_SETTINGS = {
    "STEAM_API_KEY": "STEAM_API_KEY",
    "USER_IDS": "USER_ID",
    "DISCORD_APPLICATION_ID": "869994714093465680",
    "FETCH_STEAM_RICH_PRESENCE": True,
    "FETCH_STEAM_REVIEWS": False,
    "ADD_STEAM_STORE_BUTTON": False,
    "STEAM_STORE_REGION": "us",
    "POLL_INTERVAL": 15,
    "WEB_SCRAPE": False,
    "COVER_ART": {
        "STEAM_GRID_DB": {
            "ENABLED": False,
            "STEAM_GRID_API_KEY": "STEAM_GRID_API_KEY",
        },
        "USE_STEAM_STORE_FALLBACK": True,
    },
    "LOCAL_GAMES": {
        "ENABLED": False,
        "LOCAL_DISCORD_APPLICATION_ID": "1062648118375616594",
        "GAMES": [
            "processName1",
            "processName2",
            "processName3",
        ],
    },
    "GAME_OVERWRITE": {
        "ENABLED": False,
        "NAME": "NAME",
        "SECONDS_SINCE_START": 0,
    },
    "CUSTOM_ICON": {
        "ENABLED": False,
        "URL": "https://raw.githubusercontent.com/JustTemmie/steam-presence/main/readmeimages/defaulticon.png",
        "TEXT": "Steam Presence on Discord",
    },
    "BLACKLIST": [
        "game1",
        "game2",
        "game3",
    ],
    "WHITELIST": [],
}

IGNORED_CHARS = "®©™℠"
IGNORED_CHARS_TABLE = str.maketrans("", "", IGNORED_CHARS)

# In-memory cache for Discord's detectable applications list (~13MB)
_detectableAppsCache = None
_detectableAppsCacheTime = 0.0

# Cached last valid config so transient syntax errors during user edits do not crash the service
_lastValidConfig = None

# Shutdown flag controlled by SIGTERM / SIGINT
_shutdownRequested = False

# Runtime state (kept as module globals for backward compatibility with helper signatures)
currentVersion = CURRENT_VERSION
userID = ""
userIDs = []
activeSteamUserID = ""
steamAPIKey = ""
localGames = []
defaultAppID = ""
defaultLocalAppID = ""
blacklist = []
whitelist = []
currentGameBlacklisted = False

appID = ""
startTime = 0
gameName = ""
gameRichPresence = ""
activeRichPresence = None
gameSteamID = 0
gameReviewScore = 0
gameReviewString = ""
isPlaying = False
isPlayingLocalGame = False
isPlayingSteamGame = False

coverImage = None
coverImageText = None

RPC = None
rpcConnected = False
sgdb = None
_sgdbApiKey = None

gridEnabled = False
steamStoreCoverartBackup = True
customIconURL = None
customIconText = None

addSteamStoreButton = False
steamStoreRegion = "us"
pollIntervalSeconds = 15


def log(message):
    print(f"[{datetime.now().strftime('%b %d %Y - %H:%M:%S')}] {message}", flush=True)


def error(message):
    print(
        f"    ERROR: [{datetime.now().strftime('%b %d %Y - %H:%M:%S')}] {message}",
        flush=True,
    )


def deepMerge(defaults: dict, overrides: dict) -> dict:
    """Recursively merge user overrides onto default settings."""
    merged = {}
    for key, value in defaults.items():
        if isinstance(value, dict):
            merged[key] = deepMerge(value, {})
        elif isinstance(value, list):
            merged[key] = list(value)
        else:
            merged[key] = value

    if not isinstance(overrides, dict):
        return merged

    for key, value in overrides.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = deepMerge(merged[key], value)
        else:
            merged[key] = value

    return merged


def makeWebRequest(url: str, retries: int = 3, timeout: int = REQUEST_TIMEOUT_SECONDS):
    """Perform an HTTP GET request with timeout and transient-error retries.

    Returns a requests.Response object on success, or None on network failure.
    """
    last_exc = None
    for attempt in range(retries + 1):
        try:
            response = requests.get(
                url,
                headers={"User-Agent": USER_AGENT},
                timeout=timeout,
            )
            if response.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                sleep(min(2**attempt, 5))
                continue
            return response
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
            last_exc = exc
            if attempt < retries:
                sleep(min(1.5 * (attempt + 1), 5))
                continue
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            break

    error(f"failed to fetch data from `{url}`: {last_exc}")
    return None


def safeJson(response, context: str = ""):
    """Safely decode JSON from a requests.Response, returning None on failure."""
    try:
        return response.json()
    except (ValueError, TypeError) as exc:
        label = f" ({context})" if context else ""
        error(f"failed to parse JSON response{label}: {exc}")
        return None


def ensureDataDir():
    os.makedirs(DATA_DIR, exist_ok=True)
    defaults = {
        "icons.txt": "",
        "games.txt": "",
        "customGameIDs.json": "{}\n",
    }
    for filename, content in defaults.items():
        filepath = join(DATA_DIR, filename)
        if not exists(filepath):
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)


def getMetaFile():
    data_meta = join(DATA_DIR, "meta.json")
    root_meta = join(BASE_DIR, "meta.json")

    if exists(data_meta):
        with open(data_meta, "r", encoding="utf-8") as f:
            return json.load(f)

    if exists(root_meta):
        with open(root_meta, "r", encoding="utf-8") as f:
            return json.load(f)

    log("couldn't find the meta file, creating new one")
    os.makedirs(DATA_DIR, exist_ok=True)
    meta = {"structure-version": "0"}
    with open(root_meta, "w", encoding="utf-8") as f:
        json.dump(meta, f)
    return meta


def writeToMetaFile(keys: list, value):
    meta_root = getMetaFile()
    cursor = meta_root
    for key in keys[:-1]:
        if key not in cursor or not isinstance(cursor[key], dict):
            cursor[key] = {}
        cursor = cursor[key]
    cursor[keys[-1]] = value

    os.makedirs(DATA_DIR, exist_ok=True)
    with open(join(DATA_DIR, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta_root, f)


def getConfigFile():
    global _lastValidConfig

    config_path = join(BASE_DIR, "config.json")
    example_path = join(BASE_DIR, "exampleconfig.json")

    if exists(config_path):
        chosen_path = config_path
    elif exists(example_path):
        chosen_path = example_path
    else:
        error("Config file not found. Please read the readme and create a config file.")
        sys.exit(1)

    try:
        with open(chosen_path, "r", encoding="utf-8") as f:
            user_settings = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        error(f"failed to read `{chosen_path}`: {exc}")
        if _lastValidConfig is not None:
            error("keeping previously loaded valid config until file is fixed")
            return _lastValidConfig
        sys.exit(1)

    settings = deepMerge(DEFAULT_SETTINGS, user_settings)
    _lastValidConfig = settings
    return settings


def parseUserIDs(raw_user_ids) -> list:
    if isinstance(raw_user_ids, str):
        return [uid.strip() for uid in raw_user_ids.split(",") if uid.strip()]
    if isinstance(raw_user_ids, list):
        return [str(uid).strip() for uid in raw_user_ids if str(uid).strip()]
    error(
        'type error whilst reading the USER_IDS field, please make sure the formatting is correct '
        '(e.g. `"USER_IDS": "76561198845672697"` or `["id1", "id2"]`)'
    )
    return []


def removeChars(inputString: str, ignoredChars: str = IGNORED_CHARS) -> str:
    """Remove all characters in ignoredChars from inputString."""
    if not inputString:
        return ""
    if ignoredChars == IGNORED_CHARS:
        return inputString.translate(IGNORED_CHARS_TABLE)
    return inputString.translate(str.maketrans("", "", ignoredChars))


def normalizeGameName(name: str) -> str:
    return removeChars(name.lower(), IGNORED_CHARS).strip()


def sanitizeDiscordText(text, max_len: int = 128):
    """Ensure Discord RPC text fields satisfy Discord's 2..128 character constraints."""
    if text is None:
        return None
    cleaned = str(text).strip()
    if not cleaned:
        return None
    if len(cleaned) == 1:
        cleaned = f"{cleaned} "
    elif len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def isGameFiltered(name: str) -> bool:
    """Return True if the game should be hidden by blacklist or whitelist."""
    global currentGameBlacklisted

    lowered = name.casefold()
    if lowered in (item.casefold() for item in blacklist):
        if not currentGameBlacklisted:
            log(f"{name} is in blacklist, not creating RPC object.")
            currentGameBlacklisted = True
        return True

    currentGameBlacklisted = False

    if whitelist and lowered not in (item.casefold() for item in whitelist):
        log(f"{name} is not in whitelist, not creating RPC object.")
        return True

    return False


def getImageFromSGDB():
    global coverImage
    global coverImageText

    if sgdb is None:
        return

    log("searching for an icon using SGDB")
    try:
        results = sgdb.search_game(gameName)
    except Exception as exc:
        error(f"failed searching SGDB for {gameName}: {exc}")
        return

    if not results:
        log("could not find anything on SGDB")
        return

    log(f"found the game {results[0]} on SGDB")
    grid_app_id = results[0].id

    try:
        grid_icons = sgdb.get_icons_by_gameid(game_ids=[grid_app_id])
    except Exception as exc:
        error(f"failed fetching icons from SGDB for {gameName}: {exc}")
        return

    if not grid_icons:
        log(f"SGDB doesn't seem to have any entries for {gameName}")
        return

    sorted_icons = sorted(
        grid_icons,
        key=lambda icon: getattr(icon, "height", 0) or 0,
        reverse=True,
    )

    ensureDataDir()
    icons_path = join(DATA_DIR, "icons.txt")

    # Prefer non-NSFW PNG icons directly
    for grid_icon in sorted_icons:
        is_nsfw = getattr(grid_icon, "_nsfw", False)
        mime = getattr(grid_icon, "mime", "")
        url = getattr(grid_icon, "url", None)
        author_obj = getattr(grid_icon, "author", None)
        author_name = getattr(author_obj, "name", "Unknown")

        if not is_nsfw and mime == "image/png" and url:
            coverImage = url
            coverImageText = f"Art by {author_name} on SteamGrid DB"
            log("successfully retrieved icon from SGDB")
            with open(icons_path, "a", encoding="utf-8") as icons:
                icons.write(f"{gameName.lower()}={coverImage}||{coverImageText}\n")
            return

    # Fallback: scrape og:image for non-PNG non-NSFW icons (e.g., .ico)
    log("no direct PNG icon on SGDB, trying to load from the website directly")
    for grid_icon in sorted_icons:
        is_nsfw = getattr(grid_icon, "_nsfw", False)
        icon_id = getattr(grid_icon, "id", None)
        author_obj = getattr(grid_icon, "author", None)
        author_name = getattr(author_obj, "name", "Unknown")

        if not is_nsfw and icon_id is not None:
            page = makeWebRequest(f"https://www.steamgriddb.com/icon/{icon_id}")
            if page is None:
                return
            if page.status_code != 200:
                error(
                    f"status code {page.status_code} received when trying to web scrape SGDB, ignoring"
                )
                return

            soup = BeautifulSoup(page.content, "html.parser")
            img = soup.find("meta", property="og:image")
            if img and img.get("content"):
                coverImage = img["content"]
                coverImageText = f"Art by {author_name} on SteamGrid DB"
                log("successfully retrieved icon from SGDB")
                with open(icons_path, "a", encoding="utf-8") as icons:
                    icons.write(f"{gameName.lower()}={coverImage}||{coverImageText}\n")
                return

    log("failed to fetch icon from SGDB")


def getGameSteamID():
    global gameSteamID

    if not gameName:
        gameSteamID = 0
        return 0

    if gameSteamID:
        log(f"steam app ID {gameSteamID} was already set for {gameName}")
        return gameSteamID

    target_lower = gameName.lower().strip()
    demo_base = target_lower.replace(" demo", "").strip() if " demo" in target_lower else None

    # Fast lookup via Steam Store search API (covers all Steam apps without downloading huge lists)
    search_terms = [gameName]
    if demo_base and demo_base != target_lower:
        search_terms.append(demo_base)

    for term in search_terms:
        r = makeWebRequest(
            f"https://store.steampowered.com/api/storesearch/?term={requests.utils.quote(term)}&l=english&cc={steamStoreRegion}"
        )
        sleep(0.2)
        if r is None or r.status_code != 200:
            continue
        data = safeJson(r, "Steam storesearch")
        if not isinstance(data, dict):
            continue
        for item in data.get("items", []):
            item_name = (item.get("name") or "").lower().strip()
            item_id = item.get("id")
            if not item_id:
                continue
            if item_name == target_lower or (demo_base and item_name == demo_base):
                gameSteamID = int(item_id)
                log(f"steam app ID {gameSteamID} found for {gameName}")
                return gameSteamID

    # Fallback: paginated IStoreService/GetAppList/v1 (only for Steam games)
    if isPlayingSteamGame and steamAPIKey and steamAPIKey != "STEAM_API_KEY":
        last_appid = 0
        for _ in range(5):
            url = (
                f"https://api.steampowered.com/IStoreService/GetAppList/v1/"
                f"?key={steamAPIKey}&format=json&max_results=50000&last_appid={last_appid}"
            )
            r = makeWebRequest(url)
            sleep(0.2)
            if r is None:
                break
            if r.status_code == 403:
                error(
                    "Forbidden: access to the Steam API has been denied, please verify your Steam API key"
                )
                return 0
            if r.status_code != 200:
                error(
                    f"error code {r.status_code} met when requesting list of games for {gameName}, ignoring"
                )
                break

            payload = safeJson(r, "Steam GetAppList")
            if not isinstance(payload, dict):
                break
            apps = payload.get("response", {}).get("apps", [])
            if not apps:
                break

            for app in apps:
                app_name = (app.get("name") or "").lower().strip()
                if app_name == target_lower or (demo_base and app_name == demo_base):
                    gameSteamID = int(app["appid"])
                    log(f"steam app ID {gameSteamID} found for {gameName}")
                    return gameSteamID

            if not payload.get("response", {}).get("have_more_results"):
                break
            last_appid = payload.get("response", {}).get("last_appid", 0)
            if not last_appid:
                break

    log(f"could not find the steam app ID for {gameName}")
    gameSteamID = 0
    return 0


def getImageFromStorepage():
    global coverImage
    global coverImageText

    if not gameSteamID:
        return

    log("getting icon from the Steam store")
    r = makeWebRequest(f"https://store.steampowered.com/api/appdetails?appids={gameSteamID}")
    sleep(0.2)
    if r is None:
        return

    if r.status_code != 200:
        error(
            f"error code {r.status_code} met when requesting Steam store icon for {gameName}, ignoring"
        )
        return

    payload = safeJson(r, "Steam store appdetails")
    if not isinstance(payload, dict):
        return

    entry = payload.get(str(gameSteamID))
    if not isinstance(entry, dict) or not entry.get("success"):
        log(f"Steam store returned no details for app ID {gameSteamID}")
        return

    header_image = entry.get("data", {}).get("header_image")
    if header_image:
        coverImage = header_image
        coverImageText = f"{gameName} on Steam"
        # Not saved to disk so SteamGridDB icons can be picked up later if enabled
        log(f"successfully found Steam's icon for {gameName}")


def getGameReviews(max_retries: int = 3):
    global gameReviewScore
    global gameReviewString

    gameReviewScore = 0
    gameReviewString = ""

    if not gameSteamID:
        return

    for attempt in range(max_retries):
        r = makeWebRequest(f"https://store.steampowered.com/appreviews/{gameSteamID}?json=1")
        sleep(0.2)
        if r is None:
            return

        if r.status_code != 200:
            error(
                f"error code {r.status_code} met when requesting the review score for {gameName}, ignoring"
            )
            return

        payload = safeJson(r, "Steam appreviews")
        if not isinstance(payload, dict):
            return

        if payload.get("success") == 1:
            summary = payload.get("query_summary") or {}
            total_reviews = summary.get("total_reviews", 0) or 0
            total_positive = summary.get("total_positive", 0) or 0
            if total_reviews <= 0 or total_positive <= 0:
                return

            gameReviewScore = round((total_positive / total_reviews) * 100, 2)
            gameReviewString = summary.get("review_score_desc", "")
            return

        if attempt < max_retries - 1:
            sleep(0.5)

    log(f"could not fetch Steam review summary for {gameName}")


def getGameImage():
    global coverImage
    global coverImageText

    coverImage = None
    coverImageText = None

    log(f"fetching icon for {gameName}")
    ensureDataDir()
    icons_path = join(DATA_DIR, "icons.txt")

    try:
        with open(icons_path, "r", encoding="utf-8") as icons:
            for raw_line in icons:
                line = raw_line.strip()
                if not line or "=" not in line:
                    continue
                cached_name, cached_value = line.split("=", 1)
                if gameName.lower() == cached_name.strip().lower():
                    cover_parts = cached_value.split("||", 1)
                    cached_url = cover_parts[0].strip()
                    if cached_url:
                        coverImage = cached_url
                        coverImageText = (
                            cover_parts[1].strip()
                            if len(cover_parts) >= 2 and cover_parts[1].strip()
                            else None
                        )
                        log(f"found icon for {gameName} in cache")
                        return
    except OSError as exc:
        error(f"failed reading icon cache `{icons_path}`: {exc}")

    log("no image found in cache")

    if gridEnabled and not coverImage:
        getImageFromSGDB()

    if appID and str(appID) != str(defaultAppID) and str(appID) != str(defaultLocalAppID) and not coverImage:
        getImageFromDiscord()

    if steamStoreCoverartBackup and not coverImage:
        getImageFromStorepage()


def getGamePrice():
    if not gameSteamID:
        return None

    r = makeWebRequest(
        f"https://store.steampowered.com/api/appdetails?appids={gameSteamID}&cc={steamStoreRegion}"
    )
    sleep(0.2)
    if r is None:
        return None

    if r.status_code != 200:
        error(
            f"error code {r.status_code} met when requesting price for {gameName}, ignoring"
        )
        return None

    payload = safeJson(r, "Steam store price")
    if not isinstance(payload, dict):
        return None

    entry = payload.get(str(gameSteamID))
    if not isinstance(entry, dict) or not entry.get("success"):
        log(f"No store data found for {gameSteamID}")
        return None

    app_data = entry.get("data") or {}
    if app_data.get("is_free"):
        return "Free"

    price_overview = app_data.get("price_overview")
    if not isinstance(price_overview, dict) or "final_formatted" not in price_overview:
        log(f"No price data found for {gameSteamID}")
        return None

    price_formatted = price_overview["final_formatted"]
    discount = price_overview.get("discount_percent", 0) or 0
    if discount > 0:
        price_formatted = f"{price_formatted} (-{discount}%)"

    return price_formatted


def getWebScrapePresence():
    global isPlayingSteamGame
    global gameName

    cookies_path = join(BASE_DIR, "cookies.txt")
    if not exists(cookies_path):
        log("cookies.txt not found, skipping web scrape (disable WEB_SCRAPE if unused)")
        return

    cj = cookielib.MozillaCookieJar(cookies_path)
    try:
        cj.load(ignore_discard=True, ignore_expires=True)
    except Exception as exc:
        error(f"failed to load `{cookies_path}`: {exc}")
        return

    for uid in userIDs:
        url = f"https://steamcommunity.com/profiles/{uid}/"
        sleep(0.2)

        try:
            page = requests.get(
                url,
                cookies=cj,
                headers={"User-Agent": USER_AGENT},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.exceptions.RequestException as exc:
            error(f"error caught while web scraping data from {url}, ignoring: {exc}")
            return

        if page.status_code == 403:
            error(
                "Forbidden: access to Steam has been denied, please verify that your cookies are up to date"
            )
            return
        if page.status_code != 200:
            error(
                f"error code {page.status_code} met when trying to fetch game through web scraping, ignoring"
            )
            continue

        soup = BeautifulSoup(page.content, "html.parser")
        for element in soup.find_all("div", class_="profile_in_game_name"):
            result = element.get_text(strip=True)
            if result and "Last Online" not in result:
                isPlayingSteamGame = False
                gameName = result
                return


def getSteamPresence():
    """Query Steam Web API for currently played game.

    Returns a tuple: (game_title, steam_app_id, active_user_id, ok).
    If ok is False, the network/API call failed transiently and callers should
    preserve the previous state instead of clearing Rich Presence.
    """
    if not userIDs:
        return "", 0, "", False

    r = makeWebRequest(
        f"https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/"
        f"?key={steamAPIKey}&format=json&steamids={','.join(userIDs)}"
    )
    sleep(0.2)

    if r is None:
        return gameName, gameSteamID, activeSteamUserID, False

    if r.status_code == 403:
        error(
            "Forbidden: access to the Steam API has been denied, please verify your Steam API key"
        )
        return gameName, gameSteamID, activeSteamUserID, False

    if r.status_code != 200:
        error(f"error code {r.status_code} met when trying to fetch game, ignoring")
        return gameName, gameSteamID, activeSteamUserID, False

    payload = safeJson(r, "Steam GetPlayerSummaries")
    if not isinstance(payload, dict):
        return gameName, gameSteamID, activeSteamUserID, False

    players = payload.get("response", {}).get("players")
    if not isinstance(players, list):
        error("unexpected response format from Steam GetPlayerSummaries")
        return gameName, gameSteamID, activeSteamUserID, False

    if len(players) != len(userIDs):
        error(
            "There seems to be an incorrect account ID given, please verify that your user ID(s) are correct"
        )

    players_by_id = {str(p.get("steamid")): p for p in players if isinstance(p, dict)}

    for steam_id in userIDs:
        player = players_by_id.get(steam_id)
        if not player:
            continue
        game_title = player.get("gameextrainfo")
        if game_title:
            if game_title != gameName:
                persona = player.get("personaname", steam_id)
                log(f"found game {game_title} played by {persona}")
            parsed_app_id = 0
            raw_game_id = player.get("gameid")
            if raw_game_id is not None:
                try:
                    parsed_app_id = int(raw_game_id)
                except (ValueError, TypeError):
                    parsed_app_id = 0
            return game_title, parsed_app_id, steam_id, True

    return "", 0, "", True


def getSteamRichPresence():
    global gameRichPresence

    target_uids = [activeSteamUserID] if activeSteamUserID else userIDs
    for uid in target_uids:
        try:
            id3 = int(uid) - 76561197960265728
        except (ValueError, TypeError):
            continue

        url = f"https://steamcommunity.com/miniprofile/{id3}"
        page_request = makeWebRequest(url)
        sleep(0.2)

        if page_request is None:
            return

        if page_request.status_code != 200:
            error(
                f"status code {page_request.status_code} returned whilst trying to fetch "
                f"enhanced rich presence for steam user ID `{uid}`, ignoring"
            )
            return

        soup = BeautifulSoup(page_request.content, "html.parser")
        mini_game_name = soup.find("span", class_="miniprofile_game_name")
        if mini_game_name is not None:
            mini_text = mini_game_name.get_text(strip=True)
            if mini_text and gameName and gameName != mini_text:
                continue

        rich_presence_tag = soup.find("span", class_="rich_presence")
        if rich_presence_tag is not None:
            gameRichPresence = rich_presence_tag.get_text(strip=True)
        else:
            gameRichPresence = ""
        return


def fetchDetectableApps(force_refresh: bool = False) -> list:
    global _detectableAppsCache
    global _detectableAppsCacheTime

    now = time()
    if (
        not force_refresh
        and _detectableAppsCache is not None
        and (now - _detectableAppsCacheTime) < DETECTABLE_CACHE_TTL_SECONDS
    ):
        return _detectableAppsCache

    for url in DISCORD_DETECTABLE_URLS:
        r = makeWebRequest(url, retries=2, timeout=25)
        if r is None:
            continue
        if r.status_code != 200:
            error(
                f"status code {r.status_code} returned from `{url}` whilst trying to fetch Discord's game list"
            )
            continue
        data = safeJson(r, url)
        if isinstance(data, list):
            _detectableAppsCache = data
            _detectableAppsCacheTime = now
            return data
        error(f"unexpected non-list response from `{url}`")

    if _detectableAppsCache is not None:
        log("using stale cached Discord detectable apps list")
        return _detectableAppsCache

    error("failed to fetch the list of Discord's game IDs")
    return []


def loadCustomGameIDs() -> list:
    entries = []
    custom_path = join(DATA_DIR, "customGameIDs.json")
    if not exists(custom_path):
        return entries

    try:
        with open(custom_path, "r", encoding="utf-8") as f:
            custom_data = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        error(f"failed to load `{custom_path}`: {exc}")
        return entries

    if not isinstance(custom_data, dict):
        error(f"`{custom_path}` must contain a JSON object mapping game names to Discord IDs")
        return entries

    log(f"loaded {len(custom_data)} custom discord game IDs from disk")
    for name, custom_id in custom_data.items():
        if name and custom_id is not None:
            entries.append({"name": str(name), "id": str(custom_id)})
    return entries


def getGameDiscordID():
    """Find the Discord Application ID matching the current gameName."""
    global appID

    log(f"fetching the Discord game ID for {gameName}")
    target = normalizeGameName(gameName)

    # Check user's customGameIDs.json FIRST so manual overrides take precedence
    custom_entries = loadCustomGameIDs()
    detectable_entries = fetchDetectableApps()
    all_entries = custom_entries + detectable_entries

    for entry in all_entries:
        if not isinstance(entry, dict):
            continue
        raw_name = entry.get("name")
        entry_id = entry.get("id")
        if not raw_name or not entry_id:
            continue

        candidate_names = [raw_name, f"{raw_name} demo"]
        aliases = entry.get("aliases")
        if isinstance(aliases, list):
            for alias in aliases:
                if isinstance(alias, str) and alias:
                    candidate_names.append(alias)
                    candidate_names.append(f"{alias} demo")

        normalized_candidates = {normalizeGameName(name) for name in candidate_names}
        if target in normalized_candidates:
            appID = str(entry_id)
            log(f"found the Discord game ID ({appID}) for {target}")
            return appID

    if isPlayingLocalGame:
        log(
            f"could not find the Discord game ID for {gameName}, defaulting to the secondary local game ID"
        )
        appID = str(defaultLocalAppID)
        return appID

    log(
        f"could not find the Discord game ID for {gameName}, defaulting to the default game ID"
    )
    appID = str(defaultAppID)
    return appID


def getImageFromDiscord():
    global coverImage
    global coverImageText

    if not appID:
        return

    log("getting icon from Discord")
    r = makeWebRequest(DISCORD_APP_RPC_URL.format(app_id=appID))
    if r is None:
        return

    if r.status_code != 200:
        error(
            f"status code {r.status_code} returned when requesting info about {gameName} from Discord, ignoring"
        )
        return

    payload = safeJson(r, "Discord app RPC metadata")
    if not isinstance(payload, dict):
        return

    icon_hash = payload.get("icon")
    if not icon_hash:
        log(f"Discord application {appID} has no icon set, skipping Discord icon")
        return

    coverImage = f"https://cdn.discordapp.com/app-icons/{appID}/{icon_hash}.webp?size=512"
    coverImageText = gameName
    log(f"successfully found Discord icon for {gameName}")


def getLocalPresence():
    global gameName
    global startTime
    global isPlayingLocalGame
    global isPlayingSteamGame

    configured_local_games = [str(g).lower() for g in localGames]
    if not configured_local_games:
        return

    process_creation_times = {}
    try:
        for proc in psutil.process_iter(["name", "create_time"]):
            try:
                proc_name = proc.info.get("name")
                proc_ctime = proc.info.get("create_time")
                if proc_name:
                    lower_name = proc_name.lower()
                    if lower_name not in process_creation_times:
                        process_creation_times[lower_name] = int(proc_ctime or time())
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
    except Exception as exc:
        error(f"failed scanning local processes: {exc}")
        return

    matched_process = None
    matched_ctime = 0
    for local_game in configured_local_games:
        if local_game in process_creation_times:
            matched_process = local_game
            matched_ctime = process_creation_times[local_game]
            if not isPlaying:
                log(f"found {matched_process} running locally")
            break

    if matched_process is None:
        return

    ensureDataDir()
    games_path = join(DATA_DIR, "games.txt")
    display_name = None

    try:
        with open(games_path, "r", encoding="utf-8") as games_file:
            for raw_line in games_file:
                line = raw_line.strip()
                if not line or "=" not in line:
                    continue
                proc_key, friendly_name = line.split("=", 1)
                if proc_key.strip().lower() == matched_process:
                    display_name = friendly_name.strip()
                    if not isPlaying:
                        log(f"found name for {display_name} on disk")
                    break
    except OSError as exc:
        error(f"failed reading `{games_path}`: {exc}")

    if not display_name:
        display_name = matched_process.title()
        log(f"could not find a name for {matched_process}, adding an entry to data/games.txt")
        try:
            with open(games_path, "a", encoding="utf-8") as games_file:
                games_file.write(f"{matched_process}={display_name}\n")
        except OSError as exc:
            error(f"failed writing to `{games_path}`: {exc}")

    isPlayingLocalGame = True
    isPlayingSteamGame = False
    gameName = display_name
    startTime = matched_ctime


def safeCloseRPC():
    global RPC
    global rpcConnected

    if RPC is None:
        rpcConnected = False
        return

    client = RPC
    was_connected = rpcConnected
    RPC = None
    rpcConnected = False

    if was_connected:
        try:
            client.clear()
        except Exception as exc:
            error(f"failed to clear Discord presence cleanly: {exc}")

        try:
            client.send_data(2, {"v": 1, "client_id": client.client_id})
        except Exception:
            pass

    writer = getattr(client, "sock_writer", None)
    loop = getattr(client, "loop", None)

    async def _flush_and_close_writer():
        if writer is None:
            return
        try:
            await asyncio.wait_for(writer.drain(), timeout=2.0)
        except Exception:
            pass
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
        except Exception:
            pass

    if loop is not None and not loop.is_closed():
        try:
            loop.run_until_complete(_flush_and_close_writer())
        except Exception:
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
        try:
            loop.close()
        except Exception:
            pass
    elif writer is not None:
        try:
            writer.close()
        except Exception:
            pass


def connectRPC(client_id: str) -> bool:
    global RPC
    global rpcConnected

    safeCloseRPC()
    client = None
    init_loop = None
    try:
        client = Presence(client_id=str(client_id))
        init_loop = getattr(client, "loop", None)
        client.connect()
        if init_loop is not None and init_loop is not getattr(client, "loop", None) and not init_loop.is_closed():
            init_loop.close()
        RPC = client
        rpcConnected = True
        return True
    except DiscordNotFound:
        error("Discord is not running or IPC socket not found; will retry on next cycle")
    except (InvalidPipe, PipeClosed, ConnectionTimeout, ResponseTimeout, OSError) as exc:
        error(f"could not connect to Discord IPC ({exc}); will retry on next cycle")
    except InvalidID:
        error(f"Discord rejected application ID `{client_id}` as invalid")
    except (DiscordError, ServerError, PyPresenceException) as exc:
        error(f"Discord RPC handshake failed: {exc}")
    except Exception as exc:
        error(f"unexpected error connecting to Discord RPC: {exc}")

    for loop_obj in (init_loop, getattr(client, "loop", None)):
        if loop_obj is not None and not loop_obj.is_closed():
            try:
                loop_obj.close()
            except Exception:
                pass

    RPC = None
    rpcConnected = False
    return False


def setPresenceDetails() -> bool:
    global activeRichPresence
    global startTime

    if not gameName or isGameFiltered(gameName):
        return False

    if not rpcConnected or RPC is None:
        if not appID or not connectRPC(appID):
            return False

    details = None
    state = None
    buttons = None

    # If using the generic fallback Discord app ID, display the actual game title in details
    if str(appID) == str(defaultAppID) or str(appID) == str(defaultLocalAppID):
        details = gameName

    if gameRichPresence:
        if details is None:
            if activeRichPresence != gameRichPresence:
                log(f"setting the details for {gameName} to `{gameRichPresence}`")
            details = gameRichPresence
        elif state is None:
            if activeRichPresence != gameRichPresence:
                log(f"setting the state for {gameName} to `{gameRichPresence}`")
            state = gameRichPresence

    activeRichPresence = gameRichPresence

    if state is None and gameReviewScore:
        state = f"{gameReviewString} - {gameReviewScore}%"

    if addSteamStoreButton and gameSteamID:
        price = getGamePrice()
        log(f"price of {gameName} - {price}")
        if price is not None:
            label = f"{gameName} on Steam - {price}"
            if len(label) > 32:
                label = f"{gameName} - {price}"
            if len(label) > 32:
                label = f"Get it on Steam! - {price}"
            if len(label) > 32:
                label = f"On Steam! - {price}"
            if len(label) > 32:
                label = label[:32]
            buttons = [
                {
                    "label": label,
                    "url": f"https://store.steampowered.com/app/{gameSteamID}",
                }
            ]

    if not startTime:
        startTime = int(time())

    large_img = coverImage if coverImage else None
    large_txt = sanitizeDiscordText(coverImageText) if large_img else None
    small_img = customIconURL if customIconURL else None
    small_txt = sanitizeDiscordText(customIconText) if small_img else None

    log("pushing presence to Discord")
    try:
        RPC.update(
            details=sanitizeDiscordText(details),
            state=sanitizeDiscordText(state),
            start=int(startTime),
            large_image=large_img,
            large_text=large_txt,
            small_image=small_img,
            small_text=small_txt,
            buttons=buttons,
        )
        return True
    except (PipeClosed, InvalidPipe, BrokenPipeError, ConnectionResetError, OSError) as exc:
        error(f"Discord IPC connection lost ({exc}); will reconnect on next cycle")
        safeCloseRPC()
        return False
    except Exception as exc:
        error(f"pushing presence failed...\nError encountered: {exc}")
        return False


def verifyProjectVersion():
    meta_file = getMetaFile()
    version = str(meta_file.get("structure-version", ""))

    if version == "0":
        print("----------------------------------------------------------", flush=True)
        log("updating meta.json's structure-version to `1`")
        import shutil

        os.makedirs(DATA_DIR, exist_ok=True)
        expected_files = {
            "icons.txt": "",
            "games.txt": "",
            "customGameIDs.json": "{}",
        }

        for filename, default_content in expected_files.items():
            src_path = join(BASE_DIR, filename)
            dst_path = join(DATA_DIR, filename)
            if not exists(src_path) and not exists(dst_path):
                log(f"creating file `{filename}`")
                with open(src_path, "w", encoding="utf-8") as f:
                    f.write(default_content)

        try:
            for filename in ("icons.txt", "games.txt", "customGameIDs.json", "meta.json"):
                src_path = join(BASE_DIR, filename)
                dst_path = join(DATA_DIR, filename)
                if exists(src_path):
                    if not exists(dst_path):
                        log(f"moving {src_path}")
                        shutil.move(src_path, dst_path)
                    else:
                        os.remove(src_path)

            writeToMetaFile(["structure-version"], "1")
        except Exception as exc:
            error(
                f"error encountered whilst trying to update the config-version to version 1, exiting\n"
                f"Error encountered: {exc}"
            )
            sys.exit(1)
        print("----------------------------------------------------------", flush=True)
    elif version == "1":
        ensureDataDir()
        print("----------------------------------------------------------", flush=True)
        log("program's current folder structure version is up to date...")
        print("----------------------------------------------------------", flush=True)
    else:
        error("invalid structure-version found in meta.json, exiting")
        sys.exit(1)


def parseVersionTuple(tag: str):
    parts = [int(n) for n in re.findall(r"\d+", str(tag))]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts[:4])


def checkForUpdate():
    url = "https://api.github.com/repos/JustTemmie/steam-presence/releases/latest"
    r = makeWebRequest(url, retries=1, timeout=10)
    if r is None:
        return

    if r.status_code != 200:
        error(
            f"status code {r.status_code} received when trying to find latest version of steam-presence, ignoring"
        )
        return

    payload = safeJson(r, "GitHub latest release")
    if not isinstance(payload, dict) or "tag_name" not in payload:
        return

    newest_version = payload["tag_name"]
    if parseVersionTuple(newest_version) > parseVersionTuple(currentVersion):
        print("----------------------------------------------------------", flush=True)
        print("there's a newer update available!", flush=True)
        print(
            f"if you wish to update from `{currentVersion}` to `{newest_version}` simply run "
            f"`git pull` from the terminal/cmd in the same folder as main.py",
            flush=True,
        )
        print(
            f"commits made in this time frame: "
            f"https://github.com/JustTemmie/steam-presence/compare/{currentVersion}...{newest_version}",
            flush=True,
        )
        print("----------------------------------------------------------", flush=True)
        if parseVersionTuple(newest_version)[0] == 2:
            print(
                "DO NOTE, UPDATING TO VERSION 2 OF STEAM PRESENCE WILL REQUIRE YOU TO COMPLETELY REDO YOUR CONFIG FILE",
                flush=True,
            )
            print("----------------------------------------------------------", flush=True)


def applyConfig(config: dict):
    global userID
    global userIDs
    global steamAPIKey
    global defaultAppID
    global defaultLocalAppID
    global localGames
    global blacklist
    global whitelist
    global steamStoreCoverartBackup
    global gridEnabled
    global sgdb
    global _sgdbApiKey
    global customIconURL
    global customIconText
    global addSteamStoreButton
    global steamStoreRegion
    global pollIntervalSeconds

    steamAPIKey = str(config["STEAM_API_KEY"])
    defaultAppID = str(config["DISCORD_APPLICATION_ID"])
    defaultLocalAppID = str(config["LOCAL_GAMES"]["LOCAL_DISCORD_APPLICATION_ID"])
    localGames = list(config["LOCAL_GAMES"]["GAMES"])
    blacklist = list(config["BLACKLIST"])
    whitelist = list(config["WHITELIST"])

    steamStoreCoverartBackup = bool(config["COVER_ART"]["USE_STEAM_STORE_FALLBACK"])
    gridEnabled = bool(config["COVER_ART"]["STEAM_GRID_DB"]["ENABLED"])
    grid_key = config["COVER_ART"]["STEAM_GRID_DB"]["STEAM_GRID_API_KEY"]

    if gridEnabled:
        if sgdb is None or _sgdbApiKey != grid_key:
            log("initializing the SteamGrid database...")
            try:
                sgdb = SteamGridDB(grid_key)
                _sgdbApiKey = grid_key
            except Exception as exc:
                error(f"failed to initialize SteamGridDB: {exc}")
                sgdb = None
                gridEnabled = False
    else:
        sgdb = None
        _sgdbApiKey = None

    if config["CUSTOM_ICON"]["ENABLED"]:
        customIconURL = config["CUSTOM_ICON"]["URL"] or None
        customIconText = config["CUSTOM_ICON"]["TEXT"] or None
    else:
        customIconURL = None
        customIconText = None

    addSteamStoreButton = bool(config["ADD_STEAM_STORE_BUTTON"])
    steamStoreRegion = str(config.get("STEAM_STORE_REGION", "us"))
    try:
        pollIntervalSeconds = max(15, int(config.get("POLL_INTERVAL", 15)))
    except (ValueError, TypeError):
        pollIntervalSeconds = 15

    userIDs = parseUserIDs(config["USER_IDS"])
    userID = ",".join(userIDs)


def _handleShutdownSignal(signum, _frame):
    global _shutdownRequested
    log(f"received signal {signum}, shutting down gracefully...")
    _shutdownRequested = True


def _interruptibleSleep(seconds: float):
    end = time() + seconds
    while not _shutdownRequested and time() < end:
        sleep(min(1.0, max(0.0, end - time())))


def main():
    global gameName
    global gameSteamID
    global activeSteamUserID
    global gameReviewScore
    global gameReviewString
    global gameRichPresence
    global activeRichPresence
    global startTime
    global isPlaying
    global isPlayingLocalGame
    global isPlayingSteamGame
    global coverImage
    global coverImageText
    global appID
    global currentGameBlacklisted

    signal.signal(signal.SIGTERM, _handleShutdownSignal)
    signal.signal(signal.SIGINT, _handleShutdownSignal)

    checkForUpdate()
    verifyProjectVersion()

    log("loading config file")
    config = getConfigFile()
    applyConfig(config)

    isPlaying = False
    isPlayingLocalGame = False
    isPlayingSteamGame = False
    startTime = 0
    coverImage = None
    coverImageText = None
    gameSteamID = 0
    activeSteamUserID = ""
    gameReviewScore = 0
    gameReviewString = ""
    gameName = ""
    previousGameName = ""
    gameRichPresence = ""
    activeRichPresence = None
    currentGameBlacklisted = False

    log("everything is ready!")
    print("----------------------------------------------------------", flush=True)

    try:
        while not _shutdownRequested:
            try:
                config = getConfigFile()
                applyConfig(config)

                do_local_games = bool(config["LOCAL_GAMES"]["ENABLED"])
                do_web_scraping = bool(config["WEB_SCRAPE"])
                do_custom_game = bool(config["GAME_OVERWRITE"]["ENABLED"])
                custom_game_name = str(config["GAME_OVERWRITE"]["NAME"])
                custom_game_start_offset = config["GAME_OVERWRITE"]["SECONDS_SINCE_START"] or 0
                do_steam_rich_presence = bool(config["FETCH_STEAM_RICH_PRESENCE"])
                fetch_steam_reviews = bool(config["FETCH_STEAM_REVIEWS"])

                # Detect current game
                detected_game_name = ""
                detected_steam_id = 0
                detected_user_id = ""
                detected_is_steam = False
                detected_is_local = False

                if do_custom_game:
                    detected_game_name = custom_game_name
                else:
                    steam_title, steam_id, steam_uid, steam_ok = getSteamPresence()
                    if not steam_ok:
                        # Transient Steam API error: keep current state until next cycle
                        _interruptibleSleep(pollIntervalSeconds * max(1, len(userIDs)))
                        continue

                    if steam_title:
                        detected_game_name = steam_title
                        detected_steam_id = steam_id
                        detected_user_id = steam_uid
                        detected_is_steam = True
                    else:
                        gameName = ""
                        isPlayingSteamGame = False
                        isPlayingLocalGame = False
                        if do_local_games:
                            getLocalPresence()
                            if gameName:
                                detected_game_name = gameName
                                detected_is_local = True
                        if not detected_game_name and do_web_scraping:
                            getWebScrapePresence()
                            if gameName:
                                detected_game_name = gameName

                gameName = detected_game_name
                isPlayingSteamGame = detected_is_steam
                isPlayingLocalGame = detected_is_local
                activeSteamUserID = detected_user_id

                if isPlayingSteamGame:
                    gameSteamID = detected_steam_id
                elif previousGameName != gameName:
                    gameSteamID = 0

                if do_steam_rich_presence and isPlayingSteamGame and gameName:
                    getSteamRichPresence()
                elif previousGameName != gameName:
                    gameRichPresence = ""

                # Re-evaluate if a previously filtered game was un-blacklisted/whitelisted at runtime
                if previousGameName == gameName and gameName:
                    if isGameFiltered(gameName):
                        if isPlaying or rpcConnected:
                            log(f"closing previous rich presence object, {gameName} is now filtered")
                            safeCloseRPC()
                            print("----------------------------------------------------------", flush=True)
                        isPlaying = False
                    elif not isPlaying:
                        previousGameName = ""

                # Handle game change (started, switched, or stopped)
                if previousGameName != gameName:
                    gameReviewScore = 0
                    gameReviewString = ""
                    activeRichPresence = None
                    currentGameBlacklisted = False

                    if not gameName:
                        if isPlaying or rpcConnected:
                            log(
                                f"closing previous rich presence object, no longer playing {previousGameName}"
                            )
                            safeCloseRPC()
                            print("----------------------------------------------------------", flush=True)
                        previousGameName = ""
                        startTime = 0
                        gameSteamID = 0
                        gameRichPresence = ""
                        coverImage = None
                        coverImageText = None
                        appID = ""
                        isPlaying = False
                    else:
                        if isGameFiltered(gameName):
                            if isPlaying or rpcConnected:
                                log(
                                    f"closing previous rich presence object, {gameName} is filtered"
                                )
                                safeCloseRPC()
                            isPlaying = False
                            previousGameName = gameName
                            print("----------------------------------------------------------", flush=True)
                        else:
                            getGameSteamID()
                            if fetch_steam_reviews and gameSteamID:
                                getGameReviews()

                            if not isPlayingLocalGame:
                                startTime = int(time())
                            if do_custom_game:
                                log(f"using custom game '{custom_game_name}'")
                                if custom_game_start_offset:
                                    startTime = int(time() - custom_game_start_offset)

                            log(f"game changed, updating to '{gameName}'")

                            getGameDiscordID()
                            getGameImage()

                            if isPlaying or rpcConnected:
                                log(f"RPC for {previousGameName} still open, closing it")
                                safeCloseRPC()

                            log(f"creating new rich presence object for {gameName}")
                            if connectRPC(appID):
                                setPresenceDetails()

                            isPlaying = True
                            previousGameName = gameName
                            print("----------------------------------------------------------", flush=True)

                # Retry Discord connection if Discord was unavailable or restarted mid-game
                elif isPlaying and gameName and not isGameFiltered(gameName):
                    if not rpcConnected:
                        log(f"reconnecting rich presence for {gameName}")
                        if connectRPC(appID):
                            setPresenceDetails()
                            print("----------------------------------------------------------", flush=True)
                    elif activeRichPresence != gameRichPresence:
                        setPresenceDetails()
                        print("----------------------------------------------------------", flush=True)

            except Exception as exc:
                error(f"unexpected error in main loop: {exc}\n{traceback.format_exc()}")

            _interruptibleSleep(pollIntervalSeconds * max(1, len(userIDs)))
    finally:
        safeCloseRPC()
        log("steam-presence stopped cleanly")


if __name__ == "__main__":
    main()
