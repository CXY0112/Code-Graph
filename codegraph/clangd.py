"""clangd configuration for the shared local language-server transport."""

from .lsp import LanguageServer, LanguageServerError as ClangdError


class Clangd(LanguageServer):
    def __init__(self, executable, root, database):
        flags = ["--background-index=false", "--enable-config=false", "--log=error", "-j=2"]
        if database:
            flags.append(f"--compile-commands-dir={database}")
        super().__init__([executable, *flags], root, name="clangd")
