import sqlite3


def test_entity_excluded_when_any_related_record_is_prohibited() -> None:
    connection = sqlite3.connect(":memory:")

    connection.executescript("""
        CREATE TABLE entities (
            entity_id INTEGER PRIMARY KEY
        );

        CREATE TABLE related_records (
            record_id INTEGER PRIMARY KEY,
            entity_id INTEGER NOT NULL,
            is_prohibited INTEGER NOT NULL
        );

        INSERT INTO entities VALUES (1), (2), (3);

        INSERT INTO related_records VALUES
            (101, 1, 0),
            (102, 1, 1),
            (201, 2, 0),
            (202, 2, 0);
    """)

    sql = """
        SELECT e.entity_id
        FROM entities e
        WHERE EXISTS (
            SELECT 1
            FROM related_records eligible
            WHERE eligible.entity_id = e.entity_id
              AND eligible.is_prohibited = 0
        )
        AND NOT EXISTS (
            SELECT 1
            FROM related_records prohibited
            WHERE prohibited.entity_id = e.entity_id
              AND prohibited.is_prohibited = 1
        )
        ORDER BY e.entity_id
    """

    result = [
        row[0]
        for row in connection.execute(sql).fetchall()
    ]

    connection.close()

    assert result == [2]

def test_outer_row_scoped_exclusion_leaks_entity_with_other_prohibited_record() -> None:
    connection = sqlite3.connect(":memory:")

    connection.executescript("""
        CREATE TABLE entities (
            entity_id INTEGER PRIMARY KEY
        );

        CREATE TABLE related_records (
            record_id INTEGER PRIMARY KEY,
            entity_id INTEGER NOT NULL,
            is_prohibited INTEGER NOT NULL
        );

        INSERT INTO entities VALUES (1), (2);

        INSERT INTO related_records VALUES
            (101, 1, 0),
            (102, 1, 1),
            (201, 2, 0);
    """)

    incorrect_sql = """
        SELECT DISTINCT e.entity_id
        FROM entities e
        JOIN related_records eligible
          ON eligible.entity_id = e.entity_id
         AND eligible.is_prohibited = 0
        WHERE NOT EXISTS (
            SELECT 1
            FROM related_records prohibited
            WHERE prohibited.record_id = eligible.record_id
              AND prohibited.is_prohibited = 1
        )
        ORDER BY e.entity_id
    """

    result = [
        row[0]
        for row in connection.execute(incorrect_sql).fetchall()
    ]

    connection.close()

    # Entity 1 incorrectly survives because its eligible row is clean,
    # even though another related row is prohibited.
    assert result == [1, 2]
