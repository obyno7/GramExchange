const json = (data, status = 200) => new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/api/health") {
      return json({ project: "Gram TON Checkout", status: "online", payment_verification: "not_configured" });
    }
    if (url.pathname === "/api/config") {
      return json({ receiving_wallet: env.TON_RECEIVING_WALLET || "" });
    }
    if (url.pathname.startsWith("/api/")) {
      return json({ error: "Payment processing is not configured yet." }, 501);
    }
    return env.ASSETS ? env.ASSETS.fetch(request) : new Response("Gram TON Checkout");
  }
};
