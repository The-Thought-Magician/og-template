"""The tokenizer and the parser of Oracle NoSQL statements: text in, the tree of oracle_sql out.

A client's text is never run as SQL. It is cut into tokens and read into the dataclasses of
oracle_sql, and only those are used afterwards. Length, token count and depth are capped before the
parser goes deep.
"""

from typing import Any

from app.cloud.data.oracle_sql import (
    MAX_CHARS,
    MAX_DEPTH,
    MAX_TOKENS,
    RESERVED,
    SCALARS,
    TOKEN,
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
    Statement,
    TypeSpec,
    Var,
)


def _whole(text: str) -> int:
    """An integer from a number token. Python refuses very long ones, so that is a sentence here."""
    try:
        return int(text)
    except ValueError:
        raise SqlError("A whole number is too long.") from None


def _number_text(text: str) -> int | float:
    return float(text) if any(c in text for c in ".eE") else _whole(text)


def tokenize(text: str) -> list[tuple[str, str]]:
    if len(text) > MAX_CHARS:
        raise SqlError(f"The statement is longer than {MAX_CHARS} characters.")
    # A NUL character cannot be stored, and a lone surrogate cannot be encoded, so both are refused
    # here.
    if "\x00" in text:
        raise SqlError("The statement has a character that is not allowed.")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise SqlError("The statement has a character that is not valid text.") from None
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        found = TOKEN.match(text, pos)
        if found is None:
            raise SqlError("The statement has a character that is not allowed.")
        pos = found.end()
        kind = found.lastgroup or ""
        if kind in ("ws", "comment"):
            continue
        tokens.append((kind, found.group()))
        if len(tokens) > MAX_TOKENS:
            raise SqlError(f"The statement has more than {MAX_TOKENS} tokens.")
    return tokens


def parse(text: str) -> Statement:
    """Reads one statement. A trailing semicolon is allowed, and nothing else may follow."""
    parser = _Parser(tokenize(text.strip()))
    statement = parser.statement()
    parser.op(";")
    if parser.peek() is not None:
        raise SqlError("Only one statement is allowed.")
    return statement


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.pos = 0
        self.depth = 0

    def peek(self, offset: int = 0) -> tuple[str, str] | None:
        index = self.pos + offset
        return self.tokens[index] if index < len(self.tokens) else None

    def at_kw(self, word: str) -> bool:
        token = self.peek()
        return token is not None and token[0] == "name" and token[1].upper() == word

    def kw(self, word: str) -> bool:
        if self.at_kw(word):
            self.pos += 1
            return True
        return False

    def need_kw(self, word: str) -> None:
        if not self.kw(word):
            raise SqlError(f"Expected {word}.")

    def op(self, symbol: str) -> bool:
        token = self.peek()
        if token is not None and token[0] == "op" and token[1] == symbol:
            self.pos += 1
            return True
        return False

    def need_op(self, symbol: str) -> None:
        if not self.op(symbol):
            raise SqlError(f"Expected '{symbol}'.")

    def name(self) -> str:
        token = self.peek()
        if token is None or token[0] != "name" or token[1].upper() in RESERVED:
            raise SqlError("Expected a name that is not a keyword.")
        self.pos += 1
        return token[1].lower()

    def number(self) -> int:
        token = self.peek()
        if token is None or token[0] != "number" or not token[1].isdigit():
            raise SqlError("Expected a whole number.")
        self.pos += 1
        return _whole(token[1])

    def statement(self) -> Statement:
        if self.kw("CREATE"):
            if self.kw("TABLE"):
                return self.create_table()
            if self.kw("INDEX"):
                return self.create_index()
            raise SqlError("Only CREATE TABLE and CREATE INDEX are built.")
        if self.kw("DROP"):
            if self.kw("TABLE"):
                return self.drop(DropTable)
            if self.kw("INDEX"):
                return self.drop(DropIndex)
            raise SqlError("Only DROP TABLE and DROP INDEX are built.")
        if self.kw("ALTER"):
            self.need_kw("TABLE")
            return self.alter_table()
        if self.kw("SELECT"):
            return self.select()
        raise SqlError("Only CREATE, ALTER, DROP and SELECT statements are built.")

    def create_table(self) -> CreateTable:
        if_not_exists = self.if_not_exists()
        name = self.name()
        self.need_op("(")
        columns: list[ColumnDef] = []
        primary: tuple[str, ...] = ()
        shard: tuple[str, ...] = ()
        while True:
            if self.kw("PRIMARY"):
                self.need_kw("KEY")
                shard, primary = self.primary_key()
            else:
                columns.append(self.column_def())
            if not self.op(","):
                break
        self.need_op(")")
        if not primary:
            raise SqlError("A table needs a PRIMARY KEY.")
        return CreateTable(name, if_not_exists, tuple(columns), primary, shard, self.ttl())

    def if_not_exists(self) -> bool:
        if self.kw("IF"):
            self.need_kw("NOT")
            self.need_kw("EXISTS")
            return True
        return False

    def if_exists(self) -> bool:
        if self.kw("IF"):
            self.need_kw("EXISTS")
            return True
        return False

    def primary_key(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        self.need_op("(")
        shard: list[str] = []
        primary: list[str] = []
        if self.kw("SHARD"):
            self.need_op("(")
            shard = self.name_list()
            self.need_op(")")
            self.op(",")
        if self.peek() != ("op", ")"):
            primary = self.name_list()
        self.need_op(")")
        # The shard key is the first part of the primary key, so it is listed first.
        primary = shard + [n for n in primary if n not in shard]
        return tuple(shard), tuple(primary)

    def name_list(self) -> list[str]:
        names = [self.name()]
        while self.op(","):
            names.append(self.name())
        return names

    def column_def(self) -> ColumnDef:
        name = self.name()
        column_type = self.type_spec()
        nullable, has_default, default = True, False, None
        while True:
            if self.kw("NOT"):
                self.need_kw("NULL")
                nullable = False
            elif self.kw("DEFAULT"):
                has_default, default = True, self.literal()
            elif self.kw("GENERATED"):
                raise SqlError("Identity columns are not built yet.")
            else:
                break
        return ColumnDef(name, column_type, nullable, has_default, default)

    def type_spec(self, depth: int = 0) -> TypeSpec:
        if depth > MAX_DEPTH:
            raise SqlError("The type is nested too deeply.")
        token = self.peek()
        if token is None or token[0] != "name":
            raise SqlError("Expected a column type.")
        word = token[1].upper()
        self.pos += 1
        if word in SCALARS:
            return TypeSpec(word)
        if word == "TIMESTAMP" or word == "FIXED_BINARY":
            return TypeSpec(word, self.sized())
        if word in ("ARRAY", "MAP"):
            self.need_op("(")
            inner = self.type_spec(depth + 1)
            self.need_op(")")
            return TypeSpec(word, (inner,))
        if word == "ENUM":
            self.need_op("(")
            values = [self.name_or_string()]
            while self.op(","):
                values.append(self.name_or_string())
            self.need_op(")")
            return TypeSpec(word, tuple(values))
        if word == "RECORD":
            self.need_op("(")
            fields = []
            while True:
                field_name = self.name()
                fields.append((field_name, self.type_spec(depth + 1)))
                if not self.op(","):
                    break
            self.need_op(")")
            return TypeSpec(word, tuple(fields))
        raise SqlError(f"The column type {token[1]} is not built.")

    def sized(self) -> tuple[int, ...]:
        if self.op("("):
            size = self.number()
            self.need_op(")")
            return (size,)
        return ()

    def name_or_string(self) -> str:
        token = self.peek()
        if token is not None and token[0] == "string":
            self.pos += 1
            return token[1][1:-1].replace("''", "'")
        return self.name()

    def ttl(self) -> int | None:
        if not self.kw("USING"):
            return None
        self.need_kw("TTL")
        days = self.number()
        self.need_kw("DAYS")
        return days

    def alter_table(self) -> AlterTable:
        name = self.name()
        add: list[ColumnDef] = []
        drop: list[str] = []
        ttl_days = None
        if self.at_kw("USING"):
            ttl_days = self.ttl()
        else:
            self.need_op("(")
            while True:
                if self.kw("ADD"):
                    add.append(self.column_def())
                elif self.kw("DROP"):
                    drop.append(self.name())
                else:
                    raise SqlError("ALTER TABLE takes ADD or DROP of a column.")
                if not self.op(","):
                    break
            self.need_op(")")
        return AlterTable(name, tuple(add), tuple(drop), ttl_days)

    def create_index(self) -> CreateIndex:
        if_not_exists = self.if_not_exists()
        name = self.name()
        self.need_kw("ON")
        table = self.name()
        self.need_op("(")
        fields: list[IndexField] = []
        while True:
            column = self.name()
            path = None
            if self.op("."):
                path = self.name()
            index_type = None
            if self.kw("AS"):
                index_type = self.type_spec()
            fields.append(IndexField(column, path, index_type))
            if not self.op(","):
                break
        self.need_op(")")
        return CreateIndex(name, if_not_exists, table, tuple(fields))

    def drop(self, kind: type) -> Any:
        if_exists = self.if_exists()
        name = self.name()
        if kind is DropTable:
            return DropTable(name, if_exists)
        self.need_kw("ON")
        return DropIndex(name, if_exists, self.name())

    def select(self) -> Select:
        fields: tuple[str, ...] | None
        if self.op("*"):
            fields = None
        else:
            fields = tuple(self.name_list())
        self.need_kw("FROM")
        table = self.name()
        where = self.expression() if self.kw("WHERE") else None
        order: list[tuple[str, bool]] = []
        if self.kw("ORDER"):
            self.need_kw("BY")
            while True:
                field_name = self.name()
                descending = self.kw("DESC")
                if not descending:
                    self.kw("ASC")
                order.append((field_name, descending))
                if not self.op(","):
                    break
        limit = self.number() if self.kw("LIMIT") else None
        offset = self.number() if self.kw("OFFSET") else 0
        return Select(table, fields, where, tuple(order), limit, offset)

    def expression(self) -> Any:
        return self._or()

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise SqlError("The condition is nested too deeply.")

    def _or(self) -> Any:
        self._enter()
        items = [self._and()]
        while self.kw("OR"):
            items.append(self._and())
        self.depth -= 1
        return items[0] if len(items) == 1 else Logic("OR", tuple(items))

    def _and(self) -> Any:
        items = [self._not()]
        while self.kw("AND"):
            items.append(self._not())
        return items[0] if len(items) == 1 else Logic("AND", tuple(items))

    def _not(self) -> Any:
        if self.kw("NOT"):
            # Counted like the parentheses, so a long run of NOT cannot recurse past the limit.
            self._enter()
            item = self._not()
            self.depth -= 1
            return Not(item)
        return self._predicate()

    def _predicate(self) -> Any:
        if self.op("("):
            inner = self.expression()
            self.need_op(")")
            return inner
        left = self.operand()
        if self.kw("IS"):
            negated = self.kw("NOT")
            self.need_kw("NULL")
            if not isinstance(left, Field):
                raise SqlError("IS NULL needs a field name.")
            return IsNull(left.name, negated)
        negated = self.kw("NOT")
        if self.kw("IN"):
            self.need_op("(")
            values = [self.literal()]
            while self.op(","):
                values.append(self.literal())
            self.need_op(")")
            if not isinstance(left, Field):
                raise SqlError("IN needs a field name on the left.")
            return InList(left.name, tuple(values), negated)
        if negated:
            raise SqlError("NOT is only allowed before IN here.")
        for symbol in ("<=", ">=", "<>", "!=", "=", "<", ">"):
            if self.op(symbol):
                return Compare("<>" if symbol == "!=" else symbol, left, self.operand())
        raise SqlError("Expected a comparison such as = or <.")

    def operand(self) -> Any:
        token = self.peek()
        if token is not None and token[0] == "var":
            self.pos += 1
            return Var(token[1][1:])
        if (
            token is not None
            and token[0] == "name"
            and token[1].upper() not in ("TRUE", "FALSE", "NULL")
        ):
            return Field(self.name())
        return Literal(self.literal())

    def literal(self) -> Any:
        # One minus sign may stand in front of a number. Nothing more is read here, so the
        # depth of the text cannot make this call recurse.
        negative = self.op("-")
        token = self.peek()
        if token is None:
            raise SqlError("Expected a value.")
        kind, text = token
        self.pos += 1
        if negative:
            if kind != "number":
                raise SqlError("A minus sign is only for numbers.")
            return -_number_text(text)
        if kind == "string":
            return text[1:-1].replace("''", "'")
        if kind == "number":
            return _number_text(text)
        if kind == "name" and text.upper() in ("TRUE", "FALSE", "NULL"):
            return {"TRUE": True, "FALSE": False, "NULL": None}[text.upper()]
        raise SqlError("Expected a value such as a number, a string or TRUE.")


def type_of(text: str) -> TypeSpec:
    """Reads a type written by `type_text`. Raises SqlError for anything else."""
    parser = _Parser(tokenize(text))
    spec = parser.type_spec()
    if parser.peek() is not None:
        raise SqlError("A column type has more text after it.")
    return spec
