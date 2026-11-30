"""Run the configured private Site relay for the lifetime of the PC app."""
import asyncio
import json
import logging
import os
from pathlib import Path
import shutil
import sys

from .control import data_dir


LOGGER = logging.getLogger(__name__)
APP_ROOT = Path(__file__).resolve().parents[1]


def relay_configuration():
    if os.name != 'nt' or not os.environ.get('LOCALAPPDATA'):
        return None
    settings = Path(os.environ['LOCALAPPDATA']) / 'RecruitRadar' / 'site-relay.json'
    script = APP_ROOT.parent / 'sites' / 'recruit-radar-web' / 'bridge' / 'start.ps1'
    shell = shutil.which('pwsh.exe') or shutil.which('powershell.exe')
    if not (settings.is_file() and script.is_file() and shell):
        return None
    try:
        current = json.loads((APP_ROOT / 'data' / 'active-runtime.json').read_text(encoding='utf-8-sig'))
        port = int(sys.argv[sys.argv.index('--port') + 1]) if '--port' in sys.argv else int(current['port'])
        runtime = (APP_ROOT / current['data_dir']).resolve()
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None
    if runtime != data_dir() or not runtime.is_relative_to(APP_ROOT / 'data') or not 1024 <= port <= 65535:
        return None
    return shell, script, port


async def supervise_site_relay(shell, script, port):
    env = {**os.environ, 'RADAR_LOCAL_ORIGIN': f'http://127.0.0.1:{port}', 'RADAR_PARENT_PID': str(os.getpid())}
    while True:
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                shell, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(script),
                env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            code = await process.wait()
            if code:
                LOGGER.warning('Private Site relay stopped with exit code %s. Retrying in 30 seconds.', code)
        except OSError:
            LOGGER.warning('Private Site relay could not start. Retrying in 30 seconds.')
        finally:
            if process is not None and process.returncode is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
                await process.wait()
        await asyncio.sleep(30)
