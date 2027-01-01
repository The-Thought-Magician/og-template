"""The CRM book: People, Companies and Deals, made by book_make.make_book like our templates.

The roles name the tables and columns that have a meaning. They are stored in crm_books.roles,
so a CRM can be found again even after its columns are renamed.
"""

from app.tables.samples import Sample, choices, plain

STAGES = ("New", "Talking", "Offer", "Won", "Lost")
OPEN_STAGES = ("New", "Talking", "Offer")
# The chance of a deal closing in each stage, in per cent, until an owner sets others.
CHANCES = {"New": 10, "Talking": 30, "Offer": 60, "Won": 100, "Lost": 0}
STALE_DAYS = 14
BOOK_COLOUR = "blue"

TABLE_ROLES = {"People": "people", "Companies": "companies", "Deals": "deals"}
COLUMN_ROLES = {
    ("People", "Name"): "people.name",
    ("People", "Email"): "people.email",
    ("People", "Phone"): "people.phone",
    ("People", "Company"): "people.company",
    ("People", "Owner"): "people.owner",
    ("Companies", "Name"): "companies.name",
    ("Companies", "Site"): "companies.site",
    ("Companies", "Owner"): "companies.owner",
    ("Deals", "Title"): "deals.title",
    ("Deals", "Company"): "deals.company",
    ("Deals", "People"): "deals.people",
    ("Deals", "Stage"): "deals.stage",
    ("Deals", "Value"): "deals.value",
    ("Deals", "Close day"): "deals.close_day",
    ("Deals", "Owner"): "deals.owner",
    ("Deals", "Lost because"): "deals.lost_because",
}


def crm_sample(decimals: int, sign: str) -> Sample:
    """The three tables of a CRM. The value of a deal is shown with the currency's decimals."""
    return {
        "key": "crm",
        "title": "CRM",
        "about": "People, companies and deals, with notes, tasks and a pipeline.",
        "tables": (
            {
                "title": "People",
                "columns": (
                    plain("Name"),
                    plain("Email", "email"),
                    plain("Phone", "phone"),
                    {"title": "Company", "kind": "link", "options": {"table": "Companies"}},
                    plain("Role"),
                    plain("Owner", "person"),
                    plain("Tags", "choices", choices(("Buyer", "blue"), ("Partner", "green"))),
                ),
                "views": (
                    {
                        "title": "All people",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Name", "dir": "asc"}]},
                    },
                ),
                "rows": (),
            },
            {
                "title": "Companies",
                "columns": (
                    plain("Name"),
                    plain("Site", "url"),
                    plain(
                        "Size",
                        "choice",
                        choices(
                            ("1 to 10", "grey"),
                            ("11 to 50", "blue"),
                            ("51 to 200", "green"),
                            ("More than 200", "yellow"),
                        ),
                    ),
                    plain("Owner", "person"),
                ),
                "views": (
                    {
                        "title": "All companies",
                        "kind": "grid",
                        "options": {"sort": [{"column": "Name", "dir": "asc"}]},
                    },
                ),
                "rows": (),
            },
            {
                "title": "Deals",
                "columns": (
                    plain("Title"),
                    {"title": "Company", "kind": "link", "options": {"table": "Companies"}},
                    {"title": "People", "kind": "link", "options": {"table": "People"}},
                    plain(
                        "Stage",
                        "choice",
                        choices(
                            ("New", "grey"),
                            ("Talking", "blue"),
                            ("Offer", "yellow"),
                            ("Won", "green"),
                            ("Lost", "red"),
                        ),
                    ),
                    plain("Value", "number", {"decimals": decimals, "sign": sign}),
                    plain("Close day", "date"),
                    plain("Owner", "person"),
                    plain("Lost because"),
                ),
                "views": ({"title": "Pipeline", "kind": "board", "options": {"by": "Stage"}},),
                "rows": (),
            },
        ),
        "forms": (),
    }
