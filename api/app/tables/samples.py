"""Six book templates of ours, kept in code. A book made from one is built by book_make.py.

Words in these samples are the titles that a person sees, so they are resolved to ids when the
book is made:
- a link or a lookup names a column by its title, and a rollup names its link by the title it has
  in that table;
- a choice cell names a choice, and a link cell names rows by the title of their name column;
- a date cell is a number of days from the day the book is made (negative for the past);
- a formula is written with titles, as typed, in braces.
"""

from typing import Any, NotRequired, TypedDict


class SampleColumn(TypedDict):
    title: str
    kind: str
    options: NotRequired[dict[str, Any]]


class SampleView(TypedDict):
    title: str
    kind: str
    options: dict[str, Any]


class SampleTable(TypedDict):
    title: str
    columns: tuple[SampleColumn, ...]
    views: tuple[SampleView, ...]
    rows: tuple[dict[str, Any], ...]


class SampleField(TypedDict):
    column: str
    label: str
    help: NotRequired[str]
    required: NotRequired[bool]


class SampleForm(TypedDict):
    table: str
    title: str
    about: str
    fields: tuple[SampleField, ...]


class Sample(TypedDict):
    key: str
    title: str
    about: str
    colour: str
    tables: tuple[SampleTable, ...]
    forms: tuple[SampleForm, ...]


def choices(*pairs: tuple[str, str]) -> dict[str, Any]:
    """Choices given as (name, colour), for a choice or choices column."""
    return {"choices": [{"name": name, "colour": colour} for name, colour in pairs]}


def plain(title: str, kind: str = "text", options: dict[str, Any] | None = None) -> SampleColumn:
    return {"title": title, "kind": kind, "options": options or {}}


OURS: tuple[Sample, ...] = (
    {
        "key": "stock-list",
        "title": "Stock list",
        "about": "Keep what you have, what it costs, and when to order more.",
        "colour": "green",
        "tables": (
            {
                "title": "Stock",
                "columns": (
                    plain("Name"),
                    {
                        "title": "Category",
                        "kind": "choice",
                        "options": choices(
                            ("Food", "green"), ("Drink", "blue"), ("Supplies", "grey")
                        ),
                    },
                    plain("Quantity", "number"),
                    plain("Reorder at", "number"),
                    plain("Unit price", "number", options={"decimals": 2, "sign": "$"}),
                    plain("Supplier"),
                    {
                        "title": "Value",
                        "kind": "formula",
                        "options": {"formula": "{Quantity} * {Unit price}"},
                    },
                    {
                        "title": "Status",
                        "kind": "formula",
                        "options": {
                            "formula": 'IF({Quantity} <= {Reorder at}, "Order more", "In stock")'
                        },
                    },
                ),
                "views": (
                    {
                        "title": "By quantity",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Quantity", "dir": "asc"}]},
                    },
                    {"title": "By category", "kind": "board", "options": {"by": "Category"}},
                ),
                "rows": (
                    {
                        "Name": "Coffee beans",
                        "Category": "Drink",
                        "Quantity": 12,
                        "Reorder at": 5,
                        "Unit price": "18.50",
                        "Supplier": "Bean Co",
                    },
                    {
                        "Name": "Paper cups",
                        "Category": "Supplies",
                        "Quantity": 40,
                        "Reorder at": 50,
                        "Unit price": "0.12",
                        "Supplier": "Pack Ltd",
                    },
                    {
                        "Name": "Oat milk",
                        "Category": "Drink",
                        "Quantity": 3,
                        "Reorder at": 6,
                        "Unit price": "1.40",
                        "Supplier": "Dairy Farm",
                    },
                    {
                        "Name": "Sugar",
                        "Category": "Food",
                        "Quantity": 8,
                        "Reorder at": 4,
                        "Unit price": "0.90",
                        "Supplier": "Pantry Co",
                    },
                ),
            },
        ),
        "forms": (),
    },
    {
        "key": "clients",
        "title": "Clients",
        "about": "Keep each client with its status, its value and its contact.",
        "colour": "blue",
        "tables": (
            {
                "title": "Contacts",
                "columns": (
                    plain("Name"),
                    plain("Email", "email"),
                    plain("Phone", "phone"),
                    {
                        "title": "Clients count",
                        "kind": "rollup",
                        "options": {"link": "Clients", "count": "count"},
                    },
                ),
                "views": (
                    {
                        "title": "All contacts",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Name", "dir": "asc"}]},
                    },
                ),
                "rows": (
                    {"Name": "Ana Ruiz", "Email": "ana@example.com", "Phone": "+44 20 7946 0101"},
                    {"Name": "Ben Okafor", "Email": "ben@example.com", "Phone": "+44 20 7946 0102"},
                    {"Name": "Chen Wei", "Email": "chen@example.com"},
                ),
            },
            {
                "title": "Clients",
                "columns": (
                    plain("Name"),
                    {
                        "title": "Status",
                        "kind": "choice",
                        "options": choices(
                            ("Lead", "blue"),
                            ("Active", "green"),
                            ("Paused", "yellow"),
                            ("Done", "grey"),
                        ),
                    },
                    plain("Started", "date"),
                    plain("Value", "number", options={"decimals": 0, "sign": "$"}),
                    {"title": "Contact", "kind": "link", "options": {"table": "Contacts"}},
                    {
                        "title": "Contact email",
                        "kind": "lookup",
                        "options": {"link": "Contact", "column": "Email"},
                    },
                ),
                "views": (
                    {"title": "By status", "kind": "board", "options": {"by": "Status"}},
                    {
                        "title": "Newest first",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Started", "dir": "desc"}]},
                    },
                ),
                "rows": (
                    {
                        "Name": "Acme Ltd",
                        "Status": "Active",
                        "Started": -40,
                        "Value": 1200,
                        "Contact": ["Ana Ruiz"],
                    },
                    {
                        "Name": "Brightside",
                        "Status": "Lead",
                        "Started": -3,
                        "Value": 800,
                        "Contact": ["Ben Okafor"],
                    },
                    {
                        "Name": "Cedar Studio",
                        "Status": "Paused",
                        "Started": -90,
                        "Value": 450,
                        "Contact": ["Ana Ruiz"],
                    },
                ),
            },
        ),
        "forms": (),
    },
    {
        "key": "spending",
        "title": "Spending",
        "about": "Write down what you spend, and see each month and each kind of spending.",
        "colour": "orange",
        "tables": (
            {
                "title": "Spending",
                "columns": (
                    plain("Name"),
                    plain("Date", "date"),
                    {
                        "title": "Category",
                        "kind": "choice",
                        "options": choices(
                            ("Food", "green"), ("Travel", "blue"), ("Bills", "red"), ("Fun", "pink")
                        ),
                    },
                    plain("Amount", "number", options={"decimals": 2, "sign": "$"}),
                    {
                        "title": "Size",
                        "kind": "formula",
                        "options": {"formula": 'IF({Amount} > 100, "Big", "Small")'},
                    },
                ),
                "views": (
                    {
                        "title": "Newest first",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Date", "dir": "desc"}]},
                    },
                    {
                        "title": "By month",
                        "kind": "chart",
                        "options": {
                            "chart": "bar",
                            "measure": "sum",
                            "column": "Amount",
                            "by": "Date",
                            "step": "month",
                        },
                    },
                    {
                        "title": "By category",
                        "kind": "chart",
                        "options": {"chart": "pie", "measure": "count", "by": "Category"},
                    },
                ),
                "rows": (
                    {"Name": "Groceries", "Date": -2, "Category": "Food", "Amount": "86.40"},
                    {"Name": "Train ticket", "Date": -10, "Category": "Travel", "Amount": "42.00"},
                    {"Name": "Electricity", "Date": -20, "Category": "Bills", "Amount": "120.75"},
                    {"Name": "Cinema", "Date": -25, "Category": "Fun", "Amount": "18.00"},
                    {"Name": "Groceries", "Date": -35, "Category": "Food", "Amount": "91.10"},
                    {"Name": "Rent", "Date": -40, "Category": "Bills", "Amount": "950.00"},
                ),
            },
        ),
        "forms": (),
    },
    {
        "key": "content-plan",
        "title": "Content plan",
        "about": "Plan posts by stage, and see the day each one goes out on a calendar.",
        "colour": "purple",
        "tables": (
            {
                "title": "Posts",
                "columns": (
                    plain("Title"),
                    {
                        "title": "Stage",
                        "kind": "choice",
                        "options": choices(
                            ("Idea", "grey"),
                            ("Writing", "yellow"),
                            ("Ready", "blue"),
                            ("Published", "green"),
                        ),
                    },
                    {
                        "title": "Channel",
                        "kind": "choice",
                        "options": choices(
                            ("Blog", "orange"), ("Social", "pink"), ("Newsletter", "purple")
                        ),
                    },
                    plain("Publish on", "date"),
                    plain("Words", "number"),
                ),
                "views": (
                    {"title": "Stages", "kind": "board", "options": {"by": "Stage"}},
                    {"title": "Calendar", "kind": "calendar", "options": {"date": "Publish on"}},
                    {
                        "title": "By date",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Publish on", "dir": "asc"}]},
                    },
                ),
                "rows": (
                    {
                        "Title": "How to start",
                        "Stage": "Writing",
                        "Channel": "Blog",
                        "Publish on": 7,
                        "Words": 800,
                    },
                    {
                        "Title": "Launch teaser",
                        "Stage": "Idea",
                        "Channel": "Social",
                        "Publish on": 14,
                    },
                    {
                        "Title": "Newsletter 12",
                        "Stage": "Ready",
                        "Channel": "Newsletter",
                        "Publish on": 3,
                        "Words": 350,
                    },
                    {
                        "Title": "Last month's review",
                        "Stage": "Published",
                        "Channel": "Blog",
                        "Publish on": -5,
                        "Words": 1200,
                    },
                ),
            },
        ),
        "forms": (),
    },
    {
        "key": "habits",
        "title": "Habits",
        "about": "Log each habit by the day, and count how often you kept it.",
        "colour": "red",
        "tables": (
            {
                "title": "Habits",
                "columns": (
                    plain("Name"),
                    plain("Goal", "number"),
                    {
                        "title": "Days logged",
                        "kind": "rollup",
                        "options": {"link": "Log", "count": "count"},
                    },
                ),
                "views": (
                    {
                        "title": "All habits",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Name", "dir": "asc"}]},
                    },
                ),
                "rows": (
                    {"Name": "Read 20 minutes", "Goal": 5},
                    {"Name": "Walk", "Goal": 3},
                    {"Name": "Drink water", "Goal": 8},
                ),
            },
            {
                "title": "Log",
                "columns": (
                    plain("Day", "date"),
                    {"title": "Habit", "kind": "link", "options": {"table": "Habits"}},
                    plain("Done", "checkbox"),
                    {
                        "title": "Habit goal",
                        "kind": "lookup",
                        "options": {"link": "Habit", "column": "Goal"},
                    },
                ),
                "views": (
                    {
                        "title": "Newest first",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Day", "dir": "desc"}]},
                    },
                    {"title": "Calendar", "kind": "calendar", "options": {"date": "Day"}},
                ),
                "rows": (
                    {"Day": -1, "Habit": ["Read 20 minutes"], "Done": True},
                    {"Day": -2, "Habit": ["Walk"], "Done": True},
                    {"Day": 0, "Habit": ["Drink water"]},
                ),
            },
        ),
        "forms": (),
    },
    {
        "key": "events",
        "title": "Events",
        "about": "Plan events, and take sign-ups from guests with a form.",
        "colour": "yellow",
        "tables": (
            {
                "title": "Events",
                "columns": (
                    plain("Name"),
                    plain("Date", "date"),
                    plain("Place"),
                    {
                        "title": "Status",
                        "kind": "choice",
                        "options": choices(
                            ("Planned", "blue"), ("Booked", "green"), ("Done", "grey")
                        ),
                    },
                    {
                        "title": "Guest count",
                        "kind": "rollup",
                        "options": {"link": "Guests", "count": "count"},
                    },
                ),
                "views": (
                    {
                        "title": "Upcoming",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Date", "dir": "asc"}]},
                    },
                    {"title": "Calendar", "kind": "calendar", "options": {"date": "Date"}},
                ),
                "rows": (
                    {
                        "Name": "Spring meetup",
                        "Date": 30,
                        "Place": "Library room 2",
                        "Status": "Booked",
                    },
                    {
                        "Name": "Talk on tables",
                        "Date": 60,
                        "Place": "Town Hall",
                        "Status": "Planned",
                    },
                    {"Name": "Summer party", "Date": -120, "Place": "Garden", "Status": "Done"},
                ),
            },
            {
                "title": "Guests",
                "columns": (
                    plain("Name"),
                    plain("Coming", "checkbox"),
                    {
                        "title": "Diet",
                        "kind": "choice",
                        "options": choices(
                            ("Vegetarian", "green"), ("Vegan", "yellow"), ("Anything", "blue")
                        ),
                    },
                    {"title": "Event", "kind": "link", "options": {"table": "Events"}},
                ),
                "views": ({"title": "By diet", "kind": "board", "options": {"by": "Diet"}},),
                "rows": (
                    {
                        "Name": "Ana Ruiz",
                        "Coming": True,
                        "Diet": "Vegetarian",
                        "Event": ["Spring meetup"],
                    },
                    {
                        "Name": "Ben Okafor",
                        "Coming": True,
                        "Diet": "Anything",
                        "Event": ["Spring meetup"],
                    },
                    {"Name": "Chen Wei", "Diet": "Vegan", "Event": ["Talk on tables"]},
                ),
            },
        ),
        "forms": (
            {
                "table": "Guests",
                "title": "Sign up",
                "about": "Tell us if you are coming.",
                "fields": (
                    {"column": "Name", "label": "Your name", "required": True},
                    {"column": "Coming", "label": "I am coming"},
                    {"column": "Diet", "label": "Food you eat", "help": "Pick the one that fits."},
                ),
            },
        ),
    },
)
