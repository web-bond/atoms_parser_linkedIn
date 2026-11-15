"""Start / stop management commands in the background from the admin."""
import os
import signal
import subprocess
import sys

from django.conf import settings
from django.utils import timezone

LOG_DIR = settings.BASE_DIR / "logs"


def start_command(command, *args):
    """Run `manage.py <command> <args>` detached from the web process. Returns (pid, log path)."""
    LOG_DIR.mkdir(exist_ok=True)
    log_path = LOG_DIR / f"{command}_{timezone.localtime():%Y%m%d_%H%M%S}.log"
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(
            [sys.executable, str(settings.BASE_DIR / "manage.py"), command, *map(str, args)],
            cwd=settings.BASE_DIR, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    return proc.pid, log_path


def stop_process(pid):
    """Graceful stop (SIGTERM): commands save progress and return claimed records to the queue."""
    if not pid:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return False
    return True
