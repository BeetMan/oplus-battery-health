#!/bin/zsh
cd "$(dirname "$0")" || exit 1

for py in /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 "$(command -v python3)" /usr/bin/python3; do
  if [ -n "$py" ] && [ -x "$py" ] && "$py" -c "import tkinter" >/dev/null 2>&1; then
    exec "$py" ./battery_gui.py
  fi
done

echo "未找到带 tkinter 的 python3。"
exit 1
