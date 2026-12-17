"""Sign in to Zwift once so the bridge can unlock the left puck.

    python -m clickbridge.zwift_login            # asks for email and password
    python -m clickbridge.zwift_login --logout   # deletes the stored session

In Docker:  docker compose run --rm clickbridge python -m clickbridge.zwift_login

Only a session token is stored (ZWIFT_TOKEN_FILE, default ./zwift-token.json);
the password is sent to Zwift once and never saved.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from .zwift_unlock import SignInRejected, UnlockError, ZwiftUnlock, token_file_from_env


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--logout", action="store_true", help="delete the stored Zwift session")
    args = parser.parse_args()
    token_file = token_file_from_env()

    if args.logout:
        try:
            token_file.unlink()
            print(f"Signed out: deleted {token_file}")
        except FileNotFoundError:
            print(f"Not signed in ({token_file} does not exist)")
        return

    email = input("Zwift email: ").strip()
    password = getpass.getpass("Zwift password (not stored): ")
    try:
        asyncio.run(ZwiftUnlock(token_file).login(email, password))
    except SignInRejected:
        sys.exit("Zwift rejected the email or password.")
    except UnlockError as e:
        sys.exit(f"Sign-in failed: {e}")
    print(f"Signed in. Session stored in {token_file}; the left puck will be unlocked via Zwift.")
    print("Restart the bridge to pick it up.")


if __name__ == "__main__":
    main()
