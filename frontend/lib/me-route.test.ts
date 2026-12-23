import { NextRequest } from "next/server";
import { afterEach, expect, test, vi } from "vitest";

import { GET } from "../app/api/me/route";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("GET /api/me answers the backend's reply and logs nothing from the request", async () => {
  const logged: unknown[] = [];
  for (const level of ["log", "debug", "info", "warn", "error"] as const) {
    vi.spyOn(console, level).mockImplementation((...args) => void logged.push(args));
  }
  const backend = vi.fn(async () => Response.json({ user_id: "someone" }, { status: 200 }));
  vi.stubGlobal("fetch", backend);

  const res = await GET(
    new NextRequest("http://hub.test/api/me", {
      headers: {
        Authorization: "Bearer secret-authorization",
        "X-Auth-Bearer": "secret-bearer",
        Cookie: "session=secret-cookie",
        "X-Auth-Request-User": "someone",
      },
    }),
  );

  expect(res.status).toBe(200);
  expect(await res.json()).toEqual({ user_id: "someone" });
  const [, init] = backend.mock.calls[0] as unknown as [string, { headers: Record<string, string> }];
  expect(init.headers["X-Forwarded-User"]).toBe("someone");
  expect(init.headers.Authorization).toBe("Bearer secret-authorization");
  expect(logged).toEqual([]);
});
