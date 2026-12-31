"""Secure CLI for SMTP and HTTPS webhook notification settings."""

import argparse
import getpass
from urllib.parse import urlsplit

import keyring

SERVICE = "TRIPPIE_AI_STUDIO"
ALLOWED = {
    "smtp_host", "smtp_port", "smtp_username", "smtp_password",
    "smtp_from", "smtp_to", "webhook_url", "webhook_token",
}


def set_secret(name, value):
    if name not in ALLOWED:
        raise ValueError("Unsupported notification setting.")
    value = str(value or "").strip()
    if not value:
        raise ValueError("Value cannot be empty.")
    if name == "smtp_port":
        port = int(value)
        if not 1 <= port <= 65535:
            raise ValueError("SMTP port is invalid.")
    if name == "webhook_url":
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Webhook URL must use HTTPS.")
    keyring.set_password(SERVICE, f"notification:{name}", value)
    if keyring.get_password(SERVICE, f"notification:{name}") != value:
        raise RuntimeError("Could not verify setting in OS keyring.")
    return True


def delete_secret(name):
    if name not in ALLOWED:
        raise ValueError("Unsupported notification setting.")
    key = f"notification:{name}"
    if keyring.get_password(SERVICE, key) is not None:
        keyring.delete_password(SERVICE, key)


def main():
    parser = argparse.ArgumentParser(
        description="Store notification credentials securely in the OS keyring."
    )
    parser.add_argument("action", choices=("set", "delete", "status"))
    parser.add_argument("name", nargs="?", choices=sorted(ALLOWED))
    args = parser.parse_args()
    if args.action == "status":
        for name in sorted(ALLOWED):
            print(f"{name}: {'configured' if keyring.get_password(SERVICE, f'notification:{name}') else 'not configured'}")
        return
    if not args.name:
        parser.error("set/delete require a setting name.")
    if args.action == "set":
        value = getpass.getpass(f"Enter {args.name}: ")
        set_secret(args.name, value)
        print(f"Saved {args.name} in the OS keyring.")
    else:
        delete_secret(args.name)
        print(f"Deleted {args.name} from the OS keyring.")


if __name__ == "__main__":
    main()
