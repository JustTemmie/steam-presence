import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

MODULE_PATH = Path(__file__).resolve().parent.parent / "main.py"
spec = importlib.util.spec_from_file_location("steam_presence_main", MODULE_PATH)
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, content=b"", bad_json=False):
        self.status_code = status_code
        self._json_data = json_data
        self.content = content
        self._bad_json = bad_json

    def json(self):
        if self._bad_json:
            raise ValueError("Invalid JSON")
        return self._json_data


class TestSteamPresence(unittest.TestCase):
    def setUp(self):
        sp._detectableAppsCache = None
        sp._detectableAppsCacheTime = 0.0
        sp.gameName = ""
        sp.gameSteamID = 0
        sp.appID = ""
        sp.defaultAppID = "869994714093465680"
        sp.defaultLocalAppID = "1062648118375616594"
        sp.coverImage = None
        sp.coverImageText = None
        sp.gameReviewScore = 0
        sp.gameReviewString = ""
        sp.gameRichPresence = ""
        sp.activeRichPresence = None
        sp.isPlayingLocalGame = False
        sp.isPlayingSteamGame = False
        sp.blacklist = []
        sp.whitelist = []
        sp.currentGameBlacklisted = False
        sp.RPC = None
        sp.rpcConnected = False

    def test_remove_chars_including_index_zero(self):
        self.assertEqual(sp.removeChars("™Sample Game®©℠"), "Sample Game")
        self.assertEqual(sp.removeChars(""), "")

    def test_deep_merge_preserves_nested_defaults(self):
        merged = sp.deepMerge(
            sp.DEFAULT_SETTINGS,
            {"COVER_ART": {"STEAM_GRID_DB": {"ENABLED": True}}},
        )
        self.assertTrue(merged["COVER_ART"]["STEAM_GRID_DB"]["ENABLED"])
        self.assertEqual(
            merged["COVER_ART"]["STEAM_GRID_DB"]["STEAM_GRID_API_KEY"],
            "STEAM_GRID_API_KEY",
        )
        self.assertTrue(merged["COVER_ART"]["USE_STEAM_STORE_FALLBACK"])

    def test_parse_user_ids(self):
        self.assertEqual(sp.parseUserIDs(" 123 , 456 , "), ["123", "456"])
        self.assertEqual(sp.parseUserIDs(["123", 456]), ["123", "456"])
        self.assertEqual(sp.parseUserIDs(12345), [])

    def test_sanitize_discord_text(self):
        self.assertIsNone(sp.sanitizeDiscordText(None))
        self.assertIsNone(sp.sanitizeDiscordText("   "))
        self.assertEqual(sp.sanitizeDiscordText("A"), "A ")
        sanitized = sp.sanitizeDiscordText("x" * 200)
        self.assertEqual(len(sanitized), 128)
        self.assertTrue(sanitized.endswith("..."))

    def test_discord_id_handles_404_and_dict_payload(self):
        sp.gameName = "Black Desert"
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_data_dir = sp.DATA_DIR
            try:
                sp.DATA_DIR = tmpdir
                with patch.object(
                    sp,
                    "makeWebRequest",
                    return_value=FakeResponse(404, {"message": "404: Not Found", "code": 0}),
                ):
                    app_id = sp.getGameDiscordID()
                    self.assertEqual(app_id, sp.defaultAppID)
            finally:
                sp.DATA_DIR = orig_data_dir

    def test_discord_id_matches_detectable_and_null_aliases(self):
        sp.gameName = "Black Desert"
        detectable = [
            {"id": "111", "name": None, "aliases": None},
            {"id": "1402418374851432561", "name": "Black Desert", "aliases": None},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_data_dir = sp.DATA_DIR
            try:
                sp.DATA_DIR = tmpdir
                with patch.object(sp, "makeWebRequest", return_value=FakeResponse(200, detectable)):
                    app_id = sp.getGameDiscordID()
                    self.assertEqual(app_id, "1402418374851432561")
            finally:
                sp.DATA_DIR = orig_data_dir

    def test_discord_id_custom_overrides_detectable(self):
        sp.gameName = "Black Desert"
        detectable = [{"id": "1402418374851432561", "name": "Black Desert", "aliases": []}]
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_data_dir = sp.DATA_DIR
            try:
                sp.DATA_DIR = tmpdir
                with open(os.path.join(tmpdir, "customGameIDs.json"), "w", encoding="utf-8") as f:
                    json.dump({"Black Desert": "999999999"}, f)
                with patch.object(sp, "makeWebRequest", return_value=FakeResponse(200, detectable)):
                    app_id = sp.getGameDiscordID()
                    self.assertEqual(app_id, "999999999")
            finally:
                sp.DATA_DIR = orig_data_dir

    def test_discord_null_icon_falls_back_to_steam_store(self):
        sp.gameName = "Black Desert"
        sp.gameSteamID = 582660
        sp.appID = "1402418374851432561"
        sp.gridEnabled = False
        sp.steamStoreCoverartBackup = True

        def fake_request(url, *args, **kwargs):
            if "discord.com" in url:
                return FakeResponse(200, {"id": "1402418374851432561", "name": "Black Desert", "icon": None})
            if "store.steampowered.com" in url:
                return FakeResponse(
                    200,
                    {"582660": {"success": True, "data": {"header_image": "https://steam/header.jpg?t=123"}}},
                )
            return None

        with tempfile.TemporaryDirectory() as tmpdir:
            orig_data_dir = sp.DATA_DIR
            try:
                sp.DATA_DIR = tmpdir
                with patch.object(sp, "makeWebRequest", side_effect=fake_request):
                    sp.getGameImage()
                    self.assertEqual(sp.coverImage, "https://steam/header.jpg?t=123")
                    self.assertEqual(sp.coverImageText, "Black Desert on Steam")
            finally:
                sp.DATA_DIR = orig_data_dir

    def test_icon_cache_preserves_equals_in_query_url(self):
        sp.gameName = "Black Desert"
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_data_dir = sp.DATA_DIR
            try:
                sp.DATA_DIR = tmpdir
                with open(os.path.join(tmpdir, "icons.txt"), "w", encoding="utf-8") as f:
                    f.write("\nmalformed line\nblack desert=https://cdn.example/img.png?size=512&v=2||Custom Art\n")
                sp.getGameImage()
                self.assertEqual(sp.coverImage, "https://cdn.example/img.png?size=512&v=2")
                self.assertEqual(sp.coverImageText, "Custom Art")
            finally:
                sp.DATA_DIR = orig_data_dir

    def test_steam_id_demo_lookup_no_copy_module_crash(self):
        sp.gameName = "Factorio Demo"
        sp.gameSteamID = 0
        sp.steamAPIKey = "STEAM_API_KEY"
        with patch.object(
            sp,
            "makeWebRequest",
            return_value=FakeResponse(200, {"items": [{"id": 427520, "name": "Factorio"}]}),
        ), patch.object(sp, "sleep"):
            found = sp.getGameSteamID()
            self.assertEqual(found, 427520)

    def test_game_reviews_bounded_retries(self):
        sp.gameName = "Test Game"
        sp.gameSteamID = 12345
        mock_req = MagicMock(return_value=FakeResponse(200, {"success": 2}))
        with patch.object(sp, "makeWebRequest", mock_req), patch.object(sp, "sleep"):
            sp.getGameReviews(max_retries=3)
            self.assertEqual(mock_req.call_count, 3)
            self.assertEqual(sp.gameReviewScore, 0)

    def test_game_price_handles_success_false_and_discount(self):
        sp.gameName = "Test Game"
        sp.gameSteamID = 12345
        with patch.object(sp, "makeWebRequest", return_value=FakeResponse(200, {"12345": {"success": False}})), patch.object(sp, "sleep"):
            self.assertIsNone(sp.getGamePrice())

        discounted = {
            "12345": {
                "success": True,
                "data": {
                    "is_free": False,
                    "price_overview": {"final_formatted": "$9.99", "discount_percent": 50},
                },
            }
        }
        with patch.object(sp, "makeWebRequest", return_value=FakeResponse(200, discounted)), patch.object(sp, "sleep"):
            self.assertEqual(sp.getGamePrice(), "$9.99 (-50%)")

    def test_steam_rich_presence_empty_span(self):
        sp.gameName = "Black Desert"
        sp.activeSteamUserID = "76561198000000000"
        html = b'<span class="miniprofile_game_name">Black Desert</span><span class="rich_presence"></span>'
        with patch.object(sp, "makeWebRequest", return_value=FakeResponse(200, content=html)), patch.object(sp, "sleep"):
            sp.getSteamRichPresence()
            self.assertEqual(sp.gameRichPresence, "")

        html2 = b'<span class="miniprofile_game_name">Black Desert</span><span class="rich_presence">Exploring</span>'
        with patch.object(sp, "makeWebRequest", return_value=FakeResponse(200, content=html2)), patch.object(sp, "sleep"):
            sp.getSteamRichPresence()
            self.assertEqual(sp.gameRichPresence, "Exploring")

    def test_rpc_disconnect_handled_gracefully(self):
        sp.gameName = "Black Desert"
        sp.appID = "1402418374851432561"
        with patch.object(sp, "Presence", side_effect=sp.DiscordNotFound):
            self.assertFalse(sp.connectRPC(sp.appID))
            self.assertFalse(sp.rpcConnected)

    def test_presence_uses_standard_rpc_update_and_game_name_large_text(self):
        sp.gameName = "Black Desert"
        sp.appID = "1402418374851432561"
        sp.rpcConnected = True
        mock_rpc = MagicMock()
        sp.RPC = mock_rpc

        with patch.object(
            sp,
            "makeWebRequest",
            return_value=FakeResponse(
                200,
                {"id": "1402418374851432561", "name": "Black Desert Online", "icon": "abc123"},
            ),
        ):
            sp.getImageFromDiscord()
        self.assertEqual(sp.coverImageText, "Black Desert")

        self.assertTrue(sp.setPresenceDetails())
        kwargs = mock_rpc.update.call_args.kwargs
        self.assertNotIn("payload_override", kwargs)
        self.assertEqual(kwargs["large_text"], "Black Desert")

    def test_version_tuple_parsing(self):
        self.assertTrue(sp.parseVersionTuple("v1.13.0") > sp.parseVersionTuple("v1.12.4"))
        self.assertEqual(sp.parseVersionTuple("v2.0.0-beta1"), (2, 0, 0, 1))

    def test_safe_close_rpc_clears_drains_and_closes_loop(self):
        import asyncio
        from unittest.mock import AsyncMock

        loop = asyncio.new_event_loop()
        writer = MagicMock()
        writer.drain = AsyncMock()
        writer.wait_closed = AsyncMock()
        client = MagicMock()
        client.client_id = "1402418374851432561"
        client.sock_writer = writer
        client.loop = loop

        sp.RPC = client
        sp.rpcConnected = True
        sp.safeCloseRPC()

        client.clear.assert_called_once()
        client.send_data.assert_called_once_with(2, {"v": 1, "client_id": "1402418374851432561"})
        writer.drain.assert_awaited_once()
        writer.close.assert_called_once()
        writer.wait_closed.assert_awaited_once()
        self.assertTrue(loop.is_closed())
        self.assertIsNone(sp.RPC)
        self.assertFalse(sp.rpcConnected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
