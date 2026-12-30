"""The one test that talks to the real Humble site. Opt-in: HUMBLE_LIVE=1.

It reads the owner's library through the saved Playwright profile, so
it asserts on counts only and prints nothing from the library: no
titles, no bundle names, no keys.
"""
import os

import pytest

from humble_catalog import humble_api, library

pytestmark = pytest.mark.skipif(os.environ.get("HUMBLE_LIVE") != "1",
                                reason="talks to humblebundle.com; set HUMBLE_LIVE=1")


def test_the_live_library_is_complete():
    fetched = humble_api.fetch_library()
    library.check_complete(fetched.entitlements, fetched.total_docs)
    assert len(fetched.entitlements) > 0
    # Counts only, as above: an order names what was bought.
    assert fetched.purchases_error is None
    assert len(fetched.purchases) > 0
