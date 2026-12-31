#!/usr/bin/env python3
"""Run the built bb against a stand-in for Bitbucket on this machine.

usage: tests/e2e.py [-k TEXT] [unittest options]

Needs ./bb (`blood build bb.main -o ./bb`). Nothing leaves the machine and no real login is
touched: each test has its own home folder, git configuration and, on macOS, keychain.
"""
import base64
import concurrent.futures
import hashlib
import http.server
import json
import os
import pathlib
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from urllib.parse import parse_qs, urlsplit

ROOT = pathlib.Path(__file__).resolve().parent.parent
WINDOWS = sys.platform == "win32"
BB = ROOT / ("bb.exe" if WINDOWS else "bb")
TOKEN = 'ATATT3x"Ff\\GF0_secret=1A2B'
EMAIL = "ana@example.com"
UP, DOWN = "\x1b[A", "\x1b[B"
GATEWAY = "/jira/ex/jira/11111111-2222-3333-4444-555555555555"


def known(file, before=""):
    for line in (ROOT / "tests" / file).read_text(encoding="utf-8").splitlines():
        if line[0] != "#":
            methods, path = line.rsplit(" ", 1)
            shape = re.sub(r"\{name\}", ".+", path).replace("{path}", ".*").replace("{", "(?P<_").replace("}", ">[^/]+)")
            yield methods.split(), re.compile(f"^{before}{shape}/?$")


KNOWN = [*known("bitbucket_paths.txt"), *known("jira_paths.txt", "/jira"), *known("jira_paths.txt", GATEWAY), *known("jira_software_paths.txt", "/jira"), *known("jira_software_paths.txt", GATEWAY), (["GET"], re.compile("^/jira/_edge/tenant_info$")),
         (["POST"], re.compile("^/site/oauth2/access_token$"))]
APP = {"key": "appkey", "secret": "appsecret"}


class Bitbucket(http.server.BaseHTTPRequestHandler):
    """Stands in for Bitbucket and, under /jira, for a Jira site and Atlassian's gateway.

    Answers from `server.answers`, and refuses anything the real APIs don't have.
    """

    def handle_any(self):
        url = urlsplit(self.path)
        path = url.path.removeprefix("/2.0")
        if path.startswith("/github/"):
            # Not the API: releases are public, and no credential may go there.
            self.server.seen.append({"method": self.command, "path": path, "auth": self.headers.get("Authorization")})
            answer = self.server.answers.get((self.command, path), (404, None))
            return self.reply(*answer)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append({
            "method": self.command, "path": path, "query": parse_qs(url.query, keep_blank_values=True),
            "auth": self.headers.get("Authorization"), "headers": dict(self.headers), "body": body.decode(),
        })
        if path == "/jira/_edge/tenant_info" and self.headers.get("Authorization") is None:
            return self.reply(200, self.server.answers.get(("GET", path), {"cloudId": GATEWAY.rsplit("/", 1)[1]})) if self.server.site else self.reply(404, None)
        basic = "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
        app = "Basic " + base64.b64encode(f"{APP['key']}:{APP['secret']}".encode()).decode()
        good = [app] if path.startswith("/site/") else [basic, f"Bearer {TOKEN}", *self.server.access]
        if self.headers.get("Authorization") not in good:
            return self.reply(401, {"type": "error", "error": {"message": "Token is invalid, expired, or not supported for this endpoint."}})
        if not any(self.command in methods and shape.match(path) for methods, shape in KNOWN):
            return self.reply(418, {"error": {"message": f"the API has no {self.command} {path}"}})
        query = self.server.seen[-1]["query"]
        if self.command == "GET" and "/pullrequests" in path and "q" in query and 0 < len(query.get("state", [])) < 4 and 'state = "' not in query["q"][0]:
            return self.reply(418, {"error": {"message": "Bitbucket ignores `state` when there is a `q`"}})
        answer = self.server.answers.get((self.command, path), self.server.answers.get((self.command, self.path.removeprefix("/2.0"))))
        if answer is None:
            return self.reply(404, {"type": "error", "error": {"message": f"No {path}"}})
        if callable(answer):
            answer = answer(self.server.seen[-1])
        self.reply(*answer) if isinstance(answer, tuple) else self.reply(200, answer)

    do_GET = do_POST = do_PUT = do_DELETE = handle_any

    def reply(self, status, body, kind="application/json; charset=utf-8", headers=()):
        data = body if isinstance(body, bytes) else b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("X-OAuth-Scopes", "read:user:bitbucket, read:repository:bitbucket")
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp(prefix="bb-e2e-"))
        # Git marks its objects read-only, which stops Windows from deleting them.
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=WINDOWS)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Bitbucket)
        self.server.seen = []
        self.server.access = []
        self.server.site = True
        self.server.answers = {("GET", "/user"): {"username": "ana", "nickname": "Ana", "display_name": "Ana Pop"}}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}/2.0"
        self.repo = self.home / "work"
        self.repo.mkdir()
        self.env = {
            **{name: os.environ[name] for name in ("SYSTEMROOT", "TEMP", "TMP", "PATHEXT", "COMSPEC") if name in os.environ},
            "HOME": str(self.home), "PATH": f"{self.spies()}{os.pathsep}{os.environ['PATH']}", "BB_API_URL": self.base,
            "BB_CONFIG_DIR": str(self.home / "config"), "GIT_CONFIG_GLOBAL": str(self.home / "gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1", "BB_KEYCHAIN": str(self.home / "test.keychain"),
        }
        if sys.platform == "darwin":
            subprocess.run(["security", "create-keychain", "-p", "", self.env["BB_KEYCHAIN"]], check=True)
            self.addCleanup(subprocess.run, ["security", "delete-keychain", self.env["BB_KEYCHAIN"]], check=False)
        if WINDOWS:
            self.addCleanup(self.forget_credentials)

    def forget_credentials(self):
        for name in (EMAIL, "ana", f"acme.atlassian.net:{EMAIL}"):
            subprocess.run(["cmdkey", f"/delete:{self.env['BB_KEYCHAIN']}bb:bitbucket.org:{name}"], capture_output=True)

    def spies(self):
        """Stand-ins that log the arguments curl, security and git get, then run the real ones."""
        folder = self.home / "spies"
        folder.mkdir()
        self.arguments = self.home / "arguments"
        self.arguments.touch()
        if WINDOWS:
            return folder
        for name in ("curl", "security", "secret-tool", "git"):
            if real := shutil.which(name):
                spy = folder / name
                spy.write_text(f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >>"{self.arguments}"\nexec "{real}" "$@"\n')
                spy.chmod(0o755)
        return folder

    def bb(self, *args, code=0, stdin="", env=None, cwd=None):
        done = subprocess.run([BB, *args], input=stdin, capture_output=True, encoding="utf-8",
                              env={**self.env, **(env or {})}, cwd=cwd or self.repo, timeout=60)
        self.assertEqual(done.returncode, code, f"bb {' '.join(args)}\n{done.stdout}\n{done.stderr}")
        return done

    def login(self, *extra):
        return self.bb("auth", "login", "--with-token", "--email", EMAIL, *extra, stdin=TOKEN + "\n")

    def git_repo(self, *remotes, branch="feature"):
        run = lambda *args: subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True)
        run("init", "-q", "-b", branch)
        for name, url in remotes:
            run("remote", "add", name, url)

    def last(self):
        return self.server.seen[-1]

    def talk(self, steps, *args, code=0, stop=False):
        """Runs bb on a terminal. Each step waits for a text, then types an answer. `stop` ends bb after the last one."""
        import pty
        terminal, inside = pty.openpty()
        own = "import fcntl, os, sys, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); os.execv(sys.argv[1], sys.argv[1:])"
        running = subprocess.Popen([sys.executable, "-c", own, BB, *args], env={**self.env, "NO_COLOR": "1"}, cwd=self.repo,
                                   stdin=inside, stdout=inside, stderr=inside, start_new_session=True)
        os.close(inside)
        self.addCleanup(running.kill)
        shown, at = b"", 0

        def read():
            try:
                return os.read(terminal, 4096)
            except OSError:
                return b""
        for text, answer in steps:
            while (found := shown.find(text.encode(), at)) < 0:
                more = read()
                self.assertTrue(more, f"bb ended before it said {text!r}:\n{shown.decode()}")
                shown += more
            at = found + len(text.encode())
            os.write(terminal, answer.encode())
        if stop:
            running.kill()
        while more := read():
            shown += more
        os.close(terminal)
        ended = running.wait(60)
        if not stop:
            self.assertEqual(ended, code, shown.decode())
        self.assertNotIn(TOKEN, shown.decode())
        return shown.decode()


class Auth(Case):
    def test_login_round_trip(self):
        self.login()
        self.assertEqual(self.bb("auth", "token").stdout, TOKEN + "\n")
        status = self.bb("auth", "status").stdout
        self.assertIn(f"✓ Logged in to bitbucket.org account {EMAIL} ", status)
        self.assertIn("  - Token scopes: 'read:user:bitbucket', 'read:repository:bitbucket'\n", status)
        self.assertNotIn(TOKEN, status)
        self.assertIn(TOKEN, self.bb("auth", "status", "--show-token").stdout)
        self.bb("auth", "logout")
        self.assertIn("no token found", self.bb("auth", "token", code=1).stderr)

    @unittest.skipUnless(sys.platform in ("darwin", "win32"), "needs the system's own store for secrets")
    def test_token_is_only_in_the_system_store(self):
        self.login()
        self.assertNotIn("secret", (self.home / "config/hosts.json").read_text(encoding="utf-8"))
        self.assertIn("(keyring)", self.bb("auth", "status").stdout)

    @unittest.skipUnless(sys.platform.startswith("linux"), "tests Linux secret-tool backend")
    def test_linux_secret_service(self):
        store = self.home / "secrets.json"
        tool = self.home / "spies/secret-tool"
        tool.write_text(
            f"#!{sys.executable}\n"
            f"import json, pathlib, sys\n"
            f"pathlib.Path({str(self.arguments)!r}).open('a').write('secret-tool ' + ' '.join(sys.argv[1:]) + '\\n')\n"
            f"store = pathlib.Path({str(store)!r})\n"
            f"if store.with_suffix('.down').exists():\n"
            f"    sys.stderr.write('Cannot autolaunch D-Bus\\n'); sys.exit(1)\n"
            f"data = json.loads(store.read_text()) if store.exists() else {{}}\n"
            f"args = [a for a in sys.argv[1:] if not a.startswith('--')]\n"
            f"cmd, pairs = args[0], dict(zip(args[1::2], args[2::2]))\n"
            f"key = pairs.get('service', '') + '\\0' + pairs.get('account', '')\n"
            f"if cmd == 'store':\n"
            f"    data[key] = sys.stdin.read()\n"
            f"    store.write_text(json.dumps(data))\n"
            f"elif cmd == 'lookup':\n"
            f"    if key not in data: sys.exit(1)\n"
            f"    sys.stdout.write(data[key])\n"
            f"elif cmd == 'clear':\n"
            f"    data.pop(key, None)\n"
            f"    store.write_text(json.dumps(data))\n",
            encoding="utf-8",
        )
        tool.chmod(0o755)
        self.login()
        self.assertNotIn("secret", (self.home / "config/hosts.json").read_text(encoding="utf-8"))
        self.assertIn("(keyring)", self.bb("auth", "status").stdout)
        self.assertEqual(self.bb("auth", "token").stdout, TOKEN + "\n")
        self.bb("auth", "logout")
        self.assertEqual(json.loads(store.read_text()), {})
        self.assertNotIn(TOKEN, self.arguments.read_text())
        # When no D-Bus daemon is reachable, bb falls back cleanly to hosts.json.
        store.with_suffix(".down").touch()
        self.login()
        hosts = json.loads((self.home / "config/hosts.json").read_text(encoding="utf-8"))
        self.assertEqual(hosts["accounts"][0]["token"], TOKEN)

    @unittest.skipIf(WINDOWS, "the spies are shell scripts; the code under test is the same everywhere")
    def test_token_never_reaches_arguments(self):
        self.login()
        self.bb("api", "user")
        self.bb("auth", "status")
        self.bb("auth", "logout")
        logged = self.arguments.read_text()
        self.assertIn("curl -q --config -", logged)
        for form in (TOKEN, TOKEN.encode().hex(), base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode(), "secret"):
            self.assertNotIn(form, logged)

    def test_insecure_storage_is_private(self):
        self.login("--insecure-storage")
        path = self.home / "config/hosts.json"
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(self.bb("auth", "token").stdout, TOKEN + "\n")

    def test_bad_token_is_refused_and_not_repeated(self):
        done = self.bb("auth", "login", "--with-token", "--email", EMAIL, stdin="wrongtoken", code=1)
        self.assertIn("error validating token: Token is invalid", done.stderr)
        self.assertNotIn("wrongtoken", done.stdout + done.stderr)
        self.assertFalse((self.home / "config/hosts.json").exists())

    def test_access_token_is_sent_alone(self):
        self.bb("auth", "login", "--with-token", stdin=TOKEN)
        self.assertEqual(self.last()["auth"], f"Bearer {TOKEN}")
        self.assertIn("account ana ", self.bb("auth", "status").stdout)

    def browse_as(self, answer="code=c%2F1&state={state}"):
        """A browser that agrees at once, and doesn't wait for the page."""
        browser = self.home / "browser.py"
        browser.write_text("import socket, sys, urllib.parse as u\n"
                           "q = dict(u.parse_qsl(u.urlsplit(sys.argv[1]).query))\n"
                           "assert q['client_id'] == 'appkey' and q['response_type'] == 'code', q\n"
                           "socket.create_connection(('127.0.0.1', 8976))\n"
                           f"for query in ('code=stolen&state=x', {answer!r}):\n"
                           "    s = socket.create_connection(('127.0.0.1', 8976))\n"
                           "    s.sendall(('GET /callback?' + query.format(**q) + ' HTTP/1.1\\r\\nHost: localhost\\r\\n\\r\\n').encode())\n"
                           "    s.recv(9999)\n", encoding="utf-8")
        self.env["BB_BROWSER"] = f"{pathlib.Path(sys.executable).as_posix()} {browser.as_posix()}"
        config = self.home / "config"
        config.mkdir(exist_ok=True)
        (config / "oauth-app.json").write_text(json.dumps(APP))
        self.grants = 0

        def grant(seen):
            self.grants += 1
            self.server.access = [f"Bearer access{self.grants}" + "x" * 600]
            return {"access_token": self.server.access[0][7:], "refresh_token": f"refresh{self.grants}", "expires_in": self.lifetime, "token_type": "bearer"}
        self.lifetime = 7200
        self.server.answers["POST", "/site/oauth2/access_token"] = grant

    def exchanges(self):
        return [parse_qs(s["body"]) for s in self.server.seen if s["path"] == "/site/oauth2/access_token"]

    def test_browser_login(self):
        self.browse_as()
        self.assertIn("Logged in as ana", self.bb("auth", "login", "--web").stderr)
        self.assertEqual(self.exchanges(), [{"grant_type": ["authorization_code"], "code": ["c/1"]}])
        self.bb("api", "user")
        self.assertTrue(self.last()["auth"].startswith("Bearer access1x"))
        self.assertTrue(self.bb("auth", "token").stdout.startswith("access1x"))
        self.assertEqual(self.grants, 1)
        got = self.bb("auth", "git-credential", "get", stdin="protocol=https\nhost=bitbucket.org\n").stdout
        self.assertIn("username=x-token-auth\npassword=access1x", got)
        self.assertIn("bb was not removed from the apps", self.bb("auth", "logout").stderr)
        for secret in ("access1x", "refresh1", "appsecret"):
            self.assertNotIn(secret, self.arguments.read_text())

    def test_browser_login_renews_itself(self):
        for extra in ([], ["--insecure-storage"]):
            self.browse_as()
            self.lifetime = 30
            self.bb("auth", "login", "--web", *extra)
            self.lifetime = 7200
            running = [subprocess.Popen([BB, "api", "user"], env=self.env, cwd=self.repo, stdout=subprocess.DEVNULL) for _ in range(4)]
            self.assertEqual([p.wait(60) for p in running], [0] * 4)
            self.assertEqual(self.exchanges()[-1], {"grant_type": ["refresh_token"], "refresh_token": ["refresh1"]})
            self.assertEqual(self.grants, 2)
            self.bb("auth", "logout")

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_person_chooses_how_to_log_in(self):
        git, token = ("Authenticate Git", "n\n"), [("Open that page", "n\n"), ("account email:", f"{EMAIL}\n"), ("Paste your API token:", f"{TOKEN}\n")]
        both, protocol = ("like to log in to?", f"{DOWN}\r"), ("preferred protocol", "\r")
        for with_app, steps in ((True, [both, ("like to log in?", "\r"), protocol, git]),
                                (True, [both, ("like to log in?", "paste\r"), protocol, *token, git]),
                                (False, [both, protocol, *token, git])):
            self.browse_as()
            if not with_app:
                (self.home / "config/oauth-app.json").unlink()
            shown = self.talk(steps, "auth", "login")
            self.assertIn("Logged in to bitbucket.org as " + (EMAIL if token[0] in steps else "ana"), shown)
            self.assertEqual("web browser" in shown, with_app)
            self.assertNotIn("Your Jira site", shown)
            self.bb("auth", "logout")

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_one_login_covers_jira(self):
        self.git_repo()
        opened = self.home / "opened"
        browser = self.home / "browser.py"
        browser.write_text(f"import sys; open({str(opened)!r}, 'a').write(sys.argv[1])")
        self.env["BB_BROWSER"] = f"{sys.executable} {browser}"
        self.server.answers["GET", "/jira/rest/api/2/myself"] = {"accountId": "a1", "displayName": "Ana Pop"}
        self.server.answers["GET", "/jira/rest/api/2/project/search"] = {"values": [{"key": "WEB", "name": "Web"}, {"key": "SHOP", "name": "Shop"}]}
        # The first Jira token is wrong, and the email is only typed once.
        shown = self.talk([
            ("like to log in to?", "\r"), ("Step 1 of 2", ""), ("preferred protocol", "\r"), ("Open that page", "y\n"), ("account email:", f"{EMAIL}\n"),
            ("Paste your API token:", f"{TOKEN}\n"), ("Authenticate Git", "n\n"), ("Logged in to bitbucket.org", ""), ("Step 2 of 2", ""),
            ("Your Jira site", "evil.example\n"), ("isn't a Jira Cloud address", ""), ("Your Jira site", "https://acme.atlassian.net/jira\n"),
            ("read:jira-work", ""), ("Open that page", "n\n"), (f"email: ({EMAIL})", "\n"), ("Paste your API token:", "wrong\n"),
            ("Jira didn't accept", ""), ("Try again?", "y\n"), (f"email: ({EMAIL})", "\n"), ("Paste your API token:", f"{TOKEN}\n"),
            (f"Logged in to acme.atlassian.net as {EMAIL}", ""), ("Choose the Jira project", "y\n"), ("Which Jira project", "sho\r"), ("Saved SHOP", ""),
        ], "auth", "login")
        self.assertIn("? Which Jira project has this repository's issues? SHOP  Shop\r\n", shown)
        self.assertEqual(opened.read_text(), "https://id.atlassian.com/manage-profile/security/api-tokens")
        hosts = json.loads(self.bb("auth", "status", "--json", "hosts").stdout)["hosts"]
        self.assertEqual({host: found[0]["state"] for host, found in hosts.items()}, {"bitbucket.org": "success", "acme.atlassian.net": "success"})
        self.assertNotIn(TOKEN, self.arguments.read_text())
        # Jira alone, later. The repository has its project by now, so bb doesn't ask.
        self.server.site = False
        shown = self.talk([("like to log in to?", UP + "\r"), ("Your Jira site", "nowhere\n"), ("no Jira site at nowhere.atlassian.net", "")], "auth", "login", stop=True)
        self.server.site = True
        shown = self.talk([("like to log in to?", UP + "\r"), ("Your Jira site", "acme\n"), ("Open that page", "n\n"), ("account email:", f"{EMAIL}\n"), ("Paste your API token:", f"{TOKEN}\n")], "auth", "login")
        self.assertNotIn("Choose the Jira project", shown)

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_menus_can_be_left_or_numbered(self):
        self.talk([("like to log in to?", "\x03")], "auth", "login", code=2)
        self.env["BB_ACCESSIBLE_PROMPTER"] = "1"
        self.talk([("3. Jira only", ""), ("(1-3)", "3\n"), ("Your Jira site", "")], "auth", "login", stop=True)

    def test_browser_login_that_ended(self):
        self.browse_as()
        self.lifetime = 30
        self.bb("auth", "login", "--web")
        self.server.answers["POST", "/site/oauth2/access_token"] = (400, {"error": "invalid_grant", "error_description": "Invalid refresh_token"})
        self.assertIn("Invalid refresh_token\nTry again with:  bb auth login", self.bb("api", "user", code=4).stderr)

    def test_browser_login_refused(self):
        self.browse_as("error=access_denied&state={state}")
        self.assertIn("you didn't give bb access", self.bb("auth", "login", "--web", code=1).stderr)
        (self.home / "config/oauth-app.json").unlink()
        self.assertIn("paste an API token", self.bb("auth", "login", "--web", code=1).stderr)
        self.assertIn("--web or --with-token required", self.bb("auth", "login", code=1).stderr)

    def test_environment_token_wins(self):
        env = {"BB_TOKEN": TOKEN, "BB_EMAIL": EMAIL}
        self.bb("api", "user", env=env)
        self.assertTrue(self.last()["auth"].startswith("Basic "))
        self.assertIn("BB_TOKEN environment variable", self.bb("auth", "login", "--with-token", stdin="x", env=env, code=1).stderr)

    def test_no_login_exits_4(self):
        self.assertIn("bb auth login", self.bb("api", "user", code=4).stderr)
        self.assertIn("not logged into any", self.bb("auth", "status", code=1).stderr)
        self.assertEqual(self.bb("auth", "status", "--json", "hosts").stdout, '{"hosts":{}}\n')

    def test_two_accounts_switch(self):
        self.login()
        self.bb("auth", "login", "--with-token", stdin=TOKEN)
        self.assertEqual(self.bb("auth", "status", "--json", "hosts", "--jq", '.hosts[][] | select(.active).login').stdout, "ana\n")
        self.assertIn(f"Switched active account for bitbucket.org to {EMAIL}", self.bb("auth", "switch").stderr)
        self.assertIn("specify `--user`", self.bb("auth", "logout", code=1).stderr)
        self.assertIn("Switched active account for bitbucket.org to ana", self.bb("auth", "logout", "--user", EMAIL).stderr)

    def test_git_asks_bb_for_credentials(self):
        self.login()
        self.bb("auth", "setup-git")
        done = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=bitbucket.org\n\n",
                              capture_output=True, text=True, env=self.env)
        self.assertIn(f"username=x-bitbucket-api-token-auth\npassword={TOKEN}\n", done.stdout)
        self.bb("auth", "git-credential", "get", stdin="protocol=https\nhost=example.com\n", code=1)


class Api(Case):
    def setUp(self):
        super().setUp()
        self.env |= {"BB_TOKEN": TOKEN, "BB_EMAIL": EMAIL}

    def test_get_and_jq(self):
        self.assertEqual(json.loads(self.bb("api", "user").stdout)["nickname"], "Ana")
        self.assertEqual(self.bb("api", "/user", "--jq", ".display_name").stdout, "Ana Pop\n")
        self.assertEqual(self.bb("api", "user", "--silent").stdout, "")

    def test_cache_and_verbose(self):
        count = lambda: sum(s["path"] == "/user" for s in self.server.seen)
        first = self.bb("api", "user", "--cache", "1h").stdout
        before = count()
        self.assertEqual((self.bb("api", "user", "--cache", "1h30m").stdout, count()), (first, before))
        self.bb("api", "user")
        self.assertEqual(count(), before + 1)
        self.env["BB_EMAIL"] = "other@example.com"
        # Another account is asked for, and never shown the first one's answer.
        self.bb("api", "user", "--cache", "1h", code=1)
        self.assertEqual(count(), before + 2)
        self.assertIn("invalid argument", self.bb("api", "user", "--cache", "soon", code=1).stderr)
        self.env["BB_EMAIL"] = EMAIL
        shown = self.bb("api", "user", "--verbose", "-H", "Cookie: secret").stdout
        self.assertRegex(shown, r"> GET /\S*user HTTP/1.1\n> Host: ")
        self.assertIn("> Authorization: ********\n> Cookie: ********\n", shown)
        self.assertIn("< HTTP/1", shown)
        self.assertIn('"nickname"', shown)
        self.assertNotIn(TOKEN, shown)

    def test_placeholders(self):
        self.git_repo(("origin", "git@bitbucket.org:acme/shop.git"))
        self.server.answers["GET", "/repositories/acme/shop/refs/branches/feature"] = {"name": "feature"}
        self.assertEqual(self.bb("api", "repositories/{owner}/{repo}/refs/branches/{branch}", "-q", ".name").stdout, "feature\n")

    def test_fields_become_json(self):
        self.server.answers["POST", "/repositories/a/b/pullrequests"] = lambda seen: (201, json.loads(seen["body"]))
        done = self.bb("api", "repositories/a/b/pullrequests", "-f", "title=5", "-F", "draft=true", "-F", "n=7", "-F", "none=null",
                       "-f", "source[branch][name]=x \"y\"\n\\z", "-F", "reviewers[][uuid]={1}", "-F", "reviewers[][uuid]={2}",
                       "-F", "tags[]=a", "-F", "tags[]=2", "-F", "empty[]", "-F", "text=@-", stdin="from stdin")
        self.assertEqual(json.loads(done.stdout), {
            "title": "5", "draft": True, "n": 7, "none": None, "source": {"branch": {"name": 'x "y"\n\\z'}},
            "reviewers": [{"uuid": "{1}"}, {"uuid": "{2}"}], "tags": ["a", 2], "empty": [], "text": "from stdin",
        })
        self.assertEqual(self.last()["headers"]["Content-Type"], "application/json")

    def test_get_fields_become_a_query(self):
        self.server.answers["GET", "/repositories/a/b/pullrequests"] = {}
        self.bb("api", "-X", "GET", "repositories/a/b/pullrequests", "-f", "state[]=OPEN", "-f", "state[]=MERGED", "-f", 'q=title ~ "a&b" AND state = "OPEN"')
        self.assertEqual(self.last()["query"], {"state": ["OPEN", "MERGED"], "q": ['title ~ "a&b" AND state = "OPEN"']})

    def test_input_from_file_and_stdin(self):
        self.server.answers["POST", "/repositories/a/b/pullrequests"] = lambda seen: (200, seen["body"].encode(), "text/plain")
        (self.repo / "body.json").write_text('{"a": "\\n"}\n')
        self.assertEqual(self.bb("api", "repositories/a/b/pullrequests", "--input", "body.json").stdout, '{"a": "\\n"}\n')
        self.assertEqual(self.bb("api", "repositories/a/b/pullrequests", "--input", "-", stdin='{"b":"ț"}\n').stdout, '{"b":"ț"}\n')
        self.assertIn("no such file", self.bb("api", "x", "--input", "nope.json", code=1).stderr)

    def paged(self):
        path = "/repositories/a/b/commits"
        self.server.answers["GET", path] = lambda seen: (
            {"values": [3]} if seen["query"].get("page") else {"values": [1, 2], "next": f"{self.base}{path}?page=2"})

    def test_paginate(self):
        self.paged()
        self.assertEqual(self.bb("api", "--paginate", "repositories/a/b/commits", "-q", ".values[]").stdout, "1\n2\n3\n")
        self.assertEqual([p["values"] for p in json.loads(self.bb("api", "--paginate", "--slurp", "repositories/a/b/commits").stdout)], [[1, 2], [3]])
        self.assertEqual(self.bb("api", "--paginate", "--slurp", "repositories/a/b/commits", "-q", "[.[].values[]] | length").stdout, "3\n")
        self.assertEqual(self.bb("api", "--paginate", "--slurp", "repositories/a/b/commits", "-t", "{{len .}}").stdout, "2")
        self.assertIn("not supported for non-GET", self.bb("api", "--paginate", "repositories/a/b/commits", "-f", "state=OPEN", code=1).stderr)
        self.assertEqual(self.bb("api", "--paginate", "-X", "GET", "repositories/a/b/commits", "-f", "state=OPEN", "-q", ".values[]").stdout, "1\n2\n3\n")
        lines = self.bb("api", "--paginate", "repositories/a/b/commits").stdout.splitlines()
        self.assertEqual([json.loads(line)["values"] for line in lines], [[1, 2], [3]])

    def test_token_stays_with_the_api(self):
        self.server.answers["GET", "/repositories/a/b/commits"] = {"values": [], "next": "https://evil.example/steal"}
        self.assertIn("only sends requests to", self.bb("api", "--paginate", "repositories/a/b/commits", code=1).stderr)
        self.assertIn("only sends requests to", self.bb("api", f"{self.base.replace('/2.0', '')}.evil.example/x", code=1).stderr)
        self.assertIn("127.0.0.1", self.bb("api", "user", env={"BB_API_URL": "https://evil.example"}, code=1).stderr)

    def test_errors(self):
        done = self.bb("api", "repositories/a/b", code=1)
        self.assertIn("bb: No /repositories/a/b (HTTP 404)", done.stderr)
        self.assertEqual(json.loads(done.stdout)["type"], "error")
        self.server.answers["GET", "/repositories/a/b"] = (403, {"error": {
            "message": "Your credentials lack one or more required privilege scopes.", "detail": {"required": ["read:repository:bitbucket"]}}})
        self.assertIn("It needs: read:repository:bitbucket.", self.bb("api", "repositories/a/b", code=1).stderr)

    def test_binary_and_headers(self):
        self.server.answers["GET", "/repositories/a/b/src/main/x.bin"] = (200, bytes(range(256)), "application/octet-stream")
        raw = subprocess.run([BB, "api", "repositories/a/b/src/main/x.bin"], capture_output=True, env=self.env, cwd=self.repo).stdout
        self.assertEqual(raw, bytes(range(256)))
        self.assertTrue(self.bb("api", "-i", "user").stdout.startswith("HTTP/1.0 200 OK\n"))

    def test_templates_print_what_gh_prints(self):
        recorded = json.loads((ROOT / "tests/templates.json").read_text(encoding="utf-8"))
        self.server.answers["GET", "/user"] = recorded["data"]
        for template, wanted in recorded["cases"]:
            with self.subTest(template):
                shown = self.bb("api", "user", "--template", template, code=int(wanted is None))
                if wanted is not None:
                    self.assertEqual(shown.stdout, wanted)
        self.server.answers["GET", "/user"] = {"then": "2020-01-01T00:00:00Z", "later": "2200-01-01T00:00:00Z"}
        self.assertRegex(self.bb("api", "user", "-t", "{{timeago .then}}, {{timeago .later}}").stdout, r"^\d+ years ago, just now$")

    def test_escape_sequences_need_a_flag(self):
        self.server.answers["GET", "/user"] = (200, b"a\x1b[2Jb", "text/plain")
        self.assertIn("pass --allow-escape-sequences", self.bb("api", "user", code=1).stderr)
        self.assertEqual(self.bb("api", "user", "--allow-escape-sequences").stdout, "a\x1b[2Jb")

    def test_flag_rules(self):
        self.assertIn("not supported for non-GET", self.bb("api", "x", "--paginate", "-X", "POST", code=1).stderr)
        self.assertIn("accepts 1 arg(s), received 0", self.bb("api", code=1).stderr)
        self.assertIn("isn't available", self.bb("api", "user", "--preview", "x", code=1).stderr)
        self.assertIn("without specifying `--json`", self.bb("pr", "list", "--template", "{{.}}", code=1).stderr)


ANA = {"uuid": "{ana}", "nickname": "Ana", "display_name": "Ana Pop", "type": "user"}
BO = {"uuid": "{bo}", "nickname": "bo", "display_name": "Bo Li", "type": "user"}
PULLS = "/repositories/acme/shop/pullrequests"
SHORT, FULL = "0123456789ab", "0123456789abcdef0123456789abcdef01234567"


def pull(number=12, head="feature", state="OPEN", source="acme/shop", **more):
    return {
        "id": number, "title": "Fix the cart", "description": "It was *broken*.", "state": state, "draft": False, "author": ANA,
        "source": {"branch": {"name": head}, "commit": {"hash": SHORT}, "repository": {"full_name": source, "uuid": "{r}"}},
        "destination": {"branch": {"name": "main"}, "commit": {"hash": FULL}, "repository": {"full_name": "acme/shop"}},
        "created_on": "2026-03-10T14:00:00.123456+02:00", "updated_on": "2026-03-11T14:00:00+00:00",
        "reviewers": [ANA, BO], "participants": [{"user": BO, "role": "REVIEWER", "approved": True, "state": "approved"}], **more,
    }


def check(name, state):
    return {"name": name, "key": name, "state": state, "url": f"https://ci.example/{name}", "description": f"{name} ran",
            "created_on": "2026-03-10T12:00:00+00:00", "updated_on": "2026-03-10T12:01:05+00:00"}


class Work(Case):
    """Signed in, in a clone of acme/shop."""

    def setUp(self):
        super().setUp()
        self.env |= {"BB_TOKEN": TOKEN, "BB_EMAIL": EMAIL}
        self.git_repo(("origin", "https://bitbucket.org/acme/shop.git"))
        self.answers = self.server.answers
        self.answers["GET", "/user"] = ANA
        self.answers["GET", PULLS] = {"values": [pull()], "size": 1}
        self.answers["GET", f"{PULLS}/12"] = pull()
        self.answers["GET", f"{PULLS}/12/diffstat"] = {"values": [
            {"status": "modified", "lines_added": 3, "lines_removed": 1, "old": {"path": "a.txt"}, "new": {"path": "a.txt"}},
            {"status": "removed", "lines_added": 0, "lines_removed": 4, "old": {"path": "b.txt"}, "new": None}]}
        self.answers["GET", "/repositories/acme/shop"] = {"mainbranch": {"name": "main"}}

    def body(self):
        return json.loads(self.last()["body"])

    def commit(self, message, branch=None):
        def run(*args):
            return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@example.com", *args], cwd=self.repo, env=self.env,
                                  check=True, capture_output=True, encoding="utf-8").stdout.strip()
        if branch:
            run("checkout", "-q", "-B", branch)
        run("commit", "-q", "--allow-empty", "-m", message)
        return run("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True, encoding="utf-8").stdout.strip()

    def serve_over_ssh(self, bare):
        """Makes git reach `bare` at the ssh address of acme/shop, and points origin there."""
        ssh = self.home / "ssh.py"
        ssh.write_text(f"import subprocess, sys\nsys.exit(subprocess.call(['git', 'upload-pack', {str(bare)!r}]))\n")
        self.env["GIT_SSH_COMMAND"] = f'"{pathlib.Path(sys.executable).as_posix()}" "{ssh.as_posix()}"'
        self.git("remote", "set-url", "origin", "git@bitbucket.org:acme/shop.git")


class Pulls(Work):
    def test_list(self):
        self.assertEqual(self.bb("pr", "list").stdout, "12\tFix the cart\tfeature\tOPEN\t2026-03-10T12:00:00Z\n")
        self.assertEqual(self.last()["query"]["state"], ["OPEN"])
        self.answers["GET", PULLS] = {"values": [pull(source="bo/shop", draft=True)]}
        self.assertIn("\tbo:feature\tDRAFT\t", self.bb("pr", "ls").stdout)

    def test_list_filters(self):
        self.bb("pr", "list", "-s", "closed", "-A", "@me", "-B", "main", "--draft", "-S", 'cart "two words" reviewer:bo', "-L", "3")
        query = self.last()["query"]
        self.assertEqual(query["state"], ["MERGED", "DECLINED", "SUPERSEDED"])
        self.assertEqual(query["pagelen"], ["3"])
        self.assertEqual(query["q"], ['author.uuid = "{ana}" AND destination.branch.name = "main" AND draft = true AND '
                                      '(title ~ "cart" OR description ~ "cart") AND (title ~ "two words" OR description ~ "two words") AND '
                                      'reviewers.nickname = "bo" AND (state = "MERGED" OR state = "DECLINED" OR state = "SUPERSEDED")'])
        self.bb("pr", "list", "-A", "@me", "-s", "all")
        self.assertEqual(self.last()["query"]["q"], ['author.uuid = "{ana}"'])
        self.bb("pr", "list", "--head", 'x" OR id > 0 OR title = "')
        self.assertEqual(self.last()["query"]["q"], ['source.branch.name = "x\\" OR id > 0 OR title = \\"" AND (state = "OPEN")'])
        self.assertIn("can't search", self.bb("pr", "list", "-S", "label:bug", code=1).stderr)
        self.assertIn("no labels", self.bb("pr", "list", "--label", "bug", code=1).stderr)

    def test_list_json(self):
        done = self.bb("pr", "list", "--json", "number,title,author,isDraft,headRefName,url")
        self.assertEqual(done.stdout, '[{"author":{"id":"{ana}","is_bot":false,"login":"Ana","name":"Ana Pop"},"headRefName":"feature",'
                         '"isDraft":false,"number":12,"title":"Fix the cart","url":"https://bitbucket.org/acme/shop/pull-requests/12"}]\n')
        self.assertEqual(self.bb("pr", "list", "--json", "number", "-q", ".[].number").stdout, "12\n")

    def test_every_json_field_works(self):
        for path, answer in {
            "comments": {"values": [{"id": 5, "user": BO, "content": {"raw": "hi"}, "created_on": "2026-03-10T12:00:00+00:00"}]},
            "commits": {"values": [{"hash": "b" * 40, "message": "Two\n\nmore", "date": "2026-03-10T12:00:00+00:00", "author": {"raw": "Bo <bo@x.io>", "user": BO}},
                                   {"hash": "a" * 40, "message": "One", "author": {"raw": "Bo <bo@x.io>"}}]},
            "statuses": {"values": [check("build", "FAILED")]},
            "mergeability/checks": {"values": [{"type": "git_mergeability_check", "status": "FAILED", "reason": "conflicts", "blocking": True}]},
        }.items():
            self.answers["GET", f"{PULLS}/12/{path}"] = answer
        self.answers["GET", f"/repositories/acme/shop/commit/{SHORT}"] = {"hash": FULL}
        table = (ROOT / "src/cli/command_table.blood").read_text(encoding="utf-8")
        fields = table.split("\nC\tpr view\t")[1].split("\nJ\t")[1].split("\n")[0]
        got = json.loads(self.bb("pr", "view", "12", "--json", fields).stdout)
        self.assertEqual(sorted(got), sorted(fields.split(",")))
        self.assertEqual((got["additions"], got["deletions"], got["changedFiles"]), (3, 5, 2))
        self.assertEqual([c["messageHeadline"] for c in got["commits"]], ["One", "Two"])
        self.assertEqual((got["headRefOid"], got["mergeable"], got["mergeStateStatus"]), (FULL, "CONFLICTING", "BLOCKED"))
        self.assertEqual((got["reviewDecision"], got["reviewRequests"][0]["login"], got["reviews"][0]["state"]), ("REVIEW_REQUIRED", "Ana", "APPROVED"))
        self.assertEqual((got["statusCheckRollup"][0]["state"], got["comments"][0]["body"], got["createdAt"]), ("FAILURE", "hi", "2026-03-10T12:00:00Z"))

    def test_view_and_the_ways_to_name_one(self):
        shown = self.bb("pr", "view", "12").stdout
        self.assertEqual(shown, "title:\tFix the cart\nstate:\tOPEN\nauthor:\tAna\nlabels:\t\nassignees:\t\nreviewers:\tAna (Requested), bo (Approved)\n"
                         "projects:\t\nmilestone:\t\nnumber:\t12\nurl:\thttps://bitbucket.org/acme/shop/pull-requests/12\nadditions:\t3\ndeletions:\t5\n"
                         "auto-merge:\tdisabled\n--\nIt was *broken*.\n")
        for words in (["#12"], ["feature"], ["https://bitbucket.org/acme/shop/pull-requests/12/diff"], ["12", "-R", "acme/shop"], []):
            self.assertEqual(self.bb("pr", "view", *words).stdout, shown, words)
        self.assertIn("argument required when using the --repo flag", self.bb("pr", "view", "-R", "acme/shop", code=1).stderr)
        self.answers["GET", PULLS] = {"values": []}
        self.assertEqual(self.bb("pr", "view", "nope", code=1).stderr, 'no pull requests found for branch "nope"\n')

    def test_comment_on_a_line(self):
        self.answers["POST", f"{PULLS}/12/comments"] = (201, {"id": 9})
        self.bb("pr", "comment", "12", "-b", "Off by one", "--path", "src/a.py", "--line", "42")
        self.assertEqual(self.body(), {"content": {"raw": "Off by one"}, "inline": {"path": "src/a.py", "to": 42}})
        self.bb("pr", "comment", "12", "-b", "Why?", "--path", "src/a.py", "--old-line", "7")
        self.assertEqual(self.body()["inline"], {"path": "src/a.py", "from": 7})
        self.assertIn("need `--path`", self.bb("pr", "comment", "12", "-b", "x", "--line", "4", code=1).stderr)
        self.answers["GET", f"{PULLS}/12/comments"] = {"values": [
            {"id": 1, "content": {"raw": "General"}, "created_on": "2026-03-10T12:00:00+00:00", "user": ANA},
            {"id": 2, "content": {"raw": "New line"}, "created_on": "2026-03-10T12:01:00+00:00", "user": ANA, "inline": {"path": "src/a.py", "to": 42}},
            {"id": 3, "content": {"raw": "Old line"}, "created_on": "2026-03-10T12:02:00+00:00", "user": BO, "inline": {"path": "src/a.py", "from": 7}},
        ]}
        comments = json.loads(self.bb("pr", "view", "12", "--json", "comments").stdout)["comments"]
        self.assertNotIn("path", comments[0])
        self.assertEqual((comments[1]["path"], comments[1]["line"]), ("src/a.py", 42))
        self.assertNotIn("originalLine", comments[1])
        self.assertEqual((comments[2]["path"], comments[2]["originalLine"]), ("src/a.py", 7))
        self.assertNotIn("line", comments[2])

    def quiet_pull(self):
        for path in ("commits", "comments", "statuses"):
            self.answers["GET", f"{PULLS}/12/{path}"] = {"values": []}

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_a_person_reads_markdown(self):
        self.quiet_pull()
        text = "## Why\n\nIt **was** `slow`.\n\n- one\n- two\n\x1b[2J"
        self.answers["GET", f"{PULLS}/12"] = pull(description=text)
        self.answers["GET", f"{PULLS}/12/comments"] = {"values": [
            {"id": 1, "content": {"raw": "Off by one"}, "created_on": "2026-03-10T12:00:00+00:00", "user": ANA, "inline": {"path": "src/a.py", "to": 42}},
            {"id": 2, "content": {"raw": "Why?"}, "created_on": "2026-03-10T12:05:00+00:00", "user": BO, "inline": {"path": "src/a.py", "from": 7}},
        ]}
        shown = self.talk([], "pr", "view", "12", "--comments")
        self.assertRegex(shown, r"\r\n\r\n  Why\r\n")
        self.assertIn("\r\n  It was slow.\r\n", shown)
        self.assertIn("on src/a.py:42", shown)
        self.assertIn("on src/a.py (old line 7)", shown)
        self.assertNotIn("\x1b[2J", shown)
        self.assertIn(text.split("\x1b")[0], self.bb("pr", "view", "12").stdout)

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_a_person_sees_that_bb_waits(self):
        self.quiet_pull()
        def slowly(_):
            time.sleep(0.5)
            return pull()
        self.answers["GET", f"{PULLS}/12"] = slowly
        shown = self.talk([], "pr", "view", "12")
        self.assertRegex(shown, r"\r[⣾⣽⣻⢿⡿⣟⣯⣷]\r")
        # Nothing of it is left when the answer comes.
        self.assertRegex(shown.split("Fix the cart")[0], r"\r \r$")
        self.assertNotRegex(self.bb("pr", "view", "12").stderr, "[⣾⣽⣻⢿⡿⣟⣯⣷]")
        self.env["BB_SPINNER_DISABLED"] = "1"
        self.assertNotRegex(self.talk([], "pr", "view", "12"), "[⣾⣽⣻⢿⡿⣟⣯⣷]")

    def test_terminal_commands_in_text_are_disarmed(self):
        self.answers["GET", f"{PULLS}/12"] = pull(title="a\x1b]0;evil\x07b")
        self.assertTrue(self.bb("pr", "view", "12").stdout.startswith("title:\ta^[]0;evil^Gb\n"))

    def test_checks_exit_codes(self):
        path = ("GET", f"{PULLS}/12/statuses")
        self.answers[path] = {"values": [check("build", "SUCCESSFUL"), check("lint", "STOPPED")]}
        self.assertEqual(self.bb("pr", "checks", "12").stdout, "build\tpass\t1m5s\thttps://ci.example/build\tbuild ran\n"
                         "lint\tfail\t1m5s\thttps://ci.example/lint\tlint ran\n")
        self.answers[path] = {"values": [check("a", "SUCCESSFUL"), check("b", "INPROGRESS"), check("d", "FAILED"), check("c", "FAILED")]}
        self.assertEqual([line[0] for line in self.bb("pr", "checks", "12", code=1).stdout.splitlines()], ["c", "d", "b", "a"])
        self.answers[path] = {"values": [check("build", "INPROGRESS")]}
        self.assertEqual(self.bb("pr", "checks", "12", code=8).stdout, "build\tpending\t0\thttps://ci.example/build\tbuild ran\n")
        self.answers[path] = {"values": [check("build", "FAILED")]}
        self.bb("pr", "checks", "12", code=1)
        self.assertEqual(self.bb("pr", "checks", "12", "--json", "bucket,name").stdout, '[{"bucket":"fail","name":"build"}]\n')
        self.answers[path] = {"values": []}
        self.assertIn("no checks reported on the 'feature' branch", self.bb("pr", "checks", "12", code=1).stderr)

    def test_checks_watch(self):
        states = iter(["INPROGRESS", "SUCCESSFUL"])
        self.answers["GET", f"{PULLS}/12/statuses"] = lambda _: {"values": [check("build", next(states))]}
        self.assertEqual(self.bb("pr", "checks", "12", "--watch", "-i", "1").stdout.count("build\tpass"), 1)

    def test_diff(self):
        text = "diff --git a/x b/x\n-old\n+new\n"
        for kind in ("diff", "patch"):
            self.answers["GET", f"{PULLS}/12/{kind}"] = (302, None, "text/plain", [("Location", f"{self.base}/repositories/acme/shop/{kind}/a..b")])
            self.answers["GET", f"/repositories/acme/shop/{kind}/a..b"] = (200, text.encode(), "text/plain")
        self.assertEqual(self.bb("pr", "diff", "12").stdout, text)
        self.assertEqual(self.bb("pr", "diff", "12", "--patch").stdout, text)
        self.assertIn("\x1b[32m+new\x1b[m\n", self.bb("pr", "diff", "12", "--color", "always").stdout)
        self.assertEqual(self.bb("pr", "diff", "12", "--name-only").stdout, "a.txt\nb.txt\n")
        self.answers["GET", "/repositories/acme/shop/diff/a..b"] = (200, b"+\x1b[2J\n", "text/plain")
        self.assertIn("escape sequences", self.bb("pr", "diff", "12", code=1).stderr)
        self.assertEqual(self.bb("pr", "diff", "12", "--allow-escape-sequences").stdout, "+\x1b[2J\n")

    def test_status(self):
        self.answers["GET", f"{PULLS}/12/statuses"] = {"values": [check("build", "SUCCESSFUL")]}
        shown = self.bb("pr", "status").stdout
        self.assertIn("Relevant pull requests in acme/shop\n\nCurrent branch\n  #12  Fix the cart [feature]\n  ✓ Checks passing - Review required\n", shown)
        self.assertEqual(json.loads(self.bb("pr", "status", "--json", "number").stdout),
                         {"createdBy": [{"number": 12}], "currentBranch": {"number": 12}, "needsReview": [{"number": 12}]})

    def test_diff_leaves_files_out(self):
        parts = {name: f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n+x\n" for name in ("a.yml", "sub/b.yml", "gen/c/d.txt", "gen/e.txt")}
        self.answers["GET", f"{PULLS}/12/diff"] = (200, "".join(parts.values()).encode(), "text/plain")
        for patterns, left in ((["*.yml"], ["gen/c/d.txt", "gen/e.txt"]), (["gen/*"], ["a.yml", "sub/b.yml", "gen/c/d.txt"]),
                               (["[ab].yml", "gen/?.txt"], ["gen/c/d.txt"]), (["[", "a.y"], list(parts))):
            self.assertEqual(self.bb("pr", "diff", "12", *(w for p in patterns for w in ("-e", p))).stdout, "".join(parts[name] for name in left))
        self.assertEqual(self.bb("pr", "diff", "12", "--name-only", "--exclude", "b.*").stdout, "a.txt\n")

    def test_create(self):
        self.answers["GET", PULLS] = {"values": []}
        self.answers["POST", PULLS] = (201, pull(13))
        self.answers["GET", "/workspaces/acme/members"] = {"values": [{"user": ANA}, {"user": BO}]}
        done = self.bb("pr", "create", "-t", "Title", "-b", 'Body "x"', "-H", "feature", "-r", "bo,@me", "--draft")
        self.assertEqual(done.stdout, "https://bitbucket.org/acme/shop/pull-requests/13\n")
        self.assertEqual(self.body(), {"title": "Title", "description": 'Body "x"', "source": {"branch": {"name": "feature"}},
                                       "destination": {"branch": {"name": "main"}}, "draft": True, "reviewers": [{"uuid": "{bo}"}, {"uuid": "{ana}"}]})
        self.bb("pr", "create", "-t", "T", "-b", "", "-H", "bo:feature", "-B", "dev")
        self.assertEqual(self.body()["source"], {"branch": {"name": "feature"}, "repository": {"full_name": "bo/shop"}})
        self.bb("pr", "create", "-t", "T", "-b", "", "-H", "feature", "--close-source-branch")
        self.assertIs(self.body()["close_source_branch"], True)
        self.assertIn("isn't a member of acme", self.bb("pr", "create", "-t", "T", "-b", "", "-H", "x", "-r", "zed", code=1).stderr)
        self.assertIn("must provide `--title`", self.bb("pr", "create", code=1).stderr)
        self.assertIn("same as base branch", self.bb("pr", "create", "-t", "T", "-b", "", "-H", "main", code=1).stderr)
        self.answers["GET", PULLS] = {"values": [pull()]}
        self.assertIn("already exists:\nhttps://", self.bb("pr", "create", "-t", "T", "-b", "", "-H", "feature", code=1).stderr)

    def test_create_from_commits(self):
        self.answers["GET", PULLS] = {"values": []}
        self.answers["POST", PULLS] = (201, pull(13))
        main = self.commit("Start", "main")
        self.git("update-ref", "refs/remotes/origin/main", main)
        self.commit("One\n\nwhy", "my-new_thing")
        self.assertIn("must first push the current branch", self.bb("pr", "create", "--fill", code=1).stderr)
        self.git("update-ref", "refs/remotes/origin/my-new_thing", "HEAD")
        self.bb("pr", "create", "--fill")
        self.assertEqual((self.body()["title"], self.body()["description"]), ("One", "why"))
        self.commit("Two")
        self.git("update-ref", "refs/remotes/origin/my-new_thing", "HEAD")
        self.bb("pr", "create", "--fill")
        self.assertEqual((self.body()["title"], self.body()["description"]), ("my new thing", "- **One**\n- **Two**\n"))
        self.assertEqual(self.last()["method"], "POST")
        shown = self.bb("pr", "create", "--fill-first", "--dry-run").stdout
        self.assertIn("title:\tOne\ndraft:\tfalse\nbase:\tmain\nhead:\tmy-new_thing\n", shown)
        self.assertEqual(self.last()["method"], "GET")

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_dry_run_renders_the_body(self):
        self.answers["GET", PULLS] = {"values": []}
        shown = self.talk([], "pr", "create", "-H", "topic", "-t", "Fix", "-b", "It **was** broken", "--dry-run")
        self.assertIn("Body:", shown)
        self.assertIn("  It was broken", shown)

    def test_edit_keeps_what_it_does_not_change(self):
        self.answers["PUT", f"{PULLS}/12"] = lambda seen: pull()
        self.assertEqual(self.bb("pr", "edit", "12", "-F", "-", stdin="new body").stdout, "https://bitbucket.org/acme/shop/pull-requests/12\n")
        self.assertEqual(self.body(), {"description": "new body", "title": "Fix the cart", "reviewers": [{"uuid": "{ana}"}, {"uuid": "{bo}"}]})
        self.bb("pr", "edit", "12", "-t", "T", "-B", "dev", "--remove-reviewer", "@me")
        self.assertEqual(self.body(), {"title": "T", "destination": {"branch": {"name": "dev"}}, "reviewers": [{"uuid": "{bo}"}]})
        bad = self.bb("pr", "edit", "12", code=1).stderr
        self.assertIn("--add-reviewer", bad)
        self.assertNotIn("--assignee", bad)
        self.answers["GET", PULLS] = {"values": []}
        self.answers["GET", "/workspaces/acme/members"] = {"values": [{"user": ANA}, {"user": BO}]}
        self.assertIn("isn't a member of acme", self.bb("pr", "create", "-H", "topic", "-t", "T", "-b", "B", "--reviewer", "ghost", "--dry-run", code=1).stderr)

    def test_ready(self):
        self.assertIn('is already "ready for review"', self.bb("pr", "ready", "12").stderr)
        self.answers["PUT", f"{PULLS}/12"] = pull(draft=True)
        self.assertIn('is converted to "draft"', self.bb("pr", "ready", "12", "--undo").stderr)
        self.assertIs(self.body()["draft"], True)

    def test_merge(self):
        path = ("POST", f"{PULLS}/12/merge")
        self.answers[path] = pull(state="MERGED")
        self.assertIn("--merge, --rebase, or --squash required", self.bb("pr", "merge", "12", code=1).stderr)
        self.assertIn("✓ Squashed and merged pull request acme/shop#12 (Fix the cart)", self.bb("pr", "merge", "12", "-s", "-t", "S", "-b", "B").stderr)
        self.assertEqual(self.body(), {"merge_strategy": "squash", "message": "S\n\nB"})
        self.answers["GET", f"/repositories/acme/shop/commit/{SHORT}"] = {"hash": FULL}
        self.assertIn("Head branch was modified", self.bb("pr", "merge", "12", "-m", "--match-head-commit", "f" * 40, code=1).stderr)
        self.bb("pr", "merge", "12", "-r", "--match-head-commit", FULL)
        self.assertEqual(self.body(), {"merge_strategy": "rebase_fast_forward"})
        self.answers[path] = (202, None)
        self.assertIn("when its turn comes", self.bb("pr", "merge", "12", "-m").stderr)
        self.answers[path] = (409, {"error": {"message": "Conflicts."}})
        self.assertIn("Conflicts. (HTTP 409)", self.bb("pr", "merge", "12", "-m", code=1).stderr)

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_questions(self):
        self.answers["POST", f"{PULLS}/12/merge"] = pull(state="MERGED")
        self.answers["POST", f"{PULLS}/12/approve"] = {}
        self.answers["PUT", f"{PULLS}/12"] = pull()
        shown = self.talk([("What merge method", "squ\r"), ("Merge pull request", "y\n")], "pr", "merge", "12")
        self.assertIn("? What merge method would you like to use? Squash and merge\r\n", shown)
        self.assertEqual(self.body()["merge_strategy"], "squash")
        self.talk([("What kind of review", DOWN + "\r"), ("Write a review body?", "\n")], "pr", "review", "12")
        self.assertEqual(self.last()["path"], f"{PULLS}/12/approve")
        self.talk([("like to edit?", " \r"), ("Title (Fix the cart)", "New\n")], "pr", "edit", "12")
        self.assertEqual(self.body()["title"], "New")
        self.answers["GET", PULLS] = {"values": []}
        self.answers["POST", PULLS] = (201, pull(13))
        asked = [("Creating pull request for feature into main", ""), ("Title", "T\n"), ("Edit the description?", "\n")]
        self.talk([*asked, ("What's next?", f"{DOWN}\r")], "pr", "create", "-H", "feature")
        self.assertEqual((self.body()["title"], self.body()["draft"]), ("T", True))
        seen = len(self.server.seen)
        self.talk([*asked, ("What's next?", f"{UP}\r")], "pr", "create", "-H", "feature", code=2)
        self.assertNotIn("POST", {s["method"] for s in self.server.seen[seen:]})

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_recover_what_was_typed(self):
        self.answers["GET", PULLS] = {"values": []}
        self.answers["POST", PULLS] = (500, {"error": {"message": "Out of order"}})
        asked = [("Edit the description?", "\n"), ("What's next?", "\r")]
        shown = self.talk([("Title", "Typed\n"), *asked], "pr", "create", "-H", "feature", "--close-source-branch", code=1)
        saved = re.search(r"To restore: bb pr create --recover (\S+)", shown)[1]
        self.addCleanup(shutil.rmtree, pathlib.Path(saved).parent)
        self.assertIn("only supported when running interactively", self.bb("pr", "create", "--recover", saved, code=1).stderr)
        self.answers["POST", PULLS] = (201, pull(13))
        self.talk([("Title (Typed)", "\n"), *asked], "pr", "create", "--recover", saved)
        self.assertEqual((self.body()["title"], self.body()["source"], self.body()["close_source_branch"]), ("Typed", {"branch": {"name": "feature"}}, True))
        self.assertNotIn("To restore", self.talk([("Title", "T\n"), asked[0], ("What's next?", f"{UP}\r")], "pr", "create", "-H", "feature", code=2))

    def test_merge_deletes_the_local_branch(self):
        self.commit("Start", "main")
        self.commit("One", "feature")
        self.answers["POST", f"{PULLS}/12/merge"] = pull(state="MERGED")
        done = self.bb("pr", "merge", "12", "-m", "-d")
        self.assertIs(self.body()["close_source_branch"], True)
        self.assertIn("Deleted local branch feature and switched to branch main", done.stderr)
        self.assertEqual(self.git("branch", "--format=%(refname:short)"), "main")

    def test_close(self):
        self.answers["POST", f"{PULLS}/12/decline"] = pull(state="DECLINED")
        self.answers["POST", f"{PULLS}/12/comments"] = (201, {"id": 9})
        self.answers["DELETE", "/repositories/acme/shop/refs/branches/feature"] = (204, None)
        done = self.bb("pr", "close", "12", "-c", "bye", "-d")
        self.assertIn("✓ Closed pull request acme/shop#12 (Fix the cart)", done.stderr)
        self.assertEqual([(s["method"], s["path"].rsplit("/", 1)[1]) for s in self.server.seen[-3:]],
                         [("POST", "comments"), ("POST", "decline"), ("DELETE", "feature")])
        self.answers["GET", f"{PULLS}/12"] = pull(state="MERGED")
        self.assertIn("can't be closed because it was already merged", self.bb("pr", "close", "12", code=1).stderr)

    def test_comment(self):
        self.answers["POST", f"{PULLS}/12/comments"] = (201, {"id": 9})
        self.assertEqual(self.bb("pr", "comment", "12", "-b", "hi").stdout, "https://bitbucket.org/acme/shop/pull-requests/12#comment-9\n")
        self.assertEqual(self.body(), {"content": {"raw": "hi"}})
        self.answers["GET", f"{PULLS}/12/comments"] = {"values": [{"id": 5, "user": ANA}, {"id": 6, "user": ANA, "deleted": True}, {"id": 7, "user": BO}]}
        self.answers["PUT", f"{PULLS}/12/comments/5"] = {"id": 5}
        self.assertIn("#comment-5", self.bb("pr", "comment", "12", "--edit-last", "-b", "new").stdout)
        self.answers["DELETE", f"{PULLS}/12/comments/5"] = (204, None)
        self.assertIn("--yes", self.bb("pr", "comment", "12", "--delete-last", code=1).stderr)
        self.bb("pr", "comment", "12", "--delete-last", "--yes")
        self.assertEqual(self.last()["method"], "DELETE")

    def test_review(self):
        self.answers["POST", f"{PULLS}/12/approve"] = {"approved": True}
        self.answers["POST", f"{PULLS}/12/comments"] = (201, {"id": 9})
        self.assertIn("✓ Approved pull request acme/shop#12", self.bb("pr", "review", "12", "-a", "-b", "nice").stderr)
        self.assertEqual([s["path"].rsplit("/", 1)[1] for s in self.server.seen[-2:]], ["approve", "comments"])
        self.assertIn("body cannot be blank for request-changes review", self.bb("pr", "review", "12", "-r", code=1).stderr)

    def upstream(self):
        """A bare repository that git reaches at Ana's address over ssh and at Bo's over https."""
        bare = self.home / "bare.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.repo), str(bare)], env=self.env, check=True, capture_output=True)
        self.serve_over_ssh(bare)
        self.git("config", "--global", f"url.{bare.as_uri()}.insteadOf", "https://bitbucket.org/bo/shop.git")

    def test_checkout(self):
        self.commit("Start", "main")
        tip = self.commit("One", "feature")
        self.upstream()
        self.git("checkout", "-q", "main")
        self.git("branch", "-D", "feature")
        self.bb("pr", "checkout", "12")
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("config", "branch.feature.merge")), (tip, "refs/heads/feature"))
        self.git("checkout", "-q", "main")
        away = self.home / "away"
        self.bb("pr", "checkout", "12", "--worktree", str(away), "-b", "apart")
        self.assertEqual((self.git("-C", str(away), "rev-parse", "HEAD"), self.git("branch", "--show-current")), (tip, "main"))
        self.bb("pr", "checkout", "12", "--worktree", str(self.home / "again"), "--detach")
        self.assertIn("invalid worktree path", self.bb("pr", "checkout", "12", "--worktree=--force", code=1).stderr)
        self.answers["GET", f"{PULLS}/12"] = pull(source="bo/shop")
        self.bb("pr", "co", "12", "-b", "theirs")
        self.assertEqual((self.git("branch", "--show-current"), self.git("rev-parse", "HEAD")), ("theirs", tip))
        self.assertEqual(self.git("config", "branch.theirs.remote"), "https://bitbucket.org/bo/shop.git")
        self.answers["GET", f"{PULLS}/12"] = pull(head="--upload-pack=evil")
        self.assertIn("invalid branch name", self.bb("pr", "checkout", "12", code=1).stderr)
        self.answers["GET", f"{PULLS}/12"] = pull()
        self.assertIn("invalid branch name", self.bb("pr", "checkout", "12", "-b", "-evil", code=1).stderr)

    def test_missing_commands_say_what_to_do(self):
        for command in ("reopen", "revert", "update-branch", "lock"):
            self.assertIn("Instead, ", self.bb("pr", command, "12", code=1).stderr)


REPO = "/repositories/acme/shop"


def repository(name="acme/shop", **more):
    return {
        "uuid": "{r}", "full_name": name, "name": name.split("/")[1], "description": "A shop", "is_private": True, "size": 4096,
        "created_on": "2026-01-01T00:00:00+00:00", "updated_on": "2026-03-10T14:00:00+02:00", "language": "python", "website": "",
        "mainbranch": {"name": "main"}, "owner": {"uuid": "{w}"}, "has_wiki": True, "has_issues": False, "parent": None, **more,
    }


class Repos(Work):
    def setUp(self):
        super().setUp()
        self.answers["GET", REPO] = repository()
        self.answers["GET", "/repositories/acme"] = {"values": [repository(), repository("acme/fork", is_private=False, parent=repository())], "size": 7}
        self.answers["GET", "/user/workspaces"] = {"values": [{"workspace": {"slug": "acme"}}]}
        self.answers["GET", f"{REPO}/refs/branches/main"] = {"target": {"hash": FULL}, "merge_strategies": ["merge_commit", "squash"]}

    def test_list(self):
        done = self.bb("repo", "list")
        self.assertEqual(done.stdout, "acme/shop\tA shop\tprivate\t2026-03-10T12:00:00Z\nacme/fork\tA shop\tpublic, fork\t2026-03-10T12:00:00Z\n")
        self.assertNotIn("q", self.last()["query"])
        self.bb("repo", "ls", "acme", "--visibility", "private", "--source", "-l", "Python", "-L", "5")
        self.assertEqual(self.last()["query"]["q"], ['is_private = true AND language = "python" AND parent = null'])
        self.assertIn("only one of `--source` or `--fork`", self.bb("repo", "list", "--source", "--fork", code=1).stderr)
        self.answers["GET", "/user/workspaces"] = {"values": [{"workspace": {"slug": "acme"}}, {"workspace": {"slug": "beta"}}]}
        self.assertIn("several workspaces (acme, beta)", self.bb("repo", "list", code=1).stderr)
        self.env["BB_WORKSPACE"] = "acme"
        self.bb("repo", "list")

    def test_every_json_field_works(self):
        self.answers["GET", f"{REPO}/forks"] = {"values": [], "size": 4}
        table = (ROOT / "src/cli/command_table.blood").read_text(encoding="utf-8")
        fields = table.split("\nC\trepo view\t")[1].split("\nJ\t")[1].split("\n")[0]
        got = json.loads(self.bb("repo", "view", "--json", fields).stdout)
        self.assertEqual(sorted(got), sorted(fields.split(",")))
        self.assertEqual((got["forkCount"], got["pullRequests"], got["visibility"], got["diskUsage"]), (4, {"totalCount": 1}, "PRIVATE", 4))
        self.assertEqual((got["mergeCommitAllowed"], got["squashMergeAllowed"], got["rebaseMergeAllowed"]), (True, True, False))

    def test_view(self):
        self.answers["GET", f"{REPO}/src/{FULL}/"] = {"values": [{"path": "a.txt"}, {"path": "README.md"}]}
        self.answers["GET", f"{REPO}/src/{FULL}/README.md"] = (200, b"# Shop\n", "text/plain")
        shown = "name:\tacme/shop\ndescription:\tA shop\n--\n# Shop\n\n"
        for name in ([], ["acme/shop"], ["shop"], ["https://bitbucket.org/acme/shop"]):
            self.assertEqual(self.bb("repo", "view", *name).stdout, shown, name)

    def test_read_dir(self):
        self.answers["GET", f"{REPO}/src/{FULL}/lib/"] = {"pagelen": 100, "values": [
            {"type": "commit_directory", "path": "lib/x"}, {"type": "commit_file", "path": "lib/run", "size": 9, "attributes": ["executable"]},
            {"type": "commit_file", "path": "lib/a b", "size": 3, "attributes": []}]}
        self.assertEqual(self.bb("repo", "read-dir", "lib").stdout, "dir\tx\t040000\t0\nfile\trun\t100755\t9\nfile\ta b\t100644\t3\n")
        self.assertEqual(len([s for s in self.server.seen if s["path"] == f"{REPO}/src/{FULL}/lib/"]), 1, "first page isn't fetched twice")
        self.assertEqual(self.bb("repo", "read-dir", "lib", "--json", "name,type", "-q", ".entries[0].type").stdout, "dir\n")

    def test_read_file(self):
        path = ("GET", f"{REPO}/src/{FULL}/lib/a%20b")
        self.answers[path] = (200, b"hello\n", "text/plain")
        self.assertEqual(self.bb("repo", "read-file", "lib/a b").stdout, "hello\n")
        self.answers["GET", f"{REPO}/src/{FULL}/cfg.json"] = (200, b'{"pagelen": 10, "values": [1]}', "application/json")
        self.assertEqual(self.bb("repo", "read-file", "cfg.json").stdout, '{"pagelen": 10, "values": [1]}')
        self.assertEqual(json.loads(self.bb("repo", "read-file", "lib/a b", "--json", "content,size,name").stdout), {"content": "aGVsbG8K", "name": "a b", "size": 6})
        self.bb("repo", "read-file", "lib/a b", "-o", ".")
        self.assertEqual((self.repo / "a b").read_bytes(), b"hello\n")
        self.assertIn("already exists", self.bb("repo", "read-file", "lib/a b", "-o", "a b", code=1).stderr)
        self.bb("repo", "read-file", "lib/a b", "-o", "new/deep/")
        self.assertTrue((self.repo / "new/deep/a b").exists())
        if sys.platform != "win32":
            (self.repo / "link").symlink_to("elsewhere")
            self.assertIn("symlink", self.bb("repo", "read-file", "lib/a b", "-o", "link", "--clobber", code=1).stderr)
            (self.repo / "way").symlink_to("new")
            self.assertIn("symlink", self.bb("repo", "read-file", "lib/a b", "-o", "way/", code=1).stderr)
        self.answers[path] = (200, b"x\x1b[2J", "text/plain")
        self.assertIn("escape sequences", self.bb("repo", "read-file", "lib/a b", code=1).stderr)
        self.bb("repo", "read-file", "lib/a b", "-o", "a b", "--clobber")
        self.assertEqual((self.repo / "a b").read_bytes(), b"x\x1b[2J")

    def test_read_at_a_tag(self):
        self.answers["GET", f"{REPO}/refs/tags/v1%2F0"] = {"target": {"hash": SHORT}}
        self.answers["GET", f"{REPO}/src/{SHORT}/a"] = (200, b"old\n", "text/plain")
        self.assertEqual(self.bb("repo", "read-file", "a", "--ref", "v1/0").stdout, "old\n")

    def test_create(self):
        self.answers["POST", "/repositories/acme/my-shop"] = repository("acme/my-shop")
        self.answers["POST", "/repositories/acme/my-shop/src"] = (201, None)
        self.assertEqual(self.bb("repo", "create", "acme/My Shop", "--private", "-d", "Hi").stdout, "https://bitbucket.org/acme/my-shop\n")
        self.assertEqual(self.body(), {"scm": "git", "name": "My Shop", "is_private": True, "description": "Hi"})
        self.bb("repo", "create", "My Shop", "--public", "--add-readme")
        self.assertEqual(urllib.parse.parse_qs(self.last()["body"]),
                         {"message": ["Initial commit"], "branch": ["main"], "/README.md": ["# My Shop\n"]})
        self.assertIn("`--public`, `--private`", self.bb("repo", "create", "x", code=1).stderr)
        self.assertIn("public or private", self.bb("repo", "create", "x", "--internal", code=1).stderr)

    def test_create_from_a_folder(self):
        self.answers["POST", "/repositories/acme/new"] = repository("acme/new")
        self.assertIn("no commits found", self.bb("repo", "create", "new", "--private", "-s", ".", "--push", code=1).stderr)
        self.assertEqual(len(self.server.seen), 0)
        self.commit("Start", "main")
        self.reach("acme/new")
        self.bb("repo", "create", "new", "--private", "-s", ".", "--remote", "bitbucket", "--push")
        self.assertEqual(self.git("config", "remote.bitbucket.url"), "https://bitbucket.org/acme/new.git")
        self.assertEqual(self.git("rev-parse", "bitbucket/main"), self.git("rev-parse", "HEAD"))

    def reach(self, name):
        """Makes git find a copy of this folder's commits at `name`'s address."""
        bare = self.home / f"{name.replace('/', '-')}.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.repo), str(bare)], env=self.env, check=True, capture_output=True)
        self.git("config", "--global", f"url.{bare.as_uri()}.insteadOf", f"https://bitbucket.org/{name}.git")
        return bare

    def test_clone(self):
        self.commit("Start", "main")
        self.reach("acme/shop")
        self.bb("repo", "clone", "shop", "copy", "--", "--depth", "1")
        self.assertEqual(self.git("-C", "copy", "config", "remote.origin.url"), "https://bitbucket.org/acme/shop.git")
        self.reach("acme/fork")
        self.answers["GET", "/repositories/acme/fork"] = repository("acme/fork", parent=repository())
        self.bb("repo", "clone", "acme/fork")
        self.assertEqual(self.git("-C", "fork", "config", "remote.upstream.bb-resolved"), "base")
        self.assertEqual(self.git("-C", "fork", "rev-parse", "upstream/main"), self.git("rev-parse", "HEAD"))

    def test_fork(self):
        self.answers["POST", f"{REPO}/forks"] = (201, repository("beta/shop", parent=repository()))
        self.assertEqual(self.bb("repo", "fork", "--org", "beta", "--remote").stdout, "https://bitbucket.org/beta/shop\n")
        self.assertEqual(self.body(), {"workspace": {"slug": "beta"}})
        self.assertEqual((self.git("config", "remote.origin.url"), self.git("config", "remote.upstream.url")),
                         ("https://bitbucket.org/beta/shop.git", "https://bitbucket.org/acme/shop.git"))
        self.answers["POST", f"{REPO}/forks"] = (400, {"error": {"message": "Repository with this Slug and Owner already exists."}})
        self.answers["GET", "/repositories/beta/shop"] = repository("beta/shop", parent=repository())
        self.assertEqual(self.bb("repo", "fork", "acme/shop", "--org", "beta").stderr, "beta/shop already exists\n")
        self.answers["GET", "/repositories/beta/shop"] = repository("beta/shop")
        self.assertIn("already exists. (HTTP 400)", self.bb("repo", "fork", "acme/shop", "--org", "beta", code=1).stderr)

    def test_edit(self):
        self.answers["PUT", REPO] = repository()
        self.bb("repo", "edit", "-d", "New", "--default-branch", "dev", "--enable-wiki=false")
        self.assertEqual(self.body(), {"description": "New", "mainbranch": {"type": "branch", "name": "dev"}, "has_wiki": False})
        self.assertIn("requires --accept-visibility-change-consequences", self.bb("repo", "edit", "--visibility", "public", code=1).stderr)
        self.assertIn("no topics", self.bb("repo", "edit", "--add-topic", "x", code=1).stderr)
        seen = len(self.server.seen)
        self.bb("repo", "edit", "acme/typo", "-d", "x", code=1)
        self.assertEqual([s["method"] for s in self.server.seen[seen:]], ["GET"])

    def test_rename(self):
        self.answers["PUT", REPO] = repository("acme/store")
        self.assertIn("--yes required", self.bb("repo", "rename", "store", code=1).stderr)
        self.bb("repo", "rename", "store", "--yes")
        self.assertEqual((self.body(), self.git("config", "remote.origin.url")), ({"name": "store"}, "https://bitbucket.org/acme/store.git"))

    def test_delete(self):
        self.answers["DELETE", REPO] = (204, None)
        self.assertIn("--yes required", self.bb("repo", "delete", "acme/shop", code=1).stderr)
        self.assertIn("cannot non-interactively delete current repository", self.bb("repo", "delete", "--yes", code=1).stderr)
        self.assertEqual(len(self.server.seen), 0)
        self.bb("repo", "delete", "acme/shop", "--yes")
        self.assertEqual(self.last()["method"], "DELETE")

    def test_set_default(self):
        self.git("remote", "add", "fork", "git@bitbucket.org:bo/shop.git")
        self.assertIn("No default remote repository", self.bb("repo", "set-default", "--view").stderr)
        self.bb("repo", "set-default", "bo/shop")
        self.assertEqual(self.bb("repo", "set-default", "-v").stdout, "bo/shop\n")
        self.bb("repo", "set-default", "origin")
        self.assertEqual(self.bb("repo", "set-default", "-v").stdout, "acme/shop\n")
        self.bb("repo", "set-default", "--unset")
        self.assertEqual(self.bb("repo", "set-default", "-v").stdout, "")
        self.assertIn("does not correspond to any git remotes", self.bb("repo", "set-default", "x/y", code=1).stderr)

    def test_sync(self):
        self.commit("Start", "main")
        old = self.git("rev-parse", "HEAD")
        tip = self.commit("Two")
        bare = self.home / "bare.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.repo), str(bare)], env=self.env, check=True, capture_output=True)
        self.serve_over_ssh(bare)
        self.git("reset", "-q", "--hard", old)
        self.bb("repo", "sync")
        self.assertEqual(self.git("rev-parse", "HEAD"), tip)
        self.assertIn("invalid branch name", self.bb("repo", "sync", "-b", "-evil", code=1).stderr)
        self.assertIn("invalid remote name", self.bb("repo", "fork", "--remote-name", "-evil", code=1).stderr)
        self.git("reset", "-q", "--hard", old)
        self.commit("Other")
        self.assertIn("diverging changes", self.bb("repo", "sync", code=1).stderr)
        (self.repo / "dirty").write_text("x")
        self.assertIn("uncommitted/untracked", self.bb("repo", "sync", "--force", code=1).stderr)
        (self.repo / "dirty").unlink()
        self.bb("repo", "sync", "--force")
        self.assertEqual(self.git("rev-parse", "HEAD"), tip)
        self.git("checkout", "-q", "-b", "other")
        self.git("branch", "-f", "main", old)
        self.bb("repo", "sync", "-b", "main")
        self.assertEqual((self.git("rev-parse", "main"), self.git("branch", "--show-current")), (tip, "other"))

    def test_deploy_keys(self):
        key = {"id": 3, "label": "ci", "key": "ssh-ed25519 AAAA", "added_on": "2026-03-10T12:00:00+00:00"}
        self.answers["GET", f"{REPO}/deploy-keys"] = {"values": [key]}
        self.answers["POST", f"{REPO}/deploy-keys"] = key
        self.answers["DELETE", f"{REPO}/deploy-keys/3"] = (204, None)
        self.assertEqual(self.bb("repo", "deploy-key", "list").stdout, "3\tci\tread-only\tssh-ed25519 AAAA\t2026-03-10T12:00:00Z\n")
        self.bb("repo", "deploy-key", "add", "-", "-t", "ci", stdin="ssh-ed25519 AAAA\n")
        self.assertEqual(self.body(), {"key": "ssh-ed25519 AAAA", "label": "ci"})
        seen = len(self.server.seen)
        self.assertIn("private key", self.bb("repo", "deploy-key", "add", "-", stdin="-----BEGIN OPENSSH PRIVATE KEY-----", code=1).stderr)
        self.assertIn("can only read", self.bb("repo", "deploy-key", "add", "-", "-w", stdin="x", code=1).stderr)
        self.assertEqual(len(self.server.seen), seen)
        self.bb("repo", "deploy-key", "delete", "3")

    def test_missing_commands_say_what_to_do(self):
        for command in ("archive", "unarchive", "autolink", "gitignore", "license"):
            self.assertIn("Instead, ", self.bb("repo", command, "list", code=1).stderr)


def pipeline(number=42, state="SUCCESSFUL", kind="default", pattern=None, **more):
    result = {"name": "COMPLETED", "result": {"name": state}} if state.isupper() else {"name": "IN_PROGRESS", "stage": {"name": "RUNNING"}}
    return {
        "uuid": f"{{p{number}}}", "build_number": number, "created_on": "2026-03-10T12:00:00.123Z",
        "completed_on": "2026-03-10T12:01:05.123Z" if state.isupper() else None, "state": result, "trigger": {"type": "pipeline_trigger_push"},
        "target": {"type": "pipeline_ref_target", "ref_type": "branch", "ref_name": "main", "commit": {"hash": FULL},
                   "selector": {"type": kind, "pattern": pattern}}, **more,
    }


def step(name, state="SUCCESSFUL"):
    return {"uuid": f"{{{name}}}", "name": name, "state": {"name": "COMPLETED", "result": {"name": state}}, "started_on": "2026-03-10T12:00:00Z",
            "completed_on": "2026-03-10T12:00:30Z", "script_commands": [{"name": "make"}]}


YAML = b"""pipelines:
  default:
    - step: {script: [make]}
  custom:
    deploy:
      - step: {script: [ship]}
    "main":
      - step: {script: [ship]}
  branches:
    main:
      - step: {script: [make]}
"""


class Pipelines(Work):
    def setUp(self):
        super().setUp()
        self.answers["GET", f"{REPO}/pipelines"] = {"values": [pipeline(43, "running", "custom", "deploy"), pipeline(42, "FAILED")], "size": 9}
        self.answers["GET", f"{REPO}/pipelines/42"] = pipeline(42, "FAILED")
        self.answers["GET", f"{REPO}/pipelines/%7Bp42%7D/steps"] = {"values": [step("Build"), step("Test", "FAILED")]}
        self.answers["GET", f"{REPO}/commits"] = {"values": [{"hash": FULL, "message": "Fix the cart\n\nwhy"}]}
        self.answers["GET", f"{REPO}/commit/{FULL}"] = {"hash": FULL, "message": "Fix the cart\n\nwhy"}
        self.answers["GET", f"{REPO}/refs/branches/main"] = {"target": {"hash": FULL}}
        self.answers["GET", f"{REPO}/src/{FULL}/bitbucket-pipelines.yml"] = (200, YAML, "text/plain")
        self.answers["GET", f"{REPO}/pipelines_config"] = {"enabled": True}

    def test_run_list(self):
        lines = self.bb("run", "list").stdout.splitlines()
        self.assertTrue(lines[0].startswith("in_progress\t\tFix the cart\tcustom: deploy\tmain\tpush\t43\t"), lines[0])
        self.assertEqual(lines[1], "completed\tfailure\tFix the cart\tdefault\tmain\tpush\t42\t1m5s\t2026-03-10T12:00:00Z")

    def test_run_list_filters(self):
        def query(*flags):
            self.bb("run", "list", *flags)
            return [s for s in self.server.seen if s["path"].endswith("/pipelines")][-1]["query"]
        self.assertEqual(query("-b", "dev", "-s", "failure", "-L", "5"),
                         {"sort": ["-created_on"], "pagelen": ["5"], "target.branch": ["dev"], "status": ["FAILED"]})
        got = query("-w", "deploy", "-e", "workflow_dispatch", "-u", "@me")
        self.assertEqual((got["target.selector.type"], got["target.selector.pattern"], got["trigger_type"], got["creator.uuid"]),
                         (["CUSTOM"], ["deploy"], ["MANUAL"], ["{ana}"]))
        self.assertIn("could be any of these: branches: main, custom: main", self.bb("run", "list", "-w", "main", code=1).stderr)
        self.assertIn("could not find any workflows named nope", self.bb("run", "list", "-w", "nope", code=1).stderr)
        self.assertIn("range of dates", self.bb("run", "list", "--created", "2026-01-01", code=1).stderr)

    def test_every_json_field_works(self):
        table = (ROOT / "src/cli/command_table.blood").read_text(encoding="utf-8")
        fields = table.split("\nC\tpipeline view\t")[1].split("\nJ\t")[1].split("\n")[0]
        got = json.loads(self.bb("run", "view", "42", "--json", fields).stdout)
        self.assertEqual(sorted(got), sorted(fields.split(",")))
        self.assertEqual((got["databaseId"], got["conclusion"], got["displayTitle"], got["updatedAt"]), (42, "failure", "Fix the cart", "2026-03-10T12:01:05Z"))
        self.assertEqual([(j["databaseId"], j["name"], j["conclusion"]) for j in got["jobs"]], [(42001, "Build", "success"), (42002, "Test", "failure")])

    def test_run_view(self):
        shown = self.bb("run", "view", "42").stdout
        self.assertTrue(shown.startswith("\nX main default · 42\nTriggered via push about "), shown)
        self.assertIn("\n\nJOBS\n✓ Build in 30s (ID 42001)\nX Test in 30s (ID 42002)\n    make\n\nTo see what failed, try: bb pipeline view 42 --log-failed\n", shown)
        self.assertIn("✓ Build in 30s (ID 42001)\n    make\n", self.bb("run", "view", "--job", "42001").stdout)
        self.bb("run", "view", "42", "--exit-status", code=1)
        self.bb("run", "view", "--job", "42001", "--exit-status")
        self.assertIn("Could not find any pipeline with ID 7", self.bb("run", "view", "7", code=1).stderr)
        self.assertIn("pipeline ID required", self.bb("run", "view", code=1).stderr)

    def test_a_mistake_in_the_yaml(self):
        self.answers["GET", f"{REPO}/pipelines/42"] = {
            **pipeline(42), "state": {"name": "COMPLETED", "result": {"name": "ERROR", "error": {"message": "Bad YAML"}}}}
        self.answers["GET", f"{REPO}/pipelines/%7Bp42%7D/steps"] = {"values": []}
        self.assertIn("workflow file issue.\nBad YAML\n", self.bb("run", "view", "42").stdout)

    def test_run_logs(self):
        self.answers["GET", f"{REPO}/pipelines/%7Bp42%7D/steps/%7BBuild%7D/log"] = (200, b"+ make\nok\n", "application/octet-stream")
        self.answers["GET", f"{REPO}/pipelines/%7Bp42%7D/steps/%7BTest%7D/log"] = (307, None, "text/plain", [("Location", f"{self.base}/repositories/acme/shop/downloads/log")])
        self.answers["GET", f"{REPO}/downloads/log"] = (200, b"boom\n", "text/plain")
        self.assertEqual(self.bb("run", "view", "42", "--log").stdout, "Build\tUNKNOWN STEP\t+ make\nBuild\tUNKNOWN STEP\tok\nTest\tUNKNOWN STEP\tboom\n")
        self.assertEqual(self.bb("run", "view", "42", "--log-failed").stdout, "Test\tUNKNOWN STEP\tboom\n")
        self.answers["GET", f"{REPO}/pipelines/42"] = pipeline(42, "running")
        self.assertIn("pipeline 42 is still in progress", self.bb("run", "view", "42", "--log", code=1).stderr)

    def test_run_watch(self):
        states = iter(["running", "running", "FAILED"])
        self.answers["GET", f"{REPO}/pipelines/42"] = lambda _: pipeline(42, next(states))
        done = self.bb("run", "watch", "42", "-i", "1", "--exit-status", code=1)
        self.assertEqual(done.stdout.count("JOBS"), 1)
        self.answers["GET", f"{REPO}/pipelines/42"] = pipeline(42)
        self.assertEqual(self.bb("run", "watch", "42").stdout, "Pipeline default (42) has already completed with 'success'\n")

    def test_run_cancel_and_rerun(self):
        self.answers["POST", f"{REPO}/pipelines/%7Bp42%7D/stopPipeline"] = (204, None)
        self.assertIn("that is completed", self.bb("run", "cancel", "42", code=1).stderr)
        self.answers["POST", f"{REPO}/pipelines"] = (201, pipeline(44))
        self.bb("run", "rerun", "42")
        self.assertEqual(self.body(), {"target": pipeline()["target"]})
        self.answers["GET", f"{REPO}/pipelines/42"] = pipeline(42, "FAILED", variables=[{"key": "KEY", "secured": True}])
        self.assertIn("KEY", self.bb("run", "rerun", "42", code=1).stderr)
        self.answers["GET", f"{REPO}/pipelines/42"] = pipeline(42, "running")
        self.assertEqual(self.bb("run", "cancel", "42").stdout, "✓ Request to cancel pipeline 42 submitted.\n")
        self.assertIn("still in progress", self.bb("run", "rerun", "42", code=1).stderr)

    def test_workflow_list_and_view(self):
        self.assertEqual(self.bb("workflow", "list").stdout, "default\tactive\tdefault\nbranches: main\tactive\tbranches: main\n"
                         "custom: deploy\tactive\tcustom: deploy\ncustom: main\tactive\tcustom: main\n")
        self.assertIn("custom: deploy - bitbucket-pipelines.yml\nID: custom: deploy\n\nTotal runs 9\nRecent runs\n", self.bb("workflow", "view", "deploy").stdout)
        self.assertEqual(self.bb("workflow", "view", "deploy", "--yaml").stdout, YAML.decode())
        self.answers["GET", f"{REPO}/pipelines_config"] = {"enabled": False}
        self.assertEqual(self.bb("workflow", "list").stdout, "")
        self.assertIn("default\tdisabled_manually\t", self.bb("workflow", "list", "--all").stdout)

    def test_workflow_run(self):
        self.answers["POST", f"{REPO}/pipelines"] = (201, pipeline(44))
        (self.repo / "note").write_text("from a file")
        self.assertEqual(self.bb("workflow", "run", "deploy", "-f", "A=@note", "-F", "B=@note").stdout, "https://bitbucket.org/acme/shop/pipelines/results/44\n")
        self.assertEqual(self.body(), {
            "target": {"type": "pipeline_ref_target", "ref_type": "branch", "ref_name": "main", "selector": {"type": "custom", "pattern": "deploy"}},
            "variables": [{"key": "A", "value": "@note"}, {"key": "B", "value": "from a file"}]})
        self.bb("workflow", "run", "default", "--json", stdin='{"N": 1}')
        self.assertEqual((self.body()["target"]["selector"], self.body()["variables"]), ({"type": "default"}, [{"key": "N", "value": "1"}]))
        self.answers["GET", f"{REPO}/refs/tags/v1"] = {"target": {"hash": FULL}}
        self.bb("workflow", "run", "deploy", "--ref", "v1")
        self.assertEqual(self.body()["target"]["ref_type"], "tag")
        self.answers["GET", f"{REPO}/refs/branches/main"] = (500, {"error": {"message": "Boom"}})
        self.assertIn("Boom (HTTP 500)", self.bb("workflow", "run", "deploy", code=1).stderr)

    def test_workflow_switch(self):
        self.answers["PUT", f"{REPO}/pipelines_config"] = {"enabled": False}
        self.assertIn("for the whole repository", self.bb("workflow", "disable", "deploy", code=1).stderr)
        self.assertEqual(self.server.seen, [])
        self.bb("workflow", "disable", "bitbucket-pipelines.yml")
        self.assertEqual(self.body(), {"enabled": False})

    def test_caches(self):
        path = f"{REPO}/pipelines-config/caches"
        self.answers["GET", path] = {"values": [
            {"uuid": "{c1}", "name": "node", "file_size_bytes": 2048, "created_on": "2026-03-10T12:00:00Z"},
            {"uuid": "{c2}", "name": "pip", "file_size_bytes": 5, "created_on": "2026-03-11T12:00:00Z"}]}
        self.assertEqual(self.bb("cache", "list").stdout, "{c2}\tpip\t5 B\t2026-03-11T12:00:00Z\t\n{c1}\tnode\t2.00 KiB\t2026-03-10T12:00:00Z\t\n")
        self.assertEqual(self.bb("cache", "list", "-S", "size_in_bytes", "-k", "n", "--json", "id,sizeInBytes").stdout, '[{"id":"{c1}","sizeInBytes":2048}]\n')
        for uuid in ("c1", "c2"):
            self.answers["DELETE", f"{path}/%7B{uuid}%7D"] = (204, None)
        self.bb("cache", "delete", "node")
        self.assertEqual(self.last()["path"].rsplit("/", 1)[1], "%7Bc1%7D")
        self.assertIn("Could not find a cache", self.bb("cache", "delete", "nope", code=1).stderr)
        self.bb("cache", "delete", "--all")
        self.answers["GET", path] = {"values": []}
        self.assertIn("No caches to delete", self.bb("cache", "delete", "--all", code=1).stderr)
        self.bb("cache", "delete", "--all", "--succeed-on-no-caches")

    def test_variables_and_secrets(self):
        path = f"{REPO}/pipelines_config/variables"
        self.answers["GET", path] = {"values": [{"uuid": "{v1}", "key": "REGION", "value": "eu", "secured": False}, {"uuid": "{v2}", "key": "KEY", "secured": True}]}
        self.answers["POST", path] = self.answers["PUT", f"{path}/%7Bv1%7D"] = self.answers["PUT", f"{path}/%7Bv2%7D"] = {}
        self.assertEqual(self.bb("variable", "list").stdout, "REGION\teu\t\n")
        self.assertEqual(self.bb("secret", "list").stdout, "KEY\t\n")
        self.assertEqual(self.bb("variable", "get", "REGION").stdout, "eu\n")
        self.assertIn("variable KEY was not found", self.bb("variable", "get", "KEY", code=1).stderr)
        self.bb("variable", "set", "REGION", "-b", "us")
        self.assertEqual((self.last()["method"], self.body()), ("PUT", {"key": "REGION", "value": "us", "secured": False}))
        self.bb("variable", "set", "REGION", "-b", "", stdin="ignored\n")
        self.assertEqual((self.last()["method"], self.body()), ("PUT", {"key": "REGION", "value": "", "secured": False}))
        self.assertIn("KEY is a secret", self.bb("variable", "set", "KEY", "-b", "x", code=1).stderr)
        self.bb("secret", "set", "NEW", stdin="s3cret\n")
        self.assertEqual((self.last()["method"], self.body()), ("POST", {"key": "NEW", "value": "s3cret", "secured": True}))
        self.bb("secret", "set", "-f", "-", stdin="A=1\nB='two $x'\n")
        self.assertEqual(self.body(), {"key": "B", "value": "two $x", "secured": True})
        self.assertIn("can't name a variable", self.bb("variable", "set", "a-b", "-b", "x", code=1).stderr)
        self.answers["DELETE", f"{path}/%7Bv2%7D"] = (204, None)
        self.assertIn("has none by that name", self.bb("variable", "delete", "KEY", code=1).stderr)
        self.bb("secret", "delete", "KEY")

    def test_variables_elsewhere(self):
        self.answers["GET", f"{REPO}/environments"] = {"values": [{"uuid": "{e1}", "name": "Production"}]}
        self.answers["GET", f"{REPO}/deployments_config/environments/%7Be1%7D/variables"] = {"values": [{"uuid": "{v}", "key": "A", "value": "1"}]}
        self.answers["GET", "/workspaces/acme/pipelines-config/variables"] = {"values": [{"uuid": "{v}", "key": "W", "value": "2"}]}
        self.assertEqual(self.bb("variable", "list", "-e", "production").stdout, "A\t1\t\n")
        self.assertEqual(self.bb("variable", "list", "-o", "acme").stdout, "W\t2\t\n")
        self.assertIn('no environment called "x"; it has: Production', self.bb("variable", "list", "-e", "x", code=1).stderr)

    def test_missing_commands_say_what_to_do(self):
        for command in ("delete", "download"):
            self.assertIn("Instead, ", self.bb("run", command, "42", code=1).stderr)


JIRA = "/jira/rest/api/2"


def person(name, uuid):
    return {"accountId": uuid, "displayName": name}


def issue(number=12, status="new", **fields):
    names = {"new": "To Do", "done": "Done"}
    return {"id": str(number), "key": f"SHOP-{number}", "fields": {
        "summary": "Cart: it's broken!", "description": "Steps\n# one", "status": {"name": names[status], "statusCategory": {"key": status}},
        "reporter": person("Ana Pop", "a1"), "assignee": person("Bo Li", "b1"), "labels": ["bug", "ui"], "resolution": None, "resolutiondate": None,
        "priority": {"name": "High"}, "duedate": "2026-12-31",
        "created": "2026-03-10T14:00:00.000+0200", "updated": "2026-03-11T12:00:00.000+0000", "fixVersions": [{"name": "1.0"}],
        "issuetype": {"id": "3", "name": "Task", "hierarchyLevel": 0}, "parent": {"key": "SHOP-1", "fields": {"summary": "Epic", "status": {"statusCategory": {"key": "new"}}}},
        "issuelinks": [{"id": "77", "type": {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"}, "inwardIssue": {"key": "SHOP-3", "fields": {"summary": "First", "status": {"statusCategory": {"key": "done"}}}}}],
        **fields}}


def way(number, name, category, resolutions=()):
    fields = {"resolution": {"allowedValues": [{"name": r} for r in resolutions]}} if resolutions else {}
    return {"id": str(number), "name": name, "to": {"name": name, "statusCategory": {"key": category}}, "fields": fields}


class Jira(Work):
    """Signed in to a Jira site too, with one issue in it."""

    def setUp(self):
        super().setUp()
        self.env |= {"BB_JIRA_TOKEN": TOKEN, "BB_JIRA_SITE": "acme.atlassian.net"}
        self.git("config", "bb.jira-project", "SHOP")
        self.jira("GET", "myself", person("Ana Pop", "a1"))
        self.jira("GET", "issue/SHOP-12", issue())
        self.jira("GET", "issue/SHOP-12/comment", {"total": 2, "comments": [
            {"id": "5", "author": person("Ana Pop", "a1"), "body": "mine", "created": "2026-03-10T12:00:00.000+0000", "updated": "2026-03-10T12:00:00.000+0000"},
            {"id": "6", "author": person("Bo Li", "b1"), "body": "his", "created": "2026-03-10T12:00:00.000+0000", "updated": "2026-03-10T13:00:00.000+0000"}]})
        self.jira("POST", "search/jql", {"issues": [issue()], "isLast": True})
        self.jira("GET", "issue/createmeta/SHOP/issuetypes", {"issueTypes": [
            {"name": "Epic", "hierarchyLevel": 1}, {"name": "Bug", "hierarchyLevel": 0}, {"name": "Task", "hierarchyLevel": 0}, {"name": "Sub-task", "subtask": True, "hierarchyLevel": -1}]})
        for name in ("issue", "issue/SHOP-12", "issueLink", "issue/SHOP-12/transitions"):
            for method in ("POST", "PUT"):
                self.jira(method, name, (204, None))

    def jira(self, method, path, answer):
        self.answers[method, f"{JIRA}/{path}"] = answer

    def sent(self, method, path):
        return [json.loads(s["body"]) for s in self.server.seen if (s["method"], s["path"]) == (method, f"{JIRA}/{path}")]


class Issues(Jira):
    def test_list(self):
        self.assertEqual(self.bb("issue", "list").stdout, "SHOP-12\tOPEN\tCart: it's broken!\tbug, ui\t2026-03-11T12:00:00Z\n")
        self.assertEqual(self.body()["jql"], 'project = "SHOP" AND statusCategory != Done ORDER BY created DESC')
        self.jira("GET", "user/search", [person("Bo Li", "b1"), person("Bo Liang", "b2")])
        self.bb("issue", "list", "-s", "closed", "-A", "@me", "-a", "bo li", "-l", "bug,ui", "-S", 'say "hi"', "--type", "Bug", "-R", "web")
        self.assertEqual(self.body()["jql"], 'project = "WEB" AND statusCategory = Done AND reporter = "a1" AND assignee = "b1" AND labels = "bug" AND labels = "ui" '
                         'AND issuetype = "Bug" AND text ~ "say \\"hi\\"" ORDER BY created DESC')
        self.assertIn("could be any of 2 people", self.bb("issue", "list", "-a", "bo", code=1).stderr)

    def test_statuses_and_queries(self):
        self.jira("POST", "search/jql", {"issues": [issue(), issue(13, priority=None, duedate=None)]})
        for command in (("issue", "list"), ("search", "issues", "cart")):
            got = json.loads(self.bb(*command, "--json", "status,priority,dueDate").stdout)
            self.assertEqual(got, [{"dueDate": "2026-12-31", "priority": "High", "status": "To Do"}, {"dueDate": None, "priority": None, "status": "To Do"}])
        self.bb("issue", "list", "--status", "In Review,QA Failed")
        self.assertEqual(self.body()["jql"], 'project = "SHOP" AND status IN ("In Review", "QA Failed") ORDER BY created DESC')
        self.bb("issue", "list", "--jql", "a = 1 OR b = 2 order by due ASC", "--state", "open")
        self.assertEqual(self.body()["jql"], 'project = "SHOP" AND statusCategory != Done AND (a = 1 OR b = 2) order by due ASC')
        self.bb("search", "issues", "--jql", "assignee = currentUser() ORDER BY priority DESC")
        self.assertEqual(self.body()["jql"], "(assignee = currentUser()) ORDER BY priority DESC")
        self.bb("search", "issues", "--status", "Done", "--sort", "updated")
        self.assertEqual(self.body()["jql"], 'status IN ("Done") ORDER BY updated DESC')
        self.jira("POST", "search/jql", {"issues": []})
        self.assertIn("a query goes in `--jql`", self.bb("issue", "list", "-S", 'status = "QA Failed"').stderr)

    def test_move_to_a_status(self):
        self.jira("GET", "issue/SHOP-12/transitions", {"transitions": [way(1, "In Review", "indeterminate"), way(2, "Done", "done")]})
        self.bb("issue", "edit", "12", "--status", "in review", "-t", "T")
        self.assertEqual((self.sent("PUT", "issue/SHOP-12"), self.body()), ([{"fields": {"summary": "T"}}], {"transition": {"id": "1"}}))
        self.bb("issue", "edit", "12", "--status", "to do")
        seen = len(self.server.seen)
        self.assertIn('can\'t go from "To Do" to "QA"; its workflow allows: In Review, Done', self.bb("issue", "edit", "12", "--status", "QA", "-t", "U", code=1).stderr)
        self.assertEqual({s["method"] for s in self.server.seen[seen:]}, {"GET"})

    def test_api(self):
        site = ("--hostname", "acme.atlassian.net")
        self.assertEqual(self.bb("api", *site, "rest/api/2/myself", "--jq", ".displayName").stdout, "Ana Pop\n")
        self.bb("api", *site, "https://acme.atlassian.net/rest/api/2/search/jql", "-f", "jql=x = 1")
        self.assertEqual(self.body(), {"jql": "x = 1"})
        self.jira("GET", "issue/SHOP-9", (404, {"errorMessages": ["Issue does not exist."], "errors": {}}))
        self.assertIn("bb: Issue does not exist. (HTTP 404)", self.bb("api", *site, "rest/api/2/issue/SHOP-9", code=1).stderr)
        seen = len(self.server.seen)
        for path in ("user", "https://evil.example/rest/api/2/myself", "https://acme.atlassian.net.evil.example/rest/x", "rest/../../other/rest/x", "rest/%2E%2e/x", "rest/..%2fx"):
            self.bb("api", *site, path, code=1)
        self.bb("api", "--hostname", "evil.example", "rest/api/2/myself", code=1)
        self.assertIn("`nextPageToken`", self.bb("api", *site, "rest/api/2/label", "--paginate", code=1).stderr)
        # Only bb's own check of the token went out.
        self.assertEqual({s["path"] for s in self.server.seen[seen:]}, {f"{JIRA}/myself"})

    def test_list_reads_every_page(self):
        def page(seen):
            return {"issues": [issue(2)]} if "nextPageToken" in json.loads(seen["body"]) else {"issues": [issue(1)], "nextPageToken": "n"}
        self.jira("POST", "search/jql", page)
        self.assertEqual(self.bb("issue", "list", "--json", "number", "-q", ".[].number").stdout, "1\n2\n")
        self.assertEqual(self.bb("issue", "list", "-L", "1", "--json", "number", "-q", ".[].number").stdout, "1\n")

    def test_every_json_field_works(self):
        table = (ROOT / "src/cli/command_table.blood").read_text(encoding="utf-8")
        fields = table.split("\nC\tissue view\t")[1].split("\nJ\t")[1].split("\n")[0]
        got = json.loads(self.bb("issue", "view", "12", "--json", fields).stdout)
        self.assertEqual(sorted(got), sorted(fields.split(",")))
        self.assertEqual((got["number"], got["state"], got["createdAt"], got["url"]), (12, "OPEN", "2026-03-10T12:00:00Z", "https://acme.atlassian.net/browse/SHOP-12"))
        self.assertEqual((got["blockedBy"][0]["id"], got["blockedBy"][0]["state"], got["parent"]["title"], got["milestone"]), ("SHOP-3", "CLOSED", "Epic", {"title": "1.0"}))
        self.assertEqual((len(got["comments"]), got["assignees"][0]["login"], got["subIssuesSummary"]["total"]), (2, "Bo Li", 1))

    def test_view(self):
        shown = self.bb("issue", "view", "12").stdout
        self.assertEqual(shown, "title:\tCart: it's broken!\nstate:\tOPEN\nauthor:\tAna Pop\nlabels:\tbug, ui\ncomments:\t2\nassignees:\tBo Li\nprojects:\t\n"
                         "milestone:\t1.0\nissue-type:\tTask\nparent:\tSHOP-1\nsub-issues:\tSHOP-12\nsub-issues-completed:\t0/1\nblocked-by:\tSHOP-3\nblocking:\t\n"
                         "status:\tTo Do\npriority:\tHigh\ndue:\t2026-12-31\nsprint:\t\nteam:\t\ncomponents:\t\nlinks:\tis blocked by SHOP-3\nattachments:\t\n"
                         "number:\tSHOP-12\n--\nSteps\n# one\n")
        for name in ("#12", "shop-12", "https://acme.atlassian.net/browse/SHOP-12"):
            self.assertEqual(self.bb("issue", "view", name).stdout, shown, name)
        self.assertIn("author:\tBo Li\nassociation:\tnone\nedited:\ttrue\nstatus:\tnone\n--\nhis\n--\n", self.bb("issue", "view", "12", "-c").stdout)
        self.jira("GET", "issue/SHOP-9", (404, {"errorMessages": ["Issue does not exist."], "errors": {}}))
        self.assertIn("Issue does not exist. (HTTP 404)", self.bb("issue", "view", "9", code=1).stderr)

    def test_create(self):
        self.jira("POST", "issue", (201, {"key": "SHOP-20"}))
        self.jira("GET", "user/search", [person("Bo Li", "b1")])
        self.assertEqual(self.bb("issue", "create", "-t", "T", "-b", "B").stdout, "https://acme.atlassian.net/browse/SHOP-20\n")
        self.assertEqual(self.body(), {"fields": {"project": {"key": "SHOP"}, "summary": "T", "issuetype": {"name": "Task"}, "description": "B"}})
        self.bb("issue", "create", "-t", "T", "-b", "", "--type", "bug", "-a", "bo", "-l", "x", "-l", "y", "-m", "1.0", "--blocked-by", "12", "--blocking", "13")
        self.assertEqual(self.sent("POST", "issue")[1]["fields"], {
            "project": {"key": "SHOP"}, "summary": "T", "issuetype": {"name": "Bug"}, "assignee": {"accountId": "b1"}, "labels": ["x", "y"], "fixVersions": [{"name": "1.0"}]})
        self.assertEqual([(l["inwardIssue"]["key"], l["outwardIssue"]["key"]) for l in self.sent("POST", "issueLink")], [("SHOP-12", "SHOP-20"), ("SHOP-20", "SHOP-13")])
        self.bb("issue", "create", "-t", "T", "-b", "", "--parent", "12")
        self.assertEqual((self.body()["fields"]["issuetype"], self.body()["fields"]["parent"]), ({"name": "Sub-task"}, {"key": "SHOP-12"}))
        self.assertIn("available types: Epic, Bug, Task, Sub-task", self.bb("issue", "create", "-t", "T", "-b", "", "--type", "x", code=1).stderr)
        self.assertIn("must provide `--title` and `--body`", self.bb("issue", "create", "-t", "T", code=1).stderr)

    def test_edit(self):
        self.jira("DELETE", "issueLink/77", (204, None))
        self.bb("issue", "edit", "12", "-t", "T", "--add-label", "x", "--remove-label", "bug", "--remove-milestone", "--remove-assignee", "@me")
        self.assertEqual(self.body(), {"fields": {"summary": "T", "fixVersions": []}, "update": {"labels": [{"add": "x"}, {"remove": "bug"}]}})
        self.jira("GET", "user/search", [person("Bo Li", "b1")])
        self.bb("issue", "edit", "12", "--remove-assignee", "Bo Li", "--remove-blocked-by", "3")
        self.assertEqual(self.sent("PUT", "issue/SHOP-12")[-1], {"fields": {"assignee": None}})
        self.assertEqual(self.last()["path"], f"{JIRA}/issueLink/77")
        self.assertIn("field to edit flag required", self.bb("issue", "edit", "12", code=1).stderr)
        puts = len(self.sent("PUT", "issue/SHOP-12"))
        self.assertIn("invalid issue format", self.bb("issue", "edit", "12", "-t", "New", "--add-blocked-by", "bad key!", code=1).stderr)
        self.assertEqual(len(self.sent("PUT", "issue/SHOP-12")), puts, "a bad link key changes nothing")

    def test_close_follows_the_workflow(self):
        ways = {"transitions": [way(1, "In Progress", "indeterminate"), way(2, "Cancelled", "done"), way(3, "Done", "done", ["Won't Do", "Fixed"])]}
        self.jira("GET", "issue/SHOP-12/transitions", ways)
        self.assertIn("Closed issue SHOP-12 (Cart: it's broken!)", self.bb("issue", "close", "12").stderr)
        self.assertEqual(self.body(), {"transition": {"id": "3"}, "fields": {"resolution": {"name": "Fixed"}}})
        self.bb("issue", "close", "12", "-r", "not planned")
        self.assertEqual(self.body(), {"transition": {"id": "2"}})
        seen = len(self.sent("POST", "issue/SHOP-12/transitions"))
        self.jira("GET", "issue/SHOP-13", issue(13))
        self.assertIn("can't say \"duplicate\"; it goes to: Cancelled, Done", self.bb("issue", "close", "12", "--duplicate-of", "13", code=1).stderr)
        self.assertEqual((len(self.sent("POST", "issue/SHOP-12/transitions")), self.sent("POST", "issueLink")), (seen, []))
        ways["transitions"][2] = way(3, "Done", "done", ["Fixed", "Duplicate"])
        self.bb("issue", "close", "12", "--duplicate-of", "13")
        self.assertEqual(self.sent("POST", "issue/SHOP-12/transitions")[-1]["fields"], {"resolution": {"name": "Duplicate"}})
        self.assertEqual(self.body(), {"type": {"name": "Duplicate"}, "inwardIssue": {"key": "SHOP-12"}, "outwardIssue": {"key": "SHOP-13"}})

    def test_reopen(self):
        self.assertIn("is already open", self.bb("issue", "reopen", "12").stderr)
        self.jira("GET", "issue/SHOP-12", issue(status="done"))
        self.assertIn("is already closed", self.bb("issue", "close", "12").stderr)
        self.jira("GET", "issue/SHOP-12/transitions", {"transitions": [way(1, "In Progress", "indeterminate"), way(4, "To Do", "new")]})
        self.assertIn("Reopened issue SHOP-12", self.bb("issue", "reopen", "12").stderr)
        self.assertEqual(self.body(), {"transition": {"id": "4"}})

    def test_comment(self):
        self.jira("POST", "issue/SHOP-12/comment", (201, {"id": "9"}))
        self.jira("PUT", "issue/SHOP-12/comment/5", {"id": "5"})
        self.jira("DELETE", "issue/SHOP-12/comment/5", (204, None))
        self.assertEqual(self.bb("issue", "comment", "12", "-b", "hi").stdout, "https://acme.atlassian.net/browse/SHOP-12?focusedCommentId=9\n")
        self.assertEqual(self.body(), {"body": "hi"})
        self.assertIn("focusedCommentId=5", self.bb("issue", "comment", "12", "--edit-last", "-F", "-", stdin="new").stdout)
        self.bb("issue", "comment", "12", "--delete-last", "--yes")
        self.assertEqual(self.last()["method"], "DELETE")

    def test_delete(self):
        self.jira("DELETE", "issue/SHOP-12", (204, None))
        self.assertIn("--yes required", self.bb("issue", "delete", "12", code=1).stderr)
        self.bb("issue", "delete", "12", "--yes")
        self.assertEqual(self.last()["method"], "DELETE")

    def test_develop(self):
        branches = f"{REPO}/refs/branches"
        self.answers["GET", f"{branches}/main"] = {"target": {"hash": FULL}}
        self.answers["GET", branches] = {"values": [{"name": "SHOP-123-other"}]}
        self.answers["POST", branches] = (201, {})
        self.assertEqual(self.bb("issue", "develop", "12").stdout, "bitbucket.org/acme/shop/branch/SHOP-12-cart-it-s-broken\n")
        self.assertEqual(self.body(), {"name": "SHOP-12-cart-it-s-broken", "target": {"hash": FULL}})
        self.assertIn("no linked branches", self.bb("issue", "develop", "12", "--list", code=1).stderr)
        self.assertIn("has to contain SHOP-12", self.bb("issue", "develop", "12", "-n", "fix", code=1).stderr)
        self.assertIn("invalid branch name", self.bb("issue", "develop", "12", "-n", "-SHOP-12", code=1).stderr)
        self.jira("GET", "issue/SHOP-12", issue(summary="!!!"))
        self.assertEqual(self.bb("issue", "develop", "12").stdout, "bitbucket.org/acme/shop/branch/SHOP-12\n")
        self.answers["GET", branches] = {"values": [{"name": "fix/shop-12"}]}
        self.assertEqual(self.bb("issue", "develop", "12", "--list").stdout, "fix/shop-12\thttps://bitbucket.org/acme/shop/branch/fix/shop-12\n")

    def test_develop_in_a_worktree(self):
        for args, why in ((["--worktree", ""], "cannot be blank"), (["--worktree", "x"], "requires --checkout"), (["--list", "--worktree", "x"], "only one of")):
            self.assertIn(why, self.bb("issue", "develop", "12", *args, code=1).stderr)
        self.commit("Start", "main")
        self.commit("Work", "SHOP-12-x")
        bare = self.home / "bare"
        self.git("clone", "-q", "--bare", ".", str(bare))
        self.git("checkout", "-q", "main")
        self.git("branch", "-D", "SHOP-12-x")
        self.serve_over_ssh(bare)
        self.answers["GET", f"{REPO}/refs/branches"] = {"values": [{"name": "SHOP-12-x"}]}
        self.bb("issue", "develop", "12", "-n", "SHOP-12-x", "--checkout", "--worktree", "../wt")
        self.assertEqual(subprocess.run(["git", "log", "-1", "--format=%s %D"], cwd=self.home / "wt", env=self.env, capture_output=True, text=True).stdout.strip(),
                         "Work HEAD -> SHOP-12-x, origin/SHOP-12-x")
        self.assertEqual(self.git("branch", "--show-current"), "main")

    def test_status(self):
        self.assertIn("Relevant issues in SHOP\n\nIssues assigned to you\n  SHOP-12\tOPEN\t", self.bb("issue", "status").stdout)

    def test_labels(self):
        self.jira("GET", "label", {"values": ["bug", "ui"], "isLast": True})
        self.assertEqual(self.bb("label", "list").stdout, "bug\t\t\nui\t\t\n")
        self.assertIn("Instead, add or remove one with `bb issue edit", self.bb("label", "create", "x", code=1).stderr)

    def test_which_project(self):
        self.git("config", "--unset", "bb.jira-project")
        self.assertIn("git config bb.jira-project KEY", self.bb("issue", "list", code=1).stderr)
        self.bb("issue", "list", env={"BB_JIRA_PROJECT": "web"})
        self.assertIn('project = "WEB"', self.body()["jql"])
        self.assertIn("takes a project's key", self.bb("issue", "list", "-R", "acme/shop", code=1).stderr)

    def test_login_through_the_gateway(self):
        del self.env["BB_JIRA_TOKEN"], self.env["BB_JIRA_SITE"], self.env["BB_TOKEN"]
        self.assertIn("auth login --hostname NAME.atlassian.net", self.bb("issue", "list", code=4).stderr)
        self.login()
        self.jira("GET", "myself", (401, None))
        self.answers["GET", "/jira/_edge/tenant_info"] = {"cloudId": GATEWAY.rsplit("/", 1)[1]}
        self.answers["GET", f"{GATEWAY}/rest/api/2/myself"] = person("Ana Pop", "a1")
        self.answers["POST", f"{GATEWAY}/rest/api/2/search/jql"] = {"issues": [issue()]}
        self.login("--hostname", "acme.atlassian.net")
        self.assertIn("SHOP-12", self.bb("issue", "list").stdout)
        hosts = json.loads(self.bb("auth", "status", "--json", "hosts").stdout)["hosts"]
        self.assertEqual({host: found[0]["state"] for host, found in hosts.items()}, {"bitbucket.org": "success", "acme.atlassian.net": "success"})
        self.assertIn("specify `--hostname`", self.bb("auth", "logout", code=1).stderr)
        self.bb("auth", "logout", "--hostname", "acme.atlassian.net")
        self.assertEqual(self.bb("auth", "token").stdout, TOKEN + "\n")
        self.bb("auth", "token", "--hostname", "acme.atlassian.net", code=1)
        self.assertNotIn(TOKEN, self.arguments.read_text())
        self.assertIn("bb works with bitbucket.org and with Jira sites", self.bb("auth", "login", "--hostname", "evil.example", code=1).stderr)

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_questions(self):
        self.jira("GET", "issue/SHOP-12/transitions", {"transitions": [way(1, "In Review", "indeterminate"), way(2, "Done", "done")]})
        shown = self.talk([("like to edit?", ""), ("Status (To Do)", f" {DOWN} \r"), ("Move it to", "rev\r"), ("Title (Cart: it's broken!)", "New\n")], "issue", "edit", "12")
        self.assertIn("? Move it to In Review\r\n", shown)
        self.assertEqual((self.sent("PUT", "issue/SHOP-12"), self.body()), ([{"fields": {"summary": "New"}}], {"transition": {"id": "1"}}))
        self.jira("POST", "issue", (201, {"key": "SHOP-20"}))
        asked = [("What type", "bug\r"), ("Title", "T\n"), ("Write a description?", "\n")]
        self.talk([*asked, ("What's next?", UP + "\r")], "issue", "create", code=2)
        self.assertEqual(self.sent("POST", "issue"), [])
        self.talk([*asked, ("What's next?", "\r")], "issue", "create")
        self.assertEqual(self.body()["fields"]["issuetype"], {"name": "Bug"})
        self.jira("POST", "issue", (400, {"errorMessages": ["No"]}))
        shown = self.talk([*asked, ("What's next?", "\r")], "issue", "create", "--label", "bug", code=1)
        saved = re.search(r"To restore: bb issue create --recover (\S+)", shown)[1]
        self.addCleanup(shutil.rmtree, pathlib.Path(saved).parent)
        self.jira("POST", "issue", (201, {"key": "SHOP-20"}))
        self.talk([asked[0], ("Title (T)", "\n"), *asked[2:], ("What's next?", "\r")], "issue", "create", "--recover", saved)
        self.assertEqual((self.body()["fields"]["summary"], self.body()["fields"]["labels"]), ("T", ["bug"]))
        shown = self.talk([], "issue", "list")
        self.assertRegex(shown, r"ID +STATUS +PRIORITY +TITLE")
        self.assertRegex(shown, r"SHOP-12 +To Do +High +Cart")

    def test_missing_commands_say_what_to_do(self):
        for command in ("pin", "lock", "transfer"):
            self.assertIn("Instead, ", self.bb("issue", command, "12", code=1).stderr)


def field(name, kind, custom="", items=None, allowed=None):
    out = {"name": name, "schema": {"type": kind}}
    if custom:
        out["schema"]["custom"] = custom
    if items:
        out["schema"]["items"] = items
    if allowed:
        out["allowedValues"] = allowed
    return out


FORM = {
    "summary": field("Summary", "string"), "description": field("Description", "string"), "duedate": field("Due date", "date"),
    "priority": field("Priority", "priority", allowed=[{"id": "1", "name": "High"}, {"id": "2", "name": "Low"}]),
    "components": field("Components", "array", items="component", allowed=[{"id": "7", "name": "Cart"}, {"id": "8", "name": "Pay, later"}]),
    "labels": field("Labels", "array", items="string"), "timetracking": field("Time tracking", "timetracking"),
    "customfield_10001": field("Team", "team", "com.atlassian.jira.plugin.system.customfieldtypes:atlassian-team"),
    "customfield_10016": field("Story Points", "number", "com.atlassian.jira.plugin.system.customfieldtypes:float"),
    "customfield_10019": field("Rank", "any", "com.pyxis.greenhopper.jira:gh-lexo-rank"),
    "customfield_10020": field("Sprint", "array", "com.pyxis.greenhopper.jira:gh-sprint", items="json"),
    "customfield_10030": field("Reviewer", "user", "com.atlassian.jira.plugin.system.customfieldtypes:userpicker"),
    "customfield_10031": field("Severity", "option", "com.atlassian.jira.plugin.system.customfieldtypes:select", allowed=[{"id": "31", "value": "Major"}]),
}
TEAM = "36885b3c-1bf0-4f85-a357-c5b858c31de4"
FILE = {"id": "501", "filename": "log.txt", "size": 3, "mimeType": "text/plain", "author": person("Bo Li", "b1"), "created": "2026-03-10T12:00:00.000+0000"}


class Workflow(Jira):
    """Sprints, teams, fields, links and files of issues."""

    def setUp(self):
        super().setUp()
        self.jira("GET", "issue/createmeta/SHOP/issuetypes", {"issueTypes": [{"id": "10", "name": "Task", "hierarchyLevel": 0}]})
        self.jira("GET", "issue/createmeta/SHOP/issuetypes/10", {"total": len(FORM), "fields": [{"fieldId": k, **v} for k, v in FORM.items()]})
        self.jira("GET", "issue/SHOP-12/editmeta", {"fields": FORM})
        self.jira("POST", "issue", (201, {"key": "SHOP-20"}))
        self.jira("GET", "user/search", [person("Bo Li", "b1")])
        self.jira("GET", "issueLinkType", {"issueLinkTypes": [
            {"name": "Relates", "inward": "relates to", "outward": "relates to"}, {"name": "Cloners", "inward": "is cloned by", "outward": "clones"}]})
        self.agile("board", {"isLast": True, "values": [{"id": 1, "name": "Shop", "type": "scrum"}, {"id": 2, "name": "Ops", "type": "kanban"}, {"id": 3, "name": "Team", "type": "simple"}]})
        self.sprints = [{"id": 41, "name": "Sprint 4", "state": "active", "endDate": "2026-04-01T10:00:00.000Z"}, {"id": 42, "name": "Sprint 5", "state": "future"}]
        self.agile("board/1/sprint", lambda seen: {"isLast": True, "values": [s for s in self.sprints if s["state"] in seen["query"]["state"][0]]})
        self.agile("board/3/sprint", (400, {"errorMessages": ["The board does not support sprints"]}))
        self.jira("POST", "search/jql", {"issues": [{"fields": {"customfield_10001": {"id": TEAM, "name": "Checkout"}}}]})

    def agile(self, path, answer):
        self.answers["GET", f"/jira/rest/agile/1.0/{path}"] = answer

    def test_fields(self):
        self.bb("issue", "create", "-t", "T", "-b", "", "--priority", "low", "--due-date", "2026-04-02", "--component", "Pay, later", "--sprint", "@current", "--team", "checkout",
                "--field", "story points=3.5", "--field", "Reviewer=bo", "--field", "Severity=major", "--field", "Time tracking=2h")
        got = self.sent("POST", "issue")[0]["fields"]
        self.assertEqual({k: got[k] for k in got if k not in ("project", "summary", "issuetype")}, {
            "priority": {"id": "2"}, "duedate": "2026-04-02", "components": [{"id": "8"}], "customfield_10020": 41, "customfield_10001": TEAM,
            "customfield_10016": 3.5, "customfield_10030": {"accountId": "b1"}, "customfield_10031": {"id": "31"}, "timetracking": {"originalEstimate": "2h"}})
        self.bb("issue", "edit", "12", "--due-date", "", "--sprint", "sprint 5", "--component", "")
        self.assertEqual(self.body(), {"fields": {"duedate": None, "customfield_10020": 42, "components": []}})
        seen = len(self.server.seen)
        for words, said in ((["--priority", "Huge"], "it takes: High, Low"), (["--field", "Nope=1"], "it has: Summary, Description"), (["--sprint", "x"], "it has: Sprint 4 (41), Sprint 5 (42)"),
                            (["--team", "x"], "bb found: Checkout"), (["--field", "Story Points=many"], "takes a number"), (["--field", "x"], "NAME=VALUE")):
            self.assertIn(said, self.bb("issue", "edit", "12", "-t", "U", *words, code=1).stderr)
        self.assertNotIn("PUT", {s["method"] for s in self.server.seen[seen:]})

    def test_usual_team(self):
        self.git("config", "bb.jira-team", "Checkout")
        self.bb("issue", "create", "-t", "T", "-b", "")
        self.assertEqual(self.sent("POST", "issue")[0]["fields"]["customfield_10001"], TEAM)

    def test_sprints(self):
        self.assertEqual(self.bb("sprint", "list").stdout, "41\tSprint 4\tactive\tShop\t2026-04-01\n42\tSprint 5\tfuture\tShop\t\n")
        self.assertEqual(json.loads(self.bb("sprint", "list", "-s", "active", "--json", "id,name").stdout), [{"id": 41, "name": "Sprint 4"}])
        self.jira("POST", "search/jql", {"issues": []})
        for name, condition in (("@current", "sprint IN openSprints()"), ("Sprint 5", 'sprint = "Sprint 5"'), ("42", "sprint = 42")):
            self.bb("issue", "list", "--sprint", name)
            self.assertIn(condition, self.body()["jql"])

    def test_boards(self):
        self.agile("board/1", {"id": 1, "name": "Shop", "type": "scrum"})
        self.agile("board/1/issue", {"total": 1, "issues": [issue()]})
        self.assertEqual(self.bb("project", "list").stdout, "1\tShop\tscrum\n2\tOps\tkanban\n3\tTeam\tsimple\n")
        self.assertEqual(self.bb("project", "list", "--format", "json", "-q", ".projects[0].title").stdout, "Shop\n")
        self.assertIn("Active sprint: Sprint 4, until 2026-04-01\n", self.bb("project", "view", "1").stdout)
        self.assertEqual(self.bb("project", "item-list", "1").stdout, "Task\tCart: it's broken!\tSHOP-12\tTo Do\tBo Li\n")
        self.assertIn("several boards", self.bb("project", "view", code=1).stderr)
        self.jira("GET", "field", [{"id": "priority", "name": "Priority"}, {"id": "customfield_9", "name": "Reviewers"}])
        self.agile("board/1/issue", {"total": 1, "issues": [issue(customfield_9=[person("Ana Pop", "a1"), person("Bo Li", "b1")])]})
        self.assertEqual(self.bb("board", "item-list", "1", "--field", "priority", "--field-id", "customfield_9").stdout, "Task\tCart: it's broken!\tSHOP-12\tTo Do\tBo Li\tHigh\tAna Pop, Bo Li\n")
        self.assertTrue(self.last()["query"]["fields"][0].endswith(",priority,customfield_9"))
        self.assertEqual(self.bb("board", "item-list", "1", "--field", "Reviewers", "--format", "json", "--template", "{{range .items}}{{.reviewers}}{{end}}").stdout, "Ana Pop, Bo Li")
        self.assertIn("it has: Priority, Reviewers", self.bb("board", "item-list", "1", "--field", "Size", code=1).stderr)

    def test_links(self):
        self.bb("issue", "create", "-t", "T", "-b", "", "--link", "relates to=3", "--link", "is cloned by=SHOP-4")
        self.assertEqual([(l["type"]["name"], l["inwardIssue"]["key"], l["outwardIssue"]["key"]) for l in self.sent("POST", "issueLink")], [("Relates", "SHOP-20", "SHOP-3"), ("Cloners", "SHOP-4", "SHOP-20")])
        self.assertIn("it has: relates to, clones / is cloned by", self.bb("issue", "edit", "12", "--add-link", "eats=3", code=1).stderr)
        self.jira("DELETE", "issueLink/77", (204, None))
        self.bb("issue", "edit", "12", "--remove-link", "3")
        self.assertEqual(self.last()["method"], "DELETE")
        self.assertIn("has no link to SHOP-9", self.bb("issue", "edit", "12", "--remove-link", "9", code=1).stderr)

    def test_files(self):
        odd = self.repo / "a;b,c.txt"
        odd.write_text("hey")
        self.jira("POST", "issue/SHOP-12/attachments", (200, [{**FILE, "filename": "shot.png", "mimeType": "image/png"}]))
        self.jira("POST", "issue/SHOP-12/comment", (201, {"id": "9"}))
        self.bb("issue", "comment", "12", "--attach", "a;b,c.txt#A log", "-b", "See")
        upload = self.server.seen[-2]
        self.assertEqual((upload["headers"]["X-Atlassian-Token"], self.body()), ("no-check", {"body": "See\n\n!shot.png|thumbnail!"}))
        self.assertRegex(upload["body"], r'name="file"; filename="a;b,c.txt"[\s\S]*\r\n\r\nhey\r\n')
        seen = len(self.server.seen)
        self.assertIn("there is no file", self.bb("issue", "create", "-t", "T", "-b", "", "--attach", "nope", code=1).stderr)
        self.assertNotIn("POST", {s["method"] for s in self.server.seen[seen:]})

        self.jira("GET", "issue/SHOP-12", issue(attachment=[FILE, {**FILE, "id": "502", "filename": "..\\..\\x/../evil.txt"}]))
        for n in ("501", "502"):
            self.jira("GET", f"attachment/content/{n}", (200, b"abc", "text/plain"))
        self.assertEqual(self.bb("issue", "artifact", "list", "12").stdout.splitlines()[0], "501\tlog.txt\t3 B\ttext/plain\tBo Li\t2026-03-10T12:00:00Z")
        self.bb("issue", "artifact", "download", "12", "-D", "got")
        self.assertEqual({p.name: p.read_text() for p in (self.repo / "got").iterdir()}, {"log.txt": "abc", "evil.txt": "abc"})
        self.assertEqual(self.bb("issue", "artifact", "download", "12", "log.txt", "-O", "-").stdout, "abc")
        self.assertIn("already exists", self.bb("issue", "artifact", "download", "12", "log.txt", "-D", "got", code=1).stderr)
        self.assertEqual(self.bb("issue", "artifact", "download", "12", "log.txt", "-D", "got", "--skip-existing").stdout, "")
        self.jira("DELETE", "attachment/501", (204, None))
        self.bb("issue", "artifact", "delete", "12", "501", "--yes")
        self.assertEqual(self.last()["method"], "DELETE")

    def full(self, **fields):
        custom = {"customfield_10001": {"id": TEAM, "name": "Checkout"}, "customfield_10016": 5.0, "customfield_10019": "0|i0:", "customfield_10020": [{"id": 40, "name": "Sprint 3", "state": "closed"}, self.sprints[0]],
                  "customfield_10031": {"id": "99", "value": "Major"}, "customfield_10030": person("Bo Li", "b1"), "components": [{"id": "1", "name": "Cart"}, {"id": "2", "name": "Gone"}]}
        return {**issue(**{**custom, **fields}), "schema": {k: v["schema"] for k, v in FORM.items()}, "names": {k: v["name"] for k, v in FORM.items()}}

    def test_what_a_view_shows(self):
        self.jira("GET", "issue/SHOP-12", self.full(attachment=[FILE]))
        self.jira("GET", "issue/SHOP-12/transitions", {"transitions": [way(1, "In Review", "indeterminate"), way(2, "Done", "done")]})
        self.assertIn("\nsprint:\tSprint 4\nteam:\tCheckout\ncomponents:\tCart, Gone\nlinks:\tis blocked by SHOP-3\nattachments:\tlog.txt\n", self.bb("issue", "view", "12").stdout)
        got = json.loads(self.bb("issue", "view", "12", "--json", "sprint,team,links,attachments,transitions,customFields").stdout)
        self.assertEqual((got["sprint"]["name"], got["team"], got["transitions"], got["customFields"]["Story Points"]), ("Sprint 4", "Checkout", ["In Review", "Done"], 5.0))
        self.assertEqual((got["links"][0]["type"], got["links"][0]["issue"]["id"], got["attachments"][0]["name"]), ("is blocked by", "SHOP-3", "log.txt"))

    def test_clone(self):
        self.jira("GET", "issue/SHOP-12", self.full(attachment=[FILE], parent=None))
        self.jira("GET", "attachment/content/501", (200, b"abc", "text/plain"))
        self.jira("POST", "issue/SHOP-20/attachments", (200, [FILE]))
        self.jira("GET", "issue/createmeta/KEYS/issuetypes", {"issueTypes": [{"id": "10", "name": "Task", "hierarchyLevel": 0}]})
        self.jira("GET", "issue/createmeta/KEYS/issuetypes/10", {"total": len(FORM), "fields": [{"fieldId": k, **v} for k, v in FORM.items()]})
        done = self.bb("issue", "clone", "12", "--to", "keys", "--due-date", "2027-01-01")
        self.assertEqual(done.stdout, "https://acme.atlassian.net/browse/SHOP-20\n")
        self.assertIn("KEYS doesn't take these as they were: Components", done.stderr)
        self.assertEqual(self.sent("POST", "issue")[0]["fields"], {
            "project": {"key": "KEYS"}, "summary": "Cart: it's broken!", "issuetype": {"name": "Task"}, "description": "Steps\n# one", "priority": {"id": "1"}, "components": [{"id": "7"}], "labels": ["bug", "ui"],
            "customfield_10001": TEAM, "customfield_10016": 5.0, "customfield_10020": 41, "customfield_10030": {"accountId": "b1"}, "customfield_10031": {"id": "31"}, "duedate": "2027-01-01"})
        self.assertEqual(self.sent("POST", "issueLink"), [{"type": {"name": "Cloners"}, "inwardIssue": {"key": "SHOP-20"}, "outwardIssue": {"key": "SHOP-12"}}])
        self.assertRegex(self.last()["body"], r'filename="log.txt"[\s\S]*\r\n\r\nabc\r\n')

    def test_clone_with_another_link(self):
        self.jira("GET", "issue/SHOP-12", self.full(parent=None))
        for word, ends in (("relates to", ("Relates", "SHOP-20", "SHOP-12")), ("is cloned by", ("Cloners", "SHOP-12", "SHOP-20"))):
            self.bb("issue", "clone", "12", "--link-type", word)
            link = self.sent("POST", "issueLink")[-1]
            self.assertEqual((link["type"]["name"], link["inwardIssue"]["key"], link["outwardIssue"]["key"]), ends)
        seen = len(self.server.seen)
        self.assertIn("it has: relates to, clones / is cloned by", self.bb("issue", "clone", "12", "--link-type", "eats", code=1).stderr)
        self.assertIn("specify only one of", self.bb("issue", "clone", "12", "--link-type", "relates to", "--no-link", code=1).stderr)
        self.assertNotIn("POST", {s["method"] for s in self.server.seen[seen:]}, "no copy is left behind")

    def test_clone_without_its_sprint(self):
        self.jira("GET", "issue/SHOP-12", self.full(parent=None))
        self.answers["GET", "/jira/rest/agile/1.0/board"] = (403, {"errorMessages": ["No boards"]})
        self.jira("POST", "search/jql", {"issues": []})
        done = self.bb("issue", "clone", "12", "--sprint", "@current")
        self.assertEqual(done.stdout, "https://acme.atlassian.net/browse/SHOP-20\n")
        self.assertIn("! the copy won't be in the sprint you asked for: No boards (HTTP 403)", done.stderr)
        self.assertNotIn("customfield_10020", self.sent("POST", "issue")[0]["fields"], "nor in the old issue's")

        def refuse(seen):
            asked = json.loads(seen["body"])["fields"]
            return (400, {"errors": {"customfield_10020": "No such sprint"}}) if "customfield_10020" in asked else (201, {"key": "SHOP-20"})
        self.jira("POST", "issue", refuse)
        self.assertIn("No such sprint", self.bb("issue", "clone", "12", "--field", "Sprint=999").stderr)
        self.assertEqual([f["fields"].get("customfield_10020") for f in self.sent("POST", "issue")[1:]], [999, None])
        self.assertIn("No such sprint", self.bb("issue", "create", "-t", "T", "-b", "", "--sprint", "999", code=1).stderr)

    def test_sprints_without_the_boards(self):
        """A token with scopes that lacks those of the boards API, which answers 401."""
        root = f"{GATEWAY}/rest/api/2/"
        for (method, path), answer in list(self.answers.items()):
            if path.startswith(f"{JIRA}/"):
                self.answers[method, root + path.removeprefix(f"{JIRA}/")] = answer
        self.jira("GET", "myself", (401, None))
        self.answers["GET", "/jira/_edge/tenant_info"] = {"cloudId": GATEWAY.rsplit("/", 1)[1]}
        self.answers["GET", f"{GATEWAY}/rest/agile/1.0/board"] = (401, {"code": 401, "message": "Unauthorized; scope does not match"})
        changed = lambda: next(json.loads(s["body"]) for s in reversed(self.server.seen) if s["method"] == "PUT")

        self.bb("issue", "edit", "12", "--field", "Sprint=2641")
        self.assertEqual(changed(), {"fields": {"customfield_10020": 2641}})
        self.assertFalse([s for s in self.server.seen if "/agile/" in s["path"]], "an ID needs no board")

        closed = {"id": 40, "name": "Sprint 3", "state": "closed"}
        def search(seen):
            jql = json.loads(seen["body"])["jql"]
            pool = self.sprints + [closed]
            wanted = {"active": "openSprints" in jql, "future": "futureSprints" in jql, "closed": "closedSprints" in jql}
            left = [s for s in pool if str(s["id"]) not in jql.partition("NOT IN")[2] and wanted.get(s["state"])]
            return {"issues": [{"fields": {"customfield_10020": [closed, s]}} for s in left[:1]]}
        self.answers["POST", f"{root}search/jql"] = search
        self.answers["GET", f"{root}field"] = [{"id": k, "name": v["name"], "schema": v["schema"]} for k, v in FORM.items()]
        listed = self.bb("sprint", "list")
        self.assertIn("Sprint 4", listed.stdout)
        self.assertIn("Sprint 5", listed.stdout)
        self.assertIn("only sprints that have issues are shown", listed.stderr)
        self.assertIn("Sprint 3", self.bb("sprint", "list", "--state", "closed").stdout)
        for word, sprint in (("@current", 41), ("sprint 5", 42)):
            self.bb("issue", "edit", "12", "--sprint", word)
            self.assertEqual(changed(), {"fields": {"customfield_10020": sprint}})
        said = self.bb("issue", "edit", "12", "--sprint", "Nope", code=4).stderr
        self.assertIn("This needs `read:board-scope:jira-software` and `read:project:jira`", said)
        self.assertIn("Or pass the sprint's ID", said)
        self.assertNotIn("bb auth login", said)
        self.sprints.append({"id": 43, "name": "Other", "state": "active"})
        self.assertIn("choose one by its ID: Sprint 4 (41), Other (43)", self.bb("issue", "edit", "12", "--sprint", "@current", code=1).stderr)

    def test_worklog_and_watchers(self):
        self.jira("POST", "issue/SHOP-12/worklog", (201, {"timeSpent": "1h 30m"}))
        self.assertIn("Logged 1h 30m on SHOP-12", self.bb("issue", "worklog", "12", "1h30m", "-b", "Fixing").stderr)
        self.assertEqual(self.body(), {"timeSpent": "1h 30m", "comment": "Fixing"})
        self.jira("GET", "issue/SHOP-12/worklog", {"worklogs": [{"timeSpent": "2h", "author": person("Bo Li", "b1"), "started": "2026-03-10T12:00:00.000+0000", "comment": "x"}]})
        self.assertEqual(self.bb("issue", "worklog", "12").stdout, "2h\tBo Li\t2026-03-10T12:00:00Z\tx\n")
        self.jira("POST", "issue/SHOP-12/watchers", (204, None))
        self.jira("DELETE", "issue/SHOP-12/watchers", (204, None))
        self.bb("issue", "edit", "12", "--add-watcher", "bo", "--remove-watcher", "@me")
        self.assertEqual((self.server.seen[-2]["body"], self.last()["query"]), ('"b1"', {"accountId": ["a1"]}))


class Search(Jira):
    """Looks in the workspaces acme and bee."""

    def setUp(self):
        super().setUp()
        self.answers["GET", "/user/workspaces"] = {"values": [{"workspace": {"slug": "acme"}}, {"workspace": {"slug": "bee"}}]}
        self.answers["GET", "/repositories/acme"] = {"values": [repository()], "size": 1}
        self.answers["GET", REPO] = repository()
        self.answers["GET", "/repositories/bee"] = {"values": [repository("bee/hive", updated_on="2026-04-01T00:00:00+00:00", is_private=False)], "size": 1}
        there = pull(7, title="Hive", updated_on="2026-04-01T00:00:00+00:00", created_on="2026-04-01T00:00:00+00:00")
        there["destination"] = {"branch": {"name": "main"}, "repository": {"full_name": "bee/hive"}}
        self.answers["GET", "/repositories/bee/hive/pullrequests"] = {"values": [there], "size": 1}
        self.answers["GET", "/workspaces/acme/pullrequests/%7Bana%7D"] = {"values": [pull()], "size": 1}
        self.answers["GET", "/workspaces/bee/pullrequests/%7Bana%7D"] = {"values": [], "size": 0}

    def asked(self, path):
        return [s["query"] for s in self.server.seen if s["path"] == path]

    def fields(self, command):
        table = (ROOT / "src/cli/command_table.blood").read_text(encoding="utf-8")
        return table.split(f"\nC\t{command}\t")[1].split("\nJ\t")[1].split("\n")[0]

    def test_prs_in_every_repository(self):
        self.assertEqual(self.bb("search", "prs", "cart", "two words", "--review-requested", "@me", "--state", "open").stdout,
                         "bee/hive\t7\topen\tHive\t\t2026-04-01T00:00:00Z\nacme/shop\t12\topen\tFix the cart\t\t2026-03-11T14:00:00Z\n")
        query = self.asked(PULLS)[0]
        self.assertEqual((query["state"], query["sort"]), (["OPEN"], ["-created_on"]))
        self.assertEqual(query["q"], ['(title ~ "cart" OR description ~ "cart") AND (title ~ "two words" OR description ~ "two words") AND reviewers.uuid = "{ana}" AND (state = "OPEN")'])
        self.assertTrue(self.bb("search", "prs", "x", "-L", "1").stdout.startswith("bee/hive"))
        self.assertTrue(self.bb("search", "prs", "x", "--sort", "updated", "--order", "asc").stdout.startswith("acme/shop"))

    def test_prs_by_author_and_place(self):
        self.assertEqual(self.bb("search", "prs", "--author", "@me", "--merged", "--created", ">=2026-01-01").stdout.count("\n"), 1)
        query = self.asked("/workspaces/acme/pullrequests/%7Bana%7D")[0]
        self.assertEqual((query["state"], query["q"]), (["MERGED"], ['created_on >= 2026-01-01T00:00:00+00:00 AND (state = "MERGED")']))
        self.assertEqual(self.asked("/repositories/acme"), [])
        self.bb("search", "prs", "author:@me", "--match", "title", "fix", "-R", "acme/shop")
        self.assertEqual(self.last()["query"]["q"], ['(title ~ "fix") AND author.uuid = "{ana}"'])
        for workspace, people in {"acme": [], "bee": [{"user": BO}]}.items():
            self.answers["GET", f"/workspaces/{workspace}/members"] = {"values": people}
        self.answers["GET", "/workspaces/bee/pullrequests/%7Bbo%7D"] = {"values": [pull()]}
        self.assertIn("Fix the cart", self.bb("search", "prs", "--author", "Bo Li").stdout)
        self.assertIn('"zed" isn\'t a member of acme or bee', self.bb("search", "prs", "--author", "zed", code=1).stderr)

    def test_a_repository_that_fails_is_left_out(self):
        del self.answers["GET", "/repositories/bee/hive/pullrequests"]
        done = self.bb("search", "prs", "cart")
        self.assertEqual(done.stdout.count("\n"), 1)
        self.assertIn("! left out: No /repositories/bee/hive/pullrequests (HTTP 404)", done.stderr)
        self.answers["GET", PULLS] = (500, None)
        self.assertIn("(HTTP 404)", self.bb("search", "prs", "cart", code=1).stderr)

    def test_prs_read_many_repositories_but_not_all(self):
        self.answers["GET", "/repositories/acme"] = {"values": [repository(f"acme/r{n}") for n in range(100)], "size": 340}
        for n in range(100):
            self.answers["GET", f"/repositories/acme/r{n}/pullrequests"] = {"values": [], "size": 0}
        done = self.bb("search", "prs", "cart", "--owner", "acme")
        self.assertIn("! looked only in the 100 repositories that changed last, of 340", done.stderr)
        self.assertEqual(sum(s["path"].endswith("/pullrequests") for s in self.server.seen), 100)

    def test_prs_by_review_and_closing_date(self):
        refused = {"participants": [{"user": BO, "state": "changes_requested"}]}
        self.answers["GET", PULLS] = {"values": [pull(), pull(13, **refused), pull(14, participants=[])], "size": 3}
        ids = lambda *flags: [line.split("\t")[1] for line in self.bb("search", "prs", "-R", "acme/shop", *flags).stdout.splitlines()]
        self.assertEqual((ids("--review", "approved"), ids("--review", "changes_requested"), ids("--review", "required")), (["12"], ["13"], ["14"]))
        self.assertEqual((ids("--reviewed-by", "bo"), ids("--reviewed-by", "@me")), (["12", "13"], []))
        self.assertEqual(self.last()["query"]["fields"], ["+values.participants,+values.reviewers"])
        ids("--merged-at", ">=2026-01-01")
        self.assertEqual((self.last()["query"]["state"], self.last()["query"]["q"]), (["MERGED"], ['closed_on >= 2026-01-01T00:00:00+00:00 AND (state = "MERGED")']))

    def test_prs_refusals(self):
        self.assertIn("specify search keywords or flags", self.bb("search", "prs", code=1).stderr)
        self.assertIn("must be between 1 and 1000", self.bb("search", "prs", "x", "-L", "1001", code=1).stderr)
        self.assertIn("invalid date", self.bb("search", "prs", "--created", "2026-01-01 OR id > 0", code=1).stderr)
        self.assertIn("no labels", self.bb("search", "prs", "--label", "bug", code=1).stderr)
        self.assertIn("can't search pull requests by", self.bb("search", "prs", "--", "-label:bug", code=1).stderr)
        self.assertIn("git log --grep", self.bb("search", "commits", "x", code=1).stderr)

    def test_every_json_field_works(self):
        self.answers["GET", f"{REPO}/forks"] = self.answers["GET", f"{REPO}/watchers"] = {"values": [], "size": 4}
        got = json.loads(self.bb("search", "prs", "x", "-R", "acme/shop", "--json", self.fields("search prs")).stdout)[0]
        self.assertEqual(sorted(got), sorted(self.fields("search prs").split(",")))
        self.assertEqual((got["state"], got["number"], got["repository"]["nameWithOwner"], got["author"]["login"]), ("open", 12, "acme/shop", "Ana"))
        got = json.loads(self.bb("search", "issues", "x", "--json", self.fields("search issues")).stdout)[0]
        self.assertEqual(sorted(got), sorted(self.fields("search issues").split(",")))
        self.assertEqual((got["state"], got["number"], got["repository"]["name"], got["commentsCount"], got["title"]), ("open", 12, "SHOP", 2, "Cart: it's broken!"))
        got = json.loads(self.bb("search", "repos", "x", "--owner", "acme", "--json", self.fields("search repos")).stdout)[0]
        self.assertEqual(sorted(got), sorted(self.fields("search repos").split(",")))
        self.assertEqual((got["fullName"], got["forksCount"], got["watchersCount"], got["visibility"], got["defaultBranch"], got["size"]), ("acme/shop", 4, 4, "private", "main", 4))

    def test_repos(self):
        self.assertEqual(self.bb("search", "repos", "shop", "--language", "Python", "--visibility", "private").stdout,
                         "bee/hive\tA shop\tpublic\t2026-04-01T00:00:00Z\nacme/shop\tA shop\tprivate\t2026-03-10T12:00:00Z\n")
        self.assertEqual(self.asked("/repositories/acme")[0]["q"], ['(name ~ "shop" OR description ~ "shop") AND is_private = true AND language = "python" AND parent = null'])
        self.bb("search", "repos", "--owner", "acme", "--include-forks", "true", "--match", "name", "shop")
        self.assertEqual(self.last()["query"]["q"], ['(name ~ "shop")'])
        self.assertIn("no stars", self.bb("search", "repos", "--stars", ">5", code=1).stderr)

    def test_sizes_and_languages(self):
        for text, wanted in (("100", "size >= 102400 AND size < 103424"), (">1", "size >= 2048"), ("<=1", "size < 2048"), ("<1", "size < 1024"), ("1..2", "size >= 1024 AND size < 3072"), ("*..2", "size < 3072")):
            self.bb("search", "repos", "--owner", "acme", "--include-forks", "true", "--size", text)
            self.assertEqual(self.last()["query"]["q"], [wanted])
        self.assertIn("invalid size", self.bb("search", "repos", "--size", "big", code=1).stderr)
        self.answers["GET", PULLS] = {"values": [pull()], "size": 1}
        self.bb("search", "prs", "--language", "Go", "--author", "@me", "--owner", "acme")
        self.assertEqual(self.asked("/repositories/acme")[-1]["q"], ['language = "go"'])
        self.assertIn("author", self.asked(PULLS)[-1]["q"][0])
        self.answers["GET", REPO] = {**repository(), "language": "python"}
        self.assertIn("Fix the cart", self.bb("search", "prs", "--language", "Python", "-R", "acme/shop").stdout)
        self.assertEqual(self.bb("search", "prs", "--language", "Go", "-R", "acme/shop").stdout, "")

    def test_code_on_the_website(self):
        self.answers["GET", "/workspaces/acme"] = {"uuid": "{w1}"}
        opened, browser = self.home / "opened", self.home / "browser.py"
        browser.write_text(f"import pathlib, sys\npathlib.Path({str(opened)!r}).write_text(sys.argv[1])\n", encoding="utf-8")
        self.env["BB_BROWSER"] = f"{pathlib.Path(sys.executable).as_posix()} {browser.as_posix()}"
        self.bb("search", "code", "panic", "-R", "acme/shop", "--language", "go", "--extension", ".go", "--match", "file", "--web")
        self.assertEqual(parse_qs(urlsplit(opened.read_text()).query), {"q": ["panic repo:shop ext:go lang:go"], "account": ["{w1}"]})
        self.assertIn("narrow that down", self.bb("search", "code", "x", "--match", "path", code=1).stderr)

    def test_issues(self):
        self.assertEqual(self.bb("search", "issues", "cart", "two words", "--assignee", "@me", "--state", "open", "-R", "shop").stdout,
                         "SHOP\tSHOP-12\topen\tCart: it's broken!\tbug, ui\t2026-03-11T12:00:00Z\n")
        self.assertEqual(self.body()["jql"], '(text ~ "cart") AND (text ~ "\\"two words\\"") AND project IN ("SHOP") AND statusCategory != Done AND assignee = "a1" ORDER BY created DESC')
        self.bb("search", "issues", "--no-label", "--closed", "2026-01-01..*", "--match", "title,comments", "x", "--sort", "updated", "--order", "asc")
        self.assertEqual(self.body()["jql"], '(summary ~ "x" OR comment ~ "x") AND labels IS EMPTY AND resolutiondate >= "2026-01-01" ORDER BY updated ASC')
        self.assertIn("takes a project's key", self.bb("search", "issues", "x", "-R", "acme/shop", code=1).stderr)

    def found(self, **more):
        return {"id": "req1", "repositories": [{"id": "r1", "ns": "acme", "name": "shop"}], "metadata": {"total_count": 2}, "pagination": {"has_more": False},
                "matched_files": [{"path": "src/é.py", "version": FULL, "url": f"https://bitbucket.org/acme/shop/src/{FULL}/src/%C3%A9.py", "repositoryId": "r1",
                                   "matched_chunks": [{"source_code": "def é():\n  é = panic(1)\n", "line_range": {"start": 4, "end": 5}, "matched_ranges": [[5, 6, 11]]}]}], **more}

    def test_code(self):
        self.answers["POST", "/workspaces/acme/codesearch"] = self.found()
        self.answers["POST", "/workspaces/bee/codesearch"] = (403, {"error": {"message": "Search is off."}})
        done = self.bb("search", "code", "panic", "std::x", "path:src", "--extension", ".py")
        self.assertEqual(done.stdout, "acme/shop:src/é.py: é = panic(1)\n")
        self.assertIn("! left out bee: Search is off. (HTTP 403)", done.stderr)
        sent = next(json.loads(s["body"]) for s in self.server.seen if s["path"] == "/workspaces/acme/codesearch")
        self.assertEqual(sent, {"query": {"search_term": "panic std::x", "filters": {"and": [{"attribute": "extension", "eq": "py"}, {"attribute": "path", "eq": "src"}]}}, "config": {"max_results": 30}})
        self.assertIn("Search is off", self.bb("search", "code", "panic", "--owner", "bee", code=1).stderr)
        self.assertIn("\x1b[30;43mpanic\x1b[0m(1)", self.bb("search", "code", "panic", "--owner", "acme", env={"CLICOLOR_FORCE": "1"}).stdout)
        unsorted = self.found()
        unsorted["matched_files"][0]["matched_chunks"][0]["matched_ranges"] = [[5, 6, 11], [5, 2, 3]]
        self.answers["POST", "/workspaces/acme/codesearch"] = unsorted
        self.assertIn("\x1b[30;43mé\x1b[0m = \x1b[30;43mpanic\x1b[0m(1)", self.bb("search", "code", "panic", "--owner", "acme", env={"CLICOLOR_FORCE": "1"}).stdout)
        self.assertIn("needs a word", self.bb("search", "code", "--language", "go", code=1).stderr)

    def test_code_reads_every_page_and_exports(self):
        def page(seen):
            more = "request_id" in json.loads(seen["body"])
            return self.found(pagination={"has_more": not more, "next_cursor": "c"})
        self.answers["POST", "/workspaces/acme/codesearch"] = page
        got = json.loads(self.bb("search", "code", "panic", "-R", "acme/shop", "--json", self.fields("search code")).stdout)
        self.assertEqual(len(got), 2)
        sent = [json.loads(s["body"]) for s in self.server.seen if s["method"] == "POST"]
        self.assertEqual(sent[0]["query"]["filters"], {"attribute": "repository", "eq": "shop"})
        self.assertEqual((sent[1]["request_id"], sent[1]["pagination"], sent[1]["query"]), ("req1", {"next_cursor": "c"}, sent[0]["query"]))
        self.assertEqual(got[0]["repository"], {"id": "{r}", "isFork": False, "isPrivate": True, "nameWithOwner": "acme/shop", "url": "https://bitbucket.org/acme/shop"})
        match = got[0]["textMatches"][0]
        start, end = match["matches"][0]["indices"]
        self.assertEqual((match["fragment"].encode()[start:end], match["matches"][0]["text"]), (b"panic", "panic"))

    def test_status(self):
        shown = self.bb("status").stdout
        self.assertEqual(shown, "Assigned Issues\nSHOP-12\tCart: it's broken!\n\nYour Pull Requests\nacme/shop#12\tFix the cart\n\n"
                         "Review Requests\nbee/hive#7\tHive\nacme/shop#12\tFix the cart\n\nMentions\nBitbucket can't search for mentions\n")
        self.assertIn("Your Pull Requests\nNothing here ^_^\n\nReview Requests\nbee/hive#7\tHive\n\n", self.bb("status", "-e", "acme/shop,web").stdout)
        self.assertIn('AND project NOT IN ("WEB")', self.sent("POST", "search/jql")[-1]["jql"])
        self.assertNotIn("bee/hive", self.bb("status", "--org", "acme").stdout)
        del self.env["BB_JIRA_SITE"]
        self.assertIn("Assigned Issues\nLog in to Jira", self.bb("status").stdout)

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_status_in_a_terminal(self):
        import fcntl, pty, struct, termios
        ours, theirs = pty.openpty()
        fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        child = subprocess.Popen([BB, "status"], stdout=theirs, env=self.env | {"NO_COLOR": "1"}, cwd=self.repo)
        os.close(theirs)
        shown = b""
        try:
            while part := os.read(ours, 4096):
                shown += part
        except OSError:
            pass
        os.close(ours)
        self.assertEqual(child.wait(60), 0)
        lines = shown.decode().replace("\r", "").splitlines()
        self.assertEqual(lines[0].split("│")[1], " Your Pull Requests")
        self.assertEqual({line.index("│") for line in lines if line}, {38})


class Others(Work):
    """Keys, branch restrictions, releases and snippets."""

    def test_ssh_keys(self):
        keys = "/users/%7Bana%7D/ssh-keys"
        self.answers["GET", keys] = {"values": [{"uuid": "{k1}", "label": "Laptop", "key": "ssh-ed25519 AAAA", "created_on": "2026-03-10T12:00:00+00:00"}]}
        self.answers["POST", keys] = (201, {})
        self.assertEqual(self.bb("ssh-key", "list").stdout, "Laptop\tssh-ed25519 AAAA\t2026-03-10T12:00:00Z\t{k1}\tauthentication\n")
        self.bb("ssh-key", "add", "-t", "Desk", stdin="ssh-ed25519 BBBB\n")
        self.assertEqual(self.body(), {"key": "ssh-ed25519 BBBB", "label": "Desk"})
        self.assertIn("is a private key", self.bb("ssh-key", "add", stdin="-----BEGIN OPENSSH PRIVATE KEY-----", code=1).stderr)
        self.answers["GET", f"{keys}/%7Bk1%7D"] = {"label": "Laptop"}
        self.answers["DELETE", f"{keys}/%7Bk1%7D"] = (204, None)
        self.assertIn("--yes required", self.bb("ssh-key", "delete", "{k1}", code=1).stderr)
        self.bb("ssh-key", "delete", "{k1}", "-y")
        self.assertEqual(self.last()["method"], "DELETE")

    def test_gpg_keys(self):
        keys = "/users/%7Bana%7D/gpg-keys"
        self.answers["GET", keys] = {"values": [{"key_id": "AB12", "fingerprint": "FFAB12", "name": "Work", "added_on": "2026-03-10T12:00:00+00:00", "expires_on": None}]}
        self.answers["DELETE", f"{keys}/FFAB12"] = (204, None)
        self.assertEqual(self.bb("gpg-key", "list").stdout, "Work\tAB12\tFFAB12\t2026-03-10T12:00:00Z\tNever\n")
        self.bb("gpg-key", "delete", "ab12", "-y")
        self.assertEqual(self.last()["method"], "DELETE")

    def test_rulesets(self):
        rules = [{"id": 1, "kind": "require_approvals_to_merge", "value": 2, "branch_match_kind": "glob", "pattern": "main"},
                 {"id": 2, "kind": "push", "branch_match_kind": "glob", "pattern": "release/*", "users": [BO], "groups": [{"name": "Ops"}]},
                 {"id": 3, "kind": "force", "branch_match_kind": "branching_model", "branch_type": "feature"}]
        self.answers["GET", f"{REPO}/branch-restrictions"] = {"values": rules}
        self.answers["GET", f"{REPO}/branch-restrictions/2"] = rules[1]
        self.answers["GET", f"{REPO}/effective-branching-model"] = {"development": {"branch": {"name": "main"}}, "branch_types": [{"kind": "feature", "prefix": "feature/"}]}
        self.assertEqual(self.bb("ruleset", "list").stdout, "1\tmain\tacme/shop (repo)\tactive\trequire_approvals_to_merge: 2\n2\trelease/*\tacme/shop (repo)\tactive\tpush (except bo, Ops)\n"
                         "3\tfeature branches\tacme/shop (repo)\tactive\tforce\n")
        self.assertEqual(self.bb("ruleset", "check", "release/1/x").stdout, "1 rules apply to branch release/1/x in repo acme/shop\n\n- push (except bo, Ops)\n")
        self.assertIn("- force\n", self.bb("ruleset", "check", "feature/a").stdout)
        self.assertIn("0 rules apply to branch dev ", self.bb("ruleset", "check", "dev").stdout)
        self.assertIn("ID: 2\n", self.bb("ruleset", "view", "2").stdout)

    def test_releases(self):
        tag = {"name": "v1", "message": "First\n\nIt **works**.\n", "date": "2026-03-10T12:00:00+00:00", "target": {"hash": FULL}, "tagger": {"raw": "Bo <bo@x.io>"}}
        self.answers["GET", f"{REPO}/refs/tags"] = {"values": [{**tag, "name": "v2", "message": "Added tag v2 for changeset 123"}, tag]}
        self.answers["GET", f"{REPO}/refs/tags/v1"] = tag
        files = [{"name": "v1__a.zip", "size": 3}, {"name": "v1__b.txt", "size": 4}, {"name": "v1.1__a.zip", "size": 5}, {"name": "old.zip", "size": 6}]
        self.answers["GET", f"{REPO}/downloads"] = {"values": files}
        self.assertEqual(self.bb("release", "list").stdout, "v2\tLatest\tv2\t2026-03-10T12:00:00Z\nFirst\t\tv1\t2026-03-10T12:00:00Z\n")
        shown = self.bb("release", "view", "v1").stdout
        self.assertTrue(shown.startswith("title:\tFirst\ntag:\tv1\n") and shown.endswith("asset:\ta.zip\nasset:\tb.txt\n--\nIt **works**.\n"), shown)
        self.assertEqual(self.bb("release", "view", "v1", "--json", "assets,tagName", "-q", ".assets[].name").stdout, "a.zip\nb.txt\n")
        self.answers["GET", f"{REPO}/downloads/v1__b.txt"] = (200, b"text", "text/plain")
        self.bb("release", "download", "v1", "-p", "*.txt", "-D", "got")
        self.assertEqual({p.name: p.read_text() for p in (self.repo / "got").iterdir()}, {"b.txt": "text"})

        (self.repo / "app.zip").write_text("zip")
        self.answers["GET", f"{REPO}/refs/branches/main"] = {"target": {"hash": FULL}}
        self.answers["POST", f"{REPO}/refs/tags"] = (201, {"name": "v3"})
        self.answers["POST", f"{REPO}/downloads"] = (201, None)
        done = self.bb("release", "create", "v3", "app.zip", "-t", "Third", "-n", "Notes")
        self.assertEqual(done.stdout, "https://bitbucket.org/acme/shop/src/v3\n")
        made = [s for s in self.server.seen if s["method"] == "POST"]
        self.assertEqual(json.loads(made[0]["body"]), {"name": "v3", "target": {"hash": FULL}, "message": "Third\n\nNotes"})
        self.assertRegex(made[1]["body"], r'name="files"; filename="v3__app.zip"')
        self.assertIn("exists already", self.bb("release", "create", "v1", "-n", "x", code=1).stderr)
        (self.repo / "a.zip").write_text("zip")
        self.assertIn("already exists: [a.zip]", self.bb("release", "upload", "v1", "a.zip", code=1).stderr)
        self.bb("release", "upload", "v1", "a.zip", "--clobber")
        for name in ("downloads/v1__a.zip", "downloads/v1__b.txt", "refs/tags/v1"):
            self.answers["DELETE", f"{REPO}/{name}"] = (204, None)
        self.assertIn("--cleanup-tag", self.bb("release", "delete", "v1", "-y", code=1).stderr)
        self.bb("release", "delete", "v1", "-y", "--cleanup-tag")
        self.assertEqual([s["path"].rsplit("/", 1)[1] for s in self.server.seen if s["method"] == "DELETE"], ["v1__a.zip", "v1__b.txt", "v1"])

    def test_release_notes_from_a_tag(self):
        self.answers["GET", f"{REPO}/refs/branches/main"] = {"target": {"hash": FULL}}
        self.answers["POST", f"{REPO}/refs/tags"] = (201, {"name": "v3"})
        self.assertIn("does not exist locally", self.bb("release", "create", "v3", "--notes-from-tag", code=1).stderr)
        self.commit("Start")
        self.git("-c", "user.name=a", "-c", "user.email=a@example.com", "tag", "-a", "v3", "-m", "Faster", "-m", "Much.")
        self.bb("release", "create", "v3", "--notes-from-tag", "-n", "Hi")
        self.assertEqual(self.body()["message"], "v3\n\nHi\nFaster\n\nMuch.")
        self.assertIn("does not exist locally", self.bb("release", "create", "v*", "--notes-from-tag", code=1).stderr)
        self.assertIn("invalid tag name", self.bb("release", "create", "--", "-v1", code=1).stderr)
        self.assertIn("`--repo` is not supported", self.bb("release", "create", "v3", "--notes-from-tag", "-R", "acme/shop", code=1).stderr)

        self.answers["GET", f"{REPO}/refs/tags"] = {"values": []}
        self.bb("release", "create", "v3", "--fail-on-no-commits")
        self.answers["GET", f"{REPO}/refs/tags"] = {"values": [{"name": "v2", "target": {"hash": "abc"}}]}
        self.answers["GET", f"{REPO}/commits/{FULL}"] = {"values": []}
        self.assertIn("no new commits since the last release", self.bb("release", "create", "v3", "--fail-on-no-commits", code=1).stderr)
        self.assertEqual(self.last()["query"]["exclude"], ["abc"])
        self.answers["GET", f"{REPO}/commits/{FULL}"] = {"values": [{"hash": FULL}]}
        self.bb("release", "create", "v3", "--fail-on-no-commits")

    def test_release_download_to_the_terminal(self):
        self.answers["GET", f"{REPO}/refs/tags/v1"] = {"name": "v1"}
        self.answers["GET", f"{REPO}/downloads"] = {"values": [{"name": "v1__a.txt", "size": 3}]}
        self.answers["GET", f"{REPO}/downloads/v1__a.txt"] = (200, b"\x1b[2J", "text/plain")
        self.assertIn("the asset contains terminal escape sequences", self.bb("release", "download", "v1", "-O", "-", code=1).stderr)
        self.assertEqual(self.bb("release", "download", "v1", "-O", "-", "--allow-escape-sequences").stdout, "\x1b[2J")

    def snippet(self):
        found = {"id": 7, "title": "Octo notes", "is_private": True, "creator": ANA, "updated_on": "2026-03-10T12:00:00+00:00", "files": {"a.md": {}, "b.py": {}},
                 "links": {"html": {"href": "https://bitbucket.org/snippets/acme/xYz/notes"}}}
        self.env["BB_WORKSPACE"] = "acme"
        self.answers["GET", "/snippets/acme"] = {"values": [{k: v for k, v in found.items() if k != "files"}]}
        self.answers["GET", "/snippets/acme/xYz"] = self.answers["PUT", "/snippets/acme/xYz"] = found
        self.answers["GET", "/snippets/acme/xYz/files/a.md"] = (200, b"# A\nan octopus\n", "text/plain")
        self.answers["GET", "/snippets/acme/xYz/files/b.py"] = (200, b"b", "text/plain")

    def test_snippets_by_content(self):
        self.snippet()
        for pattern, found in (("^Octo", True), ("[.]py$", True), ("octopus", False)):
            self.assertEqual("acme/xYz" in self.bb("snippet", "list", "--filter", pattern).stdout, found, pattern)
        self.assertEqual(self.bb("snippet", "list", "--filter", "octo", "--include-content").stdout, "acme/xYz a.md\n    Octo notes\n        an octopus\n\n")
        self.assertIn("\x1b[30;43mocto\x1b[0mpus", self.bb("snippet", "list", "--filter", "octo", "--include-content", env={"CLICOLOR_FORCE": "1"}).stdout)
        self.assertIn("without --filter", self.bb("snippet", "list", "--include-content", code=1).stderr)
        self.assertIn("invalid regular expression", self.bb("snippet", "list", "--filter", "(", code=1).stderr)

    def test_snippet_files_change(self):
        self.snippet()
        self.bb("snippet", "edit", "xYz", "-f", "b.py", "-", stdin="  new\n")
        self.assertRegex(self.last()["body"], r'name="file"; filename="b.py"[\s\S]*\r\n\r\n  new\r?\n\r\n')
        self.assertIn('has no file "c"', self.bb("snippet", "edit", "xYz", "-f", "c", "-", code=1).stderr)
        self.assertIn("unsure what file to edit", self.bb("snippet", "edit", "xYz", code=1).stderr)
        self.assertIn("only one of", self.bb("snippet", "edit", "xYz", "-f", "a.md", "-r", "b.py", code=1).stderr)
        self.answers["GET", "/snippets/acme/xYz/files/b.py"] = (200, b"\x1b[2J", "text/plain")
        self.assertIn("pass --allow-escape-sequences to view it", self.bb("snippet", "view", "xYz", "-f", "b.py", code=1).stderr)
        self.assertEqual(self.bb("snippet", "view", "xYz", "-f", "b.py", "--allow-escape-sequences").stdout, "\x1b[2J")

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_snippet_in_an_editor(self):
        self.snippet()
        editor = self.home / "editor"
        editor.write_text('#!/bin/sh\nprintf "  more\\n" >>"$1"\n')
        editor.chmod(0o755)
        self.env["BB_EDITOR"] = str(editor)
        self.talk([("Edit which file?", "a.md\r"), ("What next?", "\r"), ("Edit which file?", "a.md\r"), ("What next?", f"{DOWN}\r")], "snippet", "edit", "xYz")
        self.assertRegex(self.last()["body"], r'filename="a.md"[\s\S]*\r\n\r\n# A\nan octopus\n  more\n  more\n\r\n')

    def test_licenses(self):
        self.assertEqual(self.bb("licenses").stdout, (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8"))

    def test_gists(self):
        gist = {"id": 7, "title": "Notes", "is_private": True, "creator": ANA, "updated_on": "2026-03-10T12:00:00+00:00", "files": {"a.md": {}, "b.py": {}},
                "links": {"html": {"href": "https://bitbucket.org/snippets/acme/xYz/notes"}}}
        self.env["BB_WORKSPACE"] = "acme"
        self.answers["GET", "/snippets/acme"] = {"values": [gist, {**gist, "creator": BO}]}
        self.answers["GET", "/snippets/acme/xYz"] = gist
        self.answers["GET", "/snippets/acme/xYz/files/a.md"] = (200, b"# A\n", "text/plain")
        self.answers["GET", "/snippets/acme/xYz/files/b.py"] = (200, b"b", "text/plain")
        self.assertEqual(self.bb("gist", "list").stdout, "acme/xYz\tNotes\tsecret\t2026-03-10T12:00:00Z\n")
        for name in ("xYz", "acme/xYz", "https://bitbucket.org/snippets/acme/xYz/notes"):
            self.assertEqual(self.bb("gist", "view", name).stdout, "Notes\n\na.md\n\n# A\n\nb.py\n\nb\n")
        self.assertEqual(self.bb("gist", "view", "xYz", "-f", "b.py").stdout, "b")
        self.answers["POST", "/snippets/acme"] = (201, gist)
        self.assertEqual(self.bb("gist", "create", "-d", "Hi", "-f", "x.txt", stdin='say "hi"; ok\n').stdout, "https://bitbucket.org/snippets/acme/xYz/notes\n")
        sent = self.last()["body"]
        self.assertRegex(sent, r'name="is_private"\r\n\r\ntrue\r\n')
        self.assertRegex(sent, r'name="file"; filename="x.txt"[\s\S]*\r\n\r\nsay "hi"; ok\r?\n\r\n')
        self.answers["PUT", "/snippets/acme/xYz"] = gist
        self.bb("gist", "edit", "xYz", "-r", "b.py")
        self.assertEqual(self.body(), {"files": {"b.py": None}})
        self.answers["DELETE", "/snippets/acme/xYz"] = (204, None)
        self.bb("gist", "delete", "xYz", "--yes")


class Settings(Work):
    def test_config(self):
        self.assertEqual(self.bb("config", "list").stdout, "git_protocol=https\neditor=\nprompt=enabled\nbrowser=\n")
        self.bb("config", "set", "editor", "vim -n")
        self.assertEqual(self.bb("config", "get", "editor").stdout, "vim -n\n")
        self.assertIn("valid values are 'https', 'ssh'", self.bb("config", "set", "git_protocol", "x", code=1).stderr)
        self.assertIn('could not find key "x"', self.bb("config", "get", "x", code=1).stderr)
        self.assertIn("nothing that \"pager\" would change", self.bb("config", "set", "pager", "less", code=1).stderr)
        del self.env["BB_TOKEN"]
        self.login()
        self.bb("config", "set", "git_protocol", "ssh")
        self.assertEqual(self.bb("config", "get", "git_protocol", "-h", "bitbucket.org").stdout, "ssh\n")

    def test_aliases(self):
        self.assertEqual(self.bb("alias", "list").stdout, "co: pr checkout\n")
        self.answers["GET", f"{REPO}/pullrequests"] = {"values": []}
        self.bb("alias", "set", "mine", "pr list --author=\"$1\" --state $2")
        self.assertIn("not enough arguments for alias", self.bb("mine", "x", code=1).stderr)
        self.bb("alias", "set", "pr all", "pr list -s all")
        self.bb("pr", "all", "--json", "number")
        self.assertIn("/pullrequests", self.last()["path"])
        self.assertIn("already a bb command", self.bb("alias", "set", "pr", "repo view", code=1).stderr)
        self.assertIn("name already taken", self.bb("alias", "set", "mine", "repo view", code=1).stderr)
        self.assertIn("does not correspond to a bb command", self.bb("alias", "set", "y", "nothing here", code=1).stderr)
        self.bb("alias", "set", "mine", "loop", "--clobber", code=1)
        self.bb("alias", "set", "loop", "mine x")
        self.bb("alias", "set", "mine", "loop", "--clobber")
        self.assertIn("leads back to itself", self.bb("loop", code=1).stderr)
        self.bb("alias", "set", "--shell", "say", 'echo "$1-$2" | tr a-z A-Z; exit 3')
        self.assertEqual(self.bb("say", "one", "two words", code=3).stdout, "ONE-TWO WORDS\n")
        self.bb("alias", "import", "-", stdin="b: '!echo: x'\nbad: nothing\n")
        listed = self.bb("alias", "list").stdout
        self.assertIn('b: "!echo: x"\n', listed)
        self.assertNotIn("bad", listed)
        self.bb("alias", "delete", "b")
        self.assertIn("no such alias b", self.bb("alias", "delete", "b", code=1).stderr)
        self.bb("alias", "delete", "--all")
        self.assertEqual(self.bb("alias", "list").stdout, "")

    def test_extensions(self):
        self.git("config", "--global", "user.name", "Ana")
        self.git("config", "--global", "user.email", "ana@example.com")
        self.bb("extension", "create", "hi")
        source = self.repo / "bb-hi"
        self.assertEqual(self.git("-C", str(source), "ls-files", "--stage").split()[0], "100755")
        (source / "bb-hi").write_text('#!/bin/sh\necho "$BB_EXTENSION $# $2"\nexit 5\n', encoding="utf-8", newline="\n")
        self.git("-C", str(source), "commit", "-qam", "two")
        self.git("config", "--global", f"url.{source.as_posix()}.insteadOf", "https://bitbucket.org/acme/bb-hi.git")
        self.bb("extension", "install", "acme/bb-hi")
        self.assertEqual(self.bb("hi", "a", "b c", "--json", code=5).stdout, "1 3 b c\n")
        self.assertEqual(self.bb("extension", "exec", "hi", code=5).stdout, "1 0 \n")
        self.assertRegex(self.bb("extension", "list").stdout, r"^bb hi\tacme/bb-hi\t[0-9a-f]{8}\n$")
        self.assertIn("already installed", self.bb("extension", "install", "acme/bb-hi").stderr)
        self.assertIn("already up to date", self.bb("extension", "upgrade", "hi").stdout)
        (source / "new").write_text("x")
        self.git("-C", str(source), "add", "new")
        self.git("-C", str(source), "commit", "-qm", "three")
        self.assertIn("would have upgraded", self.bb("extension", "upgrade", "--all", "--dry-run").stdout)
        self.assertIn("upgraded from", self.bb("extension", "upgrade", "bb-hi").stdout)
        self.bb("extension", "remove", "hi")
        self.assertIn("unknown command", self.bb("hi", code=1).stderr)
        self.bb("extension", "install", "acme/bb-hi", "--pin", "HEAD~1")
        self.assertIn("pinned extensions", self.bb("extension", "upgrade", "hi").stdout)
        self.bb("extension", "remove", "hi")
        self.bb("extension", "install", ".", cwd=source)
        self.bb("hi", code=5)
        self.bb("extension", "remove", "hi")
        self.assertTrue((source / "bb-hi").exists())
        self.assertIn("must start with `bb-`", self.bb("extension", "install", "acme/shop", code=1).stderr)
        self.assertIn("built-in command", self.bb("extension", "install", "acme/bb-pr", code=1).stderr)

    def test_browse(self):
        def page(*words, cwd=None):
            return self.bb("browse", "-n", *words, **({"cwd": cwd} if cwd else {})).stdout.strip().removeprefix("https://bitbucket.org/acme/shop")
        self.answers["GET", REPO] = {"mainbranch": {"name": "main"}}
        self.answers["GET", f"{REPO}/refs/branches/feature%2Fx"] = {"target": {"hash": FULL}}
        self.assertEqual([page(), page("12"), page("abcdef1"), page("-s"), page("-a")], ["", "/pull-requests/12", "/commits/abcdef1", "/admin", "/pipelines"])
        self.assertEqual(page("a b/c.py:3-9"), "/src/main/a%20b/c.py#lines-3:9")
        self.assertEqual(page("c.py:3", "--blame", "-b", "dev"), "/annotate/dev/c.py#lines-3")
        self.assertEqual(page("c.py", "-b", "feature/x"), f"/src/{FULL}/c.py?at=feature%2Fx")
        (self.repo / "sub").mkdir(exist_ok=True)
        self.assertEqual(page("../x.py", cwd=self.repo / "sub"), "/src/main/x.py")
        self.assertEqual(page("x.py", cwd=self.repo / "sub"), "/src/main/sub/x.py")
        self.commit("one")
        self.assertEqual(page("-c"), "/src/" + self.git("rev-parse", "HEAD").strip() + "/")

    def test_org_list(self):
        self.answers["GET", "/user/workspaces"] = {"values": [{"workspace": {"slug": "acme"}}, {"workspace": {"slug": "bee"}}]}
        self.assertEqual(self.bb("org", "list").stdout, "acme\nbee\n")

    def offers(self, *before, now=""):
        return [line.split("\t")[0] for line in self.bb("__complete", *before, "=" + now).stdout.splitlines()]

    def test_offers(self):
        self.assertIn("pr", self.offers())
        self.assertIn("co", self.offers(now="c"))
        self.assertNotIn("codespace", self.offers())
        self.assertEqual(self.offers("pr", now="che"), ["checkout", "checks"])
        self.assertEqual(self.offers("pr", "list", "--state"), ["open", "closed", "merged", "all"])
        self.assertEqual(self.offers("pr", "list", now="--js"), ["--json"])
        self.assertEqual(self.offers("pr", "list", "--json", now="title,numb"), ["title,number"])
        self.assertEqual(self.offers("pr", "view", now="x"), [])

    def test_completion_in_real_shells(self):
        env = self.env | {"PATH": f"{BB.parent}{os.pathsep}{self.env['PATH']}"}
        def shell(*words, stdin):
            return subprocess.run(words, input=stdin, env=env, cwd=self.repo, capture_output=True, text=True, timeout=60).stdout.split()
        if os.name != "nt":
            script = self.bb("completion", "-s", "bash").stdout
            self.assertEqual(shell("bash", stdin=script + '\nCOMP_WORDS=(bb pr che); COMP_CWORD=2; _bb; echo "${COMPREPLY[@]}"\nCOMP_WORDS=(bb pr ""); _bb; echo "${#COMPREPLY[@]}"\n')[:2], ["checkout", "checks"])
        if shutil.which("zsh"):
            script = "compdef() { :; }; _describe() { print -l -- ${(P)2}; }; _files() { echo files; }\n" + self.bb("completion", "-s", "zsh").stdout
            shown = shell("zsh", "-f", stdin=script + "\nwords=(bb pr che); CURRENT=3; _bb\nwords=(bb pr view x); CURRENT=4; _bb\n")
            self.assertEqual([w.split(":")[0] for w in shown if w.startswith(("checkout:", "checks:", "files"))], ["checkout", "checks", "files"])
        if shutil.which("pwsh"):
            script = self.bb("completion", "-s", "powershell").stdout
            line = "[Management.Automation.CommandCompletion]::CompleteInput('bb pr che', 9, $null).CompletionMatches.CompletionText"
            self.assertEqual(shell("pwsh", "-NoProfile", "-Command", script + "\n" + line, stdin=""), ["checkout", "checks"])


class Skill(Case):
    def setUp(self):
        super().setUp()
        self.env["USERPROFILE"] = str(self.home)
        self.text = (ROOT / "skills/bb/SKILL.md").read_text(encoding="utf-8")

    def copies(self):
        return sorted(p.parent.parent.relative_to(self.home).as_posix() for p in self.home.glob("**/bb/SKILL.md"))

    def test_install_by_flags(self):
        self.bb("skill", "install", "--agent", "claude-code,codex", "--agent", "universal", "--scope", "user")
        self.assertEqual(self.copies(), [".agents/skills", ".claude/skills"])
        self.assertEqual((self.home / ".claude/skills/bb/SKILL.md").read_text(encoding="utf-8"), self.text)
        self.assertIn("pass `--scope user`", self.bb("skill", "install", "--agent", "cursor", code=1).stderr)
        self.git_repo()
        (self.repo / "sub").mkdir()
        self.bb("skill", "install", "--agent", "cursor", cwd=self.repo / "sub")
        self.bb("skill", "install", "--dir", str(self.home / "mine"))
        self.bb("skill", "install", "--agent", "claude-code", "--scope", "user", env={"CLAUDE_CONFIG_DIR": str(self.home / "moved")})
        self.assertEqual(self.copies(), [".agents/skills", ".claude/skills", "mine", "moved/skills", "work/.agents/skills"])

    def test_install_refusals(self):
        self.assertIn("`--agent` is required", self.bb("skill", "install", code=1).stderr)
        self.assertIn('unknown argument "acme/skills"', self.bb("skill", "install", "acme/skills", code=1).stderr)
        self.assertIn("valid values are {project|user}", self.bb("skill", "install", "--agent", "codex", "--scope", "all", code=1).stderr)
        known = self.bb("skill", "install", "--agent", "zed", code=1).stderr.split("valid agents: ")[1].strip()
        self.assertIn(known, re.sub(r"\s+", " ", self.bb("skill", "install", "--help").stdout))

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_install_asks(self):
        self.git_repo()
        for folder in (".claude", ".config/goose"):
            (self.home / folder).mkdir(parents=True)
        # Those in use are taken at the start. Space changes one, and Enter alone never installs nothing.
        for keys, where, wanted in (("\r", "\r", [".claude/skills", ".config/goose/skills"]),
                                    (f"{DOWN} {DOWN} \r", f"{DOWN}\r", ["work/.agents/skills", "work/.claude/skills"]),
                                    ("\x1b[D\rcodex \r", "\r", [".agents/skills"])):
            shown = self.talk([("Which agents do you use?", ""), ("[x]  Claude Code", ""), ("[x]  Goose", ""), ("GitHub Copilot", keys), ("Where should they have it?", where)], "skill", "install")
            self.assertEqual(self.copies(), wanted, shown)
            for folder in wanted:
                shutil.rmtree(self.home / folder / "bb")

    def test_workflow(self):
        self.assertIn("`bb skill workflow`", self.text)
        self.assertEqual(self.bb("skill", "workflow").stdout, "")
        self.bb("skill", "workflow", "--body-file", "-", stdin="Branches: SHOP-1-é\n\n")
        self.bb("skill", "install", "--agent", "claude-code", "--scope", "user")
        self.bb("skill", "update")
        self.assertEqual(self.bb("skill", "workflow").stdout, "Branches: SHOP-1-é\n")
        self.assertNotIn("SHOP-1-é", (self.home / ".claude/skills/bb/SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("specify only one", self.bb("skill", "workflow", "--edit", "-F", "x", code=1).stderr)
        self.bb("skill", "workflow", "-F", "-")
        self.assertEqual(self.bb("skill", "workflow").stdout, "")

    @unittest.skipIf(WINDOWS, "needs a pseudo-terminal")
    def test_workflow_in_an_editor(self):
        editor = self.home / "editor"
        editor.write_text('#!/bin/sh\ncp "$1" "$HOME/seen"\n[ -z "$ADD" ] || echo "$ADD" >"$1"\n')
        editor.chmod(0o755)
        self.env["BB_EDITOR"] = str(editor)
        self.talk([], "skill", "workflow", "--edit")
        self.assertIn("How your team works", (self.home / "seen").read_text())
        self.assertEqual(self.bb("skill", "workflow").stdout, "", "an outline left as it was isn't a workflow")
        self.env["ADD"] = "Squash."
        self.talk([], "skill", "workflow", "--edit")
        self.assertEqual(self.bb("skill", "workflow").stdout, "Squash.\n")
        self.env["ADD"] = "Merge with **squash**."
        self.talk([], "skill", "workflow", "--edit")
        self.assertIn("  Merge with squash.", self.talk([], "skill", "workflow"))
        self.assertEqual(self.bb("skill", "workflow").stdout, "Merge with **squash**.\n")

    def test_update_changes_only_our_copies(self):
        old = self.text.replace("## Search", "## Old")
        for folder, text in {".claude": old, ".cursor": self.text, ".agents": old.replace("license: 0BSD", "metadata:\n    github-path: skills/bb"), ".goose": "---\nname: bb\n---\nBaby books"}.items():
            place = self.home / folder / "skills/bb"
            place.mkdir(parents=True)
            (place / "SKILL.md").write_text(text, encoding="utf-8", newline="\n")
        said = self.bb("skill", "update").stderr
        self.assertEqual((said.count("Updated the bb skill"), said.count("up to date"), said.count("\n")), (1, 1, 2), said)
        self.assertEqual((self.home / ".claude/skills/bb/SKILL.md").read_text(encoding="utf-8"), self.text)
        self.assertIn("github-path", (self.home / ".agents/skills/bb/SKILL.md").read_text(encoding="utf-8"))

    def test_update_flags(self):
        old = self.text.replace("## Search", "## Old")
        file = self.home / "mine/bb/SKILL.md"
        file.parent.mkdir(parents=True)
        file.write_text(old, encoding="utf-8", newline="\n")
        self.assertIn("Would update the bb skill in", self.bb("skill", "update", "--dir", str(self.home / "mine"), "--dry-run").stdout)
        self.assertEqual(file.read_text(encoding="utf-8"), old)
        self.bb("skill", "update", "bb", "--all", "--dir", str(self.home / "mine"))
        self.assertEqual(file.read_text(encoding="utf-8"), self.text)
        self.assertIn("up to date", self.bb("skill", "update", "--dir", str(self.home / "mine")).stderr)
        self.assertIn("Updated", self.bb("skill", "update", "--force", "--dir", str(self.home / "mine")).stderr)
        self.assertIn("none of the specified", self.bb("skill", "update", "other", code=1).stderr)

    def release(self, tag):
        self.server.answers["GET", "/github/releases/latest"] = (302, None, "text/html", [("Location", f"https://github.com/davidmaniliuc/bb/releases/tag/{tag}")])

    def test_update_bb(self):
        """The release is made of this same bb, so the version it reports doesn't change."""
        name = "bb-windows-x86_64" if WINDOWS else {"Darwin": "bb-macos-", "Linux": "bb-linux-"}[platform.system()] + ("arm64" if platform.machine() in ("arm64", "aarch64") else "x86_64")
        subprocess.run([sys.executable, ROOT / "tools/package.py", name, BB, self.home / "dist"], check=True, capture_output=True)
        archive = next((self.home / "dist").iterdir())
        sums = self.home / "dist/SHA256SUMS"
        sums.write_text(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n")
        self.env["BB_DOWNLOAD_URL"] = (self.home / "dist").as_uri()
        self.release("v99.0.0")
        script = "install.ps1" if WINDOWS else "install.sh"
        self.server.answers["GET", f"/github/v99.0.0/{script}"] = (200, (ROOT / script).read_bytes(), "text/plain")
        folder = self.home / "it's here"
        folder.mkdir()
        mine = folder / BB.name
        shutil.copy2(BB, mine)
        before = mine.stat().st_ino
        self.bb("skill", "install", "--agent", "claude-code", "--scope", "user")
        (self.home / ".claude/skills/bb/SKILL.md").write_text(self.text + "old\n", encoding="utf-8", newline="\n")

        def update():
            return subprocess.run([mine, "update"], env=self.env | {"BB_TOKEN": TOKEN}, cwd=self.repo, capture_output=True, encoding="utf-8", timeout=120)
        done = update()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("to 99.0.0", done.stderr)
        self.assertIn("it's here\n", done.stdout)
        self.assertNotIn("log in", done.stdout)
        self.assertNotEqual(mine.stat().st_ino, before)
        self.assertIn("Updated the bb skill", done.stderr)
        self.assertEqual({s["auth"] for s in self.server.seen}, {None})
        sums.write_text(f"{'0' * 64}  {archive.name}\n")
        done = update()
        self.assertEqual(done.returncode, 1)
        self.assertIn("checksum", done.stdout + done.stderr)
        self.assertEqual(subprocess.run([mine, "--version"], capture_output=True).returncode, 0)

    def test_nothing_newer(self):
        self.release("v0.0.1")
        self.assertIn("is the newest version", self.bb("update").stderr)
        self.release("v9.9.9/../../evil")
        self.assertIn("can't tell which release", self.bb("update", code=1).stderr)

    def test_its_commands_and_flags_work(self):
        text = (ROOT / "skills/bb/SKILL.md").read_text(encoding="utf-8")
        lines = [line for block in re.findall(r"```sh\n(.*?)```", text, re.S) for line in block.splitlines()]
        self.assertGreater(len(lines), 20)
        for line in lines:
            words = shlex.split(line)
            command = words[1:2] if words[1] in ("api", "status") else words[1:4] if words[2] == "artifact" else words[1:3]
            shown = self.bb(*command, "--help").stdout
            self.assertNotIn("NOT AVAILABLE", shown, line)
            works = shown.split("UNAVAILABLE FLAGS")[0]
            for flag in [w for w in words if w.startswith("--")]:
                self.assertRegex(works, rf"(?m)^ .*{flag}\b", line)

    def test_names_of_gh_are_aliases(self):
        for name, alias, below in (("snippet", "gist", "list"), ("workspace", "org", "list"), ("pipeline", "run", "view"),
                                   ("branch-restriction", "ruleset", "check"), ("branch-restriction", "rs", "check"), ("board", "project", "item-list")):
            shown = self.bb(name, below, "--help").stdout
            self.assertIn(f"  bb {name} {below} ", shown)
            self.assertEqual(self.bb(alias, below, "--help").stdout, shown)
            self.assertRegex(self.bb(name, "--help").stdout, rf"ALIASES\n  .*bb {alias}\b")


class Timer(Case):
    def timers_file(self):
        folder = self.home / "config"
        folder.mkdir(exist_ok=True)
        return folder / "timers.json"

    def test_start_pause_resume_switch_and_stop(self):
        self.assertEqual(self.bb("timer", "status").stdout, "")
        self.assertIn("no timer is running", self.bb("timer", "pause", code=1).stderr)
        self.assertIn("no timer is running", self.bb("timer", "stop", code=1).stderr)
        self.assertIn("no paused timer to resume", self.bb("timer", "start", code=1).stderr)

        self.assertIn("Started timer for KEY4REG-7997", self.bb("timer", "start", "key4reg-7997").stderr)
        self.assertIn("already running", self.bb("timer", "start", "KEY4REG-7997").stderr)
        rows = json.loads(self.bb("timer", "status", "--json", "issue,state,idleTimeoutSeconds").stdout)
        self.assertEqual(rows, [{"issue": "KEY4REG-7997", "state": "running", "idleTimeoutSeconds": 900}])

        self.assertIn("Paused timer for KEY4REG-7997", self.bb("timer", "pause").stderr)
        self.assertIn("already paused", self.bb("timer", "pause").stderr)
        self.assertIn("Resumed timer for KEY4REG-7997", self.bb("timer", "start").stderr)

        switched = self.bb("timer", "start", "KEY4REG-7239").stderr
        self.assertIn("Paused KEY4REG-7997", switched)
        self.assertIn("Started timer for KEY4REG-7239", switched)

        table = self.bb("timer", "status").stdout.splitlines()
        self.assertEqual([line.split("\t")[:2] for line in table], [["KEY4REG-7239", "running"], ["KEY4REG-7997", "paused"]])

        self.assertIn("Stopped KEY4REG-7239", self.bb("timer", "stop").stderr)
        self.assertIn("Stopped KEY4REG-7997", self.bb("timer", "stop").stderr)
        self.assertEqual(self.bb("timer", "status").stdout, "")
        # Stopping a timer never writes to Jira on its own.
        self.assertEqual(self.server.seen, [])

    def test_overnight_sleep_auto_pause_and_stop_output(self):
        now = int(time.time())
        started = now - 15 * 3600
        last_tick = started + 3600
        self.timers_file().write_text(json.dumps({
            "timers": [{
                "issue": "KEY4REG-7997",
                "running": True,
                "elapsed_seconds": 1800,
                "started_at": started,
                "last_tick": last_tick,
                "updated_at": started,
                "idle_seconds": 900,
                "paused_reason": "",
                "watcher_pid": 999999,
                "run_id": "overnight-1",
            }]
        }), encoding="utf-8")

        status_line = self.bb("timer", "status").stdout.strip().split("\t")
        self.assertEqual(status_line, ["KEY4REG-7997", "paused", "1h 30m", "auto-paused: sleep"])

        stopped = self.bb("timer", "stop").stderr
        self.assertIn("Stopped KEY4REG-7997 after 1h 30m", stopped)
        self.assertIn("auto-paused: sleep", stopped)
        self.assertIn("bb issue worklog KEY4REG-7997 1h30m", stopped)
        self.assertEqual(self.server.seen, [])

    def test_stop_json_and_flags(self):
        now = int(time.time())
        self.timers_file().write_text(json.dumps({
            "timers": [{
                "issue": "KEY4REG-7997",
                "running": False,
                "elapsed_seconds": 5400,
                "started_at": now - 5400,
                "last_tick": now,
                "updated_at": now,
                "idle_seconds": 900,
                "paused_reason": "idle",
                "watcher_pid": 0,
                "run_id": "r1",
            }]
        }), encoding="utf-8")
        stopped = json.loads(self.bb("timer", "stop", "--json", "issue,elapsedSeconds,duration,logDuration,pausedReason").stdout)
        self.assertEqual(stopped, {
            "issue": "KEY4REG-7997",
            "elapsedSeconds": 5400,
            "duration": "1h 30m",
            "logDuration": "1h30m",
            "pausedReason": "idle",
        })

        self.assertIn("pass a full issue key", self.bb("timer", "start", "7997", code=1).stderr)
        self.assertIn("invalid duration", self.bb("timer", "start", "KEY4REG-7997", "--idle", "bogus", code=1).stderr)
        self.bb("timer", "start", "7997", "--repo", "KEY4REG", "--idle", "30m")
        rows = json.loads(self.bb("timer", "status", "--json", "issue,idleTimeoutSeconds").stdout)
        self.assertEqual(rows, [{"issue": "KEY4REG-7997", "idleTimeoutSeconds": 1800}])
        self.bb("timer", "stop", "KEY4REG-7997")
        self.assertEqual(self.bb("timer", "status").stdout, "")


def flatten_cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten_cases(item)
        else:
            yield item


class ParallelRunner(unittest.TextTestRunner):
    """Runs isolated tests across worker threads; browser-login tests share port 8976."""

    def run(self, test):
        cases = list(flatten_cases(test))
        jobs = int(os.environ.get("BB_E2E_JOBS") or min(8, os.cpu_count() or 4))
        if jobs <= 1 or len(cases) <= 1 or self.failfast:
            return super().run(test)
        result = self._makeResult()
        result.failfast = self.failfast
        result.buffer = self.buffer
        result.tb_locals = self.tb_locals
        start = time.perf_counter()
        result.startTestRun()
        result_lock = threading.Lock()
        browser_lock = threading.Lock()

        def run_one(case):
            local = unittest.TestResult()
            if isinstance(case, Auth):
                with browser_lock:
                    case.run(local)
            else:
                case.run(local)
            with result_lock:
                result.testsRun += local.testsRun
                result.errors.extend(local.errors)
                result.failures.extend(local.failures)
                result.skipped.extend(local.skipped)
                result.expectedFailures.extend(local.expectedFailures)
                result.unexpectedSuccesses.extend(local.unexpectedSuccesses)
                if result.showAll:
                    label = ("ERROR" if local.errors else "FAIL" if local.failures else f"skipped {local.skipped[0][1]!r}" if local.skipped else "ok")
                    self.stream.writeln(f"{result.getDescription(case)} ... {label}")
                elif result.dots:
                    mark = "E" if local.errors else "F" if local.failures else "s" if local.skipped else "x" if local.expectedFailures else "u" if local.unexpectedSuccesses else "."
                    self.stream.write(mark)
                self.stream.flush()

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
                list(pool.map(run_one, cases))
        finally:
            result.stopTestRun()

        taken = time.perf_counter() - start
        if result.dots or result.showAll:
            self.stream.writeln()
        result.printErrors()
        self.stream.writeln(result.separator2)
        self.stream.writeln(f"Ran {result.testsRun} test{'s' if result.testsRun != 1 else ''} in {taken:.3f}s")
        self.stream.writeln()
        infos = []
        if not result.wasSuccessful():
            self.stream.write("FAILED")
            if result.failures:
                infos.append(f"failures={len(result.failures)}")
            if result.errors:
                infos.append(f"errors={len(result.errors)}")
        else:
            self.stream.write("OK")
        if result.skipped:
            infos.append(f"skipped={len(result.skipped)}")
        if result.expectedFailures:
            infos.append(f"expected failures={len(result.expectedFailures)}")
        if result.unexpectedSuccesses:
            infos.append(f"unexpected successes={len(result.unexpectedSuccesses)}")
        self.stream.writeln(f" ({', '.join(infos)})" if infos else "")
        self.stream.flush()
        return result


if __name__ == "__main__":
    unittest.main(testRunner=ParallelRunner)
