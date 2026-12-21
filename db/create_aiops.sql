-- Connect to the maintenance database using the authorized migration role.
\set ON_ERROR_STOP on
SELECT current_database()='postgres' AS maintenance \gset
\if :maintenance
SELECT 'CREATE DATABASE aiops_rag TEMPLATE template0 ENCODING ''UTF8'''
 WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='aiops_rag') \gexec
\else
\echo 'Connect to postgres first'
\quit
\endif
