#!/usr/bin/env python3
"""Write the optional staged keyword index SQL to stdout without database access."""

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'app'))
from loan_search import KEYWORD_INDEX, SEARCH_DOCUMENT


def keyword_index_sql(schema):
    if not re.fullmatch(r'ppp_stage_[a-z0-9_]{1,53}', schema):
        raise ValueError('expected an isolated ppp_stage_ schema')
    return f"""DO $lookup_index$
DECLARE
    extension_schema text;
BEGIN
    SELECT n.nspname INTO STRICT extension_schema
    FROM pg_extension e
    JOIN pg_namespace n ON n.oid = e.extnamespace
    WHERE e.extname = 'pg_trgm';

    EXECUTE format($statement$
        CREATE INDEX {KEYWORD_INDEX} ON "{schema}".loans
        USING gin (({SEARCH_DOCUMENT}) %I.gin_trgm_ops)
    $statement$, extension_schema);
END;
$lookup_index$;
"""


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--schema', required=True)
    args = parser.parse_args()
    print(keyword_index_sql(args.schema), end='')
