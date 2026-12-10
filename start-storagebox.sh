#!/bin/sh
# Startet foto-versand-storagebox.py mit der virtuellen Python-Umgebung des Repositories
# (wird vom systemd-Dienst gps-foto.service verwendet, geht aber auch von Hand).
cd "$(dirname "$0")" || exit 1

if [ -x venv/bin/python ]; then
    PY=venv/bin/python
elif [ -x .venv/bin/python ]; then
    PY=.venv/bin/python
else
    echo "Keine virtuelle Python-Umgebung gefunden (venv/ oder .venv/)" >&2
    exit 1
fi

# -u: Ausgaben sofort ins Journal schreiben (journalctl -u gps-foto -f)
exec "$PY" -u foto-versand-storagebox.py
