"""Start the hardware application from a source checkout."""
from .release import _run_event_loop, main


if __name__ == "__main__":
    raise SystemExit(main())
