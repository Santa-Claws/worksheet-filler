"""Local LibreOffice previews in a network/filesystem-isolated process."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

from pypdf import PdfReader


def render_docx(source: Path, destination: Path, *, checkpoint, timeout: float = 120,
                expected_texts: list[str] | None = None) -> dict:
    if not 1 <= timeout <= 600:
        raise ValueError('INVALID_RENDER_TIMEOUT')
    checkpoint()
    if not shutil.which('soffice') or not shutil.which('bwrap') or not shutil.which('prlimit'):
        raise ValueError('ISOLATED_RENDERER_UNAVAILABLE')
    source, destination = Path(source).resolve(), Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    process = None
    with tempfile.TemporaryDirectory(prefix='.render-', dir=destination.parent) as temporary:
        work = Path(temporary)
        for folder in ('profile', 'home', 'tmp', 'out'):
            (work / folder).mkdir(mode=0o700)
        shutil.copyfile(source, work / 'input.docx')
        # Force macros off and disable update of linked resources even though
        # network access and access to the host's document tree are denied.
        (work / 'profile' / 'registrymodifications.xcu').write_text('''<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
</oor:items>''')
        command = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
                   '--clearenv', '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', '/work/home',
                   '--setenv', 'TMPDIR', '/work/tmp', '--setenv', 'LANG', 'C.UTF-8', '--setenv', 'SAL_USE_VCLPLUGIN', 'svp',
                   '--dir', '/etc']
        for directory in ('/usr', '/lib', '/lib64', '/etc/fonts', '/etc/libreoffice'):
            if Path(directory).exists():
                command += ['--ro-bind', directory, directory]
        command += ['--symlink', 'usr/bin', '/bin', '--symlink', 'usr/sbin', '/sbin',
                    '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--bind', str(work), '/work',
                    '--chdir', '/work', '--', '/usr/bin/prlimit', '--cpu=90', '--as=2147483648',
                    '--fsize=209715200', '--nofile=256', '--', '/usr/bin/soffice',
                    '-env:UserInstallation=file:///work/profile', '--headless', '--norestore', '--nodefault', '--nolockcheck',
                    '--convert-to', 'pdf:writer_pdf_Export', '--outdir', '/work/out', '/work/input.docx']
        deadline = time.monotonic() + timeout
        try:
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       start_new_session=True, close_fds=True)
            while process.poll() is None:
                checkpoint()
                if time.monotonic() >= deadline:
                    raise ValueError('RENDER_TIMEOUT')
                try:
                    process.wait(timeout=.15)
                except subprocess.TimeoutExpired:
                    pass
            checkpoint()
            output = work / 'out' / 'input.pdf'
            if process.returncode or not output.is_file():
                raise ValueError('RENDER_FAILED')
            reader = PdfReader(output)
            max_pages = int(os.getenv('MAX_RENDER_PAGES', '200'))
            if not reader.pages or len(reader.pages) > max_pages:
                raise ValueError('RENDER_PAGE_LIMIT')
            text = ' '.join((page.extract_text() or '') for page in reader.pages)
            normalize = lambda s: ''.join(s.split()).casefold()
            missing = [s[:120] for s in (expected_texts or []) if normalize(s) not in normalize(text)]
            checkpoint()
            os.replace(output, destination)
            return {'renderer': 'LibreOffice', 'pages': len(reader.pages),
                    'verification_level': 'rendered_only' if missing else 'rendered_text_checked',
                    'warnings': ['LibreOffice preview; substituted fonts can change pagination. Visual review remains required.'] +
                                (['Some approved answer text was not found in the preview; inspect possible clipping or glyph issues.'] if missing else [])}
        finally:
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
