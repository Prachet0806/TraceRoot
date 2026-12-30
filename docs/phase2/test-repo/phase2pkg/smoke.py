"""Smoke entry point: raises an uncaught exception in the "traceback" scenario."""

from __future__ import annotations

from phase2pkg import calc, scenario


def load_settings(name: str) -> dict:
    if name == "traceback":
        raise ValueError("phase2 smoke scenario: deliberate traceback")
    return {"total": calc.add(1, 2)}


def main() -> None:
    settings = load_settings(scenario.current())
    print(f"smoke ok: {settings['total']}")


if __name__ == "__main__":
    main()
