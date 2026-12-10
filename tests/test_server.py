"""`loopn serve`: what the page may read, what it may change, and who may ask."""
import http.client
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from loopn import Store
from loopn.server import Dashboard, allowed_host, make_server

from support import REPO_ROOT, CliCase

TOKEN = "t0ken-" + "x" * 20
POLICY = {"remote": "/nowhere/calc.git", "base": "main", "test_command": ["true"], "required_checks": ["ci"],
          "autonomy": {"level": "supervised"}}


def manifest(names=("mul",), after=None, attempts=2):
    after = after or {}
    return {"scope": {"paths": ["src/**"]}, "limits": {"max_attempts": attempts, "runtime_seconds": 60},
            "tasks": [{"id": name, "kind": "code", "depends_on": after.get(name, []), "acceptance": "implement " + name}
                      for name in names]}


class ServerCase(unittest.TestCase):
    repository = "acme/calc"
    agent_list = ({"name": "claude", "kind": "claude", "model": None}, {"name": "codex", "kind": "codex", "model": "m"})

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-serve-")
        self.home = Path(self.temp.name) / "home"
        self.now = [1000.0]
        clock = lambda: self.now[0]
        self.store = Store(self.home / "loopn.sqlite", clock=clock, exclusive=False)    # the test's own connection
        shared = Store(self.home / "loopn.sqlite", clock=clock, exclusive=False, threads=True)
        self.agents = [dict(agent) for agent in self.agent_list]
        self.server = make_server(shared, self.home, repository=self.repository, port=0, token=TOKEN, agents=self.agents,
                                  web_url="https://github.com", hosts=["loopn.example"])
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.shared = shared

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(10)
        self.server.server_close()
        self.shared.close()
        self.store.close()
        self.temp.cleanup()

    # ---- helpers -------------------------------------------------------------------------------

    def call(self, method, path, body=None, token=TOKEN, headers=None, raw=None):
        sent = dict(headers or {})
        if token:
            sent.setdefault("Authorization", "Bearer " + token)
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            sent.setdefault("Content-Type", "application/json")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body=data, headers=sent)
            response = connection.getresponse()
            payload = response.read()
        finally:
            connection.close()
        kind = response.getheader("Content-Type", "")
        return response.status, (json.loads(payload) if kind.startswith("application/json") else payload.decode()), response

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body={} if body is None else body, **kw)

    def state(self):
        status, body, _ = self.get("/api/state")
        self.assertEqual(status, 200)
        return body

    def project(self, policy=None):
        self.project_id = self.store.project("Calc", self.repository, policy or POLICY)
        return self.project_id

    def plan(self, text, names=("mul",), **kw):
        """A goal with a plan that waits for the owner (the supervised flow)."""
        goal = self.store.add_goal(self.project_id, text)
        phase = self.store.plan_goal(goal, manifest(names, **kw))
        self.store.set_goal(goal, "NEEDS_OWNER", "autonomy level is supervised")
        return goal, phase

    def approve(self, phase):
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)

    def phase_row(self, phase):
        return next(p for p in self.store.read("phases") if p["id"] == phase)

    def put_live(self, name, *events):
        directory = self.home / "live"
        directory.mkdir(exist_ok=True)
        with open(directory / name, "a") as handle:
            for kind, text in events:
                handle.write(json.dumps({"at": 1.0, "k": kind, "x": text}) + "\n")


class Access(ServerCase):
    def test_the_page_needs_no_token_and_carries_no_data(self):
        status, page, response = self.get("/", token=None)
        self.assertEqual(status, 200)
        self.assertTrue(response.getheader("Content-Type").startswith("text/html"))
        self.assertNotIn("acme/calc", page)
        nonce = re.search(r"Content-Security-Policy", str(response.msg)) and re.search(
            r"script-src 'nonce-([\w-]+)'", response.getheader("Content-Security-Policy")).group(1)
        self.assertIn('<script type="module" nonce="%s">' % nonce, page)
        self.assertIn('<style nonce="%s">' % nonce, page)
        self.assertNotIn("__NONCE__", page)
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")

    def test_every_page_load_gets_its_own_nonce(self):
        seen = {re.search(r"nonce-([\w-]+)", self.get("/", token=None)[2].getheader("Content-Security-Policy")).group(1)
                for _ in range(3)}
        self.assertEqual(len(seen), 3)

    def test_the_policy_allows_nothing_but_this_page_and_its_own_api(self):
        policy = self.get("/", token=None)[2].getheader("Content-Security-Policy")
        for part in ("default-src 'none'", "connect-src 'self'", "frame-ancestors 'none'", "base-uri 'none'", "form-action 'none'"):
            self.assertIn(part, policy)
        self.assertNotIn("unsafe", policy)

    def test_the_page_uses_nothing_the_policy_would_block(self):
        page = self.get("/", token=None)[1]
        self.assertNotRegex(page, r'\sstyle="')                         # inline style attributes are refused by the policy
        self.assertNotRegex(page, r"""\son[a-z]+=["']""")               # so are inline event handlers
        self.assertNotRegex(page, r"""<(script|link|img|iframe)[^>]+(src|href)=""")   # everything is in the page itself
        self.assertNotRegex(page, r"""@import|url\(\s*['"]?https?:""")       # no stylesheet or font from elsewhere
        # The only addresses in the page are XML namespaces, the address React's error messages point to, and the public
        # ntfy server the settings page suggests for phone notices (text it shows and saves; the controller posts there).
        self.assertEqual(set(re.findall(r"https?://[^\s\"'`/]+", page))
                         - {"http://www.w3.org", "https://react.dev", "https://ntfy.sh"}, set())

    def test_the_dashboard_builds_no_markup_from_data(self):
        """React escapes what it renders; the page's own code never hands it markup or evaluates text."""
        source = REPO_ROOT / "web" / "src"
        if not source.is_dir():
            self.skipTest("the dashboard source is not in this checkout")
        code = "\n".join(path.read_text() for path in source.rglob("*.ts*"))
        for banned in ("dangerouslySetInnerHTML", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
                       "eval(", "new Function", "localStorage.setItem(\"loopn-token"):
            self.assertNotIn(banned, code)

    def test_the_page_in_the_package_is_built_from_the_dashboard_source(self):
        """The page in the package has the dashboard's features: `cd web && npm run build` was run after changing it."""
        source, page = REPO_ROOT / "web" / "src", Path(__file__).resolve().parent.parent / "loopn" / "web" / "index.html"
        if not source.is_dir():
            self.skipTest("the dashboard source is not in this checkout")
        text = page.read_text()
        for marker in ("Model routing", "Subscriptions", "Needs attention", "Mark ready", "/api/control", "Let it merge",
                       "/api/settings", "/api/limits/refresh", "Random topic", "/api/logins", "Start sign-in", "Sign in again"):
            self.assertIn(marker, text, "rebuild the dashboard: cd web && npm run build")

    def test_the_api_needs_the_token(self):
        for token, headers in ((None, {}), ("wrong-token-wrong-token", {}), (TOKEN[:-1], {}), (TOKEN + "x", {}),
                               (None, {"Authorization": "Basic " + TOKEN}), (None, {"Authorization": TOKEN}),
                               (None, {"Authorization": "Bearer "})):
            status, body, response = self.get("/api/state", token=token, headers=headers)
            self.assertEqual(status, 401, (token, headers))
            self.assertEqual(response.getheader("WWW-Authenticate"), "Bearer")
            self.assertNotIn("goals", body)
        self.assertEqual(self.get("/api/state")[0], 200)

    def test_a_token_in_the_address_does_not_count(self):
        self.assertEqual(self.get("/api/state?token=" + TOKEN, token=None)[0], 401)

    def test_nothing_changes_without_the_token(self):
        self.project()
        phase = self.plan("goal")[1]
        for path, body in (("/api/goals", {"text": "sneaky"}), ("/api/phases/%s/decision" % phase,
                                                                  {"hash": self.phase_row(phase)["hash"], "approve": True})):
            self.assertEqual(self.post(path, body, token=None)[0], 401)
        self.assertEqual([g["text"] for g in self.store.read("goals")], ["goal"])
        self.assertEqual(self.phase_row(phase)["state"], "AWAITING_APPROVAL")

    def test_the_host_header_must_name_this_server(self):
        for host, status in (("evil.example", 421), ("evil.example:8470", 421), ("localhost.evil.example", 421), ("", 421),
                             ("user@localhost", 421), ("localhost:%d" % self.port, 200), ("127.0.0.1", 200),
                             ("[::1]:8470", 200), ("10.1.2.3:8470", 200), ("LOCALHOST", 200), ("loopn.example", 200),
                             ("Loopn.Example:9", 200)):
            self.assertEqual(self.get("/", token=None, headers={"Host": host})[0], status, host)
            self.assertEqual(self.get("/api/state", headers={"Host": host})[0], status, host)

    def test_no_cross_origin_access_is_ever_granted(self):
        for call in (lambda: self.get("/", token=None, headers={"Origin": "https://evil.example"}),
                     lambda: self.get("/api/state", headers={"Origin": "https://evil.example"}),
                     lambda: self.call("OPTIONS", "/api/goals", headers={"Origin": "https://evil.example",
                                                                         "Access-Control-Request-Method": "POST"})):
            response = call()[2]
            self.assertFalse([h for h, _ in response.getheaders() if h.lower().startswith("access-control-")])
        self.assertEqual(self.call("OPTIONS", "/api/goals")[0], 405)

    def test_unknown_paths_and_methods(self):
        self.assertEqual(self.get("/nothing", token=None)[0], 404)
        self.assertEqual(self.get("/api/nothing")[0], 404)
        self.assertEqual(self.get("/api/goals")[0], 404)                  # only POST
        self.assertEqual(self.call("PUT", "/api/goals", body={})[0], 405)
        self.assertEqual(self.call("DELETE", "/api/state")[0], 405)
        self.assertEqual(self.get("/favicon.ico", token=None)[0], 204)

    def test_a_token_that_is_too_short_is_refused(self):
        with self.assertRaises(ValueError):
            make_server(self.shared, self.home, repository="a/b", port=0, token="short")

    def test_a_server_that_does_not_look_names_up_binds_and_serves_ipv6_or_ipv4(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_host_names_are_judged_by_what_they_name(self):
        names = {"loopn.example"}
        for header in ("localhost", "localhost:1", "127.0.0.1:80", "[::1]", "[::1]:99", "192.0.2.5", "loopn.example:5"):
            self.assertTrue(allowed_host(header, names), header)
        for header in (None, "", "evil.example", "a@localhost", "localhost@evil.example", "[::1", "evil.example:x"):
            self.assertFalse(allowed_host(header, names), header)


class State(ServerCase):
    def test_before_anything_is_registered(self):
        state = self.state()
        self.assertEqual((state["project"], state["goals"], state["events"]), (None, [], []))
        self.assertEqual([a["name"] for a in state["agents"]], ["claude", "codex"])
        self.assertEqual(state["controller"], {"running": False, "last_seen": None, "paused": None, "restart": None,
                                               "limits_requested": None})

    def test_goals_come_newest_first_with_their_plan_and_tasks(self):
        self.project()
        self.store.add_goal(self.project_id, "first")
        self.now[0] += 10
        goal, phase = self.plan("second", names=("mul", "docs"), after={"docs": ["mul"]})
        state = self.state()
        self.assertEqual([g["text"] for g in state["goals"]], ["second", "first"])
        waiting = state["goals"][0]
        self.assertEqual((waiting["state"], waiting["reason"]), ("NEEDS_OWNER", "autonomy level is supervised"))
        self.assertEqual(waiting["phase"]["state"], "AWAITING_APPROVAL")
        self.assertEqual(waiting["phase"]["hash"], self.phase_row(phase)["hash"])
        self.assertEqual(waiting["phase"]["tasks"], [])                       # tasks exist once the plan is approved
        planned = waiting["phase"]["planned"]
        self.assertEqual([(t["name"], t["after"]) for t in planned["tasks"]], [("mul", []), ("docs", ["mul"])])
        self.assertEqual(planned["limits"], {"max_attempts": 2, "runtime_seconds": 60})
        self.assertEqual(planned["scope"], {"paths": ["src/**"]})
        self.assertIsNone(state["goals"][1]["phase"])
        self.approve(phase)
        approved = self.state()["goals"][0]["phase"]
        self.assertIsNone(approved["planned"])
        self.assertEqual([(t["name"], t["state"], t["after"], t["max_attempts"]) for t in approved["tasks"]],
                         [("mul", "QUEUED", [], 2), ("docs", "QUEUED", ["mul"], 2)])

    def test_the_limit_of_a_task_counts_the_attempt_the_owner_added_by_taking_it_up_again(self):
        self.project()
        goal, phase = self.plan("add mul")                                    # two attempts
        self.approve(phase)
        for _ in range(2):
            attempt = self.store.claim("controller")
            self.store.fail(attempt["id"], attempt["fence"], "verification: the tests failed")
        task = self.state()["goals"][0]["phase"]["tasks"][0]
        self.assertEqual((task["state"], task["used"], task["max_attempts"]), ("BLOCKED", 2, 2))
        self.store.retry(self.store.read("tasks")[0]["id"])
        task = self.state()["goals"][0]["phase"]["tasks"][0]
        self.assertEqual((task["state"], task["used"], task["max_attempts"]), ("QUEUED", 2, 3))

    def test_an_attempt_shows_its_stage_agent_pull_request_and_live_file(self):
        self.project()
        goal, phase = self.plan("add mul")
        self.approve(phase)
        attempt = self.store.claim("controller")
        self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", adapter="claude", base_sha="a" * 40)
        self.put_live("attempt-%s.jsonl" % attempt["id"], ("say", "hi"))
        task = self.state()["goals"][0]["phase"]["tasks"][0]
        self.assertEqual((task["state"], task["used"]), ("ACTIVE", 1))
        shown = task["attempts"][0]
        self.assertEqual((shown["n"], shown["state"], shown["stage"], shown["agent"], shown["live"]),
                         (1, "RUNNING", "WORKSPACE", "claude", True))
        self.assertIsNone(shown["pr_url"])
        self.store.advance(attempt["id"], attempt["fence"], "FROZEN", tree_sha="b" * 40)
        self.store.advance(attempt["id"], attempt["fence"], "VERIFIED")
        self.store.advance(attempt["id"], attempt["fence"], "PUBLISHED", commit_sha="c" * 40, branch="loopn/mul", pr_number=7)
        shown = self.state()["goals"][0]["phase"]["tasks"][0]["attempts"][0]
        self.assertEqual((shown["pr"], shown["pr_url"], shown["branch"]), (7, "https://github.com/acme/calc/pull/7", "loopn/mul"))

    def test_a_pull_request_link_is_built_only_from_a_plain_repository_name(self):
        self.repository = "acme/calc"
        self.project(POLICY)
        self.store.db.execute("UPDATE projects SET repository=?", ("acme/calc\"><script>",))
        goal, phase = self.plan("x")
        self.approve(phase)
        self.store.db.execute("UPDATE goals SET project_id=project_id")
        attempt = self.store.claim("c")
        self.store.advance(attempt["id"], attempt["fence"], "PUBLISHED", pr_number=1)
        for goal in self.state()["goals"]:
            for task in (goal["phase"] or {}).get("tasks", []):
                self.assertTrue(all(a["pr_url"] is None for a in task["attempts"]))

    def test_acceptance_tests_are_counted_never_shown(self):
        self.project()
        goal, phase = self.plan("add mul")
        self.approve(phase)
        task = self.store.read("tasks")[0]["id"]
        self.store.set_hidden(task, {"tests/test_a.py": "SECRET_TEST_BODY", "tests/test_b.py": "x"},
                              {"tests/test_a.py": "SECRET_CANARY_BODY"}, ["SECRET_BEHAVIOR"])
        response = self.get("/api/state")
        self.assertEqual(response[1]["goals"][0]["phase"]["tasks"][0]["tests"], 2)
        self.assertTrue(all(word not in json.dumps(response[1]) for word in ("SECRET_TEST_BODY", "SECRET_CANARY_BODY")))

    def test_the_remote_and_its_credentials_are_never_sent(self):
        self.project({**POLICY, "remote": "https://x-access-token:SECRETTOKEN@github.com/acme/calc.git"})
        self.assertNotIn("SECRETTOKEN", json.dumps(self.state()))
        self.assertEqual(self.state()["project"], {"name": "Calc", "repository": "acme/calc", "base": "main",
                                                    "autonomy": "supervised", "url": "https://github.com/acme/calc"})

    def test_plans_proposed_by_hand_are_listed(self):
        self.project()
        phase = self.store.phase(self.project_id, 1, manifest())
        self.approve(phase)
        goals = self.state()["goals"]
        self.assertEqual((goals[0]["state"], goals[0]["id"], goals[0]["phase"]["tasks"][0]["name"]), ("MANUAL", None, "mul"))

    def test_agents_show_their_cooldown_until_it_ends(self):
        self.store.agent_down("codex", "quota_exhausted", 1900.0, "usage limit reached")
        codex = {a["name"]: a for a in self.state()["agents"]}["codex"]
        self.assertEqual((codex["status"], codex["until"], codex["reason"]), ("quota_exhausted", 1900.0, "usage limit reached"))
        self.assertEqual({a["name"]: a["status"] for a in self.state()["agents"]}["claude"], "ready")
        self.now[0] = 1901.0
        self.assertEqual({a["name"]: a["status"] for a in self.state()["agents"]}["codex"], "ready")

    def test_agents_show_how_their_attempts_ended(self):
        self.project()
        _, phase = self.plan("two things", names=("mul", "docs"))
        self.approve(phase)
        merged = self.store.claim("w")
        self.store.advance(merged["id"], merged["fence"], "WORKSPACE", adapter="claude", base_sha="b" * 40)
        self.store.complete(merged["id"], merged["fence"], "m" * 40)
        self.now[0] += 1
        rejected = self.store.claim("w")
        self.store.advance(rejected["id"], rejected["fence"], "WORKSPACE", adapter="claude", base_sha="b" * 40)
        self.store.fail(rejected["id"], rejected["fence"], "verification: no changes")
        agents = {a["name"]: a for a in self.state()["agents"]}
        self.assertEqual((agents["claude"]["judged"], agents["claude"]["merged"]), (2, 1))
        self.assertEqual((agents["codex"]["judged"], agents["codex"]["merged"]), (0, 0))

    def test_the_record_is_the_latest_attempts_when_a_window_is_set(self):
        self.project()
        _, phase = self.plan("two things", names=("mul", "docs"))
        self.approve(phase)
        for reason in ("verification: no changes", None):
            attempt = self.store.claim("w")
            self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", adapter="claude", base_sha="b" * 40)
            self.now[0] += 1
            if reason:
                self.store.fail(attempt["id"], attempt["fence"], reason)
            else:
                self.store.complete(attempt["id"], attempt["fence"], "m" * 40)
        latest = Dashboard(self.store, self.home, repository=self.repository, agents=self.agents, window=1).state()
        claude = {a["name"]: a for a in latest["agents"]}["claude"]
        self.assertEqual((claude["judged"], claude["merged"]), (1, 1))
        everything = Dashboard(self.store, self.home, repository=self.repository, agents=self.agents).state()
        claude = {a["name"]: a for a in everything["agents"]}["claude"]
        self.assertEqual((claude["judged"], claude["merged"]), (2, 1))

    def test_the_page_can_tell_whether_a_controller_is_running(self):
        self.assertFalse(self.state()["controller"]["running"])
        self.store.note_controller("controller-1")
        self.assertEqual(self.state()["controller"], {"running": True, "paused": None, "restart": None,
                                                      "limits_requested": None})
        self.now[0] += 9
        self.assertTrue(self.state()["controller"]["running"])
        self.now[0] += 2
        self.assertEqual(self.state()["controller"], {"running": False, "last_seen": 1000.0, "paused": None,
                                                      "restart": None, "limits_requested": None})
        self.store.note_controller("controller-1")
        self.store.controller_stopped()
        self.assertEqual(self.state()["controller"], {"running": False, "last_seen": None, "paused": None,
                                                      "restart": None, "limits_requested": None})

    def test_only_the_newest_goals_and_events_are_sent(self):
        self.project()
        for number in range(40):
            self.store.add_goal(self.project_id, "goal %d" % number)
            self.now[0] += 1
        state = self.state()
        self.assertEqual(len(state["goals"]), 30)
        self.assertEqual(state["goals"][0]["text"], "goal 39")
        self.assertEqual(len(state["events"]), 40)
        self.assertGreater(state["events"][0]["seq"], state["events"][-1]["seq"])

    def test_a_goal_being_planned_shows_its_live_file(self):
        self.project()
        goal = self.store.add_goal(self.project_id, "plan me")
        self.assertFalse(self.state()["goals"][0]["plan_live"])
        self.put_live("plan-%s.jsonl" % goal, ("note", "planner started"))
        self.assertTrue(self.state()["goals"][0]["plan_live"])

    def test_events_are_short_and_say_what_happened(self):
        self.project()
        goal, phase = self.plan("add mul")
        self.store.agent_down("codex", "auth_expired", 5000.0, "x" * 1000)
        events = self.state()["events"]
        self.assertIn(("agent", "codex", "unavailable"), [(e["entity"], e["id"], e["action"]) for e in events])
        self.assertTrue(all(len(json.dumps(e)) < 600 for e in events))


class Live(ServerCase):
    NAME = "attempt-" + "a" * 32 + ".jsonl"

    def test_events_come_in_order_and_the_reader_continues_where_it_stopped(self):
        self.assertEqual(self.get("/api/live/attempt/" + "a" * 32)[1]["events"], [])
        self.put_live(self.NAME, ("note", "claude started"), ("say", "reading"), ("tool", "read src/calc.py"))
        body = self.get("/api/live/attempt/" + "a" * 32)[1]
        self.assertEqual([(e["k"], e["x"]) for e in body["events"]],
                         [("note", "claude started"), ("say", "reading"), ("tool", "read src/calc.py")])
        self.assertFalse(body["more"])
        self.assertIsNotNone(body["age"])
        self.assertEqual(self.get("/api/live/attempt/%s?after=%d" % ("a" * 32, body["next"]))[1]["events"], [])
        self.put_live(self.NAME, ("done", "finished"))
        later = self.get("/api/live/attempt/%s?after=%d" % ("a" * 32, body["next"]))[1]
        self.assertEqual([e["k"] for e in later["events"]], ["done"])

    def test_a_replaced_file_starts_over(self):
        self.put_live(self.NAME, ("say", "x"))
        body = self.get("/api/live/attempt/%s?after=999999" % ("a" * 32))[1]
        self.assertTrue(body["reset"])
        self.assertEqual(len(body["events"]), 1)

    def test_planner_and_tester_files_have_their_own_addresses(self):
        self.put_live("plan-" + "b" * 32 + ".jsonl", ("say", "planning"))
        self.put_live("tests-" + "c" * 32 + ".jsonl", ("say", "testing"))
        self.assertEqual(self.get("/api/live/plan/" + "b" * 32)[1]["events"][0]["x"], "planning")
        self.assertEqual(self.get("/api/live/tests/" + "c" * 32)[1]["events"][0]["x"], "testing")
        self.assertEqual(self.get("/api/live/attempt/" + "b" * 32)[1]["events"], [])      # plan file is not an attempt

    def test_only_live_files_can_be_named(self):
        (self.home / "live").mkdir(exist_ok=True)
        (self.home / "secret.jsonl").write_text(json.dumps({"k": "say", "x": "SECRET"}) + "\n")
        (self.home / "loopn.sqlite-wal").write_text("x")
        for path in ("/api/live/attempt/../../secret", "/api/live/attempt/..%2F..%2Fsecret", "/api/live/attempt/%2e%2e/secret",
                     "/api/live/other/" + "a" * 32, "/api/live/attempt/" + "A" * 32, "/api/live/attempt/abc",
                     "/api/live/attempt/" + "a" * 65, "/api/live/attempt/" + "a" * 32 + "/x", "/api/live/attempt/",
                     "/api/live/attempt/" + "a" * 32 + "%0a", "/api/live/../state", "/api/live/attempt//" + "a" * 32):
            status, body, _ = self.get(path)
            self.assertIn(status, (400, 404), path)
            self.assertNotIn("SECRET", json.dumps(body), path)

    def test_the_offset_must_be_a_number(self):
        self.assertEqual(self.get("/api/live/attempt/%s?after=abc" % ("a" * 32))[0], 400)

    def test_live_output_needs_the_token(self):
        self.put_live(self.NAME, ("say", "private"))
        status, body, _ = self.get("/api/live/attempt/" + "a" * 32, token=None)
        self.assertEqual(status, 401)
        self.assertNotIn("private", json.dumps(body))


class Actions(ServerCase):
    def test_a_goal_can_be_added(self):
        self.project()
        status, body, _ = self.post("/api/goals", {"text": "  add pow  "})
        self.assertEqual(status, 200)
        goal = next(g for g in self.store.read("goals") if g["id"] == body["id"])
        self.assertEqual((goal["text"], goal["state"]), ("add pow", "QUEUED"))
        self.assertEqual(self.state()["goals"][0]["id"], body["id"])

    def test_a_goal_needs_a_registered_project_and_real_text(self):
        status, body, _ = self.post("/api/goals", {"text": "x"})
        self.assertEqual(status, 409)
        self.assertIn("project add", body["error"])
        self.project()
        for bad in ({}, {"text": ""}, {"text": "   "}, {"text": 5}, {"text": ["x"]}, {"text": "x" * 4001}):
            self.assertEqual(self.post("/api/goals", bad)[0], 400, bad)
        self.assertEqual(self.store.read("goals"), [])

    def test_only_json_is_accepted(self):
        self.project()
        for headers in ({"Content-Type": "text/plain"}, {"Content-Type": "application/x-www-form-urlencoded"}, {}):
            status, _, _ = self.call("POST", "/api/goals", raw=b'{"text": "form post"}', headers=headers)
            self.assertEqual(status, 415, headers)
        self.assertEqual(self.call("POST", "/api/goals", raw=b"{broken", headers={"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.call("POST", "/api/goals", raw=b'["x"]', headers={"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.call("POST", "/api/goals", raw=b'{"text": "ok"}',
                                   headers={"Content-Type": "application/json; charset=utf-8"})[0], 200)
        self.assertEqual([g["text"] for g in self.store.read("goals")], ["ok"])

    def test_a_huge_body_is_refused_before_it_is_read(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(("POST /api/goals HTTP/1.0\r\nHost: localhost\r\nAuthorization: Bearer %s\r\n"
                          "Content-Type: application/json\r\nContent-Length: 10000000\r\n\r\n" % TOKEN).encode())
            self.assertIn(b" 413 ", sock.recv(200))

    def test_a_missing_length_is_refused(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(("POST /api/goals HTTP/1.0\r\nHost: localhost\r\nAuthorization: Bearer %s\r\n"
                          "Content-Type: application/json\r\n\r\n" % TOKEN).encode())
            self.assertIn(b" 411 ", sock.recv(200))

    def test_a_queued_task_can_be_cancelled(self):
        self.project()
        goal, phase = self.plan("add mul")
        self.approve(phase)
        task = self.store.read("tasks")[0]["id"]
        self.assertEqual(self.post("/api/tasks/%s/cancel" % task)[1], {"state": "CANCELLED"})
        self.assertEqual(self.store.read("tasks")[0]["state"], "CANCELLED")
        self.assertEqual(self.post("/api/tasks/%s/cancel" % task)[1], {"state": "CANCELLED"})     # again: no harm

    def test_a_running_task_is_told_to_stop_and_its_attempt_can_be_taken_back(self):
        self.project()
        goal, phase = self.plan("add mul")
        self.approve(phase)
        attempt = self.store.claim("controller")
        self.assertEqual(self.post("/api/tasks/%s/cancel" % attempt["task_id"])[1], {"state": "STOPPING"})
        self.assertEqual(self.store.read("tasks")[0]["state"], "STOPPING")
        self.assertEqual(self.store.read("attempts")[0]["lease_until"], 0)

    def test_cancelling_something_that_does_not_exist(self):
        self.assertEqual(self.post("/api/tasks/%s/cancel" % ("a" * 32))[0], 404)
        self.assertEqual(self.post("/api/tasks/not-an-id/cancel")[0], 404)

    def test_a_plan_is_approved_by_its_hash_and_becomes_tasks(self):
        self.project()
        goal, phase = self.plan("add mul", names=("mul", "docs"))
        digest = self.phase_row(phase)["hash"]
        status, body, _ = self.post("/api/phases/%s/decision" % phase, {"hash": digest, "approve": True})
        self.assertEqual((status, body), (200, {"result": "GRANTED"}))
        self.assertEqual(self.phase_row(phase)["state"], "APPROVED")
        self.assertEqual([t["local_id"] for t in self.store.read("tasks")], ["mul", "docs"])
        approval = self.store.read("approvals")[0]
        self.assertTrue(approval["principal"].startswith("web:"))
        self.assertEqual((approval["subject_hash"], approval["state"]), (digest, "GRANTED"))

    def test_a_plan_can_be_rejected(self):
        self.project()
        goal, phase = self.plan("add mul")
        digest = self.phase_row(phase)["hash"]
        self.assertEqual(self.post("/api/phases/%s/decision" % phase, {"hash": digest, "approve": False})[1], {"result": "REJECTED"})
        self.assertEqual((self.phase_row(phase)["state"], self.store.read("tasks")), ("REJECTED", []))

    def test_the_wrong_hash_approves_nothing(self):
        self.project()
        goal, phase = self.plan("add mul")
        for digest in ("0" * 64, "", self.phase_row(phase)["hash"].upper()):
            status, body, _ = self.post("/api/phases/%s/decision" % phase, {"hash": digest, "approve": True})
            self.assertEqual(status, 409, digest)
        self.assertEqual((self.phase_row(phase)["state"], self.store.read("tasks")), ("AWAITING_APPROVAL", []))

    def test_a_decision_is_made_once(self):
        self.project()
        goal, phase = self.plan("add mul")
        digest = self.phase_row(phase)["hash"]
        self.assertEqual(self.post("/api/phases/%s/decision" % phase, {"hash": digest, "approve": True})[0], 200)
        status, body, _ = self.post("/api/phases/%s/decision" % phase, {"hash": digest, "approve": False})
        self.assertEqual(status, 409)
        self.assertEqual(self.phase_row(phase)["state"], "APPROVED")

    def test_decisions_need_the_right_fields_and_a_real_plan(self):
        self.project()
        goal, phase = self.plan("add mul")
        digest = self.phase_row(phase)["hash"]
        for body in ({}, {"hash": digest}, {"approve": True}, {"hash": digest, "approve": "yes"}, {"hash": 5, "approve": True}):
            self.assertEqual(self.post("/api/phases/%s/decision" % phase, body)[0], 400, body)
        self.assertEqual(self.post("/api/phases/%s/decision" % ("a" * 32), {"hash": digest, "approve": True})[0], 404)
        self.assertEqual(self.phase_row(phase)["state"], "AWAITING_APPROVAL")

    def test_the_controller_picks_up_what_the_page_did(self):
        """After an approval from the page the same store calls the command line uses see the plan as approved."""
        self.project()
        goal, phase = self.plan("add mul")
        self.post("/api/phases/%s/decision" % phase, {"hash": self.phase_row(phase)["hash"], "approve": True})
        attempt = self.store.claim("controller")
        self.assertIsNotNone(attempt)
        self.assertEqual(self.store.context(attempt["id"])["local_id"], "mul")


class Controls(ServerCase):
    """Pausing, retrying a blocked task, and the subscriptions view."""
    agent_list = ({"name": "claude-plan", "kind": "claude", "model": "opus", "effort": "high", "account": "claude",
                   "roles": [{"role": "plan", "rank": 1}]},
                  {"name": "claude-work", "kind": "claude", "model": "sonnet", "effort": None, "account": "claude",
                   "roles": [{"role": "implement", "rank": 1}]},
                  {"name": "codex-work", "kind": "codex", "model": None, "effort": None, "account": "codex",
                   "roles": [{"role": "implement", "rank": 2}]})

    def test_agents_on_one_login_share_a_cooldown_and_say_who_reported_it(self):
        self.store.agent_down("claude-work", "quota_exhausted", 1000 + 600, "Claude usage limit reached")
        state = self.state()
        agents = {agent["name"]: agent for agent in state["agents"]}
        self.assertEqual((agents["claude-plan"]["status"], agents["claude-plan"]["reported_by"]), ("quota_exhausted", "claude-work"))
        self.assertEqual(agents["codex-work"]["status"], "ready")
        self.assertEqual(agents["claude-plan"]["roles"], [{"role": "plan", "rank": 1}])
        accounts = {account["name"]: account for account in state["accounts"]}
        self.assertEqual(accounts["claude"]["agents"], ["claude-plan", "claude-work"])
        self.assertEqual((accounts["claude"]["status"], accounts["claude"]["until"]), ("quota_exhausted", 1600))
        self.assertEqual(accounts["codex"]["status"], "ready")

    def test_usage_is_counted_per_agent_and_per_account_in_each_window(self):
        self.store.agent_run("claude-plan", "plan", 900, 960, "ok")
        self.store.agent_run("claude-work", "implement", 950, 1000, "quota_exhausted")
        self.store.agent_run("codex-work", "implement", 1000 - 6 * 3600, 1000 - 6 * 3600 + 30, "ok")   # outside 5 h
        state = self.state()
        agents = {agent["name"]: agent for agent in state["agents"]}
        self.assertEqual(agents["claude-plan"]["usage"]["5h"]["jobs"], {"plan": 1})
        self.assertEqual(agents["codex-work"]["usage"]["5h"]["runs"], 0)
        self.assertEqual(agents["codex-work"]["usage"]["7d"]["runs"], 1)
        accounts = {account["name"]: account for account in state["accounts"]}
        self.assertEqual(accounts["claude"]["usage"]["5h"], {"runs": 2, "seconds": 110.0, "limited": 1})
        self.assertEqual(len(state["runs"]), 3)

    def test_pause_and_resume_from_the_page(self):
        status, body, _ = self.post("/api/control", {"paused": True})
        self.assertEqual((status, body["changed"]), (200, True))
        self.assertTrue(self.store.paused()["by"].startswith("web:"))
        self.assertTrue(self.state()["controller"]["paused"])
        self.assertFalse(self.post("/api/control", {"paused": True})[1]["changed"])
        self.assertEqual(self.post("/api/control", {"paused": False})[0], 200)
        self.assertIsNone(self.store.paused())
        self.assertEqual(self.post("/api/control", {"paused": "yes"})[0], 400)
        self.assertEqual(self.post("/api/control", {"paused": True}, token=None)[0], 401)
        self.assertIsNone(self.store.paused())

    def blocked(self):
        self.project()
        goal, phase = self.plan("goal")
        self.approve(phase)
        attempt = self.store.claim("controller")
        self.store.fail(attempt["id"], attempt["fence"], "verification: tests failed", retry=False)
        return next(t for t in self.store.read("tasks") if t["phase_id"] == phase)

    def test_retry_a_blocked_task_from_the_page(self):
        task = self.blocked()
        self.assertEqual(task["state"], "BLOCKED")
        status, body, _ = self.post("/api/tasks/%s/retry" % task["id"])
        self.assertEqual((status, body["how"]), (200, "queued"))
        self.assertEqual(next(t for t in self.store.read("tasks") if t["id"] == task["id"])["state"], "QUEUED")
        self.assertEqual(self.post("/api/tasks/%s/retry" % task["id"])[0], 409)        # it is not blocked any more
        self.assertEqual(self.post("/api/tasks/%s/retry" % ("0" * 32))[0], 404)
        self.assertEqual(self.post("/api/tasks/%s/retry" % task["id"], {"new_attempt": "yes"})[0], 400)

    def test_retry_with_new_acceptance_tests_from_the_page(self):
        task = self.blocked()
        self.store.set_hidden(task["id"], {"tests/test_acceptance_mul.py": "x"}, {"tests/test_acceptance_mul.py": "y"},
                              ["checks wording"])
        self.assertEqual(self.post("/api/tasks/%s/retry" % task["id"], {"new_tests": "yes"})[0], 400)
        status, body, _ = self.post("/api/tasks/%s/retry" % task["id"], {"new_tests": True})
        self.assertEqual((status, body["how"]), (200, "queued"))
        self.assertIsNone(self.store.hidden(task["id"]))
        dropped = [e for e in self.store.read("events") if e["action"] == "hidden_tests_dropped"]
        self.assertEqual([json.loads(e["detail"]) for e in dropped], [{"by": "owner"}])

    def test_plan_a_blocked_goal_again_from_the_page(self):
        task = self.blocked()                    # a goal whose plan ran
        goal = self.store.add_goal(self.project_id, "a goal the planner could not plan")
        self.store.set_goal(goal, "BLOCKED", "planner did not produce a usable plan: model not found")
        page = next(g for g in self.state()["goals"] if g["id"] == goal)
        self.assertTrue(page["replannable"])
        status, body, _ = self.post("/api/goals/%s/retry" % goal)
        self.assertEqual((status, body), (200, {"state": "QUEUED"}))
        self.assertEqual(next(g for g in self.store.read("goals") if g["id"] == goal)["state"], "QUEUED")
        self.assertEqual(self.post("/api/goals/%s/retry" % goal)[0], 409)               # it is not blocked any more
        self.assertEqual(self.post("/api/goals/%s/retry" % ("0" * 32))[0], 404)
        self.assertEqual(self.post("/api/goals/%s/retry" % goal, token=None)[0], 401)
        held = next(g for g in self.store.read("goals") if g["phase_id"] == task["phase_id"])
        self.store.set_goal(held["id"], "BLOCKED", "task t: tests failed")
        self.assertTrue(next(g for g in self.state()["goals"] if g["id"] == held["id"])["replannable"])
        self.assertEqual(self.post("/api/goals/%s/retry" % held["id"])[0], 200)    # what is left of it is planned again
        self.assertEqual(next(g for g in self.store.read("goals") if g["id"] == held["id"])["phase_id"], task["phase_id"])

    def test_make_a_goal_wait_for_another_from_the_page(self):
        self.project()
        first = self.store.add_goal(self.project_id, "add the index")
        second = self.store.add_goal(self.project_id, "show what the index holds")
        status, body, _ = self.post("/api/goals/%s/needs" % second, {"goal": first, "why": "it reads the index"})
        self.assertEqual((status, body), (200, {"needs": [first]}))
        page = next(g for g in self.state()["goals"] if g["id"] == second)
        self.assertEqual([(n["id"], n["state"], n["why"], n["source"]) for n in page["needs"]],
                         [(first, "QUEUED", "it reads the index", "owner")])
        self.assertEqual(self.post("/api/goals/%s/needs" % first, {"goal": second})[0], 409)    # each other
        self.assertEqual(self.post("/api/goals/%s/needs" % second, {"goal": "0" * 32})[0], 404)
        self.assertEqual(self.post("/api/goals/%s/needs" % second, {"goal": first, "wait": "no"})[0], 400)
        self.assertEqual(self.post("/api/goals/%s/needs" % second, {"goal": first, "wait": False})[1], {"needs": []})
        self.assertEqual(next(g for g in self.state()["goals"] if g["id"] == second)["needs"], [])

    def test_mark_an_account_ready_from_the_page(self):
        self.store.agent_down("claude-work", "quota_exhausted", 1000 + 600, "limit")
        status, body, _ = self.post("/api/agents/claude-plan/ready")
        self.assertEqual((status, body), (200, {"cleared": ["claude-work"], "agents": ["claude-plan", "claude-work"]}))
        self.assertEqual(self.store.agents_down(), {})
        self.assertEqual(self.post("/api/agents/nobody/ready")[0], 404)
        self.assertEqual(self.post("/api/agents/..%2F/ready")[0], 404)
        self.assertEqual(self.post("/api/agents/claude-plan/ready", token=None)[0], 401)



def _git(cwd, *args, env=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                          "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", **(env or {})}).stdout.strip()


class Changes(ServerCase):
    """What an attempt changed, and letting a supervised pull request merge."""

    def attempt_with_change(self, stage="WORKSPACE"):
        """An attempt whose change is in the controller's copy of the repository, at `stage`."""
        self.project()
        phase = self.plan("add mul")[1]
        self.approve(phase)
        work = Path(self.temp.name) / "work"
        work.mkdir()
        _git(work, "init", "-q", "-b", "main")
        (work / "src").mkdir()
        (work / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        (work / "old.txt").write_text("gone soon\n")
        _git(work, "add", "-A")
        _git(work, "commit", "-q", "-m", "base")
        base = _git(work, "rev-parse", "HEAD")
        (work / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n")
        (work / "old.txt").unlink()
        (work / "logo.bin").write_bytes(b"\x00\x01\x02binary")
        _git(work, "add", "-A")
        _git(work, "commit", "-q", "-m", "mul")
        head = _git(work, "rev-parse", "HEAD")
        tree = _git(work, "rev-parse", "HEAD^{tree}")
        repos = self.home / "repos"
        repos.mkdir(parents=True, exist_ok=True)
        _git(Path(self.temp.name), "clone", "-q", "--bare", str(work), str(repos / (self.project_id + ".git")))
        attempt = self.store.claim("controller")
        self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", adapter="claude", base_sha=base)
        if stage != "WORKSPACE":
            self.store.advance(attempt["id"], attempt["fence"], "FROZEN", tree_sha=tree)
        if stage in ("PUBLISHED", "CI_GREEN"):
            self.store.advance(attempt["id"], attempt["fence"], "VERIFIED")
            self.store.advance(attempt["id"], attempt["fence"], "PUBLISHED", commit_sha=head, branch="loopn/mul", pr_number=7)
        if stage == "CI_GREEN":
            self.store.advance(attempt["id"], attempt["fence"], "CI_GREEN")
        return attempt["id"], base, head, tree

    def test_the_change_is_shown_file_by_file(self):
        attempt, base, head, tree = self.attempt_with_change("FROZEN")
        shown = self.state()["goals"][0]["phase"]["tasks"][0]["attempts"][0]
        self.assertTrue(shown["changed"])
        status, diff, _ = self.get("/api/attempts/%s/diff" % attempt)
        self.assertEqual(status, 200, diff)
        self.assertEqual((diff["base"], diff["head"], diff["pr"], diff["cut"]), (base, tree, False, False))
        files = {f["path"]: f for f in diff["files"]}
        self.assertEqual((files["src/calc.py"]["added"], files["src/calc.py"]["removed"]), (4, 0))
        self.assertEqual((files["old.txt"]["added"], files["old.txt"]["removed"]), (0, 1))
        self.assertTrue(files["logo.bin"]["binary"])
        self.assertIn("+def mul(a, b):", diff["diff"])
        self.assertIn("-gone soon", diff["diff"])

    def test_once_published_the_pull_requests_commit_is_shown(self):
        attempt, base, head, tree = self.attempt_with_change("PUBLISHED")
        status, diff, _ = self.get("/api/attempts/%s/diff" % attempt)
        self.assertEqual((status, diff["head"], diff["pr"]), (200, head, True))

    def test_no_change_yet_or_no_such_attempt(self):
        attempt = self.attempt_with_change("WORKSPACE")[0]
        self.assertFalse(self.state()["goals"][0]["phase"]["tasks"][0]["attempts"][0]["changed"])
        self.assertEqual(self.get("/api/attempts/%s/diff" % attempt)[0], 409)
        self.assertEqual(self.get("/api/attempts/%s/diff" % ("0" * 32))[0], 404)
        self.assertEqual(self.get("/api/attempts/%s/diff" % attempt, token=None)[0], 401)

    def test_a_waiting_pull_request_can_be_let_merge_at_the_commit_the_owner_saw(self):
        attempt, base, head, tree = self.attempt_with_change("CI_GREEN")
        shown = self.state()["goals"][0]["phase"]["tasks"][0]["attempts"][0]
        self.assertEqual((shown["stage"], shown["commit"], shown["merge_approved"]), ("CI_GREEN", head, False))
        self.assertEqual(self.post("/api/attempts/%s/merge" % attempt, {"sha": "a" * 40})[0], 409)
        self.assertEqual(self.post("/api/attempts/%s/merge" % attempt, {"sha": "not a sha"})[0], 400)
        self.assertEqual(self.post("/api/attempts/%s/merge" % attempt, {})[0], 400)
        self.assertEqual(self.post("/api/attempts/%s/merge" % ("0" * 32), {"sha": head})[0], 404)
        self.assertEqual(self.post("/api/attempts/%s/merge" % attempt, {"sha": head}, token=None)[0], 401)
        self.assertFalse(self.store.merge_approved(attempt, head))
        status, body, _ = self.post("/api/attempts/%s/merge" % attempt, {"sha": head})
        self.assertEqual((status, body), (200, {"approved": True}))
        self.assertTrue(self.store.merge_approved(attempt, head))
        self.assertTrue(self.state()["goals"][0]["phase"]["tasks"][0]["attempts"][0]["merge_approved"])

    def test_only_a_pull_request_that_passed_its_checks_can_be_let_merge(self):
        attempt, base, head, tree = self.attempt_with_change("PUBLISHED")
        status, body, _ = self.post("/api/attempts/%s/merge" % attempt, {"sha": head})
        self.assertEqual(status, 409)
        self.assertIn("not waiting for a merge", body["error"])


SETTINGS_FILE = """\
[project]
name = "Calc"
repository = "acme/calc"

[agents.claude]
kind = "claude"
model = "sonnet"

[agents.codex]
kind = "codex"

[routing]
order = ["claude", "codex"]

[policy]
remote = "/nowhere/calc.git"
base = "main"
test_command = ["true"]
required_checks = ["ci"]

[policy.autonomy]
level = "supervised"
"""


class Settings(ServerCase):
    """The settings page: reading and changing loopn.toml, subscriptions, and a test notice."""

    def setUp(self):
        super().setUp()
        self.file = Path(self.temp.name) / "loopn.toml"
        self.file.write_text(SETTINGS_FILE)
        self.server.app.config_path = self.file
        self.server.app.config_stamp = None

    def test_the_settings_and_their_choices(self):
        status, shown, _ = self.get("/api/settings")
        self.assertEqual(status, 200, shown)
        agents = {agent["name"]: agent for agent in shown["agents"]}
        self.assertEqual((agents["claude"]["model"], agents["claude"]["kind"]), ("sonnet", "claude"))
        self.assertIn("opus", agents["claude"]["models"])
        self.assertEqual(shown["routing"]["order"], ["claude", "codex"])
        self.assertEqual(shown["autonomy"], "supervised")
        self.assertEqual(self.get("/api/settings", token=None)[0], 401)

    def test_a_change_is_written_to_the_file_and_shown(self):
        status, body, _ = self.post("/api/settings", {"changes": [{"path": ["agents", "claude", "model"], "value": "opus"},
                                                                 {"path": ["routing", "order"], "value": ["codex", "claude"]}]})
        self.assertEqual((status, body), (200, {"saved": True}))
        text = self.file.read_text()
        self.assertIn('model = "opus"', text)
        self.assertIn('order = ["codex", "claude"]', text)
        agents = {agent["name"]: agent for agent in self.state()["agents"]}
        self.assertEqual(agents["claude"]["model"], "opus")               # the page follows the file

    def test_a_refused_change_writes_nothing(self):
        for changes in ([{"path": ["agents", "claude", "binary"], "value": "/tmp/x"}],
                        [{"path": ["agents", "claude", "model"], "value": "opus"},
                         {"path": ["notify", "ntfy"], "value": "http://plain.example/x"}]):
            status, body, _ = self.post("/api/settings", {"changes": changes})
            self.assertEqual(status, 400, changes)
            self.assertEqual(self.file.read_text(), SETTINGS_FILE)
        for bad in ({}, {"changes": []}, {"changes": "x"}, {"changes": [{"path": "agents.claude.model"}]},
                    {"changes": [{"path": [1, 2]}]}):
            self.assertEqual(self.post("/api/settings", bad)[0], 400, bad)
        self.assertEqual(self.post("/api/settings", {"changes": [{"path": ["agents", "claude", "model"], "value": "x"}]},
                                   token=None)[0], 401)

    def test_changing_the_autonomy_level_applies_it_to_the_project(self):
        self.project()
        goal, phase = self.plan("add mul")
        self.approve(phase)
        status, body, _ = self.post("/api/settings", {"changes": [{"path": ["policy", "autonomy", "level"],
                                                                   "value": "autonomous"}]})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["policy"], {"plans": 1, "tasks": 1, "waiting": 0})   # approved under the old level
        self.assertEqual(self.state()["project"]["autonomy"], "autonomous")
        self.assertIn('level = "autonomous"', self.file.read_text())

    def test_without_a_configuration_file_there_are_no_settings(self):
        self.server.app.config_path = None
        self.assertEqual(self.get("/api/settings")[0], 404)

    def test_a_reading_of_the_limits_can_be_asked_for_and_is_shown(self):
        self.store.set_limits("claude", {"plan": "pro", "windows": [
            {"name": "5h", "used": 12.0, "resets_at": 5000.0, "status": "allowed"}]}, source="check")
        state = self.state()
        self.assertIsNone(state["controller"]["limits_requested"])
        accounts = {account["name"]: account for account in state["accounts"]}
        self.assertEqual(accounts["claude"]["limits"]["plan"], "pro")
        self.assertEqual(accounts["claude"]["limits"]["windows"][0]["used"], 12.0)
        self.assertEqual(self.post("/api/limits/refresh")[1], {"requested": True})
        self.assertEqual(self.state()["controller"]["limits_requested"], 1000.0)      # when it was asked

    def test_a_test_notice_goes_where_the_settings_say(self):
        with mock.patch("loopn.server.notify.deliver", return_value={"ntfy": True}) as deliver:
            status, body, _ = self.post("/api/notify/test")
        self.assertEqual((status, body), (200, {"delivered": {"ntfy": True}}))
        self.assertEqual(deliver.call_args[0][1], "approval")
        with mock.patch("loopn.server.notify.deliver", return_value={}):
            status, body, _ = self.post("/api/notify/test")
        self.assertEqual(status, 409)
        self.assertIn("no way to send a notice", body["error"])

class Concurrency(ServerCase):
    def test_many_readers_while_the_controller_writes(self):
        self.project()
        goal, phase = self.plan("add mul", names=("a", "b", "c"))
        self.approve(phase)
        self.put_live("attempt-" + "a" * 32 + ".jsonl", *[("say", str(n)) for n in range(50)])
        failures = []

        def reader(path):
            for _ in range(40):
                status = self.get(path)[0]
                if status != 200:
                    failures.append((path, status))

        threads = [threading.Thread(target=reader, args=(path,)) for path in
                   ["/api/state"] * 4 + ["/api/live/attempt/" + "a" * 32] * 2]
        for thread in threads:
            thread.start()
        for _ in range(3):                      # the "controller": claims, advances and ends attempts while pages poll
            attempt = self.store.claim("controller")
            if attempt:
                self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", adapter="claude")
                self.store.complete(attempt["id"], attempt["fence"], "d" * 40)
            self.store.add_goal(self.project_id, "more")
        for thread in threads:
            thread.join(60)
        self.assertEqual(failures, [])
        self.assertEqual(len([t for t in self.state()["goals"][0:1]]), 1)


class Serve(CliCase):
    """`loopn serve` as a process."""

    def start(self, *args, env=None):
        environment = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
        environment.pop("LOOPN_SERVE_TOKEN", None)
        environment.update(env or {})
        process = subprocess.Popen([sys.executable, "-m", "loopn.cli", "--config", str(self.config), "serve", *args],
                                   env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        process.stdout.close()
        process.stderr.close()

    def first_line(self, process):
        ready, _, _ = select.select([process.stdout], [], [], 20)
        self.assertTrue(ready, "serve printed nothing: " + (process.stderr.read() if process.poll() is not None else ""))
        return process.stdout.readline()

    def fetch(self, url_line, path, token=None):
        match = re.search(r"http://([\d.]+):(\d+)/(?:#token=(\S+))?", url_line)
        connection = http.client.HTTPConnection(match.group(1), int(match.group(2)), timeout=10)
        headers = {"Authorization": "Bearer " + (token or match.group(3))} if (token or match.group(3)) else {}
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        body = response.read().decode()
        connection.close()
        return response.status, body

    def test_it_prints_an_address_with_a_new_token_that_works(self):
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        process = self.start("--port", "0")
        line = self.first_line(process)
        self.assertRegex(line, r"loopn serve: http://127\.0\.0\.1:\d+/#token=\S{20,}")
        status, body = self.fetch(line, "/api/state")
        self.assertEqual(status, 200)
        state = json.loads(body)
        self.assertEqual(state["project"]["repository"], "acme/calc")
        self.assertEqual([a["name"] for a in state["agents"]], ["mock"])
        self.assertEqual(self.fetch(line, "/api/state", token="not-the-token-at-all")[0], 401)

    def test_a_token_from_the_environment_is_kept_out_of_the_output(self):
        process = self.start("--port", "0", env={"LOOPN_SERVE_TOKEN": "my-own-long-token-1234"})
        line = self.first_line(process)
        self.assertNotIn("my-own-long-token", line)
        self.assertNotIn("#token", line)
        self.assertEqual(self.fetch(line, "/api/state", token="my-own-long-token-1234")[0], 200)

    def test_a_weak_token_is_refused(self):
        process = self.start("--port", "0", env={"LOOPN_SERVE_TOKEN": "short"})
        self.assertNotEqual(process.wait(20), 0)
        self.assertIn("at least", process.stderr.read())

    def test_another_interface_needs_a_token_you_chose(self):
        process = self.start("--host", "0.0.0.0", "--port", "0")
        self.assertNotEqual(process.wait(20), 0)
        self.assertIn("LOOPN_SERVE_TOKEN", process.stderr.read())
        self.assertEqual(process.stdout.read(), "")
        process = self.start("--host", "0.0.0.0", "--port", "0", env={"LOOPN_SERVE_TOKEN": "my-own-long-token-1234"})
        self.assertIn("not encrypted", process.stdout.readline() + process.stdout.readline())

    def test_the_page_follows_the_controller_through_a_run(self):
        self.approve()
        process = self.start("--port", "0")
        line = self.first_line(process)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        state = json.loads(self.fetch(line, "/api/state")[1])
        task = state["goals"][0]["phase"]["tasks"][0]
        self.assertEqual((task["name"], task["attempts"][0]["stage"], task["attempts"][0]["pr"]), ("mul", "PUBLISHED", 1))
        self.assertTrue(state["goals"][0]["phase"]["state"] == "APPROVED")
        self.assertEqual(state["controller"]["running"], False)           # `run --once` has ended and said so


if __name__ == "__main__":
    unittest.main()
