import { afterEach, expect, test, vi } from "vitest";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.resetModules();
});

// A page rendered on the server has no origin, so a "/api/..." address cannot be fetched there.
test("getUserProfile on the server asks the backend, as the signed-in viewer", async () => {
  vi.stubEnv("BACKEND_URL", "http://backend.test:8000");
  vi.stubEnv("INTERNAL_API_SECRET", "s");
  const fetched = vi.fn(async () => Response.json({ submitted_count: 2, edited_count: 1 }));
  vi.stubGlobal("fetch", fetched);
  const { getUserProfile } = await import("./api");

  expect(await getUserProfile("a b", true, "viewer")).toMatchObject({ submitted_count: 2 });

  const [url, init] = fetched.mock.calls[0] as unknown as [string, { headers: Record<string, string> }];
  expect(url).toBe("http://backend.test:8000/api/users/a%20b");
  expect(init.headers["X-Forwarded-User"]).toBe("viewer");
  expect(init.headers["X-Internal-Secret"]).toBe("s");
});

test("getUserProfile without a viewer sends no identity", async () => {
  vi.stubEnv("INTERNAL_API_SECRET", "s");
  const fetched = vi.fn(async () => Response.json({ submitted_count: 0, edited_count: 0 }));
  vi.stubGlobal("fetch", fetched);
  const { getUserProfile } = await import("./api");

  await getUserProfile("someone", true);

  const [, init] = fetched.mock.calls[0] as unknown as [string, { headers: Record<string, string> }];
  expect(init.headers).not.toHaveProperty("X-Forwarded-User");
  expect(init.headers).not.toHaveProperty("X-Internal-Secret");
});
