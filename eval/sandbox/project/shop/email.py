"""Emails sent to customers."""

import smtplib


def order_confirmation(name: str, order_id: int) -> str:
    return f"Hello {name}, we received your order {order_id}."


def send_email(address: str, body: str, host: str = "localhost") -> None:
    with smtplib.SMTP(host) as server:
        server.sendmail("shop@example.com", [address], body)
