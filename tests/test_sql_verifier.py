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


def test_verifier_flags_join_fanout_and_accepts_cte_solution() -> None:
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    verifier = SQLGlotVerifier()

    fanout_sql = (
        "SELECT c.customer_id, c.name, SUM(l.loan_amount) AS loan_amount, "
        "SUM(lp.amount_paid) AS total_amount_paid "
        "FROM public.customers c "
        "JOIN public.loans l ON l.customer_id = c.customer_id "
        "LEFT JOIN public.loan_payments lp ON lp.loan_id = l.loan_id "
        "GROUP BY c.customer_id, c.name"
    )
    bad_res = verifier.verify(fanout_sql, catalog)
    assert bad_res.is_valid is False
    assert any(i.code == "JOIN_FANOUT_RISK" for i in bad_res.issues)

    cte_sql = (
        "WITH loan_totals AS ("
        "  SELECT l.customer_id, SUM(l.loan_amount) AS loan_amount "
        "  FROM public.loans l GROUP BY l.customer_id"
        "), payment_totals AS ("
        "  SELECT l.customer_id, SUM(lp.amount_paid) AS total_amount_paid "
        "  FROM public.loans l "
        "  LEFT JOIN public.loan_payments lp ON lp.loan_id = l.loan_id "
        "  GROUP BY l.customer_id"
        ") "
        "SELECT c.customer_id, c.name, lt.loan_amount, pt.total_amount_paid "
        "FROM public.customers c "
        "JOIN loan_totals lt ON lt.customer_id = c.customer_id "
        "LEFT JOIN payment_totals pt ON pt.customer_id = c.customer_id"
    )
    good_res = verifier.verify(cte_sql, catalog)
    assert good_res.is_valid is True, good_res.issues
