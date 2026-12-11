"""Run all tables, then all figures, with one shared set of computations.

Usage: python -m analysis.run --state michigan
"""
import argparse

from . import figures, stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="michigan")
    c = stats.run(ap.parse_args().state)
    figures.main(c)


if __name__ == "__main__":
    main()
