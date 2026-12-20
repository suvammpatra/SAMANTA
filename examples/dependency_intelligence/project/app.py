"""A small service that uses tinyhttp; SAMANTA analyses it without running it."""

import tinyhttp


def health() -> int:
    return tinyhttp.get("https://inventory.example/health", timeout=2).status


def submit(order: dict) -> dict:
    with tinyhttp.Session() as session:
        response = session.post("https://orders.example/orders", data=order, timeout=5)
        return response.json()


def plugin(name: str):
    return getattr(tinyhttp, name)  # computed name: reported as unresolved, not guessed
