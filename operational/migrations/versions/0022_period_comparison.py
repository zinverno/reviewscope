"""Pin calendar windows to published monitor runs."""

from pathlib import Path

from alembic import op
from alembic.util import CommandError

revision = "0022_period_comparison"
down_revision = "0021_saved_monitors"


def upgrade():
    op.get_bind().exec_driver_sql(
        Path(__file__).with_suffix(".sql").read_text(), execution_options={"no_parameters": True}
    )


def downgrade():
    raise CommandError("Restore an independent copy with current access and deletion authority.")
