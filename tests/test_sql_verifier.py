"""Tests for SQLGlotVerifier syntax, read-only, schema grounding, and parameter checks."""

from nl2sql.contracts.pipeline import SQLParameter
from nl2sql.pipeline.sql_verifier import SQLGlotVerifier
from tests.fixtures.sample_context import make_sample_catalog


def test_verifier_accepts_valid_postgres_cte_join_with_parameters() -> None:
    catalog = make_sample_catalog()
    verifier = SQLGlotVerifier()
    sql = """
    WITH regional_sales AS (
        SELECT g.region_name, SUM(s.net_sales_amount) AS total_revenue
        FROM public.fact_sales AS s
        JOIN public.dim_geography AS g ON s.region_id = g.region_id
        WHERE g.region_name = :region_name
        GROUP BY g.region_name
    )
    SELECT region_name, total_revenue
    FROM regional_sales
    ORDER BY total_revenue DESC
    """
    result = verifier.verify(
        sql,
        catalog,
        parameters=[SQLParameter(name="region_name", value="EMEA", data_type="text")],
    )
    assert result.is_valid is True
    assert result.is_read_only is True
    assert result.issues == []
    assert "public.fact_sales" in result.referenced_tables
    assert "public.dim_geography" in result.referenced_tables


def test_verifier_rejects_non_read_only_and_multi_statement_sql() -> None:
    catalog = make_sample_catalog()
    verifier = SQLGlotVerifier()

    drop_res = verifier.verify("DROP TABLE public.fact_sales", catalog)
    assert drop_res.is_valid is False
    assert drop_res.is_read_only is False
    assert any(i.code == "NON_READ_ONLY" for i in drop_res.issues)

    multi_res = verifier.verify(
        "SELECT region_name FROM public.dim_geography; DELETE FROM public.fact_sales",
        catalog,
    )
    assert multi_res.is_valid is False
    assert any(i.code == "MULTI_STATEMENT" for i in multi_res.issues)


def test_verifier_rejects_hallucinated_table_column_and_unbound_param() -> None:
    catalog = make_sample_catalog()
    verifier = SQLGlotVerifier()

    bad_table = verifier.verify("SELECT id FROM public.fake_table", catalog)
    assert bad_table.is_valid is False
    assert any(i.code == "UNKNOWN_TABLE" for i in bad_table.issues)

    bad_col = verifier.verify(
        "SELECT g.fake_col FROM public.dim_geography g WHERE g.region_name = :region",
        catalog,
        parameters=[],
    )
    assert bad_col.is_valid is False
    codes = {i.code for i in bad_col.issues}
    assert "UNKNOWN_COLUMN" in codes
    assert "MISSING_PARAMETER_BINDING" in codes


def test_verifier_rejects_ambiguous_unqualified_column_on_multi_table_join() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    banking_catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    ambiguous_sql = (
        "SELECT c.name, l.loan_amount "
        "FROM public.loans l "
        "JOIN public.customers c ON l.customer_id = c.customer_id "
        "JOIN public.branches b ON l.branch_id = b.branch_id "
        "WHERE city = :city"
    )
    res = verifier.verify(
        ambiguous_sql,
        banking_catalog,
        parameters=[SQLParameter(name="city", value="Pune", data_type="text")],
    )
    assert res.is_valid is False
    assert any(i.code == "AMBIGUOUS_COLUMN" for i in res.issues)

    qualified_sql = ambiguous_sql.replace("WHERE city = :city", "WHERE b.city = :city")
    res_ok = verifier.verify(
        qualified_sql,
        banking_catalog,
        parameters=[SQLParameter(name="city", value="Pune", data_type="text")],
    )
    assert res_ok.is_valid is True


def test_verifier_enforces_parameterization_subqueries_and_select_into() -> None:
    catalog = make_sample_catalog()
    verifier = SQLGlotVerifier()

    # Subquery alias should be accepted cleanly.
    subquery_sql = (
        "SELECT sub.region_name, sub.rev FROM ("
        "SELECT g.region_name, SUM(s.net_sales_amount) AS rev "
        "FROM public.fact_sales s "
        "JOIN public.dim_geography g ON s.region_id = g.region_id "
        "GROUP BY g.region_name"
        ") AS sub"
    )
    assert verifier.verify(subquery_sql, catalog).is_valid is True

    # SELECT INTO must be blocked as NON_READ_ONLY.
    into_res = verifier.verify("SELECT * INTO public.backup_sales FROM public.fact_sales", catalog)
    assert into_res.is_valid is False
    assert any(i.code == "NON_READ_ONLY" for i in into_res.issues)

    # Inline string filter literal + unused parameter + duplicate parameter names must fail.
    lit_res = verifier.verify(
        "SELECT region_name FROM public.dim_geography WHERE region_name = 'EMEA'",
        catalog,
        parameters=[
            SQLParameter(name="region_name", value="EMEA", data_type="text"),
            SQLParameter(name="region_name", value="APAC", data_type="text"),
        ],
    )
    codes = {i.code for i in lit_res.issues}
    assert lit_res.is_valid is False
    assert "UNPARAMETERIZED_LITERAL" in codes
    assert "UNUSED_PARAMETER_BINDING" in codes
    assert "DUPLICATE_PARAMETER_NAME" in codes

    # UNKNOWN_COLUMN cross-table hint when column exists on another joined table.
    hint_res = verifier.verify(
        "SELECT g.net_sales_amount FROM public.fact_sales s JOIN public.dim_geography g ON s.region_id = g.region_id",
        catalog,
    )
    assert hint_res.is_valid is False
    assert any("public.fact_sales" in i.message for i in hint_res.issues)


def test_verifier_supports_all_configured_dialects_and_rejects_unsupported() -> None:
    from nl2sql.contracts.upstream import Dialect

    verifier = SQLGlotVerifier()
    base_catalog = make_sample_catalog()

    for dialect, sql in (
        (Dialect.POSTGRESQL, "SELECT region_name FROM public.dim_geography LIMIT 5"),
        (Dialect.REDSHIFT, "SELECT region_name FROM public.dim_geography LIMIT 5"),
        (Dialect.TSQL, "SELECT TOP 5 region_name FROM public.dim_geography"),
        (Dialect.DATABRICKS, "SELECT region_name FROM public.dim_geography LIMIT 5"),
    ):
        cat = base_catalog.model_copy(update={"dialect": dialect})
        res = verifier.verify(sql, cat)
        assert res.is_valid is True, f"Dialect {dialect} failed: {res.issues}"

    bad_cat = base_catalog.model_copy(update={"dialect": "oracle"})  # type: ignore[arg-type]
    bad_res = verifier.verify("SELECT region_name FROM public.dim_geography", bad_cat)
    assert bad_res.is_valid is False
    assert any(i.code == "UNSUPPORTED_DIALECT" for i in bad_res.issues)


def test_verifier_rejects_tautological_join_and_invalid_typed_parameter_values() -> None:
    verifier = SQLGlotVerifier()
    catalog = make_sample_catalog()

    taut_res = verifier.verify(
        "SELECT s.net_sales_amount FROM public.fact_sales s JOIN public.dim_geography g ON g.region_id = g.region_id",
        catalog,
    )
    assert taut_res.is_valid is False
    assert any(i.code == "TAUTOLOGICAL_JOIN" for i in taut_res.issues)

    bad_param_res = verifier.verify(
        "SELECT s.net_sales_amount FROM public.fact_sales s WHERE s.order_date > :start_date",
        catalog,
        parameters=[SQLParameter(name="start_date", value="not-a-date", data_type="date")],
    )
    assert bad_param_res.is_valid is False
    assert any(i.code == "INVALID_PARAMETER_VALUE" for i in bad_param_res.issues)


def test_verifier_warns_when_child_join_can_multiply_parent_aggregate() -> None:
    from tests.fixtures.banking_context import make_banking_catalog
    from nl2sql.contracts.pipeline import ValidationSeverity

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    sql = """
    SELECT c.customer_id, SUM(l.loan_amount) AS total_loan_amount
    FROM public.customers c
    JOIN public.loans l ON l.customer_id = c.customer_id
    JOIN public.loan_payments lp ON lp.loan_id = l.loan_id
    GROUP BY c.customer_id
    """

    result = verifier.verify(sql, catalog)

    warnings = [
        issue for issue in result.issues
        if issue.code == "JOIN_AGGREGATION_FANOUT"
    ]
    assert result.is_valid is True
    assert len(warnings) == 1
    assert warnings[0].severity == ValidationSeverity.WARNING
    assert warnings[0].details["parent_table"] == "public.loans"
    assert "public.loan_payments" in warnings[0].details["child_tables"]
    assert "SUM(l.loan_amount)" in warnings[0].details["aggregate"]


def test_verifier_warns_for_unqualified_parent_aggregate_column() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    sql = """
    SELECT c.customer_id, SUM(loan_amount) AS total_loan_amount
    FROM public.customers c
    JOIN public.loans l ON l.customer_id = c.customer_id
    JOIN public.loan_payments lp ON lp.loan_id = l.loan_id
    GROUP BY c.customer_id
    """

    result = verifier.verify(sql, catalog)

    warnings = [
        issue for issue in result.issues
        if issue.code == "JOIN_AGGREGATION_FANOUT"
    ]
    assert result.is_valid is True
    assert len(warnings) == 1
    assert warnings[0].details["parent_table"] == "public.loans"
    assert "public.loan_payments" in warnings[0].details["child_tables"]


def test_verifier_does_not_warn_for_child_side_payment_aggregate() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    sql = """
    SELECT l.loan_id, SUM(lp.amount_paid) AS total_paid
    FROM public.loans l
    JOIN public.loan_payments lp ON lp.loan_id = l.loan_id
    GROUP BY l.loan_id
    """

    result = verifier.verify(sql, catalog)

    assert result.is_valid is True
    assert not any(
        issue.code == "JOIN_AGGREGATION_FANOUT"
        for issue in result.issues
    )


def test_verifier_does_not_warn_for_parent_aggregate_without_child_join() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    sql = """
    SELECT c.customer_id, SUM(l.loan_amount) AS total_loan_amount
    FROM public.customers c
    JOIN public.loans l ON l.customer_id = c.customer_id
    GROUP BY c.customer_id
    """

    result = verifier.verify(sql, catalog)

    assert result.is_valid is True
    assert not any(
        issue.code == "JOIN_AGGREGATION_FANOUT"
        for issue in result.issues
    )

def test_verifier_does_not_warn_for_min_or_max_parent_aggregates() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    for aggregate in ("MIN", "MAX"):
        sql = f"""
        SELECT c.customer_id, {aggregate}(l.loan_amount) AS loan_amount
        FROM public.customers c
        JOIN public.loans l ON l.customer_id = c.customer_id
        JOIN public.loan_payments lp ON lp.loan_id = l.loan_id
        GROUP BY c.customer_id
        """

        result = verifier.verify(sql, catalog)

        assert result.is_valid is True
        assert not any(
            issue.code == "JOIN_AGGREGATION_FANOUT"
            for issue in result.issues
        ), f"{aggregate} should not trigger a fanout warning."

def test_verifier_warns_for_sibling_branch_aggregation_fanout() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    sql = """
    SELECT
        b.branch_id,
        SUM(l.loan_amount) AS total_loans,
        AVG(e.salary) AS average_salary,
        SUM(t.amount) AS transaction_volume
    FROM public.branches b
    LEFT JOIN public.employees e ON e.branch_id = b.branch_id
    LEFT JOIN public.loans l ON l.branch_id = b.branch_id
    LEFT JOIN public.accounts a ON a.branch_id = b.branch_id
    LEFT JOIN public.transactions t ON t.account_id = a.account_id
    GROUP BY b.branch_id
    """

    result = verifier.verify(sql, catalog)

    warnings = [
        issue for issue in result.issues
        if issue.code == "JOIN_AGGREGATION_FANOUT"
    ]

    assert result.is_valid is True
    assert warnings, "Sibling one-to-many joins should trigger fanout warnings."

def test_verifier_detects_fanout_across_multiple_fk_paths() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    sql = """
    SELECT
        c.customer_id,
        SUM(a.balance) AS total_balance,
        SUM(ct.amount) AS total_card_spend
    FROM public.customers c
    JOIN public.accounts a ON a.customer_id = c.customer_id
    JOIN public.cards cd ON cd.account_id = a.account_id
    JOIN public.card_transactions ct ON ct.card_id = cd.card_id
    GROUP BY c.customer_id
    """

    result = verifier.verify(sql, catalog)

    warnings = [
        issue for issue in result.issues
        if issue.code == "JOIN_AGGREGATION_FANOUT"
    ]

    assert result.is_valid is True
    assert warnings, "Multiple FK paths should expose aggregation fanout."

def test_verifier_ignores_unrelated_join_equality_for_fanout() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    sql = """
    SELECT
        a.account_type,
        SUM(a.balance) AS total_balance
    FROM public.accounts a
    JOIN public.branches b
        ON a.branch_id = b.branch_id
       AND a.account_type = b.branch_name
    GROUP BY a.account_type
    """

    result = verifier.verify(sql, catalog)

    fanout_warnings = [
        issue for issue in result.issues
        if issue.code == "JOIN_AGGREGATION_FANOUT"
    ]

    assert not fanout_warnings, (
        "An unrelated equality predicate must not create a false FK relationship."
    )

def test_verifier_handles_multiple_fk_paths_without_false_relationships() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    sql = """
    SELECT
        c.customer_id,
        SUM(a.balance) AS total_balance,
        SUM(cd.credit_limit) AS total_credit_limit
    FROM public.customers c
    JOIN public.accounts a
        ON a.customer_id = c.customer_id
    JOIN public.cards cd
        ON cd.customer_id = c.customer_id
       AND cd.account_id = a.account_id
    GROUP BY c.customer_id
    """

    result = verifier.verify(sql, catalog)

    fanout_warnings = [
        issue for issue in result.issues
        if issue.code == "JOIN_AGGREGATION_FANOUT"
    ]

    assert result.is_valid is True
    assert fanout_warnings, (
        "The detector should recognize the competing account/card branches."
    )


def test_verifier_rejects_unprojected_column_on_subquery_and_cte() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    bad_subquery_sql = (
        "WITH branch_metrics AS ("
        "SELECT b.branch_name, SUM(a.balance) AS total_account_balance "
        "FROM public.branches b "
        "LEFT JOIN (SELECT branch_id, account_id FROM public.accounts) a "
        "ON b.branch_id = a.branch_id "
        "GROUP BY b.branch_name"
        ") SELECT branch_name, total_account_balance FROM branch_metrics"
    )
    res_sub = verifier.verify(bad_subquery_sql, catalog)
    assert res_sub.is_valid is False
    assert any(
        i.code == "UNKNOWN_COLUMN" and "balance" in i.message
        for i in res_sub.issues
    )

    bad_cte_sql = (
        "WITH acct_summary AS ("
        "SELECT branch_id, COUNT(DISTINCT account_id) AS account_count "
        "FROM public.accounts GROUP BY branch_id"
        ") SELECT b.branch_name, a.balance "
        "FROM public.branches b "
        "LEFT JOIN acct_summary a ON b.branch_id = a.branch_id"
    )
    res_cte = verifier.verify(bad_cte_sql, catalog)
    assert res_cte.is_valid is False
    assert any(
        i.code == "UNKNOWN_COLUMN" and "balance" in i.message
        for i in res_cte.issues
    )
