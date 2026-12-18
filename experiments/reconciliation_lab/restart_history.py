"""Synthetic history check for one source and distinct successful revisions."""
from collections import defaultdict


def summarize(db, expected, observed):
    """Compare a fixed attempt schedule with independent Store observations."""
    rows = defaultdict(list)
    for at, checked, error in db.execute("SELECT at, checked, error FROM attempts"):
        rows[at].append((checked, error))

    expected, observed = set(expected), set(observed)
    gaps, invalid = [], []
    last = None
    for at in sorted(expected | observed | rows.keys()):
        records = rows[at]
        if at not in expected or len(records) != 1:
            invalid.append(at)
        elif at in observed:
            if records[0] != (at, None):
                invalid.append(at)
        else:
            checked, error = records[0]
            if checked != last or not isinstance(error, str) or not error.strip():
                invalid.append(at)
            else:
                gaps.append((at, checked, error))
        # A damaged journal cannot rewrite the Store's independent evidence.
        if at in observed:
            last = at
    return dict(last_success=last, gaps=gaps, invalid=invalid)
