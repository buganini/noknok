import sys

VERSION = "1.1"
BLE_WORKER_FLAG = "--ble-worker"


def main():
    if BLE_WORKER_FLAG in sys.argv[1:]:
        # A packaged build has no Python interpreter to run the worker module
        # with, so the application's own executable doubles as the BLE worker.
        from discovery import ble_worker
        ble_worker.run()
        return
    if "--version" in sys.argv[1:]:
        print(VERSION)
        return
    if sys.platform == "win32":
        # Run as "python main.py", the taskbar would otherwise group the window
        # under Python and show Python's icon instead of the window's.
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("buganini.noknok")
        except (AttributeError, OSError):
            pass
    from gui import NoknokApp
    NoknokApp(VERSION).run()


if __name__ == "__main__":
    main()
