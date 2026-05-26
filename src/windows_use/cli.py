"""windows-use CLI entrypoint."""
from __future__ import annotations

import typer

app = typer.Typer(help="windows-use MCP server")


@app.callback(invoke_without_command=True, no_args_is_help=True)
def _main(ctx: typer.Context) -> None:  # noqa: ARG001
    """windows-use MCP server."""


@app.command()
def version() -> None:
    """Print the version and exit."""
    from windows_use import __version__

    typer.echo(__version__)


if __name__ == "__main__":
    app()
