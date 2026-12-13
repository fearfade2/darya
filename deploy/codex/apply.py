"""Install only confirmed, non-stale source edits. Never execute a shell from a message."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from urllib.request import urlopen

ROOT = Path('/data/workspace/darya')
PROTECTED = {'app/owner_codex.py', 'app/telegram.py', 'app/security.py', 'app/authority.py'}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def validate(root, patch):
    if not isinstance(patch, dict) or len(patch) > 24:
        raise ValueError('files')
    for name, (old, text) in patch.items():
        if name in PROTECTED or not re.fullmatch(
                r'(?:(?:app|tests)/[a-zA-Z0-9_]+\.py|web/[a-zA-Z0-9_][a-zA-Z0-9_.-]*\.(?:js|css|html))', name):
            raise ValueError('path')
        path = root / name
        if path.is_symlink() or path.parent.is_symlink() or old != digest(path):
            raise ValueError('conflict')
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > 1_000_000:
            raise ValueError('body')
        if name.endswith('.py'):
            compile(text, name, 'exec')
        elif name.endswith('.js'):
            subprocess.run(['/usr/local/bin/node', '--check', '-'], input=text.encode(), check=True,
                           capture_output=True, timeout=10)


def replace(path, raw):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(raw)
        os.fchmod(f.fileno(), 0o644)
    Path(f.name).replace(path)


def service(action):
    subprocess.run(['/usr/bin/sudo', '-n', '/usr/bin/systemctl', action, 'darya.service'],
                   check=True, timeout=65)


def healthy():
    for _ in range(24):
        try:
            with urlopen('http://127.0.0.1:8790/api/health', timeout=2) as r:
                if json.load(r).get('ok') is True:
                    return True
        except (OSError, ValueError):
            pass
        time.sleep(1)
    return False


def install(root, patch):
    validate(root, patch)
    backup = root / 'data/codex-backups' / str(time.time_ns())
    backup.mkdir(mode=0o700, parents=True)
    written = []
    service('stop')
    try:
        validate(root, patch)
        for name, (old, text) in patch.items():
            path = root / name
            if old:
                (backup / name).parent.mkdir(exist_ok=True)
                shutil.copyfile(path, backup / name)
            replace(path, text.encode())
            written.append(name)
        service('start')
        if not healthy():
            raise RuntimeError('health')
    except Exception:
        if written:
            service('stop')
        for name in reversed(written):
            if patch[name][0]:
                replace(root / name, (backup / name).read_bytes())
            else:
                (root / name).unlink(missing_ok=True)
        service('start')
        if not healthy():
            return 'Сервис не запустился после отката. Проверь журнал на сервере.'
        return 'Установка отменена. Даша запущена с прежним кодом.'
    return f'Даша перезапущена. Изменено файлов — {len(written)}. Проверка сервиса прошла.'


def main():
    data = ROOT / 'data'
    request = data / 'codex-request.json'
    running = data / 'codex-running.json'
    request.replace(running)
    try:
        if running.is_symlink() or running.stat().st_size > 2_500_000:
            raise ValueError
        job = json.loads(running.read_text())
        owner = int(os.environ['DARYA_CODEX_OWNER'])
        if owner <= 0 or job['owner'] != owner or not 0 <= time.time()-job['created'] <= 60:
            raise ValueError
        with sqlite3.connect(f'file:{data}/alisa.sqlite?mode=ro', uri=True) as db:
            row = db.execute("SELECT value FROM settings WHERE key='owner_id'").fetchone()
            if row and json.loads(row[0]) != owner:
                raise ValueError
            if db.execute("SELECT 1 FROM pending_replies WHERE status IN ('dispatch','running','pending')").fetchone():
                raise RuntimeError('busy')
        if bool(job['changes']) == job['restart']:
            raise ValueError
        result = install(ROOT, job['changes'])
    except Exception as e:
        result = 'Запрос не завершён. Проверь состояние сервиса и исходники. Причина — ' + type(e).__name__
    finally:
        running.unlink(missing_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%d.%m %H:%M UTC')
    (data / 'codex-result.txt').write_text(stamp + ' · ' + result)


if __name__ == '__main__':
    main()
