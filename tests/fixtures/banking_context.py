"""Upstream-contract test fixtures reflecting the 10 banking tables in `data/tables/*.csv`.

Note: Person 1 owns metadata extraction, PostgreSQL loading, NLU, Knowledge Graph,
and schema linking. This module simulates Person 1's agreed Pydantic contract payloads
for Person 2's retrieval, prompt, SQL verification, and evaluation tests.
"""

from __future__ import annotations

from nl2sql.contracts.pipeline import FewShotExample, NL2SQLRequest, PipelineStatus
from nl2sql.contracts.upstream import (
    BusinessMetricDefinition,
    ColumnMetadata,
    Dialect,
    ExtractedEntity,
    ForeignKeyRelation,
    IntentType,
    JoinPath,
    KnowledgeGraphContext,
    LinkedCandidate,
    MetadataCatalog,
    SchemaLinkingResult,
    TableMetadata,
)
from nl2sql.evaluation.metrics import BenchmarkCase


def make_banking_catalog(metadata_version: str = "banking-v1.0") -> MetadataCatalog:
    """Return MetadataCatalog matching the 10 banking CSV headers in `data/tables/`."""
    return MetadataCatalog(
        connection_id="conn-pg-banking",
        database_name="banking_analytics",
        dialect=Dialect.POSTGRESQL,
        engine_version="16.2",
        metadata_version=metadata_version,
        tables=[
            TableMetadata(
                schema_name="public",
                table_name="customers",
                description="Bank customer profiles, demographics, income, and credit scores.",
                synonyms=["clients", "borrowers", "account holders"],
                columns=[
                    ColumnMetadata(name="customer_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="name", data_type="text", description="Customer full name."),
                    ColumnMetadata(name="gender", data_type="text", sample_values=["Male", "Female"]),
                    ColumnMetadata(name="date_of_birth", data_type="date"),
                    ColumnMetadata(name="city", data_type="text", sample_values=["Ahmedabad", "Lucknow"]),
                    ColumnMetadata(name="state", data_type="text", sample_values=["Gujarat", "Uttar Pradesh"]),
                    ColumnMetadata(name="phone", data_type="text"),
                    ColumnMetadata(name="email", data_type="text"),
                    ColumnMetadata(name="occupation", data_type="text", sample_values=["Retired", "Salaried - Government"]),
                    ColumnMetadata(name="annual_income", data_type="numeric(14,2)"),
                    ColumnMetadata(name="join_date", data_type="date"),
                    ColumnMetadata(name="credit_score", data_type="integer"),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="branches",
                description="Bank branch locations and IFSC codes.",
                columns=[
                    ColumnMetadata(name="branch_id", data_type="integer", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="branch_name", data_type="text", sample_values=["Pune Branch 1", "Bhopal Branch 2"]),
                    ColumnMetadata(name="city", data_type="text", sample_values=["Pune", "Bhopal"]),
                    ColumnMetadata(name="state", data_type="text", sample_values=["Maharashtra", "Madhya Pradesh"]),
                    ColumnMetadata(name="opened_date", data_type="date"),
                    ColumnMetadata(name="ifsc_code", data_type="text"),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="employees",
                description="Bank staff assigned to branches with roles and salaries.",
                columns=[
                    ColumnMetadata(name="employee_id", data_type="integer", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="name", data_type="text"),
                    ColumnMetadata(name="branch_id", data_type="integer", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="role", data_type="text", sample_values=["Customer Service", "Relationship Manager"]),
                    ColumnMetadata(name="hire_date", data_type="date"),
                    ColumnMetadata(name="salary", data_type="numeric(12,2)"),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="accounts",
                description="Customer bank accounts with balances and status.",
                columns=[
                    ColumnMetadata(name="account_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="customer_id", data_type="bigint", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="branch_id", data_type="integer", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="account_type", data_type="text", sample_values=["Current", "Savings"]),
                    ColumnMetadata(name="balance", data_type="numeric(14,2)"),
                    ColumnMetadata(name="open_date", data_type="date"),
                    ColumnMetadata(name="status", data_type="text", sample_values=["Active", "Closed"]),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="transactions",
                description="Account-level banking deposits and withdrawals across channels.",
                synonyms=["account transactions", "ledger transactions"],
                columns=[
                    ColumnMetadata(name="transaction_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="account_id", data_type="bigint", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="txn_date", data_type="date"),
                    ColumnMetadata(name="txn_type", data_type="text", sample_values=["Deposit", "Withdrawal"]),
                    ColumnMetadata(name="amount", data_type="numeric(14,2)"),
                    ColumnMetadata(name="channel", data_type="text", sample_values=["Online Banking", "Mobile App"]),
                    ColumnMetadata(name="merchant_category", data_type="text", sample_values=["Salary Credit", "ATM Withdrawal"]),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="cards",
                description="Credit and debit cards issued to customers and accounts.",
                columns=[
                    ColumnMetadata(name="card_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="customer_id", data_type="bigint", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="account_id", data_type="bigint", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="card_type", data_type="text", sample_values=["Credit - Gold", "Credit - Classic"]),
                    ColumnMetadata(name="issue_date", data_type="date"),
                    ColumnMetadata(name="expiry_date", data_type="date"),
                    ColumnMetadata(name="credit_limit", data_type="numeric(14,2)"),
                    ColumnMetadata(name="status", data_type="text", sample_values=["Active", "Blocked"]),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="card_transactions",
                description="Card payment transactions with merchant category and fraud indicator.",
                synonyms=["card spend", "card swipes"],
                columns=[
                    ColumnMetadata(name="card_txn_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="card_id", data_type="bigint", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="txn_date", data_type="date"),
                    ColumnMetadata(name="merchant_category", data_type="text", sample_values=["Education", "Travel"]),
                    ColumnMetadata(name="amount", data_type="numeric(14,2)"),
                    ColumnMetadata(name="is_fraud", data_type="integer", description="1 if flagged as fraudulent, 0 otherwise.", sample_values=[0, 1]),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="loans",
                description="Customer loans issued at branches with amount, interest rate, and term.",
                columns=[
                    ColumnMetadata(name="loan_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="customer_id", data_type="bigint", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="branch_id", data_type="integer", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="loan_type", data_type="text", sample_values=["Auto Loan", "Education Loan"]),
                    ColumnMetadata(name="loan_amount", data_type="numeric(14,2)"),
                    ColumnMetadata(name="interest_rate", data_type="numeric(5,2)"),
                    ColumnMetadata(name="term_months", data_type="integer"),
                    ColumnMetadata(name="start_date", data_type="date"),
                    ColumnMetadata(name="status", data_type="text", sample_values=["Active", "Closed"]),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="loan_payments",
                description="Loan installment repayments split into principal, interest, and late payment flags.",
                columns=[
                    ColumnMetadata(name="payment_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="loan_id", data_type="bigint", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="payment_date", data_type="date"),
                    ColumnMetadata(name="amount_paid", data_type="numeric(14,2)"),
                    ColumnMetadata(name="principal_component", data_type="numeric(14,2)"),
                    ColumnMetadata(name="interest_component", data_type="numeric(14,2)"),
                    ColumnMetadata(name="late_payment_flag", data_type="integer", description="1 if payment was late, 0 otherwise.", sample_values=[0, 1]),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="support_tickets",
                description="Customer support tickets, resolution dates, status, and satisfaction score.",
                columns=[
                    ColumnMetadata(name="ticket_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="customer_id", data_type="bigint", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="issue_type", data_type="text", sample_values=["App Login Issue"]),
                    ColumnMetadata(name="date_opened", data_type="date"),
                    ColumnMetadata(name="date_resolved", data_type="date"),
                    ColumnMetadata(name="status", data_type="text", sample_values=["Resolved", "Open"]),
                    ColumnMetadata(name="satisfaction_score", data_type="integer", sample_values=[1, 5]),
                ],
            ),
        ],
        foreign_keys=[
            ForeignKeyRelation(from_table="employees", from_column="branch_id", to_table="branches", to_column="branch_id"),
            ForeignKeyRelation(from_table="accounts", from_column="customer_id", to_table="customers", to_column="customer_id"),
            ForeignKeyRelation(from_table="accounts", from_column="branch_id", to_table="branches", to_column="branch_id"),
            ForeignKeyRelation(from_table="transactions", from_column="account_id", to_table="accounts", to_column="account_id"),
            ForeignKeyRelation(from_table="cards", from_column="customer_id", to_table="customers", to_column="customer_id"),
            ForeignKeyRelation(from_table="cards", from_column="account_id", to_table="accounts", to_column="account_id"),
            ForeignKeyRelation(from_table="card_transactions", from_column="card_id", to_table="cards", to_column="card_id"),
            ForeignKeyRelation(from_table="loans", from_column="customer_id", to_table="customers", to_column="customer_id"),
            ForeignKeyRelation(from_table="loans", from_column="branch_id", to_table="branches", to_column="branch_id"),
            ForeignKeyRelation(from_table="loan_payments", from_column="loan_id", to_table="loans", to_column="loan_id"),
            ForeignKeyRelation(from_table="support_tickets", from_column="customer_id", to_table="customers", to_column="customer_id"),
        ],
    )


def make_banking_few_shots() -> list[FewShotExample]:
    """Parameterized PostgreSQL few-shot examples for the banking schema."""
    return [
        FewShotExample(
            example_id="bank-ex-1",
            question="Total balance of active accounts by account type",
            sql=(
                "SELECT a.account_type, SUM(a.balance) AS total_balance "
                "FROM public.accounts AS a "
                "WHERE a.status = :account_status "
                "GROUP BY a.account_type"
            ),
            dialect=Dialect.POSTGRESQL,
            tables_used=["public.accounts"],
        ),
        FewShotExample(
            example_id="bank-ex-2",
            question="Total loan amount per branch state",
            sql=(
                "SELECT b.state, SUM(l.loan_amount) AS total_loan_amount "
                "FROM public.loans AS l "
                "JOIN public.branches AS b ON l.branch_id = b.branch_id "
                "GROUP BY b.state"
            ),
            dialect=Dialect.POSTGRESQL,
            tables_used=["public.loans", "public.branches"],
        ),
    ]


def make_banking_eval_suite() -> list[BenchmarkCase]:
    """Return a 10-case evaluation suite spanning SQL generation and ambiguity detection."""
    catalog = make_banking_catalog()
    few_shots = make_banking_few_shots()

    return [
        BenchmarkCase(
            case_id="bank-01-active-balance-by-type",
            request=NL2SQLRequest(
                question="Show total balance and account count for Active accounts grouped by account type.",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.AGGREGATION,
                    entities=[
                        ExtractedEntity(text="balance", entity_type="metric", normalized_value="balance"),
                        ExtractedEntity(text="Active", entity_type="filter_value", normalized_value="Active"),
                        ExtractedEntity(text="account type", entity_type="dimension", normalized_value="account_type"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="balance", object_type="column", table_name="accounts", column_name="balance", confidence=0.96),
                        LinkedCandidate(entity_text="account type", object_type="column", table_name="accounts", column_name="account_type", confidence=0.95),
                    ],
                    overall_confidence=0.95,
                ),
            ),
            expected_status=PipelineStatus.SQL_READY,
            expected_tables=["public.accounts"],
        ),
        BenchmarkCase(
            case_id="bank-02-top-customers-by-balance",
            request=NL2SQLRequest(
                question="List the top 5 customers by total account balance.",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.RANKING,
                    entities=[
                        ExtractedEntity(text="customers", entity_type="table", normalized_value="customers"),
                        ExtractedEntity(text="balance", entity_type="metric", normalized_value="balance"),
                        ExtractedEntity(text="5", entity_type="limit", normalized_value="5"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="customers", object_type="table", table_name="customers", confidence=0.95),
                        LinkedCandidate(entity_text="balance", object_type="column", table_name="accounts", column_name="balance", confidence=0.94),
                    ],
                    kg_context=KnowledgeGraphContext(
                        verified_join_paths=[
                            JoinPath(
                                from_table="public.customers",
                                to_table="public.accounts",
                                join_conditions=["public.customers.customer_id = public.accounts.customer_id"],
                            )
                        ]
                    ),
                    overall_confidence=0.94,
                ),
            ),
            expected_status=PipelineStatus.SQL_READY,
            expected_tables=["public.customers", "public.accounts"],
        ),
        BenchmarkCase(
            case_id="bank-03-active-loans-by-branch-state",
            request=NL2SQLRequest(
                question="Show total loan amount and loan count for Active loans by branch state.",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.GROUPING,
                    entities=[
                        ExtractedEntity(text="loan amount", entity_type="metric", normalized_value="loan_amount"),
                        ExtractedEntity(text="Active", entity_type="filter_value", normalized_value="Active"),
                        ExtractedEntity(text="branch state", entity_type="dimension", normalized_value="state"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="loan amount", object_type="column", table_name="loans", column_name="loan_amount", confidence=0.95),
                        LinkedCandidate(entity_text="branch state", object_type="column", table_name="branches", column_name="state", confidence=0.92),
                    ],
                    kg_context=KnowledgeGraphContext(
                        verified_join_paths=[
                            JoinPath(
                                from_table="public.loans",
                                to_table="public.branches",
                                join_conditions=["public.loans.branch_id = public.branches.branch_id"],
                            )
                        ]
                    ),
                    overall_confidence=0.93,
                ),
            ),
            expected_status=PipelineStatus.SQL_READY,
            expected_tables=["public.loans", "public.branches"],
        ),
        BenchmarkCase(
            case_id="bank-04-card-fraud-by-category",
            request=NL2SQLRequest(
                question="Find total fraudulent card transaction amount grouped by merchant category.",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.AGGREGATION,
                    entities=[
                        ExtractedEntity(text="fraudulent", entity_type="filter_value", normalized_value="is_fraud = 1"),
                        ExtractedEntity(text="amount", entity_type="metric", normalized_value="amount"),
                        ExtractedEntity(text="merchant category", entity_type="dimension", normalized_value="merchant_category"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="card transaction", object_type="table", table_name="card_transactions", confidence=0.96),
                        LinkedCandidate(entity_text="fraudulent", object_type="column", table_name="card_transactions", column_name="is_fraud", confidence=0.95),
                    ],
                    kg_context=KnowledgeGraphContext(
                        glossary_terms={"fraudulent": "card_transactions.is_fraud = 1"}
                    ),
                    overall_confidence=0.95,
                ),
            ),
            expected_status=PipelineStatus.SQL_READY,
            expected_tables=["public.card_transactions"],
        ),
        BenchmarkCase(
            case_id="bank-05-late-payments-by-loan-type",
            request=NL2SQLRequest(
                question="Count late loan payments by loan type.",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.GROUPING,
                    entities=[
                        ExtractedEntity(text="late", entity_type="filter_value", normalized_value="late_payment_flag = 1"),
                        ExtractedEntity(text="loan type", entity_type="dimension", normalized_value="loan_type"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="loan payments", object_type="table", table_name="loan_payments", confidence=0.95),
                        LinkedCandidate(entity_text="loan type", object_type="column", table_name="loans", column_name="loan_type", confidence=0.94),
                    ],
                    kg_context=KnowledgeGraphContext(
                        glossary_terms={"late loan payment": "loan_payments.late_payment_flag = 1"},
                        verified_join_paths=[
                            JoinPath(
                                from_table="public.loan_payments",
                                to_table="public.loans",
                                join_conditions=["public.loan_payments.loan_id = public.loans.loan_id"],
                            )
                        ],
                    ),
                    overall_confidence=0.94,
                ),
            ),
            expected_status=PipelineStatus.SQL_READY,
            expected_tables=["public.loan_payments", "public.loans"],
        ),
        BenchmarkCase(
            case_id="bank-06-support-csat-resolved",
            request=NL2SQLRequest(
                question="What is the average satisfaction score for Resolved support tickets by issue type?",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.AGGREGATION,
                    entities=[
                        ExtractedEntity(text="satisfaction score", entity_type="metric", normalized_value="satisfaction_score"),
                        ExtractedEntity(text="Resolved", entity_type="filter_value", normalized_value="Resolved"),
                        ExtractedEntity(text="issue type", entity_type="dimension", normalized_value="issue_type"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="support tickets", object_type="table", table_name="support_tickets", confidence=0.97),
                        LinkedCandidate(entity_text="satisfaction score", object_type="column", table_name="support_tickets", column_name="satisfaction_score", confidence=0.96),
                    ],
                    overall_confidence=0.96,
                ),
            ),
            expected_status=PipelineStatus.SQL_READY,
            expected_tables=["public.support_tickets"],
        ),
        BenchmarkCase(
            case_id="bank-07-monthly-deposit-trend",
            request=NL2SQLRequest(
                question="Show monthly total Deposit amount from account transactions ordered by month.",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.TREND,
                    entities=[
                        ExtractedEntity(text="monthly", entity_type="time_range", normalized_value="txn_date"),
                        ExtractedEntity(text="Deposit", entity_type="filter_value", normalized_value="Deposit"),
                        ExtractedEntity(text="amount", entity_type="metric", normalized_value="amount"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="account transactions", object_type="table", table_name="transactions", confidence=0.96),
                        LinkedCandidate(entity_text="Deposit", object_type="column", table_name="transactions", column_name="txn_type", confidence=0.93),
                    ],
                    overall_confidence=0.94,
                ),
            ),
            expected_status=PipelineStatus.SQL_READY,
            expected_tables=["public.transactions"],
        ),
        BenchmarkCase(
            case_id="bank-08-employee-salary-by-branch-city",
            request=NL2SQLRequest(
                question="Show average employee salary and headcount for each branch city.",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.GROUPING,
                    entities=[
                        ExtractedEntity(text="employee salary", entity_type="metric", normalized_value="salary"),
                        ExtractedEntity(text="branch city", entity_type="dimension", normalized_value="city"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="employee salary", object_type="column", table_name="employees", column_name="salary", confidence=0.95),
                        LinkedCandidate(entity_text="branch city", object_type="column", table_name="branches", column_name="city", confidence=0.93),
                    ],
                    kg_context=KnowledgeGraphContext(
                        verified_join_paths=[
                            JoinPath(
                                from_table="public.employees",
                                to_table="public.branches",
                                join_conditions=["public.employees.branch_id = public.branches.branch_id"],
                            )
                        ]
                    ),
                    overall_confidence=0.94,
                ),
            ),
            expected_status=PipelineStatus.SQL_READY,
            expected_tables=["public.employees", "public.branches"],
        ),
        BenchmarkCase(
            case_id="bank-09-ambiguous-transactions-table",
            request=NL2SQLRequest(
                question="Show total transaction amount by merchant category.",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.AGGREGATION,
                    entities=[
                        ExtractedEntity(text="transactions", entity_type="table", normalized_value="transactions"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="transactions", object_type="table", table_name="transactions", confidence=0.84),
                        LinkedCandidate(entity_text="transactions", object_type="table", table_name="card_transactions", confidence=0.80),
                    ],
                    overall_confidence=0.82,
                ),
            ),
            expected_status=PipelineStatus.NEEDS_CLARIFICATION,
        ),
        BenchmarkCase(
            case_id="bank-10-unresolved-delinquency-metric",
            request=NL2SQLRequest(
                question="Show delinquency rate by branch.",
                catalog=catalog,
                few_shot_examples=few_shots,
                linking_result=SchemaLinkingResult(
                    intent=IntentType.AGGREGATION,
                    entities=[
                        ExtractedEntity(text="delinquency rate", entity_type="metric"),
                        ExtractedEntity(text="branch", entity_type="table", normalized_value="branches"),
                    ],
                    linked_candidates=[
                        LinkedCandidate(entity_text="branch", object_type="table", table_name="branches", confidence=0.92),
                    ],
                    unresolved_terms=["delinquency rate"],
                    overall_confidence=0.60,
                ),
            ),
            expected_status=PipelineStatus.NEEDS_CLARIFICATION,
        ),
    ]
