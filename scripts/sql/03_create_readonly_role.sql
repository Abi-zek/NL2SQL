-- Least-privilege read-only role template for bankcorp (DO NOT hardcode passwords).
-- Execute with: psql -h localhost -U postgres -d bankcorp -v reader_password='<FROM_ENV>' -f 03_create_readonly_role.sql

CREATE ROLE nl2sql_reader
    WITH LOGIN PASSWORD :'reader_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;

GRANT CONNECT ON DATABASE bankcorp TO nl2sql_reader;
GRANT USAGE ON SCHEMA public TO nl2sql_reader;

GRANT SELECT ON TABLE
    public.accounts,
    public.branches,
    public.card_transactions,
    public.cards,
    public.customers,
    public.employees,
    public.loan_payments,
    public.loans,
    public.support_tickets,
    public.transactions
TO nl2sql_reader;
