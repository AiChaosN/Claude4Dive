"""Start Claude4dive: python run.py        (python run.py --check to test the API setup)"""
import sys

if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):  # never crash on a character the console can't show
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    if "--check" in sys.argv:
        from claude4dive.check import main as check

        sys.exit(check())
    from claude4dive.server import main

    main()
