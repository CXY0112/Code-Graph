"""Describe local Cargo crates to rust-analyzer without running Cargo or project code."""

from collections import deque
from dataclasses import dataclass
import json
import platform
from pathlib import Path
import sys
import tomllib

from .rust_python import string, tokens


MAX_MANIFESTS = 48
MAX_MANIFEST_BYTES = 256_000
EDITIONS = {"2015", "2018", "2021", "2024"}


@dataclass(frozen=True)
class RustOptions:
    features: tuple[str, ...] = ()
    target: str | None = None
    trusted: bool = False
    default_features: bool = True


def host_target():
    arch = {"amd64": "x86_64", "arm64": "aarch64", "i686": "i686", "x86": "i686"}
    machine = platform.machine().lower()
    suffix = {"win32": "pc-windows-msvc", "darwin": "apple-darwin"}.get(sys.platform, "unknown-linux-gnu")
    return f"{arch.get(machine, machine)}-{suffix}"


def platform_cfg(target):
    arch, *parts = target.split("-")
    systems = {"darwin": "macos", "windows": "windows", "linux": "linux", "android": "android", "ios": "ios",
               "freebsd": "freebsd", "netbsd": "netbsd", "openbsd": "openbsd", "wasi": "wasi",
               "wasip1": "wasi", "wasip2": "wasi", "emscripten": "emscripten", "none": "none"}
    system = next((systems[part] for part in parts if part in systems), "unknown")
    family = "windows" if system == "windows" else "wasm" if arch.startswith("wasm") else (
        "unix" if system not in {"unknown", "none"} else None)
    env = next((part for part in parts if part in {"gnu", "msvc", "musl", "sgx", "uclibc", "newlib"}), "")
    width = "64" if "64" in arch or arch in {"s390x", "aarch64"} else "32"
    endian = "big" if arch in {"s390x", "powerpc", "powerpc64", "mips", "mips64", "sparc64"} else "little"
    vendor = parts[0] if len(parts) > 1 else "unknown"
    info = {"target_arch": "x86" if arch in {"i586", "i686"} else arch, "target_os": system,
            "target_env": env, "target_vendor": vendor, "target_pointer_width": width, "target_endian": endian}
    cfg = {f'{key}="{value}"' for key, value in info.items()}
    if family:
        cfg.update({family, f'target_family="{family}"'})
    return cfg


def cfg_matches(condition, target, cfg):
    if not condition.startswith("cfg("):
        return condition == target
    words = iter(word for word, _, _ in tokens(condition[4:]))
    word = next(words, "")

    def evaluate(depth=0):
        nonlocal word
        if not word.isidentifier() or depth > 24:
            raise ValueError
        name, word = word, next(words, "")
        if word == "=":
            value = string(next(words, ""))
            word = next(words, "")
            return value is not None and f'{name}="{value}"' in cfg
        if word != "(":
            return name in cfg
        word = next(words, "")
        values = []
        while word != ")":
            values.append(evaluate(depth + 1))
            if word == ",":
                word = next(words, "")
            elif word != ")":
                raise ValueError
        word = next(words, "")
        if name == "all":
            return all(values)
        if name == "any":
            return any(values)
        if name == "not" and len(values) == 1:
            return not values[0]
        raise ValueError

    try:
        return evaluate() and word == ")" and not next(words, "")
    except ValueError:
        return False


def feature_list(config, key="features"):
    values = config.get(key, ())
    return [value for value in values if isinstance(value, str)] if isinstance(values, list) else []


def feature_state(manifest, specs, requested):
    definitions = manifest.get("features", {})
    definitions = definitions if isinstance(definitions, dict) else {}
    hidden = {item[4:] for name in definitions for item in feature_list(definitions, name) if item.startswith("dep:")}
    implicit = {name for _, name, spec, _ in specs if spec.get("optional") is True} - hidden
    active, enabled = set(), set()
    forwarded = {}
    pending = deque(sorted(requested))
    while pending:
        value = pending.popleft()
        if value.startswith("dep:"):
            enabled.add(value[4:])
        elif "/" in value:
            dependency, feature = value.split("/", 1)
            weak = dependency.endswith("?")
            dependency = dependency.removesuffix("?")
            if not weak:
                enabled.add(dependency)
                if dependency in implicit:
                    pending.append(dependency)
            forwarded.setdefault(dependency, set()).add(feature)
        elif value not in active and (value in definitions or value in implicit):
            active.add(value)
            if value in implicit:
                enabled.add(value)
            pending.extend(feature_list(definitions, value))
    return active, enabled, forwarded


class CargoLayout:
    def __init__(self, root, options=RustOptions()):
        self.root = root
        self.options = options
        self.target = options.target or host_target()
        self.cfg = platform_cfg(self.target)
        self.manifests = {}

    def inside(self, path):
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        return resolved if resolved.is_relative_to(self.root) else None

    def read(self, directory):
        if directory not in self.manifests:
            manifest = self.inside(directory / "Cargo.toml")
            try:
                if manifest and manifest.is_file() and manifest.stat().st_size <= MAX_MANIFEST_BYTES:
                    self.manifests[directory] = tomllib.loads(manifest.read_text(encoding="utf-8-sig"))
                else:
                    self.manifests[directory] = {}
            except (OSError, ValueError):
                self.manifests[directory] = {}
        return self.manifests[directory]

    def ancestors(self, path):
        return (directory for directory in (path, *path.parents) if directory.is_relative_to(self.root))

    def package(self, path):
        return next((directory for directory in self.ancestors(path.parent) if "package" in self.read(directory)), None)

    def workspace(self, directory):
        package = self.read(directory).get("package", {})
        explicit = package.get("workspace") if isinstance(package, dict) else None
        if isinstance(explicit, str):
            candidate = self.inside(directory / explicit)
            if candidate and "workspace" in self.read(candidate):
                return candidate
        return next((parent for parent in self.ancestors(directory) if "workspace" in self.read(parent)), directory)

    def members(self, directory):
        workspace = self.read(directory).get("workspace", {})
        if not isinstance(workspace, dict):
            return
        patterns = workspace.get("members", [])
        excluded = workspace.get("exclude", [])
        if not isinstance(patterns, list) or not isinstance(excluded, list):
            return
        exclude = set()
        for pattern in excluded:
            exclude.update(self.glob(directory, pattern))
        for pattern in patterns:
            for member in self.glob(directory, pattern):
                if member not in exclude and "package" in self.read(member):
                    yield member

    def glob(self, directory, pattern):
        if not isinstance(pattern, str) or not pattern or Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            return
        try:
            for path in directory.glob(pattern):
                resolved = self.inside(path)
                if resolved and resolved.is_dir():
                    yield resolved
        except (OSError, ValueError):
            return

    def dependency_specs(self, directory, table_names=("dependencies",), *, all_targets=False):
        manifest = self.read(directory)
        workspace = self.workspace(directory)
        inherited = self.read(workspace).get("workspace", {})
        shared = inherited.get("dependencies", {}) if isinstance(inherited, dict) else {}
        targets = manifest.get("target", {})
        sections = [manifest, *(section for key, section in targets.items()
                     if isinstance(section, dict) and (all_targets or cfg_matches(key, self.target, self.cfg)))] if isinstance(targets, dict) else [manifest]
        for section in sections:
            for kind in table_names:
                table = section.get(kind)
                if not isinstance(table, dict):
                    continue
                for name, values in table.items():
                    config = values if isinstance(values, dict) else {}
                    owner = directory
                    if config.get("workspace") is True and isinstance(shared, dict):
                        inherited = shared.get(name)
                        if isinstance(inherited, dict):
                            config = {**inherited, **config, "features": [*feature_list(inherited), *feature_list(config)]}
                        owner = workspace
                    path = config.get("path")
                    local = self.inside(owner / path) if isinstance(path, str) else None
                    yield kind, name, config, local if local and "package" in self.read(local) else None

    def native_package(self, directory):
        manifest = self.read(directory)
        package = manifest.get("package", {})
        lib = manifest.get("lib", {})
        if not isinstance(package, dict) or not isinstance(lib, dict):
            return None
        dependencies = {config.get("package", name) for _, name, config, _ in self.dependency_specs(directory, all_targets=True)
                        if isinstance(config.get("package", name), str)}
        python, node = "pyo3" in dependencies, bool({"napi", "napi-derive"} & dependencies)
        if not python and not node:
            return None
        package_name = package.get("name", directory.name)
        lib_name = lib.get("name", str(package_name).replace("-", "_"))
        root = lib.get("path", "src/lib.rs")
        source = self.inside(directory / root) if isinstance(root, str) else None
        if not source or not source.is_file():
            return None
        python_name = lib_name
        if python:
            for folder in self.ancestors(directory):
                settings = self.read_config(folder / "pyproject.toml", tomllib.loads)
                tool = settings.get("tool", {})
                maturin = tool.get("maturin") if isinstance(tool, dict) else None
                if not isinstance(maturin, dict):
                    backend = settings.get("build-system", {})
                    if not isinstance(backend, dict) or backend.get("build-backend") != "maturin":
                        continue
                    maturin = {}
                manifest_path = maturin.get("manifest-path", "Cargo.toml")
                if isinstance(manifest_path, str) and self.inside(folder / manifest_path) == directory / "Cargo.toml":
                    python_name = maturin.get("module-name", lib_name)
                    python_source = maturin.get("python-source", ".")
                    if "module-name" not in maturin and isinstance(python_source, str) and isinstance(lib_name, str):
                        package_file = self.inside(folder / python_source / lib_name / "__init__.py")
                        if package_file and package_file.is_file():
                            python_name = f"{lib_name}.{lib_name}"
                    break
        config = self.read_config(directory / "package.json", json.loads) if node else {}
        napi = config.get("napi", {})
        names = (package_name, lib_name, config.get("name"),
                 napi.get("binaryName", napi.get("name")) if isinstance(napi, dict) else None)
        return {"python": python, "node": node, "root": source.relative_to(self.root).as_posix(),
                "pythonName": python_name if isinstance(python_name, str) else None,
                "nodeNames": tuple(dict.fromkeys(name for name in names if isinstance(name, str) and name))}

    def read_config(self, file, parse):
        path = self.inside(file)
        try:
            content = parse(path.read_text(encoding="utf-8-sig")) if path and path.stat().st_size <= MAX_MANIFEST_BYTES else {}
            return content if isinstance(content, dict) else {}
        except (OSError, ValueError, RecursionError):
            return {}

    def targets(self, directory, selected, active):
        manifest = self.read(directory)
        package = manifest.get("package", {})
        if not isinstance(package, dict):
            return []
        workspace = self.workspace(directory)
        inherited = self.read(workspace).get("workspace", {})
        defaults = inherited.get("package", {}) if isinstance(inherited, dict) else {}
        edition = package.get("edition", "2015")
        if isinstance(edition, dict) and edition.get("workspace") and isinstance(defaults, dict):
            edition = defaults.get("edition", "2015")
        if not isinstance(edition, str) or edition not in EDITIONS:
            edition = "2015"
        name = str(package.get("name", directory.name)).replace("-", "_")
        entries = []
        lib = manifest.get("lib", {})
        if isinstance(lib, dict):
            entries.append((lib.get("name", name), lib.get("path", "src/lib.rs"), "lib"))
        for kind, folder, automatic in (("bin", "src/bin", "autobins"), ("test", "tests", "autotests"),
                                        ("example", "examples", "autoexamples"), ("bench", "benches", "autobenches")):
            targets = manifest.get(kind, [])
            declared = set()
            if isinstance(targets, list):
                for item in targets:
                    if not isinstance(item, dict):
                        continue
                    label = str(item.get("name", name))
                    implicit = "src/main.rs" if kind == "bin" and label == name else f"{folder}/{label}.rs"
                    path = item.get("path", implicit)
                    if isinstance(path, str):
                        declared.add(path)
                        required = item.get("required-features", [])
                        if isinstance(required, list) and all(isinstance(feature, str) and feature in active for feature in required):
                            entries.append((label, path, kind))
            if not package.get(automatic, True):
                continue
            if kind == "bin" and "src/main.rs" not in declared:
                entries.append((name, "src/main.rs", kind))
            for path in selected:
                if path.parent == directory / folder or path.name == "main.rs" and path.parent.parent == directory / folder:
                    relative = path.relative_to(directory).as_posix()
                    if relative not in declared:
                        entries.append((path.parent.name if path.name == "main.rs" else path.stem, relative, kind))
        return [(root, str(label), edition, kind) for label, path, kind in entries
                if isinstance(path, str) and (root := self.inside(directory / path)) and root.is_file()]

    def project(self, paths):
        selected = tuple(self.root / path for path in paths)
        owners = {path: self.package(path) for path in selected}
        roots = dict.fromkeys(package for package in owners.values() if package)
        pending = deque(roots)
        for workspace in dict.fromkeys(self.workspace(package) for package in roots):
            for member in self.members(workspace):
                if len(pending) >= MAX_MANIFESTS:
                    break
                if member not in roots:
                    pending.append(member)
                    roots[member] = None
        packages = {}
        while pending and len(packages) < MAX_MANIFESTS:
            package = pending.popleft()
            if package in packages:
                continue
            specs = list(self.dependency_specs(package, ("dependencies", "dev-dependencies")))
            packages[package] = specs
            pending.extendleft(dict.fromkeys(local for _, _, _, local in specs if local and local not in packages))
        requested = {package: set() for package in packages}
        for package in roots:
            if package not in packages:
                continue
            name = self.read(package).get("package", {}).get("name")
            if self.options.default_features:
                requested[package].add("default")
            for feature in self.options.features:
                owner, slash, value = feature.partition("/")
                if not slash or owner == name:
                    requested[package].add(value if slash else owner)
        active = {}
        enabled = {}
        changed = True
        while changed:
            changed = False
            for package, specs in packages.items():
                active[package], optional, forwarded = feature_state(self.read(package), specs, requested[package])
                enabled[package] = [(kind, name, spec, local) for kind, name, spec, local in specs
                                    if not spec.get("optional") or name in optional]
                for _, name, spec, local in enabled[package]:
                    if local not in requested:
                        continue
                    additions = set(feature_list(spec)) | forwarded.get(name, set())
                    if spec.get("default-features", True):
                        additions.add("default")
                    if not additions <= requested[local]:
                        requested[local].update(additions)
                        changed = True
        crates = []
        libraries = {}
        outgoing = []
        seen = set()
        for package in packages:
            for root, name, edition, kind in self.targets(package, selected, active[package]):
                if root in seen:
                    continue
                seen.add(root)
                if kind == "lib":
                    libraries[package] = (len(crates), name)
                outgoing.append((package, kind))
                cfg = self.cfg | {f'feature="{value}"' for value in active[package]}
                if kind in {"test", "bench"}:
                    cfg.add("test")
                crates.append({"root_module": str(root), "display_name": name, "edition": edition,
                               "is_workspace_member": package in roots, "cfg": sorted(cfg), "deps": []})
        for crate, (package, kind) in zip(crates, outgoing):
            deps = [(libraries[target][0], name.replace("-", "_")) for table, name, _, target in enabled[package]
                    if target in libraries and target != package and (table == "dependencies" or kind in {"test", "example", "bench"})]
            if kind != "lib" and package in libraries:
                deps.append(libraries[package])
            crate["deps"] = [{"crate": index, "name": name} for index, name in dict.fromkeys(deps)]
        for path, package in owners.items():
            if (package is None or path.name == "build.rs") and path not in seen:
                crates.append({"root_module": str(path), "edition": "2021", "is_workspace_member": True, "deps": []})
        return {"crates": crates}
