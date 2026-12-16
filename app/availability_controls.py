"""Live read-only controls. Do not load the callback, notifier or state store."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.config import Settings
from app.provider import DirectWebsiteProvider


async def main() -> None:
    settings = Settings.from_env()
    provider = DirectWebsiteProvider(settings)
    today = datetime.now(timezone.utc).date()
    tuesday = today + timedelta(days=140 + (1 - today.weekday()) % 7)
    failed = []
    try:
        for hotel in settings.load_hotels():
            if hotel.engine not in {"guesty", "siteminder"}:
                continue
            valid = False
            for start in (tuesday, tuesday + timedelta(days=35)):
                probe = replace(hotel, check_in=start, check_out=start + timedelta(days=1))
                result = await provider.check(probe)
                print(hotel.key, start, result.status, len(result.offers))
                valid |= result.status != "error"
                if result.status == "available" and result.offers:
                    break
            else:
                if valid:
                    print(f"::warning::{hotel.key} had no positive match on either control date")
                else:
                    failed.append(hotel.key)
    finally:
        await provider.close()
    if failed:
        raise SystemExit(f"Both control requests failed for {failed}")


if __name__ == "__main__":
    asyncio.run(main())
