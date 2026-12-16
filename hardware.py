import ctypes as c
import os
import platform


def devices():
    cpu = platform.processor() or platform.machine()
    memory = "内存未知"
    gpus = []
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            pass

        class Memory(c.Structure):
            _fields_ = [("length", c.c_uint32), ("load", c.c_uint32), ("sizes", c.c_uint64 * 7)]

        class Display(c.Structure):
            _fields_ = [("cb", c.c_uint32), ("device", c.c_wchar * 32),
                        ("name", c.c_wchar * 128), ("flags", c.c_uint32),
                        ("id", c.c_wchar * 128), ("key", c.c_wchar * 128)]

        status = Memory(c.sizeof(Memory))
        if c.windll.kernel32.GlobalMemoryStatusEx(c.byref(status)):
            memory = f"{status.sizes[0] / 2**30:.1f} GB 内存"
        display = Display(c.sizeof(Display))
        i = 0
        while c.windll.user32.EnumDisplayDevicesW(None, i, c.byref(display), 0):
            if display.name and display.name not in gpus and not display.flags & 8:
                gpus.append(display.name)
            i += 1
    return f"{cpu}  ·  {os.cpu_count() or 1} 线程  ·  {memory}  ·  " + (" / ".join(gpus) or "未识别显卡")


def automatic_workers(roots):
    # Leave room for the desktop, the decoder buffers and other applications.
    limit = min(6, max(1, (os.cpu_count() or 2) // 3))
    if os.name == "nt":
        status = (c.c_uint64 * 8)()
        status[0] = c.sizeof(status)
        if c.windll.kernel32.GlobalMemoryStatusEx(c.byref(status)):
            limit = min(limit, max(1, status[2] // (1536 * 1024**2)))
        if any(c.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 4 for path in roots):
            limit = min(limit, 3)
    return limit


def bytes_read():
    if os.name == "nt":
        stats = (c.c_uint64 * 6)()
        if c.windll.kernel32.GetProcessIoCounters(c.c_void_p(-1), c.byref(stats)):
            return stats[3]
    return None
