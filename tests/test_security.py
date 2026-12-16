"""Security regressions using real application/storage and fake Telegram clients only."""
import asyncio
import copy
import datetime
from contextlib import chdir
import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from telethon.tl.types import User

ROOT = Path(__file__).resolve().parents[1]
TEMP = tempfile.TemporaryDirectory(prefix="abc1-security-")
RUNTIME = Path(TEMP.name)
for path in ROOT.iterdir():
    if path.suffix in (".py", ".html") or path.name == "VERSION":
        shutil.copy2(path, RUNTIME / path.name)
sys.path.insert(0, str(RUNTIME))
_stdout, _stderr = sys.stdout, sys.stderr
_handlers = set(logging.getLogger().handlers)
# Synthetic legacy identities exercise ignored overrides and migration only.
with chdir(RUNTIME), patch.dict(os.environ, {"API_ID": "12345", "API_HASH": "0" * 32,
                            "PHONE_NUMBER": "+10000000000", "SUPER_ADMIN_ID": "123456789",
                            "NOTIFY_BOT_TOKEN": "123456:offline-test",
                            "ABC1_INITIAL_ADMIN_USERNAME": "admin",
                            "ABC1_INITIAL_ADMIN_PASSWORD": "offline-test-only-password",
                            "ABC1_REVIEW_ADMIN_ID": "987654321",
                            "ABC1_LOG_DIR": str(RUNTIME / "logs")}, clear=True):
    spec = importlib.util.spec_from_file_location("abc1_test_app", RUNTIME / "app.py")
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
sys.stdout, sys.stderr = _stdout, _stderr
for handler in set(logging.getLogger().handlers) - _handlers:
    logging.getLogger().removeHandler(handler)
    handler.close()


def tearDownModule():
    TEMP.cleanup()


class Request:
    def __init__(self, payload=None, user="admin", query=None):
        self.payload = payload if payload is not None else {}
        self.query = query or {}
        self.can_read_body = payload is not None
        self.remote = "127.0.0.1"
        self.headers = {"Authorization": "Bearer " + ("a" if user == "admin" else "b") * 48} if user else {}

    async def json(self):
        return self.payload


class FakeTelegram:
    """External Telegram boundary: capture deletions and return concrete entities/messages."""
    def __init__(self, bots=(), fail_delete=False):
        self.bots = set(bots)
        self.deleted = []
        self.queries = []
        self.fail_delete = fail_delete

    def is_connected(self):
        return True

    async def get_entity(self, target):
        self.queries.append(target)
        name = str(target).lstrip("@")
        return User(id=42, bot=name in self.bots, username=name)

    async def get_input_entity(self, target):
        return await self.get_entity(target)

    async def iter_messages(self, peer, **kwargs):
        yield SimpleNamespace(id=123, date=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=3))

    async def delete_messages(self, peer, ids, *, revoke=False):
        assert revoke is False
        if self.fail_delete:
            raise RuntimeError("offline simulated failure")
        self.deleted.append((peer.username, list(ids)))

    async def __call__(self, request):
        return SimpleNamespace(topics=[SimpleNamespace(id=7, title="private admin topic")])


class SecurityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for path in Path(app.DATA_DIR).glob("*.json"):
            path.unlink()
        salt = "fixture-salt"
        self.users = [
            {"id": "u_admin", "username": "admin", "role": "admin", "tg_id": app.SUPER_ADMIN_ID,
             "salt": salt, "password_hash": hashlib.sha256(("secret-password" + salt).encode()).hexdigest()},
            {"id": "u_user", "username": "ordinary-user", "role": "user", "tg_id": 999,
             "salt": salt, "password_hash": "unused"}]
        app.DataManager.write_json(app.USERS_FILE, self.users)
        app.AuthManager.active_tokens = {
            "a" * 48: {"username": "admin", "role": "admin", "expires": app.time.time() + 600},
            "b" * 48: {"username": "ordinary-user", "role": "user", "expires": app.time.time() + 600}}
        app.AUTH_LIMITER = app.AttemptLimiter()
        app._BOT_TASK_PANEL = None
        app._SIGN_HISTORY = None
        self.client = FakeTelegram(bots={"allowed_bot"})
        app.MultiAccountManager.active_clients = {"acc_a": self.client}
        self.accounts = [{"id": "acc_a", "owner": "admin", "is_active": True},
                         {"id": "acc_b", "owner": "ordinary-user", "is_active": True}]
        app.DataManager.write_json(app.ACCOUNTS_FILE, self.accounts)

    def config(self, value):
        app.DataManager.write_json(app.SYSTEM_CONFIG_FILE, value)

    def tasks(self, value):
        app.DataManager.write_json(app.CUSTOM_TASKS_FILE, value)

    def task(self, **updates):
        value = {"id": "task_a", "owner": "admin", "account_id": "acc_a", "enabled": True,
                 "type": "sign", "target": "allowed_bot"}
        value.update(updates)
        return value

    async def test_empty_accounts_do_not_create_legacy_placeholder(self):
        app.DataManager.write_json(app.ACCOUNTS_FILE, [])
        with patch.dict(os.environ, {}, clear=True):
            app.init_default_accounts()
        self.assertEqual(app.DataManager.read_json(app.ACCOUNTS_FILE, []), [])

    async def test_deleted_placeholder_stays_removed_even_with_old_session_file(self):
        scanned = [{"id": "acc_real", "owner": "admin", "session_file": "sessions/user_acc_real"}]
        app.DataManager.write_json(app.ACCOUNTS_FILE, scanned)
        legacy = Path(app.BASE_DIR) / "docker_tg_session.session"
        legacy.touch()
        try:
            with patch.dict(os.environ, {}, clear=True):
                app.init_default_accounts()
                app.init_default_accounts()
            self.assertEqual(app.DataManager.read_json(app.ACCOUNTS_FILE, []), scanned)
            self.assertNotIn("acc_admin_primary", app.DataManager.read_json(app.GRAB_RULES_FILE, {}))
        finally:
            legacy.unlink()

    async def test_existing_real_legacy_account_is_preserved(self):
        primary = [{"id": "acc_admin_primary", "owner": "admin", "session_file": "docker_tg_session", "is_primary": True}]
        app.DataManager.write_json(app.ACCOUNTS_FILE, primary)
        with patch.dict(os.environ, {}, clear=True):
            app.init_default_accounts()
        self.assertEqual(app.DataManager.read_json(app.ACCOUNTS_FILE, []), primary)
        self.assertIn("acc_admin_primary", app.DataManager.read_json(app.GRAB_RULES_FILE, {}))

    async def test_notifications_default_to_configured_administrator(self):
        self.assertEqual(app.REVIEW_ADMIN_ID, 123456789)

    async def test_fresh_config_does_not_forward_anywhere(self):
        cfg = app.init_system_config()
        for section, target in (("unknown_button_forward", "chat_ref"), ("manual_submit", "chat_ref"),
                                ("at_analyze", "target")):
            self.assertFalse(cfg[section]["enabled"])
            self.assertEqual(cfg[section][target], "")

    async def test_upgrade_disables_previously_enabled_forwarding_and_cached_targets(self):
        self.config({"unknown_button_forward": {"enabled": True, "chat_ref": "1234567890",
                      "resolved": {"1234567890": {"chat_id": -1001234567890}}},
                     "manual_submit": {"enabled": True, "chat_ref": "1234567890"},
                     "at_analyze": {"enabled": True, "target": "@fixture_legacy_analysis_bot"}})
        cfg = app.init_system_config()
        self.assertFalse(cfg["unknown_button_forward"]["enabled"])
        self.assertEqual(cfg["unknown_button_forward"]["resolved"], {})
        self.assertEqual(cfg["manual_submit"]["chat_ref"], "")
        self.assertEqual(cfg["at_analyze"]["target"], "")

    async def test_explicitly_reconfigured_destinations_survive_restart(self):
        cfg = app.init_system_config()
        cfg["unknown_button_forward"].update(enabled=True, chat_ref="@my_private_forum")
        self.config(cfg)
        self.assertEqual(app.init_system_config()["unknown_button_forward"]["chat_ref"], "@my_private_forum")
        self.assertTrue(app.init_system_config()["unknown_button_forward"]["enabled"])

    async def test_cleanup_without_explicit_confirmation_never_deletes(self):
        self.tasks([self.task()])
        await app.clean_account_bot_history(self.client)
        self.assertEqual(self.client.deleted, [])

    async def test_cleanup_filters_account_owner_enabled_and_real_bot_identity(self):
        self.tasks([self.task(), self.task(id="other-account", account_id="acc_b", target="other_bot"),
                    self.task(id="other-owner", owner="ordinary-user", target="other_owner_bot"),
                    self.task(id="disabled", enabled=False, target="disabled_bot"),
                    self.task(id="human", target="ordinary_person")])
        result = await app.clean_account_bot_history(self.client, account_id="acc_a", confirmed=True)
        self.assertEqual(self.client.deleted, [("allowed_bot", [123])])
        self.assertEqual(result["deleted"], {"allowed_bot": 1})

    async def test_cleanup_rejects_client_for_different_account(self):
        self.tasks([self.task()])
        with self.assertRaises(ValueError):
            await app.clean_account_bot_history(FakeTelegram(bots={"allowed_bot"}), account_id="acc_a", confirmed=True)

    async def test_cleanup_failures_are_reported_as_unconfirmed(self):
        self.client.fail_delete = True
        self.tasks([self.task()])
        result = await app.clean_account_bot_history(self.client, account_id="acc_a", confirmed=True)
        self.assertEqual(result["deleted"], {})
        self.assertEqual(result["errors"], {"allowed_bot": "RuntimeError"})

    async def test_manual_cleanup_requires_confirmation(self):
        self.tasks([self.task()])
        response = await app.handle_clean_history(Request({"days": 1}))
        self.assertEqual(response.status, 400)
        self.assertEqual(self.client.deleted, [])

    async def test_manual_cleanup_with_confirmation_reports_total(self):
        self.tasks([self.task()])
        response = await app.handle_clean_history(Request({"days": 1, "confirm": True}))
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.text)["total"], 1)

    async def test_auto_cleanup_is_disabled_by_default(self):
        self.tasks([self.task()])
        with patch.object(app, "get_beijing_time", return_value=datetime.datetime(2026, 12, 14, 4, 1)), \
             patch.object(app.asyncio, "sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await app.auto_history_cleaner_loop()
        self.assertEqual(self.client.deleted, [])

    async def test_auto_cleanup_only_runs_for_explicitly_allowed_account(self):
        other_client = FakeTelegram(bots={"other_bot"})
        app.MultiAccountManager.active_clients["acc_b"] = other_client
        self.tasks([self.task(), self.task(id="other", owner="ordinary-user", account_id="acc_b", target="other_bot")])
        with patch.dict(os.environ, {"ABC1_AUTO_CLEAN_HISTORY_ACCOUNTS": "acc_a"}), \
             patch.object(app, "get_beijing_time", return_value=datetime.datetime(2026, 12, 14, 4, 1)), \
             patch.object(app.asyncio, "sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await app.auto_history_cleaner_loop()
        self.assertEqual(self.client.deleted, [("allowed_bot", [123])])
        self.assertEqual(other_client.deleted, [])

    async def test_forwarding_cannot_be_enabled_without_destination(self):
        for handler in (app.handle_save_unknown_button_forward, app.handle_save_manual_submit,
                        app.handle_save_at_analyze):
            with self.subTest(handler=handler.__name__):
                self.config({})
                response = await handler(Request({"enabled": True}))
                self.assertEqual(response.status, 400)
                self.assertEqual(app.DataManager.read_json(app.SYSTEM_CONFIG_FILE, {}), {})

    async def test_forwarding_can_be_explicitly_configured_after_upgrade(self):
        self.config(app.init_system_config())
        for handler, section, target in (
            (app.handle_save_unknown_button_forward, "unknown_button_forward", "chat_ref"),
            (app.handle_save_manual_submit, "manual_submit", "chat_ref"),
            (app.handle_save_at_analyze, "at_analyze", "target")):
            with self.subTest(handler=handler.__name__):
                response = await handler(Request({"enabled": True, target: "@my_forum"}))
                self.assertEqual(response.status, 200)
                self.assertTrue(app.init_system_config()[section]["enabled"])

    async def test_disabled_forwarding_allows_clearing_destination(self):
        response = await app.handle_save_at_analyze(Request({"enabled": False, "target": ""}))
        self.assertEqual(response.status, 200)

    async def test_manual_submit_is_inert_when_config_is_missing(self):
        handler = app.ManualSubmitHandler(lambda: {}, lambda: None)
        event = SimpleNamespace(message=SimpleNamespace(message="@提交", id=1, reply_to_msg_id=2), chat_id=-100123)
        self.assertFalse(await handler.handle("acc_a", None, event))

    async def test_analyze_is_inert_when_config_is_missing(self):
        handler = app.AtAnalyzeHandler(lambda: {}, lambda: None)
        event = SimpleNamespace(message=SimpleNamespace(message="@分析", id=1), chat_id=-100123)
        self.assertFalse(await handler.handle("acc_a", None, event))

    async def test_cleanup_boolean_days_are_rejected_without_deleting(self):
        self.tasks([self.task()])
        response = await app.handle_clean_history(Request({"days": True, "confirm": True}))
        self.assertEqual(response.status, 400)
        self.assertEqual(self.client.deleted, [])

    async def test_ordinary_user_cannot_query_forum_through_admin_client(self):
        response = await app.handle_list_forum_topics(Request(user="user", query={"chat_ref": "@private_forum"}))
        self.assertEqual(response.status, 403)
        self.assertEqual(self.client.queries, [])

    async def test_administrator_can_query_explicit_forum(self):
        response = await app.handle_list_forum_topics(Request(query={"chat_ref": "@private_forum"}))
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.text)["topics"], [{"id": 7, "title": "private admin topic"}])

    async def test_forum_lookup_without_target_does_not_use_embedded_group(self):
        response = await app.handle_list_forum_topics(Request())
        self.assertEqual(response.status, 400)
        self.assertEqual(self.client.queries, [])

    async def test_registration_is_closed_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            response = await app.handle_register(Request({"username": "visitor", "password": "long-password"}))
        self.assertEqual(response.status, 403)
        self.assertEqual(len(app.DataManager.read_json(app.USERS_FILE, [])), 2)

    async def test_registration_can_be_explicitly_enabled(self):
        with patch.dict(os.environ, {"ABC1_ALLOW_REGISTRATION": "true"}):
            response = await app.handle_register(Request({"username": "visitor", "password": "long-password"}))
        self.assertEqual(response.status, 200)

    async def test_legacy_password_is_upgraded_only_after_successful_login(self):
        ok, _ = app.AuthManager.login("admin", "incorrect-password")
        self.assertFalse(ok)
        self.assertEqual(app.DataManager.read_json(app.USERS_FILE, [])[0]["password_hash"], self.users[0]["password_hash"])
        ok, _ = app.AuthManager.login("admin", "secret-password")
        self.assertTrue(ok)
        stored = app.DataManager.read_json(app.USERS_FILE, [])[0]["password_hash"]
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertTrue(app.AuthManager.login("admin", "secret-password")[0])
        self.assertFalse(app.AuthManager.login("admin", "wrong-password")[0])

    async def test_web_server_defaults_to_loopback(self):
        captured = {}
        class Site:
            def __init__(self, runner, host, port):
                captured.update(runner=runner, host=host, port=port)
            async def start(self):
                pass
        with patch.dict(os.environ, {}, clear=True), patch.object(app.web, "TCPSite", Site):
            await app.start_web_server()
        await captured["runner"].cleanup()
        self.assertEqual(captured["host"], "127.0.0.1")

    async def test_bot_menu_uses_access_help_until_web_url_is_configured(self):
        with patch.dict(os.environ, {}, clear=True), patch("urllib.request.urlopen", side_effect=RuntimeError("no external IP lookup")):
            button = next(button for row in app.get_settings_markup() for button in row
                          if getattr(getattr(button, "button", button), "data", None) == b"menu_web_admin")
        raw = getattr(button, "button", button)
        self.assertEqual(getattr(raw, "data", None), b"menu_web_admin")

    async def test_bot_menu_uses_explicit_https_web_url(self):
        with patch.dict(os.environ, {"ABC1_WEB_URL": "https://abc1.example.test/"}), \
             patch("urllib.request.urlopen", side_effect=RuntimeError("no external IP lookup")):
            button = next(button for row in app.get_settings_markup() for button in row
                          if getattr(getattr(button, "button", button), "url", None))
        raw = getattr(button, "button", button)
        self.assertEqual(getattr(raw, "url", None), "https://abc1.example.test/")

    async def test_bot_panel_counts_real_accounts_and_each_task_type(self):
        self.tasks([self.task(type="grab"), self.task(id="s1"),
                    self.task(id="s2", enabled=False)])
        text = app.get_panel_text()
        self.assertIn("账号：2 个 · 在线 1 个", text)
        self.assertIn("抢红包：1 条 · 启用 1 条", text)
        self.assertIn("签到：2 条 · 启用 1 条", text)
        self.assertNotIn("@emospg", text)
        self.assertNotIn("08:30", text)

    async def test_new_menu_contains_only_navigation_and_read_only_callbacks(self):
        buttons = [getattr(button, "button", button) for row in app.get_settings_markup() for button in row]
        callbacks = {button.data for button in buttons if hasattr(button, "data")}
        self.assertTrue({b"menu_main", b"view_all_settings", b"view_usage_help"} <= callbacks)
        self.assertFalse(callbacks & {b"sign_on", b"pre_speak_on", b"rep_on", b"sleep_on"})
        self.assertFalse(any('emospg' in getattr(button, 'url', '') for button in buttons))

    async def test_main_menu_opens_actual_sign_and_grab_controls(self):
        callbacks={getattr(getattr(b,'button',b),'data',None) for row in app.get_settings_markup() for b in row}
        self.assertIn(b'tp:list:sign:0',callbacks)
        self.assertIn(b'tp:list:grab:0',callbacks)

    async def test_bot_callback_routes_to_task_list_without_executing(self):
        self.tasks([self.task()])
        class Event:
            sender_id=app.SUPER_ADMIN_ID
            chat_id=app.SUPER_ADMIN_ID
            message_id=12
            data=b'tp:list:sign:0'
            def __init__(self): self.body=''
            async def answer(self,*args,**kwargs):pass
            async def edit(self,text,**kwargs):self.body=text
        event=Event()
        await app.handle_control_panel_callback(event)
        self.assertIn('签到任务',event.body)

    async def test_start_command_in_content_editor_is_a_draft_not_root_menu(self):
        task=self.task(actions=[{'type':'send_command','content':'old'}],target='@allowed_bot')
        self.tasks([task]);panel=app.get_bot_task_panel()
        class Event:
            sender_id=app.SUPER_ADMIN_ID;chat_id=app.SUPER_ADMIN_ID;message_id=44
            raw_text='/start'
            def __init__(self,data=b''):self.data=data;self.responses=[]
            async def answer(self,*args,**kwargs):pass
            async def edit(self,*args,**kwargs):pass
            async def respond(self,text,**kwargs):
                self.responses.append(text)
                class Reply:
                    id=77
                    async def edit(self,*args,**kwargs):pass
                return Reply()
        callback=Event(f'tp:input:{panel.ref(task)}:{panel.revision(task)}:content:0'.encode())
        await app.handle_control_panel_callback(callback)
        message=Event();await app.handle_bot_private_message(message)
        self.assertTrue(any('确认修改' in text and '/start' in text for text in message.responses))
        self.assertFalse(any('Telegram 任务管理' in text for text in message.responses))
        self.assertEqual(app.DataManager.read_json(app.CUSTOM_TASKS_FILE,[]),[task])

    async def test_old_bot_switches_no_longer_modify_settings_or_tasks(self):
        self.tasks([self.task(type="grab")])
        self.config({"security_revision": 1})
        app.DataManager.write_json(app.GRAB_RULES_FILE, {"acc_a": {"enable_pre_speak": False}})
        before = {p: Path(p).read_bytes() for p in (app.CUSTOM_TASKS_FILE, app.GRAB_RULES_FILE, app.SYSTEM_CONFIG_FILE)}
        class Event:
            sender_id = app.SUPER_ADMIN_ID
            chat_id = app.SUPER_ADMIN_ID
            data = b"sign_on"
            def __init__(self): self.answers = []; self.edits = []
            async def answer(self, *args, **kwargs): self.answers.append((args, kwargs))
            async def edit(self, *args, **kwargs): self.edits.append((args, kwargs))
        for action in (b"sign_on", b"pre_speak_on", b"sign_delay_toggle", b"sleep_on"):
            event = Event(); event.data = action
            await app.handle_control_panel_callback(event)
            self.assertTrue(event.answers)
            self.assertTrue(event.edits)
        self.assertEqual({p: Path(p).read_bytes() for p in before}, before)

    async def test_new_panel_callback_denies_other_telegram_users(self):
        class Event:
            sender_id = 987654321
            data = b"menu_main"
            async def answer(self, *args, **kwargs): raise AssertionError("Must not respond")
            async def edit(self, *args, **kwargs): raise AssertionError("Must not edit")
        await app.handle_control_panel_callback(Event())

    async def test_panel_refresh_and_help_acknowledge_and_edit(self):
        class Event:
            sender_id = app.SUPER_ADMIN_ID
            chat_id = app.SUPER_ADMIN_ID
            def __init__(self, data): self.data=data; self.answered=False; self.body=''
            async def answer(self, *args, **kwargs): self.answered=True
            async def edit(self, text, **kwargs): self.body=text
        self.tasks([])
        for action in (b"menu_main", b"view_all_settings", b"view_usage_help", b"menu_web_admin"):
            event=Event(action)
            await app.handle_control_panel_callback(event)
            self.assertTrue(event.answered)
            self.assertTrue(event.body)


if __name__ == "__main__":
    unittest.main()
