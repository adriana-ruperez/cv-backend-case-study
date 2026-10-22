import typer

from src.cv.service import CVService


async def reconcile_cvs(user: str = typer.Option("alice", help="Account user ID to reconcile.")):
    """Reassess stored CV person and employment links for one account."""
    result = await CVService().reconcile_account(user)
    typer.echo(
        f"People joined: {result.people_joined}; employments joined: {result.employments_joined}; "
        f"ambiguous: {result.ambiguous}; detail conflicts: {result.detail_conflicts}"
    )
