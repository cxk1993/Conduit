"""Local database shape and transaction checks, no network."""
import sqlite3
from pathlib import Path

def check():
    db=sqlite3.connect(":memory:")
    db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
    if db.execute("PRAGMA user_version").fetchone()!=(3,):
        raise RuntimeError("schema version")
    db.execute("INSERT INTO relationship VALUES ('R',?,'active',1,1)",("0"*64,))
    db.execute("INSERT INTO item VALUES ('R','in','F','offer',X'01',NULL,'approved',0)")
    db.execute("INSERT INTO grant_record VALUES ('R','in','F',1,'hash','T','sample','live')")
    db.execute("INSERT INTO reserved VALUES ('S','R','F',0,'T')")
    db.commit()
    for bad in [
        "UPDATE item SET state='stored' WHERE id='F'",
        "INSERT INTO reserved VALUES ('S2','R','F',1,'T')",
        "INSERT INTO evidence(at_utc,rel,event) VALUES ('T','missing','bad')",
        "INSERT INTO item VALUES ('R','in','F','offer',X'02',NULL,'pending',0)",
        "UPDATE item SET bytes=zeroblob(1048577),state='stored' WHERE id='F'"
    ]:
        try:
            db.execute(bad)
        except sqlite3.IntegrityError:
            db.rollback()
        else:
            raise RuntimeError("constraint absent")
    for action in ("rollback","commit"):
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE item SET bytes=X'',state='stored' WHERE id='F'")
        db.execute("UPDATE grant_record SET state='spent'")
        db.execute("DELETE FROM reserved")
        db.execute("INSERT INTO evidence(at_utc,rel,event) VALUES ('T','R','commit')")
        getattr(db,action)()
        row=db.execute("SELECT item.state,length(bytes),grant_record.state,(SELECT count(*) FROM reserved),(SELECT count(*) FROM evidence) FROM item JOIN grant_record USING(rel,side,id)").fetchone()
        if row != (("approved",None,"live",1,0) if action=="rollback" else ("stored",0,"spent",0,1)):
            raise RuntimeError("unexpected transaction result")
    db.close()
    print("Schema checks passed: 5 constraints, rollback and commit. SQLite",sqlite3.sqlite_version)

if __name__=="__main__":
    check()
