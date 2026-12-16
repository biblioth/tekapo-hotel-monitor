import { available, expectJson, fetchWithTimeout, unavailable } from "../http.js";

function firstValue(object, keys) {
  for (const key of keys) {
    const value = object?.[key];
    if (value !== undefined && value !== null && value !== "") return value;
  }
  return null;
}

export function parseAgilysys(data, hotel) {
  if (!Array.isArray(data?.offers)) {
    throw new Error("Agilysys response is missing offers");
  }
  let roomTypes = data.offers.flatMap((offer) => {
    if (!Array.isArray(offer?.roomTypes)) throw new Error("Agilysys missing roomTypes");
    return offer.roomTypes;
  });
  const codeOf = (room) =>
    String(firstValue(room, ["roomTypeCode", "roomCode", "roomType"]) || "").trim().toUpperCase();
  const codes = [...new Set(roomTypes.map(codeOf))].sort();
  let inventory = null;
  if (Array.isArray(hotel.roomCodes) && hotel.roomCodes.length > 0) {
    const allowed = new Set(hotel.roomCodes.map((code) => String(code).toUpperCase()));
    if (codes.includes("")) throw new Error("Agilysys room code missing");
    roomTypes = roomTypes.filter((room) => allowed.has(codeOf(room)));
    // Only diagnostics go into observation.message. Events see filtered offers only.
    inventory = JSON.stringify({
      source: "agilysys", codes, total: codes.length,
      matched: codes.filter((code) => allowed.has(code)).length,
    });
  }
  const offers = roomTypes.map((room, index) => {
    const roomName = firstValue(room, [
      "roomTypeDescription",
      "roomTypeName",
      "roomName",
      "description",
      "name",
      "roomType",
      "roomCode",
    ]);
    if (!roomName) {
      throw new Error("Agilysys room is missing a recognisable name");
    }
    const amount = firstValue(room, [
      "averageRate",
      "minRate",
      "roomTotal",
      "totalRate",
      "rate",
      "amount",
    ]);
    return {
      identity: String(codeOf(room) || room.id || `${roomName}-${index}`),
      roomName: String(roomName),
      priceLabel: typeof amount === "number" ? `NZ$ ${amount}` : null,
      link: hotel.bookingUrl,
      official: true,
    };
  });
  return offers.length > 0
    ? available(offers, inventory)
    : unavailable(inventory || "Agilysys reports no bookable room types");
}

export async function checkAgilysys(hotel, fetcher = fetch) {
  const base = "https://book.hermitage.co.nz";
  const tokenResponse = await fetchWithTimeout(
    fetcher,
    `${base}/wbe-admin-service/generatetoken/v2/tenants/${hotel.tenantId}/propertyId/${hotel.propertyId}/appName/NA`,
    { headers: { accept: "application/json", referer: hotel.bookingUrl } },
  );
  const tokenData = await expectJson(tokenResponse, "Agilysys token");
  if (!tokenData.success || !tokenData.token) {
    throw new Error("Agilysys token response did not contain a token");
  }
  const path =
    `/wbe-rate-service/rate/tenants/${hotel.tenantId}/context/${hotel.contextId}` +
    `/propertyName/HT-GETRATES/offerPropertyName/HT-GETCODELIST/historyPropertyName/HT-GETHISTORY` +
    `/arrivalDate/${hotel.checkIn}/departureDate/${hotel.checkOut}` +
    `/casinoAccountNumber/NA/trips/1/adults/${hotel.adults}` +
    `/firstName/NA/lastName/NA`;
  const url = new URL(`${base}${path}`);
  url.search = new URLSearchParams({
    appName: "wbe",
    offer: hotel.offerCode,
    roomType: "NA",
    locale: "EN",
    includeDayGuestRoomType: "false",
  });
  const response = await fetchWithTimeout(fetcher, url, {
    headers: {
      authorization: `Bearer ${tokenData.token}`,
      accept: "application/json",
      referer: hotel.bookingUrl,
    },
  });
  return parseAgilysys(await expectJson(response, "Agilysys rates"), hotel);
}
