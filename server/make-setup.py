"""Asks for a password and writes my-setup.sh, the script that sets up your own Offcut server."""

from getpass import getpass
from pathlib import Path

import bcrypt

HERE = Path(__file__).resolve().parent

print("Choose a password for your Offcut server. It won't show while you type.\n")
while True:
    password = getpass("Password (12 characters or more): ").encode()
    if not 12 <= len(password) <= 72:
        print("Use between 12 and 72 characters.\n")
    elif getpass("Type it again: ").encode() != password:
        print("Those don't match. Try again.\n")
    else:
        break

script = (HERE / "setup.sh").read_text(encoding="utf-8")
script = script.replace("__PASSWORD_HASH__", bcrypt.hashpw(password, bcrypt.gensalt(12)).decode())
target = HERE / "my-setup.sh"
target.write_text(script, encoding="utf-8", newline="\n")
print(f"\nSaved {target}\nIt holds a scrambled copy of your password, so don't share it. The user name is: offcut")
