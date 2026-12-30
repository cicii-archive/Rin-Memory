"""A lazy, private Ollama child owned by the Windows engine process."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

from .ollama import Ollama, Unavailable


def job_for(process):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION begins with two LARGE_INTEGERs
    # and a DWORD LimitFlags. Pass the full, zero-initialized native record.
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.restype = wintypes.HANDLE
    job = wintypes.HANDLE(api.CreateJobObjectW(None, None))
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ctypes.create_string_buffer(144 if ctypes.sizeof(ctypes.c_void_p)==8 else 112)
    wintypes.DWORD.from_buffer(limits,16).value = 0x2000  # KILL_ON_JOB_CLOSE
    if not (api.SetInformationJobObject(job,9,ctypes.byref(limits),ctypes.sizeof(limits))
            and api.AssignProcessToJobObject(job,wintypes.HANDLE(int(process._handle)))):
        error = ctypes.get_last_error()
        api.CloseHandle(job)
        raise ctypes.WinError(error)
    return job


class Dedicated:
    def __init__(self, home, root):
        self.home = home/"ollama"
        self.root = Path(root)
        self.lock = threading.Lock()
        self.process = self.job = self.client = None
        self.retry_at = 0

    def close(self):
        if self.job:
            ctypes.windll.kernel32.CloseHandle(self.job)
            self.job = None
        elif self.process and self.process.poll() is None:
            self.process.terminate()
        if self.process:
            self.process.wait(5)
        self.process = self.client = None

    def _start(self):
        self.home.mkdir(exist_ok=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = sock.getsockname()[1]
        env = {k:v for k,v in os.environ.items() if k.upper() in {
            "SYSTEMROOT","SYSTEMDRIVE","WINDIR","PATH","TEMP","TMP","COMSPEC","PROGRAMFILES",
            "PROGRAMDATA","LOCALAPPDATA","APPDATA","PATHEXT"}}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), OLLAMA_HOST=f"127.0.0.1:{port}",
                   OLLAMA_MODELS=str(self.root/"models"), OLLAMA_NO_CLOUD="1", OLLAMA_NOPRUNE="1")
        self.process = subprocess.Popen([str(self.root/"ollama.exe"),"serve"],cwd=self.home,env=env,
            creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.job = job_for(self.process)
        self.client = Ollama(port)

    def identity(self, timeout=2):
        with self.lock:
            if not self.process or self.process.poll() is not None:
                self.close()
                if time.monotonic() < self.retry_at:
                    raise Unavailable("local model cooling down")
                self.retry_at = time.monotonic()+30
                try:
                    self._start()
                    # Startup happens in the asynchronous vector lane. GPU discovery
                    # frequently takes longer than an ordinary identity request.
                    deadline = time.monotonic()+12
                    while time.monotonic() < deadline and self.process.poll() is None:
                        try:
                            return self.client.identity(.25)
                        except Unavailable:
                            time.sleep(.05)
                    raise Unavailable("dedicated model startup failed")
                except (OSError, Unavailable):
                    self.close()
                    raise Unavailable("local BGE-M3 unavailable") from None
        return self.client.identity(timeout)

    def embed(self, texts, timeout=30):
        if not self.process or self.process.poll() is not None:
            raise Unavailable("dedicated model stopped")
        return self.client.embed(texts,timeout)
