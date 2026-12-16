// Read-only live parser probes. No storage, queue, dispatch or notification bindings.
import { checkAccor } from "./src/adapters/accor.js";
import { checkAgilysys } from "./src/adapters/agilysys.js";
import { checkIbex } from "./src/adapters/ibex.js";
import { checkStaah } from "./src/adapters/staah.js";
import { HOTELS } from "./src/hotels.js";

const adapters = { accor: checkAccor, agilysys: checkAgilysys, ibex: checkIbex, staah: checkStaah };
const now = new Date();
const day = (offset) => new Date(now.getTime() + offset * 86400000).toISOString().slice(0, 10);
const tuesday = 140 + (9 - now.getUTCDay()) % 7;
const sources = new Map(HOTELS.filter(h => adapters[h.engine]).map(h => [h.engine, h]));

await Promise.all([...sources.values()].map(async (hotel) => {
  let valid = false;
  for (const offset of [tuesday, tuesday + 35]) {
    const probe = { ...hotel, checkIn: day(offset), checkOut: day(offset + 1) };
    try {
      const result = await adapters[hotel.engine](probe);
      valid = true;
      console.log(hotel.engine, probe.checkIn, result.status, result.offers.length);
      if (result.status === "available" && result.offers.length > 0) return;
    } catch (error) {
      console.warn(hotel.engine, probe.checkIn, error.name);
    }
  }
  if (!valid) {
    console.error("::error::" + hotel.engine + " failed both control requests");
    process.exitCode = 1;
  } else {
    console.warn("::warning::" + hotel.engine + " had no positive match on either control date");
  }
}));
