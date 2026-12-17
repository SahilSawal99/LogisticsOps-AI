"""
Mint an API key for one operator.

    python -m scripts.mint_api_key dana.reed approver

Prints the secret once -- it is not stored anywhere and cannot be recovered --
and the line to paste into API_KEYS in .env. Only the digest is ever written to
configuration, so losing the secret means minting a new one, which is the
property we want.
"""

from __future__ import annotations

import argparse
import secrets
import sys

from app.auth import Role, hash_key


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="the operator this key identifies, e.g. dana.reed")
    parser.add_argument(
        "role",
        nargs="?",
        default="viewer",
        help="viewer (read), approver (decide approvals), admin (manage documents)",
    )
    args = parser.parse_args()

    try:
        role = Role.parse(args.role)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if ":" in args.name or "," in args.name:
        print("error: the operator name cannot contain ':' or ','", file=sys.stderr)
        return 2

    # 32 bytes of CSPRNG output. The prefix is a convention that makes the
    # string greppable in a leaked file and recognisable in a secret scanner.
    secret = f"lta_{secrets.token_urlsafe(32)}"

    print()
    print("  Secret key (shown once, store it in your password manager):")
    print(f"    {secret}")
    print()
    print("  Add this to API_KEYS in backend/.env (comma-separate multiple entries):")
    print(f"    {hash_key(secret)}:{args.name}:{role.name.lower()}")
    print()
    print("  Use it as:  curl -H 'X-API-Key: <secret>' http://localhost:8000/api/tickets")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
