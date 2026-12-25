"""Run local media tools with a deadline and cooperative cancellation."""

import locale
import shutil
import subprocess
from pathlib import Path
from threading import Event
from time import monotonic

from .errors import NoteFlowError


class Cancelled(Exception):
    pass


def check_cancelled(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled


def _stderr_summary(raw: bytes | None, limit: int = 180) -> str:
    if not raw or limit <= 0:
        return ""
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        decoded = raw.decode(locale.getpreferredencoding(False), errors="replace")
    for line in reversed(decoded.splitlines()):
        summary = line.strip()
        if summary:
            return summary if len(summary) <= limit else summary[:limit - 1] + "…"
    return ""


def run_tool(command: str, stage: str, timeout: int, args: tuple[str, ...], cancel: Event | None = None) -> bytes:
    check_cancelled(cancel)
    executable = shutil.which(command)
    if executable is None:
        raise NoteFlowError("TOOL_NOT_FOUND", stage, f"找不到 {Path(command).name}，请在工具设置中检查路径。")
    code = {"render": "SYNTH_FAILED", "separate": "SEPARATION_FAILED", "pitch": "INFERENCE_FAILED"}.get(stage, "DECODE_FAILED")
    try:
        with subprocess.Popen(
            [str(Path(executable).resolve()), *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            deadline = monotonic() + timeout
            try:
                while True:
                    check_cancelled(cancel)
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise NoteFlowError(code, stage, "媒体工具运行超时，请检查文件或重试。")
                    try:
                        output, err = process.communicate(timeout=min(remaining, 0.2) if cancel else remaining)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
            if process.returncode:
                if stage == "pitch":
                    message = "音高复核失败，请检查推理环境是否安装 torchcrepe，或在工具设置中停用该环境。"
                elif stage == "separate":
                    message = "分轨失败，请检查 Demucs 环境和首次下载模型所需的网络。"
                else:
                    message = f"{Path(command).name} 处理失败，请检查输入文件和工具版本。"
                raise NoteFlowError(code, stage, message, detail=_stderr_summary(err))
    except OSError as exc:
        raise NoteFlowError(code, stage, f"无法运行 {Path(command).name}。") from exc
    check_cancelled(cancel)
    return output
