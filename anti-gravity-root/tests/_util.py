"""Tiny stdlib test helpers: keeps the suite dependency-free (plug-and-play)."""
from __future__ import annotations

import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Type


@contextmanager
def workspace(tmp: Path) -> Iterator[Path]:
    """Cleaned-up temp dir (replaces pytest's tmp_path fixture)."""
    with tempfile.TemporaryDirectory(prefix="antigravity-") as d:
        yield Path(d)


@contextmanager
def raises(exc_type: Type[BaseException], match: str | None = None) -> Iterator[None]:
    try:
        yield
    except exc_type as exc:
        if match is not None and not re.search(match, str(exc)):
            raise AssertionError(
                f"raised {type(exc).__name__}: {exc!r} (expected match {match!r})"
            ) from exc
        return
    except BaseException as exc:  # noqa: BLE001
        raise AssertionError(
            f"expected {exc_type.__name__}, got {type(exc).__name__}: {exc}"
        ) from exc
    raise AssertionError(f"expected {exc_type.__name__} to be raised")
