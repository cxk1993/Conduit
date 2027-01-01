"""Regression cases usable on the unmodified T1 snapshot as well."""

from policy import utc_plus
from store import Store
from test_store import BODY, Base, offer


class GrantTests(Base):
    def check_change(self, sql):
        self.assertEqual(self.r.on_offer(offer()), "defer")
        self.assertEqual(self.r.approve("校样", utc_plus()), "local")
        self.assertEqual(self.r.on_offer(offer()), "accept")
        with Store(self.dir / "state.sqlite") as other:
            other.db.execute(sql)
        self.assertEqual(self.r.on_bytes(BODY), "decline")
        self.assertIsNone(self.r.row["bytes"])
        self.assertEqual(self.r.snapshot()["commits"], 0)
        self.assertFalse(self.store.reserved("rel-1"))

    def test_expired(self):
        self.check_change("UPDATE grant_record SET until_utc='2000-01-01T00:00:00Z'")

    def test_missing(self):
        self.check_change("DELETE FROM grant_record")

    def test_revoked(self):
        self.check_change("UPDATE grant_record SET state='revoked'")

    def test_epoch_changed(self):
        self.check_change("UPDATE relationship SET epoch=epoch+1")
