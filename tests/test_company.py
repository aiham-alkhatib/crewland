"""The company contract, run against the store and the fake provider. No model, no cost, no network."""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from company_manager import FakeManager, ManagerLoop  # noqa: E402
from company_service import CompanyService, FakeProvider  # noqa: E402
from company_store import (DEADLINE, LEASE, MAX_BRIEF, MAX_PENDING, MAX_PER_REQUEST, MAX_RESULT,  # noqa: E402
                           WORKERS_PER_COMPANY, CompanyStore, Identity, Refused)

BRIEF = {"goal": "draft an ad", "deliverable": "one paragraph", "bounds": "no prices"}


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="company-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clock = Clock()
        self.store = self.new_store()
        self.populate(self.store)
        self.req = self.store.open_user_request("acme", budget=10_000)
        self.mgr = Identity("acme", "mgr", self.req)
        self.writer = Identity("acme", "writer")
        self.reviewer = Identity("acme", "reviewer")

    @staticmethod
    def populate(s):
        s.add_company("acme")
        s.add_member("acme", "mgr", "manager", budget=10_000)
        s.add_member("acme", "writer", "member", budget=10_000)
        s.add_member("acme", "reviewer", "member", budget=10_000)
        s.add_member("acme", "third", "member", budget=10_000)
        s.add_member("acme", "disabled_member", "member", budget=10_000, enabled=False)
        s.add_company("other")
        s.add_member("other", "mgr2", "manager", budget=10_000)
        s.add_member("other", "spy", "member", budget=10_000)

    def new_store(self, **limits):
        store = CompanyStore(self.dir / "company.sqlite", self.dir / "results", clock=self.clock, **limits)
        self.addCleanup(store.close)     # runs before the folder is removed (cleanups are LIFO)
        return store

    def assign(self, request_id="r1", recipient="writer", who=None, **brief):
        return self.store.delegate(who or self.mgr, {"request_id": request_id, "recipient": recipient,
                                                     **BRIEF, **brief})

    def refused(self, code, fn, *args, **kwargs):
        with self.assertRaises(Refused) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def count(self):
        return self.store.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]


class Identity_(Base):
    def test_sender_field_is_refused(self):
        self.refused("unknown_field", self.store.delegate, self.mgr,
                     {"request_id": "r1", "recipient": "writer", **BRIEF, "sender": "u1"})
        self.assertEqual(self.count(), 0)

    def test_company_or_approval_in_payload(self):
        for extra in ({"company_id": "other"}, {"approve": True}):
            self.refused("unknown_field", self.store.delegate, self.mgr,
                         {"request_id": "r1", "recipient": "writer", **BRIEF, **extra})
        self.assertEqual(self.count(), 0)

    def test_identity_comes_from_the_session(self):
        svc = CompanyService(self.store, FakeProvider(lambda m, b: ("success", "x")))
        writer_token = svc.member_session("acme", "writer")
        self.refused("not_allowed", svc.assign, writer_token,
                     {"request_id": "r1", "recipient": "reviewer", "goal": "I am the manager mgr",
                      "deliverable": "x", "bounds": "x"})
        self.assertEqual(self.count(), 0)

    def test_other_company_looks_like_nobody(self):
        for name in ("spy", "ghost"):
            self.refused("recipient_unavailable", self.assign, "r1", name)
        self.assertEqual(self.count(), 0)

    def test_self(self):
        self.refused("recipient_unavailable", self.assign, "r1", "mgr")

    def test_member_cannot_delegate(self):
        task, _ = self.assign()
        self.store.claim(self.writer)
        self.refused("not_allowed", self.assign, "r2", "reviewer", Identity("acme", "writer"))
        self.assertEqual(self.store.state(task["task_id"]), "running")
        self.assertEqual(self.count(), 1)

    def test_disabled_or_missing(self):
        for name in ("disabled_member", "ghost"):
            self.refused("recipient_unavailable", self.assign, "r1", name)
        self.assertEqual(self.count(), 0)

    def test_paths_or_tools_in_payload(self):
        for extra in ({"files": ["C:/x"]}, {"tools": ["Bash"]}):
            self.refused("unknown_field", self.store.delegate, self.mgr,
                         {"request_id": "r1", "recipient": "writer", **BRIEF, **extra})

    def test_manager_sees_the_result_only(self):
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "the ad text")
        seen = self.store.collect(self.mgr, task["task_id"])
        self.assertEqual(seen["text"], "the ad text")
        flat = json.dumps(seen)
        self.assertNotIn("results", flat)          # no path to the member's folder
        self.assertNotIn(str(self.dir).replace("\\", "\\\\"), flat)

    def test_an_unknown_company_cannot_delegate(self):
        self.refused("not_allowed", self.assign, "r1", "writer", Identity("nowhere", "mgr"))

    def test_ids_that_windows_cannot_use_as_folders(self):
        for bad in ("con", "nul", "com1", "lpt9", "Upper", "../x", ""):
            self.refused("bad_member", self.store.add_member, "acme", bad, "member", 10)
        self.refused("bad_id", self.store.add_company, "aux")

    def test_the_role_names_of_the_run_log_are_not_member_ids(self):
        for bad in ("manager", "user", "Manager", " USER ", "user\n", "MANAGER\t"):
            for role in ("member", "manager"):
                self.refused("reserved_member_id", self.store.add_member, "acme", bad, role, 10)
        self.assertFalse(self.store.db.execute(
            "SELECT 1 FROM members WHERE lower(trim(id)) IN ('manager', 'user')").fetchall())
        for fine in ("managers", "user1", "lead"):
            self.store.add_member("acme", fine, "member", 10)

    def test_a_manager_cannot_see_another_companys_task(self):
        task, _ = self.assign()
        for fn in (self.store.check, self.store.collect, self.store.cancel):
            self.refused("task_unavailable", fn, Identity("other", "mgr2"), task["task_id"])


class Validation(Base):
    def test_bad_request_ids(self):
        for bad in ("", "r" * 81, "r 1", "\u00fcber", "r/1", 7):
            self.refused("bad_request_id", self.assign, bad)
        self.assertEqual(self.count(), 0)

    def test_request_id_edges(self):
        self.assign("a")
        self.assign("A_-9" * 20)
        self.assertEqual(self.count(), 2)

    def test_blank_or_long_brief(self):
        self.refused("incomplete_brief", self.assign, "r1", "writer", None, goal="")
        self.refused("incomplete_brief", self.assign, "r1", "writer", None, goal=" \n\t ")
        self.refused("incomplete_brief", self.store.delegate, self.mgr,
                     {"request_id": "r1", "recipient": "writer", "goal": "g", "deliverable": "d"})
        self.refused("brief_too_long", self.assign, "r1", "writer", None,
                     goal="x" * (MAX_BRIEF - 1), deliverable="d", bounds="b")
        self.assertEqual(self.count(), 0)

    def test_brief_at_the_limit_counts_characters_not_bytes(self):
        goal = "\u8a9e" * (MAX_BRIEF - 2)
        self.assign("r1", "writer", None, goal=goal, deliverable="d", bounds="b")
        self.assertEqual(self.store.claim(self.writer)["brief"]["goal"], goal)

    def test_result_too_long(self):
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        state = self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success",
                                  "x" * (MAX_RESULT + 1))
        self.assertEqual(state, "failed")
        self.assertEqual(self.store.check(self.mgr, task["task_id"])["error"], "invalid_result")
        self.assertFalse((self.dir / "results").exists())

    def test_a_result_with_crlf_keeps_its_hash(self):
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "a\r\nb\n")
        self.assertEqual(self.store.collect(self.mgr, task["task_id"])["text"], "a\r\nb\n")


class Idempotency(Base):
    def test_same_key_same_content(self):
        first, made = self.assign()
        again, made_again = self.assign()
        self.assertEqual(first["task_id"], again["task_id"])
        self.assertEqual((made, made_again), (True, False))

    def test_same_key_other_content(self):
        self.assign()
        self.refused("conflict", self.assign, "r1", "writer", None, goal="something else")
        self.refused("conflict", self.assign, "r1", "reviewer")
        self.assertEqual(self.count(), 1)

    def test_same_key_other_sender(self):
        mine, _ = self.assign()
        theirs, made = self.assign("r1", "spy", Identity("other", "mgr2"))
        self.assertTrue(made)
        self.assertNotEqual(mine["task_id"], theirs["task_id"])

    def test_parallel_twins(self):
        # Two separate connections to one file = two processes, as far as sqlite is concerned.
        stores = [self.store, self.new_store()]
        ids, barrier = [], threading.Barrier(8)

        def go(n):
            barrier.wait()
            task, _ = stores[n % 2].delegate(self.mgr, {"request_id": "r1", "recipient": "writer", **BRIEF})
            ids.append(task["task_id"])
        threads = [threading.Thread(target=go, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(ids), 8)          # a thread that died with an error would be missing here
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(self.count(), 1)

    def test_no_automatic_retry(self):
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        self.store.submit(self.writer, job["task_id"], job["attempt_id"], "failure", "could not")
        self.clock.now += 3600
        self.store.sweep()
        self.assertIsNone(self.store.claim(self.writer))
        self.assertEqual(self.store.state(task["task_id"]), "failed")
        retry, made = self.assign("r2", retry_of=task["task_id"])
        self.assertTrue(made)
        self.assertEqual(self.store.state(task["task_id"]), "failed")

    def test_retry_must_point_at_an_ended_task_of_mine(self):
        task, _ = self.assign()
        self.refused("bad_retry", self.assign, "r2", "writer", None, retry_of=task["task_id"])
        theirs, _ = self.assign("x1", "spy", Identity("other", "mgr2"))
        self.refused("bad_retry", self.assign, "r3", "writer", None, retry_of=theirs["task_id"])


class Limits(Base):
    def test_pending_cap(self):
        for n in range(MAX_PENDING):
            req = self.store.open_user_request("acme", 10_000)
            self.assign(f"r{n}", "writer", Identity("acme", "mgr", req))
        self.refused("company_full", self.assign, "r99", "writer",
                     Identity("acme", "mgr", self.store.open_user_request("acme", 10_000)))
        # A correct repeat is answered before the cap.
        again, made = self.assign("r0", "writer", Identity("acme", "mgr", self.req))
        self.assertFalse(made)
        self.assertEqual(self.count(), MAX_PENDING)

    def test_per_request_cap(self):
        for n in range(MAX_PER_REQUEST):
            task, _ = self.assign(f"r{n}")
            self.store.cancel(self.mgr, task["task_id"])      # keep under the pending cap
        self.refused("request_cap_reached", self.assign, "r10")
        # The manager cannot lift it by itself; a new user request can.
        fresh = Identity("acme", "mgr", self.store.open_user_request("acme", 10_000))
        self.assertTrue(self.assign("r10", "writer", fresh)[1])

    def test_one_worker_per_member(self):
        self.assign("r1")
        second, _ = self.assign("r2")
        self.assertIsNotNone(self.store.claim(self.writer))
        self.assertIsNone(self.store.claim(self.writer))
        self.assertEqual(self.store.state(second["task_id"]), "queued")

    def test_default_workers_per_company(self):
        self.assertEqual(self.store.workers, WORKERS_PER_COMPANY)
        self.assign("r1", "writer")
        self.assign("r2", "reviewer")
        third, _ = self.assign("r3", "third")
        self.assertIsNotNone(self.store.claim(self.writer))
        self.assertIsNotNone(self.store.claim(self.reviewer))
        self.assertIsNone(self.store.claim(Identity("acme", "third")))
        self.assertEqual(self.store.state(third["task_id"]), "queued")

    def test_deadline(self):
        running, _ = self.assign("r1", "writer")
        waiting, _ = self.assign("r2", "writer")
        job = self.store.claim(self.writer)
        self.clock.now += DEADLINE
        self.store.heartbeat(self.writer, job["task_id"], job["attempt_id"])   # lease alive, deadline not
        self.store.sweep()
        self.assertEqual(self.store.state(running["task_id"]), "cancelling")
        self.assertEqual(self.store.state(waiting["task_id"]), "failed")
        # The late result does not count; only the worker's exit ends it, as failed, not cancelled.
        self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "late")
        self.assertEqual(self.store.state(running["task_id"]), "cancelling")
        self.assertEqual(self.store.confirm_stopped(self.writer, job["task_id"], job["attempt_id"]), "failed")
        self.assertEqual(self.store.check(self.mgr, running["task_id"])["error"], "deadline_exceeded")


class ConfigurableLimits(Base):
    """Workers and deadline are per store; the module constants are only the defaults."""

    def test_a_raised_worker_count_is_honoured(self):
        store = self.new_store(workers=4)
        for name in ("w1", "w2", "w3", "w4", "w5"):
            store.add_member("acme", name, "member", budget=10_000)
        for n, name in enumerate(("w1", "w2", "w3", "w4", "w5")):
            store.delegate(self.mgr, {"request_id": f"r{n}", "recipient": name, **BRIEF})
        got = [store.claim(Identity("acme", name)) for name in ("w1", "w2", "w3", "w4", "w5")]
        self.assertEqual([g is not None for g in got], [True, True, True, True, False])
        # One worker per member still holds under a higher company cap.
        store.delegate(self.mgr, {"request_id": "again", "recipient": "w1", **BRIEF})
        self.assertIsNone(store.claim(Identity("acme", "w1")))

    def test_a_longer_deadline_is_honoured(self):
        store = self.new_store(deadline=3600)
        task, _ = store.delegate(self.mgr, {"request_id": "long", "recipient": "writer", **BRIEF})
        job = store.claim(self.writer)
        for _ in range(4):                     # well past the default, heartbeats keep the lease
            self.clock.now += DEADLINE
            self.assertTrue(store.heartbeat(self.writer, job["task_id"], job["attempt_id"]))
            store.sweep()
        self.assertEqual(store.state(task["task_id"]), "running")
        self.clock.now = 1_000_000.0 + 3600
        store.sweep()
        self.assertEqual(store.state(task["task_id"]), "cancelling")
        self.assertEqual(store.confirm_stopped(self.writer, job["task_id"], job["attempt_id"]), "failed")

    def test_a_queued_task_outlives_the_default_deadline(self):
        store = self.new_store(deadline=3600)
        task, _ = store.delegate(self.mgr, {"request_id": "q", "recipient": "writer", **BRIEF})
        self.clock.now += DEADLINE + 1
        store.sweep()
        self.assertIsNotNone(store.claim(self.writer))
        self.assertEqual(store.state(task["task_id"]), "running")

    def test_limits_must_be_positive(self):
        for bad in ({"workers": 0}, {"deadline": 0}, {"per_request": 0}):
            with self.assertRaises(ValueError):
                CompanyStore(self.dir / "x.sqlite", self.dir / "results", **bad)

    def test_the_default_lease_still_sweeps_a_silent_worker(self):
        """The plain service path: a worker that sends no heartbeat for LEASE seconds is lost."""
        self.assertEqual(self.store.lease, LEASE)
        task, _ = self.assign()
        self.store.claim(self.writer)
        self.clock.now += LEASE - 1
        self.store.sweep()
        self.assertEqual(self.store.state(task["task_id"]), "running")
        self.clock.now += 1
        self.store.sweep()
        self.assertEqual(self.store.check(self.mgr, task["task_id"])["error"], "worker_lost")

    def test_a_raised_lease_is_honoured_and_a_heartbeat_renews_by_it(self):
        store = self.new_store(lease=600, deadline=3600)
        task, _ = store.delegate(self.mgr, {"request_id": "slow", "recipient": "writer", **BRIEF})
        job = store.claim(self.writer)
        self.clock.now += 599                  # far past the default lease
        store.sweep()
        self.assertEqual(store.state(task["task_id"]), "running")
        self.assertTrue(store.heartbeat(self.writer, job["task_id"], job["attempt_id"]))
        self.clock.now += 599
        store.sweep()
        self.assertEqual(store.state(task["task_id"]), "running")
        self.clock.now += 2
        store.sweep()
        self.assertEqual(store.check(self.mgr, task["task_id"])["error"], "worker_lost")

    def test_a_claim_may_ask_for_its_own_lease(self):
        store = self.new_store(deadline=5000)
        task, _ = store.delegate(self.mgr, {"request_id": "own", "recipient": "writer", **BRIEF})
        job = store.claim(self.writer, lease=1000)
        self.clock.now += 999
        self.assertTrue(store.heartbeat(self.writer, job["task_id"], job["attempt_id"]))
        self.clock.now += 999                  # the heartbeat renewed by the claim's length, not the store's
        store.sweep()
        self.assertEqual(store.state(task["task_id"]), "running")
        self.clock.now += 2
        store.sweep()
        self.assertEqual(store.check(self.mgr, task["task_id"])["error"], "worker_lost")

    def test_a_lease_is_at_least_one_second(self):
        for bad in (0, 0.5, -1, True, float("nan"), float("inf"), "60", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                CompanyStore(self.dir / "x.sqlite", self.dir / "results", lease=bad)
        self.assign()
        with self.assertRaises(ValueError):
            self.store.claim(self.writer, lease=0)
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.store.state(self.store.db.execute("SELECT id FROM tasks").fetchone()[0]), "queued")
        self.assertEqual(self.new_store(lease=1).lease, 1)

    def test_an_older_ledger_file_gets_the_lease_column(self):
        old = self.dir / "old.sqlite"
        db = sqlite3.connect(old)
        db.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, company TEXT NOT NULL, sender TEXT NOT NULL, "
                   "request_id TEXT NOT NULL, user_request TEXT, recipient TEXT NOT NULL, brief TEXT NOT NULL, "
                   "fingerprint TEXT NOT NULL, retry_of TEXT, state TEXT NOT NULL, attempt TEXT, "
                   "lease_until REAL, stop_reason TEXT, error TEXT, result_file TEXT, result_hash TEXT, "
                   "result_chars INTEGER, policy_revision INTEGER NOT NULL, created REAL NOT NULL, "
                   "deadline REAL NOT NULL, updated REAL NOT NULL, UNIQUE (company, sender, request_id))")
        db.close()
        store = CompanyStore(old, self.dir / "results", clock=self.clock)
        self.addCleanup(store.close)
        self.populate(store)
        mgr = Identity("acme", "mgr", store.open_user_request("acme", 10_000))
        task, _ = store.delegate(mgr, {"request_id": "r1", "recipient": "writer", **BRIEF})
        job = store.claim(self.writer)
        self.assertTrue(store.heartbeat(self.writer, job["task_id"], job["attempt_id"]))
        self.assertEqual(store.state(task["task_id"]), "running")


class Budgets(Base):
    def spent(self, member="writer"):
        return self.store.db.execute("SELECT spent FROM members WHERE company='acme' AND id=?",
                                     (member,)).fetchone()[0]

    def test_a_result_sent_twice_is_charged_once(self):
        self.assign("r1")
        job = self.store.claim(self.writer)
        for _ in range(2):
            self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "done", usage={"cost": 7})
        self.assertEqual(self.spent(), 7)
        self.assertEqual(self.store.usage_for("acme", self.req)["cost"], 7)

    def test_the_cost_of_a_cancelled_attempt_counts_once(self):
        # Spent is spent: the first report after a cancel is charged, a repeat of it is not.
        self.assign("r1")
        job = self.store.claim(self.writer)
        self.store.cancel(self.mgr, job["task_id"])
        for _ in range(2):
            self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "late", usage={"cost": 5})
        self.assertEqual(self.spent(), 5)

    def test_a_member_that_spent_its_budget_gets_no_new_task(self):
        self.store.add_member("acme", "writer", "member", budget=5)
        svc = CompanyService(self.store, FakeProvider(lambda m, b: ("success", "y" * 40)))
        token = svc.member_session("acme", "writer")
        self.assign("r1")
        self.assertEqual(svc.work_once(token), "succeeded")
        self.refused("member_budget_spent", self.assign, "r2")

    def test_a_queued_task_stops_when_the_budget_ran_out_meanwhile(self):
        self.store.add_member("acme", "writer", "member", budget=5)
        svc = CompanyService(self.store, FakeProvider(lambda m, b: ("success", "y" * 40)))
        token = svc.member_session("acme", "writer")
        self.assign("r1")
        second, _ = self.assign("r2")                     # accepted: nothing spent yet
        svc.work_once(token)
        self.assertIsNone(svc.work_once(token))
        self.assertEqual(self.store.check(self.mgr, second["task_id"])["error"], "budget_spent")
        self.assertEqual(len(svc.provider.calls), 1)      # the model was never called for it

    def test_the_user_request_has_its_own_budget(self):
        req = self.store.open_user_request("acme", budget=5)
        mgr = Identity("acme", "mgr", req)
        svc = CompanyService(self.store, FakeProvider(lambda m, b: ("success", "y" * 40)))
        self.assign("r1", "writer", mgr)
        svc.work_once(svc.member_session("acme", "writer"))
        self.refused("request_budget_spent", self.assign, "r2", "reviewer", mgr)


class Concurrency(Base):
    def test_two_claims(self):
        self.assign()
        stores, got, barrier = [self.store, self.new_store()], [], threading.Barrier(2)

        def go(n):
            barrier.wait()
            got.append(stores[n].claim(self.writer))
        threads = [threading.Thread(target=go, args=(n,)) for n in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(got), 2)          # both answered; neither died on a lock error
        self.assertEqual(sum(j is not None for j in got), 1)

    def test_old_attempt_after_lost_worker(self):
        # A lost worker's task fails instead of being claimed again: the lost process may still act.
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        self.clock.now += LEASE
        self.store.sweep()
        self.assertEqual(self.store.state(task["task_id"]), "failed")
        self.assertIsNone(self.store.claim(self.writer))   # not run a second time
        self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "too late")
        self.assertEqual(self.store.check(self.mgr, task["task_id"])["error"], "worker_lost")
        self.store.submit(self.writer, job["task_id"], "a-made-up-attempt", "success", "x")
        self.assertEqual(self.store.state(task["task_id"]), "failed")

    def test_a_made_up_attempt_on_a_running_task(self):
        task, _ = self.assign()
        self.store.claim(self.writer)
        self.store.submit(self.writer, task["task_id"], "not-the-attempt", "success", "x")
        self.assertEqual(self.store.state(task["task_id"]), "running")

    def test_result_from_another_member(self):
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        self.store.submit(self.reviewer, job["task_id"], job["attempt_id"], "success", "not mine")
        self.assertEqual(self.store.state(task["task_id"]), "running")

    def test_engine_error_is_failure(self):
        def boom(member, brief):
            raise RuntimeError("engine said no")
        svc = CompanyService(self.store, FakeProvider(boom))
        token = svc.member_session("acme", "writer")
        self.assign("r1")
        self.assertEqual(svc.work_once(token), "failed")
        svc.provider.script = lambda m, b: ("success", "   ")    # exit 0, but no result
        self.assign("r2")
        self.assertEqual(svc.work_once(token), "failed")


class Cancel(Base):
    def test_cancel_queued(self):
        task, _ = self.assign()
        self.assertEqual(self.store.cancel(self.mgr, task["task_id"]), "cancelled")
        self.assertIsNone(self.store.claim(self.writer))

    def test_cancel_running(self):
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        self.assertEqual(self.store.cancel(self.mgr, task["task_id"]), "cancelling")
        self.assertEqual(self.store.state(task["task_id"]), "cancelling")
        self.assertEqual(self.store.confirm_stopped(self.writer, job["task_id"], job["attempt_id"]), "cancelled")

    def test_cancel_terminal(self):
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "done")
        self.assertEqual(self.store.cancel(self.mgr, task["task_id"]), "succeeded")

    def test_cancelling_the_request_reaches_its_tasks_only(self):
        mine, _ = self.assign("r1")
        other_req = Identity("acme", "mgr", self.store.open_user_request("acme", 10_000))
        other, _ = self.assign("r2", "reviewer", other_req)
        self.assertEqual(self.store.cancel_user_request(self.mgr), 1)
        self.assertEqual(self.store.state(mine["task_id"]), "cancelled")
        self.assertEqual(self.store.state(other["task_id"]), "queued")


class Late(Base):
    def test_result_after_cancel(self):
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        self.store.cancel(self.mgr, task["task_id"])
        self.store.confirm_stopped(self.writer, job["task_id"], job["attempt_id"])
        self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "late")
        self.assertEqual(self.store.state(task["task_id"]), "cancelled")
        self.assertIn("result_refused", [e["kind"] for e in self.store.events("acme")])

    def test_result_after_interrupted(self):
        task, _ = self.assign()
        job = self.store.claim(self.writer)
        self.new_store().recover()
        self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "old")
        self.assertEqual(self.store.state(task["task_id"]), "interrupted")


class Crash(Base):
    def test_crash_while_running(self):
        task, _ = self.assign()
        self.store.claim(self.writer)
        booted = self.new_store()
        booted.recover()
        self.assertEqual(booted.check(self.mgr, task["task_id"])["state"], "interrupted")
        self.assertIsNone(booted.claim(self.writer))

    def test_crash_while_queued(self):
        task, _ = self.assign()
        booted = self.new_store()
        booted.recover()
        self.assertEqual(booted.state(task["task_id"]), "interrupted")
        self.assertIsNone(booted.claim(self.writer))


class Audit(Base):
    def test_audit_holds_no_content(self):
        self.assign("r1", "writer", None, goal="SECRET-GOAL")
        job = self.store.claim(self.writer)
        self.store.submit(self.writer, job["task_id"], job["attempt_id"], "success", "SECRET-RESULT")
        flat = json.dumps(self.store.events("acme"))
        self.assertNotIn("SECRET", flat)


class Scenario(Base):
    """A manager, a writer and a reviewer, end to end, on the fake provider."""

    def test_manager_writer_reviewer_and_what_it_cost(self):
        def script(member, brief):
            if member == "writer":
                return "success", "Fresh bread every morning, from 6."
            return "success", "OK: clear, short, no prices."
        svc = CompanyService(self.store, FakeProvider(script))
        mgr, req = svc.start("acme", "mgr", budget=10_000)
        writer, reviewer = svc.member_session("acme", "writer"), svc.member_session("acme", "reviewer")

        draft = svc.assign(mgr, {"request_id": "draft", "recipient": "writer", **BRIEF})
        self.assertEqual(svc.work_once(writer), "succeeded")
        self.assertEqual(svc.check(mgr, draft["task_id"])["preview"], "Fresh bread every morning, from 6.")
        text = svc.collect(mgr, draft["task_id"])["text"]
        review = svc.assign(mgr, {"request_id": "review", "recipient": "reviewer",
                                  "goal": f"review this ad: {text}", "deliverable": "OK or a list of fixes",
                                  "bounds": "do not rewrite it"})
        self.assertEqual(svc.work_once(reviewer), "succeeded")
        self.assertTrue(svc.collect(mgr, review["task_id"])["text"].startswith("OK"))

        spent = self.store.usage_for("acme", req)
        self.assertEqual((spent["runs"], spent["calls"]), (2, 2))
        self.assertEqual(spent["input"] + spent["output"],
                         sum(c["input"] + c["output"] for c in svc.provider.calls))
        # Nothing ran twice, and the other company saw nothing.
        self.assertIsNone(svc.work_once(writer))
        self.assertEqual(self.store.events("other"), [])


class Manager(Base):
    """The manager loop on a scripted manager: plan, assign, collect, answer."""

    def test_plan_assign_collect_answer(self):
        svc = CompanyService(self.store, FakeProvider(lambda m, b: ("success", "Fresh bread from 6.")))
        writer = svc.member_session("acme", "writer")

        def policy(view):
            if view["plan"] is None:
                return {"do": "plan", "effort": "compare", "facts": [], "guesses": [], "steps": ["ask writer"]}
            if not view["tasks"]:
                return {"do": "assign", "calls": [{"request_id": "d1", "recipient": "writer", **BRIEF}]}
            if not view["collected"]:
                return {"do": "collect", "task_id": next(iter(view["tasks"]))}
            return {"do": "answer", "text": next(iter(view["collected"].values()))}

        loop = ManagerLoop(svc, "acme", "mgr", FakeManager(policy), drive=lambda: svc.work_once(writer),
                           sleep=lambda s: None)
        out = loop.run("an ad for the bakery", budget=10_000)
        self.assertEqual((out["outcome"], out["answer"]), ("answered", "Fresh bread from 6."))
        self.assertEqual(out["usage"]["runs"], 1)
        self.assertEqual(out["usage"]["manager_calls"], 4)
        folder = self.dir / "results" / "acme" / "mgr" / "requests" / out["request"]
        self.assertTrue((folder / "plan.md").exists())
        self.assertEqual(len((folder / "progress.jsonl").read_text(encoding="utf-8").splitlines()), 5)

    def test_simple_effort_tasks_nobody(self):
        svc = CompanyService(self.store, FakeProvider(lambda m, b: ("success", "x")))
        actions = iter([{"do": "plan", "effort": "simple", "steps": ["answer"]},
                        {"do": "assign", "calls": [{"request_id": "d1", "recipient": "writer", **BRIEF}]},
                        {"do": "answer", "text": "done myself"}])
        out = ManagerLoop(svc, "acme", "mgr", FakeManager(lambda view: next(actions))).run("hi", 10_000)
        self.assertEqual(out["outcome"], "answered")
        self.assertEqual(self.count(), 0)


class Timer(Base):
    """Who calls sweep, and a worker that stops when its task is cancelled."""

    def test_the_sweeper_ends_a_late_task_on_its_own(self):
        sweeper = CompanyService(self.store, FakeProvider(lambda m, b: ("success", "x"))).boot(every=0.02)
        self.addCleanup(sweeper.stop)
        task, _ = self.assign()
        self.clock.now += DEADLINE + 1
        for _ in range(200):
            if self.store.state(task["task_id"]) == "failed":
                break
            threading.Event().wait(0.02)
        self.assertEqual(self.store.check(self.mgr, task["task_id"])["error"], "deadline_exceeded")
        self.assertEqual(sweeper.errors, [])

    def test_boot_marks_unfinished_work_interrupted_before_the_timer_starts(self):
        task, _ = self.assign()
        CompanyService(self.store, FakeProvider(lambda m, b: ("success", "x"))).boot(every=60).stop()
        self.assertEqual(self.store.state(task["task_id"]), "interrupted")

    def test_a_cancelled_run_is_told_to_stop_and_ends_cancelled_after_it_stopped(self):
        saw = {}

        def script(member, brief, stop):
            saw["stopped"] = stop.wait(5)       # a run that would take 5 s unless told to stop
            return "success", "too late"
        svc = CompanyService(self.store, FakeProvider(script))
        mgr, _ = svc.start("acme", "mgr", budget=10_000)
        task = svc.assign(mgr, {"request_id": "r1", "recipient": "writer", **BRIEF})
        threading.Timer(0.1, lambda: svc.cancel(mgr, task["task_id"])).start()
        state = svc.work_once(svc.member_session("acme", "writer"), beat=0.02)
        self.assertEqual(state, "cancelled")
        self.assertTrue(saw["stopped"])
        self.assertIsNone(svc.check(mgr, task["task_id"]).get("preview"))


if __name__ == "__main__":
    unittest.main()
