"""Secure storage and CLI setup for social platform credentials.

Secrets are stored in the operating-system keyring, never in SQLite or source.
Run: python -m studio.social_credentials set youtube access_token
"""

import argparse
import getpass

import keyring

SERVICE = "TRIPPIE_AI_STUDIO"
ALLOWED = {
    "youtube": {"access_token", "refresh_token", "client_id", "client_secret", "privacy"},
    "tiktok": {"access_token", "open_id"},
    "instagram": {"access_token", "user_id", "graph_version", "public_media_base_url"},
    "facebook": {"access_token", "page_id", "graph_version", "public_media_base_url"},
}


def _username(platform, name):
    if platform not in ALLOWED or name not in ALLOWED[platform]:
        raise ValueError("Unsupported platform credential name.")
    return f"social:{platform}:{name}"


def set_secret(platform, name, value):
    value = str(value or "").strip()
    if not value:
        raise ValueError("Credential value cannot be empty.")
    keyring.set_password(SERVICE, _username(platform, name), value)
    if keyring.get_password(SERVICE, _username(platform, name)) != value:
        raise RuntimeError("Could not verify credential in OS keyring.")
    return True


def get_secret(platform, name):
    return keyring.get_password(SERVICE, _username(platform, name))


def delete_secret(platform, name):
    username = _username(platform, name)
    if keyring.get_password(SERVICE, username) is not None:
        keyring.delete_password(SERVICE, username)


def connection_status():
    result = {}
    required = {
        "youtube": ("access_token", "refresh_token", "client_id", "client_secret"),
        "tiktok": ("access_token", "open_id"),
        "instagram": ("access_token", "user_id"),
        "facebook": ("access_token", "page_id"),
    }
    for platform, names in required.items():
        present = {name: bool(get_secret(platform, name)) for name in names}
        if platform == "youtube":
            configured = bool(present["access_token"]) or all(
                present[name] for name in ("refresh_token", "client_id", "client_secret")
            )
        else:
            configured = all(present.values())
        result[platform] = {
            "configured": configured,
            "credentials": present,
        }
    return result


def main():
    parser = argparse.ArgumentParser(description="Store a social platform secret in the OS keyring.")
    parser.add_argument("action", choices=("set", "delete", "status"))
    parser.add_argument("platform", nargs="?", choices=tuple(ALLOWED))
    parser.add_argument("name", nargs="?")
    args = parser.parse_args()
    if args.action == "status":
        for platform, status in connection_status().items():
            print(f"{platform}: {'configured' if status['configured'] else 'incomplete'}")
        return
    if not args.platform or not args.name:
        parser.error("set/delete require a platform and credential name.")
    _username(args.platform, args.name)
    if args.action == "set":
        value = getpass.getpass(f"Enter {args.platform} {args.name}: ")
        set_secret(args.platform, args.name, value)
        print(f"Saved {args.platform} {args.name} in the OS keyring.")
    else:
        delete_secret(args.platform, args.name)
        print(f"Deleted {args.platform} {args.name} from the OS keyring.")


if __name__ == "__main__":
    main()
