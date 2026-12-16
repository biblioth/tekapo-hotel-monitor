import { available, expectJson, fetchWithTimeout, unavailable } from "../http.js";

export function parseGuesty(data, hotel, link) {
  const rows = data?.results;
  const total = data?.pagination?.total;
  if (!Array.isArray(rows) || total !== rows.length || data.error || data.errors?.length) {
    throw new Error("Guesty missing or incomplete listing response");
  }
  const offers = rows.map((row) => {
    if (!row?._id || !row.title?.trim() || row.isRecommended ||
        !Number.isFinite(row.totalPrice) || row.totalPrice <= 0 ||
        !Number.isInteger(row.accommodates) || row.accommodates < hotel.adults ||
        row.prices?.currency !== "NZD") {
      throw new Error("Guesty listing lacks a valid price, occupancy or identity");
    }
    return {
      identity: row._id, roomName: row.title.trim(), priceLabel: "NZ$ " + row.totalPrice,
      link, official: true,
    };
  });
  return offers.length ? available(offers, "Guesty dated listings")
    : unavailable("Guesty returned zero matches for the requested stay");
}

export async function checkGuesty(hotel, fetcher = fetch) {
  const page = new URL(hotel.bookingUrl);
  const stay = { checkIn: hotel.checkIn, checkOut: hotel.checkOut, minOccupancy: hotel.adults };
  page.search = new URLSearchParams({ ...stay, adults: hotel.adults });
  const api = new URL("https://app.guesty.com/api/pm-websites-backend/listings");
  api.search = new URLSearchParams({
    ...stay, fields: "_id title totalPrice prices accommodates isRecommended", limit: 50,
  });
  const response = await fetchWithTimeout(fetcher, api, {
    headers: { accept: "application/json", origin: page.origin, referer: page.origin + "/" },
  });
  return parseGuesty(await expectJson(response, "Guesty"), hotel, page.href);
}
