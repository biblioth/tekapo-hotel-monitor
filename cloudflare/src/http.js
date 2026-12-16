// Only read-only booking requests use this helper. Never retry dispatch or delivery here.
export async function fetchWithTimeout(fetcher, url, options = {}, timeoutMs = 12_000) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort("request timeout"), timeoutMs);
    try {
      const response = await fetcher(url, { ...options, signal: controller.signal });
      if (attempt || ![408, 504, 522, 524].includes(response.status)) return response;
      await response.body?.cancel();
    } catch (error) {
      const timeout = controller.signal.aborted || error?.name === "TimeoutError" ||
        ["ETIMEDOUT", "UND_ERR_CONNECT_TIMEOUT"].includes(error?.cause?.code);
      if (!timeout) throw error;
      if (attempt) throw new Error("request timeout after retry");
    } finally {
      clearTimeout(timer);
    }
  }
}

export async function expectJson(response, source) {
  if (!response.ok) {
    throw new Error(`${source} returned HTTP ${response.status}`);
  }
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("json")) {
    throw new Error(`${source} returned unexpected content type: ${contentType || "missing"}`);
  }
  return response.json();
}

export function unknown(message) {
  return { status: "unknown", confidence: "unknown", offers: [], message };
}

export function unavailable(message) {
  return { status: "unavailable", confidence: "confirmed", offers: [], message };
}

export function available(offers, message = null, confidence = "confirmed") {
  return { status: "available", confidence, offers, message };
}
