import io
import re
import zipfile
from pathlib import Path, PurePosixPath
from services.config import settings

def safe_name(value):
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(value)).strip("_").lower()
    return (cleaned or "trustpilot_project")[:60]

def safe_path(value):
    path = PurePosixPath(str(value).replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"Unsafe generated path rejected: {value}")
    return path

def save_project(name, data):
    folder = Path(settings()["output"]).resolve() / safe_name(name)
    folder.mkdir(parents=True, exist_ok=True)
    for group in (data.get("files", {}), data.get("test_files", {})):
        for relative, body in group.items():
            path = safe_path(relative)
            target = folder.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(body), encoding="utf-8")
    return folder

def tree(filemap):
    return "\n".join(
        "  " * (len(PurePosixPath(name).parts) - 1) + "📄 " + PurePosixPath(name).name
        for name in sorted(filemap)
    )

def build_zip(data):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for group in (data.get("files", {}), data.get("test_files", {})):
            for name, body in group.items():
                archive.writestr(str(safe_path(name)), str(body))
    buffer.seek(0)
    return buffer.getvalue()
