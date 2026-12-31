"""Map repository paths to import names within each Python subproject."""

import tomllib
from functools import cache
from pathlib import PurePosixPath


def table(parent, key):
    value = parent.get(key, {})
    return value if isinstance(value, dict) else {}


def project_layout(root):
    @cache
    def configuration(directory):
        file = root.joinpath(*directory, "pyproject.toml")
        try:
            if file.is_symlink():
                return None
            with file.open("rb") as stream:
                return tomllib.load(stream)
        except (OSError, ValueError):
            return None

    @cache
    def project(directory):
        metadata = configuration(directory) or {}
        tool = table(metadata, "tool")
        if (not directory or "project" in metadata or "build-system" in metadata
                or table(table(tool, "hatch"), "build") or "setuptools" in tool):
            return directory
        return project(directory[:-1])

    @cache
    def roots(directory):
        tool = table(configuration(directory) or {}, "tool")
        hatch = table(table(tool, "hatch"), "build")
        packages = table(table(hatch, "targets"), "wheel").get("packages", hatch.get("packages", []))
        if isinstance(packages, list) and packages:
            return {PurePosixPath(path).parts[:-1] for path in packages if isinstance(path, str)}
        setuptools = table(tool, "setuptools")
        mapping = table(setuptools, "package-dir")
        if isinstance(mapping.get(""), str):
            return {PurePosixPath(mapping[""]).parts}
        where = table(table(setuptools, "packages"), "find").get("where", [])
        if isinstance(where, list) and where:
            return {PurePosixPath(path).parts for path in where if isinstance(path, str)}
        python_source = table(tool, "maturin").get("python-source")
        if isinstance(python_source, str) and python_source:
            source = PurePosixPath(python_source)
            if not source.is_absolute() and ".." not in source.parts:
                return {source.parts}
        # Preserve the conventional unconfigured src layout unless src is a package.
        if not root.joinpath(*directory, "src", "__init__.py").is_file():
            return {("src",)}
        return {()}

    @cache
    def package_prefix(directory):
        folder = root.joinpath(*directory)
        if folder.name.isidentifier() and (folder / "__init__.py").is_file():
            return (folder.name,)
        return ()

    def logical_path(parts):
        directory = project(parts[:-1])
        relative = parts[len(directory):]
        candidates = [prefix for prefix in roots(directory)
                      if len(prefix) < len(relative) and relative[:len(prefix)] == prefix]
        prefix = max(candidates, key=len, default=())
        logical = relative[len(prefix):] if prefix else (*package_prefix(directory), *relative)
        return "/".join(directory), logical

    return logical_path
