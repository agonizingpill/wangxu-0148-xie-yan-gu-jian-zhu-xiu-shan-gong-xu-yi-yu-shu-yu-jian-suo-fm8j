-- Immutable spot-check tickets and their dispatched survey lines.
CREATE TABLE spot_checks (
    code TEXT PRIMARY KEY NOT NULL
        CHECK (length(code) BETWEEN 1 AND 60),
    actor_role TEXT NOT NULL
        CHECK (actor_role IN ('admin','operator','viewer')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE spot_check_lines (
    ticket TEXT NOT NULL
        REFERENCES spot_checks(code),
    slot INTEGER NOT NULL
        CHECK (slot IN (1, 2)),
    line TEXT NOT NULL
        REFERENCES source_lines(code),
    PRIMARY KEY (ticket, slot),
    UNIQUE (ticket, line)
);
