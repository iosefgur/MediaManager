import io
import os

from PIL import Image
from sqlalchemy import text

from backend.core.cli import _scan_and_wait


async def test_scan_wait_processes_follow_up_jobs(settings, engine, capsys, tmp_path):
    settings = settings.model_copy(update={"library_root": tmp_path / "scanlib"})
    folder = settings.library_root / "2021" / "03" / "04"
    folder.mkdir(parents=True, exist_ok=True)
    out = io.BytesIO()
    Image.new("RGB", (800, 600), tuple(os.urandom(3))).save(out, "JPEG")
    path = folder / "private-name.jpg"
    path.write_bytes(out.getvalue())
    os.utime(path, (1_600_000_000, 1_600_000_000))  # the scanner skips very recent files
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM scan_runs"))
        await conn.execute(text("DELETE FROM jobs"))
    await _scan_and_wait(settings)
    printed = capsys.readouterr().out
    assert "scan completed" in printed and "files_added=1" in printed
    assert "make_previews done" in printed and "extract_metadata done" in printed
    assert "private-name" not in printed and "2021" not in printed
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM jobs WHERE status = 'queued'"))).scalar_one() == 0
