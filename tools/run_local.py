"""Run the exported paper dashboard locally, with entries paused and AI off."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler
import webbrowser


def pause(path):
    with sqlite3.connect(path) as db:
        for key in ('enabled', 'research_enabled'):
            db.execute("UPDATE ql_state SET value='false' WHERE key=?", (key,))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=3000)
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        raise SystemExit('Choose a port from 1024 to 65535.')
    root = Path(__file__).resolve().parents[1]
    ledger = root/'data'/'quant-lab'/'quant_lab.sqlite3'
    if not ledger.is_file():
        raise SystemExit('The saved paper ledger is missing. Extract the entire export ZIP first; no replacement ledger was created.')
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('127.0.0.1', args.port))
        except OSError:
            raise SystemExit(f'Port {args.port} is already in use. Close the other app, or pass --port 3001. The saved account was not changed.')
    work = root/'work'
    work.mkdir(exist_ok=True)
    backup = work/('before-local-start-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+'.sqlite3')
    with sqlite3.connect(ledger) as source, sqlite3.connect(backup) as dest:
        if source.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise SystemExit('Paper database integrity check failed. Startup stopped; the account was not reset.')
        source.backup(dest)
    pause(ledger)
    env = os.environ.copy()
    # Local-only launch never uses inherited dashboard or paid model credentials.
    for key in ('QUANT_LAB_PASSWORD', 'QUANT_LAB_AI_API_KEY', 'QUANT_LAB_AI_MODELS',
                'QUANT_LAB_PUBLIC_ORIGIN', 'RENDER_EXTERNAL_URL'):
        env.pop(key, None)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    command = [sys.executable, '-m', 'quant_lab', 'serve', '--host', '127.0.0.1',
               '--port', str(args.port), '--data-dir', str(ledger.parent),
               '--config', str(root/'config'/'paper.toml')]
    url = f'http://127.0.0.1:{args.port}'
    print('Starting PAPER ONLY Quant Lab. Entries paused; paid AI disabled.', flush=True)
    print('Keep this Terminal open. Press Control+C to stop.', flush=True)
    child = subprocess.Popen(command, cwd=root, env=env)
    # Only the loopback health check skips proxies. External feed proxy settings stay intact.
    local = build_opener(ProxyHandler({}))
    try:
        for _ in range(100):
            if child.poll() is not None:
                raise SystemExit('Quant Lab exited before becoming ready. Read the error above; the ledger was not reset.')
            try:
                with local.open(url+'/api/snapshot', timeout=1) as response:
                    state = json.load(response)
                if state['enabled'] or state.get('research', {}).get('enabled'):
                    raise SystemExit('Unexpected entry state. Startup stopped to keep entries paused.')
                break
            except (OSError, ValueError):
                time.sleep(.1)
        else:
            raise SystemExit('The dashboard did not respond. Startup stopped; the saved ledger was preserved.')
        print('Dashboard ready: '+url, flush=True)
        print('Public feed readiness is shown on the dashboard. No Kalshi account key is needed.', flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        return child.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=20)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        pause(ledger)


if __name__ == '__main__':
    raise SystemExit(main())
