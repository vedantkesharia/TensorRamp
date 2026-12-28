"""Commands for the console on the machine that holds the database. Whoever can run them can already change every row, so they ask for
no login. They create the first administrator, help somebody who is locked out, and approve where jobs from the console may run.
"""
import argparse
import getpass
import sys

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from . import console_auth as auth, console_commands as commands, oplog
from .config import Settings
from .models import ConsoleAccount, ConsoleLoginLimit, SubmissionTarget, SupervisorGroup


def ask_password(from_input):
    """Never an argument: those appear in the process list and the shell history."""
    if from_input:
        return sys.stdin.readline().rstrip("\n")
    if not sys.stdin.isatty():
        raise auth.Refused(400, "no_terminal", "Run this in a terminal, or pass the password with --password-stdin")
    password = getpass.getpass("Password: ")
    if getpass.getpass("Repeat it: ") != password:
        raise auth.Refused(400, "different", "The two passwords differ")
    return password


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    names = parser.add_subparsers(dest="command", required=True)
    create = names.add_parser("create-administrator", help="create the first administrator; later ones are created in the console")
    reset = names.add_parser("reset-password", help="set a new password, end all sessions and lift a login block")
    for command in (create, reset):
        command.add_argument("--username", required=True)
        command.add_argument("--password-stdin", action="store_true", help="read the password from standard input")
    names.add_parser("list", help="accounts, approved targets and groups that could be approved")
    check = names.add_parser("check-target", help="try the worker image of a CPU supervisor group and offer it for approval in the console")
    approve = names.add_parser("approve-target", help="check a CPU supervisor group and approve it at once")
    withdraw = names.add_parser("withdraw-target", help="stop new submissions to a group; its jobs continue")
    for command in (check, approve, withdraw):
        command.add_argument("--group-id", required=True)
    check.add_argument("--name", required=True)
    approve.add_argument("--name", required=True)
    options = parser.parse_args(argv)
    oplog.configure("console_admin")
    engine = create_engine(Settings.from_env().database_url, connect_args={"connect_timeout": 3})
    try:
        with Session(engine) as session, session.begin():
            if options.command == "create-administrator":
                auth._account_lock(session)
                if auth.administrators(session):
                    raise auth.Refused(409, "exists", "An administrator exists already. Create further accounts in the console, or use reset-password.")
                account = auth.create_account(session, options.username, ask_password(options.password_stdin), "administrator",
                                              origin="command_line", must_change=False)
                print(f"Administrator {account.username} created")
            elif options.command == "reset-password":
                account = session.scalar(select(ConsoleAccount).where(ConsoleAccount.username == options.username.strip().lower()))
                if account is None:
                    raise auth.Refused(404, "not_found", "Account not found")
                auth.reset_password(session, account.id, ask_password(options.password_stdin), origin="command_line")
                account.must_change_password = False
                session.execute(delete(ConsoleLoginLimit).where(ConsoleLoginLimit.key == auth.digest("login:" + account.username)))
                print(f"Password of {account.username} changed; all sessions ended")
            elif options.command == "check-target":
                print("Works for: " + ", ".join(commands.check_target(session, options.group_id, options.name)))
            elif options.command == "approve-target":
                print("Approved for: " + ", ".join(commands.approve_target(session, options.group_id, options.name)))
            elif options.command == "withdraw-target":
                commands.withdraw_target(session, options.group_id)
                print("Withdrawn")
            else:
                for row in session.scalars(select(ConsoleAccount).order_by(ConsoleAccount.username)):
                    print(f"account {row.username} {row.role}{' disabled' if row.disabled_at else ''}")
                approved = {row.group_id: row for row in session.scalars(select(SubmissionTarget))}
                for group in session.scalars(select(SupervisorGroup).where(SupervisorGroup.runtime == commands.CPU_RUNTIME,
                                                                           SupervisorGroup.scheduler_pool_id.is_not(None))):
                    row = approved.get(group.id)
                    print(f"group {group.id} " + ("not approved" if row is None else f"{'withdrawn' if row.withdrawn_at else 'approved' if row.approved_at else 'waits for approval'} \"{row.name}\""))
    except (auth.Refused, ValueError) as error:
        print(getattr(error, "message", str(error)), file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
