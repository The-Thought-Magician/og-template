"""`python -m app.mailserver ...` runs the owner's commands for domains, mailboxes and aliases.

See cli.py for the commands. The listeners start from the app, not from this command.
"""

import sys

from app.mailserver.cli import main

sys.exit(main(sys.argv[1:]))
