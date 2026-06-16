import sqlite3, time, os
from contextlib import contextmanager
from pathlib import Path

DB_PATH = str(Path(__file__).parent / "gateway_v8.db")


@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def _quarantine_corrupt_db():
    """A malformed/partial ledger must never block startup. Move the bad file
    (and any stale -journal/-wal) aside so a fresh one can be created. The
    ledger is telemetry, not source-of-truth - losing it is acceptable."""
    ts = time.strftime("%Y%m%d_%H%M%S")
    for suffix in ("", "-journal", "-wal", "-shm"):
        p = DB_PATH + suffix
        if os.path.exists(p):
            try:
                os.replace(p, f"{p}.corrupt-{ts}.bak")
            except OSError:
                try:
                    os.remove(p)
                except OSError:
                    pass


def init():
    # Self-heal: if the existing ledger is corrupt, quarantine it and start
    # fresh rather than crashing the whole gateway on boot.
    if os.path.exists(DB_PATH):
        try:
            with conn() as c:
                if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise sqlite3.DatabaseError("quick_check failed")
        except sqlite3.DatabaseError:
            _quarantine_corrupt_db()
    with conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            input_tokens INTEGER DEFAULT 0,
            output_tokens INTEGER DEFAULT 0,
            cache_create_tokens INTEGER DEFAULT 0,
            cache_read_tokens INTEGER DEFAULT 0,
            latency_ms INTEGER DEFAULT 0,
            status TEXT,
            error TEXT,
            prompt_chars INTEGER DEFAULT 0,
            response_chars INTEGER DEFAULT 0,
            override TEXT,
            attempted TEXT,
            tool_calls INTEGER DEFAULT 0,
            reasoning_applied INTEGER DEFAULT 0,
            tool_dialect TEXT,
            call_role TEXT DEFAULT 'worker',
            router_decision TEXT,
            embed_dim INTEGER,
            agent TEXT,
            session TEXT,
            retries INTEGER DEFAULT 0
        )""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_ts ON calls(ts DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_prov_ts ON calls(provider, ts DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_role_ts ON calls(call_role, ts DESC)")
        # V8: backwards-compatible upgrade — add the new columns if a pre-V8
        # database is being reused.
        cols = {r["name"] for r in c.execute("PRAGMA table_info(calls)").fetchall()}
        if "embed_dim" not in cols:
            c.execute("ALTER TABLE calls ADD COLUMN embed_dim INTEGER")
        if "agent" not in cols:
            c.execute("ALTER TABLE calls ADD COLUMN agent TEXT")
        if "session" not in cols:
            c.execute("ALTER TABLE calls ADD COLUMN session TEXT")
        if "retries" not in cols:
            c.execute("ALTER TABLE calls ADD COLUMN retries INTEGER DEFAULT 0")
        c.execute("CREATE INDEX IF NOT EXISTS idx_agent_ts ON calls(agent, ts DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_session_ts ON calls(session, ts DESC)")


def log_call(provider, model, input_tokens=0, output_tokens=0, latency_ms=0,
             status="ok", error=None, prompt_chars=0, response_chars=0,
             override=None, attempted=None,
             cache_create_tokens=0, cache_read_tokens=0,
             tool_calls=0, reasoning_applied=False, tool_dialect=None,
             call_role="worker", router_decision=None, embed_dim=None,
             agent=None, session=None, retries=0):
    # Telemetry is best-effort: a locked or corrupt ledger must never turn a
    # successful (or already-failing) provider call into a 500/502.
    try:
        with conn() as c:
            c.execute(
                """INSERT INTO calls (ts, provider, model, input_tokens, output_tokens,
                                      cache_create_tokens, cache_read_tokens,
                                      latency_ms, status, error, prompt_chars, response_chars,
                                      override, attempted, tool_calls, reasoning_applied, tool_dialect,
                                      call_role, router_decision, embed_dim,
                                      agent, session, retries)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (time.time(), provider, model, input_tokens, output_tokens,
                 cache_create_tokens, cache_read_tokens, latency_ms,
                 status, error, prompt_chars, response_chars,
                 override, attempted, tool_calls, 1 if reasoning_applied else 0, tool_dialect,
                 call_role, router_decision, embed_dim,
                 agent, session, retries),
            )
    except sqlite3.Error as e:
        print(f"[db] log_call skipped (ledger unavailable): {e}")


def by_agent(session=None, since=None):
    """V8: per-agent cost/token rollup. When `session` is set, scopes the
    rollup to a single flow-run; otherwise rolls up the calendar day."""
    where = ["ts >= ?"]
    args = [since if since is not None else (time.time() - (time.time() % 86400))]
    if session:
        where.append("session=?"); args.append(session)
    q = (
        "SELECT agent, provider, COUNT(*) AS calls, "
        "SUM(input_tokens) AS in_tok, SUM(output_tokens) AS out_tok, "
        "SUM(latency_ms) AS total_latency_ms, "
        "SUM(retries) AS total_retries, "
        "SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS ok, "
        "SUM(CASE WHEN status='error' THEN 1 ELSE 0 END) AS errors "
        "FROM calls WHERE " + " AND ".join(where) + " AND agent IS NOT NULL "
        "GROUP BY agent, provider"
    )
    with conn() as c:
        rows = c.execute(q, args).fetchall()
        out: dict[str, list[dict]] = {}
        for r in rows:
            out.setdefault(r["agent"], []).append(dict(r))
        return out


def recent(limit=100, provider=None, status=None):
    q = "SELECT * FROM calls"
    where, args = [], []
    if provider:
        where.append("provider=?"); args.append(provider)
    if status:
        where.append("status=?"); args.append(status)
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY ts DESC LIMIT ?"
    args.append(limit)
    with conn() as c:
        return [dict(r) for r in c.execute(q, args).fetchall()]


def aggregate(call_role=None):
    now = time.time()
    day_start = now - (now % 86400)
    q = """SELECT provider,
                  COUNT(*) AS calls,
                  SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS ok_calls,
                  SUM(CASE WHEN status='error' THEN 1 ELSE 0 END) AS errors,
                  SUM(input_tokens) AS in_tok,
                  SUM(output_tokens) AS out_tok,
                  SUM(cache_read_tokens) AS cache_reads,
                  SUM(cache_create_tokens) AS cache_creates,
                  SUM(tool_calls) AS tool_calls,
                  AVG(latency_ms) AS avg_latency,
                  MAX(ts) AS last_ts
             FROM calls WHERE ts >= ?"""
    args = [day_start]
    if call_role == "worker":
        q += " AND (call_role='worker' OR call_role IS NULL)"
    elif call_role == "router":
        q += " AND call_role LIKE 'router%'"
    elif call_role:
        q += " AND call_role=?"
        args.append(call_role)
    q += " GROUP BY provider"
    with conn() as c:
        rows = c.execute(q, args).fetchall()
        return {r["provider"]: dict(r) for r in rows}
