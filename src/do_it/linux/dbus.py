"""Tiny jeepney helper shared by the portal and AT-SPI clients."""
from __future__ import annotations


def call(conn, msg, timeout: float = 5.0) -> tuple:
    """Send a method call and return the reply body; D-Bus errors raise
    jeepney.DBusErrorResponse."""
    from jeepney.wrappers import unwrap_msg

    return unwrap_msg(conn.send_and_get_reply(msg, timeout=timeout))
