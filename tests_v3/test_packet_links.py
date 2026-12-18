import unittest
from dataclasses import FrozenInstanceError

from task_manager.packets.links import TelegramLink, parse_telegram_link


class PacketLinkTests(unittest.TestCase):
    def assert_link(self, raw, expected):
        link = parse_telegram_link(raw)
        self.assertEqual(link, expected)
        self.assertEqual(parse_telegram_link(link.url), link)

    def assert_rejected(self, *urls):
        for url in urls:
            with self.subTest(url=url):
                self.assertIsNone(parse_telegram_link(url))

    def test_start_normalizes_only_the_username_and_origin(self):
        expected = TelegramLink(
            "start", "name_12", "Ab-9_X", "", "https://t.me/name_12?start=Ab-9_X"
        )
        for raw in (
            "https://t.me/Name_12?start=Ab-9_X",
            "HTTPS://T.ME/Name_12?start=Ab-9_X",
            "https://telegram.me/Name_12?start=Ab-9_X",
            "https://telegram.dog/Name_12?start=Ab-9_X",
            "tg://resolve?domain=Name_12&start=Ab-9_X",
            "tg://resolve?start=Ab-9_X&domain=Name_12",
        ):
            with self.subTest(raw=raw):
                self.assert_link(raw, expected)

    def test_parsed_link_is_immutable(self):
        link = parse_telegram_link("https://t.me/NameBot?start=x")
        self.assertIsInstance(link, TelegramLink)
        with self.assertRaises(FrozenInstanceError):
            link.url = "https://example.org"

    def test_main_app_keeps_the_startapp_flag_without_a_token(self):
        expected = TelegramLink("mini_app", "namebot", "", "", "https://t.me/namebot?startapp")
        for raw in (
            "https://t.me/NameBot?startapp",
            "https://t.me/NameBot?startapp=",
            "tg://resolve?domain=NameBot&startapp",
        ):
            with self.subTest(raw=raw):
                self.assert_link(raw, expected)

    def test_named_app_also_works_without_a_query(self):
        expected = TelegramLink("mini_app", "namebot", "", "My_app", "https://t.me/namebot/My_app")
        for raw in (
            "https://t.me/NameBot/My_app",
            "https://t.me/NameBot/My_app?startapp",
            "https://t.me/NameBot/My_app?startapp=",
            "tg://resolve?domain=NameBot&appname=My_app",
        ):
            with self.subTest(raw=raw):
                self.assert_link(raw, expected)

    def test_app_mode_and_parameter_have_canonical_order(self):
        self.assert_link(
            "tg://resolve?mode=compact&appname=My_app&domain=NameBot&startapp=Ab_1-",
            TelegramLink(
                "mini_app", "namebot", "Ab_1-", "My_app",
                "https://t.me/namebot/My_app?startapp=Ab_1-&mode=compact",
            ),
        )
        self.assert_link(
            "https://t.me/NameBot?mode=fullscreen&startapp=Token",
            TelegramLink(
                "mini_app", "namebot", "Token", "",
                "https://t.me/namebot?startapp=Token&mode=fullscreen",
            ),
        )
        self.assert_link(
            "tg://resolve?domain=NameBot&startapp=&mode=compact",
            TelegramLink(
                "mini_app", "namebot", "", "", "https://t.me/namebot?startapp&mode=compact"
            ),
        )
        self.assert_link(
            "https://t.me/NameBot/My_app?mode=fullscreen",
            TelegramLink(
                "mini_app", "namebot", "", "My_app", "https://t.me/namebot/My_app?mode=fullscreen"
            ),
        )

    def test_parameter_length_limits(self):
        for key, limit in (("start", 64), ("startapp", 512)):
            for prefix in ("https://t.me/NameBot?", "tg://resolve?domain=NameBot&"):
                base = f"{prefix}{key}="
                for size in (1, limit):
                    with self.subTest(base=base, size=size):
                        token = "A" * size
                        link = parse_telegram_link(base + token)
                        self.assertIsNotNone(link)
                        self.assertEqual(link.parameter, token)
                self.assert_rejected(base + "A" * (limit + 1))

    def test_username_and_app_short_name_length_boundaries(self):
        for username, name in (("Alpha", "app"), ("A" * 32, "B" * 30)):
            expected = TelegramLink(
                "mini_app", username.lower(), "X_9", name,
                f"https://t.me/{username.lower()}/{name}?startapp=X_9",
            )
            self.assert_link(f"https://t.me/{username}/{name}?startapp=X_9", expected)
            self.assert_link(
                f"tg://resolve?domain={username}&appname={name}&startapp=X_9", expected
            )
        self.assert_rejected(
            "https://t.me/Abcd?start=token", "https://t.me/NameBot/ab",
            "https://t.me/NameBot/" + "A" * 31,
            "tg://resolve?domain=NameBot&appname=12345&startapp=token",
        )

    def test_reserved_routes_cannot_be_rebuilt_as_app_links(self):
        for route in (
            "JoinChat", "addemoji", "addstickers", "addtheme", "addlist", "setlanguage",
            "contact", "settings", "login", "giftcode", "invoice", "boost", "share",
        ):
            self.assert_rejected(
                f"https://t.me/{route}/example",
                f"tg://resolve?domain={route}&appname=example&startapp=x",
            )

    def test_rejects_plain_links_and_other_telegram_actions(self):
        self.assert_rejected(
            "", "https://t.me", "https://t.me/NameBot", "tg://resolve?domain=NameBot",
            "https://t.me/NameBot/12345", "https://t.me/NameBot/12345?startapp=x",
            "https://t.me/NameBot/s/123", "https://t.me/c/123/456",
            "https://t.me/+InviteCode", "https://t.me/joinchat/InviteCode",
            "https://t.me/addstickers/StickerSet", "https://t.me/share/url",
            "tg://join?invite=InviteCode", "tg://resolve?domain=NameBot&post=123",
            "https://t.me/telegrampassport?start=token",
        )
        for key in ("startgroup", "startchannel", "startattach", "game", "voicechat", "text"):
            self.assert_rejected(f"https://t.me/NameBot?{key}=value")

    def test_rejects_empty_start_and_ambiguous_action_or_mode(self):
        for query in (
            "start", "start=", "start=&startapp", "start=x&startapp=y",
            "start=x&mode=compact", "mode=fullscreen", "startapp&mode",
            "startapp&mode=", "startapp&mode=full", "startapp&mode=Compact",
            "start=x&other", "startapp&foo=", "startapp=x&game=abc",
            "start=x&domain=NameBot", "appname=My_app&startapp=x",
            "start=x&start=x", "startapp&startapp=", "startapp=x&startapp=y",
            "startapp&mode=compact&mode=fullscreen", "Start=x",
            "&start=x", "start=x&", "startapp&&mode=compact", "start=x;start=y",
        ):
            self.assert_rejected("https://t.me/NameBot?" + query)
        self.assert_rejected(
            "https://t.me/NameBot/My_app?start=x", "https://t.me/NameBot/My_app?",
            "https://t.me/NameBot/My_app?game=x", "tg://resolve?start=x",
            "tg://resolve?domain=NameBot&domain=NameBot&start=x",
            "tg://resolve?domain=NameBot&appname=My_app&appname=My_app",
            "tg://resolve?domain=NameBot&appname=&startapp=x",
            "tg://resolve?domain=NameBot&appname=My_app&start=x",
            "tg://resolve?domain=NameBot&mode=compact",
            "tg://resolve?domain=NameBot&appname=My_app&startapp=x&mode=compact&extra=x",
            "tg://resolve?domain=NameBot&appname=My_app&startapp&mode=compact&startapp=y",
            "tg://resolve?domain=NameBot&start=x&startapp=y",
            "tg://resolve?domain=NameBot&start=",
        )

    def test_rejects_disguised_origins_and_wrong_routes(self):
        for origin in (
            "http://t.me", "//t.me", "t.me", "https://t.me.", "https://t.me.evil.test",
            "https://evil.test", "https://t．me", "https://t.me@evil.test",
            "https://evil.test@t.me", "https://@t.me", "https://user:pass@t.me",
            "https://t.me:443", "https://t.me:", "https://t.me:bad", "https://[t.me",
            "https://t.me\\@evil.test", "https://t%2eme", "tg://t.me",
        ):
            self.assert_rejected(origin + "/NameBot?start=x")
        for route in ("tg:resolve", "tg://resolve/", "tg://resolve:443", "tg://x@resolve",
                      "tg://resolve.evil.test", "https://resolve"):
            self.assert_rejected(route + "?domain=NameBot&start=x")

    def test_rejects_invalid_usernames_short_names_and_path_tricks(self):
        for username in ("", "@NameBot", "12345", "_NameBot", "NameBot_", "na-me", "名NameBot",
                         "Name%42ot", "A" * 33):
            self.assert_rejected(
                f"https://t.me/{username}?start=x", f"tg://resolve?domain={username}&start=x"
            )
        for name in ("", ".", "..", "My-app", "app/extra", "app/", "%2e%2e", "a%2fb", "应用名"):
            self.assert_rejected(
                f"https://t.me/NameBot/{name}?startapp=x",
                f"tg://resolve?domain=NameBot&appname={name}&startapp=x",
            )

    def test_rejects_injection_before_any_decoding_or_url_cleanup(self):
        for value in ("x=", "x+y", "x/y", "x.y", "x%0a", "x%26start%3Dy", "x#",
                      "x#fragment", "x?y", "x y", "x;id", "x\x00", "x\x7f", "x\u200b", "Ａ"):
            self.assert_rejected(
                f"https://t.me/NameBot?start={value}", f"https://t.me/NameBot?startapp={value}"
            )
        self.assert_rejected(
            " https://t.me/NameBot?start=x", "\x00https://t.me/NameBot?start=x",
            "https://t.\nme/NameBot?start=x", "https://t.me/Name\tBot?start=x",
            "https://t.me/NameBot?start=x\r\n", "https://t.me/NameBot?%73tart=x",
            "tg://resolve?domain=NameBot&startapp&mode=compact#",
        )
