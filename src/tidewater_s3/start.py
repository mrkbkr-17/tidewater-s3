"""Where the tw-s3 command starts: the two things asked most often, answered before anything heavy is loaded.

`tw-s3 --version` needs the version and nothing else. `tw-s3 --help` and `tw-s3 COMMAND --help` need the command
line's own words (cli_parser.py) and nothing else. Every other command line goes to cli.py as before, which loads the
whole tool. On a slow machine that loading is most of the wait;
tests/test_start_speed.py keeps the two light.

Both are written as cli.main writes: readable in any locale, and a reader that went away or a full disk is handled
as for every command (plain_term.py).
"""

from __future__ import annotations

import sys
from typing import Sequence

FAILED = 1      # cli.EXIT_FAILED, which is not loaded here (a test holds the two together)


def main(argv: Sequence[str] | None = None) -> int:
    """The tw-s3 command. --version and --help are answered here, without loading the rest; all else goes to cli.main."""
    words = list(sys.argv[1:] if argv is None else argv)
    asked = words[:words.index("--")] if "--" in words else words
    if words == ["--version"] or "-h" in asked or "--help" in asked:
        from . import plain_term as TERM
        out, err = TERM.Kept(sys.stdout), TERM.Kept(sys.stderr)
        if words == ["--version"]:      # as argparse answers it: one line on standard output, exit 0
            from . import __version__
            out.write(f"tw-s3 {__version__}\n")
            return TERM.finish(0, out, err, FAILED)
        from .cli_parser import UsageError, _parser
        try:
            _parser().parse_args(words)     # prints the help and ends here
        except UsageError:
            pass    # wrong before the help was reached: answered below, as any wrong command line
        except SystemExit as e:
            if e.code is None or isinstance(e.code, int):
                e.code = TERM.finish(e.code or 0, out, err, FAILED)
            raise
    from .cli import main as run
    return run(argv)
