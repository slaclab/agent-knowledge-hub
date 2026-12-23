import { NextRequest, NextResponse } from "next/server";

import { BACKEND, backendHeaders } from "../_internal";

// Never log the request's headers here: they hold the caller's session cookie and token.
export async function GET(request: NextRequest) {
  const res = await fetch(`${BACKEND}/api/me`, { headers: backendHeaders(request) });
  const data = await res.json().catch(() => null);
  return NextResponse.json(data, { status: res.status });
}
