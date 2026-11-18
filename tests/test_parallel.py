"""Parallel tasks in one repository: the store's rules, the three-way merge, and the pipeline with real threads."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from loopn import Conflict, StaleFence, Store
from loopn.adapters import MockAdapter
from loopn.gitio import GitError, Repo
from loopn.pipeline import IDLE, MAX_PARALLEL
from loopn.sandbox import PlainRunner
from loopn.store import CONFLICT

from cheats import HIDDEN
from support import MUL, CliCase, PipelineCase, git, manifest as plan
from test_server import ServerCase
from test_store import StoreCase, policy

MUL_FN = "\n\ndef mul(a, b):\n    return a * b\n"
SUB_FN = "\n\ndef sub(a, b):\n    return a - b\n"


def tasks(count):
    return {"scope": {"paths": ["src/**"]}, "limits": {"max_attempts": 2, "runtime_seconds": 60},
            "tasks": [{"id": "t%d" % number, "kind": "code", "depends_on": [], "acceptance": "do %d" % number}
                      for number in range(count)]}


class Claiming(StoreCase):
    """How many attempts of one project may run, and which one starts next."""

    def project(self, count, repository="acme/widgets"):
        project = self.store.project("Widgets", repository, policy())
        phase = self.store.phase(project, 1, tasks(count))
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)
        return project

    def test_a_project_runs_as_many_attempts_as_the_limit_allows(self):
        self.project(3)
        first, second = self.store.claim("w", limit=2), self.store.claim("w", limit=2)
        self.assertEqual(len({first["task_id"], second["task_id"]}), 2)
        self.assertIsNone(self.store.claim("w", limit=2))
        self.store.fail(first["id"], first["fence"], "x")
        self.assertIsNotNone(self.store.claim("w", limit=2))     # a place came free

    def test_the_default_is_one_attempt_at_a_time(self):
        self.project(2)
        self.assertIsNotNone(self.store.claim("w"))
        self.assertIsNone(self.store.claim("w"))

    def test_the_limit_is_per_project(self):
        self.project(2, "acme/one")
        self.project(2, "acme/two")
        claimed = [self.store.claim("w", limit=1) for _ in range(3)]
        self.assertEqual([a is not None for a in claimed], [True, True, False])
        self.assertNotEqual(claimed[0]["project_id"], claimed[1]["project_id"])

    def test_an_expired_lease_on_an_attempt_the_caller_is_working_on_is_not_taken(self):
        self.project(1)
        held = self.store.claim("a")
        self.now[0] += 1000
        self.assertIsNone(self.store.claim("a", skip={held["id"]}))
        taken = self.store.claim("b")
        self.assertEqual((taken["id"], taken["owner"]), (held["id"], "b"))
        self.assertGreater(taken["fence"], held["fence"])

    def conflicted(self, claimed):
        """End an attempt the way the pipeline does when its work does not fit the branch."""
        self.store.fail(claimed["id"], claimed["fence"], CONFLICT + "abc: src/calc.py", consume=False)

    def test_work_that_did_not_fit_runs_alone_and_the_project_starts_nothing_else_meanwhile(self):
        self.project(4)
        a, b = self.store.claim("w", limit=3), self.store.claim("w", limit=3)
        self.conflicted(b)                                # t1 will have to be repaired; t0 is still running
        self.assertIsNone(self.store.claim("w", limit=3))     # not alone yet, and t2, t3 must wait for it
        self.store.complete(a["id"], a["fence"], "m" * 40)
        repair = self.store.claim("w", limit=3)
        self.assertEqual((repair["task_id"], repair["exclusive"]), (b["task_id"], 1))
        self.assertIsNone(self.store.claim("w", limit=3))     # it has the project to itself
        self.store.complete(repair["id"], repair["fence"], "n" * 40)
        self.assertIsNotNone(self.store.claim("w", limit=3))  # and then the others go

    def test_an_attempt_given_back_for_a_conflict_is_not_charged(self):
        self.project(1)
        claimed = self.store.claim("w")
        self.conflicted(claimed)
        task = self.task("t0")
        self.assertEqual((task["state"], task["attempts_used"]), ("QUEUED", 0))
        again = self.store.claim("w")
        self.assertEqual(again["n"], 1)                      # the number can repeat; the attempts are told apart by id
        self.assertNotEqual(again["id"], claimed["id"])

    def test_feedback_comes_from_the_latest_failed_attempt_even_when_numbers_repeat(self):
        self.project(1)
        first = self.store.claim("w")
        self.conflicted(first)
        second = self.store.claim("w")
        self.store.fail(second["id"], second["fence"], "verification: wrong answer", consume=False)
        self.assertEqual(self.store.last_failure(second["task_id"])["reason"], "verification: wrong answer")


class MergeTurn(StoreCase):
    def attempts(self, count=2):
        project = self.store.project("Widgets", "acme/widgets", policy())
        phase = self.store.phase(project, 1, tasks(count))
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)
        return [self.store.claim("w", limit=count) for _ in range(count)]

    def test_one_attempt_at_a_time_has_the_turn(self):
        a, b = self.attempts()
        self.assertTrue(self.store.integrate(a["id"], a["fence"]))
        self.assertTrue(self.store.integrate(a["id"], a["fence"]))        # asking again changes nothing
        self.assertFalse(self.store.integrate(b["id"], b["fence"]))
        self.store.complete(a["id"], a["fence"], "m" * 40)
        self.assertTrue(self.store.integrate(b["id"], b["fence"]))

    def test_a_failed_attempt_gives_the_turn_up(self):
        a, b = self.attempts()
        self.store.integrate(a["id"], a["fence"])
        self.store.fail(a["id"], a["fence"], "CI on abc: failed")
        self.assertTrue(self.store.integrate(b["id"], b["fence"]))

    def test_the_database_itself_refuses_two_turns_at_once(self):
        a, b = self.attempts()
        self.store.integrate(a["id"], a["fence"])
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute("UPDATE attempts SET integrating=1 WHERE id=?", (b["id"],))

    def test_projects_have_turns_of_their_own(self):
        a = self.attempts(1)[0]
        other = self.store.project("Other", "acme/other", policy())
        phase = self.store.phase(other, 1, tasks(1))
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)
        b = self.store.claim("w")
        self.assertTrue(self.store.integrate(a["id"], a["fence"]))
        self.assertTrue(self.store.integrate(b["id"], b["fence"]))

    def test_a_stale_holder_cannot_take_a_turn(self):
        a = self.attempts(1)[0]
        self.now[0] += 1000
        self.store.claim("other")                          # takes the attempt over: new fence
        with self.assertRaises(StaleFence):
            self.store.integrate(a["id"], a["fence"])


OLD_ATTEMPTS = """
CREATE TABLE attempts(
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 project_id TEXT NOT NULL REFERENCES projects(id), n INTEGER NOT NULL,
 state TEXT NOT NULL, stage TEXT NOT NULL, fence INTEGER NOT NULL,
 owner TEXT NOT NULL, lease_until REAL NOT NULL,
 adapter TEXT, base_sha TEXT, tree_sha TEXT, commit_sha TEXT, branch TEXT,
 pr_number INTEGER, merge_sha TEXT, detail TEXT,
 started REAL NOT NULL, ended REAL);
CREATE UNIQUE INDEX one_active_attempt_per_project ON attempts(project_id) WHERE state='RUNNING';
"""


class Upgrading(unittest.TestCase):
    def test_a_database_from_before_parallel_attempts_is_upgraded_in_place(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "loopn.sqlite"
            with Store(path) as store:                      # a current database, then made to look old
                project = store.project("Widgets", "acme/widgets", policy())
                phase = store.phase(project, 1, tasks(2))
                store.decide(store.request_approval(phase, "owner"), "owner", grant=True)
                claimed = store.claim("w")
            db = sqlite3.connect(path, isolation_level=None)
            rows = db.execute("SELECT id,task_id,project_id,n,state,stage,fence,owner,lease_until,adapter,base_sha,"
                              "tree_sha,commit_sha,branch,pr_number,merge_sha,detail,started,ended FROM attempts").fetchall()
            db.executescript("DROP INDEX one_integrating_attempt_per_project; DROP TABLE attempts;" + OLD_ATTEMPTS)
            db.executemany("INSERT INTO attempts VALUES(%s)" % ",".join("?" * 19), rows)
            db.close()

            with Store(path) as store:
                columns = {row[1] for row in store.db.execute("PRAGMA table_info(attempts)")}
                self.assertTrue({"integrating", "exclusive"} <= columns)
                indexes = {row[1] for row in store.db.execute("PRAGMA index_list(attempts)")}
                self.assertNotIn("one_active_attempt_per_project", indexes)
                kept = store.read("attempts")
                self.assertEqual([(a["id"], a["integrating"], a["exclusive"]) for a in kept], [(claimed["id"], 0, 0)])
                self.assertIsNotNone(store.claim("w", limit=2))     # a second attempt may run beside the first
            with Store(path):                                       # and opening it again is harmless
                pass

    def test_a_database_made_before_attempts_had_fences_is_still_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "loopn.sqlite"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE attempts(id TEXT PRIMARY KEY)")
            db.close()
            os.chmod(path, 0o600)
            with self.assertRaises(Conflict):
                Store(path)


class Threads(StoreCase):
    def test_threads_and_concurrent_are_two_ways_and_cannot_be_combined(self):
        with self.assertRaises(ValueError):
            Store(Path(self.temp.name) / "other.sqlite", threads=True, concurrent=True)

    def test_each_thread_has_a_connection_of_its_own_and_none_outlives_the_store(self):
        store = Store(Path(self.temp.name) / "shared.sqlite", concurrent=True)
        seen = []
        thread = threading.Thread(target=lambda: seen.append(store.db))
        thread.start()
        thread.join()
        self.assertIsNot(seen[0], store.db)
        self.assertIs(store.db, store.db)
        store.close()
        self.assertIsNone(store.db)
        with self.assertRaises(Conflict):
            store.heartbeat("x", 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            seen[0].execute("SELECT 1")                     # closed with the store, from another thread

    def test_threads_claiming_at_once_never_get_the_same_task(self):
        store = Store(Path(self.temp.name) / "shared.sqlite", concurrent=True)
        project = store.project("Widgets", "acme/widgets", policy())
        phase = store.phase(project, 1, tasks(20))
        store.decide(store.request_approval(phase, "owner"), "owner", grant=True)
        got, lock = [], threading.Lock()

        def work():
            while True:
                attempt = store.claim("w", limit=20)
                if attempt is None:
                    return
                with lock:
                    got.append(attempt["task_id"])

        threads = [threading.Thread(target=work) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        store.close()
        self.assertEqual(len(got), 20)
        self.assertEqual(len(set(got)), 20)


class ThreeWayMerge(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = Repo(self.root / "r.git")
        self.made = 0
        self.base_files = {"a.py": "def f():\n    return 1\n\n\ndef g():\n    return 2\n", "b.py": "x = 1\n"}
        self.base = self.commit(self.base_files)
        self.tip = self.commit({**self.base_files, "a.py": self.base_files["a.py"] + "\n\ndef h():\n    return 3\n"}, self.base)

    def tearDown(self):
        self.temp.cleanup()

    def tree(self, files):
        self.made += 1
        work = self.root / ("w%d" % self.made)
        for name, text in files.items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(text)
        return self.repo.capture(work)

    def commit(self, files, parent=None):
        env = {"GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "", "GIT_COMMITTER_NAME": "x", "GIT_COMMITTER_EMAIL": ""}
        if parent:
            return self.repo.git("commit-tree", self.tree(files), "-p", parent, data=b"m", env=env).decode().strip()
        return self.repo.git("commit-tree", self.tree(files), data=b"root", env=env).decode().strip()

    def test_changes_to_other_files_are_put_on_the_new_branch(self):
        merged, conflicts = self.repo.merge(self.base, self.tree({**self.base_files, "b.py": "x = 5\n"}), self.tip)
        self.assertEqual(conflicts, [])
        self.assertEqual(self.repo.blob(self.repo.entries(merged)["b.py"][1]), b"x = 5\n")
        self.assertIn(b"def h()", self.repo.blob(self.repo.entries(merged)["a.py"][1]))   # the branch's change is kept

    def test_changes_to_other_parts_of_the_same_file_are_put_on_the_new_branch(self):
        mine = {**self.base_files, "a.py": self.base_files["a.py"].replace("return 1", "return 10")}
        merged, conflicts = self.repo.merge(self.base, self.tree(mine), self.tip)
        self.assertEqual(conflicts, [])
        text = self.repo.blob(self.repo.entries(merged)["a.py"][1]).decode()
        self.assertIn("return 10", text)
        self.assertIn("def h()", text)

    def test_changes_to_the_same_place_are_reported_with_the_file(self):
        mine = {**self.base_files, "a.py": self.base_files["a.py"] + "\n\ndef k():\n    return 4\n", "new.py": "y = 2\n"}
        merged, conflicts = self.repo.merge(self.base, self.tree(mine), self.tip)
        self.assertEqual((merged, conflicts), (None, ["a.py"]))

    def test_nothing_is_checked_out_and_no_ref_moves(self):
        before = self.repo.git("for-each-ref").decode()
        self.repo.merge(self.base, self.tree(self.base_files), self.tip)
        self.assertEqual(self.repo.git("for-each-ref").decode(), before)

    def test_a_git_too_old_to_merge_trees_says_so(self):
        real = self.repo._run

        def run(argv, **kwargs):
            if argv[1:2] == ["merge-tree"]:     # what Git before 2.38 does with `--write-tree`
                return subprocess.CompletedProcess(argv, 129, b"", b"usage: git merge-tree [<options>] <branch1> <branch2>")
            return real(argv, **kwargs)

        with mock.patch.object(self.repo, "_run", run):
            with self.assertRaisesRegex(GitError, r"Git 2\.38 or newer \(this is git version"):
                self.repo.merge(self.base, self.tree(self.base_files), self.tip)

    def test_a_branch_that_was_rewritten_still_merges_against_the_given_base(self):
        unrelated = self.commit({**self.base_files, "other.py": "z = 1\n"})        # a root commit: no shared history
        merged, conflicts = self.repo.merge(self.base, self.tree({**self.base_files, "b.py": "x = 2\n"}), unrelated)
        self.assertEqual(conflicts, [])
        self.assertEqual(sorted(self.repo.entries(merged)), ["a.py", "b.py", "other.py"])

    def test_several_threads_making_and_fetching_one_repository_do_not_trip_over_each_other(self):
        seed, remote, local = self.root / "seed", self.root / "remote.git", self.root / "local.git"
        seed.mkdir()
        git(seed, "init", "-q", "-b", "main")
        (seed / "a").write_text("1\n")
        git(seed, "add", "-A")
        git(seed, "-c", "user.name=S", "-c", "user.email=s@example.invalid", "commit", "-q", "-m", "seed")
        git(self.root, "clone", "-q", "--bare", str(seed), str(remote))
        failures = []

        def fetch():
            try:
                repo = Repo(local)
                for _ in range(8):
                    repo.fetch(str(remote), "main")
            except Exception as exc:    # pragma: no cover - only on failure
                failures.append(exc)

        threads = [threading.Thread(target=fetch) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(failures, [])


class Gate(MockAdapter):
    """A scripted agent for tests with several threads.

    `together` makes every first attempt wait until that many agents are running at once; it fails after a few
    seconds if they never are, so passing proves they overlapped. `hold` stops one task's agent until `proceed`.
    """

    def __init__(self, script, together=0, hold=None, on_repair=None):
        super().__init__(script)
        self.store = None
        self.barrier = threading.Barrier(together, timeout=20) if together else None
        self.hold, self.on_repair = hold, on_repair
        self.entered, self.proceed = threading.Event(), threading.Event()
        self.others_running, self.started = [], []

    def run(self, workspace, *, task_id, attempt, prompt, timeout, feedback=None):
        self.started.append(task_id)
        if feedback is None and self.barrier:
            self.barrier.wait()
        if feedback is not None:
            self.others_running.append(self.running_attempts())
            if self.on_repair:
                self.on_repair(task_id)
        if task_id == self.hold:
            self.entered.set()
            self.proceed.wait(20)
        return super().run(workspace, task_id=task_id, attempt=attempt, prompt=prompt, timeout=timeout,
                           feedback=feedback)

    def running_attempts(self):
        return sum(1 for a in self.store.read("attempts") if a["state"] == "RUNNING")


class Parallel(PipelineCase):
    """Real threads, the fake GitHub, and loopn merging its own pull requests."""
    required_checks = []
    autonomy = {"level": "assisted"}
    concurrent = True

    def gate(self, script, **kwargs):
        adapter = Gate(script, **kwargs)
        adapter.store = self.store
        return adapter

    def statuses(self):
        return {t["local_id"]: t["state"] for t in self.store.read("tasks")}

    def attempts_of(self, local_id):
        task_id = self.task(local_id)["id"]
        return [a for a in self.store.read("attempts") if a["task_id"] == task_id]

    def history(self):
        return self.remote_git("log", "--first-parent", "--format=%H", "main").split()


class WorkingAtOnce(Parallel):
    def test_two_tasks_run_at_the_same_time_and_both_are_merged_one_after_the_other(self):
        self.approve([("mul", []), ("sub", [])])
        script = {"mul": [{"append": {"src/mul.py": "def mul(a, b):\n    return a * b\n"}}],
                  "sub": [{"append": {"src/sub.py": "def sub(a, b):\n    return a - b\n"}}]}
        agent = self.gate(script, together=2)       # passes only if both agents are running at once
        pipeline = self.pipeline(script, parallel=2, adapter=agent)
        pipeline.run()
        self.assertEqual(self.statuses(), {"mul": "COMPLETED", "sub": "COMPLETED"})
        self.assertEqual(self.fake.created(), 2)
        self.assertEqual(self.fake.merges, 2)
        self.assertEqual(sorted(self.remote_git("ls-tree", "-r", "--name-only", "main").split()),
                         [".github/workflows/ci.yml", "src/calc.py", "src/mul.py", "src/sub.py", "tests/test_calc.py"])
        merged = {a["merge_sha"]: a for a in (self.attempts_of(name)[0] for name in ("mul", "sub"))}
        history = self.history()                                    # newest first
        self.assertEqual(len(history), 3)                           # the seed and two commits: no merge commits
        second, first = merged[history[0]], merged[history[1]]
        self.assertEqual(first["base_sha"], history[2])
        self.assertEqual(second["base_sha"], first["merge_sha"])    # the second was put on what the first merged

    def test_what_is_merged_was_checked_on_the_branch_it_is_merged_into(self):
        """Each change passes alone; the project's tests reject the two together, so the second must not land."""
        self.push_file("tests/test_combo.py", "import os\nimport unittest\n\n\nclass Combo(unittest.TestCase):\n"
                       "    def test_not_both(self):\n        self.assertFalse(os.path.exists(\"src/a.py\") "
                       "and os.path.exists(\"src/b.py\"))\n")
        self.approve([("a", []), ("b", [])], max_attempts=1)
        script = {"a": [{"files": {"src/a.py": "A = 1\n"}}], "b": [{"files": {"src/b.py": "B = 1\n"}}]}
        agent = self.gate(script, together=2)
        pipeline = self.pipeline(script, parallel=2, adapter=agent)
        pipeline.run()
        states = sorted(self.statuses().values())
        self.assertEqual(states, ["BLOCKED", "COMPLETED"])
        loser = next(t for t in self.store.read("tasks") if t["state"] == "BLOCKED")
        self.assertTrue(loser["reason"].startswith("verification: "), loser["reason"])
        files = self.remote_git("ls-tree", "-r", "--name-only", "main").split()
        self.assertEqual(sum(name in files for name in ("src/a.py", "src/b.py")), 1)
        self.assertEqual(self.fake.created(), 1)                        # the combination was never even proposed
        self.assertEqual(len(self.remote_branches()), 2)

    def test_a_branch_moved_by_someone_else_is_followed_the_same_way_with_one_attempt_at_a_time(self):
        self.approve([("mul", [])])
        script = {"mul": [{"files": {"src/calc.py": MUL}}]}
        agent = self.gate(script)
        moved = []
        original = agent.run

        def run(workspace, **kwargs):
            if not moved:
                moved.append(self.push_file("docs/notes.md", "someone else\n"))
            return original(workspace, **kwargs)

        agent.run = run
        self.pipeline(script, adapter=agent).run()
        attempt = self.attempt()
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertEqual(attempt["base_sha"], moved[0])                    # checked and published on the moved branch
        self.assertEqual(self.remote_git("rev-parse", attempt["commit_sha"] + "^"), moved[0])
        self.assertEqual(sorted(self.remote_git("diff", "--name-only", moved[0], "main").split()), ["src/calc.py"])

    def test_the_second_check_is_run_on_both_changes(self):
        seen = []

        class Spy(PlainRunner):
            def run(self, argv, **kwargs):
                directory = Path(kwargs["cwd"]) if kwargs.get("cwd") else None
                if directory and (directory / "src").is_dir():
                    seen.append(sorted(os.listdir(directory / "src")))
                return super().run(argv, **kwargs)

        self.approve([("mul", []), ("sub", [])])
        script = {"mul": [{"files": {"src/mul.py": "M = 1\n"}}], "sub": [{"files": {"src/sub.py": "S = 1\n"}}]}
        self.pipeline(script, parallel=2, adapter=self.gate(script, together=2), runner=Spy()).run()
        self.assertEqual(self.statuses(), {"mul": "COMPLETED", "sub": "COMPLETED"})
        self.assertIn(["calc.py", "mul.py", "sub.py"], seen)               # one run saw both changes together


class WhenCIDoesNotAnswer(Parallel):
    """An attempt holds the project's turn to merge until it ends, CI included. A check that never reports used to
    hold the turn for ever, and every other attempt of the project with it."""
    required_checks = ["ci"]
    ci_timeout_minutes = 5

    def test_the_turn_is_given_up_when_the_wait_for_a_check_ends(self):
        self.approve([("mul", []), ("sub", [])])
        script = {"mul": [{"files": {"src/mul.py": "M = 1\n"}}], "sub": [{"files": {"src/sub.py": "S = 1\n"}}]}
        pipeline = self.pipeline(script, parallel=2, adapter=self.gate(script, together=2))
        pipeline.run()
        stages = sorted(a["stage"] for a in self.store.read("attempts"))
        self.assertEqual(stages, ["PUBLISHED", "VERIFIED"])             # one has the turn and waits for CI; one waits
        self.assertEqual(self.fake.created(), 1)

        self.now[0] += 6 * 60
        pipeline.run()
        attempts = self.store.read("attempts")
        timed_out = [a for a in attempts if a["state"] == "FAILED"]
        carried_on = [a for a in attempts if a["state"] == "RUNNING"]
        self.assertEqual((len(timed_out), len(carried_on)), (1, 1))
        self.assertIn("no result from CI within 5 minutes", timed_out[0]["detail"])
        self.assertEqual(carried_on[0]["stage"], "PUBLISHED")           # the other one got the turn and published
        self.assertEqual(self.fake.created(), 2)

        self.now[0] += 6 * 60                                           # and its own wait ends the same way
        pipeline.run()
        self.assertEqual(sorted(t["state"] for t in self.store.read("tasks")), ["BLOCKED", "BLOCKED"])
        self.assertEqual((self.fake.created(), self.fake.merges), (2, 0))
        self.assertEqual(sorted(self.fake.pulls[n]["state"] for n in self.fake.pulls), ["open", "open"])

    def test_the_turn_is_given_up_when_the_pull_request_that_holds_it_is_closed_on_github(self):
        self.approve([("mul", []), ("sub", [])])
        script = {"mul": [{"files": {"src/mul.py": "M = 1\n"}}], "sub": [{"files": {"src/sub.py": "S = 1\n"}}]}
        pipeline = self.pipeline(script, parallel=2, adapter=self.gate(script, together=2))
        pipeline.run()
        held = next(a for a in self.store.read("attempts") if a["stage"] == "PUBLISHED")
        self.fake.close_pr(held["pr_number"])                           # by the owner, long before the limit
        pipeline.run()
        attempts = {a["id"]: a for a in self.store.read("attempts")}
        self.assertEqual((attempts[held["id"]]["state"], attempts[held["id"]]["detail"]),
                         ("FAILED", "pull request closed without merge"))
        other = next(a for a in attempts.values() if a["id"] != held["id"])
        self.assertEqual((other["state"], other["stage"]), ("RUNNING", "PUBLISHED"))   # it got the turn and published
        self.assertEqual(self.fake.created(), 2)


class Conflicting(Parallel):
    def two_tasks_changing_the_same_place(self, **kwargs):
        self.approve([("mul", []), ("sub", [])], max_attempts=1)
        script = {"mul": [{"append": {"src/calc.py": MUL_FN}}], "sub": [{"append": {"src/calc.py": SUB_FN}}]}
        return script, self.gate(script, together=2, **kwargs)

    def test_work_that_does_not_fit_is_done_again_alone_on_the_new_branch_without_using_an_attempt(self):
        script, agent = self.two_tasks_changing_the_same_place()
        self.pipeline(script, parallel=2, adapter=agent).run()
        self.assertEqual(self.statuses(), {"mul": "COMPLETED", "sub": "COMPLETED"})     # one attempt each was enough
        text = self.remote_git("show", "main:src/calc.py")
        self.assertIn("def mul", text)
        self.assertIn("def sub", text)
        again = next(name for name in ("mul", "sub") if len(self.attempts_of(name)) == 2)
        tried, repair = self.attempts_of(again)
        self.assertEqual((tried["state"], repair["state"], repair["exclusive"]), ("FAILED", "DONE", 1))
        self.assertTrue(tried["detail"].startswith(CONFLICT), tried["detail"])
        self.assertIn("src/calc.py", tried["detail"])
        self.assertEqual(self.task(again)["attempts_used"], 1)
        winner = next(name for name in ("mul", "sub") if name != again)
        self.assertEqual(repair["base_sha"], self.attempts_of(winner)[0]["merge_sha"])   # started from what the other merged
        self.assertEqual(agent.others_running, [1])                   # and nothing else was running while it did
        self.assertEqual(self.fake.created(), 2)                       # the one that did not fit never became a pull request

    def test_the_agent_that_redoes_the_work_is_told_why(self):
        script, agent = self.two_tasks_changing_the_same_place()
        self.pipeline(script, parallel=2, adapter=agent).run()
        told = [f for f in agent.feedback if f]
        self.assertEqual(len(told), 1)
        self.assertTrue(told[0]["reason"].startswith(CONFLICT))
        self.assertIn("src/calc.py", told[0]["reason"])
        self.assertIn("+def", told[0]["diff"])                          # and sees what it did the first time

    def test_a_repair_that_still_does_not_fit_uses_up_the_attempt(self):
        """It ran alone, so only someone outside can have changed the branch under it: that is charged."""
        script, agent = self.two_tasks_changing_the_same_place(
            on_repair=lambda task: self.push_file(
                "src/calc.py", self.remote_git("show", "main:src/calc.py") + "\n\ndef other(a, b):\n    return 0\n"))
        self.pipeline(script, parallel=2, adapter=agent).run(max_ticks=30)     # bounded: a regression must not loop
        states = self.statuses()
        self.assertEqual(sorted(states.values()), ["BLOCKED", "COMPLETED"])
        blocked = next(name for name, state in states.items() if state == "BLOCKED")
        self.assertTrue(self.task(blocked)["reason"].startswith(CONFLICT), self.task(blocked)["reason"])
        self.assertEqual(self.task(blocked)["attempts_used"], 1)


class NotStolen(Parallel):
    def test_an_attempt_whose_lease_ran_out_while_its_agent_works_is_not_taken_over(self):
        self.approve([("mul", [])])
        script = {"mul": [{"files": {"src/calc.py": MUL}}]}
        agent = self.gate(script, hold="mul")
        pipeline = self.pipeline(script, parallel=2, adapter=agent)
        worker = threading.Thread(target=pipeline.tick)
        worker.start()
        try:
            self.assertTrue(agent.entered.wait(20))
            before = self.attempt()
            self.now[0] += 100000                       # far past the lease
            self.assertEqual(pipeline.tick(), IDLE)     # another worker has nothing to take: it is being worked on
            self.assertEqual(agent.started, ["mul"])
            self.assertEqual(self.attempt()["fence"], before["fence"])
        finally:
            agent.proceed.set()
            worker.join(20)
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertEqual(agent.started, ["mul"])
        self.assertEqual(len(self.store.read("attempts")), 1)


class AfterADeath(Parallel):
    def test_a_controller_that_dies_right_after_putting_work_on_the_new_branch_is_resumed(self):
        class Died(BaseException):
            pass

        self.approve([("mul", [])])
        script = {"mul": [{"files": {"src/calc.py": MUL}}]}
        agent = self.gate(script)
        original, moved = agent.run, []

        def run(workspace, **kwargs):
            if not moved:
                moved.append(self.push_file("docs/notes.md", "someone else\n"))
            return original(workspace, **kwargs)

        agent.run = run
        first = self.pipeline(script, adapter=agent)
        real = first._move

        def die_after_moving(*args):
            real(*args)
            raise Died()

        first._move = die_after_moving
        with self.assertRaises(Died):
            first.tick()
        held = self.attempt()
        self.assertEqual((held["state"], held["stage"], held["base_sha"], held["integrating"]),
                         ("RUNNING", "FROZEN", moved[0], 1))            # recorded, with the turn still held
        self.now[0] += 1000
        second = self.pipeline(script, owner="controller-b", adapter=agent)
        second.run()
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertEqual(len(self.store.read("attempts")), 1)           # the same attempt carried on
        self.assertEqual(self.fake.created(), 1)
        self.assertEqual(self.remote_git("rev-parse", self.attempt()["commit_sha"] + "^"), moved[0])


class AcceptanceTestsMeeting(Parallel):
    HIDDEN_AT = "tests/test_acceptance_mul.py"
    SUB_TEST = ("import sys\nimport unittest\nsys.path.insert(0, \"src\")\nimport sub\n\n\n"
                "class AcceptanceSub(unittest.TestCase):\n    def test_sub(self):\n"
                "        self.assertEqual(sub.sub(9, 4), 5)\n        self.assertEqual(sub.sub(-3, 7), -10)\n")
    SUB = "def sub(a, b):\n    return a - b\n"

    def entry(self, path, test, reference, wrong):
        return {"tests": {path: test}, "canary": {path: test.replace(wrong[0], wrong[1])},
                "behaviors": ["checks the result"], "reference": reference}

    @property
    def hidden(self):
        mul = lambda path: self.entry(path, HIDDEN[self.HIDDEN_AT], [{"path": "src/calc.py", "old": "", "new": MUL}],
                                      ("), 20)", "), 21)"))
        sub = lambda path: self.entry(path, self.SUB_TEST, [{"path": "src/sub.py", "old": "", "new": self.SUB}],
                                      ("), 5)", "), 6)"))
        return {"mul": [mul(self.HIDDEN_AT), mul("tests/test_acceptance_mul_again.py")],
                "sub": [sub(self.HIDDEN_AT), sub("tests/test_acceptance_sub.py")]}

    def test_tests_that_would_land_on_a_file_that_arrived_meanwhile_are_written_again(self):
        """Both testers chose the same path. Whoever merges second must not overwrite the other's tests."""
        self.approve([("mul", []), ("sub", [])], max_attempts=1)
        script = {"mul": [{"files": {"src/calc.py": MUL}}], "sub": [{"files": {"src/sub.py": self.SUB}}]}
        agent = self.gate(script, together=2)
        self.pipeline(script, parallel=2, adapter=agent).run()
        self.assertEqual(self.statuses(), {"mul": "COMPLETED", "sub": "COMPLETED"})
        files = self.remote_git("ls-tree", "-r", "--name-only", "main").split()
        self.assertIn(self.HIDDEN_AT, files)
        self.assertEqual(len([f for f in files if f.startswith("tests/test_acceptance_")]), 2)   # neither was lost
        retried = next(name for name in ("mul", "sub") if len(self.attempts_of(name)) == 2)
        self.assertIn("acceptance tests", self.attempts_of(retried)[0]["detail"])
        self.assertEqual(self.task(retried)["attempts_used"], 1)


class Settings(PipelineCase):
    def test_parallel_must_be_a_small_whole_number(self):
        for bad in (0, -1, MAX_PARALLEL + 1, 2.0, True, "2", None):
            with self.subTest(parallel=bad), self.assertRaises(ValueError):
                self.pipeline({}, parallel=bad)

    def test_several_attempts_at_once_need_a_store_with_a_connection_per_thread(self):
        with self.assertRaises(ValueError):
            self.pipeline({}, parallel=2)

    def test_one_at_a_time_needs_nothing_special(self):
        self.assertEqual(self.pipeline({}, parallel=1).parallel, 1)


class CommandLine(CliCase):
    """`loopn run --parallel N`, as separate processes."""
    level = "assisted"
    script = {"mul": [{"files": {"src/mul.py": "M = 1\n"}}], "sub": [{"files": {"src/sub.py": "S = 1\n"}}]}

    def setUp(self):
        super().setUp()
        (self.root / "manifest.json").write_text(json.dumps(plan([("mul", []), ("sub", [])])))

    def attempts(self):
        return sorted(self.query("SELECT stage, integrating FROM attempts WHERE state='RUNNING'"))

    def finish(self, *flags):
        """Run until idle, playing only CI. Returns the last output."""
        for _ in range(8):
            result = self.loopn("run", "--once", *flags)
            self.assertEqual(result.returncode, 0, result.stderr)
            if result.stdout.strip().endswith("idle"):
                return result
            for pull in self.fake.pulls.values():
                if pull["state"] == "open" and pull["head_sha"] not in self.fake.checks:
                    self.fake.set_check(pull["head_sha"], "ci", "success")
        self.fail("did not finish")

    def test_two_tasks_are_worked_on_together_and_both_are_merged(self):
        self.approve()
        first = self.loopn("run", "--once", "--parallel", "2", "--follow")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.strip().splitlines()[-1], "waiting")
        # One has the turn to merge and waits for CI; the other passed its checks and waits for the turn.
        self.assertEqual(self.attempts(), [("PUBLISHED", 1), ("VERIFIED", 0)])
        self.assertIn("(waiting for its turn to merge)", first.stdout)
        self.finish("--parallel", "2")
        self.assertEqual(self.query("SELECT state FROM tasks"), [("COMPLETED",), ("COMPLETED",)])
        self.assertEqual(sorted(self.query("SELECT stage FROM attempts")), [("CI_GREEN",), ("CI_GREEN",)])
        self.assertEqual((self.fake.created(), self.fake.merges), (2, 2))
        files = git(self.root, "--git-dir", str(self.remote), "ls-tree", "-r", "--name-only", "main").split()
        self.assertTrue({"src/mul.py", "src/sub.py"} <= set(files))
        log = git(self.root, "--git-dir", str(self.remote), "log", "--first-parent", "--format=%H", "main").split()
        self.assertEqual(len(log), 3)                                    # the seed, and one commit for each task

    def test_one_at_a_time_is_what_you_get_without_the_setting(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertEqual(self.attempts(), [("PUBLISHED", 1)])             # the second task has not been started

    def test_the_setting_in_the_config_is_used_and_the_flag_overrides_it(self):
        def set_two():
            self.config.write_text(self.config.read_text().replace("poll_seconds = 0", "poll_seconds = 0\nparallel = 2", 1))

        set_two()
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertEqual(self.attempts(), [("PUBLISHED", 1), ("VERIFIED", 0)])
        self.tearDown()
        self.setUp()
        set_two()
        self.approve()
        self.assertEqual(self.loopn("run", "--once", "--parallel", "1").stdout.strip(), "waiting")
        self.assertEqual(self.attempts(), [("PUBLISHED", 1)])

    def test_a_value_that_is_not_a_small_whole_number_is_refused(self):
        self.approve()
        for flags in (("--parallel", "0"), ("--parallel", "%d" % (MAX_PARALLEL + 1)), ("--parallel", "-2")):
            with self.subTest(flags=flags):
                result = self.loopn("run", "--once", *flags)
                self.assertEqual(result.returncode, 1)
                self.assertIn("parallel must be a whole number from 1 to %d" % MAX_PARALLEL, result.stderr)
        self.assertNotEqual(self.loopn("run", "--once", "--parallel", "two").returncode, 0)
        for bad in ('"2"', "2.5", "true", "0"):
            with self.subTest(config=bad):
                self.config.write_text(self.config.read_text().replace("poll_seconds = 0", "poll_seconds = 0\nparallel = " + bad, 1))
                result = self.loopn("run", "--once")
                self.assertEqual(result.returncode, 1)
                self.assertIn("parallel must be", result.stderr)
                self.config.write_text(self.config.read_text().replace("\nparallel = " + bad, "", 1))
        self.assertEqual(self.query("SELECT COUNT(*) FROM attempts"), [(0,)])

    def test_a_worker_that_fails_stops_a_run_that_is_meant_to_finish(self):
        self.approve()
        (self.root / "mock.json").write_text("{ not json")                 # every agent run will fail to load
        result = self.loopn("run", "--once", "--parallel", "2")
        self.assertNotEqual(result.returncode, 0)


class ThePage(ServerCase):
    def test_an_attempt_that_passed_its_checks_says_whether_it_has_the_turn_to_merge(self):
        self.project()
        goal, phase = self.plan("two things", names=("mul", "sub"))
        self.approve(phase)
        first, second = self.store.claim("controller", limit=2), self.store.claim("controller", limit=2)
        for attempt in (first, second):
            self.store.advance(attempt["id"], attempt["fence"], "VERIFIED", base_sha="a" * 40, tree_sha="b" * 40)
        self.store.integrate(first["id"], first["fence"])
        tasks = {t["name"]: t for t in self.state()["goals"][0]["phase"]["tasks"]}
        shown = {name: task["attempts"][0]["merging"] for name, task in tasks.items()}
        self.assertEqual(shown, {"mul": True, "sub": False})
        self.assertIn("waiting for its turn to merge", self.get("/", token=None)[1])


if __name__ == "__main__":
    unittest.main()
