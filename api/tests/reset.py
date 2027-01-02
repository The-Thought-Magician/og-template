"""Empties the test database between tests."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.all_tables import Base

# Emptying a table costs about the same with and without rows, and there are hundreds of them, so
# only the tables that have rows are emptied.
_EMPTY = """
DO $$
DECLARE
  name text;
  has_rows boolean;
  used text[] := '{}';
BEGIN
  FOREACH name IN ARRAY ARRAY[%s] LOOP
    EXECUTE format('SELECT EXISTS (SELECT 1 FROM %%I)', name) INTO has_rows;
    IF has_rows THEN
      used := used || quote_ident(name);
    END IF;
  END LOOP;
  IF cardinality(used) > 0 THEN
    EXECUTE 'TRUNCATE ' || array_to_string(used, ', ') || ' CASCADE';
  END IF;
END $$
"""


async def empty_tables(session: AsyncSession) -> None:
    names = ", ".join(f"'{table.name}'" for table in Base.metadata.sorted_tables)
    await session.execute(text(_EMPTY % names))
