import shutil
import sys
from threading import Event, Timer
from time import monotonic

import pytest

from noteflow.errors import NoteFlowError
from noteflow.process import Cancelled, run_tool


def test_failed_media_tool_preserves_last_nonempty_stderr_line():
    script = "import sys; sys.stderr.write('Traceback (most recent call last):\\n  ValueError: bad audio\\n \\n'); sys.exit(1)"
    with pytest.raises(NoteFlowError) as error:
        run_tool(sys.executable, "decode", 10, ("-c", script))
    assert error.value.detail == "ValueError: bad audio"


def test_cancel_interrupts_a_running_media_tool():
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg must be on PATH")
    cancel = Event()
    timer = Timer(0.25, cancel.set)
    started = monotonic()
    timer.start()
    try:
        with pytest.raises(Cancelled):
            run_tool(ffmpeg, "decode", 30, (
                "-nostdin", "-v", "error", "-re", "-f", "lavfi", "-i", "anullsrc", "-t", "15", "-f", "null", "-",
            ), cancel)
    finally:
        timer.cancel()
    assert monotonic() - started < 5
