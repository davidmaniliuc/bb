#!/usr/bin/env python3
"""Run the built bb against a stand-in for Bitbucket on this machine.

usage: tests/e2e.py [-k TEXT] [unittest options]

Needs ./bb (`blood build bb.main -o ./bb`). Nothing leaves the machine and no real login is
touched: each test has its own home folder, git configuration and, on macOS, keychain.
"""
import base64
import http.server
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlsplit

ROOT = pathlib.Path(__file__).resolve().parent.parent
WINDOWS = sys.platform == "win32"
BB = ROOT / ("bb.exe" if WINDOWS else "bb")
TOKEN = 'ATATT3x"Ff\\GF0_secret=1A2B'
EMAIL = "ana@example.com"
KNOWN = [
    (methods.split(), re.compile("^" + re.sub(r"\{(path|name)\}", ".+", path).replace("{", "(?P<_").replace("}", ">[^/]+)") + "/?$"))
    for methods, path in (
        line.rsplit(" ", 1) for line in (ROOT / "tests/bitbucket_paths.txt").read_text(encoding="utf-8").splitlines() if line[0] != "#"
    )
]


class Bitbucket(http.server.BaseHTTPRequestHandler):
    """Answers from `server.answers`, and refuses anything the real API doesn't have."""

    def handle_any(self):
        url = urlsplit(self.path)
        path = url.path.removeprefix("/2.0")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append({
            "method": self.command, "path": path, "query": parse_qs(url.query, keep_blank_values=True),
            "auth": self.headers.get("Authorization"), "headers": dict(self.headers), "body": body.decode(),
        })
        basic = "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
        if self.headers.get("Authorization") not in (basic, f"Bearer {TOKEN}"):
            return self.reply(401, {"type": "error", "error": {"message": "Token is invalid, expired, or not supported for this endpoint."}})
        if not any(self.command in methods and shape.match(path) for methods, shape in KNOWN):
            return self.reply(418, {"error": {"message": f"the API has no {self.command} {path}"}})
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
        for name in (EMAIL, "ana"):
            subprocess.run(["cmdkey", f"/delete:{self.env['BB_KEYCHAIN']}bb:bitbucket.org:{name}"], capture_output=True)

    def spies(self):
        """Stand-ins that log the arguments curl, security and git get, then run the real ones."""
        folder = self.home / "spies"
        folder.mkdir()
        self.arguments = self.home / "arguments"
        self.arguments.touch()
        if WINDOWS:
            return folder
        for name in ("curl", "security", "git"):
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
        self.bb("api", "-X", "GET", "repositories/a/b/pullrequests", "-f", "state[]=OPEN", "-f", "state[]=MERGED", "-f", 'q=title ~ "a&b"')
        self.assertEqual(self.last()["query"], {"state": ["OPEN", "MERGED"], "q": ['title ~ "a&b"']})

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

    def test_flag_rules(self):
        self.assertIn("not supported for non-GET", self.bb("api", "x", "--paginate", "-X", "POST", code=1).stderr)
        self.assertIn("accepts 1 arg(s), received 0", self.bb("api", code=1).stderr)
        self.assertIn("isn't available", self.bb("api", "user", "--template", "{{.}}", code=1).stderr)


if __name__ == "__main__":
    unittest.main()
