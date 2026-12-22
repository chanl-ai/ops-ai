-- Run by stg_deploy.sh through the superuser proxy once the machine was replaced:
--   psql -v ON_ERROR_STOP=1 -v replaced=<epoch seconds taken just before the replacement> -f forget_replaced_instances.sql
--
-- documents-service reports an instance that stopped without removing its heartbeat row as a stopped server for an
-- hour (ops_store.background FAILURE_SHOWN_S), so that a peer's dead loop is not hidden behind a live one. Staging
-- runs one machine (fly deploy --ha=false), and replacing or suspending it does not run the clean stop that removes
-- the row, so the instance just replaced read as a stopped server and failed the health step for up to an hour.
-- Rows of instances that started before the replacement belong to processes that are gone. A live process that loses
-- its row (a prototype app that shares this database) writes it again on its next beat.
SELECT to_regclass('documents_heartbeats') IS NOT NULL AS present \gset
\if :present
DELETE FROM documents_heartbeats WHERE started_at < :replaced;
\endif
