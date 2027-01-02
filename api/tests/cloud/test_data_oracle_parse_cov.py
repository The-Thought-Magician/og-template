"""The statement reader of Oracle NoSQL: each statement it builds, each sentence it refuses with,
and the limits on length, tokens and nesting. No database is needed."""

import pytest

from app.cloud.data.oracle_parse import parse, tokenize, type_of
from app.cloud.data.oracle_sql import (
    MAX_CHARS,
    MAX_DEPTH,
    MAX_TOKENS,
    AlterTable,
    ColumnDef,
    Compare,
    CreateIndex,
    CreateTable,
    DropIndex,
    DropTable,
    Field,
    IndexField,
    InList,
    IsNull,
    Literal,
    Logic,
    Not,
    Select,
    SqlError,
    TypeSpec,
    Var,
    type_text,
)


def refused(text: str, sentence: str) -> None:
    with pytest.raises(SqlError, match=sentence):
        parse(text)


def where_of(text: str) -> object:
    statement = parse(text)
    assert isinstance(statement, Select)
    return statement.where


def col(name: str, kind: str, nullable: bool, has_default: bool, default: object) -> ColumnDef:
    return ColumnDef(name, TypeSpec(kind), nullable, has_default, default)


def test_a_statement_longer_than_the_limit_is_refused_before_it_is_read() -> None:
    refused("SELECT " + "a" * MAX_CHARS + " FROM t", "longer than")


def test_a_statement_with_too_many_tokens_is_refused() -> None:
    text = "SELECT " + "a," * (MAX_TOKENS + 1) + "a FROM t"
    assert len(text) < MAX_CHARS
    refused(text, f"more than {MAX_TOKENS} tokens")


def test_a_nul_or_a_character_no_token_allows_is_refused() -> None:
    refused("SELECT a\x00 FROM t", "not allowed")
    refused("SELECT a # FROM t", "not allowed")


def test_a_lone_surrogate_is_refused_as_not_valid_text() -> None:
    refused("SELECT '\ud800' FROM t", "not valid text")


def test_comments_and_spaces_between_tokens_are_skipped() -> None:
    assert tokenize("SELECT  a -- the column\n FROM t") == [
        ("name", "SELECT"),
        ("name", "a"),
        ("name", "FROM"),
        ("name", "t"),
    ]


def test_a_trailing_semicolon_is_allowed_and_a_second_statement_is_not() -> None:
    assert parse("SELECT * FROM t;") == Select("t", None, None, (), None, 0)
    refused("SELECT * FROM t; SELECT * FROM u", "Only one statement is allowed")


def test_a_statement_that_is_not_one_of_the_built_ones_is_refused() -> None:
    refused("UPDATE t", "Only CREATE, ALTER, DROP and SELECT")
    refused("", "Only CREATE, ALTER, DROP and SELECT")
    refused("CREATE VIEW v", "Only CREATE TABLE and CREATE INDEX")
    refused("DROP VIEW v", "Only DROP TABLE and DROP INDEX")


def test_a_keyword_that_is_missing_is_named_in_the_sentence() -> None:
    refused("ALTER t", "Expected TABLE")
    refused("DROP INDEX ix", "Expected ON")


def test_a_name_that_is_a_keyword_is_refused() -> None:
    refused("SELECT * FROM WHERE", "Expected a name that is not a keyword")


def test_a_number_that_is_not_whole_is_refused_where_a_whole_number_is_needed() -> None:
    refused("SELECT * FROM t LIMIT 1.5", "Expected a whole number")
    refused("SELECT * FROM t LIMIT x", "Expected a whole number")


def test_a_whole_number_longer_than_python_reads_is_refused_in_a_sentence() -> None:
    refused("SELECT * FROM t LIMIT " + "9" * 5000, "too long")


def test_a_create_table_with_its_columns_defaults_and_ttl_is_read() -> None:
    statement = parse(
        "CREATE TABLE IF NOT EXISTS t (id INTEGER, n STRING NOT NULL DEFAULT 'x', "
        "PRIMARY KEY (id)) USING TTL 5 DAYS"
    )
    assert statement == CreateTable(
        "t",
        True,
        (
            col("id", "INTEGER", True, False, None),
            col("n", "STRING", False, True, "x"),
        ),
        ("id",),
        (),
        5,
    )


def test_a_shard_key_comes_first_in_the_primary_key_and_is_not_repeated() -> None:
    shard = parse("CREATE TABLE t (a INTEGER, b INTEGER, PRIMARY KEY (SHARD(a), b, a))")
    assert isinstance(shard, CreateTable)
    assert (shard.shard, shard.primary) == (("a",), ("a", "b"))
    only_shard = parse("CREATE TABLE t (a INTEGER, PRIMARY KEY (SHARD(a)))")
    assert isinstance(only_shard, CreateTable)
    assert (only_shard.shard, only_shard.primary) == (("a",), ("a",))


def test_a_table_with_no_primary_key_is_refused() -> None:
    refused("CREATE TABLE t (a INTEGER, PRIMARY KEY ())", "needs a PRIMARY KEY")


def test_a_primary_key_needs_its_parts_and_a_name_that_is_not_a_keyword() -> None:
    refused("CREATE TABLE t (a INTEGER PRIMARY KEY (a))", "Expected '\\)'")
    refused("CREATE TABLE t (a INTEGER, PRIMARY KEY a)", "Expected '\\('")
    refused("CREATE TABLE t (a INTEGER, PRIMARY KEY (SELECT))", "not a keyword")
    refused("CREATE TABLE t (a INTEGER, PRIMARY KEY (SHARD(a)", "Expected a name")
    refused("CREATE TABLE t (a INTEGER, PRIMARY PK (a))", "Expected KEY")


def test_a_column_that_is_an_identity_is_refused_as_not_built() -> None:
    refused(
        "CREATE TABLE t (a INTEGER GENERATED ALWAYS AS IDENTITY, PRIMARY KEY (a))",
        "Identity columns are not built yet",
    )


def test_a_column_default_can_be_a_negative_number_a_boolean_or_null() -> None:
    for literal, value in [("-5", -5), ("TRUE", True), ("false", False), ("NULL", None)]:
        statement = parse(f"CREATE TABLE t (a INTEGER DEFAULT {literal}, PRIMARY KEY (a))")
        assert isinstance(statement, CreateTable)
        assert statement.columns[0].default == value


def test_a_default_that_is_a_name_or_missing_is_refused() -> None:
    refused("CREATE TABLE t (a INTEGER DEFAULT foo, PRIMARY KEY (a))", "Expected a value such as")
    refused("CREATE TABLE t (a INTEGER DEFAULT", "Expected a value")
    refused("CREATE TABLE t (a INTEGER DEFAULT -'x', PRIMARY KEY (a))", "only for numbers")
    refused("CREATE TABLE t (a INTEGER DEFAULT -", "Expected a value")


def test_a_not_that_is_not_followed_by_null_is_refused() -> None:
    refused("CREATE TABLE t (a INTEGER NOT 5, PRIMARY KEY (a))", "Expected NULL")


def test_a_column_needs_a_name_and_a_type_that_is_built() -> None:
    refused("CREATE TABLE t (5 INTEGER, PRIMARY KEY (a))", "Expected a name")
    refused("CREATE TABLE t (a 5, PRIMARY KEY (a))", "Expected a column type")
    refused("CREATE TABLE t (a", "Expected a column type")
    refused("CREATE TABLE t (a FOO, PRIMARY KEY (a))", "column type FOO is not built")


def test_a_column_type_of_each_kind_is_read_to_its_tree() -> None:
    cases = [
        "TIMESTAMP(3)",
        "TIMESTAMP",
        "FIXED_BINARY(16)",
        "ARRAY(STRING)",
        "MAP(INTEGER)",
        "ENUM('a', 'it''s', 'b')",
        "RECORD(x INTEGER, y ARRAY(STRING))",
    ]
    for text in cases:
        assert type_text(type_of(text)) == text


def test_a_type_nested_past_the_limit_is_refused() -> None:
    with pytest.raises(SqlError, match="nested too deeply"):
        type_of("ARRAY(" * (MAX_DEPTH + 1) + "STRING" + ")" * (MAX_DEPTH + 1))


def test_a_sized_type_needs_a_whole_number_in_brackets() -> None:
    refused("CREATE TABLE t (a TIMESTAMP(x), PRIMARY KEY (a))", "Expected a whole number")
    refused("CREATE TABLE t (a TIMESTAMP(1.5), PRIMARY KEY (a))", "Expected a whole number")


def test_an_array_or_map_type_needs_its_brackets() -> None:
    refused("CREATE TABLE t (a ARRAY STRING, PRIMARY KEY (a))", "Expected '\\('")


def test_an_enum_or_record_type_is_read_with_each_name_and_value() -> None:
    enum = type_of("ENUM('x', y)")
    assert enum == TypeSpec("ENUM", ("x", "y"))
    record = type_of("RECORD(a STRING, b INTEGER)")
    assert record == TypeSpec("RECORD", (("a", TypeSpec("STRING")), ("b", TypeSpec("INTEGER"))))


def test_a_type_with_text_after_it_is_refused_in_a_sentence() -> None:
    with pytest.raises(SqlError, match="more text"):
        type_of("STRING extra")


def test_an_alter_table_adds_and_drops_columns_or_sets_the_ttl() -> None:
    altered = parse("ALTER TABLE t (ADD a INTEGER DEFAULT 1, DROP b)")
    assert altered == AlterTable("t", (col("a", "INTEGER", True, True, 1),), ("b",), None)
    assert parse("ALTER TABLE t USING TTL 7 DAYS") == AlterTable("t", (), (), 7)


def test_an_alter_table_takes_only_add_or_drop_of_a_column() -> None:
    refused("ALTER TABLE t (RENAME x)", "takes ADD or DROP")


def test_a_create_index_reads_each_field_with_its_path_and_type() -> None:
    statement = parse("CREATE INDEX IF NOT EXISTS ix ON t (a.b AS STRING, c)")
    assert statement == CreateIndex(
        "ix",
        True,
        "t",
        (IndexField("a", "b", TypeSpec("STRING")), IndexField("c", None, None)),
    )


def test_a_create_index_needs_its_table_and_its_fields_in_brackets() -> None:
    refused("CREATE INDEX ix ON t", "Expected '\\('")


def test_a_drop_reads_if_exists_and_the_index_table() -> None:
    assert parse("DROP TABLE IF EXISTS t") == DropTable("t", True)
    assert parse("DROP INDEX IF EXISTS ix ON t") == DropIndex("ix", True, "t")
    assert parse("DROP INDEX ix ON t") == DropIndex("ix", False, "t")


def test_a_select_reads_fields_conditions_order_limit_and_offset() -> None:
    statement = parse("SELECT a, b FROM t WHERE a = 1 ORDER BY a ASC, b DESC LIMIT 5 OFFSET 2")
    assert statement == Select(
        "t",
        ("a", "b"),
        Compare("=", Field("a"), Literal(1)),
        (("a", False), ("b", True)),
        5,
        2,
    )


def test_a_select_with_an_order_needs_by() -> None:
    refused("SELECT * FROM t ORDER a", "Expected BY")


def test_a_select_with_or_and_and_parentheses_builds_the_tree() -> None:
    statement = parse("SELECT * FROM t WHERE (a = 1 OR b = 2) AND c IS NULL")
    assert isinstance(statement, Select)
    assert statement.where == Logic(
        "AND",
        (
            Logic(
                "OR", (Compare("=", Field("a"), Literal(1)), Compare("=", Field("b"), Literal(2)))
            ),
            IsNull("c", False),
        ),
    )
    assert where_of("SELECT * FROM t WHERE a = 1 AND b = 2") == Logic(
        "AND", (Compare("=", Field("a"), Literal(1)), Compare("=", Field("b"), Literal(2)))
    )


def test_a_select_condition_with_is_null_or_in_reads_its_field() -> None:
    assert where_of("SELECT * FROM t WHERE a IS NOT NULL") == IsNull("a", True)
    assert where_of("SELECT * FROM t WHERE a IN (1, 'x')") == InList("a", (1, "x"), False)
    assert where_of("SELECT * FROM t WHERE a NOT IN (TRUE)") == InList("a", (True,), True)


def test_a_condition_on_a_value_that_is_not_a_field_is_refused() -> None:
    refused("SELECT * FROM t WHERE 1 IS NULL", "IS NULL needs a field name")
    refused("SELECT * FROM t WHERE 1 IN (2)", "IN needs a field name on the left")


def test_not_before_something_other_than_in_is_refused() -> None:
    refused("SELECT * FROM t WHERE a NOT = 1", "NOT is only allowed before IN")


def test_a_condition_with_no_comparison_is_refused() -> None:
    refused("SELECT * FROM t WHERE a", "Expected a comparison")


def test_a_condition_with_a_missing_value_is_refused() -> None:
    refused("SELECT * FROM t WHERE a =", "Expected a value")
    refused("SELECT * FROM t WHERE a = -", "Expected a value")


def test_a_condition_with_a_bare_word_as_a_value_is_refused() -> None:
    refused("SELECT * FROM t WHERE a IN (foo)", "Expected a value such as")


def test_a_negative_number_is_read_and_a_minus_before_text_is_refused() -> None:
    assert where_of("SELECT * FROM t WHERE a > -2.5") == Compare(">", Field("a"), Literal(-2.5))
    refused("SELECT * FROM t WHERE a = -'x'", "only for numbers")


def test_a_variable_and_a_boolean_are_read_as_operands() -> None:
    assert where_of("SELECT * FROM t WHERE a = $x") == Compare("=", Field("a"), Var("x"))
    assert where_of("SELECT * FROM t WHERE TRUE = a") == Compare("=", Literal(True), Field("a"))
    assert where_of("SELECT * FROM t WHERE NOT a = 1") == Not(Compare("=", Field("a"), Literal(1)))
