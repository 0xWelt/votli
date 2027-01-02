"""Local endpoint discovery for independent invocations of the same vt installation."""

import hashlib
import os
import socket
import stat
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path

from votli import __version__


MAX_REQUEST = 1024 * 1024
MAX_REPLY = 64 * 1024 * 1024
HELLO = b'votli/2\n'


def endpoint() -> Path:
    # Short even for long home and checkout paths (macOS limits sun_path to 104 bytes).
    root = Path('/tmp') / f'votli-{os.geteuid()}'
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if info.st_mode != stat.S_IFDIR | 0o700 or info.st_uid != os.geteuid():
        raise PermissionError('Unsafe local service directory')
    package = Path(__file__).resolve().parents[1]
    parts = (__version__, sys.executable, str(package), str(Path.home()))
    identity = hashlib.sha256(os.fsencode('\0'.join(parts)))
    # Editable checkouts can change adapters without changing the release version.
    for path in sorted(package.rglob('*.py')):
        identity.update(os.fsencode(path))
        identity.update(str(path.stat().st_mtime_ns).encode())
    return root / (identity.hexdigest()[:32] + '.sock')


def launch(listener: socket.socket) -> None:
    child = subprocess.Popen(  # noqa: S603 - fixed module, no shell or user arguments
        [sys.executable, '-I', '-B', '-m', 'votli.cli.service', str(listener.fileno())],
        cwd='/',
        env={'HOME': str(Path.home())},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        pass_fds=(listener.fileno(),),
        start_new_session=True,
        umask=0o077,
    )
    threading.Thread(target=child.wait, daemon=True).start()


def connect(sock: socket.socket, path: Path) -> None:
    """Serialize only startup. Never unlink a busy listener or an unrelated path."""
    import fcntl

    root = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(root, fcntl.LOCK_EX)
        try:
            info = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
                raise PermissionError('Unsafe local service socket')
            try:
                sock.connect(str(path))
            except FileNotFoundError, ConnectionRefusedError:
                path.unlink(missing_ok=True)
            else:
                return
        # Bind before spawning so simultaneous clients queue on a single listener.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(path))
            try:
                path.chmod(0o600)
                listener.listen()
                launch(listener)
                sock.connect(str(path))
            except OSError:
                path.unlink(missing_ok=True)
                raise
    finally:
        os.close(root)


def enabled() -> bool:
    return os.name == 'posix' and os.environ.get('VOTLI_DAEMON') != '0'


def open_service() -> socket.socket | None:
    """Only this handshake, before sending the request, permits a direct fallback."""
    if not enabled():
        return None
    try:
        path = endpoint()
        with closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as sock:
            sock.settimeout(3)
            connect(sock, path)
            with sock.makefile('rb') as reader:
                if reader.read(len(HELLO)) != HELLO:
                    return None
            sock.settimeout(90)
            return sock.dup()
    except OSError:
        return None
