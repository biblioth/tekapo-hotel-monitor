from __future__ import annotations

import asyncio
import logging
import re
from datetime import date
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from app.config import Settings
from app.models import Hotel, HotelResult, Offer

logger = logging.getLogger(__name__)


class DirectWebsiteProvider:
    """Read the hotels' public booking engines without a paid search API."""

    _unavailable_terms = (
        "no rooms available",
        "no room available",
        "no rooms found",
        "no room found",
        "no availability",
        "sold out",
        "not available",
        "this accommodation is unavailable",
        "nothing to book right now",
        "no accommodation available",
        "couldn't find any available",
        "could not find any available",
        "property is not bookable during these dates",
        "do not meet the required criteria for a booking",
        "there are currently no sites available for online bookings",
        "there are currently no rates available for online bookings",
        "no results found",
        "no available accommodation was found",
        "please try different dates",
        "try another date",
        "change your dates",
        "minimum stay",
        "minimum night",
    )
    _newbook_loading_terms = (
        "loading availability",
        "verifying availability",
        "gathering information",
        "checking availability",
    )
    _newbook_wait_seconds = 45.0
    _newbook_poll_interval_ms = 1000
    _newbook_retry_base_delay_seconds = 15.0
    _newbook_retry_max_delay_seconds = 30.0
    _retry_base_delay_seconds = 5.0
    _retry_max_delay_seconds = 15.0
    _action_re = re.compile(r"\b(book|select|reserve|choose|add room|view rates?)\b", re.I)
    _price_re = re.compile(
        r"(?P<label>(?:NZD|NZ\$|AUD|EUR|€|\$)\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        re.I,
    )

    def __init__(self, settings: Settings):
        self.settings = settings
        self._playwright: Any = None
        self._browser: Any = None
        self._startup_lock = asyncio.Lock()

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None

    async def _ensure_browser(self) -> Any:
        if self._browser is not None:
            return self._browser
        async with self._startup_lock:
            if self._browser is not None:
                return self._browser
            from playwright.async_api import async_playwright

            self._playwright = await async_playwright().start()
            launch_options: dict[str, Any] = {
                "headless": True,
                "args": ["--disable-blink-features=AutomationControlled"],
            }
            if self.settings.chromium_executable_path:
                launch_options["executable_path"] = self.settings.chromium_executable_path
            self._browser = await self._playwright.chromium.launch(**launch_options)
            return self._browser

    async def check(self, hotel: Hotel) -> HotelResult:
        last_error: Exception | None = None
        for attempt in range(self.settings.browser_retries):
            context = None
            try:
                browser = await self._ensure_browser()
                context = await browser.new_context(
                    locale="en-NZ",
                    timezone_id="Pacific/Auckland",
                    user_agent=(
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    ),
                    viewport={"width": 1440, "height": 1000},
                )
                await context.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
                )
                await context.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.resource_type in {"image", "media", "font"}
                    else route.continue_(),
                )
                page = await context.new_page()
                page.set_default_timeout(self.settings.browser_timeout_seconds * 1000)
                result = await self._dispatch(page, hotel)
                return result
            except Exception as exc:  # Booking sites change often; preserve the last good snapshot.
                last_error = exc
                logger.warning(
                    "Direct website query failed (attempt %d/%d): %s",
                    attempt + 1,
                    self.settings.browser_retries,
                    exc,
                    extra={"hotel_key": hotel.key},
                )
                if attempt + 1 < self.settings.browser_retries:
                    retry_delay = self._retry_delay_seconds(attempt, hotel.engine)
                    logger.info(
                        "Retrying official website after %.0fs",
                        retry_delay,
                        extra={"hotel_key": hotel.key},
                    )
                    await asyncio.sleep(retry_delay)
            finally:
                if context is not None:
                    await context.close()
        return HotelResult(
            hotel=hotel,
            status="error",
            property_name=hotel.name,
            message=f"Official booking site query failed: {last_error}",
            raw_summary={"engine": hotel.engine, "url": hotel.booking_url},
        )

    @classmethod
    def _retry_delay_seconds(cls, attempt: int, engine: str | None = None) -> float:
        if engine == "newbook":
            return min(
                cls._newbook_retry_base_delay_seconds * (2**attempt),
                cls._newbook_retry_max_delay_seconds,
            )
        return min(cls._retry_base_delay_seconds * (2**attempt), cls._retry_max_delay_seconds)

    async def _dispatch(self, page: Any, hotel: Hotel) -> HotelResult:
        handlers = {
            "preno": self._check_preno,
            "guesty": self._check_guesty,
            "ibex": self._check_ibex,
            "siteminder": self._check_siteminder,
            "accor": self._check_accor,
            "agilysys": self._check_agilysys,
            "newbook": self._check_newbook,
        }
        try:
            handler = handlers[hotel.engine]
        except KeyError as exc:
            raise RuntimeError(f"Unsupported booking engine: {hotel.engine}") from exc
        return await handler(page, hotel)

    def _stay(self, hotel: Hotel) -> tuple[date, date, int]:
        return (
            hotel.check_in or self.settings.check_in,
            hotel.check_out or self.settings.check_out,
            hotel.adults or self.settings.adults,
        )

    async def _goto(self, page: Any, url: str) -> None:
        await page.goto(url, wait_until="domcontentloaded")
        await page.locator("body").wait_for(state="visible")

    async def _check_preno(self, page: Any, hotel: Hotel) -> HotelResult:
        check_in, check_out, _ = self._stay(hotel)
        await self._goto(page, hotel.booking_url)
        await page.locator("#CheckIn-Date").wait_for()
        await page.wait_for_timeout(3500)
        await self._dismiss_preno_dialog(page)
        await self._choose_preno_date(page, "#CheckIn-Date", check_in)
        await self._choose_preno_date(
            page, "#CheckOut-Date", check_out, reuse_open_picker=True
        )
        # Dispatch directly in case the closing modal is still animating.
        await page.locator("#searchbutton").click(force=True)
        await page.wait_for_timeout(3500)
        return await self._result_from_page(page, hotel, "Ranginui At Lake Tekapo")

    async def _dismiss_preno_dialog(self, page: Any) -> None:
        """Dismiss optional Preno property notices that cover the date picker."""
        dialog = page.locator('[role="dialog"][aria-modal="true"]:visible').last
        if await dialog.count() == 0:
            return

        dismiss = dialog.locator(
            'button[data-bs-dismiss="modal"], button[data-dismiss="modal"], '
            'button.btn-close, button.close, button[aria-label="Close"]'
        )
        if await dismiss.count() == 0:
            dismiss = dialog.locator("button")
        if await dismiss.count() > 0:
            await dismiss.last.click(force=True)
        else:
            await page.keyboard.press("Escape")

        try:
            await dialog.wait_for(state="hidden", timeout=3000)
        except Exception as exc:
            notice = self._compact_excerpt(await dialog.inner_text())
            raise RuntimeError(f"Preno notice could not be dismissed: {notice}") from exc

    async def _choose_preno_date(
        self, page: Any, selector: str, target: date, reuse_open_picker: bool = False
    ) -> None:
        if not reuse_open_picker or await page.locator(".rdrMonthName:visible").count() == 0:
            await page.locator(selector).click(force=True)
            await page.locator(".rdrMonthName:visible").first.wait_for()
        month_label = target.strftime("%b %Y")
        for _ in range(24):
            labels = await page.locator(".rdrMonth:visible .rdrMonthName").all_inner_texts()
            if any(month_label.casefold() in label.casefold() for label in labels):
                break
            await page.locator(".rdrNextButton:visible").click(force=True)
            await page.wait_for_timeout(250)
        else:
            raise RuntimeError(f"Preno calendar could not reach {month_label}")
        month = page.locator(".rdrMonth:visible").filter(
            has_text=re.compile(re.escape(month_label), re.I)
        )
        day = month.locator("button.rdrDay:not(.rdrDayPassive):not([disabled])").filter(
            has_text=re.compile(rf"^\s*{target.day}\s*$")
        )
        await day.first.click(force=True)
        await page.wait_for_timeout(250)

    async def _check_guesty(self, page: Any, hotel: Hotel) -> HotelResult:
        start, end, adults = self._stay(hotel)
        stay = {"checkIn": start.isoformat(), "checkOut": end.isoformat(),
                "minOccupancy": str(adults)}
        url = f"{hotel.booking_url}?{urlencode(dict(stay, adults=adults))}"

        def matches(response: Any) -> bool:
            parsed = urlsplit(response.url)
            fields = parse_qs(parsed.query)
            return (parsed.hostname == "app.guesty.com"
                    and parsed.path == "/api/pm-websites-backend/listings"
                    and response.request.method == "GET"
                    and all(fields.get(k) == [v] for k, v in stay.items()))

        async with page.expect_response(matches) as pending:
            await self._goto(page, url)
        response = await pending.value
        if not response.ok or urlsplit(page.url).hostname != urlsplit(hotel.booking_url).hostname:
            raise RuntimeError(f"Guesty listing request failed ({response.status})")
        return self._guesty_result(hotel, url, await response.json(), adults)

    def _guesty_result(self, hotel: Hotel, url: str, data: dict, adults: int) -> HotelResult:
        rows = data.get("results")
        total = data.get("pagination", {}).get("total")
        if (not isinstance(rows, list) or type(total) is not int or total != len(rows)
                or data.get("error") or data.get("errors")):
            raise RuntimeError("Guesty missing or incomplete listing response")
        if not rows:
            return self._unavailable(hotel, "Guesty returned zero matches for the requested stay", url)
        offers = []
        for row in rows:
            price = row.get("totalPrice")
            if (not row.get("_id") or not row.get("title", "").strip() or row.get("isRecommended")
                    or type(price) not in (int, float) or price <= 0
                    or row.get("accommodates", 0) < adults
                    or row.get("prices", {}).get("currency") != "NZD"):
                raise RuntimeError("Guesty listing lacks a valid price, occupancy or identity")
            offers.append(Offer(source=hotel.name, room_name=row["title"].strip(), link=url,
                                price_label=f"NZ$ {price}", price_value=price, official=True,
                                listing_id=row["_id"]))
        return HotelResult(hotel=hotel, status="available", offers=tuple(offers),
                           property_name=hotel.name, message="Guesty dated browser listings")

    async def _check_ibex(self, page: Any, hotel: Hotel) -> HotelResult:
        check_in_date, check_out_date, _ = self._stay(hotel)
        await self._goto(page, hotel.booking_url)
        check_in = page.locator('input[placeholder="Check In Date"]')
        check_out = page.locator('input[placeholder="Check Out Date"]')
        await check_in.wait_for()
        await self._fill_date(check_in, check_in_date.strftime("%d/%m/%Y"))
        await self._fill_date(check_out, check_out_date.strftime("%d/%m/%Y"))
        await page.get_by_role("button", name="Search", exact=True).click()
        await page.wait_for_timeout(4500)
        return await self._result_from_page(page, hotel, "Grand Suites")

    @staticmethod
    async def _fill_date(locator: Any, value: str) -> None:
        await locator.fill(value)
        await locator.evaluate(
            "(el) => { el.dispatchEvent(new Event('input', {bubbles:true})); "
            "el.dispatchEvent(new Event('change', {bubbles:true})); el.blur(); }"
        )

    async def _check_siteminder(self, page: Any, hotel: Hotel) -> HotelResult:
        check_in, check_out, adults = self._stay(hotel)
        query = urlencode(
            {
                "locale": "en",
                "checkInDate": check_in.isoformat(),
                "checkOutDate": check_out.isoformat(),
                "items[0][adults]": adults,
                "items[0][children]": 0,
                "items[0][infants]": 0,
                "currency": self.settings.currency,
            }
        )
        url = f"{hotel.booking_url}?{query}"
        await self._goto(page, url)
        await page.wait_for_timeout(6500)
        text = await page.locator("body").inner_text()
        # SiteMinder sometimes completes its public anti-bot challenge only after first load.
        if not any(name.casefold() in text.casefold() for name in hotel.room_names):
            await page.reload(wait_until="domcontentloaded")
            await page.wait_for_timeout(4500)
        return await self._result_from_page(page, hotel, "Galaxy Boutique")

    async def _check_accor(self, page: Any, hotel: Hotel) -> HotelResult:
        check_in, check_out, adults = self._stay(hotel)
        nights = (check_out - check_in).days
        query = urlencode(
            {
                "dateIn": check_in.isoformat(),
                "nights": nights,
                "compositions": adults,
                "stayplus": "false",
                "snu": "false",
                "hideHotelDetails": "true",
            }
        )
        await self._goto(page, f"{hotel.booking_url}?{query}")
        await page.wait_for_timeout(10000)
        return await self._result_from_page(page, hotel, "Peppers Bluewater Resort")

    async def _check_agilysys(self, page: Any, hotel: Hotel) -> HotelResult:
        check_in, check_out, _ = self._stay(hotel)
        await self._goto(page, hotel.booking_url)
        date_input = page.locator('input[placeholder="Click for Arrival-Departure date"]')
        await date_input.wait_for()
        await page.wait_for_timeout(3000)
        await page.locator('[automationid="offer-filter-datepicker"]').click(force=True)
        picker = page.locator(".md-drppicker").last
        await picker.locator(".calendar.left select.yearselect").select_option(
            label=str(check_in.year), force=True
        )
        await picker.locator(".calendar.left select.monthselect").select_option(
            value=str(check_in.month - 1), force=True
        )
        await self._click_agilysys_day(page, check_in.day)
        await self._click_agilysys_day(page, check_out.day)
        await page.wait_for_timeout(750)
        await page.locator('#offersCard0 button[automationid="offerSelectButton0"]').click()
        await page.wait_for_timeout(6000)
        return await self._result_from_page(page, hotel, "Hermitage Hotel")

    async def _check_newbook(self, page: Any, hotel: Hotel) -> HotelResult:
        check_in, check_out, adults = self._stay(hotel)
        loop = asyncio.get_running_loop()
        diagnostics: dict[str, Any] = {
            "request_seen": False,
            "request_started_at": None,
            "http_status": None,
            "response_elapsed_ms": None,
            "request_failure": None,
            "page_error": None,
        }

        def is_availability_request(url: str) -> bool:
            return (
                "api.php" in url
                and "newbook_api_action=availability_chart_responsive" in url
            )

        def on_request(request: Any) -> None:
            if is_availability_request(request.url):
                diagnostics["request_seen"] = True
                diagnostics["request_started_at"] = loop.time()

        def on_response(response: Any) -> None:
            if not is_availability_request(response.url):
                return
            diagnostics["http_status"] = response.status
            started_at = diagnostics["request_started_at"]
            if isinstance(started_at, (int, float)):
                diagnostics["response_elapsed_ms"] = round(
                    (loop.time() - started_at) * 1000
                )

        def on_request_failed(request: Any) -> None:
            if is_availability_request(request.url):
                diagnostics["request_failure"] = request.failure or "unknown network failure"

        def on_page_error(error: Any) -> None:
            diagnostics["page_error"] = self._compact_excerpt(str(error), limit=240)

        page.on("request", on_request)
        page.on("response", on_response)
        page.on("requestfailed", on_request_failed)
        page.on("pageerror", on_page_error)

        query = urlencode(
            {
                "force_category_type_id": 1,
                "available_from": check_in.isoformat(),
                "available_to": check_out.isoformat(),
                "adults": adults,
            }
        )
        await self._goto(page, f"{hotel.booking_url}?{query}")
        content = page.locator("#newbook_availability_content")
        await content.wait_for(state="visible")

        deadline = loop.time() + self._newbook_wait_seconds
        last_state = "unknown"
        last_text = ""

        while True:
            offers = await self._newbook_offers_from_page(page, hotel)
            if offers:
                return HotelResult(
                    hotel=hotel,
                    status="available",
                    offers=tuple(offers),
                    property_name=hotel.name,
                    raw_summary={"engine": hotel.engine, "url": page.url},
                )

            last_text = await content.inner_text()
            last_state = self._newbook_page_state(last_text)
            if last_state == "unavailable":
                return self._unavailable(
                    hotel, "Official booking engine has no bookable one-night stay", page.url
                )
            network_error = self._newbook_network_error(diagnostics)
            if network_error is not None:
                raise RuntimeError(
                    "Newbook availability request failed "
                    f"({self._newbook_diagnostic_summary(diagnostics)}): {network_error}"
                )
            if loop.time() >= deadline:
                break
            await page.wait_for_timeout(self._newbook_poll_interval_ms)

        excerpt = self._compact_excerpt(last_text)
        raise RuntimeError(
            "Newbook availability did not reach a terminal state "
            f"within {self._newbook_wait_seconds:g}s "
            f"(state={last_state}, {self._newbook_diagnostic_summary(diagnostics)}, "
            f"url={page.url}): {excerpt or '<empty content>'}"
        )

    @staticmethod
    def _newbook_network_error(diagnostics: dict[str, Any]) -> str | None:
        failure = diagnostics.get("request_failure")
        if failure:
            return str(failure)
        status = diagnostics.get("http_status")
        if isinstance(status, int) and status >= 400:
            return f"HTTP {status}"
        return None

    @staticmethod
    def _newbook_diagnostic_summary(diagnostics: dict[str, Any]) -> str:
        request_state = "seen" if diagnostics.get("request_seen") else "not-seen"
        status = diagnostics.get("http_status")
        elapsed = diagnostics.get("response_elapsed_ms")
        failure = diagnostics.get("request_failure")
        page_error = diagnostics.get("page_error")
        return ", ".join(
            (
                f"api_request={request_state}",
                f"api_status={status if status is not None else 'none'}",
                f"api_response_ms={elapsed if elapsed is not None else 'none'}",
                f"request_failure={failure or 'none'}",
                f"page_error={page_error or 'none'}",
            )
        )

    async def _newbook_offers_from_page(self, page: Any, hotel: Hotel) -> list[Offer]:
        offers: list[Offer] = []
        for card in await page.locator(".newbook_online_category_box").all():
            text = await card.inner_text()
            if not re.search(r"\bBook now\b", text, re.I):
                continue
            name_locator = card.locator(".newbook_online_category_row_category_name a").first
            if await name_locator.count() == 0:
                continue
            room_name = re.sub(r"\s+", " ", await name_locator.inner_text()).strip()
            price_locator = card.locator(".newbook_online_from_price_text").first
            price_label = (
                re.sub(r"\s+", " ", await price_locator.inner_text()).strip()
                if await price_locator.count()
                else None
            )
            offers.append(self._newbook_offer(hotel, room_name, price_label, text, page.url))
        return offers

    @classmethod
    def _newbook_page_state(cls, text: str) -> str:
        folded = text.casefold()
        if any(term in folded for term in cls._unavailable_terms):
            return "unavailable"
        if any(term in folded for term in cls._newbook_loading_terms):
            return "loading"
        return "unknown"

    @staticmethod
    def _compact_excerpt(text: str, limit: int = 500) -> str:
        return re.sub(r"\s+", " ", text).strip()[:limit]

    @staticmethod
    def _newbook_offer(
        hotel: Hotel,
        room_name: str,
        price_label: str | None,
        details: str,
        link: str,
    ) -> Offer:
        numeric = re.sub(r"[^0-9.]", "", (price_label or "").replace(",", ""))
        return Offer(
            source=hotel.name,
            room_name=room_name,
            link=link,
            price_label=price_label,
            price_value=float(numeric) if numeric else None,
            total_price_label=price_label,
            free_cancellation=bool(re.search(r"cancel", details, re.I)),
            official=True,
        )

    @staticmethod
    async def _click_agilysys_day(page: Any, day: int) -> None:
        calendar = page.locator(".md-drppicker").last.locator(".calendar.left")
        cell = calendar.locator("td.available:not(.off)").filter(
            has_text=re.compile(rf"^\s*{day}\s*$")
        )
        await cell.first.click(force=True)

    @staticmethod
    def _validate_siteminder(hotel: Hotel, url: str, text: str) -> None:
        actual, expected = urlsplit(url), urlsplit(hotel.booking_url)
        if (actual.hostname != expected.hostname or
                actual.path.rstrip("/").lower() != expected.path.rstrip("/").lower()):
            raise RuntimeError(f"SiteMinder unexpected booking path: {actual.path[:100]}")
        if re.search(r"(?im)^\s*(?:404|403|access denied)\b|page you are looking for does not exist"
                     r"|verify you are human|just a moment|temporarily unavailable", text):
            raise RuntimeError("SiteMinder error page or challenge")
        if "galaxy boutique" not in " ".join(text.casefold().split()):
            raise RuntimeError("SiteMinder property identity missing")
        query = parse_qs(actual.query)
        for field, date_value in (("checkInDate", hotel.check_in), ("checkOutDate", hotel.check_out)):
            if date_value and field in query and query[field] != [date_value.isoformat()]:
                raise RuntimeError("SiteMinder changed the requested dates")

    async def _result_from_page(
        self, page: Any, hotel: Hotel, expected_marker: str
    ) -> HotelResult:
        text = await page.locator("body").inner_text()
        if hotel.engine == "siteminder":
            self._validate_siteminder(hotel, page.url, text)
        offers = self.extract_offers(hotel, text, page.url)
        if offers:
            return HotelResult(
                hotel=hotel,
                status="available",
                offers=tuple(offers),
                property_name=hotel.name,
                raw_summary={"engine": hotel.engine, "url": page.url},
            )
        folded = text.casefold()
        if any(term in folded for term in self._unavailable_terms):
            return self._unavailable(hotel, "Official booking engine returned no rooms", page.url)
        if hotel.engine == "ibex" and re.search(r"\bUNAVAILABLE\b", text):
            return self._unavailable(hotel, "Official booking engine returned no rooms", page.url)
        if expected_marker.casefold() not in folded:
            raise RuntimeError(
                f"Expected marker '{expected_marker}' missing (blocked or booking site changed)"
            )
        excerpt = re.sub(r"\s+", " ", text).strip()[:500]
        raise RuntimeError(
            f"Booking page loaded, but no definitive availability state was found: {excerpt}"
        )

    def extract_offers(self, hotel: Hotel, text: str, link: str | None = None) -> list[Offer]:
        offers: list[Offer] = []
        folded = text.casefold()
        positions: list[tuple[int, str]] = []
        for room_name in hotel.room_names:
            pattern = re.compile(rf"(?<!\w){re.escape(room_name)}(?!\w)", re.I)
            positions.extend((match.start(), room_name) for match in pattern.finditer(text))
        positions.sort()

        for index, (start, room_name) in enumerate(positions):
            end = positions[index + 1][0] if index + 1 < len(positions) else len(text)
            segment = text[start : min(end, start + 1800)]
            segment_folded = segment.casefold()
            if any(term in segment_folded for term in self._unavailable_terms) or re.search(
                r"\bUNAVAILABLE\b", segment
            ):
                continue
            price = self._price_re.search(segment)
            if price is None or self._action_re.search(segment) is None:
                continue
            label = re.sub(r"\s+", " ", price.group("label")).strip()
            numeric = re.sub(r"[^0-9.]", "", label.replace(",", ""))
            free_cancellation = bool(
                re.search(r"free cancellation|free cancellation|refundable", segment, re.I)
            )
            offers.append(
                Offer(
                    source=hotel.name,
                    room_name=room_name,
                    link=link or hotel.booking_url,
                    price_label=label,
                    price_value=float(numeric) if numeric else None,
                    total_price_label=label,
                    free_cancellation=free_cancellation,
                    official=True,
                    breakfast_included=bool(re.search(r"breakfast included", segment, re.I)),
                )
            )

        deduplicated: dict[str, Offer] = {}
        for offer in offers:
            previous = deduplicated.get(offer.identity)
            if previous is None or (offer.price_value or float("inf")) < (
                previous.price_value or float("inf")
            ):
                deduplicated[offer.identity] = offer
        return sorted(
            deduplicated.values(),
            key=lambda item: (item.price_value is None, item.price_value or float("inf"), item.room_name),
        )

    def _unavailable(self, hotel: Hotel, message: str, url: str | None = None) -> HotelResult:
        return HotelResult(
            hotel=hotel,
            status="unavailable",
            property_name=hotel.name,
            message=message,
            raw_summary={"engine": hotel.engine, "url": url or hotel.booking_url},
        )
