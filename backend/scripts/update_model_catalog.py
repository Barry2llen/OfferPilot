"""Update the read-only release snapshot from the backend directory."""

import asyncio

from services.catalog_snapshot import BUNDLED
from services.model_catalog import fetch_catalog


def main() -> None:
    snapshot = asyncio.run(fetch_catalog(None))
    snapshot.write(BUNDLED, pretty=True)
    print(f"Wrote {BUNDLED.name} ({snapshot.version})")


if __name__ == "__main__":
    main()
