import test from "node:test";
import assert from "node:assert/strict";
import { checkGuesty, parseGuesty } from "../src/adapters/guesty.js";
import { parseAgilysys } from "../src/adapters/agilysys.js";
import { HOTELS } from "../src/hotels.js";
import { fetchWithTimeout } from "../src/http.js";
import { dispatchHealth } from "../src/github.js";

const lake = HOTELS.find(h => h.engine === "guesty");
const listing = { _id: "room1", title: "Lakeview Tekapo Studio", totalPrice: 450,
  prices: {currency: "NZD"}, accommodates: 2 };

test("Guesty sends the requested stay to the official listings endpoint", async () => {
  const result = await checkGuesty(lake, (url, options) => {
    assert.equal(url.hostname, "app.guesty.com");
    assert.equal(options.headers.origin, new URL(lake.bookingUrl).origin);
    assert.equal(url.searchParams.get("minOccupancy"), "2");
    assert.equal(url.searchParams.get("checkIn"), "2027-02-05");
    assert.equal(url.searchParams.get("checkOut"), "2027-02-06");
    return Response.json({results:[listing], pagination:{total:1}});
  });
  assert.equal(result.status, "available");
  assert.equal(result.offers[0].identity, "room1");
  assert.equal(new URL(result.offers[0].link).searchParams.get("adults"), "2");
});

test("Guesty requires explicit zero inventory and rejects incomplete or unrelated offers", async () => {
  assert.equal(parseGuesty({results:[], pagination:{total:0}}, lake).status, "unavailable");
  for (const row of [{isRecommended:true}, {accommodates:1}, {totalPrice:0}, {_id:""}]) {
    assert.throws(() => parseGuesty({results:[{...listing, ...row}], pagination:{total:1}}, lake));
  }
  for (const data of [{}, {results:[]}, {results:[],pagination:{total:1}}]) {
    assert.throws(() => parseGuesty(data, lake));
  }
  await assert.rejects(checkGuesty(lake, () => new Response(null)));
});

test("unfiltered Hermitage statistics never leak non-target offers into alerts", () => {
  const h = HOTELS.find(h => h.engine === "agilysys");
  const probe = (...codes) => parseAgilysys({offers:[{roomTypes: codes.map(roomCode =>
    ({roomCode, roomName:roomCode}))}]}, h);
  const result = probe("PPQQ","PRSK","PPQQ","MFQQ");
  assert.deepEqual(result.offers.map(o=>o.identity), ["MFQQ"]);
  assert.deepEqual(JSON.parse(result.message), {source:"agilysys",codes:["MFQQ","PPQQ","PRSK"],total:3,matched:1});
  assert.equal(JSON.parse(probe("PPQQ").message).matched,0);
  assert.equal(JSON.parse(probe().message).total,0);
  assert.throws(()=>parseAgilysys({offers:[{}]},h));
  assert.throws(()=>parseAgilysys({offers:[{roomTypes:[{roomName:"unknown"}]}]},h));
});

test("timeout retries exactly once with a fresh signal, 403/429 never retry", async () => {
  const calls = [];
  const result = await fetchWithTimeout((url, {signal}) => {
    calls.push(signal);
    if (calls.length === 1) return new Promise((_, reject) =>
      signal.addEventListener("abort", () => reject(signal.reason)));
    return Response.json({ok:true});
  }, "https://example.org", {}, 5);
  assert.equal(result.status, 200);
  assert.equal(calls.length, 2);
  assert.equal(calls[0].aborted, true);
  assert.equal(calls[1].aborted, false);
  for (const status of [403,429,522]) {
    let n = 0;
    const response = await fetchWithTimeout(() => { n++; return new Response(null, {status}); }, "test");
    assert.equal(response.status, status);
    assert.equal(n, status === 522 ? 2 : 1);
  }
});

test("hourly watchdog dispatch opts into controls only at 09:17 Shanghai and respects shadow", async () => {
  const sent = [];
  const fetcher = (url, opts) => { sent.push(JSON.parse(opts.body)); return {status:204}; };
  for (const hour of [0,1,2]) {
    await dispatchHealth({GITHUB_TOKEN:"testing"}, new Date(Date.UTC(2026,11,16,hour,17)), fetcher);
  }
  await dispatchHealth({SHADOW_MODE:"true"}, new Date(), fetcher);
  assert.deepEqual(sent.map(x=>x.client_payload.control), [false,true,false]);
  assert.ok(sent.every(x=>x.event_type === "lakewatch-health"));
});
