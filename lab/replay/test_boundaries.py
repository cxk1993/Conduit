"""Reference checks; passing these does not certify a production implementation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from conduit_replay import scoped_id
from receipt import EVENT, connect, fetch_one, flush, save, settle, setup
from rotation import Row, fill_page, page


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        setup(self.root, 2)
        self.k = connect(self.root, "keeper")
        self.r = connect(self.root, "inbox")
        self.addCleanup(self.k.close)
        self.addCleanup(self.r.close)

    def test_late_confirmation_does_not_close_next_ticket(self):
        fetch_one(self.k, self.r)
        flush(self.k, self.r)
        self.assertEqual(settle(self.k, "0", 300), "closed")
        self.assertEqual(self.k.execute("SELECT body FROM hold WHERE ticket='1'").fetchone(),
                         ("letter",))

    def test_exact_expiry_no_fetch(self):
        fetch_one(self.k, self.r, now=200)
        self.assertEqual(self.r.execute("SELECT * FROM queue").fetchall(), [])

    def test_expiry_after_local_commit(self):
        fetch_one(self.k, self.r, now=199)
        flush(self.k, self.r, now=200)
        self.assertEqual(self.r.execute("SELECT status FROM queue").fetchone(), ("expired",))
        self.assertEqual(self.r.execute("SELECT body FROM message").fetchone(), ("letter",))

    def test_withdrawn_while_ack_pending(self):
        fetch_one(self.k, self.r)
        with self.k:
            self.k.execute("UPDATE hold SET state='refused' WHERE ticket='0'")
        flush(self.k, self.r)
        self.assertEqual(self.r.execute("SELECT status FROM queue").fetchone(), ("refused",))

    def test_missing_ticket_is_not_success(self):
        fetch_one(self.k, self.r)
        with self.k:
            self.k.execute("DELETE FROM hold WHERE ticket='0'")
        flush(self.k, self.r)
        self.assertEqual(self.r.execute("SELECT status FROM queue").fetchone(), ("unknown",))

    def test_queue_write_failure_rolls_back_message(self):
        self.r.execute("""CREATE TRIGGER fail BEFORE INSERT ON queue
                          BEGIN SELECT RAISE(ABORT,'simulated write failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            fetch_one(self.k, self.r)
        self.assertEqual(self.r.execute("SELECT * FROM message").fetchall(), [])
        self.assertEqual(self.k.execute("SELECT count(*) FROM hold WHERE state='open'").fetchone(),
                         (2,))

    def test_same_event_changed_body_no_confirmation(self):
        save(self.r, "0", "letter")
        with self.assertRaisesRegex(ValueError, "event conflict"):
            save(self.r, "1", "revised")
        self.assertEqual(self.r.execute("SELECT ticket FROM queue").fetchall(), [("0",)])

    def test_same_ticket_changed_event_rollback(self):
        save(self.r, "0", "letter")
        with self.assertRaisesRegex(ValueError, "ticket conflict"):
            save(self.r, "0", "letter", event="other")
        self.assertEqual(self.r.execute("SELECT id FROM message").fetchall(), [(EVENT,)])

    def test_parallel_writers_keep_both_tickets(self):
        def put(t):
            with closing(connect(self.root, "inbox")) as r:
                save(r, t, "letter")
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(put, ["0", "1", "1", "0"]))
        self.assertEqual(self.r.execute("SELECT count(*) FROM message").fetchone(), (1,))
        self.assertEqual(self.r.execute("SELECT count(*) FROM queue").fetchone(), (2,))


class Scope(unittest.TestCase):
    def test_distinct_number_spaces(self):
        keys = {scoped_id(*x) for x in [
            ("a", "b", "c", "1"), ("a", "b", "d", "1"), ("a", "B", "c", "1"),
            ("A", "b", "c", "1"), ("a", "b", "c", "1", "2"),
            ("a:b", "c", "d", "1"), ("a", "b:c", "d", "1"),
        ]}
        self.assertEqual(len(keys), 7)

    def test_unstable_number_and_reversible_scope(self):
        self.assertIsNone(scoped_id("a", "b", "c", None))
        self.assertEqual(json.loads(scoped_id("a", "b", "c", "001"))[-1], "001")


class Attention(unittest.TestCase):
    def setUp(self):
        self.a = Row("a", "table", "A", "3 秒")
        self.b = Row("b", "table", "B", "3 毫秒")
        self.rows = [self.a, self.b]
        self.view = {"public"}

    def test_zero_budget(self):
        for fn in [fill_page, page]:
            self.assertEqual(fn(self.rows, self.view, ["a"], set(), budget=0, **(
                {"slots": 0} if fn is page else {})), [])

    def test_recheck_scope_before_display(self):
        rows = self.rows + [replace(self.a, uid="s", scope="private"),
                            replace(self.b, uid="d", declined=True)]
        self.assertEqual(fill_page(rows, self.view, ["s", "d", "a"], set()),
                         [[self.a], [self.b]])
        self.assertEqual(fill_page(rows, set(), ["a", "b", "s"], set()), [])

    def test_only_same_thread_version_and_scope_can_share_a_card(self):
        rows = [self.a, replace(self.a, uid="copy", sender="C"),
                replace(self.a, uid="v", version="v2"), replace(self.a, uid="t", thread="t"),
                replace(self.a, uid="p", scope="private"), self.b]
        shown = fill_page(rows, {"public", "private"}, [], set())
        self.assertEqual(len(shown), 5)
        self.assertEqual(shown[0], rows[:2])
        self.assertEqual(sum(map(len, shown)), len(rows))

    def test_different_replies_keep_both_observations(self):
        # Reply anchors are distinct discussions; don't group two separate decisions.
        a = Row("1", "work-a", "A", "同意")
        b = Row("2", "work-b", "B", "同意")
        self.assertEqual(fill_page([a, b], self.view, ["1", "1"], set()), [[a], [b]])

    def test_unseen_opinion_can_return_after_fold(self):
        self.assertEqual(fill_page(self.rows, self.view, ["a"], set(), 1), [[self.a]])
        self.assertEqual(fill_page(self.rows, self.view, ["a"], {"a"}, 1), [[self.b]])

    def test_exhaust_and_reset(self):
        rows = [replace(self.a, uid=str(i), text=str(i)) for i in range(21)]
        seen = set()
        for n in [10, 10, 1, 0]:
            result = fill_page(rows, self.view, ["0"], seen)
            self.assertEqual(len(result), n)
            seen.update(card[0].uid for card in result)
        self.assertEqual(len(seen), 21)
        self.assertEqual(len(fill_page(rows, self.view, [], set())), 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
