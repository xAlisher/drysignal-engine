"""drysignal [--show DIR] run|seed|fetch|site|serve [DATE] [PORT]

The show folder is --show DIR, else $DRYSIGNAL_SHOW, else the current directory."""
import os, sys

COMMANDS = ("run", "seed", "fetch", "site", "serve")


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if "--show" in args:
        i = args.index("--show")
        if i + 1 >= len(args):
            raise SystemExit("--show needs a folder")
        os.environ["DRYSIGNAL_SHOW"] = args[i + 1]
        del args[i:i + 2]
    if any(a in ("-h", "--help") for a in args) or (args and args[0] not in COMMANDS):
        print(__doc__.strip())
        raise SystemExit(0 if args and args[0] in ("-h", "--help") else 2)
    from . import pipeline  # imported only now: it reads the show folder's config on import
    pipeline.main(args)
