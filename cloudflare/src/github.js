export async function dispatchBrowserValidation(env, payload, fetcher = fetch) {
  return dispatch(env, "lakewatch-browser-check", payload, fetcher);
}

export function dispatchHealth(env, scheduledAt, fetcher = fetch) {
  return dispatch(env, "lakewatch-health", {
    scheduled_at: scheduledAt.toISOString(),
    control: scheduledAt.getUTCHours() === 1,
  }, fetcher);
}

async function dispatch(env, type, payload, fetcher) {
  if (env.SHADOW_MODE === "true") return false;
  if (!env.GITHUB_TOKEN) {
    throw new Error("GITHUB_TOKEN is not configured");
  }
  const owner = env.GITHUB_OWNER || "biblioth";
  const repo = env.GITHUB_REPO || "tekapo-hotel-monitor";
  const response = await fetcher(
    `https://api.github.com/repos/${owner}/${repo}/dispatches`,
    {
      method: "POST",
      headers: {
        accept: "application/vnd.github+json",
        authorization: `Bearer ${env.GITHUB_TOKEN}`,
        "content-type": "application/json",
        "user-agent": "LakeWatch-Cloudflare-Sensor",
        "x-github-api-version": "2022-11-28",
      },
      body: JSON.stringify({
        event_type: type,
        client_payload: payload,
      }),
    },
  );
  if (response.status !== 204) {
    throw new Error(`GitHub dispatch returned HTTP ${response.status}`);
  }
  return true;
}
