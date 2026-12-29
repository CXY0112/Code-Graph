"""Show a native folder dialog on the machine running Code Graph."""

import json
import sys
from tkinter import Tk, filedialog


def main():
    root = Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        path = filedialog.askdirectory(parent=root, title="选择 Python 项目目录",
                                       initialdir=sys.argv[1], mustexist=True)
    finally:
        root.destroy()
    print(json.dumps(path or ""))


if __name__ == "__main__":
    main()
