CREATE TABLE IF NOT EXISTS experiment_results (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    post_url text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
