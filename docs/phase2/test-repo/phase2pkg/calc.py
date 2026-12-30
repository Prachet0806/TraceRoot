"""Tiny functions under test."""


def add(left: int, right: int) -> int:
    return left + right


def describe(value: int) -> dict:
    return {"value": value, "parity": "even" if value % 2 == 0 else "odd"}
