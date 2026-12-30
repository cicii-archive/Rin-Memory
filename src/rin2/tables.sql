-- All paths refer to this database. Derived relations use stable source IDs.
CREATE TABLE IF NOT EXISTS projects(
    project TEXT PRIMARY KEY, record INTEGER NOT NULL, recall INTEGER NOT NULL,
    embedding INTEGER NOT NULL, remote INTEGER NOT NULL, epoch INTEGER NOT NULL DEFAULT 1,
    record_epoch INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS shares(
    src TEXT REFERENCES projects, dst TEXT REFERENCES projects,
    PRIMARY KEY(src,dst), CHECK(src<>dst)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sessions(
    sid TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects,
    turn INTEGER DEFAULT 0, nonce TEXT, generation INTEGER DEFAULT 0,
    mode TEXT DEFAULT 'off', waited INTEGER DEFAULT 0, spent INTEGER DEFAULT 0,
    attempts INTEGER DEFAULT 0, UNIQUE(project,sid)
);
-- All handled prompt identifiers, including empty and refused turns, without queries.
CREATE TABLE IF NOT EXISTS prompt_receipts(
    sid TEXT REFERENCES sessions, nonce TEXT, PRIMARY KEY(sid,nonce)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS segments(
    seg INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT NOT NULL REFERENCES sessions,
    first_pos INTEGER NOT NULL, last_pos INTEGER NOT NULL, size INTEGER NOT NULL,
    touched REAL NOT NULL, cause TEXT, revision INTEGER NOT NULL DEFAULT 0,
    prompt TEXT, ready INTEGER DEFAULT 0, UNIQUE(sid,first_pos)
);
CREATE UNIQUE INDEX IF NOT EXISTS open_section ON segments(sid) WHERE cause IS NULL;
CREATE INDEX IF NOT EXISTS graph_queue ON segments(ready,seg) WHERE cause IS NOT NULL;
CREATE TABLE IF NOT EXISTS messages(
    rid INTEGER PRIMARY KEY AUTOINCREMENT, mid TEXT NOT NULL UNIQUE,
    project TEXT NOT NULL, sid TEXT NOT NULL, pos INTEGER NOT NULL, turn TEXT,
    phase TEXT NOT NULL, stamp TEXT, body TEXT NOT NULL, external INTEGER NOT NULL,
    seg INTEGER NOT NULL REFERENCES segments,
    FOREIGN KEY(project,sid) REFERENCES sessions(project,sid), UNIQUE(sid,pos)
);
CREATE INDEX IF NOT EXISTS segment_content ON messages(seg,pos);
CREATE INDEX IF NOT EXISTS corpus ON messages(project,rid);
CREATE TABLE IF NOT EXISTS gaps(
    sid TEXT REFERENCES sessions, pos INTEGER, PRIMARY KEY(sid,pos)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS removed(
    mid TEXT PRIMARY KEY
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS terms(
    project TEXT, term TEXT, rid INTEGER REFERENCES messages ON DELETE CASCADE,
    PRIMARY KEY(project,term,rid)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS terms_by_message ON terms(rid);
CREATE TABLE IF NOT EXISTS vectors(
    mid TEXT PRIMARY KEY REFERENCES messages(mid) ON DELETE CASCADE,
    model TEXT NOT NULL, data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
    event INTEGER PRIMARY KEY AUTOINCREMENT, seg INTEGER REFERENCES segments, tag TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS graph_segment ON events(seg);
CREATE TABLE IF NOT EXISTS links(
    event INTEGER REFERENCES events ON DELETE CASCADE,
    mid TEXT REFERENCES messages(mid) ON DELETE CASCADE, PRIMARY KEY(event,mid)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS graph_message ON links(mid);
CREATE TABLE IF NOT EXISTS cues(
    event INTEGER REFERENCES events ON DELETE CASCADE,
    term TEXT NOT NULL, original TEXT NOT NULL, PRIMARY KEY(event,term)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS graph_term ON cues(term);
CREATE TABLE IF NOT EXISTS active(
    sid TEXT REFERENCES sessions, mid TEXT REFERENCES messages(mid) ON DELETE CASCADE,
    via TEXT REFERENCES messages(mid) ON DELETE CASCADE, score REAL NOT NULL, hit INTEGER NOT NULL,
    fresh INTEGER NOT NULL, PRIMARY KEY(sid,mid)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS active_source ON active(mid);
CREATE INDEX IF NOT EXISTS active_via ON active(via);
-- A compact resets only visible. An unsuccessful submission can be retried.
CREATE TABLE IF NOT EXISTS history(
    seq INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT NOT NULL, sid TEXT REFERENCES sessions,
    turn INTEGER NOT NULL, entry TEXT NOT NULL, stamp TEXT NOT NULL,
    mid TEXT REFERENCES messages(mid) ON DELETE CASCADE, start INTEGER, end INTEGER,
    status TEXT NOT NULL, visible INTEGER NOT NULL, CHECK(start>=0 AND end>start)
);
CREATE INDEX IF NOT EXISTS history_sid ON history(sid,visible,mid);
CREATE INDEX IF NOT EXISTS history_batch ON history(batch);
CREATE INDEX IF NOT EXISTS history_source ON history(mid);
PRAGMA user_version=3;
