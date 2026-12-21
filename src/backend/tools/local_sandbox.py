"""Windows x64, private read-only runtime, zero AppContainer capabilities."""

import hashlib
import os
import shutil
import subprocess
import sys
import uuid
import zipfile
from contextlib import ExitStack
from pathlib import Path
from threading import Lock, Thread

_lock = Lock()
WALL_SECONDS = 120
CPU_SECONDS = 90
MEMORY_BYTES = 4 * 1024**3


def stage(sid):
    base = Path(sys.base_prefix)
    packages = Path(sys.prefix) / "Lib/site-packages"
    files = [Path(__file__).with_name(n) for n in ("science.py", "native_worker.py")]
    key = hashlib.sha256(
        (
            sys.version
            + str(packages)
            + str(sorted(packages.glob("*.dist-info")))
            + "v4"
        ).encode()
    )
    for file in files:
        key.update(file.read_bytes())
    from ..config import ROOT

    cache = ROOT / ".cache"
    cache.mkdir(exist_ok=True)
    target = cache / ("native-" + key.hexdigest()[:16])
    with _lock:
        if target.is_dir():
            return target
        root = cache / uuid.uuid4().hex
        root.mkdir()
        subprocess.run(
            ["icacls", str(root), "/grant", f"*{sid}:(OI)(CI)(RX)"],
            check=True,
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        shutil.copyfile(sys._base_executable, root / "python.exe")
        for file in [*files, *base.glob("*.dll")]:
            shutil.copyfile(file, root / file.name)
        for name in [
            "ffi-8.dll",
            "ffi-7.dll",
            "ffi.dll",
            "libbz2.dll",
            "liblzma.dll",
            "libcrypto-3-x64.dll",
            "libssl-3-x64.dll",
            "sqlite3.dll",
        ]:
            dll = base / "Library/bin" / name
            if dll.exists():
                shutil.copyfile(dll, root / name)
        shutil.copytree(base / "DLLs", root / "DLLs")
        py = f"python{sys.version_info.major}{sys.version_info.minor}"
        with zipfile.ZipFile(root / (py + ".zip"), "w") as z:
            for folder, dirs, names in os.walk(base / "Lib"):
                dirs[:] = [
                    d
                    for d in dirs
                    if d
                    not in (
                        "site-packages",
                        "test",
                        "tests",
                        "__pycache__",
                        "idlelib",
                        "tkinter",
                    )
                ]
                for name in names:
                    if name.endswith(".py"):
                        file = Path(folder) / name
                        import importlib.util

                        pyc = Path(importlib.util.cache_from_source(str(file)))
                        if pyc.exists():
                            z.write(pyc, str(file.relative_to(base / "Lib")) + "c")
                        z.write(file, file.relative_to(base / "Lib"))
        (root / (py + "._pth")).write_text(f"{py}.zip\nDLLs\npackages\n.\n", "ascii")
        for name in [
            "pandas",
            "numpy",
            "scipy",
            "sklearn",
            "cloudpickle",
            "narwhals",
            "dateutil",
            "tzdata",
            "pytz",
            "joblib",
            "packaging",
            "numpy.libs",
            "pandas.libs",
            "scipy.libs",
            "sklearn.libs",
            "six.py",
            "threadpoolctl.py",
        ]:
            src = packages / name
            dst = root / "packages" / name
            if src.is_dir():
                shutil.copytree(
                    src,
                    dst,
                    ignore=shutil.ignore_patterns("test", "tests"),
                )
            elif src.is_file():
                shutil.copyfile(src, dst)
        try:
            root.rename(target)
        except FileExistsError:
            if not target.is_dir():
                raise
    return target


class NestedContainerError(OSError):
    """An AppContainer cannot create a nested AppContainer."""


def run(payload):
    if sys.platform != "win32" or sys.maxsize < 2**32:
        raise OSError("requires Windows x64")
    import ctypes as c
    import msvcrt
    from ctypes import byref as ref
    from ctypes import c_uint32 as D
    from ctypes import c_void_p as P

    k = c.WinDLL("kernel32", use_last_error=True)
    adv = c.WinDLL("advapi32", use_last_error=True)
    user = c.WinDLL("userenv", use_last_error=True)

    def check(ok):
        if not ok:
            raise c.WinError(c.get_last_error())

    class Caps(c.Structure):
        _fields_ = [("sid", P), ("capabilities", P), ("count", D), ("reserved", D)]

    class Startup(c.Structure):
        _fields_ = [
            ("cb", D),
            ("reserved", P),
            ("desktop", P),
            ("title", P),
            ("geometry", D * 7),
            ("flags", D),
            ("show", c.c_ushort),
            ("reserved2", c.c_ushort),
            ("data", P),
            ("stdin", P),
            ("stdout", P),
            ("stderr", P),
            ("attributes", P),
        ]

    class Process(c.Structure):
        _fields_ = [("process", P), ("thread", P), ("pid", D), ("tid", D)]

    class Limits(c.Structure):
        _fields_ = [
            ("cpu", c.c_int64),
            ("job_cpu", c.c_int64),
            ("flags", D),
            ("min_ws", P),
            ("max_ws", P),
            ("active", D),
            ("affinity", P),
            ("priority", D),
            ("schedule", D),
            ("io", c.c_uint64 * 6),
            ("memory", c.c_size_t),
            ("unused", P * 3),
        ]

    with ExitStack() as stack:
        parent = P()
        check(adv.OpenProcessToken(P(-1), 8, ref(parent)))
        stack.callback(k.CloseHandle, parent)
        nested, size = D(), D()
        check(adv.GetTokenInformation(parent, 29, ref(nested), 4, ref(size)))
        if nested.value:
            raise NestedContainerError("Nested AppContainer")
        sid = P()
        name = "DataPilot.Numeric.v1"
        # This worker needs an identity, not a writable user profile.
        # Derive the same SID on every launch, including restricted logons.
        derive = user.DeriveAppContainerSidFromAppContainerName
        derive.argtypes = [c.c_wchar_p, c.POINTER(P)]
        derive.restype = c.c_int32
        hr = derive(name, ref(sid))
        if hr or not sid.value:
            raise OSError(hr, "AppContainer SID")
        stack.callback(adv.FreeSid, sid)
        label = c.c_wchar_p()
        check(adv.ConvertSidToStringSidW(sid, ref(label)))
        stack.callback(k.LocalFree, label)
        root = stage(label.value)
        k.CreateJobObjectW.restype = P
        job = P(k.CreateJobObjectW(None, None))
        check(job)
        stack.callback(k.CloseHandle, job)
        limits = Limits(
            cpu=CPU_SECONDS * 10**7,  # Windows counts in 100 ns units.
            flags=0x2000 | 8 | 0x100 | 2,
            active=1,
            memory=MEMORY_BYTES,
        )
        # One process, user CPU time, committed memory, kill on last job handle close.
        check(k.SetInformationJobObject(job, 9, ref(limits), c.sizeof(limits)))

        def pipe():
            r, w = os.pipe()
            return stack.enter_context(os.fdopen(r, "rb", 0)), stack.enter_context(
                os.fdopen(w, "wb", 0)
            )

        stdin, writer = pipe()
        reader, stdout = pipe()
        handles = (P * 2)(*[msvcrt.get_osfhandle(f.fileno()) for f in (stdin, stdout)])
        size = c.c_size_t()
        init = k.InitializeProcThreadAttributeList
        init(None, 2, 0, ref(size))
        attrs = c.create_string_buffer(size.value)
        check(init(attrs, 2, 0, ref(size)))
        stack.callback(k.DeleteProcThreadAttributeList, attrs)
        caps = Caps(sid)
        # PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES and HANDLE_LIST
        for key, value in ((0x20009, caps), (0x20002, handles)):
            check(
                k.UpdateProcThreadAttribute(
                    attrs, 0, key, ref(value), c.sizeof(value), None, None
                )
            )
        si = Startup(
            cb=c.sizeof(Startup),
            flags=0x100,
            stdin=handles[0],
            stdout=handles[1],
            stderr=handles[1],
            attributes=c.addressof(attrs),
        )
        pi = Process()
        exe = str(root / "python.exe")
        cmd = c.create_unicode_buffer(
            subprocess.list2cmdline(
                [
                    exe,
                    "-I",
                    "-B",
                    "-S",
                    "-X",
                    "utf8",
                    "-W",
                    "ignore",
                    "native_worker.py",
                ]
            )
        )
        env = {
            "SystemRoot": os.environ["SystemRoot"],
            "PATH": str(root),
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
        }
        env.update(
            {
                n: os.environ[n]
                for n in (
                    "LOCALAPPDATA",
                    "USERPROFILE",
                    "TEMP",
                    "TMP",
                    "APPDATA",
                    "WINDIR",
                )
            }
        )
        block = c.create_unicode_buffer(
            "\0".join(f"{a}={b}" for a, b in sorted(env.items())) + "\0"
        )
        for f in (stdin, stdout):
            os.set_inheritable(f.fileno(), True)
        check(
            k.CreateProcessW(
                exe,
                cmd,
                None,
                None,
                True,
                0x08080404,
                block,
                str(root),
                ref(si),
                ref(pi),
            )
        )
        stdin.close()
        stdout.close()
        proc, thread = P(pi.process), P(pi.thread)
        stack.callback(k.CloseHandle, proc)
        stack.callback(k.CloseHandle, thread)
        stack.callback(k.TerminateProcess, proc, 1)
        token = P()
        check(adv.OpenProcessToken(proc, 8, ref(token)))
        stack.callback(k.CloseHandle, token)
        flag, n = D(), D()
        check(adv.GetTokenInformation(token, 29, ref(flag), 4, ref(n)))
        if flag.value != 1:
            raise OSError("AppContainer required")
        check(k.AssignProcessToJobObject(job, proc))
        check(k.ResumeThread(thread) != -1)
        out = bytearray()

        def send():
            try:
                with writer:
                    writer.write(payload)
            except OSError:
                pass

        def receive():
            while len(out) <= 32768:
                chunk = reader.read(4096)
                if not chunk:
                    break
                out.extend(chunk)
            if len(out) > 32768:
                k.TerminateProcess(proc, 1)

        workers = [Thread(target=f, daemon=True) for f in (send, receive)]
        for t in workers:
            t.start()
        status = k.WaitForSingleObject(proc, WALL_SECONDS * 1000)
        if status:
            k.TerminateProcess(proc, 1)
        for t in workers:
            t.join(1)
        if status:
            raise TimeoutError()
        if not out or len(out) > 32768:
            exitcode = D()
            k.GetExitCodeProcess(proc, ref(exitcode))
            raise OSError(hex(exitcode.value))
        return bytes(out)
