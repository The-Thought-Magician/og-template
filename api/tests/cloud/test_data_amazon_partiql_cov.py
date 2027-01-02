"""DynamoDB PartiQL statements through the server's own routes, for the shapes the other PartiQL
tests leave out: a space between a statement and its semicolon is read as the end of the
statement, and a statement that ends in a value or a name is refused where it stops."""

from .conftest import Aws
from .test_data_amazon_partiql import dyn, dynamo_on, ids, seed, sql  # noqa: F401


async def test_a_space_before_the_semicolon_ends_the_statement(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'a' ;")
    assert response.status_code == 200, response.text
    assert await ids(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'a' ;") == ["a"]


async def test_a_statement_that_stops_before_its_name_is_refused(dyn: Aws) -> None:
    await seed(dyn)
    response = await sql(dyn, 'SELECT * FROM "dyn-pq" WHERE')
    assert response.status_code == 400, response.text


async def test_a_refused_update_of_an_existing_row_keeps_the_row(dyn: Aws) -> None:
    await seed(dyn)
    too_big = "x" * 300_000
    response = await sql(
        dyn,
        "UPDATE \"dyn-pq\" SET v = ?, n = ? WHERE id = 'a'",
        Parameters=[{"S": too_big}, {"S": too_big}],
    )
    assert response.status_code == 400, response.text
    assert await ids(dyn, "SELECT * FROM \"dyn-pq\" WHERE id = 'a'") == ["a"]
