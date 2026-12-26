# Starting contract

Names are examples; use the project's own style (REST, GraphQL, RPC, server actions).
Leave out what the project does not need, such as the source list when there is one fixed source.

## Operations

| Operation | Input | Result | Failures to define |
|---|---|---|---|
| List sources | | sources | signed out |
| Create insight | source id, field values | insight | unknown source, bad input, limit reached, source failed, AI failed, AI not set up |
| List insights | | newest first, with a maximum | signed out |
| Read insight | id | insight with its messages | not found (also when it is someone else's) |
| Ask | insight id, question | stream of text, then the saved pair or one error | the same as create |
| Read account | | plan, used today, limit | signed out |
| Start checkout, open billing | | address to visit | already paid, no billing account, payments not set up |
| Payment message | signed raw body | accepted | bad signature |

## Shapes

```
Source    id, name, description, fields[name, label, placeholder], suggestions[], notice?
Snapshot  title, source name, source address, fetched at, facts[key, label, value, unit?]
Report    summary, findings[title, detail, evidence[fact key]]
Message   id, role, content, created at
Insight   id, source id, title, created at, snapshot, report, messages[]
```

Every failure has the same shape and holds one plain sentence that is safe to show.

## Storage

The snapshot and the report are documents: use a JSON column in a relational database, an embedded document in a document database, or a serialized value elsewhere.
Keep these guarantees whatever the database is.

| Guarantee | Relational | Document | Key-value |
|---|---|---|---|
| Emails are unique | unique constraint | unique index | conditional put |
| Usage never passes the limit | upsert with a condition, return the row | update with `used < limit` in the filter; a duplicate key error on the upsert means retry once, then refuse | conditional increment |
| A question and answer are saved together | transaction | one push of both messages | one write or a transaction |
| Two answers at once keep their pairs | sequence column, pair written together | one push of both | version check |

An embedded chat grows with use: check the database's document size limit, and move messages to their own collection when they can reach it.

## Stream

Any number of `text` events, then exactly one `done` or `error`.
A stream that ends without either is a failure the UI must show.
Readers must cope with events, line endings and multi-byte characters split across chunks.
