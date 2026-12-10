import test from "node:test";
import assert from "node:assert/strict";
import { GATEWAY_CONFIG, routeHealth } from "../src/gateway.js";

test("health route reports ok", () => {
  const res = routeHealth();
  assert.equal(res.status, 200);
  assert.equal(res.body.ok, true);
  assert.equal(GATEWAY_CONFIG.authMode, "strict");
});
