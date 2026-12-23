"""Text viewer (D-078): the start of a text file, shown as plain text.

Only the first TEXT_LIMIT bytes are read (preview/reading.py: the indexed
file, never through a link). A NUL byte means a binary file: refused. The
bytes are decoded as UTF-8, else as Windows-1252 (older French files), and
every control character except the newline and the tab is written as an
escape ("\\x1b", "\\u202e"), like names on screen: a terminal sequence or a
direction mark is seen, never obeyed. The page shows the result as text,
never as HTML. Nothing read is logged, stored or sent anywhere.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass

from treeaudit.db.scans import extension_of
from treeaudit.duplicates.reader import Expected
from treeaudit.preview.reading import PreviewError, read_start

TEXT_LIMIT = 64 * 1024
"""At most this much of a file is read and shown, whatever its size."""

TEXT_EXTENSIONS = frozenset(
    {
        # documents and notes
        "txt", "text", "md", "markdown", "rst", "adoc", "org", "tex", "bib", "nfo",
        "log", "srt", "vtt", "ass",
        # data
        "csv", "tsv", "json", "jsonl", "ndjson", "xml", "yaml", "yml", "toml",
        "ini", "cfg", "conf", "properties", "env", "sql", "gpx", "kml",
        # code
        "py", "pyi", "sh", "bash", "zsh", "fish", "js", "mjs", "cjs", "ts", "tsx",
        "jsx", "html", "htm", "css", "scss", "sass", "less", "vue", "svelte",
        "c", "h", "cc", "cpp", "hpp", "cxx", "rs", "go", "java", "kt", "kts",
        "scala", "rb", "php", "pl", "pm", "lua", "r", "jl", "swift", "cs", "fs",
        "vb", "bat", "cmd", "ps1", "dart", "ex", "exs", "erl", "hs", "ml", "clj",
        "lisp", "el", "vim", "awk", "sed", "make", "mk", "cmake", "gradle",
        "dockerfile", "diff", "patch", "desktop", "service", "lock", "gitignore",
        "editorconfig", "pem", "pub", "key", "crt", "asc",
    }
)  # fmt: skip
"""Extensions for which the viewer is offered; the content decides afterwards.
Never a security decision (rule 11): any indexed regular file is read safely."""

_SECRET_NAMES = frozenset(
    {
        b".env", b".netrc", b"_netrc", b".pgpass", b".git-credentials", b".htpasswd",
        b".npmrc", b".pypirc", b"credentials", b"credentials.json", b"secrets.json",
        b"secrets.yaml", b"secrets.yml", b"shadow", b"gshadow", b"id_rsa", b"id_dsa",
        b"id_ecdsa", b"id_ed25519", b"id_ecdsa_sk", b"id_ed25519_sk",
    }
)  # fmt: skip
_SECRET_EXTENSIONS = frozenset({"pem", "key", "p12", "pfx", "keystore", "jks", "kdbx", "asc"})

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


@dataclass(frozen=True, slots=True)
class TextStart:
    """The start of a text file, ready to be shown as plain text."""

    text: str
    encoding: str
    """"UTF-8" or "Windows-1252", the latter a guess."""
    shown_bytes: int
    total_bytes: int

    @property
    def truncated(self) -> bool:
        """Only the start of the file is shown."""
        return self.shown_bytes < self.total_bytes


def offers_text(kind: str, name: bytes, size: int | None) -> bool:
    """Worth offering the viewer, from the index alone (the content decides later)."""
    if kind != "file" or size is None or size <= 0:
        return False
    extension = extension_of(name)
    return extension is None or extension in TEXT_EXTENSIONS


def looks_secret(name: bytes) -> bool:
    """A name often given to a password or key file: the page asks before showing it.

    A courtesy, never a protection: ``mdp.txt`` is not recognised (rule 11)."""
    lowered = name.lower()
    if lowered in _SECRET_NAMES or lowered.startswith(b".env."):
        return True
    return extension_of(lowered) in _SECRET_EXTENSIONS


def _escape(match: re.Match[str]) -> str:
    code = ord(match.group())
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"


def decode(raw: bytes, *, complete: bool) -> tuple[str, str]:
    """Text and encoding of the bytes read; ``complete`` is False when they
    stop before the end of the file (a character may be cut there)."""
    if b"\x00" in raw:
        raise PreviewError(
            "c'est un fichier binaire (programme, image, base de données…), pas du texte"
        )
    body = raw.removeprefix(codecs.BOM_UTF8)
    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(body, final=complete)
        encoding = "UTF-8"
    except UnicodeDecodeError:
        text = body.decode("cp1252", errors="replace")
        encoding = "Windows-1252"
    text = text.replace("\r\n", "\n")
    return _CONTROL.sub(_escape, text), encoding


def read_text(
    root_path: str,
    expected_root: tuple[int, int],
    rel_path: bytes,
    expected: Expected,
    *,
    private_paths: frozenset[bytes] = frozenset(),
) -> TextStart:
    """The start of the text file at ``rel_path`` of the root, as the analysis saw it."""
    raw = read_start(
        root_path, expected_root, rel_path, expected, TEXT_LIMIT, private_paths=private_paths
    )
    text, encoding = decode(raw, complete=len(raw) == expected.size)
    return TextStart(text, encoding, len(raw), expected.size)
