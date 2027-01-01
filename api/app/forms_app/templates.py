"""Form apps that are ours: six starting designs for common forms. A team makes one of them and
then changes it. Each design is checked as any design is, when it is made."""

from typing import Any


def question(
    key: str, kind: str, label: str, required: bool = False, **extra: object
) -> dict[str, Any]:
    return {"key": key, "kind": kind, "label": label, "required": required, **extra}


def page(key: str, *questions: dict[str, Any]) -> dict[str, Any]:
    return {"key": key, "title": "", "text": "", "questions": list(questions)}


def choices(*names: str) -> list[dict[str, str]]:
    colours = ["blue", "green", "yellow", "orange", "purple", "pink", "grey"]
    return [
        {"name": name, "colour": colours[number % len(colours)]}
        for number, name in enumerate(names)
    ]


TEMPLATES: list[dict[str, Any]] = [
    {
        "key": "contact",
        "title": "Contact",
        "about": "Write to us. We reply by email.",
        "design": {
            "pages": [
                page(
                    "details",
                    question("your-name", "text", "Your name", True),
                    question("your-email", "email", "Your email", True),
                    question("message", "long_text", "Message", True),
                )
            ],
            "cover": "Write to us and we reply by email.",
            "button": "Send message",
        },
    },
    {
        "key": "event",
        "title": "Sign up for an event",
        "about": "Sign up for an event. Guests are asked only when you are coming.",
        "design": {
            "pages": [
                page(
                    "sign-up",
                    question("your-name", "text", "Your name", True),
                    question("your-email", "email", "Your email", True),
                    question("coming", "yes_no", "Are you coming?", True),
                    question(
                        "guests",
                        "number",
                        "How many people are coming with you?",
                        show_when={"question": "coming", "op": "is", "value": "Yes"},
                    ),
                    question(
                        "food",
                        "choice",
                        "Food",
                        choices=choices("No preference", "Vegetarian", "Vegan"),
                    ),
                )
            ],
            "cover": "Sign up for the event.",
            "button": "Sign up",
        },
    },
    {
        "key": "feedback",
        "title": "Feedback",
        "about": "A score from 0 to 10, and what to do better.",
        "design": {
            "pages": [
                page(
                    "score",
                    question(
                        "recommend",
                        "scale",
                        "How likely are you to recommend us? 0 is not at all, 10 is very likely.",
                        True,
                    ),
                    question("better", "long_text", "What could we do better?"),
                )
            ],
            "cover": "Tell us how we did.",
            "button": "Send feedback",
        },
    },
    {
        "key": "job",
        "title": "Job application",
        "about": "Your details, why you want the job, and your skills.",
        "design": {
            "pages": [
                page(
                    "you",
                    question("your-name", "text", "Your name", True),
                    question("your-email", "email", "Your email", True),
                    question("link", "url", "A link to your work"),
                    question("why", "long_text", "Why this job?", True),
                    question("start", "date", "When could you start?"),
                    question(
                        "skills",
                        "choices",
                        "Skills",
                        choices=choices("Python", "SQL", "Design", "Sales"),
                    ),
                )
            ],
            "cover": "Apply for the job.",
            "button": "Apply",
        },
    },
    {
        "key": "order",
        "title": "Order",
        "about": "Name, email, what to send and where to send it.",
        "design": {
            "pages": [
                page(
                    "order",
                    question("customer", "text", "Your name", True),
                    question("customer-email", "email", "Your email", True),
                    question(
                        "size", "choice", "Size", True, choices=choices("Small", "Medium", "Large")
                    ),
                    question("quantity", "number", "How many?", True),
                    question("address", "long_text", "Delivery address", True),
                    question("gift", "yes_no", "Gift wrap?"),
                )
            ],
            "cover": "Place your order.",
            "button": "Place order",
        },
    },
    {
        "key": "quiz",
        "title": "Quiz",
        "about": "Three questions with a score. The right answers can be shown at the end.",
        "design": {
            "pages": [
                page(
                    "quiz",
                    question("player", "text", "Your name"),
                    question(
                        "capital",
                        "choice",
                        "What is the capital of France?",
                        choices=choices("Paris", "Lyon", "Nice"),
                        correct="Paris",
                    ),
                    question(
                        "sum",
                        "choice",
                        "What is 2 + 2?",
                        choices=choices("3", "4", "5"),
                        correct="4",
                    ),
                    question("water", "yes_no", "Is water wet?", correct="Yes"),
                )
            ],
            "quiz": True,
            "quiz_answers": True,
            "button": "Send answers",
        },
    },
]


def template_named(key: str) -> dict[str, Any] | None:
    return next((template for template in TEMPLATES if template["key"] == key), None)
