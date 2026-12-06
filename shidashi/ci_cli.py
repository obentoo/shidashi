"""``shidashi ci``: the GitHub runners the host hands out (story 034's ``pool``).

Story 032's ``jit-config`` and ``dispatch`` -- the weekly release on a just-in-time runner
in the builder VM -- were retired: the repository is public, and a self-hosted runner is
offered only to private ones. The weekly release runs from ``lab/weekly-lab.sh`` instead.
"""

import typer

from shidashi import ci_pool_cli

app = typer.Typer(no_args_is_help=True, help="GitHub runners for private repositories.")

app.command("pool")(ci_pool_cli.pool)
