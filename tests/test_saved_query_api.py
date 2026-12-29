from __future__ import annotations

import uuid

import psycopg
import pytest

from nl2sql.db import PostgresRBACRepository
from nl2sql.security import RolePolicy
from tests.test_postgres_persistence import _app_db_dsn, _setup_e2e_app


pytestmark = pytest.mark.live


def _cleanup_users(dsn: str, user_ids: list[str]) -> None:
    """Remove test-owned records in foreign-key-safe order."""
    if not user_ids:
        return

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM saved_queries WHERE user_id = ANY(%s)",
                (user_ids,),
            )
            cur.execute(
                "DELETE FROM query_history WHERE user_id = ANY(%s)",
                (user_ids,),
            )
            cur.execute(
                "DELETE FROM query_versions WHERE user_id = ANY(%s)",
                (user_ids,),
            )
            cur.execute(
                "DELETE FROM app_users WHERE user_id = ANY(%s)",
                (user_ids,),
            )
        conn.commit()


def test_saved_query_api_crud_versions_isolation_and_reuse() -> None:
    dsn = _app_db_dsn()
    client, owner_id, conn_id = _setup_e2e_app(
        dsn,
        use_remote_java=False,
    )

    other_id = f"saved_query_other_{uuid.uuid4().hex[:8]}"
    user_ids = [owner_id, other_id]

    try:
        # Create a second independent user using the same test role.
        rbac_repo = PostgresRBACRepository(dsn)
        rbac_repo.ensure_user_and_role(
            user_id=other_id,
            username=other_id,
            role=RolePolicy(
                role_name="e2e_analyst",
                allowed_connections={conn_id},
                allowed_tables={
                    "public.accounts",
                    "public.branches",
                },
                denied_columns={"public.customers.email"},
                can_execute=True,
                max_rows=50,
            ),
        )

        # 1. Authenticate both users through the real login endpoint.
        owner_login = client.post(
            "/api/v1/auth/login",
            json={"user_id": owner_id},
        )
        assert owner_login.status_code == 200, owner_login.text

        other_login = client.post(
            "/api/v1/auth/login",
            json={"user_id": other_id},
        )
        assert other_login.status_code == 200, other_login.text

        owner_headers = {
            "Authorization": f"Bearer {owner_login.json()['access_token']}"
        }
        other_headers = {
            "Authorization": f"Bearer {other_login.json()['access_token']}"
        }

        # 2. Submit a query to generate the first persisted query version.
        submit = client.post(
            "/api/v1/queries/submit",
            json={
                "question": "Count Active accounts by account_type",
                "connection_id": conn_id,
            },
            headers=owner_headers,
        )
        assert submit.status_code == 200, submit.text

        first_query_version_id = submit.json()["query_version_id"]

        # 3. Save the first query version.
        create = client.post(
            "/api/v1/saved-queries",
            json={
                "name": "Active account summary",
                "query_version_id": first_query_version_id,
            },
            headers=owner_headers,
        )
        assert create.status_code == 201, create.text

        saved_query_id = create.json()["saved_query_id"]

        # 4. Verify saved-query listing.
        listing = client.get(
            "/api/v1/saved-queries",
            headers=owner_headers,
        )
        assert listing.status_code == 200, listing.text
        assert any(
            item["saved_query_id"] == saved_query_id
            for item in listing.json()
        )

        # 5. Reuse the saved SQL to generate a second query version.
        reuse = client.post(
            f"/api/v1/queries/{first_query_version_id}/reuse",
            json={"question": "Reuse the active account summary"},
            headers=owner_headers,
        )
        assert reuse.status_code == 200, reuse.text

        second_query_version_id = reuse.json()["query_version_id"]
        assert second_query_version_id != first_query_version_id
        assert reuse.json()["sql"] == submit.json()["sql"]

        # 5A. Verify query history listing and user isolation.
        owner_history = client.get(
            "/api/v1/queries/history",
            headers=owner_headers,
        )
        assert owner_history.status_code == 200, owner_history.text

        owner_history_rows = owner_history.json()
        assert len(owner_history_rows) >= 2

        history_ids = {
            row["history_id"] for row in owner_history_rows
        }
        assert all(row["query_version_id"] in {
            first_query_version_id,
            second_query_version_id,
        } for row in owner_history_rows if row["query_version_id"] is not None)

        other_query_history = client.get(
            "/api/v1/queries/history",
            headers=other_headers,
        )
        assert other_query_history.status_code == 200, other_query_history.text
        assert all(
            row["history_id"] not in history_ids
            for row in other_query_history.json()
        )

        # 5B. Another user must not be able to delete the owner's history.
        owner_history_id = owner_history_rows[0]["history_id"]

        unauthorized_history_delete = client.delete(
            f"/api/v1/queries/history/{owner_history_id}",
            headers=other_headers,
        )
        assert unauthorized_history_delete.status_code == 404

        # 5C. The owner can delete their own history.
        history_delete = client.delete(
            f"/api/v1/queries/history/{owner_history_id}",
            headers=owner_headers,
        )
        assert history_delete.status_code == 204

        history_after_delete = client.get(
            "/api/v1/queries/history",
            headers=owner_headers,
        )
        assert history_after_delete.status_code == 200
        assert all(
            row["history_id"] != owner_history_id
            for row in history_after_delete.json()
        )

        repeated_history_delete = client.delete(
            f"/api/v1/queries/history/{owner_history_id}",
            headers=owner_headers,
        )
        assert repeated_history_delete.status_code == 404

        # 6. Duplicate active saved-query names must be rejected.
        duplicate_name = client.post(
            "/api/v1/saved-queries",
            json={
                "name": "Active account summary",
                "query_version_id": second_query_version_id,
            },
            headers=owner_headers,
        )
        assert duplicate_name.status_code == 409, duplicate_name.text

        # 7. Append the second query version.
        append = client.post(
            f"/api/v1/saved-queries/{saved_query_id}/versions",
            json={"query_version_id": second_query_version_id},
            headers=owner_headers,
        )
        assert append.status_code == 201, append.text
        assert append.json()["version_number"] == 2

        # 8. The same query version cannot be appended twice.
        duplicate_version = client.post(
            f"/api/v1/saved-queries/{saved_query_id}/versions",
            json={"query_version_id": second_query_version_id},
            headers=owner_headers,
        )
        assert duplicate_version.status_code == 409, duplicate_version.text

        # 9. Verify version history and descending version order.
        history = client.get(
            f"/api/v1/saved-queries/{saved_query_id}/versions",
            headers=owner_headers,
        )
        assert history.status_code == 200, history.text

        history_rows = history.json()
        assert len(history_rows) == 2
        assert [
            row["query_version_id"] for row in history_rows
        ] == [
            second_query_version_id,
            first_query_version_id,
        ]

        # 10. Rename the saved query.
        rename = client.patch(
            f"/api/v1/saved-queries/{saved_query_id}",
            json={"name": "Active accounts by type"},
            headers=owner_headers,
        )
        assert rename.status_code == 200, rename.text
        assert rename.json()["status"] == "renamed"

        renamed_listing = client.get(
            "/api/v1/saved-queries",
            headers=owner_headers,
        )
        assert renamed_listing.status_code == 200
        assert any(
            item["saved_query_id"] == saved_query_id
            and item["name"] == "Active accounts by type"
            for item in renamed_listing.json()
        )

        # 11. Verify cross-user isolation.
        other_listing = client.get(
            "/api/v1/saved-queries",
            headers=other_headers,
        )
        assert other_listing.status_code == 200
        assert all(
            item["saved_query_id"] != saved_query_id
            for item in other_listing.json()
        )

        other_history = client.get(
            f"/api/v1/saved-queries/{saved_query_id}/versions",
            headers=other_headers,
        )
        assert other_history.status_code == 404

        other_rename = client.patch(
            f"/api/v1/saved-queries/{saved_query_id}",
            json={"name": "Unauthorized rename"},
            headers=other_headers,
        )
        assert other_rename.status_code == 404

        other_delete = client.delete(
            f"/api/v1/saved-queries/{saved_query_id}",
            headers=other_headers,
        )
        assert other_delete.status_code == 404

        # Query-version reuse must also enforce ownership.
        other_reuse = client.post(
            f"/api/v1/queries/{first_query_version_id}/reuse",
            json={"question": "Attempt cross-user reuse"},
            headers=other_headers,
        )
        assert other_reuse.status_code == 404

        # 12. Delete the saved query.
        delete = client.delete(
            f"/api/v1/saved-queries/{saved_query_id}",
            headers=owner_headers,
        )
        assert delete.status_code == 204

        # 13. Deleted saved queries and their versions must not be visible.
        deleted_listing = client.get(
            "/api/v1/saved-queries",
            headers=owner_headers,
        )
        assert deleted_listing.status_code == 200
        assert all(
            item["saved_query_id"] != saved_query_id
            for item in deleted_listing.json()
        )

        deleted_history = client.get(
            f"/api/v1/saved-queries/{saved_query_id}/versions",
            headers=owner_headers,
        )
        assert deleted_history.status_code == 404

        repeated_delete = client.delete(
            f"/api/v1/saved-queries/{saved_query_id}",
            headers=owner_headers,
        )
        assert repeated_delete.status_code == 404

    finally:
        client.close()
        _cleanup_users(dsn, user_ids)
