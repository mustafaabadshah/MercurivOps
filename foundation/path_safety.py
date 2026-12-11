from pathlib import PurePosixPath, PureWindowsPath


def repository_relative_path(value: str) -> PurePosixPath:
    """Accept portable repository-relative paths before handing them to host file APIs."""
    path = PurePosixPath(value)
    if (not path.parts or path.is_absolute() or ".." in path.parts or any(c in value for c in "\\:\0")
            or any(part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved() for part in path.parts)):
        raise ValueError("Path must be a portable relative path inside the workspace.")
    return path
