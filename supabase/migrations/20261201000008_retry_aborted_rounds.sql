-- An aborted round placed no orders and changed no ledger, so it is not the
-- session's official round. Keep every aborted attempt for audit, but allow a new
-- attempt for the same session while the pre-open decision window is still open.
-- At most one non-aborted round per (experiment, session) remains guaranteed.
alter table experiment_rounds drop constraint if exists experiment_rounds_experiment_id_session_date_key;
create unique index if not exists experiment_rounds_one_live_per_session
  on experiment_rounds(experiment_id, session_date) where status <> 'aborted';
create index if not exists experiment_rounds_session_lookup
  on experiment_rounds(experiment_id, session_date, id);
