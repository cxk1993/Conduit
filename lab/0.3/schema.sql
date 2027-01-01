-- New local lab3 database only. No import, migration or key material here.
PRAGMA foreign_keys=ON;
PRAGMA synchronous=FULL;
BEGIN IMMEDIATE;
CREATE TABLE relationship (
 rel TEXT PRIMARY KEY NOT NULL, pin TEXT NOT NULL CHECK(length(pin)=64),
 phase TEXT NOT NULL CHECK(phase IN ('active','frozen','retired','readonly')),
 epoch INTEGER NOT NULL CHECK(epoch>0), disclose_stored INTEGER NOT NULL CHECK(disclose_stored IN(0,1))
) STRICT;
CREATE TABLE contacts (
 card_id TEXT PRIMARY KEY NOT NULL, rel TEXT REFERENCES relationship,
 purpose TEXT NOT NULL, card_digest TEXT NOT NULL, expires_utc TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('issued','seen','consumed','revoked','expired'))
) STRICT;
CREATE TABLE endpoint (
 rel TEXT REFERENCES relationship, addr TEXT NOT NULL, port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
 local_scope TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN(0,1)),
 PRIMARY KEY(rel,addr,port)
) STRICT;
CREATE TABLE item (
 rel TEXT REFERENCES relationship, side TEXT CHECK(side IN('in','out')), id TEXT,
 kind TEXT NOT NULL CHECK(kind IN('message','offer')), raw BLOB NOT NULL CHECK(length(raw) BETWEEN 1 AND 16384),
 bytes BLOB CHECK(bytes IS NULL OR length(bytes)<=1048576),
 state TEXT NOT NULL, stopped INTEGER NOT NULL DEFAULT 0 CHECK(stopped IN(0,1)),
 CHECK((side='out' AND state IN('ready','unknown','deferred','declined','peer-stored'))
 OR (side='in' AND state IN('pending','approved','refused','revoked','stored'))),
 CHECK(kind='offer' OR bytes IS NULL),
 CHECK(kind!='offer' OR ((side='out' OR state='stored')=(bytes IS NOT NULL))),
 CHECK(kind!='message' OR side!='in' OR state='stored'),
 PRIMARY KEY(rel,side,id)
) STRICT;
CREATE TABLE grant_record (
 rel TEXT, side TEXT DEFAULT 'in' CHECK(side='in'), id TEXT, epoch INTEGER NOT NULL,
 raw_digest TEXT NOT NULL, until_utc TEXT NOT NULL, purpose TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('live','spent','revoked','expired')),
 PRIMARY KEY(rel,side,id), FOREIGN KEY(rel,side,id) REFERENCES item
) STRICT;
CREATE TABLE attempt (
 attempt_id TEXT PRIMARY KEY NOT NULL, rel TEXT, side TEXT NOT NULL, id TEXT NOT NULL,
 session_id TEXT NOT NULL, adapter TEXT NOT NULL, endpoint_ref TEXT NOT NULL,
 outcome TEXT NOT NULL, body_attempts INTEGER NOT NULL DEFAULT 0 CHECK(body_attempts IN(0,1)),
 FOREIGN KEY(rel,side,id) REFERENCES item
) STRICT;
CREATE TABLE evidence (
 seq INTEGER PRIMARY KEY, at_utc TEXT NOT NULL, rel TEXT NOT NULL REFERENCES relationship,
 side TEXT, id TEXT, attempt_id TEXT, event TEXT NOT NULL, detail_digest TEXT
) STRICT;
CREATE TABLE reserved (
 session_id TEXT, rel TEXT REFERENCES relationship, id TEXT,
 n INTEGER NOT NULL CHECK(n BETWEEN 0 AND 1048576), until_utc TEXT NOT NULL,
 PRIMARY KEY(session_id,rel,id), UNIQUE(rel,id)
) STRICT;
PRAGMA user_version=3;
COMMIT;
