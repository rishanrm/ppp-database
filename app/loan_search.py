"""Text fields and expression shared by staged PPP keyword search and its index."""

TEXT_FIELDS = (
    'businessname', 'address', 'city', 'state', 'zip', 'naicscode', 'businesstype',
    'raceethnicity', 'gender', 'veteran', 'nonprofit', 'dateapproved', 'lender',
    'cd', 'drawtype', 'fundingyear',
)
KEYWORD_INDEX = 'loans_keyword_trgm_idx'

# Keep each field's case folding identical to the exact per-field LIKE predicate.
SEARCH_DOCUMENT = " || ' ' || ".join(
    f"""COALESCE(LOWER("{field}"), '')""" for field in TEXT_FIELDS
)
