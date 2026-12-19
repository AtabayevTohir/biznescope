#!/bin/bash
# BIZNESCOPE — double-click to install (first time) and run locally.
cd "$(dirname "$0")"
echo "== BIZNESCOPE =="
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 topilmadi. https://www.python.org/downloads/ dan o'rnating."; read -n1; exit 1
fi
python3 --version
if [ ! -d .venv ]; then
  echo "Virtual muhit yaratilmoqda..."
  python3 -m venv .venv || { echo "venv xatosi"; read -n1; exit 1; }
fi
source .venv/bin/activate
echo "Paketlar o'rnatilmoqda..."
pip install -q --upgrade pip
pip install -q -r requirements.txt || { echo "pip xatosi"; read -n1; exit 1; }
python manage.py migrate -v0
echo "Demo ma'lumot yaratilmoqda (bugungi sana bo'yicha)..."
python manage.py seed_demo
echo ""
echo "Ochiladi: http://127.0.0.1:8000   (login: stylehouse / Demo2026!)"
echo "To'xtatish: Ctrl+C"
(sleep 2; open "http://127.0.0.1:8000/kirish/") &
python manage.py runserver 127.0.0.1:8000
