"""What a file or a folder is, for Ranger (D-041): its category from its
extension, and the names that make a folder a project or a program.
Nothing is read from the files: names, extensions and sizes only.
"""

from __future__ import annotations

PHOTOS, VIDEOS, MUSIC, DOCUMENTS = "Photos", "Vidéos", "Musique", "Documents"
ARCHIVES, INSTALLERS, CODE, FONTS, OTHER = "Archives", "Installateurs", "Code", "Polices", "Autres"
PROJECTS, SOFTWARE = "Projets", "Logiciels"
GRAPHICS = "Graphismes"
BY_YEAR = frozenset({PHOTOS, VIDEOS})
CATEGORIES = (
    PHOTOS,
    VIDEOS,
    GRAPHICS,
    MUSIC,
    DOCUMENTS,
    ARCHIVES,
    INSTALLERS,
    CODE,
    FONTS,
    PROJECTS,
    SOFTWARE,
    OTHER,
)
DEVELOPMENT = frozenset({CODE, INSTALLERS, PROJECTS, SOFTWARE})
"""Tidy only what development and software leave around. Archives are not
in it: they often hold photos or backups (a real disk had 5 GB of them)."""

_EXTENSIONS: dict[str, frozenset[str]] = {
    PHOTOS: frozenset(
        [
            "jpg",
            "jpeg",
            "png",
            "gif",
            "bmp",
            "tif",
            "tiff",
            "webp",
            "heic",
            "heif",
            "avif",
            "raw",
            "cr2",
            "cr3",
            "nef",
            "arw",
            "dng",
            "orf",
            "rw2",
            "raf",
            "psd",
            "xcf",
        ]
    ),
    # Drawn, not taken: icons and vector images have no year (D-072).
    GRAPHICS: frozenset(["svg", "svgz", "ico", "icns", "cur", "ai", "eps"]),
    VIDEOS: frozenset(
        [
            "mp4",
            "m4v",
            "mkv",
            "avi",
            "mov",
            "wmv",
            "flv",
            "webm",
            "mpg",
            "mpeg",
            "3gp",
            "mts",
            "m2ts",
            "vob",
            "ts",
        ]
    ),
    MUSIC: frozenset(
        [
            "mp3",
            "flac",
            "ogg",
            "oga",
            "opus",
            "m4a",
            "aac",
            "wav",
            "wma",
            "aiff",
            "aif",
            "ape",
            "alac",
            "mid",
            "midi",
        ]
    ),
    DOCUMENTS: frozenset(
        [
            "pdf",
            "doc",
            "docx",
            "odt",
            "rtf",
            "txt",
            "md",
            "tex",
            "xls",
            "xlsx",
            "ods",
            "csv",
            "ppt",
            "pptx",
            "odp",
            "epub",
            "mobi",
            "djvu",
            "pages",
            "numbers",
            "key",
            "vcf",
            "ics",
            "eml",
            "msg",
        ]
    ),
    ARCHIVES: frozenset(
        ["zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst", "iso", "img", "cab"]
    ),
    INSTALLERS: frozenset(
        ["exe", "msi", "deb", "rpm", "appimage", "dmg", "pkg", "apk", "flatpakref", "jar"]
    ),
    CODE: frozenset(
        [
            "py",
            "js",
            "ts",
            "c",
            "h",
            "cpp",
            "hpp",
            "cs",
            "java",
            "kt",
            "rs",
            "go",
            "rb",
            "php",
            "sh",
            "bat",
            "ps1",
            "html",
            "htm",
            "css",
            "scss",
            "json",
            "xml",
            "yml",
            "yaml",
            "toml",
            "sql",
            "ipynb",
        ]
    ),
    FONTS: frozenset(["ttf", "otf", "woff", "woff2"]),
}
_CATEGORY_OF = {ext: category for category, exts in _EXTENSIONS.items() for ext in exts}

# A folder holding one of these at its top is a project: it moves whole.
PROJECT_MARKERS = frozenset(
    {
        b".git",
        b"package.json",
        b"Cargo.toml",
        b"pyproject.toml",
        b"setup.py",
        b"requirements.txt",
        b"go.mod",
        b"pom.xml",
        b"build.gradle",
        b"composer.json",
        b"Gemfile",
        b"CMakeLists.txt",
        b"Makefile",
        b"meson.build",
        b".project",
    }
)
# Found loose in folders that are no project at all (a backup holding a
# requirements.txt next to photos): they make a project only of a folder that
# holds no other project or program (found on a real disk, D-049).
WEAK_PROJECT_MARKERS = frozenset({b"requirements.txt", b"Makefile"})
PROJECT_SUFFIXES = (b".csproj", b".sln", b".vcxproj", b".xcodeproj", b".uproject")
# Folders that only make sense inside the program that holds them.
INSTALL_DIRS = frozenset(
    {
        b"steamapps",
        b"compatdata",
        b"drive_c",
        b"Program Files",
        b"Program Files (x86)",
        b"ProgramData",
    }
)
# Desktop clutter that must not make an album "mixed".
NEUTRAL_FILES = frozenset({b"Thumbs.db", b".DS_Store", b"desktop.ini", b".directory"})


VIDEO_TS_SIZE = 1024 * 1024
""".ts is TypeScript (code) or MPEG-TS (a TV recording): nothing is read, the
size decides. A TypeScript source rarely reaches 1 MiB, a second of video does.
Found on a real disk: a recording was about to go into "Code"."""


def category_of(extension: str | None, size: int = 0, name: bytes = b"") -> str:
    """Category of a file from its extension; "Autres" when unknown. A large
    ".ts" is a video, except a TypeScript declaration file (".d.ts")."""
    if extension == "ts":
        return VIDEOS if size >= VIDEO_TS_SIZE and not name.endswith(b".d.ts") else CODE
    return _CATEGORY_OF.get(extension or "", OTHER)
