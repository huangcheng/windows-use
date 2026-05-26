"""windows-use CLI entrypoint."""
from __future__ import annotations

import typer

app = typer.Typer(help="windows-use MCP server")


@app.command()
def version() -> None:
    """Print the version and exit."""
    from windows_use import __version__
    typer.echo(__version__)


@app.command()
def serve() -> None:
    """Start the MCP server (not yet implemented)."""
    raise NotImplementedError("serve is not yet implemented")


if __name__ == "__main__":
    app()
