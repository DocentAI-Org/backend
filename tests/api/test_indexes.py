"""Foreign keys behind deletions and filters have an index: without one, deleting a
document, a topic or a course reads the whole table."""

import pytest
from sqlalchemy import text

FIRST_COLUMN_OF_AN_INDEX = text(
    """
    select count(*)
    from pg_index i
    join pg_attribute a on a.attrelid = i.indrelid and a.attnum = i.indkey[0]
    where i.indrelid = to_regclass('public.' || :table) and a.attname = :column
    """
)


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("citations", "fragment_id"),
        ("topic_assignments", "document_id"),
        ("topic_assignments", "course_id"),
        ("teacher_flags", "course_id"),
        ("test_answers", "question_id"),
    ],
)
def test_the_foreign_key_is_indexed(db, table, column) -> None:
    params = {"table": table, "column": column}
    assert db.scalar(FIRST_COLUMN_OF_AN_INDEX, params) >= 1
