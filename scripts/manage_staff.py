"""Staff accounts from the command line (works on SQLite and PostgreSQL via DATABASE_URL).

    python scripts/manage_staff.py list
    python scripts/manage_staff.py create meera --role owner      # asks for the password
    python scripts/manage_staff.py reset-password meera           # also signs meera out everywhere
    python scripts/manage_staff.py disable ravi

Use it to recover when the only owner forgets their password.
"""
import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.core.database import get_connection, initialize_database  # noqa: E402
from backend.services import auth  # noqa: E402


def ask_password():
    first = getpass.getpass("New password (10+ characters): ")
    if first != getpass.getpass("Repeat it: "):
        sys.exit("The passwords don't match.")
    return first


def staff_id(username):
    with get_connection() as conn:
        row = conn.execute("SELECT id FROM staff_users WHERE username=?", (username.strip().lower(),)).fetchone()
    if not row:
        sys.exit(f"No staff account called {username}.")
    return row["id"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    create = sub.add_parser("create"); create.add_argument("username"); create.add_argument("--role", default="staff", choices=auth.ROLES)
    reset = sub.add_parser("reset-password"); reset.add_argument("username")
    for name in ("disable", "enable"):
        sub.add_parser(name).add_argument("username")
    args = parser.parse_args()
    initialize_database()
    try:
        if args.command == "list":
            for s in auth.list_staff():
                print(f"{s['username']:<20} {s['role']:<6} {'active' if s['active'] else 'disabled':<9} last sign-in: {s['last_login_at'] or 'never'}")
        elif args.command == "create":
            s = auth.create_staff(args.username, ask_password(), args.role)
            print(f"Created {s['username']} ({s['role']}).")
        elif args.command == "reset-password":
            sid = staff_id(args.username)
            password = ask_password()
            auth.check_password_rules(password)
            with get_connection() as conn:     # direct: works even for the last owner, and re-enables the account
                conn.execute("UPDATE staff_users SET password_hash=?, active=1 WHERE id=?", (auth.hash_password(password), sid))
            auth.end_all_sessions("staff", sid)
            print("Password changed; old sessions signed out.")
        else:
            sid = staff_id(args.username)
            auth.update_staff(sid, acting_id=-1, active=int(args.command == "enable"))
            print(f"{args.username} {args.command}d.")
    except auth.AuthError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
