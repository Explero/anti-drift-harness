import sys

from .launch import runner

if __name__ == "__main__":
    raise SystemExit(runner(sys.argv[1]) or 0)
