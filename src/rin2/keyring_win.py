"""Explicit setup and lookup for one Windows generic credential, never enumerate."""
import ctypes as ct
from ctypes import wintypes as w
import re

TARGET = "Rin2/DeepSeek"
_GENERIC = 1
_LOCAL_MACHINE = 2  # Same user, local machine. Does not roam.
_NOT_FOUND = 1168


class _Credential(ct.Structure):
    _fields_ = [
        ("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
        ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME),
        ("CredentialBlobSize", w.DWORD), ("CredentialBlob", ct.c_void_p),
        ("Persist", w.DWORD), ("AttributeCount", w.DWORD), ("Attributes", ct.c_void_p),
        ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR),
    ]


def _api():
    dll = ct.WinDLL("Advapi32.dll", use_last_error=True)
    dll.CredReadW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ct.POINTER(ct.POINTER(_Credential))]
    dll.CredReadW.restype = w.BOOL
    dll.CredWriteW.argtypes = [ct.POINTER(_Credential), w.DWORD]
    dll.CredWriteW.restype = w.BOOL
    dll.CredFree.argtypes = [ct.c_void_p]
    dll.CredFree.restype = None
    return dll


def valid(value):
    return isinstance(value, str) and bool(re.fullmatch(r"sk-[a-zA-Z0-9_-]{16,240}", value))


def read_key():
    api = _api()
    ptr = ct.POINTER(_Credential)()
    if not api.CredReadW(TARGET, _GENERIC, 0, ct.byref(ptr)):
        code = ct.get_last_error()
        if code == _NOT_FOUND:
            return None
        raise OSError(code, "Windows credential lookup failed")
    try:
        cred = ptr.contents
        if not cred.CredentialBlob or not 0 < cred.CredentialBlobSize <= 512:
            raise ValueError("invalid credential")
        value = ct.string_at(cred.CredentialBlob, cred.CredentialBlobSize).decode("utf-16-le")
        if not valid(value):
            raise ValueError("unexpected credential format")
        return value
    finally:
        api.CredFree(ptr)


def _save(value):
    if not valid(value):
        raise ValueError("invalid key format")
    api = _api()
    raw = ct.create_unicode_buffer(value)
    try:
        cred = _Credential(Type=_GENERIC, TargetName=TARGET, UserName="api.deepseek.com",
                           Comment="Rin2 - DeepSeek API", Persist=_LOCAL_MACHINE,
                           CredentialBlob=ct.addressof(raw), CredentialBlobSize=len(value) * 2)
        if not api.CredWriteW(ct.byref(cred), 0):
            raise OSError(ct.get_last_error(), "Windows credential write failed")
        if read_key() != value:
            raise OSError("credential verification failed")
    finally:
        ct.memset(ct.addressof(raw), 0, ct.sizeof(raw))


def setup():
    import tkinter as tk
    from tkinter import messagebox, ttk
    root = tk.Tk()
    root.title("Rin · 二代记忆系统  |  本机凭据设置")
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=24)
    frame.grid()
    font = ("Microsoft YaHei UI", 10)
    ttk.Label(frame, text="粘贴 DeepSeek 官方 API 密钥", font=(font[0], 14, "bold")).grid(
        row=0, columnspan=2, sticky="w")
    ttk.Label(frame, text="仅保存到当前用户的 Windows 凭据管理器  ·  Rin2/DeepSeek\n"
                          "本窗口不联网。请勿将密钥发到聊天中。", font=font).grid(
        row=1, columnspan=2, sticky="w", pady=(10, 15))
    entry = ttk.Entry(frame, width=48, show="●", exportselection=False, font=("Consolas", 12))
    entry.grid(row=2, columnspan=2, sticky="we", ipady=5)
    state = ttk.Label(frame, text="在上方按 Ctrl + V 粘贴，再点「保存并核对」。", font=font)
    state.grid(row=3, columnspan=2, sticky="w", pady=(7, 20))
    success = False

    def save(event=None):
        nonlocal success
        value = entry.get().strip()
        if not valid(value):
            state.configure(text="格式不符，请检查是否复制了完整的 sk- 开头的密钥。")
            return
        try:
            if read_key() is not None and not messagebox.askyesno(
                    "替换现有配置", "已存在 Rin2/DeepSeek，是否用本次输入替换？", parent=root):
                return
            _save(value)
        except (ValueError, OSError):
            state.configure(text="未能保存或核对。可取消后在聊天里告诉 Rin。")
            return
        entry.delete(0, "end")
        success = True
        root.destroy()

    ttk.Button(frame, text="取消", command=root.destroy).grid(row=4, column=0, sticky="w")
    ttk.Button(frame, text="保存并核对", command=save).grid(row=4, column=1, sticky="e")
    root.bind("<Return>", save)
    root.bind("<Escape>", lambda event: root.destroy())
    root.update_idletasks()
    x = max(0, (root.winfo_screenwidth() - root.winfo_width()) // 2)
    y = max(0, (root.winfo_screenheight() - root.winfo_height()) // 3)
    root.geometry(f"+{x}+{y}")
    root.lift()
    root.attributes("-topmost", True)
    root.after(1000, lambda: root.attributes("-topmost", False))
    entry.focus_force()
    root.mainloop()
    print("saved and verified" if success else "cancelled")


if __name__ == "__main__":
    setup()
