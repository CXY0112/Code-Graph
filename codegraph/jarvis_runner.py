"""Child process adapter for the pinned JARVIS experiment."""

import importlib.util
import json
import os
import sys
from io import StringIO
from pathlib import Path
from types import SimpleNamespace


def analyze(engine, manifest, destination):
    sys.path.insert(0, engine)
    from jarviscg import __version__, utils
    from jarviscg.core import CallGraphGenerator
    from jarviscg.machinery.imports import ImportManager
    from jarviscg.processing import base

    if __version__ != "0.1.0rc7":
        raise ValueError("JARVIS version unsupported")

    request = json.loads(Path(manifest).read_text(encoding="utf-8"))
    snapshot = Path(request["snapshot"])
    root = snapshot.with_suffix("")
    files = json.loads(snapshot.read_text(encoding="utf-8"))
    modules = {name: str(root / item["path"]) for name, item in files.items()}
    contents = {os.path.normcase(modules[name]): item["text"] for name, item in files.items()}

    def find_source(manager, name, package):
        qualified = importlib.util.resolve_name(name, package) if name.startswith(".") else name
        if qualified not in modules:
            raise ModuleNotFoundError(qualified)
        path = modules[qualified]
        manager.create_edge(qualified)
        manager.create_node(qualified)
        manager.set_filepath(qualified, path)
        return SimpleNamespace(__name__=qualified, __file__=path)

    # JARVIS normally installs import hooks and can invoke real imports.
    # Resolve against the snapshot without putting it on sys.path.
    ImportManager._do_import = find_source
    ImportManager.install_hooks = ImportManager.remove_hooks = lambda self: None
    base.open = lambda path, *_args, **_kwargs: StringIO(contents[os.path.normcase(os.path.abspath(path))])
    utils.to_mod_name = lambda name, package=None: os.path.splitext(name)[0].replace("\\", "/").replace("/", ".")
    generator = CallGraphGenerator([(root / request["file"]).as_posix()], str(root),
                                   moduleEntry=request["entries"], precision=True)
    generator.analyze()
    result = {"definitions": sorted(set(request["entries"]) & set(generator.output_functions())),
              "calls": {caller: sorted(callees) for caller, callees in generator.output().items()}}
    Path(destination).write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    analyze(*sys.argv[1:])
