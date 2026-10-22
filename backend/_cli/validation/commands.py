import typer
from _cli.validation.smoke import run_smoke

app = typer.Typer(no_args_is_help=True)
app.command(name="smoke")(run_smoke)
