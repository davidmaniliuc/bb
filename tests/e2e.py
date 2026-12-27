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


class Pulls(Case):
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
                                      'reviewers.nickname = "bo"'])
        self.bb("pr", "list", "--head", 'x" OR id > 0 OR title = "')
        self.assertEqual(self.last()["query"]["q"], ['source.branch.name = "x\\" OR id > 0 OR title = \\""'])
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

    def test_terminal_commands_in_text_are_disarmed(self):
        self.answers["GET", f"{PULLS}/12"] = pull(title="a\x1b]0;evil\x07b")
        self.assertTrue(self.bb("pr", "view", "12").stdout.startswith("title:\ta^[]0;evil^Gb\n"))

    def test_checks_exit_codes(self):
        path = ("GET", f"{PULLS}/12/statuses")
        self.answers[path] = {"values": [check("build", "SUCCESSFUL"), check("lint", "STOPPED")]}
        self.assertEqual(self.bb("pr", "checks", "12").stdout, "build\tpass\t1m5s\thttps://ci.example/build\tbuild ran\n"
                         "lint\tfail\t1m5s\thttps://ci.example/lint\tlint ran\n")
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

    def test_edit_keeps_what_it_does_not_change(self):
        self.answers["PUT", f"{PULLS}/12"] = lambda seen: pull()
        self.assertEqual(self.bb("pr", "edit", "12", "-F", "-", stdin="new body").stdout, "https://bitbucket.org/acme/shop/pull-requests/12\n")
        self.assertEqual(self.body(), {"description": "new body", "title": "Fix the cart", "reviewers": [{"uuid": "{ana}"}, {"uuid": "{bo}"}]})
        self.bb("pr", "edit", "12", "-t", "T", "-B", "dev", "--remove-reviewer", "@me")
        self.assertEqual(self.body(), {"title": "T", "destination": {"branch": {"name": "dev"}}, "reviewers": [{"uuid": "{bo}"}]})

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
        ssh = self.home / "ssh.py"
        ssh.write_text(f"import subprocess, sys\nsys.exit(subprocess.call(['git', 'upload-pack', {str(bare)!r}]))\n")
        self.env["GIT_SSH_COMMAND"] = f'"{pathlib.Path(sys.executable).as_posix()}" "{ssh.as_posix()}"'
        self.git("remote", "set-url", "origin", "git@bitbucket.org:acme/shop.git")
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
        self.answers["GET", f"{PULLS}/12"] = pull(source="bo/shop")
        self.bb("pr", "co", "12", "-b", "theirs")
        self.assertEqual((self.git("branch", "--show-current"), self.git("rev-parse", "HEAD")), ("theirs", tip))
        self.assertEqual(self.git("config", "branch.theirs.remote"), "https://bitbucket.org/bo/shop.git")
        self.answers["GET", f"{PULLS}/12"] = pull(head="--upload-pack=evil")
        self.assertIn("invalid branch name", self.bb("pr", "checkout", "12", code=1).stderr)

    def test_missing_commands_say_what_to_do(self):
        for command in ("reopen", "revert", "update-branch", "lock"):
            self.assertIn("Instead, ", self.bb("pr", command, "12", code=1).stderr)


if __name__ == "__main__":
    unittest.main()
