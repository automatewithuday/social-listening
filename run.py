"""Entry for Trigger.dev's python.runScript: `python run.py --brand inboxkit tick`. Locally use `python -m listening`."""
import sys

from listening.__main__ import main

sys.exit(main(sys.argv[1:]))
