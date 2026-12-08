import base64
import contextlib
import io
import json
import os
import stat
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from grokwire.errors import ConfigError, GrokError, SourceError
from grokwire.xpost.client import auth_mode, make_poster, post_tweet_oauth2
from grokwire.xpost.oauth2 import (
    TOKEN_URL,
    OAuth2TokenStore,
    OAuth2Tokens,
    import_tokens,
    load_tokens,
)

TWEET_URL = "https://api.x.com/2/tweets"
NOW = 1_800_000_000

X_ENV = (
    "X_OAUTH2_TOKEN_FILE",
    "X_CLIENT_ID",
    "X_CLIENT_SECRET",
    "X_API_KEY",
    "X_API_SECRET",
    "X_ACCESS_TOKEN",
    "X_ACCESS_SECRET",
)


def tokens_dict(**overrides) -> dict:
    raw = {
        "token_type": "bearer",
        "access_token": "access-old",
        "refresh_token": "refresh-old",
        "expires_in": 7200,
        "scope": "tweet.read tweet.write users.read offline.access",
        "obtained_at": NOW,
        "user": {"id": "42", "username": "GrokWire"},
    }
    raw.update(overrides)
    return raw


class FakeTransport:
    """Records requests and replies from a queue. Never touches the network."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
        if not self.replies:
            raise AssertionError("unexpected request")
        status, payload = self.replies.pop(0)
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload).encode("utf-8")
        return status, payload


class EnvIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cwd = os.getcwd()
        os.chdir(self.dir)
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for name in X_ENV:
            os.environ.pop(name, None)
        self.token_path = self.dir / "tokens" / "x_tokens.json"

    def tearDown(self):
        self.env.stop()
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def write_tokens(self, **overrides) -> Path:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(json.dumps(tokens_dict(**overrides)), encoding="utf-8")
        os.chmod(self.token_path, 0o600)
        return self.token_path

    def store(self, transport, now=NOW + 60) -> OAuth2TokenStore:
        return OAuth2TokenStore(
            self.token_path,
            client_id="client-id",
            client_secret="client-secret",
            transport=transport,
            clock=lambda: now,
        )


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class TokenFile(EnvIsolation):
    def test_default_path_and_override(self):
        from grokwire.xpost.oauth2 import DEFAULT_TOKEN_FILE, token_file_from_env

        self.assertEqual(token_file_from_env(), DEFAULT_TOKEN_FILE)
        self.assertEqual(DEFAULT_TOKEN_FILE, Path(".grokwire") / "x_tokens.json")
        os.environ["X_OAUTH2_TOKEN_FILE"] = str(self.token_path)
        self.assertEqual(token_file_from_env(), self.token_path)

    def test_parses_helper_format(self):
        tokens = load_tokens(self.write_tokens())
        self.assertEqual(tokens.access_token, "access-old")
        self.assertEqual(tokens.refresh_token, "refresh-old")
        self.assertEqual(tokens.username, "GrokWire")
        self.assertEqual(tokens.expires_at(), NOW + 7200)
        self.assertEqual(tokens.extra, {"token_type": "bearer"})

    def test_missing_and_bad_files_are_config_errors(self):
        with self.assertRaises(ConfigError):
            load_tokens(self.token_path)
        self.token_path.parent.mkdir(parents=True)
        self.token_path.write_text("not json", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_tokens(self.token_path)
        self.token_path.write_text(json.dumps({"refresh_token": "x"}), encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_tokens(self.token_path)

    def test_near_expiry(self):
        tokens = OAuth2Tokens.from_dict(tokens_dict(), "test")
        self.assertFalse(tokens.needs_refresh(NOW + 7000))
        self.assertTrue(tokens.needs_refresh(NOW + 7200 - 120))
        self.assertTrue(tokens.needs_refresh(NOW + 9000))
        unknown = OAuth2Tokens.from_dict({"access_token": "a"}, "test")
        self.assertFalse(unknown.needs_refresh(NOW + 10**9))


class Refresh(EnvIsolation):
    def test_refresh_request_and_atomic_rotation(self):
        self.write_tokens()
        transport = FakeTransport(
            [(200, {"token_type": "bearer", "access_token": "access-new", "refresh_token": "refresh-new", "expires_in": 7200})]
        )
        store = self.store(transport, now=NOW + 7300)
        token = store.access_token()
        self.assertEqual(token, "access-new")
        call = transport.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], TOKEN_URL)
        self.assertEqual(call["headers"]["Content-Type"], "application/x-www-form-urlencoded")
        expected = "Basic " + base64.b64encode(b"client-id:client-secret").decode("ascii")
        self.assertEqual(call["headers"]["Authorization"], expected)
        form = urllib.parse.parse_qs(call["body"].decode("utf-8"))
        self.assertEqual(form["grant_type"], ["refresh_token"])
        self.assertEqual(form["refresh_token"], ["refresh-old"])

        saved = json.loads(self.token_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["access_token"], "access-new")
        self.assertEqual(saved["refresh_token"], "refresh-new")
        self.assertEqual(saved["obtained_at"], NOW + 7300)
        self.assertEqual(saved["user"], {"id": "42", "username": "GrokWire"})
        self.assertEqual(saved["token_type"], "bearer")
        self.assertEqual(mode_of(self.token_path), 0o600)
        leftovers = [p.name for p in self.token_path.parent.iterdir() if p.name != self.token_path.name]
        self.assertEqual(leftovers, [])

    def test_valid_token_is_not_refreshed(self):
        self.write_tokens()
        transport = FakeTransport([])
        self.assertEqual(self.store(transport, now=NOW + 100).access_token(), "access-old")
        self.assertEqual(transport.calls, [])

    def test_refresh_without_new_refresh_token_keeps_old_one(self):
        self.write_tokens()
        transport = FakeTransport([(200, {"access_token": "access-new", "expires_in": 7200})])
        refreshed = self.store(transport).force_refresh()
        self.assertEqual(refreshed, "access-new")
        self.assertEqual(json.loads(self.token_path.read_text())["refresh_token"], "refresh-old")

    def test_refresh_failure_keeps_file_and_hides_secrets(self):
        self.write_tokens()
        before = self.token_path.read_text()
        transport = FakeTransport([(400, {"error": "invalid_request", "echo": "refresh-old"})])
        with self.assertRaises(ConfigError) as caught:
            self.store(transport).force_refresh()
        self.assertIn("400", str(caught.exception))
        self.assertNotIn("refresh-old", str(caught.exception))
        self.assertEqual(self.token_path.read_text(), before)

    def test_refresh_needs_client_credentials_and_refresh_token(self):
        self.write_tokens()
        store = OAuth2TokenStore(self.token_path, transport=FakeTransport([]), clock=lambda: NOW)
        with self.assertRaises(ConfigError) as caught:
            store.force_refresh()
        self.assertIn("X_CLIENT_ID", str(caught.exception))
        self.write_tokens(refresh_token="")
        with self.assertRaises(ConfigError) as caught:
            self.store(FakeTransport([])).force_refresh()
        self.assertIn("offline.access", str(caught.exception))


class Posting(EnvIsolation):
    def test_posts_with_bearer_token(self):
        self.write_tokens()
        transport = FakeTransport([(201, {"data": {"id": "111", "text": "hi"}})])
        tweet_id = post_tweet_oauth2("hi", self.store(transport), transport=transport)
        self.assertEqual(tweet_id, "111")
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["url"], TWEET_URL)
        self.assertEqual(call["headers"]["Authorization"], "Bearer access-old")
        self.assertEqual(json.loads(call["body"]), {"text": "hi"})

    def test_expired_token_is_refreshed_before_posting(self):
        self.write_tokens()
        transport = FakeTransport(
            [
                (200, {"access_token": "access-new", "refresh_token": "refresh-new", "expires_in": 7200}),
                (201, {"data": {"id": "222"}}),
            ]
        )
        store = self.store(transport, now=NOW + 7190)
        self.assertEqual(post_tweet_oauth2("hi", store, transport=transport), "222")
        self.assertEqual([c["url"] for c in transport.calls], [TOKEN_URL, TWEET_URL])
        self.assertEqual(transport.calls[1]["headers"]["Authorization"], "Bearer access-new")

    def test_401_refreshes_once_and_retries(self):
        self.write_tokens()
        transport = FakeTransport(
            [
                (401, {"title": "Unauthorized"}),
                (200, {"access_token": "access-new", "refresh_token": "refresh-new", "expires_in": 7200}),
                (201, {"data": {"id": "333"}}),
            ]
        )
        store = self.store(transport, now=NOW + 10)
        self.assertEqual(post_tweet_oauth2("hi", store, transport=transport), "333")
        self.assertEqual([c["url"] for c in transport.calls], [TWEET_URL, TOKEN_URL, TWEET_URL])
        self.assertEqual(transport.calls[2]["headers"]["Authorization"], "Bearer access-new")
        self.assertEqual(json.loads(self.token_path.read_text())["refresh_token"], "refresh-new")

    def test_second_401_is_not_retried_again(self):
        self.write_tokens()
        transport = FakeTransport(
            [
                (401, {"title": "Unauthorized"}),
                (200, {"access_token": "access-new", "refresh_token": "refresh-new", "expires_in": 7200}),
                (401, {"title": "Unauthorized"}),
            ]
        )
        with self.assertRaises(GrokError):
            post_tweet_oauth2("hi", self.store(transport), transport=transport)
        self.assertEqual(len(transport.calls), 3)

    def test_other_errors_are_not_retried(self):
        self.write_tokens()
        transport = FakeTransport([(403, {"detail": "forbidden"})])
        with self.assertRaises(GrokError):
            post_tweet_oauth2("hi", self.store(transport), transport=transport)
        self.assertEqual(len(transport.calls), 1)


class AuthSelection(EnvIsolation):
    def _set_oauth1(self):
        for name in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"):
            os.environ[name] = "k"

    def test_none_then_oauth1_then_oauth2(self):
        self.assertEqual(auth_mode(), "none")
        self._set_oauth1()
        self.assertEqual(auth_mode(), "oauth1")
        os.environ["X_OAUTH2_TOKEN_FILE"] = str(self.token_path)
        self.assertEqual(auth_mode(), "oauth2")

    def test_default_token_file_selects_oauth2(self):
        self._set_oauth1()
        default = Path(".grokwire") / "x_tokens.json"
        default.parent.mkdir()
        default.write_text(json.dumps(tokens_dict()), encoding="utf-8")
        self.assertEqual(auth_mode(), "oauth2")

    def test_make_poster_uses_oauth2_bearer(self):
        self.write_tokens(obtained_at=int(time.time()))
        os.environ["X_OAUTH2_TOKEN_FILE"] = str(self.token_path)
        self._set_oauth1()
        transport = FakeTransport([(201, {"data": {"id": "444"}})])
        poster = make_poster(transport=transport)
        self.assertEqual(poster("hello"), "444")
        self.assertEqual(transport.calls[0]["headers"]["Authorization"], "Bearer access-old")

    def test_make_poster_falls_back_to_oauth1(self):
        self._set_oauth1()
        transport = FakeTransport([(201, {"data": {"id": "555"}})])
        poster = make_poster(transport=transport)
        self.assertEqual(poster("hello"), "555")
        self.assertTrue(transport.calls[0]["headers"]["Authorization"].startswith("OAuth "))

    def test_make_poster_oauth2_missing_file_fails_early(self):
        os.environ["X_OAUTH2_TOKEN_FILE"] = str(self.token_path)
        self._set_oauth1()
        with self.assertRaises(ConfigError):
            make_poster(transport=FakeTransport([]))


class AuthCommands(EnvIsolation):
    def run_cli(self, *argv) -> tuple[int, str, str]:
        from grokwire.cli import main

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with mock.patch("grokwire.cli.load_dotenv", lambda *a, **k: None):
                code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_import_copies_with_mode_600_then_status(self):
        source = self.dir / "login" / "tokens.json"
        source.parent.mkdir()
        source.write_text(json.dumps(tokens_dict(obtained_at=int(time.time()))), encoding="utf-8")
        os.chmod(source, 0o644)
        os.environ["X_OAUTH2_TOKEN_FILE"] = str(self.token_path)
        os.environ["X_CLIENT_ID"] = "client-id-value"
        os.environ["X_CLIENT_SECRET"] = "client-secret-value"
        code, out, _ = self.run_cli("auth", "import", str(source))
        self.assertEqual(code, 0)
        self.assertIn("Imported", out)
        self.assertIn("@GrokWire", out)
        self.assertEqual(mode_of(self.token_path), 0o600)
        self.assertEqual(json.loads(self.token_path.read_text())["access_token"], "access-old")

        code, out, _ = self.run_cli("auth", "status")
        self.assertEqual(code, 0)
        self.assertIn("OAuth 2.0", out)
        self.assertIn("@GrokWire", out)
        self.assertIn("valid", out)
        for secret in ("access-old", "refresh-old", "client-id-value", "client-secret-value"):
            self.assertNotIn(secret, out)

    def test_status_oauth1_and_none(self):
        code, out, _ = self.run_cli("auth", "status")
        self.assertEqual(code, 1)
        self.assertIn("none configured", out)
        for name in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"):
            os.environ[name] = "oauth1-secret"
        code, out, _ = self.run_cli("auth", "status")
        self.assertEqual(code, 0)
        self.assertIn("OAuth 1.0a", out)
        self.assertNotIn("oauth1-secret", out)

    def test_status_oauth2_missing_file(self):
        os.environ["X_OAUTH2_TOKEN_FILE"] = str(self.token_path)
        code, out, _ = self.run_cli("auth", "status")
        self.assertEqual(code, 1)
        self.assertIn("OAuth 2.0", out)
        self.assertIn("not found", out)

    def test_import_rejects_bad_file(self):
        source = self.dir / "bad.json"
        source.write_text("{}", encoding="utf-8")
        os.environ["X_OAUTH2_TOKEN_FILE"] = str(self.token_path)
        code, _, err = self.run_cli("auth", "import", str(source))
        self.assertEqual(code, 2)
        self.assertIn("access_token", err)
        self.assertFalse(self.token_path.exists())

    def test_import_same_file_only_fixes_mode(self):
        self.write_tokens()
        os.chmod(self.token_path, 0o644)
        import_tokens(self.token_path, self.token_path)
        self.assertEqual(mode_of(self.token_path), 0o600)


class NetworkErrors(EnvIsolation):
    def test_refresh_network_error_is_a_config_error(self):
        self.write_tokens()

        def boom(*args):
            raise SourceError("connection refused")

        with self.assertRaises(ConfigError) as caught:
            self.store(boom).force_refresh()
        self.assertIn("could not reach X", str(caught.exception))
        self.assertEqual(json.loads(self.token_path.read_text())["refresh_token"], "refresh-old")


if __name__ == "__main__":
    unittest.main()
