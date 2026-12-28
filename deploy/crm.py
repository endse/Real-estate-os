"""The admin command line inside the container, for the host's shell: crm prepare-demo

It uses the same settings as the servers, and does not run as root.
"""

import os
import sys

sys.path.insert(0, "/app/deploy")
import start  # noqa: E402

try:
    env = start.environment()
except start.ConfigError as error:
    sys.exit(f"Error: {error}")
if os.geteuid() == 0:
    user = start.pwd.getpwnam(start.USER)
    os.setgroups([])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
os.umask(0o077)
os.chdir(start.BACKEND)
os.execve(start.PYTHON, [start.PYTHON, "-m", "app.cli", *sys.argv[1:]], env)
