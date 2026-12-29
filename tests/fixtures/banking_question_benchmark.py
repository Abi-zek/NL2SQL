"""User-provided 100-question banking acceptance benchmark."""

from __future__ import annotations

from nl2sql.contracts.pipeline import NL2SQLRequest, PipelineStatus
from nl2sql.evaluation.metrics import BenchmarkCase
from nl2sql.linking.schema_linker import HybridSchemaLinker
from tests.fixtures.banking_context import make_banking_catalog, make_banking_few_shots


_QUESTION_ROWS: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (1, "Show me all customers.", ("customers",)),
    (2, "How many customers do we have?", ("customers",)),
    (3, "Show all branches.", ("branches",)),
    (4, "How many accounts are there?", ("accounts",)),
    (5, "Show all loans.", ("loans",)),
    (6, "What is the total balance across all accounts?", ("accounts",)),
    (7, "What is the total amount of loans?", ("loans",)),
    (8, "How many employees work in each branch?", ("employees", "branches")),
    (9, "Show all loan payments.", ("loan_payments",)),
    (10, "What is the total amount paid across all loan payments?", ("loan_payments",)),
    (11, "Show the 10 largest account balances.", ("accounts",)),
    (12, "Find all loans with an Active status.", ("loans",)),
    (13, "Show loans with an interest rate greater than 10%.", ("loans",)),
    (14, "Find customers who have more than one account.", ("customers", "accounts")),
    (15, "Show the 20 most recent loan payments.", ("loan_payments",)),
    (16, "Find all transactions where the transaction type is Deposit.", ("transactions",)),
    (17, "Show accounts with a balance greater than 100000.", ("accounts",)),
    (18, "List employees belonging to branch 5.", ("employees", "branches")),
    (19, "Show loans with a term greater than 60 months.", ("loans",)),
    (20, "Find the five branches with the highest number of employees.", ("branches", "employees")),
    (21, "Calculate the total account balance for each branch.", ("accounts", "branches")),
    (22, "Count the number of customers in each branch.", ("customers", "accounts", "branches")),
    (23, "Calculate the total loan amount for each loan type.", ("loans",)),
    (24, "Calculate the average interest rate for each loan type.", ("loans",)),
    (25, "Show the number of loans for each loan status.", ("loans",)),
    (26, "Calculate total deposits and withdrawals separately.", ("transactions",)),
    (27, "Calculate total loan payments for each loan.", ("loan_payments", "loans")),
    (28, "Show the average account balance for each branch.", ("accounts", "branches")),
    (29, "Find the total number of employees in the organization.", ("employees",)),
    (30, "Show the top 10 customers by total account balance.", ("customers", "accounts")),
    (31, "Show each account with its customer ID.", ("accounts",)),
    (32, "Show each loan with its customer's ID and branch ID.", ("loans",)),
    (33, "Show all transactions with their associated account IDs.", ("transactions",)),
    (34, "Show all loan payments with their corresponding loan IDs.", ("loan_payments",)),
    (35, "Show each customer and the number of accounts they hold.", ("customers", "accounts")),
    (36, "Show each branch and the number of loans issued there.", ("branches", "loans")),
    (37, "Show each branch with its total account balance.", ("branches", "accounts")),
    (38, "Show each loan with its total principal repaid.", ("loans", "loan_payments")),
    (39, "Show each customer and their total loan amount.", ("customers", "loans")),
    (40, "Show each card and its associated customer.", ("cards", "customers")),
    (41, "For each customer, show their total account balance and total loan amount.", ("customers", "accounts", "loans")),
    (42, "Calculate total deposits and withdrawals for each customer.", ("customers", "accounts", "transactions")),
    (43, "Show the number of loans and average interest rate for every customer.", ("customers", "loans")),
    (44, "Calculate total principal and interest paid for every loan.", ("loans", "loan_payments")),
    (45, "Show the total card spending for each customer.", ("customers", "cards", "card_transactions")),
    (46, "Find customers who have both accounts and loans.", ("customers", "accounts", "loans")),
    (47, "Show each branch's total deposits, withdrawals and loan amounts.", ("branches", "accounts", "transactions", "loans")),
    (48, "Find customers whose total loan amount exceeds their total account balance.", ("customers", "loans", "accounts")),
    (49, "Show customers who have made at least one loan payment.", ("customers", "loans", "loan_payments")),
    (50, "Calculate total loan repayments by branch.", ("branches", "loans", "loan_payments")),
    (51, "For every customer, show total account balance, number of accounts, total loan amount and number of loans.", ("customers", "accounts", "loans")),
    (52, "For every customer, show total principal repaid, total interest paid and total loan amount.", ("customers", "loans", "loan_payments")),
    (53, "For every customer, show account balance, number of cards and total card spending.", ("customers", "accounts", "cards", "card_transactions")),
    (54, "For every branch, calculate total account balances, deposits, withdrawals, loan amounts and employee counts.", ("branches", "accounts", "transactions", "loans", "employees")),
    (55, "Show each customer with total account balance, total loan amount, total principal repaid and total card spending.", ("customers", "accounts", "loans", "loan_payments", "cards", "card_transactions")),
    (56, "Include all customers, even those without accounts, loans or cards.", ("customers", "accounts", "loans", "cards")),
    (57, "Include all branches, even those without employees, accounts or loans.", ("branches", "employees", "accounts", "loans")),
    (58, "Find customers who have accounts but have never taken a loan.", ("customers", "accounts", "loans")),
    (59, "Find customers who have loans but have never made a payment.", ("customers", "loans", "loan_payments")),
    (60, "For each branch, calculate the average loan amount without counting loan payments multiple times.", ("branches", "loans", "loan_payments")),
    (61, "Calculate total transactions for each month.", ("transactions",)),
    (62, "Show monthly deposit and withdrawal totals.", ("transactions",)),
    (63, "Calculate total loan payments for each month.", ("loan_payments",)),
    (64, "Show the number of loans started in each year.", ("loans",)),
    (65, "Find the most recent transaction for every account.", ("accounts", "transactions")),
    (66, "Show monthly card spending for every customer.", ("customers", "cards", "card_transactions")),
    (67, "Compare total deposits between the current and previous year.", ("transactions",)),
    (68, "Find customers who have not made any transactions in the last 90 days.", ("customers", "accounts", "transactions")),
    (69, "Show the monthly trend in principal repayments.", ("loan_payments",)),
    (70, "Calculate quarterly loan disbursements by branch.", ("branches", "loans")),
    (71, "Find the top five customers by combined account balance and outstanding loan principal.", ("customers", "accounts", "loans", "loan_payments")),
    (72, "Rank branches by total loan amount.", ("branches", "loans")),
    (73, "Find customers whose total deposits exceed the average customer deposit amount.", ("customers", "accounts", "transactions")),
    (74, "Identify branches whose average loan interest rate is above the overall average.", ("branches", "loans")),
    (75, "Find the top three loan types by total loan amount in each branch.", ("branches", "loans")),
    (76, "Calculate the percentage of each customer's loans that have been repaid.", ("customers", "loans", "loan_payments")),
    (77, "Find customers whose total card spending is greater than their total deposits.", ("customers", "accounts", "transactions", "cards", "card_transactions")),
    (78, "Identify loans with no associated payment records.", ("loans", "loan_payments")),
    (79, "Find customers whose account balance is above their branch's average account balance.", ("customers", "accounts", "branches")),
    (80, "Show each branch's contribution as a percentage of total organizational loan amounts.", ("branches", "loans")),
    (81, "Which branches are performing best financially?", ("branches", "accounts", "transactions", "loans")),
    (82, "Show customers with significant outstanding debt.", ("customers", "loans", "loan_payments")),
    (83, "Which customers are the most valuable to the bank?", ("customers", "accounts", "transactions", "loans", "cards", "card_transactions")),
    (84, "Identify branches with unusually high withdrawal activity.", ("branches", "accounts", "transactions")),
    (85, "Which loan types generate the most interest?", ("loans", "loan_payments")),
    (86, "Show customers who are financially active but have low account balances.", ("customers", "accounts", "transactions", "card_transactions")),
    (87, "Which branches have a high loan-to-deposit ratio?", ("branches", "loans", "accounts", "transactions")),
    (88, "Find customers with high credit utilization.", ("customers", "cards", "card_transactions")),
    (89, "Show customers who appear to be falling behind on loan repayments.", ("customers", "loans", "loan_payments")),
    (90, "Which branches have the largest gap between deposits and withdrawals?", ("branches", "accounts", "transactions")),
    (91, "Prepare a customer-level financial summary containing total deposits, withdrawals, account balances, loans, principal repayments, interest payments and card spending. Include customers without loans or cards.", ("customers", "accounts", "transactions", "loans", "loan_payments", "cards", "card_transactions")),
    (92, "Prepare a branch-level performance report showing customer count, employee count, account balances, deposit volume, withdrawal volume, loan disbursements and outstanding principal.", ("branches", "customers", "employees", "accounts", "transactions", "loans", "loan_payments")),
    (93, "Identify the top 20 customers by outstanding loan principal, including their account balances, total repayments and card spending.", ("customers", "loans", "loan_payments", "accounts", "cards", "card_transactions")),
    (94, "Compare each branch's loan portfolio, repayment performance and deposit activity, and rank branches by overall performance.", ("branches", "loans", "loan_payments", "accounts", "transactions")),
    (95, "Identify customers who have multiple accounts, multiple loans and multiple cards, and calculate their financial metrics without double-counting any amounts.", ("customers", "accounts", "loans", "cards", "transactions", "loan_payments", "card_transactions")),
    (96, "Generate a monthly financial trend report with deposits, withdrawals, loan payments, principal repayments, interest payments and card spending.", ("transactions", "loan_payments", "card_transactions")),
    (97, "Identify customers with active or defaulted loans whose principal repayments are significantly lower than their original loan amounts.", ("customers", "loans", "loan_payments")),
    (98, "Find branches where loan growth is high but customer deposits are comparatively low.", ("branches", "loans", "accounts", "transactions")),
    (99, "Generate a comprehensive banking risk report identifying customers with defaulted loans, low repayment activity and high outstanding principal.", ("customers", "loans", "loan_payments")),
    (100, "Generate an executive banking dashboard with organizational totals, branch-level rankings, customer-level financial summaries, loan portfolio metrics and card spending trends.", ("branches", "customers", "employees", "accounts", "transactions", "loans", "loan_payments", "cards", "card_transactions")),
)


def make_banking_100_question_suite() -> list[BenchmarkCase]:
    """Build the full acceptance set with schema links and clarification expectations."""
    catalog = make_banking_catalog()
    linker = HybridSchemaLinker()
    few_shots = make_banking_few_shots()
    cases = []
    for question_id, question, expected_tables in _QUESTION_ROWS:
        linking_result = linker.link(question, catalog)
        requires_status_clarification = question_id in {97, 99}
        expected_status = PipelineStatus.NEEDS_CLARIFICATION if requires_status_clarification else PipelineStatus.SQL_READY
        cases.append(
            BenchmarkCase(
                case_id=f"bank-q{question_id:03}",
                request=NL2SQLRequest(
                    question=question,
                    catalog=catalog,
                    linking_result=linking_result,
                    few_shot_examples=few_shots,
                ),
                expected_status=expected_status,
                expected_tables=[f"public.{name}" for name in expected_tables],
                notes="Clarify the unsupported 'defaulted' loan status." if requires_status_clarification else "",
            )
        )
    return cases
