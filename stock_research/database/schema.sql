-- Storage for every external data source used by the research agents.
-- Safe to run repeatedly. Adding a data source needs no schema change: it is a
-- new row in data_sources, and its own fields go in the JSONB columns.

CREATE TABLE IF NOT EXISTS data_sources (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code        text NOT NULL UNIQUE CHECK (code ~ '^[a-z0-9_]+/[a-z0-9_]+$'),
    provider    text GENERATED ALWAYS AS (split_part(code, '/', 1)) STORED,
    dataset     text GENERATED ALWAYS AS (split_part(code, '/', 2)) STORED,
    created_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE data_sources IS 'One row per source, e.g. nse/corporate_governance';

CREATE TABLE IF NOT EXISTS source_runs (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id        integer NOT NULL REFERENCES data_sources (id),
    symbol           text NOT NULL,
    from_date        date,
    to_date          date,
    status           text NOT NULL DEFAULT 'running'
                     CHECK (status IN ('running', 'completed', 'partial', 'failed')),
    new_count        integer NOT NULL DEFAULT 0,
    updated_count    integer NOT NULL DEFAULT 0,
    unchanged_count  integer NOT NULL DEFAULT 0,
    failed_count     integer NOT NULL DEFAULT 0,
    errors           jsonb NOT NULL DEFAULT '[]',
    started_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz
);
COMMENT ON TABLE source_runs IS 'Log of every refresh of one source for one symbol';
CREATE INDEX IF NOT EXISTS source_runs_lookup
    ON source_runs (source_id, symbol, started_at DESC);

CREATE TABLE IF NOT EXISTS source_records (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id        integer NOT NULL REFERENCES data_sources (id),
    symbol           text NOT NULL,
    record_key       text NOT NULL,
    version          integer NOT NULL CHECK (version > 0),
    is_current       boolean NOT NULL,
    record_date      date,
    published_at     timestamptz,
    fingerprint      text NOT NULL,
    metadata         jsonb NOT NULL,
    summary          text NOT NULL,
    summary_status   text NOT NULL
                     CHECK (summary_status IN ('completed', 'needs_review', 'partial')),
    payload          jsonb NOT NULL,
    run_id           bigint REFERENCES source_runs (id),
    created_at       timestamptz NOT NULL DEFAULT now(),
    last_checked_at  timestamptz NOT NULL DEFAULT now(),
    expired_at       timestamptz,
    UNIQUE (source_id, symbol, record_key, version),
    CHECK (is_current = (expired_at IS NULL))
);
COMMENT ON TABLE source_records IS 'One row per version of a filing; old versions are kept with is_current = false';
COMMENT ON COLUMN source_records.record_key IS 'What the record is about, e.g. the quarter end date; a revised filing is a new version of the same key';
COMMENT ON COLUMN source_records.fingerprint IS 'Hash of the source metadata; unchanged means the LLM is not called again';
COMMENT ON COLUMN source_records.metadata IS 'The row as listed by the source, e.g. the NSE CSV row';
COMMENT ON COLUMN source_records.payload IS 'Full JSON output of the tool for this record';
COMMENT ON COLUMN source_records.summary_status IS 'needs_review: a summary check failed; partial: a file could not be read, retried on the next refresh';

-- The database itself guarantees a single current version per record.
CREATE UNIQUE INDEX IF NOT EXISTS source_records_one_current
    ON source_records (source_id, symbol, record_key) WHERE is_current;
CREATE INDEX IF NOT EXISTS source_records_latest
    ON source_records (source_id, symbol, record_date DESC) WHERE is_current;

CREATE OR REPLACE VIEW current_source_records AS
SELECT s.code AS source, r.symbol, r.record_key, r.record_date, r.version,
       r.published_at, r.summary_status, r.summary, r.metadata, r.payload,
       r.created_at, r.last_checked_at, r.id
FROM source_records r
JOIN data_sources s ON s.id = r.source_id
WHERE r.is_current;

-- Results of the research agents. One analysis run is one execution of the graph for one stock.

CREATE TABLE IF NOT EXISTS stock_symbols (
    id            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    symbol        text NOT NULL UNIQUE CHECK (symbol = upper(symbol) AND symbol <> ''),
    isin          text,
    company_name  text,
    created_at    timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE stock_symbols IS 'One row per stock that was analysed at least once';

CREATE TABLE IF NOT EXISTS analysis_runs (
    run_id         text PRIMARY KEY,
    batch_id       uuid NOT NULL,
    symbol_id      integer NOT NULL REFERENCES stock_symbols (id),
    analysis_date  date NOT NULL,
    status         text NOT NULL DEFAULT 'queued'
                   CHECK (status IN ('queued', 'running', 'completed', 'partial', 'failed')),
    errors         jsonb NOT NULL DEFAULT '[]',
    trace_id       text,
    trace_url      text,
    report_html    text,
    report_pdf     text,
    requested_at   timestamptz NOT NULL DEFAULT now(),
    started_at     timestamptz,
    finished_at    timestamptz,
    UNIQUE (run_id, symbol_id)
);
COMMENT ON COLUMN analysis_runs.batch_id IS 'Shared by all stocks of one API request; also the session in Langfuse';
COMMENT ON COLUMN analysis_runs.status IS 'partial: finished, but an agent failed or data is missing';
COMMENT ON COLUMN analysis_runs.trace_id IS 'Trace of this run in Langfuse';
CREATE INDEX IF NOT EXISTS analysis_runs_latest
    ON analysis_runs (symbol_id, requested_at DESC);
-- The same stock is never analysed twice at the same time.
CREATE UNIQUE INDEX IF NOT EXISTS analysis_runs_one_active
    ON analysis_runs (symbol_id) WHERE status IN ('queued', 'running');

CREATE TABLE IF NOT EXISTS agent_results (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id       text NOT NULL,
    symbol_id    integer NOT NULL REFERENCES stock_symbols (id),
    agent        text NOT NULL,
    status       text NOT NULL,
    output       jsonb NOT NULL,
    summary      jsonb,
    error        text,
    started_at   timestamptz NOT NULL,
    finished_at  timestamptz NOT NULL,
    UNIQUE (run_id, agent),
    FOREIGN KEY (run_id, symbol_id) REFERENCES analysis_runs (run_id, symbol_id)
);
COMMENT ON TABLE agent_results IS 'One row per agent and run, for all agents';
COMMENT ON COLUMN agent_results.output IS 'Complete output of the agent; "report" in it is the detailed report that the summary was made from';
CREATE INDEX IF NOT EXISTS agent_results_history
    ON agent_results (symbol_id, agent, finished_at DESC);

CREATE TABLE IF NOT EXISTS stock_scores (
    run_id                    text PRIMARY KEY,
    symbol_id                 integer NOT NULL REFERENCES stock_symbols (id),
    method                    text NOT NULL,
    total_score               double precision NOT NULL CHECK (total_score BETWEEN 0 AND 100),
    rating                    text NOT NULL,
    coverage_percent          double precision NOT NULL,
    rankable                  boolean NOT NULL,
    financial_quality         double precision NOT NULL,
    business_quality          double precision NOT NULL,
    growth_potential          double precision NOT NULL,
    valuation_attractiveness  double precision NOT NULL,
    management_governance     double precision NOT NULL,
    details                   jsonb NOT NULL,
    created_at                timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (run_id, symbol_id) REFERENCES analysis_runs (run_id, symbol_id)
);
COMMENT ON COLUMN stock_scores.method IS 'Only scores with the same method are comparable';
COMMENT ON COLUMN stock_scores.rankable IS 'false: too many criteria could not be assessed';
COMMENT ON COLUMN stock_scores.details IS 'Points, evidence and sources of every criterion';
CREATE INDEX IF NOT EXISTS stock_scores_ranking
    ON stock_scores (method, symbol_id, created_at DESC);

CREATE TABLE IF NOT EXISTS run_events (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id   text NOT NULL REFERENCES analysis_runs (run_id),
    at       timestamptz NOT NULL DEFAULT now(),
    agent    text NOT NULL,
    kind     text NOT NULL CHECK (kind IN ('start', 'step', 'ai', 'done', 'error')),
    message  text NOT NULL,
    detail   jsonb
);
-- Databases made before the column existed.
ALTER TABLE run_events ADD COLUMN IF NOT EXISTS detail jsonb;
COMMENT ON TABLE run_events IS 'What the agents of a run did, in order, for the live view';
COMMENT ON COLUMN run_events.detail IS 'Figures for the live view, such as tokens of an AI call or a web search';
CREATE INDEX IF NOT EXISTS run_events_of_run ON run_events (run_id, id);

-- The Screener export of each stock, uploaded by the user. A new upload replaces the old one.
CREATE TABLE IF NOT EXISTS screener_workbooks (
    isin text PRIMARY KEY,
    symbol text NOT NULL UNIQUE,
    company text NOT NULL,
    latest_year integer,
    content bytea NOT NULL,
    added_at timestamptz NOT NULL DEFAULT now()
);
