"""`python -m app.cloud` serves; the other commands are for the owner.

python -m app.cloud key add --queues app- --groups app-
python -m app.cloud queues
python -m app.cloud peek orders-dead
python -m app.cloud redrive orders-dead
"""

import asyncio
import sys

from app.cloud.commands import main

if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
