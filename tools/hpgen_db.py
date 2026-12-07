"""Run any hpgen command against another database than `heatpump` (used for the load test).

    uv run --project generator python tools/hpgen_db.py heatpump_load init --pumps 100000
    uv run --project generator python tools/hpgen_db.py heatpump_load stream --schema both

The first argument is the database; the rest goes to hpgen unchanged. hpgen itself hard-codes
`heatpump` (schema.DB), so this patches it rather than adding a flag to the CLI.
"""

import sys

import _ch  # noqa: F401  (puts generator/ on sys.path)
import hpgen.cli as cli
import hpgen.schema as schema

if len(sys.argv) < 3:
    sys.exit(__doc__)
db = sys.argv.pop(1)
schema.DB = cli.DB = db
cli.all_ddl = lambda: schema.all_ddl(db)
cli.unpivot_select = lambda where: schema.unpivot_select(where, db)
cli.main()
