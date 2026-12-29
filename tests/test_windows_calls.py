"""No call Windows' Python does not have on a path that runs there. The modules are there
on Windows, some of their functions are not: os.getuid, os.geteuid, os.fchmod, os.pathconf, most signal names. Such a
call loads fine and stops the command when it is reached (last_good.py asked os.getuid() for every command that reads
the settings). Checked here on any system, two ways: every use of such a name is read out of the source, and must be
guarded or in the short list of Linux-only places below; and commands are run with those names hidden from our own
modules, as test_windows_imports.py hides the Linux-only modules."""

from __future__ import annotations

import ast
import importlib
import io
import os
import pkgutil
import re
import sys
from pathlib import Path

import pytest
from conftest import FakeAws

import tidewater_s3
from tidewater_s3 import cli
from tidewater_s3 import last_good as LG
from tidewater_s3 import safe_paths as SAFE
from tidewater_s3 import settings as S

SRC = Path(tidewater_s3.__file__).resolve().parent.parent
PACKAGES = ("tidewater_s3",)

# What Windows' Python (3.11 to 3.13) does not have in modules it does have: the standard library's "Availability:
# Unix" names. os.fchmod and os.lchmod came to Windows with 3.13 only, os.get_blocking and set_blocking with 3.12.
LACKING: dict[str, frozenset[str]] = {
    "os": frozenset("""
        getuid geteuid getgid getegid getgroups getgrouplist getresuid getresgid getpgid getpgrp getsid getpriority
        setuid seteuid setgid setegid setgroups setreuid setregid setresuid setresgid setpgid setpgrp setsid
        setpriority setns unshare initgroups ctermid uname nice
        fchmod lchmod chown fchown lchown chflags lchflags chroot fchdir mkfifo mknod major minor makedev
        pathconf fpathconf pathconf_names statvfs fstatvfs sync fdatasync lockf posix_fallocate posix_fadvise
        pread preadv pwrite pwritev readv writev sendfile splice copy_file_range pipe2 get_blocking set_blocking
        openpty forkpty login_tty posix_openpt grantpt unlockpt ptsname ttyname tcgetpgrp tcsetpgrp
        fork wait wait3 wait4 waitid killpg plock pidfd_open posix_spawn posix_spawnp register_at_fork
        spawnlp spawnlpe spawnvp spawnvpe
        WNOHANG WUNTRACED WCONTINUED WCOREDUMP WIFCONTINUED WIFSTOPPED WIFSIGNALED WIFEXITED WEXITSTATUS WSTOPSIG
        WTERMSIG P_PID P_PGID P_ALL
        sched_getaffinity sched_setaffinity sched_yield sched_getscheduler sched_setscheduler sched_getparam
        sched_setparam sched_get_priority_max sched_get_priority_min sched_rr_get_interval
        confstr confstr_names sysconf sysconf_names getloadavg getrandom memfd_create eventfd fwalk
        getxattr listxattr removexattr setxattr environb getenvb
        O_NOFOLLOW O_DIRECTORY O_CLOEXEC O_NONBLOCK O_NDELAY O_SYNC O_DSYNC O_RSYNC O_NOCTTY O_ACCMODE O_ASYNC
        O_DIRECT O_NOATIME O_PATH O_TMPFILE O_LARGEFILE SEEK_DATA SEEK_HOLE F_LOCK F_TLOCK F_ULOCK F_TEST
        EX_USAGE EX_DATAERR EX_NOINPUT EX_NOUSER EX_NOHOST EX_UNAVAILABLE EX_SOFTWARE EX_OSERR EX_OSFILE
        EX_CANTCREAT EX_IOERR EX_TEMPFAIL EX_PROTOCOL EX_NOPERM EX_CONFIG RTLD_LAZY RTLD_NOW RTLD_GLOBAL RTLD_LOCAL
        """.split()),
    "signal": frozenset("""
        SIGHUP SIGKILL SIGQUIT SIGUSR1 SIGUSR2 SIGPIPE SIGALRM SIGCHLD SIGCLD SIGCONT SIGSTOP SIGTSTP SIGTTIN SIGTTOU
        SIGWINCH SIGBUS SIGTRAP SIGSYS SIGURG SIGXCPU SIGXFSZ SIGVTALRM SIGPROF SIGIO SIGPOLL SIGPWR SIGSTKFLT
        SIGRTMIN SIGRTMAX alarm pause setitimer getitimer siginterrupt sigwait sigwaitinfo sigtimedwait sigpending
        pthread_kill pthread_sigmask pidfd_send_signal SIG_BLOCK SIG_UNBLOCK SIG_SETMASK ITIMER_REAL ITIMER_VIRTUAL
        ITIMER_PROF Sigmasks""".split()),
    "socket": frozenset("""
        AF_UNIX AF_NETLINK AF_PACKET SO_REUSEPORT SOCK_CLOEXEC SOCK_NONBLOCK MSG_NOSIGNAL MSG_DONTWAIT SCM_RIGHTS
        CMSG_LEN CMSG_SPACE send_fds recv_fds sethostname""".split()),
    "time": frozenset("""
        tzset clock_gettime clock_gettime_ns clock_settime clock_settime_ns clock_getres pthread_getcpuclockid
        CLOCK_REALTIME CLOCK_MONOTONIC CLOCK_MONOTONIC_RAW CLOCK_BOOTTIME CLOCK_PROCESS_CPUTIME_ID
        CLOCK_THREAD_CPUTIME_ID CLOCK_TAI""".split()),
    "select": frozenset("poll epoll devpoll kqueue kevent PIPE_BUF POLLIN POLLOUT POLLERR POLLHUP EPOLLIN "
                        "EPOLLOUT".split()),
    "shutil": frozenset({"chown"}),
    "locale": frozenset({"nl_langinfo", "bindtextdomain", "bind_textdomain_codeset", "LC_MESSAGES"}),
    "sys": frozenset({"getdlopenflags", "setdlopenflags"}),
}
# Not of one module: what a started program is given (subprocess, refused or dropped on Windows), and methods.
LACKING_KEYWORDS = frozenset({"preexec_fn", "pass_fds", "start_new_session", "process_group", "user", "group",
                              "extra_groups", "umask"})
STARTERS = frozenset({"run", "Popen", "call", "check_call", "check_output"})
LACKING_METHODS = frozenset({"add_signal_handler", "remove_signal_handler"})
TIME_FORMATS = re.compile(r"%-|%[EO]|%[eklsCDhnrRtTuV]")      # strftime letters only Linux and macOS know

# The places that use such a name with no guard, each on a path that never runs on Windows. "file:function": the
# names, why. A new one is added here only with that reason; anything that can run on Windows gets a guard.
LINUX_ONLY = {
    # The Debian package's settings file (/etc/tidewater-s3/settings.toml) is the only way in: load_settings and
    # last_good._folder call it when the file chosen is that one.
    "tidewater_s3/settings.py:own_state": {"os.getuid"},
    # Asked only after setup_steps.packaged() said the settings file is the Debian package's (cli.py, three places).
    "tidewater_s3/settings.py:is_service_user": {"os.getuid"},
    # The container's entry point (python -m tidewater_s3.image in the Linux image).
    "tidewater_s3/image.py:drop_to_data_owner": {"os.geteuid", "os.setgroups", "os.setgid", "os.setuid"},
    # Machine identity: on Windows every way in stops first with "not available on Windows" (_not_on_windows;
    # test_windows_imports.py proves nothing is made there).
    "tidewater_s3/identity.py:_ensure_folder": {"os.geteuid"},
    # Only root gives a file away, and geteuid() is asked for by hasattr first.
    "tidewater_s3/keep.py:keep_owner": {"os.fchown"},
    # Asked only after setup_steps.packaged() said the settings file is the Debian package's (cli._aws).
    "tidewater_s3/setup_steps.py:computers_sign_in": {"os.geteuid"},
    # sudo's own sign-in: held() is reached only from use(), once person() found who typed sudo, which needs root and
    # os.memfd_create, and from cli._aws with what computers_sign_in() made; become() runs only in the second process.
    "tidewater_s3/sudo_sign_in.py:held": {"os.memfd_create"},
    "tidewater_s3/sudo_sign_in.py:become": {"os.initgroups", "os.setresgid", "os.setresuid"},
}


# ---------------------------------------------------------------- reading every use out of the source

def _asks(text: str, module: str, name: str) -> bool:
    """Whether a test (as text) asks which system this is, or whether the module has the name."""
    return (any(w in text for w in ("os.name", "sys.platform", "WINDOWS", "platform.system"))
            or f"hasattr({module}, {name!r})" in text)


def lacking_uses(tree: ast.AST) -> list[tuple[int, str, str]]:
    """(line, function, "module.name") of every use of a name Windows lacks that has no guard. A guard is: an 'if'
    (or 'x if ... else y', or earlier in the same and/or) that asks which system this is or hasattr(module, "name"); a 'try'
    that takes AttributeError; getattr with a default. Also read: 'from os import getuid', a keyword Windows does not
    take when a program is started, and a time format only Linux and macOS know."""
    parents: dict[ast.AST, ast.AST] = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    alias: dict[str, str] = {}
    found: list[tuple[int, str, str]] = []

    def guarded(node: ast.AST, module: str, name: str) -> bool:
        child, up = node, parents.get(node)
        while up is not None:
            if isinstance(up, (ast.If, ast.IfExp, ast.While)) and child is not up.test \
                    and _asks(ast.unparse(up.test), module, name):
                return True
            if isinstance(up, ast.BoolOp) and any(      # asked earlier in the same and/or
                    _asks(ast.unparse(v), module, name) for v in up.values[:up.values.index(child)]):
                return True
            if isinstance(up, ast.Try) and child in up.body and any(
                    h.type is None or "AttributeError" in ast.unparse(h.type) for h in up.handlers):
                return True
            child, up = up, parents.get(up)
        return False

    def where(node: ast.AST) -> str:
        names = []
        up = parents.get(node)
        while up is not None:
            if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.append(up.name)
            up = parents.get(up)
        return ".".join(reversed(names))

    def add(node: ast.AST, module: str, name: str, alias_used: str | None = None) -> None:
        if not guarded(node, alias_used or module, name):
            found.append((node.lineno, where(node), f"{module}.{name}"))     # type: ignore[attr-defined]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in LACKING:
                    alias[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module in LACKING:
            for a in node.names:
                if a.name in LACKING[node.module]:
                    add(node, node.module, a.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id in alias and node.attr in LACKING[alias[node.value.id]]:
                add(node, alias[node.value.id], node.attr, node.value.id)
            elif node.attr in LACKING_METHODS:
                add(node, "method", node.attr)
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if called == "getattr" and len(node.args) == 2 and isinstance(node.args[0], ast.Name) \
                    and node.args[0].id in alias and isinstance(node.args[1], ast.Constant) \
                    and node.args[1].value in LACKING[alias[node.args[0].id]]:
                add(node, alias[node.args[0].id], str(node.args[1].value), node.args[0].id)
            if called in STARTERS:
                for k in node.keywords:
                    if k.arg in LACKING_KEYWORDS:
                        add(node, "subprocess", f"{called}({k.arg}=)")
            if called == "strftime":
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and TIME_FORMATS.search(arg.value):
                        add(node, "time", f"strftime({arg.value!r})")
    return sorted(found)


def test_no_call_windows_lacks_without_a_guard_but_in_the_linux_only_places():
    files = sorted(p for name in PACKAGES for p in (SRC / name).rglob("*.py"))
    assert len(files) > 100
    found: dict[str, set[str]] = {}
    for p in files:
        for _, function, name in lacking_uses(ast.parse(p.read_text(encoding="utf-8"))):
            found.setdefault(f"{p.relative_to(SRC).as_posix()}:{function}", set()).add(name)
    assert found == LINUX_ONLY      # also fails when a listed place no longer has the call: the list stays true


def test_the_reading_of_calls_tells_guarded_from_not():
    def names(text: str) -> list[str]:
        return [n for _, _, n in lacking_uses(ast.parse(text))]
    assert names("import os\ndef f():\n    return os.getuid()\n") == ["os.getuid"]
    assert names("import os as o\nx = o.geteuid() or o.getpid()\n") == ["os.geteuid"]
    assert names("from os import getuid, getpid\n") == ["os.getuid"]
    assert names("import os\nx = getattr(os, 'fchmod')\n") == ["os.fchmod"]
    assert names("import signal\nsignal.signal(signal.SIGHUP, None)\nsignal.signal(signal.SIGTERM, None)\n") \
        == ["signal.SIGHUP"]
    assert names("import socket, time\ns = socket.socket(socket.AF_UNIX)\ntime.tzset()\n") \
        == ["socket.AF_UNIX", "time.tzset"]
    assert names("import subprocess\nsubprocess.run(['x'], start_new_session=True, check=True)\n") \
        == ["subprocess.run(start_new_session=)"]
    assert names("import time\ntime.strftime('%-d %B')\ntime.strftime('%d %B %Y %H:%M')\n") == ["time.strftime('%-d %B')"]
    assert names("def f(loop):\n    loop.add_signal_handler(2, f)\n") == ["method.add_signal_handler"]
    # The same line as last_good.py had, and the guards it could have got.
    assert names("import os\ndef f(S):\n    if S.owner() == os.getuid():\n        pass\n") == ["os.getuid"]
    assert names("import os\nme = getattr(os, 'getuid', None)\nflag = getattr(os, 'O_NOFOLLOW', 0)\n") == []
    assert names("import os\nok = not hasattr(os, 'geteuid') or 5 == os.geteuid()\n") == []
    assert names("import os\nif hasattr(os, 'fchmod'):\n    os.fchmod(3, 0o600)\n") == []
    assert names("import os\nif hasattr(os, 'fchmod'):\n    os.fchown(3, 0, 0)\n") == ["os.fchown"]
    assert names("import os\nif os.name != 'nt':\n    os.fchmod(3, 0o600)\n") == []
    assert names("import os\nWINDOWS = os.name == 'nt'\nx = 0 if WINDOWS else os.getuid()\n") == []
    assert names("import os\ntry:\n    n = os.pathconf('.', 'PC_NAME_MAX')\nexcept (AttributeError, OSError):\n    n = 255\n") == []
    assert names("import os\ntry:\n    n = os.pathconf('.', 'PC_NAME_MAX')\nexcept OSError:\n    n = 255\n") == ["os.pathconf"]
    assert names("import os\ntry:\n    pass\nexcept AttributeError:\n    os.getuid()\n") == ["os.getuid"]
    assert names("import os\nif os.getuid() == 0 and os.name:\n    pass\n") == ["os.getuid"]        # the test itself


@pytest.mark.skipif(os.name == "nt", reason="Linux and macOS have the names")
def test_the_names_are_real_ones():
    """A wrong letter in the list would hide nothing: most of each module's names are there on this system."""
    for module, names in LACKING.items():
        have = [n for n in names if hasattr(importlib.import_module(module), n)]
        assert len(have) >= len(names) * 0.6, (module, sorted(set(names) - set(have)))
    for name in sorted(n for names in LINUX_ONLY.values() for n in names):
        module, _, attr = name.partition(".")
        assert attr in LACKING[module] and hasattr(importlib.import_module(module), attr)


# ---------------------------------------------------------------- running with the names hidden

class Hidden:
    """A module as Windows' Python has it: the names it lacks are not there (hasattr says no, a call raises
    AttributeError as there); everything else is the real module's."""

    def __init__(self, real, lacking):
        self.__dict__.update(_real=real, _lacking=lacking)

    def __getattr__(self, name):
        if name in self._lacking:
            raise AttributeError(f"module '{self._real.__name__}' has no attribute '{name}' (hidden: as on Windows)")
        return getattr(self._real, name)

    def __setattr__(self, name, value):
        setattr(self._real, name, value)


@pytest.fixture
def as_on_windows(monkeypatch):
    """Every module of ours sees os, signal, socket, time and the rest without the names Windows lacks. Python's own
    library and the dependencies keep the real ones, so nothing else is disturbed."""
    for package in PACKAGES:
        for m in pkgutil.walk_packages([str(SRC / package)], package + "."):
            importlib.import_module(m.name)
    hidden = {name: Hidden(sys.modules[name], lacking) for name, lacking in LACKING.items() if name in sys.modules}
    count = 0
    for name, module in list(sys.modules.items()):
        if module is None or name.split(".")[0] not in PACKAGES:
            continue
        for attr, value in list(vars(module).items()):
            stand_in = hidden.get(getattr(value, "__name__", "")) if isinstance(value, type(os)) else None
            if stand_in is not None and stand_in._real is value:
                monkeypatch.setattr(module, attr, stand_in)
                count += 1
    assert count > 50
    return hidden


@pytest.fixture
def own(tmp_path, monkeypatch):
    for var in [v for v in os.environ if v.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(var)
    state = tmp_path / "state"
    settings = tmp_path / "tw-s3.toml"
    settings.write_text(f'state_dir = "{state.as_posix()}"\nregions = ["us-east-1"]\n', encoding="utf-8")
    return settings


def tw(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), aws=FakeAws(), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_the_hiding_hides(as_on_windows):
    assert not hasattr(LG.os, "getuid") and not hasattr(S.os, "geteuid") and not hasattr(SAFE.os, "pathconf")
    assert LG.os.getpid() == os.getpid() and LG.os.path is os.path and hasattr(os, "getuid")
    with pytest.raises(AttributeError, match="getuid"):
        S.own_state("/nowhere")             # a Linux-only place, reached: this is what Windows would say
    with pytest.raises(AttributeError, match="getuid"):
        eval("S._owner('/') == os.getuid()", {"S": S, "os": LG.os})     # the line last_good.py had


def test_the_settings_load_and_a_copy_is_kept(as_on_windows, own):
    """The fault itself: every command that reads the settings asks last_good for its folder."""
    code, out, err = tw("settings", "--json", "--settings", str(own))
    assert code == 0 and '"us-east-1"' in out and "Traceback" not in err and "AttributeError" not in err
    folder = LG._folder(str(own), None)
    assert folder is not None and folder.parent == Path(S.Settings().state_dir).expanduser() / LG.FOLDER
    assert (folder / "settings.toml").read_text(encoding="utf-8") == own.read_text(encoding="utf-8")
    own.write_text('regions = ["us-ea', encoding="utf-8")       # half written: the copy is used, and said
    code, out, err = tw("settings", "--json", "--settings", str(own))
    assert code == 0 and '"us-east-1"' in out and "not valid TOML" in err


def test_with_no_settings_file_at_all(as_on_windows, monkeypatch):
    for var in [v for v in os.environ if v.startswith(("TW_S3_", "BUCKETS_"))]:
        monkeypatch.delenv(var)
    code, out, err = tw("settings", "--json")
    assert code == 0 and "AttributeError" not in err
    assert LG._folder(None, None) is not None


def test_the_service_folder_is_never_taken_where_there_are_no_user_numbers(as_on_windows, tmp_path, monkeypatch, own):
    """Windows says 0 for every folder's owner: that must not read as "this is the service's own user"."""
    service = tmp_path / "service-state"
    service.mkdir()
    monkeypatch.setattr(S, "SERVICE_STATE", service)
    for owner in (0, os.getuid(), None):
        monkeypatch.setattr(S, "_owner", lambda folder, owner=owner: owner)
        assert LG._folder(str(own), None).parents[1] == Path(S.Settings().state_dir).expanduser()


@pytest.mark.skipif(os.name == "nt", reason="user numbers")
def test_here_the_service_user_keeps_to_the_service_folder_as_before(tmp_path, monkeypatch, own):
    """Linux and macOS, nothing hidden: the same answers as before the guard."""
    service = tmp_path / "service-state"
    service.mkdir()
    monkeypatch.setattr(S, "SERVICE_STATE", service)
    assert LG._folder(str(own), None).parents[1] == service                # this user owns it
    monkeypatch.setattr(S, "_owner", lambda folder: os.getuid() + 1)       # another user's
    assert LG._folder(str(own), None).parents[1] == Path(S.Settings().state_dir).expanduser()
    monkeypatch.setattr(S, "_owner", lambda folder: None)                  # not there
    assert LG._folder(str(own), None).parents[1] == Path(S.Settings().state_dir).expanduser()


def test_setup_previews_offline(as_on_windows, own):
    code, out, err = tw("setup", "--offline", "--settings", str(own))
    assert code == 0 and out.strip() and "AttributeError" not in out + err and "Traceback" not in out + err


def test_sample_files_list_download_and_upload(as_on_windows, own, tmp_path):
    """The download's hidden folder asks whose it is (os.geteuid, guarded) and how long a name may be (os.pathconf,
    guarded): both go on without them."""
    bucket = "crm-prod-use1-k3x9"
    code, out, err = tw("files", bucket, "--sample", "--settings", str(own))
    assert code == 0 and out.strip(), err
    key = "README.txt"
    assert key in out
    dest = tmp_path / "dl" / "copy.bin"
    dest.parent.mkdir()
    code, out, err = tw("get", bucket, key, str(dest), "--sample", "--settings", str(own))
    assert code == 0 and dest.is_file(), out + err
    assert SAFE._limit(tmp_path) == SAFE.NAME_MAX and SAFE.is_own_folder(tmp_path)
    up = tmp_path / "up.txt"
    up.write_text("made up\n", encoding="utf-8")
    code, out, err = tw("put", bucket, str(up), "--sample", "--settings", str(own))
    assert code == 0, out + err
