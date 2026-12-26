#!/usr/bin/env python3
# Minimal Language Server (LSP) for the Tenaxo language.
# Python 3.10+, standard library only.

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

CONTENT_LENGTH_RE = re.compile(rb"Content-Length:\s*(\d+)", re.IGNORECASE)


def compiler_path() -> str:
    """Path to tenaxo.py: TENAXO env var, or two levels up from this script."""
    env = os.environ.get("TENAXO")
    if env:
        return env
    return str(Path(__file__).resolve().parents[2] / "tenaxo.py")


def run_compiler(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, compiler_path()] + args,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def uri_to_path(uri: str) -> str:
    return urllib.parse.unquote(urllib.parse.urlparse(uri).path)


# ---------------------------------------------------------------------------
# Diagnostics from `check --json`
# ---------------------------------------------------------------------------

def check_file(path: str) -> list[dict] | None:
    """Run `check --json`; returns a diagnostics list, or None on process failure."""
    try:
        proc = run_compiler(["check", path, "--json"])
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"check failed: {exc}")
        return None
    if proc.returncode != 0:
        log(f"check exit {proc.returncode}")
    try:
        data = json.loads(proc.stdout)
    except (json.JSONDecodeError, ValueError):
        log(f"check produced no JSON: {proc.stdout!r} {proc.stderr[:300]!r}")
        return None
    if data.get("ok"):
        return []
    line = int(data.get("line", 1))
    col = int(data.get("col", 1))
    start_line, start_char = line - 1, col - 1
    diagnostic = {
        "range": {
            "start": {"line": start_line, "character": start_char},
            "end": {"line": start_line, "character": start_char + 1},
        },
        "severity": 1,
        "source": "tenaxo",
        "code": str(data.get("code", "")),
        "message": data.get("message", "error"),
    }
    hint = data.get("hint")
    if hint:
        diagnostic["message"] += f" — {hint}"
    return [diagnostic]


def fallback_diagnostic(path: str, stderr: str) -> list[dict]:
    return [
        {
            "range": {
                "start": {"line": 0, "character": 0},
                "end": {"line": 0, "character": 1},
            },
            "severity": 1,
            "source": "tenaxo",
            "message": stderr[:300],
        }
    ]


# ---------------------------------------------------------------------------
# Formatting with `fmt`
# ---------------------------------------------------------------------------

def format_text(text: str) -> list[dict]:
    """Run `fmt` on the given text; return a single full-document TextEdit or []."""
    tmpdir = tempfile.mkdtemp(prefix="tenaxo_lsp_")
    try:
        tmpfile = os.path.join(tmpdir, "document.tnax")
        with open(tmpfile, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            proc = run_compiler(["fmt", tmpfile])
        except (OSError, subprocess.TimeoutExpired) as exc:
            log(f"fmt failed: {exc}")
            return []
        if proc.returncode != 0:
            log(f"fmt exit {proc.returncode}")
            return []
        return [
            {
                "range": {
                    "start": {"line": 0, "character": 0},
                    "end": {"line": 2**32 - 1, "character": 2**32 - 1},
                },
                "newText": proc.stdout,
            }
        ]
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# documentSymbol via regex
# ---------------------------------------------------------------------------

DECL_RE = re.compile(
    r"^\s*(?:(?:pub|pure)\s+){0,2}(fn|struct|enum)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
KINDS = {"fn": 12, "struct": 23, "enum": 10}


def document_symbols(text: str, uri: str) -> list[dict]:
    symbols = []
    for lineno, line in enumerate(text.splitlines()):
        match = DECL_RE.match(line)
        if not match:
            continue
        kind = KINDS.get(match.group(1), 12)
        name = match.group(2)
        symbols.append(
            {
                "name": name,
                "kind": kind,
                "location": {
                    "uri": uri,
                    "range": {
                        "start": {"line": lineno, "character": 0},
                        "end": {"line": lineno, "character": len(line)},
                    },
                },
            }
        )
    return symbols


# ---------------------------------------------------------------------------
# JSON-RPC / LSP framing
# ---------------------------------------------------------------------------

def log(message: str) -> None:
    print(f"[tenaxo_lsp] {message}", file=sys.stderr, flush=True)


def write_message(out_stream, payload: dict) -> None:
    body = json.dumps(payload).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    out_stream.write(header + body)
    out_stream.flush()


class Server:
    def __init__(self) -> None:
        self.documents: dict[str, str] = {}
        self.shutdown_requested = False

    # -- capability responses -------------------------------------------------

    def on_initialize(self, _msg: dict) -> dict:
        return {
            "capabilities": {
                "textDocumentSync": {"openClose": True, "change": 1, "save": True},
                "documentFormattingProvider": True,
                "documentSymbolProvider": True,
            },
            "serverInfo": {"name": "tenaxo-lsp", "version": "0.1.0"},
        }

    def publish_diagnostics(self, uri: str) -> None:
        path = uri_to_path(uri)
        diags = check_file(path)
        if diags is None:
            # Process failure / non-JSON output: single diagnostic on line 0.
            try:
                proc = run_compiler(["check", path, "--json"])
                stderr = proc.stderr
            except Exception as exc:
                stderr = str(exc)
            diags = fallback_diagnostic(path, stderr)
        self.write(
            {
                "jsonrpc": "2.0",
                "method": "textDocument/publishDiagnostics",
                "params": {"uri": uri, "diagnostics": diags},
            }
        )

    # -- dispatch -------------------------------------------------------------

    def handle(self, msg: dict) -> None:
        method = msg.get("method", "")
        params = msg.get("params") or {}
        msg_id = msg.get("id")

        if method == "initialize":
            result = self.on_initialize(msg)
            self.write({"jsonrpc": "2.0", "id": msg_id, "result": result})
        elif method == "initialized":
            pass
        elif method == "shutdown":
            self.shutdown_requested = True
            self.write({"jsonrpc": "2.0", "id": msg_id, "result": None})
        elif method == "exit":
            raise SystemExit(0 if self.shutdown_requested else 1)
        elif method == "textDocument/didOpen":
            doc = params.get("textDocument") or {}
            uri = doc.get("uri")
            if uri:
                self.documents[uri] = doc.get("text", "")
                self.publish_diagnostics(uri)
        elif method == "textDocument/didSave":
            doc = params.get("textDocument") or {}
            uri = doc.get("uri")
            text = params.get("text")
            if uri:
                if isinstance(text, str):
                    self.documents[uri] = text
                self.publish_diagnostics(uri)
        elif method == "textDocument/didChange":
            doc = params.get("textDocument") or {}
            uri = doc.get("uri")
            changes = params.get("contentChanges") or []
            if uri and changes:
                # change=1 (full sync): the last change carries the full text.
                self.documents[uri] = changes[-1].get("text", "")
        elif method == "textDocument/formatting":
            uri = (params.get("textDocument") or {}).get("uri")
            text = self.documents.get(uri, "")
            self.write(
                {"jsonrpc": "2.0", "id": msg_id, "result": format_text(text)}
            )
        elif method == "textDocument/documentSymbol":
            uri = (params.get("textDocument") or {}).get("uri")
            text = self.documents.get(uri, "")
            self.write(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": document_symbols(text, uri or ""),
                }
            )
        elif msg_id is not None:
            self.write(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": "Method not found"},
                }
            )
        # Unknown notifications (no id) are ignored.

    def write(self, payload: dict) -> None:
        write_message(sys.stdout.buffer, payload)


def read_message(stream) -> dict | None:
    """Read one LSP-framed JSON message; None on EOF."""
    content_length = None
    while True:
        line = stream.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        match = CONTENT_LENGTH_RE.match(line.strip())
        if match:
            content_length = int(match.group(1))
    if content_length is None:
        return None
    body = stream.read(content_length)
    if len(body) < content_length:
        return None
    return json.loads(body.decode("utf-8"))


def main() -> int:
    server = Server()
    reader = sys.stdin.buffer
    while True:
        try:
            msg = read_message(reader)
            if msg is None:
                break
            server.handle(msg)
        except SystemExit as exc:
            return int(exc.code or 0)
        except (BrokenPipeError, OSError):
            return 0
        except Exception as exc:
            log(f"error handling message: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
