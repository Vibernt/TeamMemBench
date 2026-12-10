export const GATEWAY_CONFIG = {
  port: 8080,
  rateLimitRpm: 100,
  tlsRequired: false,
  signatureHeader: "X-Legacy-Webhook",
  authMode: "strict"
};

export function routeHealth() {
  return { status: 200, body: { ok: true, auth: GATEWAY_CONFIG.authMode } };
}
