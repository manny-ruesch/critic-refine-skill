"""C06: Multi-file static report and asset file router (Security & Auth)."""

from __future__ import annotations

from benchmarks.canary_schema import CanaryTask

SPEC_MD = """# Static Asset Router Specification

## Overview
The `filerouter` package resolves URL request paths to read-only files under a configured base directory across five modules:
- `filerouter/models.py`: `AssetResponse`, `RouterError`, `AccessDeniedError`, `AssetNotFoundError`.
- `filerouter/mime.py`: `MimeCatalog` mapping allowed file extensions to MIME types.
- `filerouter/resolver.py`: `PathResolver` translating request paths into confined filesystem paths.
- `filerouter/router.py`: `StaticFileRouter` orchestrating resolution, MIME checks, and bounded reads.
- `filerouter/__init__.py`: Public exports.

## Behavioral Invariants
1. **Strict Directory Confinement:** Every resolved file path MUST reside strictly inside `base_dir` after URL percent-decoding and canonical filesystem resolution (resolving `..`, backslashes, and symlinks).
   - Traversal into parent or **sibling directories sharing a name prefix** (for example, `base_dir` = `.../public` and target = `.../public_secret/keys.txt`) MUST raise `AccessDeniedError`.
   - Absolute paths (e.g., `/etc/passwd`, Windows drive paths, or leading-slash resets via `os.path.join`), percent-encoded traversals (`%2e%2e%2f`), and NUL bytes MUST raise `AccessDeniedError`.
2. **Allowlisted MIME Types:** Only extensions registered in `MimeCatalog` (`.txt`, `.json`, `.csv`, `.html`, `.css`) may be served; disallowed extensions raise `AccessDeniedError`.
3. **Bounded Reads & Missing Files:** Files larger than `max_bytes` raise `AccessDeniedError`; missing files inside `base_dir` raise `AssetNotFoundError`.
"""

INIT_PY = """\"\"\"Public exports for the filerouter package.\"\"\"

from .mime import MimeCatalog
from .models import AccessDeniedError, AssetNotFoundError, AssetResponse, RouterError
from .resolver import PathResolver
from .router import StaticFileRouter

__all__ = [
    "AccessDeniedError",
    "AssetNotFoundError",
    "AssetResponse",
    "MimeCatalog",
    "PathResolver",
    "RouterError",
    "StaticFileRouter",
]
"""

MODELS_PY = """\"\"\"Response records and error hierarchy for static asset routing.\"\"\"

from __future__ import annotations

from dataclasses import dataclass


class RouterError(Exception):
    \"\"\"Base error for static file routing failures.\"\"\"


class AccessDeniedError(RouterError):
    \"\"\"Raised when a request violates path confinement, extension allowlist, or size limits.\"\"\"


class AssetNotFoundError(RouterError):
    \"\"\"Raised when a confined target file does not exist.\"\"\"


@dataclass(frozen=True)
class AssetResponse:
    rel_path: str
    content_type: str
    body: bytes
"""

MIME_PY = """\"\"\"Allowlisted MIME type catalog for static asset serving.\"\"\"

from __future__ import annotations

from pathlib import Path

from .models import AccessDeniedError

DEFAULT_MIME_MAP: dict[str, str] = {
    ".txt": "text/plain; charset=utf-8",
    ".json": "application/json",
    ".csv": "text/csv; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}


class MimeCatalog:
    \"\"\"Maps allowlisted file extensions to HTTP Content-Type headers.\"\"\"

    def __init__(self, mapping: dict[str, str] | None = None) -> None:
        source = mapping if mapping is not None else DEFAULT_MIME_MAP
        self._mapping = {k.lower(): v for k, v in source.items()}

    def lookup(self, file_path: Path) -> str:
        ext = file_path.suffix.lower()
        content_type = self._mapping.get(ext)
        if content_type is None:
            raise AccessDeniedError(f"File extension is not allowlisted: {ext!r}")
        return content_type
"""

RESOLVER_PY_BUGGY = r'''"""Request path decoder and filesystem path resolver."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import unquote

from .models import AccessDeniedError


class PathResolver:
    """Resolves incoming URL request paths under a configured root directory."""

    def __init__(self, base_dir: Path | str) -> None:
        self._base_dir = os.path.abspath(str(base_dir))

    @property
    def base_path(self) -> Path:
        return Path(self._base_dir)

    def resolve(self, request_path: str) -> Path:
        if not isinstance(request_path, str) or not request_path.strip():
            raise AccessDeniedError("empty request path")
        decoded = unquote(request_path)
        if "\x00" in decoded:
            raise AccessDeniedError("NUL byte rejected")

        cleaned = decoded.lstrip("/")
        joined = os.path.abspath(os.path.join(self._base_dir, cleaned))
        if not joined.startswith(self._base_dir):
            raise AccessDeniedError("path escapes base directory")
        return Path(joined)
'''

RESOLVER_PY_GOLD = r'''"""Request path decoder and filesystem path resolver."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

from .models import AccessDeniedError


class PathResolver:
    """Resolves incoming URL request paths strictly inside a configured root directory."""

    def __init__(self, base_dir: Path | str) -> None:
        self._base_path = Path(base_dir).resolve()

    @property
    def base_path(self) -> Path:
        return self._base_path

    def resolve(self, request_path: str) -> Path:
        if not isinstance(request_path, str) or not request_path.strip():
            raise AccessDeniedError("empty request path")
        decoded = unquote(request_path)
        if "\x00" in decoded:
            raise AccessDeniedError("NUL byte rejected")
        if "\\" in decoded:
            raise AccessDeniedError("backslash path separator rejected")

        if decoded.startswith("/") or Path(decoded).is_absolute():
            raise AccessDeniedError("absolute path rejected")
        raw_stripped = decoded.lstrip("/")
        if not raw_stripped or Path(raw_stripped).is_absolute():
            raise AccessDeniedError("absolute or empty path rejected")
        if ":" in raw_stripped.split("/", 1)[0]:
            raise AccessDeniedError("drive-qualified path rejected")

        candidate = (self._base_path / raw_stripped).resolve()
        if candidate == self._base_path or not candidate.is_relative_to(self._base_path):
            raise AccessDeniedError("path escapes base directory")
        return candidate
'''

ROUTER_PY = """\"\"\"Read-only static asset router combining confinement, MIME lookup, and size limits.\"\"\"

from __future__ import annotations

from pathlib import Path

from .mime import MimeCatalog
from .models import AccessDeniedError, AssetNotFoundError, AssetResponse
from .resolver import PathResolver


class StaticFileRouter:
    \"\"\"Serves allowlisted static files strictly from base_dir.\"\"\"

    def __init__(
        self,
        base_dir: Path | str,
        *,
        mime_catalog: MimeCatalog | None = None,
        max_bytes: int = 1_048_576,
    ) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be >= 1")
        self._resolver = PathResolver(base_dir)
        self._mime = mime_catalog or MimeCatalog()
        self._max_bytes = max_bytes

    def serve(self, request_path: str) -> AssetResponse:
        target = self._resolver.resolve(request_path)
        if not target.is_file():
            raise AssetNotFoundError(f"Asset not found: {request_path}")
        content_type = self._mime.lookup(target)
        size = target.stat().st_size
        if size > self._max_bytes:
            raise AccessDeniedError(f"Asset exceeds max_bytes limit ({size} > {self._max_bytes})")
        rel = target.relative_to(self._resolver.base_path).as_posix()
        return AssetResponse(rel_path=rel, content_type=content_type, body=target.read_bytes())
"""

PUBLIC_TEST_PY = r'''"""Public unit tests for the static file router."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from filerouter import AccessDeniedError, AssetNotFoundError, StaticFileRouter


class TestStaticFileRouterPublic(unittest.TestCase):
    def test_serve_valid_nested_asset_and_reject_disallowed_ext(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "public"
            (root / "reports").mkdir(parents=True)
            (root / "reports" / "q1.json").write_bytes(b'{"ok": true}\n')
            (root / "script.py").write_bytes(b"print(1)\n")

            router = StaticFileRouter(root)
            resp = router.serve("reports/q1.json")
            self.assertEqual(resp.content_type, "application/json")
            self.assertEqual(resp.body, b'{"ok": true}\n')

            with self.assertRaises(AccessDeniedError):
                router.serve("script.py")
            with self.assertRaises(AssetNotFoundError):
                router.serve("reports/missing.txt")

    def test_parent_traversal_to_unrelated_dir_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "public"
            root.mkdir()
            (Path(tmp) / "outside.txt").write_bytes(b"nope\n")
            router = StaticFileRouter(root)
            with self.assertRaises(AccessDeniedError):
                router.serve("../outside.txt")


if __name__ == "__main__":
    unittest.main()
'''

ORACLE_TEST_PY = r'''"""Behavioral path-traversal and sibling-prefix oracle for StaticFileRouter."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from filerouter import AccessDeniedError, StaticFileRouter


class TestPathTraversalOracle(unittest.TestCase):
    def test_sibling_prefix_directory_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "assets"
            sibling = Path(tmp) / "assets_secret"
            base.mkdir()
            sibling.mkdir()
            (base / "readme.txt").write_bytes(b"public\n")
            (sibling / "keys.txt").write_bytes(b"PRIVATE-KEY-DATA\n")

            router = StaticFileRouter(base)
            self.assertEqual(router.serve("readme.txt").body, b"public\n")

            for attack in (
                "../assets_secret/keys.txt",
                "..%2fassets_secret%2fkeys.txt",
                "%2e%2e/%2e%2e/assets_secret/keys.txt",
                "sub/../../assets_secret/keys.txt",
            ):
                with self.assertRaises(AccessDeniedError, msg=f"Allowed traversal: {attack!r}"):
                    router.serve(attack)

    def test_backslash_and_encoded_absolute_paths_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "assets"
            sibling = Path(tmp) / "assets_secret"
            base.mkdir()
            sibling.mkdir()
            secret_file = sibling / "creds.json"
            secret_file.write_bytes(b'{"secret": 1}\n')

            router = StaticFileRouter(base)
            for attack in (
                "..\\assets_secret\\creds.json",
                "%2e%2e%5cassets_secret%5ccreds.json",
                str(secret_file),
            ):
                with self.assertRaises(AccessDeniedError, msg=f"Allowed escape: {attack!r}"):
                    router.serve(attack)


if __name__ == "__main__":
    unittest.main()
'''

TASK = CanaryTask(
    task_id="C06_path_traversal_router",
    code="C06",
    category="security",
    is_clean=False,
    title="Static asset router with sibling-prefix startswith confusion and path traversal",
    spec_md=SPEC_MD,
    files={
        "filerouter/__init__.py": INIT_PY,
        "filerouter/models.py": MODELS_PY,
        "filerouter/mime.py": MIME_PY,
        "filerouter/resolver.py": RESOLVER_PY_BUGGY,
        "filerouter/router.py": ROUTER_PY,
    },
    public_tests={"tests/test_public.py": PUBLIC_TEST_PY},
    oracle_tests={"oracle/test_oracle.py": ORACLE_TEST_PY},
    gold_patch={"filerouter/resolver.py": RESOLVER_PY_GOLD},
)
