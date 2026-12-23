"""Offline native-dependency checks for the packaged desktop backend."""

from __future__ import annotations

import base64
import json
import os
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory


def check_rendered_file(file_path: Path) -> None:
    from utils.document_assets import render_file_to_images

    images = render_file_to_images(file_path)
    if not images or not all(
        base64.b64decode(image.base64_data).startswith(b"\x89PNG\r\n\x1a\n")
        for image in images
    ):
        raise RuntimeError(f"{file_path.suffix} rendering did not produce PNG images.")


def check_pdf() -> None:
    import fitz

    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), "OfferPilot Linux packaging check")
        document.save("sample.pdf")
    check_rendered_file(Path("sample.pdf"))


def check_docx() -> None:
    words = import_module("aspose.words")

    document = words.Document()
    words.DocumentBuilder(document).write("OfferPilot DOCX preview / 简历预览")
    document.save("sample.docx", words.SaveFormat.DOCX)
    check_rendered_file(Path("sample.docx"))


def check_ocr() -> None:
    from rapidocr_onnxruntime import RapidOCR

    # Initialization loads the bundled ONNX models; it never downloads models.
    RapidOCR()


def check_media() -> None:
    import wave

    import av
    from PIL import Image

    from utils.chat_media import inspect_media, read_media

    path = Path("sample.wav")
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(3200))
    _, data = read_media(path, dict(inspect_media(path), start_ms=0, end_ms=50))
    if not data.startswith(b"RIFF"):
        raise RuntimeError("Audio slicing failed.")
    Image.new("RGB", (4, 4)).save("sample.png")
    for codec in ("libx264", "aac"):
        av.Codec(codec, "w")


def check_catalog() -> None:
    from services.catalog_snapshot import BUNDLED, CatalogSnapshot

    CatalogSnapshot.read(BUNDLED)
    if not BUNDLED.with_name("LICENSE").is_file():
        raise RuntimeError("Missing Models.dev license.")


def check_shell() -> None:
    import asyncio

    from services.shell import LocalShellExecutor, ShellInfo

    executor = LocalShellExecutor(ShellInfo.detect())
    Path("中文 path").mkdir()
    result = asyncio.run(
        executor.execute("check", "echo 你好", str(Path("中文 path").absolute()), 15)
    )
    if result.exit_code != 0 or "你好" not in result.stdout:
        raise RuntimeError(str(result))


def run_self_check() -> int:
    checks: dict[str, Callable[[], None]] = {
        "pdf": check_pdf,
        "docx": check_docx,
        "ocr": check_ocr,
        "catalog": check_catalog,
        "media": check_media,
        "shell": check_shell,
    }
    results: dict[str, dict[str, object]] = {}
    original_directory = Path.cwd()
    logger_preexisting = "utils.logger" in sys.modules
    with TemporaryDirectory(prefix="offerpilot-self-check-") as directory:
        os.chdir(directory)
        try:
            for name, check in checks.items():
                try:
                    check()
                    results[name] = {"ok": True}
                except Exception as error:
                    results[name] = {"ok": False, "error": str(error)}
        finally:
            if not logger_preexisting:
                logger = getattr(sys.modules.get("utils.logger"), "logger", None)
                if logger is not None:
                    logger.remove()
            os.chdir(original_directory)
    ok = all(result["ok"] for result in results.values())
    print(json.dumps({"ok": ok, "checks": results}, ensure_ascii=False))
    return 0 if ok else 1


__all__ = ["run_self_check"]
